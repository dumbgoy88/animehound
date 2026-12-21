"""Search for releases and monitor user-initiated downloads."""

from __future__ import annotations

from datetime import datetime

from PySide6.QtCore import QObject, Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QAbstractItemView, QApplication, QDialog, QHBoxLayout, QHeaderView, QLabel,
    QLineEdit, QMainWindow, QMessageBox, QRadioButton, QVBoxLayout,
)

from ..downloads import Downloads, human_size, nyaa
from .common import MINT, PEACH, DictTableModel, TableView, add_shortcut, button, confirm, header, run_bg

_RESULT_COLUMNS = {
    "nyaa": [
        ("title", "Title"), ("site", "Site"), ("size", "Size", lambda _v, r: r["result"].size_text),
        ("seeders", "Seeders"), ("leechers", "Leechers"), ("downloads", "Completed"),
        ("published", "Date", lambda v, _r: datetime.fromtimestamp(v).strftime("%Y-%m-%d") if v else ""),
        ("flag", "Trusted / remake"),
    ],
    "xdcc": [
        ("name", "File"), ("size", "Size", lambda v, r: r["result"].size_text or human_size(v)),
        ("bot", "Bot"), ("pack", "Pack", lambda v, _r: f"#{v}"), ("network", "Network"), ("source", "Via"),
    ],
}
_SOURCE_NAMES = {"nyaa": "nyaa.si", "xdcc": "XDCC"}
_RED, _GRAY = "#e57373", "#888888"


class _ResultModel(DictTableModel):
    def set_source(self, source: str) -> None:
        self.beginResetModel()
        self.columns = _RESULT_COLUMNS[source]
        self.rows = []
        self.endResetModel()


class _XdccUpdates(QObject):
    message = Signal(str, int)

    def report(self, download_id, status, _received, _total, message):
        if status in ("done", "failed"):
            self.message.emit(f"XDCC #{download_id} {status}: {message}", 8000)
        if status in ("done", "failed", "cancelled"):
            self.deleteLater()


