"""Read your manga library and progress from a Mihon / Tachiyomi / Suwayomi backup (``.tachibk``).

The file is a gzipped protobuf. Only the fields needed here are read, the
backup is never written to, and nothing in it goes anywhere but the local
manga database.
"""

from __future__ import annotations

import gzip
import re
import struct
import time
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path

from ..catalog.normalize import fold, loose_title, norm_title
from ..db import Database

MAX_BACKUP = 128 * 1024 * 1024


class BackupError(ValueError):
    """Not a readable backup."""


@dataclass
class BackupManga:
    title: str
    authors: list[str]
    in_library: bool
    chapters: dict[float, bool] = field(default_factory=dict)     # chapter number -> read
    last_read: float | None = None                                 # unix time

    @property
    def read(self) -> int:
        return sum(self.chapters.values())


def _varint(buf: bytes, i: int) -> tuple[int, int]:
    value = 0
    for shift in range(0, 70, 7):
        if i >= len(buf):
            raise BackupError("the backup is cut off")
        byte = buf[i]
        i += 1
        value |= (byte & 127) << shift
        if byte < 128:
            return value, i
    raise BackupError("the backup is damaged")


def _fields(buf: bytes) -> dict[int, list]:
    """Protobuf message -> {field number: [values]}, bytes for nested messages and text."""
    out: dict[int, list] = defaultdict(list)
    i = 0
    while i < len(buf):
        tag, i = _varint(buf, i)
        number, kind = tag >> 3, tag & 7
        if kind == 0:
            value, i = _varint(buf, i)
        elif kind in (1, 5):
            size = 8 if kind == 1 else 4
            value, i = buf[i:i + size], i + size
        elif kind == 2:
            size, i = _varint(buf, i)
            value, i = buf[i:i + size], i + size
        else:
            raise BackupError("not a Mihon / Tachiyomi backup")
        if i > len(buf):
            raise BackupError("the backup is cut off")
        out[number].append(value)
    return out


def _text(f: dict[int, list], n: int) -> str:
    v = f.get(n, [b""])[0]
    return v.decode("utf-8", "replace").strip() if isinstance(v, bytes) else ""


def _number(f: dict[int, list], n: int, default: int = 0) -> int:
    v = f.get(n, [default])[0]
    return v if isinstance(v, int) else default


def read_backup(path: str | Path) -> list[BackupManga]:
    path = Path(path).expanduser()
    if path.stat().st_size > MAX_BACKUP:
        raise BackupError("the backup is too large")
    with path.open("rb") as raw:
        if raw.read(2) != b"\x1f\x8b":
            raise BackupError("not a Mihon / Tachiyomi backup (expected a .tachibk file)")
        raw.seek(0)
        with gzip.GzipFile(fileobj=raw) as gz:
            data = gz.read(MAX_BACKUP + 1)
    if len(data) > MAX_BACKUP:
        raise BackupError("the backup is too large")
    out = []
    for blob in _fields(data).get(1, []):
        if not isinstance(blob, bytes):
            raise BackupError("not a Mihon / Tachiyomi backup")
        f = _fields(blob)
        people = [p.strip() for n in (5, 4) for p in re.split(r"[,;/&]", _text(f, n)) if p.strip()]
        m = BackupManga(_text(f, 3), list(dict.fromkeys(people)), bool(_number(f, 100, 1)))
        for k, raw_chapter in enumerate(f.get(16, [])):
            c = _fields(raw_chapter)
            num = c.get(9, [None])[0]
            number = round(struct.unpack("<f", num)[0], 2) if isinstance(num, bytes) and len(num) == 4 else -1.0
            if number < 0:
                number = -1.0 - k           # unnumbered chapters still count one each
            # several scanlations of one chapter are one chapter
            m.chapters[number] = m.chapters.get(number, False) or bool(_number(c, 4))
        reads = [_number(_fields(h), 2) for h in f.get(104, []) if isinstance(h, bytes)]
        if reads and max(reads) > 0:
            m.last_read = max(reads) / 1000
        out.append(m)
    if not out:
        raise BackupError("the backup contains no manga")
    return out


# ------------------------------------------------------------------- matching

def _words(names: list[str]) -> set[str]:
    return {w for n in names for w in re.split(r"[^\w]+", fold(n)) if len(w) > 2}


