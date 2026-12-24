"""Core GUI pages: dashboard, library, review, organize, recommendations."""

from __future__ import annotations

from html import escape as _h  # titles / file names / tags are untrusted text

import json
import os
import webbrowser

from PySide6.QtCore import QSize, Qt, QTimer
from PySide6.QtGui import QIcon, QPixmap
from PySide6.QtWidgets import (QAbstractItemView, QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFileDialog,
                               QFormLayout, QGridLayout, QHBoxLayout, QInputDialog, QLabel, QLineEdit, QListView,
                               QMenu, QMessageBox, QProgressBar, QPushButton, QSpinBox, QSplitter, QStackedWidget,
                               QTextBrowser, QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget)

from .common import (pop_label, LAV, MINT, MUTED, PEACH, PINK, DictTableModel, TableView, add_shortcut, button, confirm,
                     header, human, run_bg)
from .downloads import GetDialog

STATUS_COLORS = {"anime": MINT, "probable": PEACH, "uncertain": "#f0d070", "non_anime": "#888899",
                 "ignored": "#666677", "approved": MINT, "done": MINT, "blocked": "#e57373", "failed": "#e57373",
                 "rejected": "#777788", "skipped": "#777788", "accepted": MINT, "watchlist": LAV}


RATING_COLORS = {1: "#e06c75", 2: "#e06c75", 3: "#e5866b", 4: "#e5a06b", 5: "#e5c07b", 6: "#d7d27a",
                 7: "#b5d67a", 8: "#98c379", 9: "#7fd6b5", 10: "#f4a7c3"}


def rating_stars(v) -> str:
    """7 -> '★★★½☆  7' (five stars, halves for odd scores)."""
    if v is None:
        return ""
    n = max(0, min(10, round(float(v))))
    return "★" * (n // 2) + ("½" if n % 2 else "") + "☆" * (5 - n // 2 - n % 2) + f"  {float(v):g}"


def rating_color(v):
    return None if v is None else RATING_COLORS.get(max(1, min(10, round(float(v)))))


class Page(QWidget):
    title = "Page"

    def __init__(self, win):
        super().__init__()
        self.win = win

    @property
    def core(self):
        return self.win.core

    def activate(self) -> None:  # called when shown
        pass

    def status(self, msg: str) -> None:
        self.win.statusBar().showMessage(msg, 8000)


# ---------------------------------------------------------------------------
class CatalogSearchDialog(QDialog):
    def __init__(self, parent, core, query: str):
        super().__init__(parent)
        self.setWindowTitle("Find anime in catalog")
        self.resize(720, 480)
        self.core = core
        self.chosen: int | None = None
        lay = QVBoxLayout(self)
        self.q = QLineEdit(query)
        self.q.returnPressed.connect(self.search)
        lay.addWidget(self.q)
        self.model = DictTableModel([("id", "ID"), ("title", "Title"), ("year", "Year"), ("format", "Format"),
                                     ("score", "Match", lambda v, r: f"{v:.2f}")])
        self.view = TableView(self.model)
        self.view.setSelectionMode(QAbstractItemView.SingleSelection)
        self.view.doubleClicked.connect(self.accept_sel)
        lay.addWidget(self.view)
        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        bb.accepted.connect(self.accept_sel)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)
        self.search()

    def search(self) -> None:
        self.model.set_rows(self.core.library.search_catalog(self.q.text(), 40))
        self.view.autosize()
        self.view.selectRow(0)

    def accept_sel(self, *_):
        r = self.view.current_row()
        if r:
            self.chosen = r["id"]
            self.accept()


class EpisodeDialog(QDialog):
    """Pick episodes to play; toggle watched; extras on request."""

    def __init__(self, parent, core, anime_id: int, title: str):
        super().__init__(parent)
        self.core, self.anime_id = core, anime_id
        self.setWindowTitle(f"Episodes — {title}")
        self.resize(900, 560)
        lay = QVBoxLayout(self)
        lay.addWidget(QLabel(f"<b style='color:{PINK}'>{title}</b> — double-click to play · episodes are marked "
                             "watched after 90% in mpv"))
        self.extras = QCheckBox("show extras / bonus")
        self.extras.toggled.connect(self.reload)
        lay.addWidget(self.extras)
        self.model = DictTableModel([("ep", "Ep"), ("watched", "✓", lambda v, r: "✓" if v else ""),
                                     ("file", "File"), ("release", "Release")])
        self.view = TableView(self.model)
        self.view.doubleClicked.connect(lambda *_: self.play_sel())
        lay.addWidget(self.view, 1)
        row = QHBoxLayout()
        row.addWidget(button("Play selected", self.play_sel, primary=True))
        row.addWidget(button("Play from here", self.play_from))
        row.addWidget(button("Toggle watched", self.toggle_watched))
        row.addStretch(1)
        row.addWidget(button("Close", self.accept))
        lay.addLayout(row)
        self.reload()

    def reload(self, *_):
        from ..library.media import episode_files, next_unwatched
        files = episode_files(self.core.db, self.anime_id, include_extras=self.extras.isChecked())
        for f in files:
            f["ep"] = "extra" if f["is_extra"] else (f"{f['episode']:g}" if f["episode"] is not None else "?")
            f["file"] = os.path.basename(f["path"])
        cur = self.view.currentIndex().row()
        self.model.set_rows(files)
        self.view.setColumnWidth(2, 520)
        nxt = next_unwatched(self.core.db, self.anime_id)
        idx = next((i for i, f in enumerate(files) if nxt and f["id"] == nxt["id"]), 0)
        if files:
            self.view.selectRow(cur if 0 <= cur < len(files) else idx)

    def _play(self, files):
        from ..library.media import PlayerSession, mark_watched_by_path
        paths = self.core.paths

        def watched(p):
            from ..core import App as Core
            c = Core(paths=paths)
            mark_watched_by_path(c.db, p)
            c.db.close()
        try:
            PlayerSession(self.core.settings, on_watched=watched).play([f["path"] for f in files])
        except (OSError, ValueError) as e:
            QMessageBox.warning(self, "Player", str(e))

    def play_sel(self):
        rows = self.view.selected_rows()
        if rows:
            self._play(rows)

    def play_from(self):
        r = self.view.current_row()
        if r:
            files = self.model.rows
            i = files.index(r)
            self._play([f for f in files[i:] if f["is_extra"] == r["is_extra"]])

    def toggle_watched(self):
        for r in self.view.selected_rows():
            if not r["is_extra"] and r["episode"] is not None:
                self.core.library.mark_episode(self.anime_id, r["episode"], not r["watched"])
        self.reload()


