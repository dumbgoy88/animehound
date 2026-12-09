"""nyaa.si search via its public RSS feed (the site's official machine-readable
search). Only the search text is sent. Nothing is downloaded here: a chosen
result is handed to the user's torrent client, which fetches it itself."""

from __future__ import annotations

import re
import time
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from email.utils import parsedate_to_datetime
from urllib.parse import quote, urlencode

import httpx

NYAA = "https://nyaa.si"
NS = {"nyaa": "https://nyaa.si/xmlns/nyaa"}
TRACKERS = ["http://nyaa.tracker.wf:7777/announce", "udp://open.stealth.si:80/announce",
            "udp://tracker.opentrackr.org:1337/announce", "udp://exodus.desync.com:6969/announce",
            "udp://tracker.torrent.eu.org:451/announce"]
_UNITS = {"B": 1, "KiB": 1024, "MiB": 1024 ** 2, "GiB": 1024 ** 3, "TiB": 1024 ** 4}
_last_request = 0.0


@dataclass
class NyaaResult:
    title: str
    torrent_url: str
    view_url: str
    info_hash: str
    size: int
    size_text: str
    seeders: int
    leechers: int
    downloads: int
    trusted: bool
    remake: bool
    published: float | None
    category: str

    @property
    def magnet(self) -> str:
        tr = "".join(f"&tr={quote(t, safe='')}" for t in TRACKERS)
        return f"magnet:?xt=urn:btih:{self.info_hash}&dn={quote(self.title, safe='')}{tr}"


def _size(text: str) -> int:
    m = re.match(r"([\d.]+)\s*(\w+)", text or "")
    return int(float(m.group(1)) * _UNITS.get(m.group(2), 1)) if m else 0


def parse_rss(xml_text: str) -> list[NyaaResult]:
    if "<!DOCTYPE" in xml_text[:2000] or "<!ENTITY" in xml_text:
        raise ValueError("refusing XML with DOCTYPE/entities")
    root = ET.fromstring(xml_text)
    out = []
    for it in root.iter("item"):
        def g(tag, ns=False):
            el = it.find(f"nyaa:{tag}", NS) if ns else it.find(tag)
            return (el.text or "").strip() if el is not None and el.text else ""
        ih = g("infoHash", True).lower()
        if not re.fullmatch(r"[0-9a-f]{40}", ih):
            continue
        try:
            pub = parsedate_to_datetime(g("pubDate")).timestamp()
        except (TypeError, ValueError):
            pub = None
        size_text = g("size", True)
        out.append(NyaaResult(
            title=g("title"), torrent_url=g("link"), view_url=g("guid"), info_hash=ih, size=_size(size_text),
            size_text=size_text, seeders=int(g("seeders", True) or 0), leechers=int(g("leechers", True) or 0),
            downloads=int(g("downloads", True) or 0), trusted=g("trusted", True) == "Yes",
            remake=g("remake", True) == "Yes", published=pub, category=g("category", True)))
    return out


def search(query: str, *, category: str = "1_2", filter_: int = 0, http: httpx.Client | None = None,
           timeout: float = 20) -> list[NyaaResult]:
    """Search nyaa (newest first from the feed; callers usually sort by seeders)."""
    global _last_request
    wait = 1.0 - (time.monotonic() - _last_request)  # be polite: <= 1 request/s
    if wait > 0:
        time.sleep(wait)
    _last_request = time.monotonic()
    url = f"{NYAA}/?" + urlencode({"page": "rss", "q": query, "c": category, "f": filter_})
    client = http or httpx.Client(timeout=timeout, headers={"User-Agent": "AnimeHound/0.1 (personal library manager)"})
    try:
        r = client.get(url)
        r.raise_for_status()
        return parse_rss(r.text)
    finally:
        if http is None:
            client.close()


def default_query(title: str, resolution: str | None = "1080p") -> str:
    t = re.sub(r"[^\w\s'!-]", " ", title)
    t = re.sub(r"\s+", " ", t).strip()
    return f"{t} {resolution}".strip() if resolution else t
