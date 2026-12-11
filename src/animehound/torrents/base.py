"""Torrent client abstraction.

Adapters are *read-only by default*. The only mutating calls are
``set_location`` (client-coordinated relocation), ``recheck``,
``pause``/``resume`` and ``add_label`` -- and the manager only invokes them
from an explicitly approved workflow. Adapters never touch client
databases, resume files or configuration.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field

import httpx

from ..config import TorrentClientConfig

STATES = ("downloading", "seeding", "paused", "completed", "checking", "queued", "moving", "error", "unknown")


@dataclass
class TorrentFileInfo:
    path: str            # absolute path as the CLIENT sees it (save_path joined with relative path)
    size: int
    progress: float      # 0..1


@dataclass
class TorrentInfo:
    client: str          # config name
    info_hash: str       # lowercase hex (v1 if available)
    name: str
    save_path: str       # client view
    content_path: str    # client view: file (single-file torrent) or top directory
    state: str           # one of STATES
    progress: float      # 0..1
    category: str | None = None
    tags: list[str] = field(default_factory=list)
    total_size: int = 0
    files: list[TorrentFileInfo] | None = None

    @property
    def complete(self) -> bool:
        return self.progress >= 0.9999

    @property
    def active(self) -> bool:
        return self.state in ("downloading", "seeding", "checking", "queued", "moving")


class TorrentClientError(Exception):
    pass


class TorrentClient(ABC):
    kind: str = "base"

    def __init__(self, cfg: TorrentClientConfig, password: str | None = None,
                 http: httpx.Client | None = None, timeout: float = 15.0):
        self.cfg = cfg
        self.password = password
        self.http = http or httpx.Client(timeout=timeout, follow_redirects=False)

    @abstractmethod
    def test_connection(self) -> str:
        """Authenticate if needed; return a human-readable client version string."""

    @abstractmethod
    def list_torrents(self) -> list[TorrentInfo]:
        """All torrents (files may be None; use get_files for details)."""

    @abstractmethod
    def get_files(self, info_hash: str) -> list[TorrentFileInfo]:
        ...

    @abstractmethod
    def get_torrent(self, info_hash: str) -> TorrentInfo | None:
        ...

    # ---- mutating operations: only used from approved workflows ----------
    @abstractmethod
    def set_location(self, info_hash: str, new_save_path: str) -> None:
        """Ask the client to move the torrent's data to ``new_save_path``."""

    @abstractmethod
    def recheck(self, info_hash: str) -> None:
        ...

    @abstractmethod
    def pause(self, info_hash: str) -> None:
        ...

    @abstractmethod
    def resume(self, info_hash: str) -> None:
        ...

    @abstractmethod
    def add_label(self, info_hash: str, label: str) -> None:
        """Assign a category/label/tag named ``label`` (client-appropriate mechanism)."""

    def add_torrent(self, url: str, save_path: str | None = None, category: str | None = None,
                    paused: bool = False, sequential: bool = False) -> None:
        """Add a torrent by magnet link or .torrent URL (the client fetches it).
        Only called when the user explicitly picks a download. ``sequential``
        (download pieces in order, so episodes can be watched while downloading)
        is honoured where the client supports it (qBittorrent) and ignored elsewhere."""
        raise TorrentClientError(f"{self.kind}: adding torrents is not supported")

    def close(self) -> None:
        self.http.close()