class GetDialog(QDialog):
    def __init__(self, parent, core, anime_id: int | None, title: str, on_sent=None):
        super().__init__(parent)
        self.core, self.anime_id, self.on_sent = core, anime_id, on_sent
        self.downloads = Downloads(core)
        self.source = "nyaa"
        self._search_id = 0
        self._active_searches = 0
        self._finished = False
        self._sending = False
        self.finished.connect(self._dispose_if_idle)
        self.setWindowTitle(f"Download — {title}")
        self.resize(1000, 560)

        layout = QVBoxLayout(self)
        layout.addWidget(header("Find a release"))
        self.destination = QLabel()
        self.destination.setTextFormat(Qt.PlainText)
        self.destination.setWordWrap(True)
        layout.addWidget(self.destination)

        search_bar = QHBoxLayout()
        self.nyaa_radio = QRadioButton("nyaa + sukebei" if core.settings.downloads.sukebei else "nyaa.si")
        self.xdcc_radio = QRadioButton("XDCC")
        self.nyaa_radio.setChecked(True)
        self.xdcc_radio.toggled.connect(self._switch_source)
        search_bar.addWidget(self.nyaa_radio)
        search_bar.addWidget(self.xdcc_radio)
        self.query = QLineEdit(nyaa.default_query(title, core.settings.downloads.search_resolution))
        self.query.setAccessibleName("Release search")
        self.query.returnPressed.connect(self.search)
        search_bar.addWidget(self.query, 1)
        search_bar.addWidget(button("Search", self.search))
        layout.addLayout(search_bar)

        self.model = _ResultModel(_RESULT_COLUMNS[self.source])
        self.model.color_fn = self._result_color
        self.table = TableView(self.model)
        self.table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.table.horizontalHeader().setStretchLastSection(False)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeToContents)
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.Stretch)
        self.table.sortByColumn(-1, Qt.AscendingOrder)
        self.table.doubleClicked.connect(self.get_selected)
        layout.addWidget(self.table, 1)

        self.status = QLabel()
        self.status.setTextFormat(Qt.PlainText)
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        actions = QHBoxLayout()
        self.get_button = button("Get", self.get_selected, primary=True)
        self.get_button.setEnabled(False)
        self.table.selectionModel().selectionChanged.connect(self._update_get_button)
        actions.addWidget(self.get_button)
        actions.addStretch()
        self.close_button = button("Close", self.reject)
        actions.addWidget(self.close_button)
        layout.addLayout(actions)
        add_shortcut(self, "Ctrl+D", self._open_downloads)
        self._update_destination()
        self.query.setFocus()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        if not self._search_id:
            self.search()

    def reject(self) -> None:
        if not self._sending:
            super().reject()

    def _dispose_if_idle(self, _result=None) -> None:
        self._finished = True
        if not self._active_searches:
            self.deleteLater()

    def _open_downloads(self) -> None:
        DownloadsDialog(self, self.core).exec()

    def _update_destination(self) -> None:
        if self.source == "xdcc":
            folder = self.downloads.xdcc_dir() or "(no folder set)"
            self.destination.setText(f"Downloaded over IRC into {folder}")
        else:
            settings = self.core.settings
            clients = [c.name for c in settings.torrent_clients if c.enabled]
            preferred = settings.downloads.torrent_client
            client = preferred if preferred in clients else next(iter(clients), "none configured!")
            self.destination.setText(f"Sent to your torrent client ({client}), category '{settings.downloads.category or '-'}'")

    def _switch_source(self, xdcc: bool) -> None:
        self.source = "xdcc" if xdcc else "nyaa"
        if xdcc:
            self.query.setText(self.query.text().replace(" 1080p", "").strip())
        self.table.sortByColumn(-1, Qt.AscendingOrder)
        self.model.set_source(self.source)
        self._update_destination()
        self.search()

    @staticmethod
    def _result_color(row, key):
        if key == "seeders":
            return "#98c379" if row["seeders"] else _RED
        return {"trusted": MINT, "remake": _GRAY}.get(row.get("flag"))

    def search(self) -> None:
        self._search_id += 1
        self._active_searches += 1
        search_id = self._search_id
        source, query = self.source, self.query.text().strip()
        downloads = self.downloads
        self.model.set_rows([])
        self._update_get_button()
        self.status.setText("Searching…")

        def find(_core, _progress):
            try:
                if source == "nyaa":
                    return downloads.nyaa_search_all(query)
                results, errors = downloads.xdcc_search(query)
                return sorted(results, key=lambda p: p.name.lower()), errors
            except Exception as exc:  # display search errors alongside engine errors
                return [], {_SOURCE_NAMES[source]: str(exc)}

        def done(response):
            self._active_searches -= 1
            if self._finished:
                self._dispose_if_idle()
            elif search_id == self._search_id:
                self._apply_results(*response, source)

        run_bg(self, find, done)

    def _apply_results(self, results, errors, source: str) -> None:
        rows = [dict(vars(r), result=r) for r in results]
        if source == "nyaa":
            for row in rows:
                row["flag"] = "trusted" if row["trusted"] else "remake" if row["remake"] else ""
        self.model.set_rows(rows)
        if rows:
            self.table.selectRow(0)
        count = "1 result" if len(rows) == 1 else f"{len(rows)} results"
        engine_errors = [f"{engine}: {error}" for engine, error in errors.items()]
        self.status.setText(" · ".join([count, *engine_errors]))

    def _update_get_button(self) -> None:
        self.get_button.setEnabled(not self._sending and self.table.selectionModel().hasSelection())

    def get_selected(self, *_args) -> None:
        row = self.table.current_row()
        if not row or self._sending:
            return
        r = row["result"]
        if self.source == "nyaa":
            message = (f"Send to your torrent client?\n\n{r.title}\n{r.size_text} · {r.seeders} seeders"
                       f"\n\nsave to: {self.downloads.default_save_path() or '(client default)'}")
            if confirm(self, "Get release", message):
                self._send_torrent(r)
        else:
            message = (f"Download over XDCC?\n\n{r.name}\n{r.size_text or human_size(r.size)} from bot {r.bot} "
                       f"(pack #{r.pack}) on {r.network} {' '.join(r.channels)}\n\nsave to: {self.downloads.xdcc_dir()}\n"
                       "Keep AnimeHound open until it finishes (progress: ctrl+d).")
            if confirm(self, "Get release", message):
                self._start_xdcc(r)

    def _set_sending(self, sending: bool) -> None:
        self._sending = sending
        self.close_button.setEnabled(not sending)
        self._update_get_button()

    def _send_torrent(self, result) -> None:
        self._set_sending(True)
        anime_id = self.anime_id

        def done(res):
            self._set_sending(False)
            if self.on_sent:
                self.on_sent()
            if res.status == "sent":
                QMessageBox.information(self, "Torrent added", res.describe(result.title))
            else:
                QMessageBox.warning(self, "Not sent yet", res.describe(result.title).replace("(ctrl+d)", "(Ctrl+D)"))

        run_bg(self, lambda core, _progress: Downloads(core).send_to_client(result, anime_id),
               done, on_error=lambda _msg: self._set_sending(False))

    def _start_xdcc(self, pack) -> None:
        # The relay outlives the search dialog while the IRC worker runs.
        updates = _XdccUpdates(QApplication.instance())
        parent = self.parentWidget()
        while parent is not None and not isinstance(parent, QMainWindow):
            parent = parent.parentWidget()
        if parent is not None:
            updates.message.connect(parent.statusBar().showMessage, Qt.QueuedConnection)
        else:
            updates.message.connect(self.status.setText, Qt.QueuedConnection)
        try:
            download_id = self.downloads.start_xdcc(pack, self.anime_id, on_update=updates.report)
        except Exception as exc:
            updates.deleteLater()
            QMessageBox.warning(self, "XDCC", str(exc))
            return
        self.status.setText(f"XDCC #{download_id} started: {pack.name} (Ctrl+D shows progress)")
        if self.on_sent:
            self.on_sent()


