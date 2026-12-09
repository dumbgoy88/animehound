"""Torrent client adapters and factory."""

import httpx

from ..config import TorrentClientConfig
from .base import STATES, TorrentClient, TorrentClientError, TorrentFileInfo, TorrentInfo
from .deluge import DelugeClient
from .qbittorrent import QBittorrentClient
from .rtorrent import RTorrentClient
from .transmission import TransmissionClient

__all__ = [
    "STATES",
    "TorrentClient",
    "TorrentClientError",
    "TorrentFileInfo",
    "TorrentInfo",
    "DelugeClient",
    "QBittorrentClient",
    "RTorrentClient",
    "TransmissionClient",
    "make_client",
]

_CLIENT_TYPES = {
    "qbittorrent": QBittorrentClient,
    "transmission": TransmissionClient,
    "deluge": DelugeClient,
    "rtorrent": RTorrentClient,
}


def make_client(cfg: TorrentClientConfig, password: str | None,
                http: httpx.Client | None = None) -> TorrentClient:
    return _CLIENT_TYPES[cfg.kind](cfg, password, http)
