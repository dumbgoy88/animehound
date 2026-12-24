"""nyaa.si (and its sister site sukebei.nyaa.si) search via the public RSS feed
(the sites' official machine-readable search). Only the search text is sent. Nothing is downloaded here: a chosen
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
SUKEBEI = "https://sukebei.nyaa.si"
SITES = {"nyaa": NYAA, "sukebei": SUKEBEI}
TRACKERS = ["http://nyaa.tracker.wf:7777/announce", "udp://open.stealth.si:80/announce",
            "udp://tracker.opentrackr.org:1337/announce", "udp://exodus.desync.com:6969/announce",
            "udp://tracker.torrent.eu.org:451/announce"]
_UNITS = {"B": 1, "KiB": 1024, "MiB": 1024 ** 2, "GiB": 1024 ** 3, "TiB": 1024 ** 4}
PAGE = 75          # results per feed
_last_request: dict[str, float] = {}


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
    site: str = "nyaa"          # "nyaa" | "sukebei"

    @property
    def magnet(self) -> str:
        tr = "".join(f"&tr={quote(t, safe='')}" for t in TRACKERS)
        return f"magnet:?xt=urn:btih:{self.info_hash}&dn={quote(self.title, safe='')}{tr}"


def _size(text: str) -> int:
    m = re.match(r"([\d.]+)\s*(\w+)", text or "")
    return int(float(m.group(1)) * _UNITS.get(m.group(2), 1)) if m else 0


def parse_rss(xml_text: str, site: str = "nyaa") -> list[NyaaResult]:
    if "<!DOCTYPE" in xml_text[:2000] or "<!ENTITY" in xml_text:
        raise ValueError("refusing XML with DOCTYPE/entities")
    root = ET.fromstring(xml_text)
    out = []
    for it in root.iter("item"):
        # nyaa and sukebei declare different namespace URIs for the same
        # fields, so match the extension elements by local name.
        ext = {el.tag.rsplit("}", 1)[1]: el for el in it if el.tag.startswith("{")}

        def g(tag, ns=False):
            el = ext.get(tag) if ns else it.find(tag)
            return (el.text or "").strip() if el is not None and el.text else ""
        ih = g("infoHash", True).lower()
        # LIMITS-RESULTS[malformed]: entries without a usable info hash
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
            remake=g("remake", True) == "Yes", published=pub, category=g("category", True), site=site))
    return out


def search(query: str, *, category: str = "1_2", filter_: int = 0, http: httpx.Client | None = None,
           timeout: float = 20, site: str = "nyaa") -> list[NyaaResult]:
    """Search nyaa or sukebei (newest first from the feed; callers usually sort by seeders)."""
    base = SITES[site]
    wait = 1.0 - (time.monotonic() - _last_request.get(site, 0.0))  # be polite: <= 1 request/s per site
    if wait > 0:
        time.sleep(wait)
    _last_request[site] = time.monotonic()
    # LIMITS-RESULTS[first-page]: only the first page the site's feed returns
    url = f"{base}/?" + urlencode({"page": "rss", "q": query, "c": category, "f": filter_})
    client = http or httpx.Client(timeout=timeout, headers={"User-Agent": "AnimeHound/0.1 (personal library manager)"})
    try:
        r = client.get(url)
        r.raise_for_status()
        return parse_rss(r.text, site)
    finally:
        if http is None:
            client.close()


# the feed has no pages, but it can be asked for one subcategory and for trusted or original uploads only
_PARTS = {"nyaa": {"1_0": ("1_1", "1_2", "1_3", "1_4"), "0_0": ("1_0", "1_2", "1_3", "1_4", "2_0", "3_0", "4_0", "5_0", "6_0")},
          "sukebei": {"1_0": ("1_1", "1_2", "1_3", "1_4", "1_5"), "0_0": ("1_0", "1_1", "2_0")}}


def search_wide(query: str, *, category: str = "1_2", filter_: int = 0, http: httpx.Client | None = None,
                timeout: float = 20, site: str = "nyaa") -> list[NyaaResult]:
    """More than one page's worth: the same search in narrower slices, merged. The feed always returns the newest
    75 matches, so a slice reaches releases the plain search never shows. One request a second."""
    out: dict[str, NyaaResult] = {}
    slices = [(category, f) for f in {0: (0, 2, 1), 1: (1, 2)}.get(filter_, (filter_,))]
    slices += [(part, filter_) for part in _PARTS[site].get(category, ())]
    for k, (cat, f) in enumerate(slices):
        got = search(query, category=cat, filter_=f, http=http, timeout=timeout, site=site)
        for r in got:
            out.setdefault(r.info_hash, r)
        if k == 0 and len(got) < PAGE:
            break          # everything fitted on the first page
    return list(out.values())


def default_query(title: str, resolution: str | None = None) -> str:
    t = re.sub(r"[^\w\s'!-]", " ", title)
    t = re.sub(r"\s+", " ", t).strip()
    return f"{t} {resolution}".strip() if resolution else t