# ---------------------------------------------------------------------------
class DashboardPage(Page):
    title = "Dashboard"

    def __init__(self, win):
        super().__init__(win)
        lay = QVBoxLayout(self)
        top = QHBoxLayout()
        top.addWidget(header("AnimeHound", "Your anime library, safely organized — and a discovery engine that "
                                           "explains itself."), 1)
        lay.addLayout(top)
        self.cards = QGridLayout()
        lay.addLayout(self.cards)
        btns = QHBoxLayout()
        btns.addWidget(button("Scan all roots", self.scan, primary=True))
        btns.addWidget(button("Add directory…", self.add_root))
        btns.addWidget(button("Update catalog", self.update_catalog))
        btns.addWidget(button("Setup wizard", lambda: win.run_wizard()))
        btns.addStretch(1)
        lay.addLayout(btns)
        self.progress = QProgressBar()
        self.progress.setVisible(False)
        lay.addWidget(self.progress)
        self.log = QTextBrowser()
        lay.addWidget(self.log, 1)
        self._card_labels: dict[str, QLabel] = {}

    def card(self, key: str, row: int, col: int) -> QLabel:
        if key not in self._card_labels:
            l = QLabel()
            l.setObjectName("card")
            l.setTextFormat(Qt.RichText)
            self.cards.addWidget(l, row, col)
            self._card_labels[key] = l
        return self._card_labels[key]

    def activate(self) -> None:
        s = self.core.library.stats()
        bc = s["by_class"]
        self.card("lib", 0, 0).setText(f"<b style='color:{PINK};font-size:20pt'>{s['library_anime']}</b><br>anime in library"
                                       f"<br><span style='color:{MUTED}'>{s['rated']} rated</span>")
        self.card("rel", 0, 1).setText(f"<b style='color:{MINT};font-size:20pt'>{s['releases']}</b><br>releases scanned<br>"
                                       f"<span style='color:{MUTED}'>" + ", ".join(f"{k} {v}" for k, v in sorted(bc.items()))
                                       + "</span>")
        self.card("rev", 0, 2).setText(f"<b style='color:{PEACH};font-size:20pt'>{s['review_pending']}</b><br>need review"
                                       f"<br><span style='color:{MUTED}'>{s['unavailable']} unavailable</span>")
        self.card("cat", 0, 3).setText(f"<b style='color:{LAV};font-size:20pt'>{s['catalog']:,}</b><br>catalog entries"
                                       f"<br><span style='color:{MUTED}'>offline db "
                                       f"{self.core.db.kv_get('catalog.offline_db.last_update', 'not imported')}</span>")
        roots = self.core.scanner().roots()
        self.log.setHtml("<b>Library roots</b><br>" + ("<br>".join(f"{r['kind']}: {_h(r['path'])}" for r in roots) or
                                                       "<i>none yet — add a torrent directory to begin</i>"))
        rec = self.core.db.kv_get("recovery.last_messages")
        if rec:
            self.log.append("<br><b>Crash recovery</b><br>" + "<br>".join(rec))

    def add_root(self) -> None:
        d = QFileDialog.getExistingDirectory(self, "Choose a torrent or media directory")
        if not d:
            return
        kind, ok = QInputDialog.getItem(self, "Directory kind", "This directory contains:",
                                        ["torrent", "media", "incoming", "library"], 0, False)
        if ok:
            self.core.scanner().add_root(d, kind)
            self.activate()

    def scan(self) -> None:
        self.progress.setVisible(True)
        self.progress.setRange(0, 0)

        def job(core, progress):
            if not core.catalog_ready():
                progress(0, 0, "importing catalog")
                core.ensure_catalog()
            if core.settings.torrent_clients:
                core.torrents().sync()
            _, st = core.scanner().scan(progress=lambda i, n, name: progress(i, n, name))
            if core.settings.torrent_clients:
                core.torrents().link_releases()
            return st

        def prog(i, n, msg):
            if n:
                self.progress.setRange(0, n)
                self.progress.setValue(i)
            self.progress.setFormat(f"%v/%m  {msg[:50]}")

        def done(st):
            self.progress.setVisible(False)
            self.log.append(f"<b>Scan finished</b>: {st.releases_seen} releases ({st.releases_new} new) — {st.by_class}")
            for u in st.roots_unavailable:
                self.log.append(f"<span style='color:#f0d070'>unavailable: {u} (kept, marked unavailable)</span>")
            self.activate()
        run_bg(self, job, done, prog)

    def update_catalog(self) -> None:
        self.progress.setVisible(True)
        self.progress.setRange(0, 0)

        def done(st):
            self.progress.setVisible(False)
            self.log.append(f"<b>Catalog imported</b>: {st}")
            self.activate()
        run_bg(self, lambda core, p: core.update_catalog(progress=lambda i, n: p(i, n, "catalog")), done,
               lambda i, n, m: (self.progress.setRange(0, n), self.progress.setValue(i)) if n else None)


