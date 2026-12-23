"""Library management, discovery and configuration pages."""

from __future__ import annotations

import json
import os
import shlex
import sqlite3
import webbrowser
from datetime import datetime
from pathlib import Path
from urllib.parse import quote, urlsplit

from PySide6.QtCore import QSize, Qt, QThreadPool, QTimer
from PySide6.QtGui import QColor, QIcon
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QComboBox, QDialog, QDialogButtonBox, QDoubleSpinBox,
    QFileDialog, QFormLayout, QHBoxLayout, QInputDialog, QLabel, QLineEdit,
    QMessageBox, QPlainTextEdit, QProgressBar, QScrollArea, QSpinBox, QTextBrowser,
    QVBoxLayout, QWidget,
)

from ..config import AutomationRule, TorrentClientConfig, save_secrets
from ..db import jload
from ..library.collection import Duplicates, franchise_gaps, incomplete_series
from ..organize.planner import PlanOptions
from ..organize.templates import validate_template
from ..providers.base import PROVIDER_DISCLOSURE
from ..providers.manager import ProviderManager
from ..recommend.engine import RecParams, refresh_clusters
from .common import DictTableModel, PINK, TableView, button, confirm, header, human, run_bg, stylesheet
from .pages import CatalogSearchDialog, Page, STATUS_COLORS

ROOT_KINDS = ["torrent", "media", "incoming", "library"]
TITLE_LANGUAGES = ["romaji", "english", "japanese"]
STRATEGIES = ["auto", "hardlink", "reflink", "copy", "symlink", "move", "catalog"]
CLASS_FIELDS = {
    "include_donghua": "Include donghua",
    "include_korean": "Include Korean animation",
    "include_coproductions": "Include Japanese co-productions",
    "include_anime_inspired_western": "Include anime-inspired Western animation",
}


def _layout(page, hint):
    layout = QVBoxLayout(page)
    layout.addWidget(header(page.title, hint))
    return layout


def _toolbar(layout, *actions):
    bar = QHBoxLayout()
    for label, action in actions:
        bar.addWidget(button(label, action))
    bar.addStretch()
    layout.addLayout(bar)
    return bar


def _table(layout, columns, label=None):
    if label:
        layout.addWidget(QLabel(label))
    table = TableView(DictTableModel(columns))
    layout.addWidget(table, 1)
    return table


def _rows(db, sql, params=()):
    return [dict(row) for row in db.query(sql, params)]


def _selected(table):
    return [row["id"] for row in table.selected_rows()]


def _date(value, _row=None):
    return datetime.fromtimestamp(value).strftime("%Y-%m-%d %H:%M") if value is not None else ""


def _yes(value, _row):
    return "Yes" if value else "No"


def _joined(value, _row):
    return ", ".join(str(item) for item in value)


def _csv(value):
    return [part.strip() for part in value.split(",") if part.strip()]


def _combo(choices):
    widget = QComboBox()
    widget.addItems(choices)
    return widget


def _dialog(parent, title):
    dialog = QDialog(parent)
    dialog.setWindowTitle(title)
    layout = QVBoxLayout(dialog)
    form = QFormLayout()
    layout.addLayout(form)
    buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
    buttons.accepted.connect(dialog.accept)
    buttons.rejected.connect(dialog.reject)
    layout.addWidget(buttons)
    return dialog, form


def _secret():
    field = QLineEdit()
    field.setEchoMode(QLineEdit.Password)
    return field


def _browse(parent, field, title):
    path = QFileDialog.getExistingDirectory(parent, title, field.text())
    if path:
        field.setText(path)


def _directory_field(parent, field, title):
    widget = QWidget()
    layout = QHBoxLayout(widget)
    layout.setContentsMargins(0, 0, 0, 0)
    layout.addWidget(field, 1)
    layout.addWidget(button("Browse…", lambda: _browse(parent, field, title)))
    return widget


def _progress(owner, layout):
    progress = QProgressBar(owner)
    progress.hide()
    layout.addWidget(progress)
    return progress


def _report_progress(bar, value, total, message):
    bar.show()
    bar.setRange(0, total)
    bar.setValue(value)
    bar.setFormat(f"%v/%m  {message}" if total else message)


class IncomingPage(Page):
    title = "Incoming media"

    def __init__(self, win):
        super().__init__(win)
        layout = _layout(self, "Review torrent and incoming releases before creating an organization plan.")
        _toolbar(layout, ("Rescan", self.rescan), ("Accept selected", self.accept_selected),
                 ("Mark non-anime", self.mark_non_anime), ("Plan selected", self.plan_selected))
        self.table = _table(layout, [
            ("cover", "Cover"), ("name", "Original release"), ("title", "Identified title"), ("year", "Year"),
            ("eff_class", "Class"), ("auto_confidence", "Confidence", lambda v, r: f"{v:.2f}"),
            ("state", "Torrent status", self.torrent_status), ("directory", "Current directory"),
            ("dest_path", "Proposed destination"), ("operation", "Operation"),
        ])
        self.table.setIconSize(QSize(28, 40))
        self.table.verticalHeader().setDefaultSectionSize(44)
        self.table.setColumnWidth(0, 55)
        self.table.setColumnWidth(1, 300)
        self.table.setColumnWidth(2, 220)
        self.table.src.icon_fn = self.cover
        self.table.src.color_fn = lambda row, key: STATUS_COLORS.get(row["eff_class"]) if key == "eff_class" else None
        win.art.updated.connect(self.table.viewport().update)
        self.scanning = False

    @staticmethod
    def torrent_status(state, row):
        progress = row["progress"]
        return f"{state or 'unknown'} ({progress:.0%})" if progress is not None else state or "unknown"

    def cover(self, row):
        pixmap = self.win.art.get(row["thumbnail_url"] or row["picture_url"], QSize(28, 40))
        return QIcon(pixmap) if pixmap else None

    def activate(self):
        rows = _rows(self.core.db, """
            WITH latest_items AS (
                SELECT release_id, max(id) AS id FROM plan_items
                WHERE release_id IS NOT NULL GROUP BY release_id
            ), latest_torrents AS (
                SELECT state, progress, info_hash,
                       row_number() OVER (PARTITION BY info_hash ORDER BY last_seen DESC, client) AS rank
                FROM torrents
            )
            SELECT r.id, r.name, r.path, r.is_dir, r.first_seen, r.eff_class, r.auto_confidence,
                   a.title, a.year, a.thumbnail_url, a.picture_url, t.state, t.progress, p.dest_path, p.operation
            FROM release_effective r JOIN library_roots lr ON lr.id = r.root_id
            LEFT JOIN anime a ON a.id = r.eff_anime_id
            LEFT JOIN latest_torrents t ON t.info_hash = r.torrent_hash AND t.rank = 1
            LEFT JOIN latest_items li ON li.release_id = r.id
            LEFT JOIN plan_items p ON p.id = li.id
            WHERE lr.kind IN ('torrent', 'incoming')
            ORDER BY r.first_seen DESC, r.id DESC
        """)
        for row in rows:
            row["directory"] = row["path"] if row["is_dir"] else os.path.dirname(row["path"])
        self.table.src.set_rows(rows)
        self.status(f"{len(rows)} incoming releases")

    def rescan(self):
        if self.scanning:
            return
        self.scanning = True

        def job(core, progress):
            core.ensure_catalog(lambda i, n: progress(i, n, "Importing catalog"))
            _, stats = core.scanner().scan(progress=progress)
            return stats.releases_seen

        def done(count):
            self.scanning = False
            self.activate()
            self.status(f"Scanned {count} releases")
        run_bg(self, job, done, lambda i, n, msg: self.status(msg),
               on_error=lambda _msg: setattr(self, "scanning", False))

    def accept_selected(self):
        if ids := _selected(self.table):
            with self.core.db.tx():
                self.core.library.confirm_releases(ids)
            self.activate()

    def mark_non_anime(self):
        ids = _selected(self.table)
        if ids and confirm(self, "Mark non-anime", f"Mark {len(ids)} selected releases as non-anime?"):
            self.core.library.correct_release(ids, cls="non_anime")
            self.activate()

    def plan_selected(self):
        ids = _selected(self.table)
        if not ids:
            return
        org = self.core.settings.organization
        if not org.destination:
            QMessageBox.information(self, "Plan selected", "Set a library destination in Settings first.")
            return
        options = PlanOptions(destination=org.destination, template=org.template, strategy=org.strategy,
                              release_ids=ids, include_classes=["anime", "probable"],
                              rename_files=org.rename_files, naming_convention=org.naming_convention,
                              verify_hash=org.verify_hash)

        def done(plan_id):
            page = self.win.goto("OrganizePage")
            page.plan_id = plan_id
            page.activate()
        run_bg(self, lambda core, progress: core.organizer().create_plan(options), done)


