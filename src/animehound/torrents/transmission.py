"""Transmission RPC adapter."""

from typing import Any

import httpx

from ._paths import join_client_path
from .base import TorrentClient, TorrentClientError, TorrentFileInfo, TorrentInfo

_SESSION_HEADER = "X-Transmission-Session-Id"
_FIELDS = (
    "hashString", "name", "downloadDir", "status", "percentDone",
    "labels", "totalSize", "files", "fileStats",
)
_STATE_MAP = {
    0: "paused",
    1: "queued",
    2: "checking",
    3: "queued",
    4: "downloading",
    5: "queued",
    6: "seeding",
}


class TransmissionClient(TorrentClient):
    kind = "transmission"
    _session_id: str | None = None

    def _rpc(self, method: str, **arguments: Any) -> dict[str, Any]:
        auth = (self.cfg.username, self.password or "") if self.cfg.username else None
        headers = {_SESSION_HEADER: self._session_id} if self._session_id else {}
        payload = {"method": method, "arguments": arguments}
        try:
            response = self.http.post(self.cfg.url, json=payload, headers=headers, auth=auth)
            if response.status_code == 409:
                session_id = response.headers.get(_SESSION_HEADER)
                if not session_id:
                    raise TorrentClientError("Transmission did not return a session ID")
                self._session_id = session_id
                headers = {_SESSION_HEADER: session_id}
                response = self.http.post(self.cfg.url, json=payload, headers=headers, auth=auth)
            response.raise_for_status()
            reply = response.json()
        except (httpx.HTTPError, ValueError) as exc:
            raise TorrentClientError(f"Transmission {method}: {exc}") from exc
        if not isinstance(reply, dict) or "result" not in reply:
            raise TorrentClientError(f"Transmission {method}: invalid RPC response")
        if reply["result"] != "success":
            raise TorrentClientError(f"Transmission {method}: {reply['result']}")
        return reply.get("arguments", {})

    def test_connection(self) -> str:
        return f"Transmission {self._rpc('session-get')['version']}"

    def _torrent_info(self, row: dict[str, Any]) -> TorrentInfo:
        name = row["name"]
        save_path = row["downloadDir"]
        progress = float(row["percentDone"])
        state = _STATE_MAP.get(row["status"], "unknown")
        if state == "paused" and progress >= 1.0:
            state = "completed"
        files = []
        stats = row.get("fileStats", [])
        for index, file in enumerate(row.get("files", [])):
            size = file["length"]
            completed = file.get("bytesCompleted")
            if completed is None:
                completed = stats[index].get("bytesCompleted", 0) if index < len(stats) else 0
            files.append(TorrentFileInfo(
                join_client_path(save_path, file["name"]), size, completed / size if size else 1.0,
            ))
        return TorrentInfo(
            client=self.cfg.name, info_hash=row["hashString"].lower(), name=name,
            save_path=save_path, content_path=join_client_path(save_path, name),
            state=state, progress=progress, tags=row.get("labels", []),
            total_size=row.get("totalSize", 0), files=files,
        )

    def list_torrents(self) -> list[TorrentInfo]:
        rows = self._rpc("torrent-get", fields=_FIELDS)["torrents"]
        return [self._torrent_info(row) for row in rows]

    def get_torrent(self, info_hash: str) -> TorrentInfo | None:
        rows = self._rpc("torrent-get", ids=[info_hash.lower()], fields=_FIELDS)["torrents"]
        return self._torrent_info(rows[0]) if rows else None

    def get_files(self, info_hash: str) -> list[TorrentFileInfo]:
        torrent = self.get_torrent(info_hash)
        if torrent is None:
            return []
        return torrent.files or []

    def set_location(self, info_hash: str, new_save_path: str) -> None:
        self._rpc("torrent-set-location", ids=[info_hash.lower()], location=new_save_path, move=True)

    def recheck(self, info_hash: str) -> None:
        self._rpc("torrent-verify", ids=[info_hash.lower()])

    def pause(self, info_hash: str) -> None:
        self._rpc("torrent-stop", ids=[info_hash.lower()])

    def resume(self, info_hash: str) -> None:
        self._rpc("torrent-start", ids=[info_hash.lower()])

    def add_torrent(self, url: str, save_path: str | None = None, category: str | None = None,
                    paused: bool = False, sequential: bool = False) -> None:
        args: dict[str, Any] = {"filename": url, "paused": paused}
        if save_path:
            args["download-dir"] = save_path
        if category:
            args["labels"] = [category]
        self._rpc("torrent-add", **args)

    def add_label(self, info_hash: str, label: str) -> None:
        info_hash = info_hash.lower()
        rows = self._rpc("torrent-get", ids=[info_hash], fields=["labels"])["torrents"]
        if not rows:
            raise TorrentClientError(f"Transmission torrent {info_hash} was not found")
        labels = rows[0].get("labels", [])
        if label not in labels:
            self._rpc("torrent-set", ids=[info_hash], labels=[*labels, label])