# ---------------------------------------------------------------------------
class LibraryPage(Page):
    title = "Library"

    def __init__(self, win):
        super().__init__(win)
        from ..library import EntryFilter  # noqa: F401
        lay = QVBoxLayout(self)
        lay.addWidget(header("Library", "Space/ctrl/shift to multi-select · 1–9,0 rate · F favourite · W completed · "
                                        "P plan · D dropped · Shift+D download · T tag · E / double-click episodes · "
                                        "O open folder · ctrl+P play next"))
        bar = QHBoxLayout()
        self.search = QLineEdit()
        self.search.setPlaceholderText("Fuzzy search titles (any language)…")
        self.search.textChanged.connect(lambda: self.timer.start())
        bar.addWidget(self.search, 1)
        self.status_f = QComboBox()
        self.status_f.addItems(["all", "unwatched", "watching", "completed", "on_hold", "dropped", "plan_to_watch"])
        self.status_f.currentTextChanged.connect(self.reload)
        bar.addWidget(self.status_f)
        self.view_mode = QComboBox()
        self.view_mode.addItems(["Table", "Covers"])
        self.view_mode.currentIndexChanged.connect(lambda i: self.stack.setCurrentIndex(i))
        bar.addWidget(self.view_mode)
        for text, fn in (("Rate…", self.rate_dialog), ("Tag…", lambda: self.tag(1)), ("★", self.fav),
                         ("Completed", lambda: self.set_status("completed")), ("Plan", lambda: self.set_status("plan_to_watch"))):
            bar.addWidget(button(text, fn))
        lay.addLayout(bar)
        self.timer = QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.setInterval(200)
        self.timer.timeout.connect(self.reload)
        split = QSplitter()
        self.model = DictTableModel([
            ("title", "Title"), ("year", "Year"), ("format", "Format"), ("episodes", "Eps"),
            ("status", "Status"), ("favorite", "★", lambda v, r: "★" if v else ""),
            ("rating", "Rating", lambda v, r: rating_stars(v)), ("tags", "Tags"),
            ("n_releases", "Releases"), ("bytes", "Size", lambda v, r: human(v) if v else "")])
        self.model.icon_fn = lambda r: self._icon(r, QSize(28, 40))
        self.model.color_fn = lambda r, k: rating_color(r.get("rating")) if k == "rating" else (
            PEACH if k == "favorite" else None)
        self.table = TableView(self.model)
        self.table.setIconSize(QSize(28, 40))
        self.table.verticalHeader().setDefaultSectionSize(44)
        self.table.selectionModel().currentRowChanged.connect(self.show_details)
        self.table.customContextMenuRequested.connect(self.context_menu)
        self.table.doubleClicked.connect(lambda *_: self.episodes())
        self.grid = QListView()
        self.grid.setViewMode(QListView.IconMode)
        self.grid.setIconSize(QSize(120, 170))
        self.grid.setGridSize(QSize(140, 220))
        self.grid.setResizeMode(QListView.Adjust)
        self.grid.setUniformItemSizes(True)
        self.grid.setWordWrap(True)
        self.grid.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.grid.setModel(self.table.proxy)
        self.grid.setSelectionModel(self.table.selectionModel())
        self.stack = QStackedWidget()
        self.stack.addWidget(self.table)
        self.stack.addWidget(self.grid)
        split.addWidget(self.stack)
        self.detail = QTextBrowser()
        self.detail.setOpenExternalLinks(True)
        split.addWidget(self.detail)
        split.setSizes([900, 420])
        lay.addWidget(split, 1)
        for d in range(10):
            add_shortcut(self, str(d), lambda d=d: self.rate(10 if d == 0 else d))
        add_shortcut(self, "-", lambda: self.rate(None))
        add_shortcut(self, "F", self.fav)
        add_shortcut(self, "W", lambda: self.set_status("completed"))
        add_shortcut(self, "P", lambda: self.set_status("plan_to_watch"))
        add_shortcut(self, "D", lambda: self.set_status("dropped"))
        add_shortcut(self, "Shift+D", self.download)
        add_shortcut(self, "T", lambda: self.tag(1))
        add_shortcut(self, "Shift+T", lambda: self.tag(-1))
        add_shortcut(self, "O", self.open_folder)
        add_shortcut(self, "Ctrl+P", self.play)
        add_shortcut(self, "E", self.episodes)
        add_shortcut(self, "Ctrl+F", lambda: self.search.setFocus())
        win.art.updated.connect(lambda: self.table.viewport().update() or self.grid.viewport().update())

    def _icon(self, r, size):
        pm = self.win.art.get(r.get("thumbnail_url") or r.get("picture_url"), size)
        return QIcon(pm) if pm else None

    def activate(self) -> None:
        self.reload()

    def reload(self) -> None:
        from ..library import EntryFilter
        st = self.status_f.currentText()
        text = self.search.text().strip() or None
        rows = self.core.library.entries(EntryFilter(text=text, status=None if st == "all" else st))
        if text and not rows:
            ids = {r["id"] for r in self.core.library.search_catalog(text, 40)}
            rows = [r for r in self.core.library.entries(EntryFilter(status=None if st == "all" else st))
                    if r["id"] in ids]
        tags = {r[0]: r[1] for r in self.core.db.query(
            "SELECT u.anime_id, group_concat(CASE WHEN u.polarity<0 THEN '−' ELSE '' END || t.name, ', ') "
            "FROM user_tags u JOIN tags t ON t.id=u.tag_id GROUP BY 1")}
        for r in rows:
            r["tags"] = tags.get(r["id"], "")
        sel = {r["id"] for r in self.table.selected_rows()}
        self.model.set_rows(rows)
        self.table.setColumnWidth(0, 360)
        for i, r in enumerate(rows):
            if r["id"] in sel:
                self.table.selectRow(self.table.proxy.mapFromSource(self.model.index(i, 0)).row())
        self.status(f"{len(rows)} entries")

    def ids(self) -> list[int]:
        rows = self.table.selected_rows() or ([self.table.current_row()] if self.table.current_row() else [])
        return [r["id"] for r in rows]

    def rate(self, v) -> None:
        ids = self.ids()
        if ids:
            self.core.library.set_rating(ids, v)
            self.status(f"{rating_stars(v) if v is not None else 'rating cleared'}   — {len(ids)} anime")
            self.reload()
            self.show_details()

    def rate_dialog(self) -> None:
        v, ok = QInputDialog.getDouble(self, "Rate", "Rating (0–10):", 8, 0, 10, 1)
        if ok:
            self.rate(v)

    def fav(self) -> None:
        ids = self.ids()
        if ids:
            cur = self.core.db.scalar("SELECT favorite FROM user_anime WHERE anime_id=?", (ids[0],))
            self.core.library.set_favorite(ids, not cur)
            self.reload()

    def set_status(self, st) -> None:
        ids = self.ids()
        if ids:
            self.core.library.set_status(ids, st)
            self.reload()

    def tag(self, polarity: int) -> None:
        ids = self.ids()
        if not ids:
            return
        lib = self.core.library
        lib.ensure_starter_tags()
        names = [t["name"] for t in lib.tags("personal")]
        text, ok = QInputDialog.getItem(self, "Negative tag" if polarity < 0 else "Tag",
                                        f"Tag(s) for {len(ids)} anime (comma-separated, new tags allowed):",
                                        names, 0, True)
        if ok and text.strip():
            for n in [x.strip() for x in text.split(",") if x.strip()]:
                lib.tag(ids, lib.create_tag(n), polarity)
            self.reload()

    def open_folder(self) -> None:
        r = self.table.current_row()
        if not r:
            return
        rel = self.core.db.one("SELECT path, is_dir FROM release_effective WHERE eff_anime_id=? AND status='present' "
                               "LIMIT 1", (r["id"],))
        if rel:
            from ..library.media import open_folder
            open_folder(rel["path"] if rel["is_dir"] else os.path.dirname(rel["path"]))

    def play(self) -> None:
        r = self.table.current_row()
        if not r:
            return
        from ..library.media import PlayerSession, mark_watched_by_path, next_unwatched
        f = next_unwatched(self.core.db, r["id"])
        if not f:
            self.status("no playable unwatched episode")
            return
        paths = self.core.paths

        def watched(p):
            from ..core import App as Core
            c = Core(paths=paths)
            mark_watched_by_path(c.db, p)
            c.db.close()
        try:
            PlayerSession(self.core.settings, on_watched=watched).play([f["path"]])
            self.status(f"playing episode {f['episode'] or '?'} (marked watched only after 90% in mpv)")
        except (OSError, ValueError) as e:
            QMessageBox.warning(self, "Player", str(e))

    def episodes(self) -> None:
        r = self.table.current_row()
        if r:
            EpisodeDialog(self, self.core, r["id"], r["title"]).exec()
            self.reload()

    def download(self) -> None:
        row = self.table.current_row()
        if row:
            GetDialog(self, self.core, row["id"], row["title"]).exec()

    def context_menu(self, pos) -> None:
        m = QMenu(self)
        m.addAction("Episodes…", self.episodes)
        m.addAction("Play next episode", self.play)
        m.addAction("Open folder", self.open_folder)
        m.addAction("Download…", self.download)
        m.addSeparator()
        rm = m.addMenu("Rate")
        for v in (10, 9, 8, 7, 6, 5, 4, 3, 2, 1):
            rm.addAction(str(v), lambda v=v: self.rate(v))
        sm = m.addMenu("Status")
        for s in ("watching", "completed", "on_hold", "dropped", "plan_to_watch"):
            sm.addAction(s, lambda s=s: self.set_status(s))
        m.addAction("Toggle favourite", self.fav)
        m.addAction("Tag…", lambda: self.tag(1))
        m.addAction("Negative tag…", lambda: self.tag(-1))
        m.addAction("Exclude from recommendation training",
                    lambda: self.core.library.set_exclude_training(self.ids(), True))
        m.addAction("More like this →", lambda: self.win.recommend_like(self.ids()))
        m.exec(self.table.viewport().mapToGlobal(pos))

    def show_details(self, *_):
        r = self.table.current_row()
        if not r:
            return
        d = self.core.library.details(r["id"])
        from ..library.collection import completeness
        c = completeness(self.core.db, r["id"])
        u = d["user"]
        links = [f"<a href='{_h(u)}'>{n}</a>" for n, u in self.core.library.external_links(r["id"])]
        from urllib.parse import quote
        for name, tpl in self.core.settings.external_links.items():
            links.append(f"<a href='{tpl.replace('{title_q}', quote(d['title']))}'>{name}</a>")
        miss = (c.get("missing") or c.get("possibly_missing") or []) if c else []
        html = [f"<h2 style='color:{PINK}'>{_h(d['title'])}</h2>",
                f"<div style='color:{MUTED}'>{_h(d.get('title_english') or '')} {_h(d.get('title_japanese') or '')}</div>",
                f"<p>{d['format']} · {d['year'] or '?'} · {d['episodes'] or '?'} eps · aggregate {f"{d['score']:.1f}" if d['score'] else '–'}"
                f" · studios: {_h(', '.join(d['studios'])) or '–'}</p>",
                f"<p>Your rating <b style='color:{rating_color(u.get('rating')) or MUTED};font-size:14pt'>"
                f"{rating_stars(u.get('rating')) or 'not rated (press 1–9, 0 = 10)'}</b> · status "
                f"<b>{u.get('status') or '–'}</b>{' · ★' if u.get('favorite') else ''}</p>",
                f"<p><b>Personal tags</b>: " + (", ".join(("−" if t['polarity'] < 0 else "") + _h(t['name']) +
                                                         ("<i>(suggested)</i>" if not t['confirmed'] else "")
                                                         for t in d['personal_tags']) or "–") + "</p>",
                f"<p style='color:{MUTED}'><b>Provider tags</b>: {_h(', '.join(d['provider_tags'][:25]))}</p>"]
        if c and c.get("expected"):
            html.append(f"<p><b>Episodes</b> {c['present']}/{c['expected']} " +
                        (f"— {'missing' if c['confident'] else 'possibly missing'}: {', '.join(str(int(m)) for m in miss[:20])}"
                         if miss else "✓") + (f"<br><span style='color:{MUTED}'>{'; '.join(c['notes'])}</span>" if c['notes'] else "")
                        + "</p>")
        if d.get("synopsis"):
            html.append(f"<p>{_h(d['synopsis'][:1200])}</p>")
        html.append("<p><b>Files</b><br>" + "<br>".join(
            f"<span style='color:{MUTED}'>{x['status']}</span> {human(x['total_size'])} — {_h(x['path'])}" for x in d["releases"]) + "</p>")
        if d["related"]:
            html.append("<p><b>Related</b><br>" + "<br>".join(
                f"{'✓' if x['owned'] else '·'} {_h(x['title'])} ({x['year'] or '?'}, {x['format']})" for x in d["related"][:15]) + "</p>")
        html.append("<p>" + " · ".join(links) + "</p>")
        self.detail.setHtml("".join(html))