class DuplicatesPage(Page):
    title = "Duplicates & releases"
    PREFERENCES = {
        "prefer_japanese_audio": "Japanese audio", "prefer_english_softsubs": "English softsubs",
        "prefer_bluray": "Blu-ray", "prefer_smaller": "Smaller", "prefer_quality": "Higher quality",
    }

    def __init__(self, win):
        super().__init__(win)
        layout = _layout(self, "Compare releases and look for duplicate content. Nothing is ever deleted automatically.")
        bar = _toolbar(layout, ("Find physical duplicates (sampled)", self.find_physical))
        self.hardlinks = QLabel()
        bar.insertWidget(1, self.hardlinks)
        self.groups = _table(layout, [("title", "Title"), ("count", "Releases")], "Logical groups")
        self.groups.setColumnWidth(0, 360)
        prefs = QHBoxLayout()
        self.prefs = {}
        for key, label in self.PREFERENCES.items():
            check = self.prefs[key] = QCheckBox(label)
            check.toggled.connect(self.queue_comparison)
            prefs.addWidget(check)
        self.preferred_groups = QLineEdit()
        self.preferred_groups.setPlaceholderText("Preferred groups, comma-separated")
        self.preferred_groups.textChanged.connect(self.queue_comparison)
        prefs.addWidget(self.preferred_groups, 1)
        layout.addLayout(prefs)
        self.comparison = _table(layout, [
            ("name", "Release"), ("group", "Group"), ("resolution", "Resolution"), ("video_codec", "Codec"),
            ("source", "Source"), ("audio_languages", "Audio languages", _joined),
            ("subtitle_languages", "Subtitle languages", _joined), ("subtitle_formats", "Subtitle formats", _joined),
            ("size", "Size", lambda v, r: human(v)), ("episodes", "Episodes", _joined),
            ("preference_score", "Preference score"), ("preference_reasons", "Reasons", _joined),
        ])
        self.comparison.setColumnWidth(0, 280)
        self.comparison.sortByColumn(10, Qt.DescendingOrder)
        self.physical = _table(layout, [
            ("count", "Copies"), ("reclaimable", "Extra space", lambda v, r: human(v)), ("paths", "Paths"),
        ], "Sampled content matches")
        self.progress = _progress(self, layout)
        self.compare_timer = QTimer(self)
        self.compare_timer.setSingleShot(True)
        self.compare_timer.setInterval(180)
        self.compare_timer.timeout.connect(self.compare)
        self.comparison_version = 0
        self.loading = False
        self.groups.selectionModel().currentRowChanged.connect(self.queue_comparison)

    def activate(self):
        if self.loading:
            return
        self.loading = True

        def job(core, progress):
            dup = Duplicates(core.db)
            return dup.logical(), sum(len(group.files) for group in dup.hardlink_groups())

        def done(result):
            self.loading = False
            groups, hardlinks = result
            self.groups.src.set_rows([
                {"title": group.title, "count": len(group.releases), "ids": [r["id"] for r in group.releases]}
                for group in groups
            ])
            self.hardlinks.setText(f"Hardlinked paths: {hardlinks}")
            self.queue_comparison()
            if groups:
                self.groups.selectRow(0)

        run_bg(self, job, done, on_error=lambda _msg: setattr(self, "loading", False))

    def queue_comparison(self, *_):
        self.comparison_version += 1
        self.compare_timer.start()

    def compare(self):
        row = self.groups.current_row()
        if row is None:
            self.comparison.src.set_rows([])
            return
        if not self.win.centralWidget().isEnabled():
            return
        prefs = {key: check.isChecked() for key, check in self.prefs.items()}
        prefs["preferred_groups"] = _csv(self.preferred_groups.text())
        version = self.comparison_version
        ids = row["ids"]

        def done(rows):
            if version == self.comparison_version:
                self.comparison.src.set_rows(rows)
        run_bg(self, lambda core, progress: Duplicates(core.db).compare(ids, prefs), done)

    def find_physical(self):
        if not self.progress.isHidden():
            return
        _report_progress(self.progress, 0, 0, "Sampling video files")

        def job(core, progress):
            return Duplicates(core.db).identical_files(progress=lambda i, n: progress(i, n, "Sampling video files"))

        def done(groups):
            self.progress.hide()
            self.physical.src.set_rows([
                {"count": len(group.files), "reclaimable": group.reclaimable_bytes,
                 "paths": " · ".join(f["path"] for f in group.files)}
                for group in groups
            ])
            self.status(f"{len(groups)} sampled duplicate groups")
        run_bg(self, job, done, lambda *args: _report_progress(self.progress, *args),
               on_error=lambda _msg: self.progress.hide())


class CompletenessPage(Page):
    title = "Completeness"

    def __init__(self, win):
        super().__init__(win)
        layout = _layout(self, "Check for gaps in episode numbering and find related installments you may want to watch.")
        _toolbar(layout, ("Recommend missing installments", self.recommend))
        self.series = _table(layout, [
            ("title", "Title"), ("count", "Present / expected"), ("gaps", "Missing episodes"),
            ("confident", "Confident", _yes), ("notes", "Notes", _joined),
        ], "Incomplete series")
        self.franchises = _table(layout, [
            ("owned", "Franchise title in library"), ("title", "Missing installment"), ("year", "Year"),
            ("format", "Format"),
        ], "Franchise gaps")
        self.series.setColumnWidth(0, 270)
        self.franchises.setColumnWidth(0, 270)
        self.franchises.setColumnWidth(1, 300)

    def activate(self):
        def job(core, progress):
            db = core.db
            series = incomplete_series(db)
            franchises = franchise_gaps(db)
            owned = {row[0] for row in db.query(
                "SELECT DISTINCT a.title FROM anime a JOIN release_effective r ON r.eff_anime_id=a.id "
                "WHERE r.status!='missing' AND r.eff_class IN ('anime','probable')"
            )}
            return series, [
                dict(item, owned=next((title for title in group["have"] if title in owned), group["have"][0]))
                for group in franchises for item in group["missing"]
            ]

        def done(result):
            series, gaps = result
            for row in series:
                episodes = row["missing"] or row["possibly_missing"]
                row["count"] = f"{row['present']} / {row['expected'] or '?'}"
                row["gaps"] = ("" if row["confident"] else "Possibly ") + ", ".join(map(str, episodes))
            self.series.src.set_rows(series)
            self.franchises.src.set_rows(gaps)
        run_bg(self, job, done)

    def recommend(self):
        page = self.win.goto("RecommendPage")
        page.mode.setCurrentText("complete")
        page.run()


