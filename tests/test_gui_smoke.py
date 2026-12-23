"""Smoke-test the desktop UI without a display server."""

import os

os.environ["QT_QPA_PLATFORM"] = "offscreen"

from PySide6.QtCore import QThreadPool
from PySide6.QtWidgets import QApplication, QInputDialog, QLabel

from animehound.config import get_paths, load_settings
from animehound.core import App
from animehound.gui.app import MainWindow
from animehound.gui.wizard import SetupWizard


def test_gui_pages_and_setup(db, monkeypatch):
    app = QApplication.instance() or QApplication([])
    core = App(paths=get_paths().ensure())
    core.__dict__["db"] = db
    core.settings.first_run_complete = True
    core.settings.fetch_artwork = False
    core.save_settings()
    win = MainWindow(core)
    try:
        for i in range(win.nav.count()):
            win.nav.setCurrentRow(i)
            app.processEvents()
            page = win.stack.currentWidget()
            assert not (isinstance(page, QLabel) and page.text().startswith("Failed to load page"))
            assert not win.statusBar().currentMessage().startswith("error:")

        tags = win.goto("TagManagerPage")
        monkeypatch.setattr(QInputDialog, "getText", lambda *_args, **_kwargs: ("Smoke test", True))
        tags.add_tag()
        assert any(row["name"] == "Smoke test" for row in tags.personal.src.rows)

        settings = win.goto("SettingsPage")
        settings.title_language.setCurrentText("english")
        settings.save()
        assert load_settings(core.paths).title_language == "english"

        watchlist = win.goto("WatchlistPage")
        anime_id = db.scalar("SELECT id FROM anime ORDER BY id LIMIT 1")
        core.library.set_status([anime_id], "plan_to_watch")
        watchlist.reload()
        assert [row["id"] for row in watchlist.table.src.rows] == [anime_id]

        discovery = win.goto("DiscoveryPage")
        discovery.seed.setValue(73)
        discovery.roulette()
        assert QThreadPool.globalInstance().waitForDone(5000)
        app.processEvents()
        assert discovery.run_id is not None
        assert db.scalar("SELECT seed FROM rec_runs WHERE id=?", (discovery.run_id,)) == 73
        discovery.open_run()
        recommendations = win.stack.currentWidget()
        assert recommendations.run_id == recommendations.runs.currentData() == discovery.run_id

        wizard = SetupWizard(win)
        assert len(wizard.pageIds()) == 9
        assert wizard.template.currentText() == "title"
        assert wizard.operation.currentText() == "auto"
    finally:
        assert QThreadPool.globalInstance().waitForDone(5000)
        app.processEvents()
        win.close()


def test_companion_preferences_apply_live(db):
    from animehound.gui.theme import stylesheet

    app = QApplication.instance() or QApplication([])
    core = App(paths=get_paths().ensure())
    core.__dict__["db"] = db
    core.settings.first_run_complete = True
    core.settings.fetch_artwork = False
    core.save_settings()
    old_style = app.styleSheet()
    app.setStyleSheet(stylesheet())
    win = MainWindow(core)
    try:
        win.show()
        app.processEvents()
        dog = win.companion
        assert dog.isVisible() and dog.blink.isActive()
        assert not dog.portrait.pixmap().isNull()
        assert all(not win.nav.item(i).icon().isNull() for i in range(win.nav.count()))
        settings = win.goto("SettingsPage")
        settings.mascot.setChecked(False)
        settings.dialogue.setChecked(False)
        settings.reduced_motion.setChecked(True)
        settings.save()
        saved = load_settings(core.paths)
        assert saved.reduced_motion and not saved.mascot_dialogue and not saved.show_mascot
        assert dog.isHidden() and not dog.blink.isActive()
        settings.mascot.setChecked(True)
        settings.save()
        assert dog.isVisible() and dog.speech.isHidden() and not dog.blink.isActive()
        win.goto("LibraryPage")
        assert dog.pose == "idle"
    finally:
        win.close()
        app.setStyleSheet(old_style)