class DownloadsDialog(QDialog):
    def __init__(self, parent, core):
        super().__init__(parent)
        self.setAttribute(Qt.WA_DeleteOnClose)
        self.downloads = Downloads(core)
        self.setWindowTitle("Downloads")
        self.resize(1050, 440)
        layout = QVBoxLayout(self)
        layout.addWidget(header("Downloads", "Torrents continue in your client. Torrents picked while it was "
                                "closed wait here and are sent once it's reachable."))
        self.model = DictTableModel([
            ("id", "#"), ("source", "Via"), ("status", "Status"), ("progress", "Progress"),
            ("title", "Title"), ("info", "Info"),
        ])
        colors = {"done": MINT, "sent": MINT, "failed": _RED, "cancelled": _GRAY}
        self.model.color_fn = lambda row, key: colors.get(row["status"], PEACH) if key == "status" else None
        self.table = TableView(self.model)
        self.table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.table.sortByColumn(0, Qt.DescendingOrder)
        for col, width in enumerate((50, 65, 105, 340, 290)):
            self.table.setColumnWidth(col, width)
        layout.addWidget(self.table, 1)
        self.status = QLabel()
        layout.addWidget(self.status)
        actions = QHBoxLayout()
        actions.addWidget(button("Send selected again", self.retry_selected))
        actions.addWidget(button("Send all waiting", self.retry_all))
        actions.addWidget(button("Cancel / remove selected", self.cancel_selected, danger=True))
        actions.addStretch()
        actions.addWidget(button("Close", self.accept))
        layout.addLayout(actions)
        self.timer = QTimer(self)
        self.timer.setInterval(1000)
        self.timer.timeout.connect(self.refresh_rows)
        self.refresh_rows()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self.refresh_rows()
        self.timer.start()

    def hideEvent(self, event) -> None:
        self.timer.stop()
        super().hideEvent(event)

    @staticmethod
    def _progress(row) -> str:
        if row["source"] == "nyaa":
            return {"sent": "in torrent client", "waiting": "not sent yet", "failed": "not sent"}.get(row["status"], "")
        if row["source"] != "xdcc" or not row["total"]:
            return ""
        received = row["received"] or 0
        fraction = min(1.0, received / row["total"])
        filled = int(fraction * 20)
        bar = "█" * filled + "░" * (20 - filled)
        return f"{bar} {fraction:5.1%} {human_size(received)}/{human_size(row['total'])}"

    def refresh_rows(self) -> None:
        rows = [dict(row, progress=self._progress(row), info=row["message"] or row["path"] or "")
                for row in self.downloads.list(200)]
        if rows == self.model.rows:
            return
        current = self.table.current_row()
        self.model.set_rows(rows)
        if not rows:
            return
        selected = next((i for i, row in enumerate(rows) if current and row["id"] == current["id"]), None)
        if selected is None:
            self.table.selectRow(0)
        else:
            self.table.selectRow(self.table.proxy.mapFromSource(self.model.index(selected, 0)).row())

    def cancel_selected(self) -> None:
        row = self.table.current_row()
        if not row:
            return
        if self.downloads.remove(row["id"]):
            self.status.setText("removed from the list")
        else:
            cancelled = self.downloads.cancel(row["id"])
            self.status.setText("cancelling…" if cancelled else "not running in this session")
        self.refresh_rows()

    def retry_selected(self) -> None:
        row = self.table.current_row()
        if row:
            self._retry([row["id"]])

    def retry_all(self) -> None:
        self._retry(None)

    def _retry(self, ids) -> None:
        self.status.setText("sending…")

        def done(results):
            self.status.setText(summarize_retry(results) or "nothing to send")
            self.refresh_rows()
        run_bg(self, lambda core, _p: Downloads(core).retry(ids), done)


def summarize_retry(results) -> str:
    sent = [r for r in results if r.status == "sent"]
    failed = [r for r in results if r.status == "failed"]
    parts = []
    if sent:
        parts.append(f"sent {len(sent)} waiting torrent(s) to {sent[0].client}")
    if failed:
        parts.append(f"{len(failed)} refused: {failed[0].message}")
    if not parts and results:
        parts.append(results[0].message)
    return "; ".join(parts)
