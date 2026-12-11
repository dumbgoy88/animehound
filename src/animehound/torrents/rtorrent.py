"""rTorrent XML-RPC adapter for an HTTP endpoint such as /RPC2."""

import posixpath
from typing import Any
from xml.parsers.expat import ExpatError
from xmlrpc import client as xmlrpc

import httpx

from .base import TorrentClient, TorrentClientError, TorrentFileInfo, TorrentInfo

_TORRENT_FIELDS = (
    "d.hash=", "d.name=", "d.directory=", "d.base_path=", "d.complete=", "d.state=",
    "d.is_active=", "d.bytes_done=", "d.size_bytes=", "d.custom1=", "d.hashing=",
)
_FILE_FIELDS = ("f.path=", "f.size_bytes=", "f.completed_chunks=", "f.size_chunks=")


class RTorrentClient(TorrentClient):
    kind = "rtorrent"

    def _rpc(self, method: str, *params: Any) -> Any:
        auth = (self.cfg.username, self.password or "") if self.cfg.username else None
        payload = xmlrpc.dumps(params, methodname=method, encoding="utf-8").encode("utf-8")
        try:
            response = self.http.post(
                self.cfg.url, content=payload, headers={"Content-Type": "text/xml"}, auth=auth,
            )
            response.raise_for_status()
            (result,), _ = xmlrpc.loads(response.content)
        except (httpx.HTTPError, xmlrpc.Error, ExpatError, ValueError) as exc:
            raise TorrentClientError(f"rTorrent {method}: {exc}") from exc
        return result

    def test_connection(self) -> str:
        return f"rTorrent {self._rpc('system.client_version')}"

    def _torrent_info(self, row: list[Any]) -> TorrentInfo:
        (info_hash, name, directory, base_path, complete, started, active,
         bytes_done, size, label, hashing) = row
        progress = min(1.0, bytes_done / size) if size else 0.0
        if complete:
            progress = 1.0
        if hashing:
            state = "checking"
        elif not started or not active:
            state = "completed" if complete else "paused"
        else:
            state = "seeding" if complete else "downloading"
        if not base_path:
            # Closed downloads can have an empty base path. For multi-file
            # downloads d.directory already includes the content directory.
            is_multi_file = self._rpc("d.is_multi_file", info_hash.upper())
            base_path = directory if is_multi_file else posixpath.join(directory, name)
        return TorrentInfo(
            client=self.cfg.name, info_hash=info_hash.lower(), name=name,
            save_path=directory, content_path=base_path,
            state=state, progress=progress, category=label or None, total_size=size,
        )

    def list_torrents(self) -> list[TorrentInfo]:
        rows = self._rpc("d.multicall2", "", "main", *_TORRENT_FIELDS)
        return [self._torrent_info(row) for row in rows]

    def get_torrent(self, info_hash: str) -> TorrentInfo | None:
        info_hash = info_hash.lower()
        rows = self._rpc("d.multicall2", "", "main", *_TORRENT_FIELDS)
        return next((self._torrent_info(row) for row in rows if row[0].lower() == info_hash), None)

    def get_files(self, info_hash: str) -> list[TorrentFileInfo]:
        torrent = self.get_torrent(info_hash)
        if torrent is None:
            return []
        rows = self._rpc("f.multicall", info_hash.upper(), "", *_FILE_FIELDS)
        return [
            TorrentFileInfo(posixpath.join(torrent.save_path, path), size, done / chunks if chunks else 1.0)
            for path, size, done, chunks in rows
        ]

    def set_location(self, info_hash: str, new_save_path: str) -> None:
        """Refuse relocation because rTorrent does not move the data itself."""
        raise TorrentClientError("rTorrent cannot move data; relocation unsupported")

    def recheck(self, info_hash: str) -> None:
        self._rpc("d.check_hash", info_hash.upper())

    def pause(self, info_hash: str) -> None:
        self._rpc("d.stop", info_hash.upper())

    def resume(self, info_hash: str) -> None:
        self._rpc("d.start", info_hash.upper())

    def add_torrent(self, url: str, save_path: str | None = None, category: str | None = None,
                    paused: bool = False, sequential: bool = False) -> None:
        cmds = [f'd.directory.set="{save_path}"'] if save_path and '"' not in save_path else []
        if category and '"' not in category:
            cmds.append(f'd.custom1.set="{category}"')
        self._rpc("load.normal" if paused else "load.start", "", url, *cmds)

    def add_label(self, info_hash: str, label: str) -> None:
        self._rpc("d.custom1.set", info_hash.upper(), label)
