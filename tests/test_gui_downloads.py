"""Exercise the download dialogs without a display, torrent client or IRC server."""

import os
from threading import Thread
from types import SimpleNamespace

os.environ["QT_QPA_PLATFORM"] = "offscreen"

import pytest
from PySide6.QtCore import QThreadPool, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QMainWindow, QMessageBox

from animehound.config import TorrentClientConfig, get_paths
from animehound.core import App
from animehound.downloads import Downloads, SendResult
from animehound.downloads.nyaa import NyaaResult
from animehound.downloads.xdcc import XdccPack
from animehound.gui import app as gui_app, downloads, pages
from animehound.gui.common import MINT
from animehound.recommend.engine import RecParams


@pytest.fixture
def gui_core(db):
    app = QApplication.instance() or QApplication([])
    core = App(paths=get_paths().ensure())
    core.__dict__["db"] = db
    core.settings.first_run_complete = True
    return app, core


def finish_workers(app):
    assert QThreadPool.globalInstance().waitForDone(5000)
    app.processEvents()


def test_get_dialog_search_and_send(gui_core, monkeypatch):
    app, core = gui_core
    anime_id = core.db.scalar("SELECT id FROM anime ORDER BY id LIMIT 1")
    core.settings.torrent_clients = [
        TorrentClientConfig(name=name, kind="qbittorrent", url="http://localhost:8080")
        for name in ("first", "preferred")
    ]
    core.settings.downloads.torrent_client = "preferred"
    core.settings.downloads.category = "anime"
    result = NyaaResult("Example 1080p", "", "", "a" * 40, 1024, "1 KiB", 8, 4, 10, True, False, None, "1_2")
    queries, sent, callbacks, confirmations, messages = [], [], [], [], []

    def nyaa_search(_downloads, query):
        queries.append(query)
        return [result], {}

    def send_to_client(_downloads, release, aid):
        sent.append((release, aid))
        return SendResult(1, "sent", "preferred", "")

    def confirm(_parent, _title, text):
        confirmations.append(text)
        return True

    monkeypatch.setattr(Downloads, "nyaa_search_all", nyaa_search)
    monkeypatch.setattr(Downloads, "send_to_client", send_to_client)
    monkeypatch.setattr(downloads, "confirm", confirm)
    monkeypatch.setattr(QMessageBox, "information", lambda _parent, title, text: messages.append((title, text)))
    dialog = downloads.GetDialog(None, core, anime_id, "Example!", on_sent=lambda: callbacks.append(True))
    try:
        assert "(preferred), category 'anime'" in dialog.destination.text()
        dialog.query.returnPressed.emit()
        finish_workers(app)
        assert queries == ["Example!"]
        assert dialog.model.index(0, 0).data(Qt.ForegroundRole).name() == MINT
        dialog.table.selectRow(0)
        dialog.get_button.click()
        finish_workers(app)
        assert confirmations == ["Send to your torrent client?\n\nExample 1080p\n1 KiB · 8 seeders\n\nsave to: (client default)"]
        assert sent == [(result, anime_id)]
        assert callbacks == [True]
        assert messages == [("Torrent added", "sent to preferred: Example 1080p")]
    finally:
        finish_workers(app)
        dialog.close()


def test_xdcc_reports_terminal_updates_after_dialog_closes(gui_core, monkeypatch):
    app, core = gui_core
    core.settings.downloads.xdcc_dir = "/incoming"
    pack = XdccPack("index", "bot", 4, "Example episode", 1024, "", "irc.example.test", channels=["#anime"])
    queries, starts, callbacks = [], [], []

    def xdcc_search(_downloads, query):
        queries.append(query)
        return [pack], {"other-index": "offline"}

    def start_xdcc(_downloads, selected, anime_id, on_update):
        starts.append((selected, anime_id, on_update))
        return 12

    monkeypatch.setattr(Downloads, "xdcc_search", xdcc_search)
    monkeypatch.setattr(Downloads, "start_xdcc", start_xdcc)
    monkeypatch.setattr(downloads, "confirm", lambda *_args: True)
    parent = QMainWindow()
    dialog = downloads.GetDialog(parent, core, None, "Example", on_sent=lambda: callbacks.append(True))
    try:
        dialog.xdcc_radio.setChecked(True)
        finish_workers(app)
        assert queries == ["Example"]
        assert dialog.destination.text() == "Downloaded over IRC into /incoming"
        assert dialog.status.text() == "1 result · other-index: offline"
        assert dialog.model.index(0, 1).data() == "1.0 KiB"
        dialog.table.doubleClicked.emit(dialog.table.currentIndex())
        assert callbacks == [True]
        assert len(starts) == 1 and starts[0][:2] == (pack, None)
        dialog.close()
        app.processEvents()
        report = starts[0][2]
        worker = Thread(target=report, args=(12, "queued", 0, 1024, "waiting"))
        worker.start()
        worker.join()
        app.processEvents()
        assert parent.statusBar().currentMessage() == ""

        worker = Thread(target=report, args=(12, "done", 1024, 1024, "/incoming/Example episode"))
        worker.start()
        worker.join()
        assert parent.statusBar().currentMessage() == ""
        app.processEvents()
        assert parent.statusBar().currentMessage() == "XDCC #12 done: /incoming/Example episode"
    finally:
        finish_workers(app)
        parent.close()