class TagManagerPage(Page):
    title = "Tag manager"

    def __init__(self, win):
        super().__init__(win)
        layout = _layout(self, "Edit your personal tags and browse the provider vocabulary.")
        _toolbar(layout, ("Add…", self.add_tag), ("Rename…", self.rename), ("Set group…", self.set_group),
                 ("Set weight…", self.set_weight), ("Merge…", self.merge), ("Delete…", self.delete),
                 ("Add starter tags", self.starter_tags))
        self.personal = _table(layout, [
            ("name", "Name"), ("group_name", "Group"), ("weight", "Weight"), ("uses", "Uses"),
        ], "Personal tags")
        self.personal.setColumnWidth(0, 270)
        self.search = QLineEdit()
        self.search.setPlaceholderText("Filter provider tags…")
        layout.addWidget(self.search)
        self.provider = _table(layout, [("name", "Name"), ("doc_freq", "Catalog entries")], "Provider tags (read-only)")
        self.provider.setColumnWidth(0, 320)
        self.search.textChanged.connect(self.provider.proxy.setFilterFixedString)

    def activate(self):
        self.personal.src.set_rows(self.core.library.tags("personal"))
        self.provider.src.set_rows(_rows(self.core.db, "SELECT name, doc_freq FROM tags WHERE origin='provider' "
                                                       "AND merged_into IS NULL ORDER BY name"))

    def add_tag(self):
        name, ok = QInputDialog.getText(self, "Add personal tag", "Name")
        if ok and name.strip():
            self.core.library.create_tag(name)
            self.activate()

    def rename(self):
        row = self.personal.current_row()
        if row:
            name, ok = QInputDialog.getText(self, "Rename tag", "New name", text=row["name"])
            if ok and name.strip():
                try:
                    self.core.library.rename_tag(row["id"], name)
                except sqlite3.IntegrityError:
                    QMessageBox.warning(self, "Rename tag", "That personal tag name is already in use.")
                self.activate()

    def set_group(self):
        row = self.personal.current_row()
        if row:
            group, ok = QInputDialog.getText(self, "Set tag group", "Group (blank clears it)",
                                             text=row["group_name"] or "")
            if ok:
                self.core.library.set_tag_props(row["id"], group=group.strip())
                self.activate()

    def set_weight(self):
        row = self.personal.current_row()
        if row:
            dialog, form = _dialog(self, "Set tag weight")
            weight = QDoubleSpinBox()
            weight.setRange(-1000, 1000)
            weight.setValue(row["weight"])
            form.addRow("Weight", weight)
            if dialog.exec():
                self.core.library.set_tag_props(row["id"], weight=weight.value())
                self.activate()

    def merge(self):
        row = self.personal.current_row()
        if row:
            targets = {t["name"]: t["id"] for t in self.personal.src.rows if t["id"] != row["id"]}
            if not targets:
                return
            name, ok = QInputDialog.getItem(self, "Merge tags", f"Merge {row['name']} into", list(targets), 0, False)
            if ok and confirm(self, "Merge tags", f"Merge “{row['name']}” into “{name}”?"):
                self.core.library.merge_tags(row["id"], targets[name])
                self.activate()

    def delete(self):
        ids = _selected(self.personal)
        if ids and confirm(self, "Delete tags", f"Remove {len(ids)} selected personal tags and their assignments?"):
            try:
                with self.core.db.tx():
                    for tag_id in ids:
                        self.core.db.execute("""
                            WITH RECURSIVE aliases(id) AS (
                                SELECT id FROM tags WHERE merged_into=? AND origin='personal'
                                UNION
                                SELECT t.id FROM tags t JOIN aliases a ON t.merged_into=a.id
                                WHERE t.origin='personal'
                            )
                            DELETE FROM tags WHERE id IN (SELECT id FROM aliases)
                        """, (tag_id,))
                        self.core.library.delete_tag(tag_id)
            except sqlite3.IntegrityError as exc:
                QMessageBox.warning(self, "Delete tags", str(exc))
            self.activate()

    def starter_tags(self):
        self.core.library.ensure_starter_tags()
        self.activate()


class ProfilesPage(Page):
    title = "Taste profiles"

    def __init__(self, win):
        super().__init__(win)
        layout = _layout(self, "Build recommendations from automatic clusters or your own seed titles and tags.")
        _toolbar(layout, ("Refresh automatic clusters", self.refresh), ("New manual profile…", self.new_profile),
                 ("Delete…", self.delete), ("Recommend from profile(s)", self.recommend),
                 ("Contrast two profiles", lambda: self.recommend("contrasting")))
        self.table = _table(layout, [("name", "Name"), ("kind", "Kind"), ("size", "Seed titles"), ("tags", "Tags")])
        self.table.setColumnWidth(0, 300)
        self.detail = QTextBrowser()
        layout.addWidget(self.detail, 1)
        self.table.selectionModel().currentRowChanged.connect(self.show_definition)

    def activate(self):
        rows = _rows(self.core.db, "SELECT * FROM taste_profiles ORDER BY kind, name")
        for row in rows:
            row["definition"] = definition = jload(row["definition"], {})
            row["size"] = len(definition.get("seed_anime", []))
            row["tags"] = ", ".join(definition.get("tags", []))
        self.table.src.set_rows(rows)
        self.show_definition()

    def show_definition(self, *_):
        row = self.table.current_row()
        self.detail.setPlainText(json.dumps(row["definition"], indent=2, ensure_ascii=False) if row else "")

    def refresh(self):
        def done(clusters):
            self.activate()
            self.status(f"Refreshed {len(clusters)} automatic profiles")
        run_bg(self, lambda core, progress: refresh_clusters(core.db), done)

    def new_profile(self):
        from ..recommend.profile import save_manual_profile

        dialog, form = _dialog(self, "New manual profile")
        name, seeds, tags = QLineEdit(), QLineEdit(), QLineEdit()
        seeds.setPlaceholderText("Comma-separated catalog IDs")
        tags.setPlaceholderText("Comma-separated tags")

        def search():
            picker = CatalogSearchDialog(dialog, self.core, "")
            if picker.exec() and picker.chosen is not None:
                seeds.setText(", ".join([*_csv(seeds.text()), str(picker.chosen)]))

        form.addRow("Name", name)
        form.addRow("Seed anime", seeds)
        form.addRow("", button("Search catalog…", search))
        form.addRow("Tags", tags)
        while dialog.exec():
            profile = name.text().strip()
            try:
                if not profile:
                    raise ValueError("Enter a profile name.")
                ids = list(dict.fromkeys(int(part) for part in _csv(seeds.text())))
                unknown = [aid for aid in ids if not self.core.db.scalar("SELECT 1 FROM anime WHERE id=?", (aid,))]
                if unknown:
                    raise ValueError(f"Unknown anime IDs: {', '.join(map(str, unknown))}")
                if not ids and not _csv(tags.text()):
                    raise ValueError("Add at least one seed anime or tag.")
            except ValueError as exc:
                QMessageBox.warning(dialog, "New manual profile", str(exc))
                continue
            existing = self.core.db.scalar("SELECT kind FROM taste_profiles WHERE name=?", (profile,))
            if existing == "auto":
                QMessageBox.warning(dialog, "New manual profile", "An automatic profile already uses that name.")
                continue
            if existing and not confirm(dialog, "Replace profile", f"Replace the manual profile “{profile}”?"):
                continue
            save_manual_profile(self.core.db, profile, ids, _csv(tags.text()))
            self.activate()
            break

    def delete(self):
        ids = _selected(self.table)
        if ids and confirm(self, "Delete profiles", f"Delete {len(ids)} selected profiles?"):
            with self.core.db.tx():
                self.core.db.executemany("DELETE FROM taste_profiles WHERE id=?", [(aid,) for aid in ids])
            self.activate()

    def recommend(self, mode="general"):
        ids = _selected(self.table)
        if not ids:
            return
        if mode == "contrasting" and len(ids) != 2:
            self.status("Select exactly two profiles to contrast.")
            return
        page = self.win.goto("RecommendPage")
        page.mode.setCurrentText(mode)
        params = page.params()
        params.profiles = ids
        page.note.setText("Computing…")

        def done(result):
            page.run_id = result.run_id
            page.activate()

        run_bg(page, lambda core, progress: core.recommender().run(params), done,
               on_error=lambda _msg: page.activate())