# ---------------------------------------------------------------------------
class ReviewPage(Page):
    title = "Scan & classification review"

    def __init__(self, win):
        super().__init__(win)
        lay = QVBoxLayout(self)
        lay.addWidget(header("Scan & classification review",
                             "A accept · N not anime · I ignore · C change match · E permanent exclusion · "
                             "bulk-select with shift/ctrl. User corrections always survive rescans."))
        bar = QHBoxLayout()
        self.filter = QComboBox()
        self.filter.addItems(["Needs review", "All anime", "Non-anime", "Ignored", "Everything"])
        self.filter.currentIndexChanged.connect(self.reload)
        bar.addWidget(self.filter)
        self.search = QLineEdit()
        self.search.setPlaceholderText("filter…")
        self.search.textChanged.connect(lambda t: self.table.proxy.setFilterFixedString(t))
        bar.addWidget(self.search, 1)
        for t, f in (("Accept (A)", self.accept), ("Accept whole show", self.accept_show),
                     ("Not anime (N)", self.non_anime), ("Ignore (I)", self.ignore),
                     ("Change match… (C)", self.change), ("Exclude permanently (E)", self.exclude),
                     ("Accept all probable", self.accept_probable)):
            bar.addWidget(button(t, f))
        lay.addLayout(bar)
        split = QSplitter()
        self.model = DictTableModel([
            ("name", "Release"), ("eff_class", "Class"),
            ("auto_confidence", "Conf.", lambda v, r: f"{v:.2f}"), ("anime_title", "Identified as"),
            ("anime_year", "Year"), ("auto_category", "Category"), ("torrent_hash", "Torrent", lambda v, r: "yes" if v else ""),
            ("path", "Path")])
        self.model.color_fn = lambda r, k: STATUS_COLORS.get(r["eff_class"]) if k == "eff_class" else None
        self.table = TableView(self.model)
        self.table.selectionModel().currentRowChanged.connect(self.show)
        split.addWidget(self.table)
        self.detail = QTextBrowser()
        split.addWidget(self.detail)
        split.setSizes([950, 380])
        lay.addWidget(split, 1)
        for k, f in (("A", self.accept), ("N", self.non_anime), ("I", self.ignore), ("C", self.change), ("E", self.exclude)):
            add_shortcut(self, k, f)

    def activate(self) -> None:
        self.reload()

    def reload(self) -> None:
        i = self.filter.currentIndex()
        lib = self.core.library
        if i == 0:
            rows = lib.review_queue(states=("needs_review", "pending"), classes=["probable", "uncertain"])
        elif i == 1:
            rows = lib.review_queue(states=(), classes=["anime", "probable"])
        elif i == 2:
            rows = lib.review_queue(states=(), classes=["non_anime"])
        elif i == 3:
            rows = lib.review_queue(states=(), classes=["ignored"])
        else:
            rows = lib.review_queue(states=())
        row = self.table.currentIndex().row()
        self.model.set_rows(rows)
        self.table.autosize(380)
        if rows and row >= 0:  # stay in place (next item) instead of jumping to the top
            self.table.selectRow(min(row, self.table.proxy.rowCount() - 1))
        self.status(f"{len(rows)} releases")

    def ids(self):
        rows = self.table.selected_rows() or ([self.table.current_row()] if self.table.current_row() else [])
        return [r["id"] for r in rows]

    def show(self, *_):
        r = self.table.current_row()
        if not r:
            return
        cands = "".join(f"<li>{c['score']:.2f} — {_h(c['title'])} ({c.get('year') or '?'}, {c.get('format')})</li>"
                        for c in r["candidates"][:6])
        self.detail.setHtml(f"<h3 style='color:{PINK}'>{_h(r['name'])}</h3><p style='color:{MUTED}'>{_h(r['path'])}</p>"
                            f"<p><b>{r['eff_class']}</b> ({r['auto_confidence']:.2f}) · category {r.get('auto_category') or '–'}"
                            f"{' · <b>user corrected</b>' if r.get('user_class') or r.get('user_anime_id') else ''}</p>"
                            "<b>Reasons</b><ul>" + "".join(f"<li>{_h(x)}</li>" for x in r["reasons"]) + "</ul>"
                            f"<b>Candidates</b><ol>{cands or '<li>none</li>'}</ol>")

    def accept(self):
        self.core.library.confirm_releases(self.ids())
        self.reload()

    def accept_show(self):
        """Accept the selection plus every queued release matched to the same title(s)."""
        ids = self.core.library.same_show_queued(self.ids())
        n = self.core.library.confirm_releases(ids)
        self.window().statusBar().showMessage(f"confirmed {n} release(s)", 5000)
        self.reload()

    def accept_probable(self):
        rows = self.core.library.review_queue(classes=["probable"])
        if rows and confirm(self, "Accept", f"Accept {len(rows)} probable matches as anime?"):
            self.core.library.confirm_releases([r["id"] for r in rows])
            self.reload()

    def non_anime(self):
        self.core.library.correct_release(self.ids(), cls="non_anime")
        self.reload()

    def ignore(self):
        self.core.library.correct_release(self.ids(), cls="ignored")
        self.reload()

    def change(self):
        ids = self.ids()
        r = self.table.current_row()
        if not ids or not r:
            return
        q = (json.loads(r["parsed"]).get("title") if r.get("parsed") else None) or r["name"]
        dlg = CatalogSearchDialog(self, self.core, q)
        if dlg.exec() and dlg.chosen:
            self.core.library.correct_release(ids, anime_id=dlg.chosen)
            self.reload()

    def exclude(self):
        rows = self.table.selected_rows()
        if not rows:
            return
        level, ok = QInputDialog.getItem(self, "Permanent exclusion", "Exclude by:",
                                         ["directory / file", "title (all releases of this anime)", "glob pattern",
                                          "regular expression"], 0, False)
        if not ok:
            return
        lib = self.core.library
        if level.startswith("directory"):
            for r in rows:
                lib.add_rule("directory" if r["is_dir"] else "file", r["path"])
        elif level.startswith("title"):
            for r in rows:
                if r["eff_anime_id"]:
                    lib.add_rule("title", str(r["eff_anime_id"]))
        else:
            pat, ok = QInputDialog.getText(self, "Pattern", "Pattern:", text=f"*{rows[0]['name'][:20]}*")
            if not ok or not pat:
                return
            try:
                lib.add_rule("glob" if level.startswith("glob") else "regex", pat)
            except Exception as e:
                QMessageBox.warning(self, "Invalid", str(e))
                return
        self.core.scanner().reclassify()
        self.reload()


