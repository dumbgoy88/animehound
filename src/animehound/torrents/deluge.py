"""Deluge Web JSON-RPC adapter."""

from itertools import count
from typing import Any

import httpx

from ..config import TorrentClientConfig
from ._paths import join_client_path
from .base import TorrentClient, TorrentClientError, TorrentFileInfo, TorrentInfo

_FIELDS = ("name", "save_path", "state", "progress", "total_size", "files", "file_progress", "label")
_STATE_MAP = {
    "downloading": "downloading",
    "seeding": "seeding",
    "paused": "paused",
    "checking": "checking",
    "queued": "queued",
    "moving": "moving",
    "error": "error",
    "allocating": "downloading",
}


class DelugeClient(TorrentClient):
    kind = "deluge"

    def __init__(self, cfg: TorrentClientConfig, password: str | None = None,
                 http: httpx.Client | None = None, timeout: float = 15.0):
        super().__init__(cfg, password, http, timeout)
        self._request_ids = count(1)
        self._connected = False

    def _rpc(self, method: str, *params: Any) -> Any:
        payload = {"method": method, "params": params, "id": next(self._request_ids)}
        try:
            response = self.http.post(f"{self.cfg.url.rstrip('/')}/json", json=payload)
            response.raise_for_status()
            reply = response.json()
        except (httpx.HTTPError, ValueError) as exc:
            raise TorrentClientError(f"Deluge {method}: {exc}") from exc
        if not isinstance(reply, dict) or ("result" not in reply and not reply.get("error")):
            raise TorrentClientError(f"Deluge {method}: invalid RPC response")
        if error := reply.get("error"):
            message = error.get("message", str(error)) if isinstance(error, dict) else str(error)
            lower_message = message.lower()
            if method == "label.add" and "already exists" in lower_message:
                return None
            if method.startswith("label.") and (
                "unknown method" in lower_message or "method not found" in lower_message
            ):
                raise TorrentClientError("Deluge Label plugin must be enabled to add labels")
            if "not authenticated" in lower_message:
                self._connected = False
            raise TorrentClientError(f"Deluge {method}: {message}")
        return reply["result"]

    def _connect(self) -> None:
        if self._connected:
            return
        if not self._rpc("auth.login", self.password or ""):
            raise TorrentClientError("Deluge Web login failed")
        if not self._rpc("web.connected"):
            hosts = self._rpc("web.get_hosts")
            if not hosts:
                raise TorrentClientError("Deluge Web has no configured daemon hosts")
            result = self._rpc("web.connect", hosts[0][0])
            if not result:
                raise TorrentClientError("Deluge Web could not connect to the first daemon host")
        self._connected = True

    def test_connection(self) -> str:
        self._connect()
        return f"Deluge {self._rpc('daemon.get_version')}"

    def _torrent_info(self, info_hash: str, row: dict[str, Any]) -> TorrentInfo:
        name = row["name"]
        save_path = row["save_path"]
        progress = float(row["progress"]) / 100
        state = _STATE_MAP.get(row["state"].lower(), "unknown")
        if state == "paused" and progress >= 1.0:
            state = "completed"
        files = []
        file_progress = row.get("file_progress", [])
        for offset, file in enumerate(row.get("files", [])):
            index = file.get("index", offset)
            files.append(TorrentFileInfo(
                join_client_path(save_path, file["path"]), file["size"],
                file_progress[index] if index < len(file_progress) else 0.0,
            ))
        return TorrentInfo(
            client=self.cfg.name, info_hash=info_hash.lower(), name=name,
            save_path=save_path, content_path=join_client_path(save_path, name),
            state=state, progress=progress, category=row.get("label") or None,
            total_size=row.get("total_size", 0), files=files,
        )

    def list_torrents(self) -> list[TorrentInfo]:
        self._connect()
        rows = self._rpc("core.get_torrents_status", {}, _FIELDS)
        return [self._torrent_info(info_hash, row) for info_hash, row in rows.items() if row]

    def get_torrent(self, info_hash: str) -> TorrentInfo | None:
        info_hash = info_hash.lower()
        return next((torrent for torrent in self.list_torrents() if torrent.info_hash == info_hash), None)

    def get_files(self, info_hash: str) -> list[TorrentFileInfo]:
        torrent = self.get_torrent(info_hash)
        if torrent is None:
            return []
        return torrent.files or []

    def set_location(self, info_hash: str, new_save_path: str) -> None:
        self._connect()
        self._rpc("core.move_storage", [info_hash.lower()], new_save_path)

    def recheck(self, info_hash: str) -> None:
        self._connect()
        self._rpc("core.force_recheck", [info_hash.lower()])

    def pause(self, info_hash: str) -> None:
        self._connect()
        self._rpc("core.pause_torrent", [info_hash.lower()])

    def resume(self, info_hash: str) -> None:
        self._connect()
        self._rpc("core.resume_torrent", [info_hash.lower()])

    def add_torrent(self, url: str, save_path: str | None = None, category: str | None = None,
                    paused: bool = False, sequential: bool = False) -> None:
        self._connect()
        opts: dict[str, Any] = {"add_paused": paused}
        if save_path:
            opts["download_location"] = save_path
        if url.startswith("magnet:"):
            self._rpc("core.add_torrent_magnet", url, opts)
        else:
            self._rpc("core.add_torrent_url", url, opts)

    def add_label(self, info_hash: str, label: str) -> None:
        self._connect()
        label = label.lower()
        self._rpc("label.add", label)
        self._rpc("label.set_torrent", info_hash.lower(), label)