def test_downloads_dialog_refresh_and_cancel(gui_core, monkeypatch):
    app, core = gui_core
    did = core.db.execute(
        "INSERT INTO downloads (source, title, status, received, total, message, created_at, updated_at) "
        "VALUES ('xdcc', 'Example episode', 'downloading', 512, 1024, 'receiving', 0, 0)"
    ).lastrowid
    cancelled = []

    def cancel(_downloads, download_id):
        cancelled.append(download_id)
        return True

    monkeypatch.setattr(Downloads, "cancel", cancel)
    dialog = downloads.DownloadsDialog(None, core)
    try:
        dialog.show()
        app.processEvents()
        assert dialog.timer.isActive() and dialog.timer.interval() == 1000
        assert dialog.table.current_row()["id"] == did
        assert dialog.model.index(0, 3).data() == "██████████░░░░░░░░░░ 50.0% 512 B/1.0 KiB"
        core.db.execute(
            "INSERT INTO downloads (source, title, status, path, created_at, updated_at) "
            "VALUES ('nyaa', 'Another episode', 'sent', '/incoming', 0, 0)"
        )
        dialog.timer.timeout.emit()
        assert dialog.model.index(0, 3).data() == "in torrent client"
        assert dialog.model.index(0, 5).data() == "/incoming"
        assert dialog.table.current_row()["id"] == did
        dialog.cancel_selected()
        assert cancelled == [did]
        assert dialog.status.text() == "cancelling…"
    finally:
        dialog.close()


def test_download_shortcuts_and_recommendation_acceptance(gui_core, monkeypatch):
    app, core = gui_core
    core.settings.fetch_artwork = False
    run = core.recommender().run(RecParams(mode="roulette", seed=73, count=1))
    opened, monitors = [], []

    def get_dialog(_parent, dialog_core, anime_id, title, on_sent=None):
        opened.append((dialog_core is core, anime_id, title))
        return SimpleNamespace(exec=on_sent or (lambda: None))

    def downloads_dialog(_parent, dialog_core):
        return SimpleNamespace(exec=lambda: monitors.append(dialog_core is core))

    monkeypatch.setattr(pages, "GetDialog", get_dialog)
    monkeypatch.setattr(gui_app, "DownloadsDialog", downloads_dialog)
    window = gui_app.MainWindow(core)
    try:
        window.show()
        app.processEvents()
        page = window.goto("RecommendPage")
        page.table.selectRow(0)
        page.table.setFocus()
        row = page.table.current_row()
        assert row["status"] == "pending"
        QTest.keyClick(page.table, Qt.Key_D)
        assert opened == [(True, row["anime_id"], row["title"])]
        status_sql = "SELECT status FROM rec_items WHERE run_id=? AND anime_id=?"
        assert core.db.scalar(status_sql, (run.run_id, row["anime_id"])) == "accepted"

        library = window.goto("LibraryPage")
        library.table.selectRow(0)
        library.table.setFocus()
        QTest.keyClick(library.table, Qt.Key_D, Qt.ShiftModifier)
        assert opened == [(True, row["anime_id"], row["title"])] * 2
        QTest.keyClick(library.table, Qt.Key_D, Qt.ControlModifier)
        assert monitors == [True]
    finally:
        window.close()