# ---------------------------------------------------------------------------
class OrganizePage(Page):
    title = "File organization"

    def __init__(self, win):
        super().__init__(win)
        self.plan_id: int | None = None
        lay = QVBoxLayout(self)
        lay.addWidget(header("File organization",
                             "Plans are dry runs until you approve and apply them. Hardlinks keep seeding torrents "
                             "intact and use no extra space. Every operation is journaled and can be rolled back."))
        form = QHBoxLayout()
        self.dest = QLineEdit(self.core.settings.organization.destination or "")
        self.dest.setPlaceholderText("Anime library destination…")
        form.addWidget(self.dest, 1)
        form.addWidget(button("…", self.pick_dest))
        self.tpl = QComboBox()
        self.tpl.setEditable(True)
        self.tpl.addItems(["title", "preserve", "franchise", "format", "era", "season",
                           "{format}/{title} ({year})", "{decade}/{title} ({year})"])
        self.tpl.setCurrentText(self.core.settings.organization.template)
        form.addWidget(QLabel("Layout"))
        form.addWidget(self.tpl)
        self.strategy = QComboBox()
        self.strategy.addItems(["auto", "hardlink", "reflink", "copy", "symlink", "catalog", "move", "relocate"])
        self.strategy.setCurrentText(self.core.settings.organization.strategy)
        form.addWidget(QLabel("Operation"))
        form.addWidget(self.strategy)
        self.probable = QCheckBox("include probable")
        form.addWidget(self.probable)
        self.rename = QCheckBox("rename files")
        form.addWidget(self.rename)
        form.addWidget(button("Generate plan", self.new_plan, primary=True))
        lay.addLayout(form)
        self.summary = QLabel()
        self.summary.setObjectName("card")
        self.summary.setWordWrap(True)
        lay.addWidget(self.summary)
        acts = QHBoxLayout()
        for t, f, kw in (("Approve safe (hardlink/reflink/symlink)", self.approve_safe, {}),
                         ("Approve ALL…", self.approve_all, {}),
                         ("Approve selected", self.approve_sel, {}), ("Reject selected", self.reject_sel, {}),
                         ("Export manifest…", self.export_manifest, {}),
                         ("Apply approved…", self.apply, {"primary": True}),
                         ("Rollback plan…", self.rollback, {"danger": True})):
            acts.addWidget(button(t, f, **kw))
        acts.addStretch(1)
        self.plan_pick = QComboBox()
        self.plan_pick.currentIndexChanged.connect(self._pick_plan)
        acts.addWidget(QLabel("Plan"))
        acts.addWidget(self.plan_pick)
        lay.addLayout(acts)
        split = QSplitter()
        self.model = DictTableModel([
            ("operation", "Operation"), ("status", "Status"), ("anime_title", "Anime"),
            ("confidence", "Conf.", lambda v, r: f"{v:.2f}" if v is not None else ""),
            ("source_path", "Source"), ("dest_rel", "Destination"), ("size", "Size", lambda v, r: human(v)),
            ("extra_bytes", "Extra", lambda v, r: human(v) if v else "0"), ("torrent_state", "Torrent"),
            ("notes", "Warnings / conflicts")])
        self.model.color_fn = lambda r, k: STATUS_COLORS.get(r["status"]) if k == "status" else (
            "#f0d070" if k == "notes" and r.get("notes") else None)
        self.table = TableView(self.model)
        split.addWidget(self.table)
        trees = QSplitter(Qt.Vertical)
        self.before = QTreeWidget()
        self.before.setHeaderLabel("Before (sources)")
        self.after = QTreeWidget()
        self.after.setHeaderLabel("After (destination)")
        trees.addWidget(self.before)
        trees.addWidget(self.after)
        split.addWidget(trees)
        split.setSizes([950, 380])
        lay.addWidget(split, 1)
        self.progress = QProgressBar()
        self.progress.setVisible(False)
        lay.addWidget(self.progress)

    def activate(self) -> None:
        self.plan_pick.blockSignals(True)
        self.plan_pick.clear()
        for r in self.core.db.query("SELECT id, status, created_at FROM plans ORDER BY id DESC LIMIT 50"):
            self.plan_pick.addItem(f"#{r['id']} ({r['status']})", r["id"])
        if self.plan_id is None:
            self.plan_id = self.plan_pick.itemData(0)
        elif self.plan_pick.findData(self.plan_id) < 0:
            row = self.core.db.one("SELECT status FROM plans WHERE id=?", (self.plan_id,))
            if row:
                self.plan_pick.addItem(f"#{self.plan_id} ({row['status']})", self.plan_id)
            else:
                self.plan_id = self.plan_pick.itemData(0)
        self.plan_pick.setCurrentIndex(self.plan_pick.findData(self.plan_id) if self.plan_id is not None else -1)
        self.plan_pick.blockSignals(False)
        self.reload()

    def _pick_plan(self, i):
        if i >= 0:
            self.plan_id = self.plan_pick.itemData(i)
            self.reload()

    def pick_dest(self):
        d = QFileDialog.getExistingDirectory(self, "Anime library destination", self.dest.text())
        if d:
            self.dest.setText(d)

    def new_plan(self):
        from ..organize.planner import PlanOptions
        dest = self.dest.text().strip()
        if not dest:
            QMessageBox.information(self, "Destination", "Choose a destination directory first.")
            return
        if not os.path.isdir(dest):
            if not confirm(self, "Create", f"{dest} does not exist. Create it?"):
                return
            os.makedirs(dest, exist_ok=True)
        try:
            self.plan_id = self.core.organizer().create_plan(PlanOptions(
                destination=dest, template=self.tpl.currentText(), strategy=self.strategy.currentText(),
                include_classes=["anime", "probable"] if self.probable.isChecked() else ["anime"],
                rename_files=self.rename.isChecked(),
                probable_min_confidence=self.core.settings.organization.probable_min_confidence))
        except ValueError as e:
            QMessageBox.warning(self, "Plan", str(e))
            return
        s = self.core.settings.organization
        s.destination, s.template, s.strategy = dest, self.tpl.currentText(), self.strategy.currentText()
        self.core.save_settings()
        self.activate()

    def reload(self):
        if not self.plan_id:
            self.summary.setText("No plan yet. Choose a destination, layout and operation, then Generate plan.")
            return
        db = self.core.db
        p = db.one("SELECT * FROM plans WHERE id=?", (self.plan_id,))
        if p is None:
            return
        items = [dict(r) for r in db.query(
            "SELECT i.*, a.title AS anime_title FROM plan_items i LEFT JOIN anime a ON a.id=i.anime_id "
            "WHERE plan_id=? ORDER BY i.id", (self.plan_id,))]
        dest = p["destination"]
        for it in items:
            it["dest_rel"] = os.path.relpath(it["dest_path"], dest) if it["dest_path"] else ""
            t = json.loads(it["torrent"] or "{}")
            it["torrent_state"] = ("unknown (treated as seeding)" if t.get("managed") is None else
                                   (t.get("state") or "managed") if t.get("managed") else "not a torrent")
            it["notes"] = "; ".join(([it["error"]] if it["error"] else []) + json.loads(it["warnings"] or "[]")
                                    + ([it["conflict"]] if it["conflict"] else []))
        self.model.set_rows(items)
        self.table.autosize(360)
        s = json.loads(p["summary"] or "{}")
        st: dict = {}
        for it in items:
            st[it["status"]] = st.get(it["status"], 0) + 1
        warn = "".join(f"<br><span style='color:#f0d070'>⚠ {w}</span>" for w in s.get("warnings", []))
        seeding = s.get("seeding_affected", 0)
        self.summary.setText(
            f"<b style='color:{PINK}'>Plan #{self.plan_id}</b> — {p['status']} → <b>{dest}</b> · layout "
            f"<code>{p['template'] or '(preserve)'}</code> · {s.get('files', 0)} files in {s.get('releases', 0)} releases · "
            f"{human(s.get('bytes'))}<br>operations {s.get('by_op')} · <b>additional storage {human(s.get('extra_bytes'))}</b>"
            f" (free {human(s.get('free_bytes'))}) · conflicts {s.get('conflicts')} · blocked {s.get('blocked')} · "
            + (f"<span style='color:#e57373'><b>{seeding} operations may interrupt seeding</b></span>" if seeding
               else "seeding unaffected") + f"<br>status: {st}{warn}")
        self._trees(items, dest)

    def _trees(self, items, dest):
        def fill(tree: QTreeWidget, paths, root_label):
            # folders show "(N files)"; folders start collapsed so even huge plans stay readable
            tree.setUpdatesEnabled(False)
            tree.clear()
            root = QTreeWidgetItem([root_label])
            tree.addTopLevelItem(root)
            nodes: dict = {}
            counts: dict = {}
            for p in sorted(paths)[:50000]:
                parent = root
                acc = ""
                parts = p.split("/")
                for k, part in enumerate(parts):
                    acc += "/" + part
                    if k < len(parts) - 1:
                        counts[acc] = counts.get(acc, 0) + 1
                    if acc not in nodes:
                        nodes[acc] = QTreeWidgetItem(parent, [part])
                    parent = nodes[acc]
            for acc, n in counts.items():
                nodes[acc].setText(0, f"{acc.rsplit('/', 1)[-1]}/   ({n} files)")
            root.setText(0, f"{root_label}   ({len(counts)} folders, {len(paths)} files)")
            root.setExpanded(True)
            tree.setUpdatesEnabled(True)
        srcs = [it["source_path"] for it in items if it["status"] not in ("rejected",)]
        common = os.path.commonpath(srcs) if srcs else "/"
        fill(self.before, [os.path.relpath(s, common) for s in srcs], common)
        fill(self.after, [it["dest_rel"] for it in items if it["dest_rel"] and it["status"] not in ("rejected", "blocked")],
             dest)

    def sel_ids(self):
        return [r["id"] for r in self.table.selected_rows()]

    def approve_safe(self):
        if self.plan_id:
            n = self.core.organizer().approve(self.plan_id, safe_only=True)
            self.status(f"approved {n} safe operations")
            self.reload()

    def approve_all(self):
        if not self.plan_id:
            return
        rows = self.core.db.query("SELECT operation, count(*) n, sum(extra_bytes) b FROM plan_items WHERE plan_id=? "
                                  "AND status='pending' AND conflict IS NULL GROUP BY 1", (self.plan_id,))
        if not rows:
            self.status("nothing left to approve")
            return
        total = sum(r["n"] for r in rows)
        extra = sum(r["b"] or 0 for r in rows)
        if confirm(self, "Approve all", f"Approve all {total} pending operations ("
                   + ", ".join(f"{r['operation']} ×{r['n']}" for r in rows)
                   + f")?\nAdditional disk space: {human(extra)}\n\nNothing happens until you apply."):
            self.core.organizer().approve(self.plan_id)
            self.reload()

    def approve_sel(self):
        if self.plan_id:
            rows = self.table.selected_rows()
            big = [r for r in rows if r["operation"] in ("copy", "move", "relocate")]
            if big and not confirm(self, "Approve", f"{len(big)} selected items copy, move or relocate data "
                                                    f"({human(sum(r['extra_bytes'] for r in big))} extra). Approve?"):
                return
            self.core.organizer().approve(self.plan_id, [r["id"] for r in rows])
            self.reload()

    def reject_sel(self):
        if self.plan_id:
            self.core.organizer().reject(self.plan_id, self.sel_ids())
            self.reload()

    def export_manifest(self):
        if not self.plan_id:
            return
        fn, _ = QFileDialog.getSaveFileName(self, "Export manifest", f"plan-{self.plan_id}.json", "JSON (*.json)")
        if fn:
            org = self.core.organizer()
            with open(fn, "w", encoding="utf-8") as fh:
                json.dump({"plan": self.plan_id, "summary": org.summary(self.plan_id), "items": org.items(self.plan_id)},
                          fh, indent=2, default=str, ensure_ascii=False)

    def apply(self):
        if not self.plan_id:
            return
        db = self.core.db
        n = db.scalar("SELECT count(*) FROM plan_items WHERE plan_id=? AND status='approved'", (self.plan_id,))
        if not n:
            QMessageBox.information(self, "Apply", "Nothing approved yet.")
            return
        ops = ", ".join(f"{r[0]} ×{r[1]}" for r in db.query(
            "SELECT operation, count(*) FROM plan_items WHERE plan_id=? AND status='approved' GROUP BY 1", (self.plan_id,)))
        extra = db.scalar("SELECT sum(extra_bytes) FROM plan_items WHERE plan_id=? AND status='approved'", (self.plan_id,))
        if not confirm(self, "Apply plan", f"Apply {n} approved operations ({ops})?\nAdditional storage: {human(extra)}\n\n"
                                           "Nothing is overwritten. Each step is journaled and verified."):
            return
        pid = self.plan_id
        self.progress.setVisible(True)
        self.progress.setRange(0, n)

        def done(res):
            self.progress.setVisible(False)
            QMessageBox.information(self, "Applied", f"{res['done']} done, {res['failed']} failed ({res['status']}).")
            self.activate()
        def failed(msg):
            self.progress.setVisible(False)
            QMessageBox.warning(self, "Not applied", str(msg))
        run_bg(self, lambda core, p: core.organizer().apply(pid, progress=lambda i, t, s: p(i, t, s)), done,
               lambda i, t, s: self.progress.setValue(i), on_error=failed)

    def rollback(self):
        if not self.plan_id:
            return
        from ..fsops import rollback
        pre = rollback(self.core.db, plan_id=self.plan_id, dry_run=True)
        if not pre.rolled_back:
            QMessageBox.information(self, "Rollback", "Nothing to roll back.\n" + "\n".join(pre.messages[:20]))
            return
        if not confirm(self, "Rollback", f"Undo {pre.rolled_back} operations? {pre.failed} cannot be undone safely and "
                                         "will be left untouched.\n\n" + "\n".join(pre.messages[:15])):
            return
        res = rollback(self.core.db, plan_id=self.plan_id)
        self.core.db.execute("UPDATE plan_items SET status='rolled_back' WHERE plan_id=? AND status='done'", (self.plan_id,))
        self.core.db.execute("UPDATE plans SET status='rolled_back' WHERE id=?", (self.plan_id,))
        self.core.organizer().refresh_media_ignores()
        QMessageBox.information(self, "Rollback", f"rolled back {res.rolled_back}, failed {res.failed}\n" +
                                "\n".join(m for m in res.messages if m.startswith(("UNSAFE", "failed")))[:2000])
        self.activate()