class DiscoveryPage(Page):
    title = "Discovery tools"
    EXAMPLES = [
        "Find obscure anime similar to Welcome to the NHK, but more disturbing",
        "Retro science fiction from the 1980s",
        "Experimental psychological OVAs",
    ]

    def __init__(self, win):
        super().__init__(win)
        layout = _layout(self, "Describe what you want to watch or use a seed to repeat a discovery roulette run.")
        bar = QHBoxLayout()
        self.query = QLineEdit()
        self.query.setPlaceholderText(self.EXAMPLES[0])
        self.query.returnPressed.connect(self.search)
        bar.addWidget(self.query, 1)
        self.search_button = button("Search", self.search, primary=True)
        bar.addWidget(self.search_button)
        layout.addLayout(bar)
        _toolbar(layout, *((text, lambda text=text: self.example(text)) for text in self.EXAMPLES))
        bar = QHBoxLayout()
        self.seed = QSpinBox()
        self.seed.setRange(0, 2_147_483_647)
        self.seed.setSpecialValueText("Random")
        self.roulette_button = button("Discovery roulette", self.roulette)
        self.open_button = button("Open in Recommendations", self.open_run)
        bar.addWidget(self.roulette_button)
        bar.addWidget(QLabel("Seed"))
        bar.addWidget(self.seed)
        bar.addWidget(self.open_button)
        bar.addStretch()
        layout.addLayout(bar)
        self.detail = QTextBrowser()
        self.detail.setMaximumHeight(180)
        layout.addWidget(self.detail)
        self.table = _table(layout, [("title", "Title"), ("year", "Year"), ("format", "Format"), ("why", "Top reason")])
        self.table.setColumnWidth(0, 330)
        self.run_id = None
        self.busy = False
        self.open_button.setEnabled(False)

    def activate(self):
        if self.run_id is None or self.busy:
            return
        from ..recommend.engine import run_items

        if not self.core.db.scalar("SELECT 1 FROM rec_runs WHERE id=?", (self.run_id,)):
            self.show_result({"run_id": None, "params": {}, "items": [], "note": "This session is unavailable."})
            return
        self.show_result({"run_id": self.run_id, "params": self.interpreted_params, "note": self.run_note,
                          "items": run_items(self.core.db, self.run_id)})

    def example(self, text):
        self.query.setText(text)
        self.search()

    def search(self):
        from ..ai import nl_query

        text = self.query.text().strip()
        use_llm = self.core.settings.ai.enabled
        if text:
            self.run(lambda core, progress: nl_query(core, text, use_llm=use_llm))

    def roulette(self):
        params = RecParams(mode="roulette", seed=self.seed.value() or None)

        def job(core, progress):
            result = core.recommender().run(params)
            seed = core.db.scalar("SELECT seed FROM rec_runs WHERE id=?", (result.run_id,))
            return {"run_id": result.run_id, "params": {"mode": "roulette", "seed": seed},
                    "items": result.items, "note": result.note}
        self.run(job)

    def run(self, job):
        if self.busy:
            return
        self.busy = True
        self.search_button.setEnabled(False)
        self.roulette_button.setEnabled(False)
        self.open_button.setEnabled(False)
        self.detail.setPlainText("Computing recommendations…")

        def error(_msg):
            self.busy = False
            self.search_button.setEnabled(True)
            self.roulette_button.setEnabled(True)
            self.detail.setPlainText("The discovery request failed.")
            self.open_button.setEnabled(self.run_id is not None)
        run_bg(self, job, self.show_result, on_error=error)

    def show_result(self, result):
        self.busy = False
        self.search_button.setEnabled(True)
        self.roulette_button.setEnabled(True)
        self.run_id = result["run_id"]
        self.interpreted_params = result["params"]
        self.run_note = result["note"]
        self.open_button.setEnabled(self.run_id is not None)
        summary = json.dumps(self.interpreted_params, indent=2, ensure_ascii=False)
        self.detail.setPlainText(f"Interpreted parameters\n{summary}\n\n{self.run_note or ''}".strip())
        self.table.src.set_rows([
            dict(row, why=(row["explanation"].get("reasons") or [""])[0]) for row in result["items"]
        ])

    def open_run(self):
        if self.run_id is not None:
            page = self.win.goto("RecommendPage")
            page.run_id = self.run_id
            page.activate()


class WatchlistPage(Page):
    title = "Watchlist"

    def __init__(self, win):
        super().__init__(win)
        layout = _layout(self, "Keep track of titles you plan to watch, including saved recommendations.")
        _toolbar(layout, ("Mark completed", self.complete), ("Remove…", self.remove), ("Open MAL page", self.open_mal))
        self.table = _table(layout, [
            ("title", "Title"), ("year", "Year"), ("format", "Format"), ("added", "Added", _date),
            ("owned", "Owned", _yes),
        ])
        self.table.setColumnWidth(0, 360)
        self.table.doubleClicked.connect(self.open_mal)

    def activate(self):
        self.reload()

    def reload(self):
        self.table.src.set_rows(_rows(self.core.db, """
            SELECT a.id, a.title, a.year, a.format,
                   CASE WHEN d.decision='watchlist' THEN d.decided_at ELSE u.added_at END AS added,
                   EXISTS (SELECT 1 FROM release_effective r WHERE r.eff_anime_id=a.id
                           AND r.eff_class IN ('anime','probable') AND r.status!='missing') AS owned,
                   (SELECT provider_id FROM anime_ids i WHERE i.anime_id=a.id AND i.provider='mal'
                    ORDER BY i.provider_id LIMIT 1) AS mal
            FROM anime a LEFT JOIN user_anime u ON u.anime_id=a.id
            LEFT JOIN rec_decisions d ON d.anime_id=a.id
            WHERE u.status='plan_to_watch' OR d.decision='watchlist'
            ORDER BY added DESC, a.title
        """))

    def complete(self):
        if ids := _selected(self.table):
            with self.core.db.tx():
                self.core.library.set_status(ids, "completed")
            self.reload()

    def remove(self):
        ids = _selected(self.table)
        if ids and confirm(self, "Remove from watchlist", f"Remove {len(ids)} selected titles?"):
            with self.core.db.tx():
                self.core.library.set_status(ids, None)
                self.core.db.executemany("DELETE FROM rec_decisions WHERE anime_id=?", [(aid,) for aid in ids])
            self.reload()

    def open_mal(self, *_):
        row = self.table.current_row()
        if row:
            url = self.core.library.best_url(row["id"])
            if url:
                webbrowser.open(url)


