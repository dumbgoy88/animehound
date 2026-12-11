"""qBittorrent WebUI API v2 adapter."""

from typing import Any

import httpx

from ._paths import join_client_path
from .base import TorrentClient, TorrentClientError, TorrentFileInfo, TorrentInfo

_STATE_MAP = {
    "uploading": "seeding",
    "stalledUP": "seeding",
    "forcedUP": "seeding",
    "queuedUP": "queued",
    "checkingUP": "checking",
    "pausedUP": "paused",
    "stoppedUP": "paused",
    "downloading": "downloading",
    "stalledDL": "downloading",
    "metaDL": "downloading",
    "forcedMetaDL": "downloading",
    "forcedDL": "downloading",
    "queuedDL": "queued",
    "checkingDL": "checking",
    "pausedDL": "paused",
    "stoppedDL": "paused",
    "moving": "moving",
    "error": "error",
    "missingFiles": "error",
    "checkingResumeData": "checking",
    "allocating": "downloading",
}


class QBittorrentClient(TorrentClient):
    kind = "qbittorrent"
    _logged_in = False

    def _send(self, method: str, endpoint: str, **kwargs: Any) -> httpx.Response:
        base_url = self.cfg.url.rstrip("/")
        try:
            return self.http.request(
                method, f"{base_url}/api/v2/{endpoint}",
                headers={"Referer": base_url, "Origin": base_url}, **kwargs,
            )
        except httpx.HTTPError as exc:
            raise TorrentClientError(f"qBittorrent {endpoint}: {exc}") from exc

    def _login(self) -> None:
        self._logged_in = False
        response = self._send("POST", "auth/login", data={
            "username": self.cfg.username or "admin",
            "password": self.password or "",
        })
        # qBittorrent < 5.2 answers 200 "Ok." / 200 "Fails."; newer versions answer an
        # empty 204 on success and 401/403 on bad credentials.
        body = response.text.strip()
        if not response.is_success or body.lower().startswith("fails") or (response.status_code == 200 and body != "Ok."):
            detail = "wrong username/password" if body.lower().startswith("fails") or response.status_code in (401, 403) else body[:80]
            raise TorrentClientError(f"qBittorrent login failed (HTTP {response.status_code}{': ' + detail if detail else ''})")
        self._logged_in = True

    def _request(self, method: str, endpoint: str, *, allow_missing: bool = False,
                 **kwargs: Any) -> httpx.Response:
        if self.cfg.username and not self._logged_in:
            self._login()
        response = self._send(method, endpoint, **kwargs)
        if response.status_code in (401, 403) and (self.cfg.username or self.password is not None):
            self._login()
            response = self._send(method, endpoint, **kwargs)
        if not response.is_success and not (allow_missing and response.status_code == 404):
            raise TorrentClientError(f"qBittorrent {endpoint}: HTTP {response.status_code}")
        return response

    def _get_json(self, endpoint: str, params: dict[str, str] | None = None) -> Any:
        response = self._request("GET", endpoint, params=params)
        try:
            return response.json()
        except ValueError as exc:
            raise TorrentClientError(f"qBittorrent {endpoint}: invalid JSON response") from exc

    def test_connection(self) -> str:
        return self._request("GET", "app/version").text.strip()

    def _torrent_info(self, row: dict[str, Any]) -> TorrentInfo:
        name = row["name"]
        save_path = row["save_path"]
        progress = float(row["progress"])
        state = _STATE_MAP.get(row.get("state"), "unknown")
        if state == "paused" and progress >= 1.0:
            state = "completed"
        return TorrentInfo(
            client=self.cfg.name, info_hash=row["hash"].lower(), name=name,
            save_path=save_path, content_path=row.get("content_path") or join_client_path(save_path, name),
            state=state, progress=progress, category=row.get("category") or None,
            tags=[tag.strip() for tag in row.get("tags", "").split(",") if tag.strip()],
            total_size=row.get("total_size", row.get("size", 0)),
        )

    def list_torrents(self) -> list[TorrentInfo]:
        return [self._torrent_info(row) for row in self._get_json("torrents/info")]

    def get_torrent(self, info_hash: str) -> TorrentInfo | None:
        info_hash = info_hash.lower()
        rows = self._get_json("torrents/info", {"hashes": info_hash})
        return next((self._torrent_info(row) for row in rows if row["hash"].lower() == info_hash), None)

    def get_files(self, info_hash: str) -> list[TorrentFileInfo]:
        torrent = self.get_torrent(info_hash)
        if torrent is None:
            return []
        rows = self._get_json("torrents/files", {"hash": torrent.info_hash})
        return [
            TorrentFileInfo(join_client_path(torrent.save_path, row["name"]), row["size"], row["progress"])
            for row in rows
        ]

    def _action(self, action: str, info_hash: str, *, fallback: str = "",
                **fields: str) -> None:
        data = {"hashes": info_hash.lower(), **fields}
        response = self._request("POST", f"torrents/{action}", data=data, allow_missing=bool(fallback))
        if response.status_code == 404:
            self._request("POST", f"torrents/{fallback}", data=data)

    def set_location(self, info_hash: str, new_save_path: str) -> None:
        self._action("setLocation", info_hash, location=new_save_path)

    def recheck(self, info_hash: str) -> None:
        self._action("recheck", info_hash)

    def pause(self, info_hash: str) -> None:
        self._action("stop", info_hash, fallback="pause")

    def resume(self, info_hash: str) -> None:
        self._action("start", info_hash, fallback="resume")

    def add_torrent(self, url: str, save_path: str | None = None, category: str | None = None,
                    paused: bool = False, sequential: bool = False) -> None:
        data = {"urls": url}
        if save_path:
            data["savepath"] = save_path
        if category:
            data["category"] = category
        if paused:
            data["paused"] = data["stopped"] = "true"
        if sequential:
            # pieces in order + first/last piece first, so playback can start early
            data["sequentialDownload"] = data["firstLastPiecePrio"] = "true"
        r = self._request("POST", "torrents/add", data=data)
        if r.text.strip().lower().startswith("fails"):
            raise TorrentClientError("qBittorrent rejected the torrent (already added or invalid)")

    def add_label(self, info_hash: str, label: str) -> None:
        self._action("addTags", info_hash, tags=label)
