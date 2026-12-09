"""First-run setup for the desktop application."""

from __future__ import annotations

import os

from PySide6.QtWidgets import (
    QCheckBox, QFileDialog, QFormLayout, QHBoxLayout, QLabel, QLineEdit,
    QMessageBox, QVBoxLayout, QWizard, QWizardPage,
)

from ..organize.templates import PRESETS
from .common import DictTableModel, TableView, button, run_bg
from .pages_extra import (
    CLASS_FIELDS, ROOT_KINDS, STRATEGIES, TITLE_LANGUAGES, TorrentClientFields, _combo, _directory_field,
)


class SetupWizard(QWizard):
    def __init__(self, win):
        super().__init__(win)
        self.win = win
        self.core = win.core
        self.setWindowTitle("Set up AnimeHound")
        self.resize(760, 530)
        self.saving = False
        settings = self.core.settings

        _, layout = self.page_with_layout("Welcome to AnimeHound")
        self.description(layout, "Start by telling AnimeHound where to look for anime. Setup and scanning leave your "
                                 "media files where they are. You can review uncertain matches and preview an "
                                 "organization plan before approving any file operations.")

        _, layout = self.page_with_layout("Source directories", "Choose the directories to scan and their roles.")
        bar = QHBoxLayout()
        self.root_kind = _combo(ROOT_KINDS[:3])
        bar.addWidget(self.root_kind)
        bar.addWidget(button("Add directory…", self.add_root))
        bar.addWidget(button("Remove selected", self.remove_roots))
        bar.addStretch()
        layout.addLayout(bar)
        self.roots = TableView(DictTableModel([("path", "Path"), ("kind", "Kind")]))
        self.roots.setColumnWidth(0, 490)
        layout.addWidget(self.roots, 1)
        self.pending_roots = {}

        self.destination_page, layout = self.page_with_layout(
            "Destination directory", "Choose an existing folder for the organized library, or leave it blank for now."
        )
        self.destination = QLineEdit(settings.organization.destination or "")
        layout.addWidget(_directory_field(self, self.destination, "Choose library destination"))
        layout.addStretch()

        self.torrent_page, layout = self.page_with_layout(
            "Torrent client", "Optional. Leave the fields blank to keep setup disconnected from your torrent client."
        )
        form = QFormLayout()
        self.torrent = TorrentClientFields(form)
        layout.addLayout(form)

        _, layout = self.page_with_layout("Organization method", "Choose how future organization plans will be proposed.")
        form = QFormLayout()
        self.template = _combo(list(PRESETS))
        current = settings.organization.template
        if current not in PRESETS:
            current = next((name for name, template in PRESETS.items() if template == current), current)
        if current not in PRESETS:
            self.template.addItem(current)
        self.template.setCurrentText(current)
        self.operation = _combo(STRATEGIES)
        self.operation.setCurrentText(settings.organization.strategy)
        form.addRow("Layout preset", self.template)
        form.addRow("Operation", self.operation)
        layout.addLayout(form)
        self.description(layout, "The default title layout uses the title and year. The auto operation chooses an "
                                 "appropriate operation for each file when you create a plan.")

        _, layout = self.page_with_layout("Title language", "Choose the title language for organized paths.")
        self.language = _combo(TITLE_LANGUAGES)
        self.language.setCurrentText(settings.title_language)
        layout.addWidget(self.language)
        layout.addStretch()

        _, layout = self.page_with_layout("Classification rules", "Choose which additional animation to include.")
        self.classification = {}
        for name, label in CLASS_FIELDS.items():
            check = self.classification[name] = QCheckBox(label)
            check.setChecked(getattr(settings.classification, name))
            layout.addWidget(check)
        layout.addStretch()

        _, layout = self.page_with_layout("Providers", "Choose whether to allow online metadata lookups.")
        self.online = QCheckBox("Allow online metadata lookups")
        self.online.setChecked(not settings.providers.offline_only)
        layout.addWidget(self.online)
        self.description(layout, "The offline catalog is downloaded separately when first needed.")

        _, layout = self.page_with_layout("Finish setup")
        self.initial_scan = QCheckBox("Start initial scan now")
        layout.addWidget(self.initial_scan)
        self.description(layout, "After scanning, review uncertain matches, preview an organization plan, "
                                 "rate a few titles, and try Recommendations.")
        self.finish_status = QLabel()
        layout.addWidget(self.finish_status)
        layout.addStretch()

    def page_with_layout(self, title, subtitle=""):
        page = QWizardPage()
        page.setTitle(title)
        page.setSubTitle(subtitle)
        layout = QVBoxLayout(page)
        self.addPage(page)
        return page, layout

    @staticmethod
    def description(layout, text):
        label = QLabel(text)
        label.setWordWrap(True)
        layout.addWidget(label)

    def add_root(self):
        path = QFileDialog.getExistingDirectory(self, "Choose a source directory")
        if path:
            self.pending_roots[os.path.normpath(path)] = self.root_kind.currentText()
            self.reload_roots()

    def remove_roots(self):
        for row in self.roots.selected_rows():
            self.pending_roots.pop(row["path"], None)
        self.reload_roots()

    def reload_roots(self):
        self.roots.src.set_rows([{"path": path, "kind": kind} for path, kind in self.pending_roots.items()])

    def root_plan(self):
        roots = dict(self.pending_roots)
        value = self.destination.text().strip()
        destination = os.path.abspath(os.path.expanduser(value)) if value else None
        if destination:
            sources = set(roots)
            sources.update(row[0] for row in self.core.db.query("SELECT path FROM library_roots WHERE kind!='library'"))
            if any(os.path.commonpath((destination, source)) == destination for source in sources):
                raise ValueError("Choose a destination that does not contain or coincide with a source directory.")
            roots[destination] = "library"
        return destination, roots

    def validateCurrentPage(self):
        try:
            if self.currentPage() is self.destination_page:
                self.root_plan()
            if self.currentPage() is self.torrent_page and self.torrent.has_details():
                self.torrent.config(self.core.settings.torrent_clients)
        except ValueError as exc:
            QMessageBox.warning(self, "Setup", str(exc))
            return False
        return super().validateCurrentPage()

    def reject(self):
        if not self.saving:
            super().reject()

    def accept(self):
        if self.saving:
            return
        settings = self.core.settings.model_copy(deep=True)
        try:
            destination, roots = self.root_plan()
            client = self.torrent.config(settings.torrent_clients) if self.torrent.has_details() else None
        except ValueError as exc:
            QMessageBox.warning(self, "Setup", str(exc))
            return
        if client is not None:
            settings.torrent_clients.append(client)
        password = self.torrent.password.text()
        settings.organization.destination = destination
        settings.organization.template = self.template.currentText()
        settings.organization.strategy = self.operation.currentText()
        settings.title_language = self.language.currentText()
        for name, check in self.classification.items():
            setattr(settings.classification, name, check.isChecked())
        settings.providers.offline_only = not self.online.isChecked()
        settings.first_run_complete = True
        initial_scan = self.initial_scan.isChecked()
        self.saving = True
        self.finish_status.setText("Saving setup…")
        self.button(QWizard.FinishButton).setEnabled(False)
        self.button(QWizard.BackButton).setEnabled(False)
        self.button(QWizard.CancelButton).setEnabled(False)

        def save(core, progress):
            from ..config import save_secrets, save_settings

            db = core.db
            scanner = core.scanner()
            with db.tx():
                for path, kind in roots.items():
                    scanner.add_root(path, kind)
                if client is not None and password:
                    secrets = core.secrets
                    secrets.setdefault("torrent_clients", {}).setdefault(client.name, {})["password"] = password
                    save_secrets(secrets, core.paths)
                save_settings(settings, core.paths)

        def failed(_msg):
            self.saving = False
            self.finish_status.clear()
            self.button(QWizard.FinishButton).setEnabled(True)
            self.button(QWizard.BackButton).setEnabled(True)
            self.button(QWizard.CancelButton).setEnabled(True)

        def saved(_result):
            self.core.reload_settings()
            self.saving = False
            super(SetupWizard, self).accept()
            if initial_scan:
                self.start_scan()

        run_bg(self.win, save, saved, on_error=failed)

    def start_scan(self):
        win = self.win
        win.statusBar().showMessage("Starting initial scan…")

        def scan(core, progress):
            progress(0, 0, "Preparing offline catalog")
            core.ensure_catalog(lambda i, n: progress(i, n, f"Importing catalog ({i}/{n})"))
            _, stats = core.scanner().scan(progress=progress)
            return stats

        def done(stats):
            win.show_page(win.nav.currentRow())
            QMessageBox.information(win, "Initial scan finished",
                                    f"Scanned {stats.releases_seen} releases. Review uncertain matches, preview a "
                                    "plan, rate titles, then try Recommendations.")

        run_bg(win, scan, done, lambda i, n, msg: win.statusBar().showMessage(msg))