# ---------------------------------------------------------------------------
class RecommendPage(Page):
    title = "Recommendations"

    def __init__(self, win):
        super().__init__(win)
        self.run_id: int | None = None
        lay = QVBoxLayout(self)
        lay.addWidget(header("Recommendations", "Rapid review: Y accept · N reject · W watchlist · S skip · H hide franchise"
                                                " · M more like this · L less like this · X not anime · V already watched"
                                                " · O open page · D download · ctrl+Z undo. Scores are heuristic, not probabilities."))
        f = QHBoxLayout()
        self.mode = QComboBox()
        self.mode.addItems(["shelves", "seen_sweep", "time_machine", "taste_gaps", "general", "hidden_gems", "retro",
                            "obscure_ova", "deep_cuts", "staff", "mood", "experimental", "roulette", "contrasting",
                            "rediscover", "complete", "more_like", "combined"])
        self.mode.setToolTip("shelves: rows of picks by theme · seen_sweep: mark famous titles you've seen · "
                             "time_machine: best of a year (type one, or get a random one) · "
                             "taste_gaps: themes, studios and decades you've under-explored")
        f.addWidget(QLabel("Mode"))
        f.addWidget(self.mode)
        self.count = QComboBox()
        self.count.setEditable(True)
        self.count.addItems(["25", "50", "100", "250", "500", "1000"])
        self.count.setCurrentText("50")
        f.addWidget(QLabel("Count"))
        f.addWidget(self.count)
        self.obs = QComboBox()
        self.obs.addItems(["any", "mainstream", "less_mainstream", "hidden_gems", "obscure", "deep_cuts",
                           "extremely_obscure"])
        f.addWidget(QLabel("Obscurity"))
        f.addWidget(self.obs)
        self.extra = QLineEdit()
        self.extra.setPlaceholderText("in plain words: cozy, 90s, no mecha, under 13 eps · like Nichijou · movie 8+")
        self.extra.returnPressed.connect(self.run)
        f.addWidget(self.extra, 1)
        self.div = QSpinBox()
        self.div.setRange(0, 100)
        self.div.setValue(35)
        self.div.setSuffix("% diversity")
        f.addWidget(self.div)
        self.seed = QSpinBox()
        self.seed.setRange(0, 999999)
        self.seed.setSpecialValueText("random")
        f.addWidget(self.seed)
        f.addWidget(button("Recommend", self.run, primary=True))
        f.addWidget(button("Fresh run", self.run_fresh, tip="Same settings, but nothing shown in the last run"))
        lay.addLayout(f)
        bar = QHBoxLayout()
        self.runs = QComboBox()
        self.runs.currentIndexChanged.connect(self._pick_run)
        bar.addWidget(QLabel("Session"))
        bar.addWidget(self.runs, 1)
        self.only_pending = QCheckBox("only unreviewed")
        self.only_pending.toggled.connect(self.reload)
        bar.addWidget(self.only_pending)
        for t, s in (("Accept", "accepted"), ("Reject", "rejected"), ("Watchlist", "watchlist"), ("Skip", "skipped")):
            bar.addWidget(button(t, lambda s=s: self.decide(s)))
        bar.addWidget(button("Download…", self.download))
        bar.addWidget(button("Name session…", self.name_run))
        lay.addLayout(bar)
        self.note = QLabel()
        self.note.setWordWrap(True)
        self.note.setStyleSheet("color:#f0d070")
        lay.addWidget(self.note)
        split = QSplitter()
        self.model = DictTableModel([
            ("rank", "#"), ("shelf", "Shelf"), ("title", "Title"), ("year", "Year"), ("format", "Fmt"), ("episodes", "Eps"),
            ("fit", "Fit", lambda v, r: f"{v}%" if v else ""), ("status", "Decision"),
            ("why", "Top reason")])
        self.model.icon_fn = lambda r: self._icon(r)
        self.model.color_fn = lambda r, k: STATUS_COLORS.get(r["status"]) if k == "status" else None
        self.table = TableView(self.model)
        self.table.setIconSize(QSize(28, 40))
        self.table.verticalHeader().setDefaultSectionSize(44)
        self.table.selectionModel().currentRowChanged.connect(self.show)
        split.addWidget(self.table)
        self.detail = QTextBrowser()
        self.detail.setOpenExternalLinks(True)
        split.addWidget(self.detail)
        split.setSizes([800, 520])
        lay.addWidget(split, 1)
        keys = {"Y": "accepted", "N": "rejected", "W": "watchlist", "S": "skipped", "H": "hide_franchise",
                "M": "more_like", "L": "less_like", "X": "non_anime", "V": "watched"}
        for k, s in keys.items():
            add_shortcut(self, k, lambda s=s: self.decide(s))
        add_shortcut(self, "O", self.open_page)
        add_shortcut(self, "D", self.download)
        add_shortcut(self, "Ctrl+Z", self.undo)
        win.art.updated.connect(lambda: self.table.viewport().update())

    def _icon(self, r):
        pm = self.win.art.get(r.get("thumbnail_url"), QSize(28, 40))
        return QIcon(pm) if pm else None

    def activate(self) -> None:
        self.runs.blockSignals(True)
        self.runs.clear()
        for r in self.core.db.query("SELECT id, mode, name, created_at, (SELECT count(*) FROM rec_items WHERE run_id=rec_runs.id) n "
                                    "FROM rec_runs ORDER BY id DESC LIMIT 100"):
            self.runs.addItem(f"#{r['id']} {r['name'] or r['mode']} ({r['n']})", r["id"])
        if self.run_id is None:
            self.run_id = self.runs.itemData(0)
        if self.run_id is not None and self.runs.findData(self.run_id) < 0:
            row = self.core.db.one("SELECT mode, name FROM rec_runs WHERE id=?", (self.run_id,))
            if row:
                self.runs.addItem(f"#{self.run_id} {row['name'] or row['mode']}", self.run_id)
            else:
                self.run_id = self.runs.itemData(0)
        self.runs.setCurrentIndex(self.runs.findData(self.run_id) if self.run_id is not None else -1)
        self.runs.blockSignals(False)
        self.reload()

    def _pick_run(self, i):
        if i >= 0:
            self.run_id = self.runs.itemData(i)
            self.reload()

    def params(self, seeds=None):
        from ..recommend.engine import RecParams
        from ..recommend.features import load_features
        from ..recommend.query import parse

        def title(name):
            hit = self.core.library.search_catalog(name, 1)
            return (hit[0]["id"], hit[0]["title"]) if hit and hit[0]["score"] >= 0.8 else None
        text = self.extra.text().strip()
        asked = parse(text, load_features(self.core.db).tag_norm_col, title,
                      mood_words=self.core.settings.limits.mood_words) if text else None
        ids = list(seeds or []) or (asked.seeds if asked else [])
        mode = self.mode.currentText()
        if asked and asked.seeds and mode not in ("more_like", "combined"):
            mode = "more_like"
        self.understood = " · ".join(asked.understood + asked.problems) if asked else ""
        try:
            count = max(1, int(self.count.currentText()))
        except ValueError:
            count = 50
        return RecParams(**{"obscurity": self.obs.currentText(), **(asked.params if asked else {}), "mode": mode, "count": count,
                            "seed_anime": ids, "diversity": self.div.value() / 100, "seed": self.seed.value() or None})

    def run_fresh(self):
        self.run(avoid_runs=1)

    def run(self, seeds=None, avoid_runs: int = 0):
        p = self.params(seeds)
        p.avoid_runs = avoid_runs
        self.note.setText("Computing…")

        def done(res):
            self.run_id = res.run_id
            self.activate()
            self.note.setText("  ".join(x for x in (self.understood, res.note) if x))
        run_bg(self, lambda core, prog: core.recommender().run(p), done)

    def reload(self):
        from ..recommend.engine import run_items
        if not self.run_id:
            self.model.set_rows([])
            self.detail.clear()
            self.note.clear()
            return
        items = run_items(self.core.db, self.run_id, "pending" if self.only_pending.isChecked() else None)
        for i in items:
            i["why"] = (i["explanation"].get("reasons") or [""])[0]
            i["shelf"] = i["explanation"].get("shelf") or ""
            i["fit"] = i["explanation"].get("match") or 0
        cur = self.table.current_row()
        self.model.set_rows(items)
        self.table.setColumnHidden(1, not any(i["shelf"] for i in items))
        self.table.setColumnWidth(1, 220)
        self.table.setColumnWidth(2, 320)
        self.table.setColumnWidth(8, 420)
        if cur:
            for k, i in enumerate(items):
                if i["anime_id"] == cur["anime_id"]:
                    self.table.selectRow(self.table.proxy.mapFromSource(self.model.index(k, 0)).row())
                    break
        note = self.core.db.scalar("SELECT note FROM rec_runs WHERE id=?", (self.run_id,))
        self.note.setText(note or "")

    def show(self, *_):
        r = self.table.current_row()
        if not r:
            return
        ex = r["explanation"]
        d = self.core.library.details(r["anime_id"])
        mal = next((i["provider_id"] for i in d.get("ids", []) if i["provider"] == "mal"), None)
        sig = "".join(f"<tr><td>{k}</td><td>{v:.2f}</td><td style='color:{MUTED}'>{ex.get('contributions', {}).get(k, 0):.2f}</td></tr>"
                      for k, v in ex.get("signals", {}).items() if v)
        pct = ex.get("popularity_percentile")
        self.detail.setHtml(
            f"<h2 style='color:{PINK}'>{_h(r['title'])}</h2><p>{r['format']} · {r['year'] or '?'} · {r.get('episodes') or '?'} eps"
            f" · aggregate {f"{r['agg_score']:.1f}" if r.get('agg_score') else '–'} · popularity: {pop_label(pct)}</p>"
            + (f"<p><b>Fit {ex['match']}%</b></p>" if ex.get("match") else "") +
            "<ul>" + "".join(f"<li>{_h(x)}</li>" for x in ex.get("reasons", [])) +
            f"</ul><p>{_h((d.get('synopsis') or '')[:1200])}</p>" + ("<b style='color:#f0d070'>Possible mismatches</b><ul>" + "".join(f"<li>{x}</li>" for x in ex["mismatches"])
                       + "</ul>" if ex.get("mismatches") else "") +
            f"<p><b>Matching tags</b>: {_h(', '.join(ex.get('matching_tags', [])))}<br><b>Related in your library</b>: "
            f"{_h(', '.join(ex.get('related_library', []))) or '–'}<br><b>Sources</b>: {', '.join(ex.get('sources', []))}</p>"
            f"<table><tr><th align=left>signal</th><th>value</th><th>weighted</th></tr>{sig}</table>"
            f"<p style='color:{MUTED}'>{', '.join(d.get('provider_tags', [])[:30])}</p>" +
            "<p>" + " · ".join(f"<a href='{u}'>{n}</a>" for n, u in self.core.library.external_links(r["anime_id"]))
            + "</p>")

    def decide(self, status: str):
        from ..recommend.engine import decide
        rows = self.table.selected_rows()
        if not rows or not self.run_id:
            return
        cur_row = self.table.currentIndex().row()
        for r in rows:
            if status == "less_like":
                self.core.library.feedback(r["anime_id"], "less_like")
                decide(self.core.db, self.run_id, r["anime_id"], "rejected")
            else:
                decide(self.core.db, self.run_id, r["anime_id"], status)
        self.reload()
        if status == "more_like":
            self.mode.setCurrentText("more_like")
            self.run(seeds=[r["anime_id"] for r in rows])
            return
        nxt = min(cur_row + (0 if self.only_pending.isChecked() else 1), self.table.proxy.rowCount() - 1)
        if nxt >= 0:
            self.table.selectRow(nxt)

    def download(self) -> None:
        from ..recommend.engine import decide

        row, run_id = self.table.current_row(), self.run_id
        if not row or run_id is None:
            return
        anime_id = row["anime_id"]

        def sent():
            db = self.core.db
            if db.scalar("SELECT status FROM rec_items WHERE run_id=? AND anime_id=?", (run_id, anime_id)) == "pending":
                decide(db, run_id, anime_id, "accepted")
            self.reload()

        GetDialog(self, self.core, anime_id, row["title"], on_sent=sent).exec()

    def undo(self):
        from ..recommend.engine import undo_decision
        if self.run_id and undo_decision(self.core.db, self.run_id):
            self.reload()

    def open_page(self):
        r = self.table.current_row()
        if r:
            url = self.core.library.best_url(r["anime_id"])
            if url:
                webbrowser.open(url)

    def name_run(self):
        if not self.run_id:
            return
        name, ok = QInputDialog.getText(self, "Save session", "Session name:")
        if ok and name:
            self.core.db.execute("UPDATE rec_runs SET name=? WHERE id=?", (name, self.run_id))
            self.activate()
