"""One search over nyaa/sukebei torrents and XDCC at once (or either alone).

Each source runs in its own thread and reports as soon as it answers, so a slow
XDCC index never holds back the nyaa results. Results are flattened into
:class:`Hit` rows for display; picking one goes through :meth:`Downloads.get`,
which still requires an explicit user action. Only the search text leaves the
machine; the "already have it" check is done locally against the database.
"""

from __future__ import annotations

import json
import os
import threading
from dataclasses import dataclass
from typing import Callable, Literal

from . import Downloads, human_size, nyaa, xdcc

Mode = Literal["both", "nyaa", "xdcc"]
MODES: tuple[Mode, ...] = ("both", "nyaa", "xdcc")
LABEL = {"nyaa": "nyaa", "xdcc": "XDCC"}


def sources_for(mode: str) -> list[str]:
    return ["nyaa", "xdcc"] if mode == "both" else [mode] if mode in ("nyaa", "xdcc") else ["nyaa", "xdcc"]


def next_mode(mode: str) -> Mode:
    return MODES[(MODES.index(mode) + 1) % len(MODES)] if mode in MODES else "both"


@dataclass
class Hit:
    source: str                 # "nyaa" | "xdcc"
    title: str
    size: int
    size_text: str
    info: str                   # seeders/leechers or bot/pack/network
    published: float | None
    item: nyaa.NyaaResult | xdcc.XdccPack
    have: bool = False          # already in a scanned folder or sent before
    good: bool = False          # trusted torrent
    weak: bool = False          # remake, or no seeders


class HaveIndex:
    """Local lookup for "do I already have this?": torrent hashes of scanned
    releases and earlier sends, release folder names, and video file names."""

    def __init__(self, db):
        self.hashes: set[str] = set()
        self.names: set[str] = set()
        for (h,) in db.query("SELECT lower(torrent_hash) FROM releases WHERE torrent_hash IS NOT NULL"):
            self.hashes.add(h)
        for (d,) in db.query("SELECT detail FROM downloads WHERE source='nyaa' AND status NOT IN ('failed','cancelled')"):
            try:
                h = (json.loads(d or "{}").get("info_hash") or "").lower()
            except ValueError:
                continue
            if h:
                self.hashes.add(h)
        for (n,) in db.query("SELECT name FROM releases WHERE status!='missing'"):
            self.names.add(n.casefold())
        for (p,) in db.query("SELECT path FROM files WHERE kind='video' AND status='present'"):
            self.names.add(os.path.basename(p).casefold())

    def nyaa(self, r: nyaa.NyaaResult) -> bool:
        return r.info_hash.lower() in self.hashes or r.title.casefold() in self.names

    def xdcc(self, p: xdcc.XdccPack) -> bool:
        return p.name.casefold() in self.names


def to_hits(source: str, results: list, have: HaveIndex | None = None) -> list[Hit]:
    out = []
    if source == "nyaa":
        for r in results:
            out.append(Hit("nyaa", r.title, r.size, r.size_text, f"S {r.seeders} · L {r.leechers} · ✓{r.downloads}",
                           r.published, r, have=bool(have and have.nyaa(r)), good=r.trusted,
                           weak=r.remake or r.seeders == 0))
    else:
        for p in results:
            out.append(Hit("xdcc", p.name, p.size or 0, p.size_text or human_size(p.size),
                           f"{p.bot} #{p.pack} · {p.network}", None, p, have=bool(have and have.xdcc(p))))
    return out


def run_one(downloads: Downloads, source: str, query: str) -> tuple[list, dict[str, str]]:
    """Search one source; errors come back in the dict, never raised."""
    try:
        if source == "nyaa":
            return downloads.nyaa_search_all(query)
        packs, errors = downloads.xdcc_search(query)
        packs.sort(key=lambda p: p.name.lower())
        return packs, errors
    except Exception as e:  # noqa: BLE001 - network problems are shown to the user
        return [], {LABEL[source]: f"{type(e).__name__}: {e}"}


def search(downloads: Downloads, query: str, mode: str = "both",
           on_source: Callable[[str, list[Hit], dict[str, str]], None] | None = None) -> list[Hit]:
    """Search the sources for ``mode`` in parallel. ``on_source`` is called (from
    a worker thread) as each source finishes; the combined hits are returned."""
    have = HaveIndex(downloads.db)
    hits: list[Hit] = []
    lock = threading.Lock()

    def one(src: str) -> None:
        res, errs = run_one(downloads, src, query)
        h = to_hits(src, res, have)
        with lock:
            hits.extend(h)
        if on_source:
            on_source(src, h, errs)

    threads = [threading.Thread(target=one, args=(s,), name=f"search-{s}", daemon=True) for s in sources_for(mode)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    order = {s: i for i, s in enumerate(sources_for(mode))}
    return sorted(hits, key=lambda h: order[h.source])