class RejectedPage(Page):
    title = "Rejected"

    def __init__(self, win):
        super().__init__(win)
        layout = _layout(self, "Review excluded titles, tags, and franchises and restore them to discovery.")
        _toolbar(layout, ("Reset selected", self.reset_selected), ("Unhide", self.unhide))
        self.table = _table(layout, [
            ("title", "Title"), ("year", "Year"), ("decision", "Decision"), ("when", "When", _date),
        ], "Rejected titles")
        self.table.setColumnWidth(0, 360)
        self.hidden = _table(layout, [("kind", "Kind"), ("label", "Name"), ("created_at", "Hidden", _date)],
                             "Hidden franchises, tags, and studios")
        self.hidden.setColumnWidth(1, 350)

    def activate(self):
        self.table.src.set_rows(_rows(self.core.db, """
            SELECT a.id, a.title, a.year,
                   CASE WHEN d.decision IN ('rejected','non_anime') THEN d.decision ELSE 'not interested' END AS decision,
                   CASE WHEN d.decision IN ('rejected','non_anime') THEN d.decided_at ELSE u.updated_at END AS [when]
            FROM anime a LEFT JOIN rec_decisions d ON d.anime_id=a.id
            LEFT JOIN user_anime u ON u.anime_id=a.id
            WHERE d.decision IN ('rejected','non_anime') OR u.not_interested=1
            ORDER BY [when] DESC, a.title
        """))
        self.hidden.src.set_rows(_rows(self.core.db, """
            SELECT h.*, coalesce(
                CASE h.kind
                    WHEN 'franchise' THEN (SELECT title FROM anime WHERE cast(franchise_id AS TEXT)=h.value
                                           ORDER BY year NULLS LAST, id LIMIT 1)
                    WHEN 'tag' THEN (SELECT name FROM tags WHERE cast(id AS TEXT)=h.value)
                    WHEN 'studio' THEN (SELECT name FROM studios WHERE cast(id AS TEXT)=h.value)
                END, h.value) AS label
            FROM hidden h ORDER BY h.created_at DESC
        """))

    def reset_selected(self):
        if ids := _selected(self.table):
            with self.core.db.tx():
                for aid in ids:
                    self.core.library.reset_decision(aid)
            self.activate()

    def unhide(self):
        if rows := self.hidden.selected_rows():
            self.core.db.executemany("DELETE FROM hidden WHERE kind=? AND value=?",
                                     [(row["kind"], row["value"]) for row in rows])
            self.activate()


class TorrentClientFields:
    """Torrent client fields shared by the settings page and setup wizard."""

    def __init__(self, form):
        self.name, self.url, self.username = QLineEdit(), QLineEdit(), QLineEdit()
        self.kind = _combo(["qbittorrent", "transmission", "deluge", "rtorrent"])
        self.password = _secret()
        self.url.setPlaceholderText("http://localhost:8080")
        for label, widget in (("Name", self.name), ("Kind", self.kind), ("URL", self.url),
                              ("Username", self.username), ("Password", self.password)):
            form.addRow(label, widget)

    def config(self, existing):
        name = self.name.text().strip()
        url = self.url.text().strip()
        if not name or name in {client.name for client in existing}:
            raise ValueError("Enter a unique name for the client.")
        parsed = urlsplit(url)
        if parsed.scheme not in ("http", "https") or not parsed.hostname or parsed.username is not None:
            raise ValueError("Enter an HTTP or HTTPS client URL and use the separate credential fields.")
        return TorrentClientConfig(name=name, kind=self.kind.currentText(), url=url,
                                   username=self.username.text().strip() or None)

    def has_details(self):
        return any(field.text() for field in (self.name, self.url, self.username, self.password))

    def store_password(self, core, client):
        if password := self.password.text():
            secrets = core.secrets
            secrets.setdefault("torrent_clients", {}).setdefault(client.name, {})["password"] = password
            save_secrets(secrets, core.paths)


class TorrentPage(Page):
    title = "Torrent clients"

    def __init__(self, win):
        super().__init__(win)
        layout = _layout(self, "Torrent integration is read-only except for relocations you explicitly approve.")
        _toolbar(layout, ("Add client…", self.add_client), ("Remove…", self.remove), ("Test & sync", self.sync))
        self.clients = _table(layout, [("name", "Name"), ("kind", "Kind"), ("url", "URL"), ("enabled", "Enabled", _yes)],
                              "Configured clients")
        self.last_sync = QLabel()
        self.last_sync.setWordWrap(True)
        layout.addWidget(self.last_sync)
        self.torrents = _table(layout, [
            ("name", "Name"), ("client", "Client"), ("state", "State"),
            ("progress", "Progress", lambda v, r: f"{v:.0%}" if v is not None else ""),
            ("category", "Category"), ("content_path", "Content path"),
        ], "Torrent snapshot")
        self.torrents.setColumnWidth(0, 340)
        self.syncing = False

    def activate(self):
        self.clients.src.set_rows([cfg.model_dump() for cfg in self.core.settings.torrent_clients])
        sync = self.core.db.kv_get("torrents.last_sync")
        if sync:
            states = " · ".join(f"{name}: {'OK' if ok else 'failed'}" for name, ok in sync.get("ok", {}).items())
            self.last_sync.setText(f"Last sync {_date(sync.get('at'))}  {states}")
        else:
            self.last_sync.setText("No torrent sync yet.")
        self.torrents.src.set_rows(_rows(self.core.db, "SELECT * FROM torrents ORDER BY name, client"))

    def add_client(self):
        dialog, form = _dialog(self, "Add torrent client")
        fields = TorrentClientFields(form)
        clients = self.core.settings.torrent_clients
        while dialog.exec():
            try:
                client = fields.config(clients)
                fields.store_password(self.core, client)
                self.core.settings.torrent_clients = [*clients, client]
                self.core.save_settings()
            except (OSError, ValueError) as exc:
                self.core.settings.torrent_clients = clients
                QMessageBox.warning(dialog, "Add torrent client", str(exc))
                continue
            self.activate()
            break

    def remove(self):
        names = {row["name"] for row in self.clients.selected_rows()}
        if not names or self.syncing or not confirm(self, "Remove clients", f"Remove {len(names)} client configurations?"):
            return
        settings = self.core.settings
        original = settings.torrent_clients
        settings.torrent_clients = [cfg for cfg in original if cfg.name not in names]
        try:
            self.core.save_settings()
        except OSError as exc:
            settings.torrent_clients = original
            QMessageBox.warning(self, "Remove clients", str(exc))
            return
        secrets = self.core.secrets
        credentials = secrets.get("torrent_clients", {})
        if names.intersection(credentials):
            for name in names:
                credentials.pop(name, None)
            try:
                save_secrets(secrets, self.core.paths)
            except OSError as exc:
                QMessageBox.warning(self, "Remove client credentials", str(exc))
        with self.core.db.tx():
            for name in names:
                self.core.db.execute("DELETE FROM torrent_files WHERE client=?", (name,))
                self.core.db.execute("DELETE FROM torrents WHERE client=?", (name,))
            last_sync = self.core.db.kv_get("torrents.last_sync")
            if last_sync:
                for name in names:
                    last_sync["ok"].pop(name, None)
                self.core.db.kv_set("torrents.last_sync", last_sync)
        self.activate()

    def sync(self):
        if self.syncing:
            return
        if not any(cfg.enabled for cfg in self.core.settings.torrent_clients):
            self.status("Add an enabled torrent client to sync.")
            return
        self.syncing = True
        self.last_sync.setText("Syncing torrent clients…")

        def done(report=None):
            self.syncing = False
            self.activate()
            if report:
                self.status(" · ".join(f"{name}: {result}" for name, result in report.items()))
        run_bg(self, lambda core, progress: core.torrents().sync(), done, on_error=lambda _msg: done())


