"""AnimeHound desktop GUI (PySide6)."""

from __future__ import annotations

import sys

from PySide6.QtCore import QSize, Qt, QTimer
from PySide6.QtGui import QAction, QColor, QIcon, QKeySequence, QPixmap
from PySide6.QtWidgets import (QApplication, QHBoxLayout, QLabel, QListWidget, QListWidgetItem, QMainWindow,
                               QStackedWidget, QVBoxLayout, QWidget)

from ..core import App as Core, setup_logging
from .common import LAV, PINK, Artwork, button, run_bg, stylesheet
from .downloads import DownloadsDialog
from .mascot import Companion, mascot_pixmap
from .theme import nav_icon


class MainWindow(QMainWindow):
    def __init__(self, core: Core):
        super().__init__()
        self.core = core
        self.setWindowTitle("AnimeHound")
        self.setWindowIcon(QIcon(mascot_pixmap(64)))
        self.resize(1480, 900)
        self.art = Artwork(core.paths.artwork_cache, enabled=getattr(core.settings, "fetch_artwork", True))
        from . import pages, pages_extra
        self.page_classes = [
            ("home", "Dashboard", pages.DashboardPage), ("books", "Library", pages.LibraryPage),
            ("inbox", "Incoming media", pages_extra.IncomingPage), ("search", "Scan & review", pages.ReviewPage),
            ("folder", "File organization", pages.OrganizePage), ("copy", "Duplicates & releases", pages_extra.DuplicatesPage),
            ("check", "Completeness", pages_extra.CompletenessPage), ("tag", "Tag manager", pages_extra.TagManagerPage),
            ("heart", "Taste profiles", pages_extra.ProfilesPage), ("stars", "Recommendations", pages.RecommendPage),
            ("dice", "Discovery tools", pages_extra.DiscoveryPage), ("bookmark", "Watchlist", pages_extra.WatchlistPage),
            ("reject", "Rejected", pages_extra.RejectedPage), ("magnet", "Torrent clients", pages_extra.TorrentPage),
            ("web", "Providers", pages_extra.ProvidersPage), ("clock", "Operation history", pages_extra.HistoryPage),
            ("settings", "Settings", pages_extra.SettingsPage),
        ]
        central = QWidget()
        lay = QHBoxLayout(central)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        self.nav = QListWidget()
        self.nav.setObjectName("nav")
        self.nav.setIconSize(QSize(20, 20))
        rail = QWidget(objectName="rail")
        rail.setFixedWidth(238)
        sidebar = QVBoxLayout(rail)
        sidebar.setContentsMargins(0, 0, 0, 0)
        sidebar.setSpacing(0)
        self.companion = Companion(core)
        sidebar.addWidget(self.companion)
        sidebar.addWidget(self.nav, 1)
        self.stack = QStackedWidget()
        self.pages: list = []
        for i, (icon, name, cls) in enumerate(self.page_classes):
            it = QListWidgetItem(nav_icon(icon), "  " + name)
            if i < 9:
                it.setToolTip(f"Ctrl+{i + 1}")
            self.nav.addItem(it)
            self.pages.append(None)
            self.stack.addWidget(QWidget())
        self.nav.currentRowChanged.connect(self.show_page)
        lay.addWidget(rail)
        inner = QWidget()
        il = QHBoxLayout(inner)
        il.setContentsMargins(14, 10, 14, 6)
        il.addWidget(self.stack)
        lay.addWidget(inner, 1)
        self.setCentralWidget(central)
        for i in range(9):
            a = QAction(self)
            a.setShortcut(QKeySequence(f"Ctrl+{i + 1}"))
            a.triggered.connect(lambda _=False, i=i: self.nav.setCurrentRow(i))
            self.addAction(a)
        downloads = QAction(self)
        downloads.setShortcut(QKeySequence("Ctrl+D"))
        downloads.triggered.connect(self.open_downloads)
        self.addAction(downloads)
        self.statusBar().addPermanentWidget(button("Downloads", self.open_downloads, tip="Downloads (Ctrl+D)"))
        self.statusBar().showMessage("Ready")
        self.nav.setCurrentRow(0)
        QTimer.singleShot(200, self.first_run_check)
        self._sending_waiting = False
        self.waiting_timer = QTimer(self)
        self.waiting_timer.setInterval(60_000)
        self.waiting_timer.timeout.connect(self.send_waiting)
        self.waiting_timer.start()
        QTimer.singleShot(3000, self.send_waiting)

    def send_waiting(self) -> None:
        """Torrents picked while the client was closed go out once it's reachable."""
        from ..downloads import Downloads
        from .downloads import summarize_retry
        if self._sending_waiting:
            return
        try:
            n = self.core.db.scalar("SELECT count(*) FROM downloads WHERE source='nyaa' AND status='waiting'")
        except Exception:
            return
        if not n:
            return
        self._sending_waiting = True

        def done(results):
            self._sending_waiting = False
            if any(r.status != "waiting" for r in results):
                self.statusBar().showMessage(summarize_retry(results), 15000)

        def failed(_msg):
            self._sending_waiting = False
        run_bg(self, lambda core, _p: Downloads(core).retry(None), done, on_error=failed)

    def mascot_pixmap(self, size: int) -> QPixmap:
        return mascot_pixmap(size)

    def open_downloads(self) -> None:
        DownloadsDialog(self, self.core).exec()

    def page(self, i: int):
        if self.pages[i] is None:
            cls = self.page_classes[i][2]
            try:
                p = cls(self)
            except Exception as e:  # keep the app usable if one page fails
                import traceback
                traceback.print_exc()
                p = QLabel(f"Failed to load page: {e}")
            old = self.stack.widget(i)
            self.stack.removeWidget(old)
            old.deleteLater()
            self.stack.insertWidget(i, p)
            self.pages[i] = p
        return self.pages[i]

    def show_page(self, i: int) -> None:
        if i < 0:
            return
        self.companion.visit(self.page_classes[i][2].__name__)
        p = self.page(i)
        self.stack.setCurrentIndex(i)
        if hasattr(p, "activate"):
            try:
                p.activate()
            except Exception as e:
                import traceback
                traceback.print_exc()
                self.statusBar().showMessage(f"error: {e}", 10000)

    def goto(self, cls_name: str):
        for i, (_, _, cls) in enumerate(self.page_classes):
            if cls.__name__ == cls_name:
                self.nav.setCurrentRow(i)
                return self.page(i)

    def recommend_like(self, ids: list[int]) -> None:
        p = self.goto("RecommendPage")
        if p and ids:
            p.mode.setCurrentText("more_like" if len(ids) == 1 else "combined")
            p.run(seeds=ids)

    def first_run_check(self) -> None:
        if not self.core.settings.first_run_complete:
            self.run_wizard()

    def run_wizard(self) -> None:
        from .wizard import SetupWizard
        w = SetupWizard(self)
        w.exec()
        for i, p in enumerate(self.pages):
            if p is not None and hasattr(p, "activate") and i == self.nav.currentRow():
                p.activate()


def main() -> int:
    core = Core()
    setup_logging(core.paths)
    app = QApplication.instance() or QApplication(sys.argv)
    app.setApplicationName("AnimeHound")
    app.setDesktopFileName("animehound")
    app.setStyle("Fusion")
    app.setStyleSheet(stylesheet(core.settings.gui_theme_accent or PINK))
    from PySide6.QtGui import QPalette
    pal = app.palette()
    pal.setColor(QPalette.Link, QColor(core.settings.gui_theme_accent or PINK))
    pal.setColor(QPalette.LinkVisited, QColor(LAV))
    app.setPalette(pal)
    w = MainWindow(core)
    w.show()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