class SeriesMatcher:
    """Title + author -> series id in the manga database."""

    def __init__(self, db: Database):
        self.db = db
        self._loose: dict[str, set[int]] | None = None

    def _candidates(self, title: str) -> set[int]:
        plain = re.sub(r"\s*[(\[][^)\]]*[)\]]\s*$", "", title)
        shorter = re.split(r"\s+-\s+|:\s", plain)[0]
        for t in dict.fromkeys([title, plain, re.sub(r"\s+\d+$", "", plain), shorter]):
            n = norm_title(t)
            if n and (len(n) >= 4 or not n.isascii()):
                hit = {r[0] for r in self.db.query("SELECT anime_id FROM anime_titles WHERE norm=?", (n,))}
                if hit:
                    return hit
        if self._loose is None:
            self._loose = defaultdict(set)
            for a, n in self.db.query("SELECT anime_id, title FROM anime_titles WHERE length(title) >= 6"):
                self._loose[loose_title(n)].add(a)
        key = loose_title(plain)
        return set(self._loose.get(key, ())) if len(key) >= 6 else set()

    def match(self, title: str, authors: list[str]) -> int | None:
        found = self._candidates(title)
        if not found:
            return None
        mine = _words(authors)
        q = ",".join("?" * len(found))
        by: dict[int, list[str]] = defaultdict(list)
        for a, name in self.db.query(f"SELECT x.anime_id, s.name FROM anime_staff x JOIN staff s ON s.id=x.staff_id "
                                     f"WHERE x.anime_id IN ({q})", tuple(found)):
            by[a].append(name)
        rank = {r[0]: r[1] for r in self.db.query(f"SELECT id, popularity_rank FROM anime WHERE id IN ({q})", tuple(found))}

        def fit(a: int) -> tuple[int, float]:
            theirs = _words(by[a])
            agree = 1 if not mine or not theirs else 2 if mine & theirs else 0
            return agree, -(rank[a] if rank[a] is not None else 1.0)
        best = max(found, key=fit)
        # the same title by somebody else is a different work, unless nothing but the spelling differs
        return best if fit(best)[0] or len(found) == 1 else None


# ---------------------------------------------------------------- reading list

def _status(read: int, available: int, total: int | None, finished: bool, idle_days: float | None) -> str:
    """``available`` = chapters your source had, ``total`` = chapters the catalog knows of."""
    if not read:
        return "plan_to_watch"
    caught_up = read >= 0.9 * max(available, 1)
    if finished and (read >= 0.9 * total if total else caught_up):
        return "completed"
    if not caught_up and idle_days is not None and idle_days > 180:
        return "on_hold"
    return "watching"


_ORDER = {None: 0, "plan_to_watch": 1, "on_hold": 2, "watching": 3, "completed": 4, "dropped": 5}


def import_reading(db: Database, backup: list[BackupManga], now: float | None = None) -> dict:
    """Put a backup on the reading list. Ratings, favourites and anything you marked further
    along yourself are left alone, so it can be repeated with a newer backup."""
    now = time.time() if now is None else now
    matcher = SeriesMatcher(db)
    merged: dict[int, BackupManga] = {}
    unmatched: list[str] = []
    for m in backup:
        if not m.title or not (m.in_library or m.read):
            continue
        sid = matcher.match(m.title, m.authors)
        if sid is None:
            unmatched.append(m.title)
        elif sid in merged:                      # the same series from two sources
            have = merged[sid]
            for number, read in m.chapters.items():
                have.chapters[number] = have.chapters.get(number, False) or read
            have.last_read = max(filter(None, (have.last_read, m.last_read)), default=None)
        else:
            merged[sid] = BackupManga(m.title, m.authors, m.in_library, dict(m.chapters), m.last_read)
    info = {r["id"]: r for r in db.query("SELECT id, status, episodes FROM anime")}
    old = {r["anime_id"]: r for r in db.query("SELECT anime_id, status, episodes_watched FROM user_anime")}
    counts: dict[str, int] = defaultdict(int)
    with db.tx():
        for sid, m in merged.items():
            read = m.read
            idle = (now - m.last_read) / 86400 if m.last_read else None
            status = _status(read, len(m.chapters), info[sid]["episodes"], info[sid]["status"] == "FINISHED", idle)
            was = old.get(sid)
            if was is not None and _ORDER.get(was["status"], 0) >= _ORDER[status]:
                status = was["status"]
            read = max(read, (was["episodes_watched"] or 0) if was is not None else 0)
            db.execute("INSERT INTO user_anime(anime_id, status, episodes_watched, updated_at) VALUES (?,?,?,?) "
                       "ON CONFLICT(anime_id) DO UPDATE SET status=excluded.status, "
                       "episodes_watched=excluded.episodes_watched, updated_at=excluded.updated_at",
                       (sid, status, read or None, m.last_read or now))
            counts[status or ""] += 1
        db.kv_set("manga.backup", {"imported_at": now, "series": len(merged), "unmatched": sorted(set(unmatched))})
    return {"series": len(merged), "unmatched": sorted(set(unmatched)), "by_status": dict(counts)}


__all__ = ["BackupError", "BackupManga", "SeriesMatcher", "import_reading", "read_backup"]