class ProvidersPage(Page):
    title = "Providers"

    def __init__(self, win):
        super().__init__(win)
        layout = _layout(self, "Manage online lookups, their credentials, and the offline catalog.")
        _toolbar(layout, ("Save provider settings", self.save),
                 ("Enrich my library & recent recommendations", self.enrich),
                 ("Update offline catalog", self.update_catalog))
        row = QHBoxLayout()
        self.enabled = {}
        for name in ("offline_db", *PROVIDER_DISCLOSURE):
            check = self.enabled[name] = QCheckBox(name)
            row.addWidget(check)
        self.offline = QCheckBox("Offline only")
        row.addWidget(self.offline)
        row.addStretch()
        layout.addLayout(row)
        form = QFormLayout()
        self.cache_days = QSpinBox()
        self.cache_days.setRange(0, 36500)
        form.addRow("Cache days", self.cache_days)
        self.api_fields = {}
        for provider, key, label in (("mal", "client_id", "MyAnimeList client ID"),
                                     ("tmdb", "api_key", "TMDB API key"),
                                     ("tmdb", "read_token", "TMDB read token")):
            field = self.api_fields[provider, key] = _secret()
            form.addRow(label, field)
        layout.addLayout(form)
        self.health = _table(layout, [
            ("provider", "Provider"), ("last_ok", "Last success", _date), ("last_error", "Last error", _date),
            ("requests", "Requests"), ("consecutive_errors", "Consecutive errors"),
            ("disabled_until", "Disabled until", _date), ("last_error_msg", "Error"),
        ], "Provider health")
        disclosure = QTextBrowser()
        disclosure.setPlainText("What providers receive\n\n" + "\n\n".join(
            f"{name.upper()} — {description}" for name, description in PROVIDER_DISCLOSURE.items()
        ))
        layout.addWidget(disclosure, 1)
        self.progress = _progress(self, layout)
        self.running = False

    def activate(self):
        settings = self.core.settings.providers
        for name, check in self.enabled.items():
            check.setChecked(settings.enabled.get(name, name in ("mal", "tmdb")))
        self.offline.setChecked(settings.offline_only)
        self.cache_days.setValue(settings.cache_days)
        secrets = self.core.secrets.get("providers", {})
        for (provider, key), field in self.api_fields.items():
            field.clear()
            field.setPlaceholderText("Saved • leave blank to keep" if secrets.get(provider, {}).get(key) else "Optional")
        self.reload_health()

    def reload_health(self):
        # Avoid constructing the HTTP client on the GUI thread even for a local health query.
        def health(manager):
            return manager.health()
        run_bg(self, lambda core, progress: self.with_manager(core, health), self.health.src.set_rows)

    @staticmethod
    def with_manager(core, action):
        manager = ProviderManager(core.db, core.settings, secrets=core.secrets)
        try:
            return action(manager)
        finally:
            manager.close()

    def save(self):
        original = self.core.settings.providers
        settings = original.model_copy(deep=True)
        settings.enabled.update({name: check.isChecked() for name, check in self.enabled.items()})
        settings.offline_only = self.offline.isChecked()
        settings.cache_days = self.cache_days.value()
        credentials = {(provider, key): field.text().strip()
                       for (provider, key), field in self.api_fields.items() if field.text().strip()}
        try:
            if credentials:
                secrets = self.core.secrets
                for (provider, key), value in credentials.items():
                    secrets.setdefault("providers", {}).setdefault(provider, {})[key] = value
                save_secrets(secrets, self.core.paths)
            self.core.settings.providers = settings
            self.core.save_settings()
        except OSError as exc:
            self.core.settings.providers = original
            QMessageBox.warning(self, "Save provider settings", str(exc))
            return False
        self.activate()
        self.status("Provider settings saved")
        return True

    def enrich(self):
        if not self.running and self.save():
            self.start("Enriching relevant titles", lambda core, progress: self.with_manager(
                core, lambda manager: manager.enrich_relevant(500, progress=progress)))

    def update_catalog(self):
        if not self.running:
            self.start("Updating offline catalog", lambda core, progress: core.update_catalog(
                progress=lambda i, n: progress(i, n, "Importing catalog")))

    def start(self, label, job):
        self.running = True
        _report_progress(self.progress, 0, 0, label)

        def finish(result=None):
            self.running = False
            self.progress.hide()
            self.reload_health()
            if result is not None:
                self.status(f"{label} finished · {result}")

        run_bg(self, job, finish, lambda *args: _report_progress(self.progress, *args),
               on_error=lambda _msg: finish())


class HistoryPage(Page):
    title = "Operation history"

    def __init__(self, win):
        super().__init__(win)
        layout = _layout(self, "Inspect organization plans and their journal before previewing a rollback.")
        _toolbar(layout, ("Rollback plan…", self.rollback), ("Export manifest…", self.export_manifest))
        self.plans = _table(layout, [
            ("id", "ID"), ("created_at", "Created", _date), ("status", "Status"), ("destination", "Destination"),
            ("strategy", "Strategy"), ("items", "Items"), ("done", "Done"), ("failed", "Failed"),
        ], "Plans")
        self.plans.setColumnWidth(3, 300)
        self.journal = _table(layout, [
            ("id", "ID"), ("op", "Operation"), ("state", "State"), ("source", "Source"),
            ("dest", "Destination"), ("error", "Error"),
        ], "Operation journal")
        self.journal.setColumnWidth(3, 300)
        self.journal.setColumnWidth(4, 300)
        self.plans.selectionModel().currentRowChanged.connect(self.reload_journal)
        self.rolling_back = False

    def activate(self):
        plan = self.plans.current_row()
        rows = _rows(self.core.db, """
            SELECT p.*, coalesce(counts.items, 0) AS items, coalesce(counts.done, 0) AS done,
                   coalesce(counts.failed, 0) AS failed
            FROM plans p LEFT JOIN (
                SELECT plan_id, count(*) AS items, sum(status='done') AS done, sum(status='failed') AS failed
                FROM plan_items GROUP BY plan_id
            ) counts ON counts.plan_id=p.id
            ORDER BY p.id DESC
        """)
        self.plans.src.set_rows(rows)
        if rows:
            i = next((i for i, row in enumerate(rows) if plan and row["id"] == plan["id"]), 0)
            self.plans.selectRow(self.plans.proxy.mapFromSource(self.plans.src.index(i, 0)).row())
        self.reload_journal()

    def reload_journal(self, *_):
        row = self.plans.current_row()
        self.journal.src.set_rows(_rows(self.core.db, "SELECT * FROM op_journal WHERE plan_id=? ORDER BY id",
                                        (row["id"],)) if row else [])

    def export_manifest(self):
        plan = self.plans.current_row()
        if not plan:
            return
        pid = plan["id"]
        filename, _ = QFileDialog.getSaveFileName(self, "Export plan manifest", f"plan-{pid}.json", "JSON (*.json)")
        if not filename:
            return

        def job(core, progress):
            db = core.db
            plan_row = dict(db.one("SELECT * FROM plans WHERE id=?", (pid,)))
            items = _rows(db, "SELECT * FROM plan_items WHERE plan_id=? ORDER BY id", (pid,))
            journal = _rows(db, "SELECT * FROM op_journal WHERE plan_id=? ORDER BY id", (pid,))
            manifest = {"plan": plan_row, "items": items, "journal": journal}
            Path(filename).write_text(json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
            return filename

        run_bg(self, job, lambda path: self.status(f"Exported {path}"))

    def rollback(self):
        from ..fsops import rollback

        plan = self.plans.current_row()
        if not plan or plan["status"] == "applying" or self.rolling_back:
            return
        pid = plan["id"]
        self.rolling_back = True
        central = self.win.centralWidget()

        def error(_msg):
            self.rolling_back = False
            central.setEnabled(True)
            self.activate()

        def apply(core, progress):
            if core.db.scalar("SELECT status FROM plans WHERE id=?", (pid,)) == "applying":
                raise ValueError("This plan is currently being applied.")
            result = rollback(core.db, plan_id=pid)
            if result.rolled_back or result.failed:
                with core.db.tx():
                    core.db.execute("""
                        UPDATE plan_items SET status='rolled_back' WHERE plan_id=? AND status='done'
                        AND EXISTS (SELECT 1 FROM op_journal j
                                    WHERE j.plan_item_id=plan_items.id AND j.state='rolled_back')
                        AND NOT EXISTS (SELECT 1 FROM op_journal j WHERE j.plan_item_id=plan_items.id
                                        AND j.state IN ('committed','rollback_failed'))
                    """, (pid,))
                    pending = core.db.scalar("""
                        SELECT EXISTS (SELECT 1 FROM op_journal WHERE plan_id=?
                                       AND state IN ('committed','rollback_failed'))
                        OR EXISTS (SELECT 1 FROM plan_items WHERE plan_id=? AND status='done'
                                   AND operation!='catalog')
                    """, (pid, pid))
                    core.db.execute("UPDATE plans SET status=? WHERE id=?", ("partial" if pending else "rolled_back", pid))
            core.organizer().refresh_media_ignores()
            return result

        def done(result):
            self.rolling_back = False
            central.setEnabled(True)
            self.activate()
            self.status(f"Rollback finished · {result.rolled_back} reversed · {result.failed} failed")

        def preview(result):
            if not result.messages:
                self.rolling_back = False
                self.status("This plan has no committed journal operations to roll back.")
                return
            dialog, form = _dialog(self, f"Rollback preview for plan #{pid}")
            dialog.resize(800, 420)
            message = QTextBrowser()
            message.setPlainText("\n".join(result.messages))
            form.addRow(QLabel("Dry run. A directory may become empty as earlier journal operations are reversed."))
            form.addRow(message)
            if dialog.exec() and confirm(self, "Confirm rollback", f"Reverse the eligible operations for plan #{pid}?"):
                central.setEnabled(False)
                run_bg(self, apply, done, on_error=error)
            else:
                self.rolling_back = False

        run_bg(self, lambda core, progress: rollback(core.db, plan_id=pid, dry_run=True), preview, on_error=error)


class SettingsPage(Page):
    title = "Settings"

    def __init__(self, win):
        super().__init__(win)
        layout = _layout(self, "Set library policies, paths, player behavior, and desktop preferences.")
        _toolbar(layout, ("Save settings", self.save), ("Back up database", self.backup),
                 ("Restore database…", self.restore), ("Export complete backup", self.export_backup))
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        layout.addWidget(scroll, 1)
        panel = QWidget()
        scroll.setWidget(panel)
        body = QVBoxLayout(panel)
        form = QFormLayout()
        body.addLayout(form)
        self.title_language = _combo(TITLE_LANGUAGES)
        form.addRow("Title language", self.title_language)
        self.classification = {}
        for field, label in CLASS_FIELDS.items():
            check = self.classification[field] = QCheckBox()
            form.addRow(label, check)
        for field in ("confirmed_threshold", "probable_threshold", "uncertain_threshold"):
            spin = self.classification[field] = QDoubleSpinBox()
            spin.setDecimals(3)
            spin.setRange(0, 1)
            spin.setSingleStep(0.05)
            form.addRow(field.replace("_", " ").capitalize(), spin)
        self.destination, self.template = QLineEdit(), QLineEdit()
        self.strategy, self.naming = _combo(STRATEGIES), _combo(["plain", "jellyfin", "plex", "kodi"])
        self.rename_files, self.verify_hash = QCheckBox(), QCheckBox()
        form.addRow("Library destination", _directory_field(self, self.destination, "Choose library destination"))
        form.addRow("Organization template", self.template)
        form.addRow("File operation", self.strategy)
        form.addRow("Rename files", self.rename_files)
        form.addRow("Verify file hashes", self.verify_hash)
        form.addRow("Naming convention", self.naming)
        self.automation_mode = _combo(["manual", "scan_only", "auto_hardlink", "auto_nondestructive", "auto_relocate"])
        form.addRow("Automation mode", self.automation_mode)
        warning = QLabel("Automatic organization is off by default. Enable rules only for directories you want managed.")
        warning.setWordWrap(True)
        warning.setStyleSheet("color:#f0d070")
        form.addRow(warning)
        self.player = QLineEdit()
        self.ai_enabled, self.ai_endpoint, self.ai_model = QCheckBox(), QLineEdit(), QLineEdit()
        self.embedding, self.ai_key = QLineEdit(), _secret()
        self.links = QPlainTextEdit()
        self.links.setPlaceholderText("Name=https://example.com/search?q={title_q}")
        self.links.setMaximumHeight(115)
        self.accent = QLineEdit()
        self.mascot, self.artwork = QCheckBox(), QCheckBox()
        form.addRow("Player command", self.player)
        form.addRow("Enable AI", self.ai_enabled)
        form.addRow("AI endpoint", self.ai_endpoint)
        form.addRow("AI model", self.ai_model)
        form.addRow("Embedding model", self.embedding)
        form.addRow("AI API key", self.ai_key)
        form.addRow("External links (one name=URL per line)", self.links)
        form.addRow("Accent color", self.accent)
        self.dialogue, self.reduced_motion = QCheckBox(), QCheckBox()
        form.addRow("Show Megawan", self.mascot)
        form.addRow("Mascot dialogue", self.dialogue)
        form.addRow("Reduce mascot motion", self.reduced_motion)
        form.addRow("Fetch artwork", self.artwork)
        _toolbar(body, ("Add automation rule…", self.add_rule), ("Remove selected rules…", self.remove_rules))
        self.rules = _table(body, [
            ("source", "Source"), ("destination", "Destination"), ("operation", "Operation"),
            ("min_confidence", "Minimum confidence"), ("require_completed", "Require completed", _yes),
            ("enabled", "Enabled", _yes),
        ], "Automation rules")
        self.rules.setMinimumHeight(155)
        _toolbar(body, ("Add library root…", self.add_root), ("Remove selected roots…", self.remove_roots))
        self.roots = _table(body, [("path", "Path"), ("kind", "Kind"), ("enabled", "Enabled", _yes)], "Library roots")
        self.roots.setMinimumHeight(155)
        self.roots.setColumnWidth(0, 400)

    def activate(self):
        settings = self.core.settings
        self.title_language.setCurrentText(settings.title_language)
        for field, widget in self.classification.items():
            value = getattr(settings.classification, field)
            if isinstance(widget, QCheckBox):
                widget.setChecked(value)
            else:
                widget.setValue(value)
        org = settings.organization
        self.destination.setText(org.destination or "")
        self.template.setText(org.template)
        self.strategy.setCurrentText(org.strategy)
        self.naming.setCurrentText(org.naming_convention)
        self.rename_files.setChecked(org.rename_files)
        self.verify_hash.setChecked(org.verify_hash)
        self.automation_mode.setCurrentText(settings.automation_mode)
        self.player.setText(shlex.join(settings.player.command))
        self.ai_enabled.setChecked(settings.ai.enabled)
        self.ai_endpoint.setText(settings.ai.endpoint)
        self.ai_model.setText(settings.ai.model)
        self.embedding.setText(settings.ai.embedding_model)
        self.ai_key.clear()
        self.ai_key.setPlaceholderText("Saved • leave blank to keep" if self.core.secrets.get("ai", {}).get("api_key")
                                       else "Optional")
        self.links.setPlainText("\n".join(f"{key}={val}" for key, val in settings.external_links.items()))
        self.accent.setText(settings.gui_theme_accent)
        self.mascot.setChecked(settings.show_mascot)
        self.dialogue.setChecked(settings.mascot_dialogue)
        self.reduced_motion.setChecked(settings.reduced_motion)
        self.artwork.setChecked(settings.fetch_artwork)
        self.rules.src.set_rows([dict(rule.model_dump(), id=i) for i, rule in enumerate(settings.automation_rules)])
        self.reload_roots()

    def save(self):
        from ..organize.templates import PRESETS

        settings = self.core.settings
        original = settings.model_copy(deep=True)
        try:
            command = shlex.split(self.player.text())
            links = {}
            for line in self.links.toPlainText().splitlines():
                if line.strip():
                    name, _, url = line.partition("=")
                    if not name.strip() or not url.strip():
                        raise ValueError("External links must use one name=URL per line.")
                    links[name.strip()] = url.strip()
            template = self.template.text().strip()
            if errors := validate_template(PRESETS.get(template, template)):
                raise ValueError("\n".join(errors))
            accent = self.accent.text().strip() or PINK
            color = QColor(accent)
            if not color.isValid():
                raise ValueError("Enter a valid accent color, such as #f4a7c3.")
            thresholds = [self.classification[name].value() for name in
                          ("confirmed_threshold", "probable_threshold", "uncertain_threshold")]
            if thresholds != sorted(thresholds, reverse=True):
                raise ValueError("Confidence thresholds must be in descending order.")
            rules = [AutomationRule.model_validate(row) for row in self.rules.src.rows]
            if key := self.ai_key.text().strip():
                secrets = self.core.secrets
                secrets.setdefault("ai", {})["api_key"] = key
                save_secrets(secrets, self.core.paths)
            settings.title_language = self.title_language.currentText()
            for field, widget in self.classification.items():
                setattr(settings.classification, field, widget.isChecked() if isinstance(widget, QCheckBox)
                        else widget.value())
            settings.organization.destination = self.destination.text().strip() or None
            settings.organization.template = template
            settings.organization.strategy = self.strategy.currentText()
            settings.organization.naming_convention = self.naming.currentText()
            settings.organization.rename_files = self.rename_files.isChecked()
            settings.organization.verify_hash = self.verify_hash.isChecked()
            settings.automation_mode = self.automation_mode.currentText()
            settings.automation_rules = rules
            settings.player.command = command
            settings.ai.enabled = self.ai_enabled.isChecked()
            settings.ai.endpoint = self.ai_endpoint.text().strip()
            settings.ai.model = self.ai_model.text().strip()
            settings.ai.embedding_model = self.embedding.text().strip()
            settings.external_links = links
            settings.gui_theme_accent = color.name()
            settings.show_mascot = self.mascot.isChecked()
            settings.mascot_dialogue = self.dialogue.isChecked()
            settings.reduced_motion = self.reduced_motion.isChecked()
            settings.fetch_artwork = self.artwork.isChecked()
            self.core.save_settings()
        except (ValueError, OSError) as exc:
            self.core._settings = original
            QMessageBox.warning(self, "Save settings", str(exc))
            return
        self.win.companion.configure()
        self.win.art.enabled = settings.fetch_artwork
        QApplication.instance().setStyleSheet(stylesheet(settings.gui_theme_accent))
        self.ai_key.clear()
        if self.core.secrets.get("ai", {}).get("api_key"):
            self.ai_key.setPlaceholderText("Saved • leave blank to keep")
        self.status("Settings saved")
        if settings.classification != original.classification and confirm(
                self, "Reclassify now", "Apply the updated classification policy to previously scanned releases?"):
            run_bg(self, lambda core, progress: core.scanner().reclassify(),
                   lambda count: self.status(f"Reclassified {count} releases"))

    def add_rule(self):
        dialog, form = _dialog(self, "Add automation rule")
        source, destination = QLineEdit(), QLineEdit()
        operation = _combo(["hardlink", "reflink", "copy", "symlink"])
        confidence = _combo(["confirmed", "probable"])
        completed, enabled = QCheckBox(), QCheckBox()
        completed.setChecked(True)
        form.addRow("Source", _directory_field(dialog, source, "Choose source"))
        form.addRow("Destination", _directory_field(dialog, destination, "Choose destination"))
        form.addRow("Operation", operation)
        form.addRow("Minimum confidence", confidence)
        form.addRow("Require completed torrent", completed)
        form.addRow("Enabled", enabled)
        while dialog.exec():
            if not source.text().strip() or not destination.text().strip():
                QMessageBox.warning(dialog, "Add automation rule", "Enter both source and destination paths.")
                continue
            rule = AutomationRule(source=source.text().strip(), destination=destination.text().strip(),
                                  operation=operation.currentText(), min_confidence=confidence.currentText(),
                                  require_completed=completed.isChecked(), enabled=enabled.isChecked())
            next_id = max((row["id"] for row in self.rules.src.rows), default=-1) + 1
            self.rules.src.set_rows([*self.rules.src.rows, dict(rule.model_dump(), id=next_id)])
            break

    def remove_rules(self):
        ids = set(_selected(self.rules))
        if ids and confirm(self, "Remove automation rules", f"Remove {len(ids)} selected rules when settings are saved?"):
            self.rules.src.set_rows([row for row in self.rules.src.rows if row["id"] not in ids])

    def reload_roots(self):
        self.roots.src.set_rows(self.core.scanner().roots())

    def add_root(self):
        path = QFileDialog.getExistingDirectory(self, "Choose a library root")
        if not path:
            return
        kind, ok = QInputDialog.getItem(self, "Library root", "Directory kind", ROOT_KINDS, 0, False)
        if ok:
            run_bg(self, lambda core, progress: core.scanner().add_root(path, kind), lambda _id: self.reload_roots())

    def remove_roots(self):
        ids = _selected(self.roots)
        if not ids or not confirm(self, "Remove roots", f"Remove {len(ids)} roots and their scan records from the database?"):
            return

        def job(core, progress):
            scanner = core.scanner()
            with core.db.tx():
                for root_id in ids:
                    scanner.remove_root(root_id)
        run_bg(self, job, lambda _result: self.reload_roots())

    def backup(self):
        from ..db import backup_db

        run_bg(self, lambda core, progress: backup_db(core.db, core.paths),
               lambda path: self.status(f"Database backup saved to {path}"))

    def restore(self):
        from ..db import restore_db

        filename, _ = QFileDialog.getOpenFileName(self, "Restore database backup", str(self.core.paths.backup_dir),
                                                   "SQLite backups (*.sqlite3 *.db);;All files (*)")
        if not filename or not confirm(self, "Restore database", "Replace the current database with this backup?"):
            return
        if QThreadPool.globalInstance().activeThreadCount():
            QMessageBox.information(self, "Restore database", "Wait for active background jobs to finish first.")
            return
        paths = self.core.paths
        central = self.win.centralWidget()
        central.setEnabled(False)
        self.core.db.close()
        self.core.__dict__.pop("db", None)
        self.core.__dict__.pop("library", None)

        def job(core, progress):
            backup = Path(filename).resolve()
            if backup == paths.db_file.resolve():
                raise ValueError("Select a backup file other than the current database.")
            conn = sqlite3.connect(backup.as_uri() + "?mode=ro", uri=True)
            try:
                tables = {name for (name,) in conn.execute("SELECT name FROM sqlite_schema WHERE type='table'")}
                if not {"anime", "library_roots", "user_anime", "plans"}.issubset(tables):
                    raise ValueError("The selected file is not an AnimeHound database backup.")
                if conn.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                    raise ValueError("The selected database did not pass SQLite's integrity check.")
            finally:
                conn.close()
            return restore_db(backup, paths)

        def finish(path=None):
            central.setEnabled(True)
            self.reload_roots()
            if path:
                self.status(f"Restored database at {path}")

        run_bg(self, job, finish, on_error=lambda _msg: finish())

    def export_backup(self):
        from ..exports.service import export

        run_bg(self, lambda core, progress: export(core, "backup", "json"),
               lambda path: self.status(f"Complete backup saved to {path}"))
