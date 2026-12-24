"""Import the MangaBaka database (CC BY-NC-SA 4.0) as the manga catalog.

MangaBaka publishes one SQLite file a day that merges AniList, Anime-Planet,
Kitsu, MangaUpdates, MyAnimeList and Shikimori. Everybody downloads the same
file, so nothing about your reading list leaves the machine.

Series keep their MangaBaka id as local id, which makes re-imports idempotent.
Titles hardly anybody has rated are skipped (unless they are on your list), and
so are novels, works rated pornographic and sexual works about children.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import sqlite3
import tarfile
import time
from pathlib import Path
from typing import Any, Callable, Iterable

import httpx

from ..catalog.details import clean_synopsis
from ..catalog.normalize import norm_tag, norm_title
from ..config import LimitSettings
from ..db import Database
from ..recommend.safety import CHILD_CAST_TAGS, CHILD_CHARACTER_TAGS

log = logging.getLogger("animehound.manga")

MANIFEST = "https://api.mangabaka.org/v2/database/manifest.json"
FILES = "https://api.mangabaka.org/v2/database/"
LICENSE = "CC BY-NC-SA 4.0, MangaBaka and its sources"
MAX_ARCHIVE = 1024**3
MAX_DATABASE = 4 * 1024**3
# LIMITS-RESULTS[manga-min-ratings]: manga fewer than 5 people rated (1 for the last two years), unless on your list
MIN_RATINGS = 5

_AGENT = {"User-Agent": "AnimeHound/0.1 (local catalog import)"}
# LIMITS-RESULTS[manga-types]: light novels and other non-comics
_TYPES = {"manga": ("MANGA", "JP"), "manhwa": ("MANHWA", "KR"), "manhua": ("MANHUA", "CN"), "oel": ("OEL", "WESTERN")}
_OTHER_TYPES = {"novel": "NOVEL", "other": "UNKNOWN"}
_ORIGIN = {"ja": "JP", "ko": "KR", "zh": "CN", "en": "WESTERN"}
_STATUS = {"completed": "FINISHED", "cancelled": "FINISHED", "releasing": "ONGOING", "hiatus": "ONGOING",
           "upcoming": "UPCOMING"}
_WEIGHT = {"core": 1.0, "defining": 0.85, "recurrent": 0.6, "incidental": 0.35, "unweighted": 0.6}
_PROVIDERS = {"my_anime_list": "mal", "anilist": "anilist", "kitsu": "kitsu", "manga_updates": "mangaupdates",
              "anime_planet": "animeplanet", "anime_news_network": "ann"}
_LANGUAGES = {"en", "ja", "ja-Latn", "ko", "ko-Latn", "zh", "zh-Hant", "zh-Latn"}
_RELATIONS = {"sequel": "SEQUEL", "prequel": "PREQUEL", "side_story": "SIDE_STORY", "spin_off": "SPIN_OFF",
              "alternative": "ALTERNATIVE", "main": "PARENT", "parent": "PARENT", "remake": "ALTERNATIVE",
              "adaptation": "OTHER", "source": "OTHER"}
_SAME_STORY = {"SEQUEL", "PREQUEL", "SIDE_STORY", "SPIN_OFF", "ALTERNATIVE", "PARENT"}
# tag branches about the publication rather than the story
_SKIP_ROOTS = {"Work Info", "Derivative Work", "Audiobook"}
_SKIP_TAGS = {"male lead", "female lead", "male protagonist", "female protagonist", "heterosexual", "adult", "mature",
              "japan", "earth", "asia"}
_MARKUP = re.compile(r"\*\*|__|<[^>]+>|\[([^\]]+)\]\([^)]+\)")


# ------------------------------------------------------------------- download

def download_dump(dest: Path, progress: Callable[[int, int], None] | None = None,
                  client: httpx.Client | None = None) -> tuple[Path, str]:
    """Fetch and verify today's dump -> (path of series.sqlite, its date)."""
    dest.mkdir(parents=True, exist_ok=True)
    own = client is None
    client = client or httpx.Client(timeout=120.0, follow_redirects=True, headers=_AGENT)
    try:
        r = client.get(MANIFEST)
        r.raise_for_status()
        day = r.json()["days"][0]
        info = next(f for f in day["files"] if f["format"] == "tar.zst")
        name, size, want = str(info["file"]), int(info["size"]), str(info["sha256"])
        if not re.fullmatch(r"[\w.\-]+\.tar\.zst", name) or size > MAX_ARCHIVE:
            raise ValueError("unexpected MangaBaka file listing")
        out, stamp = dest / "series.sqlite", dest / "series.date"
        if out.exists() and stamp.exists() and stamp.read_text().strip() == str(day["date"]):
            return out, str(day["date"])
        part, digest, done = dest / (name + ".part"), hashlib.sha256(), 0
        with client.stream("GET", FILES + name) as resp, part.open("wb") as fh:
            resp.raise_for_status()
            for chunk in resp.iter_bytes(1 << 20):
                done += len(chunk)
                if done > MAX_ARCHIVE:
                    raise ValueError("the MangaBaka download is larger than announced")
                digest.update(chunk)
                fh.write(chunk)
                if progress:
                    progress(done, size)
        if digest.hexdigest() != want:
            part.unlink()
            raise ValueError("the MangaBaka download is damaged (checksum mismatch); try again")
        _extract(part, out)
        part.unlink()
        stamp.write_text(str(day["date"]))
        return out, str(day["date"])
    finally:
        if own:
            client.close()


def _extract(archive: Path, out: Path) -> None:
    """Copy the one database out of the archive; member paths are never used."""
    tmp = out.with_suffix(".part")
    with tarfile.open(archive, "r:zst") as tar:
        for m in tar:
            if m.isreg() and Path(m.name).name == "series.sqlite" and m.size <= MAX_DATABASE:
                src = tar.extractfile(m)
                with tmp.open("wb") as fh:
                    while chunk := src.read(1 << 22):
                        fh.write(chunk)
                tmp.replace(out)
                return
    raise ValueError("no series database in the MangaBaka archive")


# --------------------------------------------------------------------- import

def _title(rows: list[tuple[str, str, str, int]]) -> tuple[str, str | None, str | None]:
    """(main, English, native) out of (language, traits, title, is_primary); the main title is romanized."""
    def first(*tests: Callable[[tuple], bool]) -> str | None:
        for t in tests:
            hit = next((r[2] for r in rows if t(r)), None)
            if hit:
                return hit
        return None
    romaji = first(lambda r: r[0].endswith("-Latn") and r[3] and "native" in r[1], lambda r: r[0].endswith("-Latn") and r[3],
                   lambda r: r[0].endswith("-Latn"))
    english = first(lambda r: r[0] == "en" and "official" in r[1], lambda r: r[0] == "en" and r[3])
    native = first(lambda r: "native" in r[1] and not r[0].endswith("-Latn"), lambda r: r[0] in ("ja", "ko", "zh"))
    return romaji or english or native or (rows[0][2] if rows else ""), english, native


def _names(text: str | None) -> list[str]:
    try:
        v = json.loads(text or "[]")
    except ValueError:
        return []
    return [str(x).strip() for x in v if str(x).strip()] if isinstance(v, list) else []


def _groups(cur: sqlite3.Cursor) -> Iterable[tuple[int, list[tuple]]]:
    key, rows = None, []
    for r in cur:
        if r[0] != key:
            if key is not None:
                yield key, rows
            key, rows = r[0], []
        rows.append(tuple(r[1:]))
    if key is not None:
        yield key, rows


def import_dump(db: Database, dump: Path, *, date: str = "", limits: LimitSettings | None = None,
                progress: Callable[[str], None] | None = None) -> dict[str, int]:
    """Load the dump into ``db`` (the manga database). Reading list and ratings are kept."""
    say = progress or (lambda _m: None)
    now = time.time()
    on = limits or LimitSettings()
    min_ratings = MIN_RATINGS if on.manga_min_ratings else 0
    types = list(_TYPES) + ([] if on.manga_types else list(_OTHER_TYPES))
    src = sqlite3.connect(f"file:{dump}?mode=ro&immutable=1", uri=True)
    try:
        version = dict(src.execute("SELECT key, value FROM meta")).get("schema_version", "?")
        if not str(version).startswith("2"):
            raise ValueError(f"unsupported MangaBaka schema {version}")
        return _import(db, src, now, date, min_ratings, types, say)
    finally:
        src.close()


def _import(db: Database, src: sqlite3.Connection, now: float, date: str, min_ratings: int, types: list[str],
            say: Callable[[str], None]) -> dict[str, int]:
    tags = {r[0]: r for r in src.execute("SELECT id, name, is_genre, name_path, content_rating FROM tags WHERE merged_with IS NULL")}
    # LIMITS-RESULTS[safety-manga-children]: safety rule by Claude, no switch: sexual works tagged with child characters are not imported
    child = {i for i, r in tags.items() if norm_tag(r[1]) in CHILD_CHARACTER_TAGS | CHILD_CAST_TAGS}
    oneshot = {i for i, r in tags.items() if norm_tag(r[1]) == "one shot"}
    mine = {r[0] for r in db.query("SELECT anime_id FROM user_anime UNION SELECT anime_id FROM rec_items")}
    src.execute("CREATE TEMP TABLE pick(id INTEGER PRIMARY KEY)")
    src.executemany("INSERT INTO pick VALUES (?)", [(i,) for i in mine])
    src.execute("CREATE TEMP TABLE child_tag(id INTEGER PRIMARY KEY)")
    src.executemany("INSERT INTO child_tag VALUES (?)", [(i,) for i in child])
    recent = f"{time.localtime(now).tm_year - 1}-01-01"
    # LIMITS-RESULTS[manga-pornographic]: safety rule by Claude, no switch: works rated pornographic are not imported, whatever they are about
    src.execute("INSERT OR IGNORE INTO pick SELECT s.id FROM series s JOIN series_stats x ON x.series_id=s.id "
                f"WHERE s.type IN ({','.join('?' * len(types))}) AND s.content_rating!='pornographic' "
                "AND (coalesce(x.rating_count,0)>=? OR (coalesce(x.rating_count,0)>=1 AND s.published_start_date>=?))",
                (*types, min_ratings, recent))
    # LIMITS-RESULTS[safety-manga-children]: safety rule by Claude, no switch: this drops them
    src.execute("DELETE FROM pick WHERE id IN (SELECT s.id FROM series s JOIN series_tags t ON t.series_id=s.id "
                "WHERE s.content_rating IN ('erotica','pornographic') AND t.tag_id IN (SELECT id FROM child_tag))")
    order = "ORDER BY 1"
    stats = {"series": 0, "titles": 0, "tags": 0, "links": 0, "relations": 0}

    say("titles")
    names: dict[int, tuple[str, str | None, str | None]] = {}
    title_rows, fts = [], []
    for sid, rows in _groups(src.execute(
            f"SELECT series_id, language, traits, title, is_primary FROM series_titles WHERE series_id IN pick {order}, position")):
        names[sid] = _title(rows)
        main, english, native = names[sid]
        seen: set[str] = set()
        for lang, _traits, text, _p in rows:
            if lang not in _LANGUAGES and text != main:
                continue
            n = norm_title(text)
            if not n:
                continue
            kind = "main" if text == main else "english" if text == english else "japanese" if text == native else "synonym"
            title_rows.append((sid, text, n, kind))
            if n not in seen:
                seen.add(n)
                fts.append((n, sid))

    say("series")
    series, extra, staff = [], [], []
    picked_tags: dict[int, list[tuple[int, float]]] = {}
    shots: set[int] = set()
    for sid, rows in _groups(src.execute(f"SELECT series_id, tag_id, weight, coalesce(is_spoiler,0) FROM series_tags WHERE series_id IN pick {order}")):
        if any(t in oneshot for t, _w, _s in rows):
            shots.add(sid)
        picked_tags[sid] = [(t, _WEIGHT.get(w, 0.6)) for t, w, spoiler in rows if not spoiler and t in tags]
    total_rank = max(1, src.execute("SELECT max(popularity_global_current) FROM series_stats WHERE series_id IN pick").fetchone()[0] or 1)
    for r in src.execute(
            "SELECT s.id, s.type, s.status, s.published_start_date, s.description, s.content_rating, s.total_chapters, s.final_volume, "
            "s.cover_url_template, s.anime_exists, s.anime_start, s.anime_end, s.authors, s.artists, x.rating, x.rating_count, "
            "x.popularity_global_current, s.original_language FROM series s JOIN series_stats x ON x.series_id=s.id WHERE s.id IN pick"):
        sid = r[0]
        if sid not in names:
            continue
        fmt, origin = _TYPES.get(r[1]) or (_OTHER_TYPES.get(r[1], "UNKNOWN"), _ORIGIN.get(r[17] or ""))
        if fmt == "MANGA" and (sid in shots or r[6] == 1):
            fmt = "ONE_SHOT"
        main, english, native = names[sid]
        cover = r[8].replace("{format}", "jpg") if r[8] and r[8].startswith("https://") else None
        about = clean_synopsis(_MARKUP.sub(lambda m: m.group(1) or "", r[4] or ""))
        series.append(dict(
            id=sid, title=main, title_english=english, title_japanese=native, format=fmt,
            episodes=int(r[6]) if r[6] else None, status=_STATUS.get(r[2], "UNKNOWN"),
            year=int(r[3][:4]) if r[3] and r[3][:4].isdigit() else None, synopsis=about,
            picture_url=cover and cover.replace("{width}", "480"), thumbnail_url=cover and cover.replace("{width}", "240"),
            origin_country=origin, is_adult=int(r[5] in ("erotica", "pornographic")),
            score=round(r[14] / 10, 3) if r[14] else None, popularity=r[15] or None,
            popularity_rank=(r[16] or total_rank) / total_rank, updated_at=now))
        extra.append((sid, r[7], int(r[9] or 0), r[10], r[11], r[5]))
        for role, people in (("original_creator", _names(r[12])), ("character_design", _names(r[13]))):
            staff += [(sid, p, role) for p in people]

    say("saving")
    ids = [(prov, pid, sid) for sid, p, pid in src.execute("SELECT series_id, provider, id FROM series_sources WHERE series_id IN pick AND id IS NOT NULL")
           if (prov := _PROVIDERS.get(p))]
    relations = [(a, b, _RELATIONS[k]) for a, b, k in src.execute(
        "SELECT series_id, to_series_id, relation_type FROM series_relationships WHERE series_id IN pick AND to_series_id IN pick")
        if k in _RELATIONS and a != b]
    merged = dict(src.execute("SELECT id, merged_with FROM series_merged"))
    keep = {s["id"] for s in series}
    with db.tx():
        db.kv_set("medium", "manga")
        db.kv_set("catalog.dedupe_version", 99)          # MangaBaka has merged duplicates already
        _follow_merges(db, merged, keep)
        cols = list(series[0]) if series else ["id"]
        db.executemany(f"INSERT INTO anime({','.join(cols)}) VALUES ({','.join('?' * len(cols))}) ON CONFLICT(id) DO UPDATE SET "
                       + ",".join(f"{c}=excluded.{c}" for c in cols if c != "id"), [tuple(s.values()) for s in series])
        for table in ("anime_titles", "anime_ids", "anime_tags", "anime_staff", "anime_relations", "manga_extra"):
            db.execute(f"DELETE FROM {table}")
        db.execute("DELETE FROM anime_titles_fts")
        db.executemany("INSERT OR IGNORE INTO anime_titles(anime_id, title, norm, kind) VALUES (?,?,?,?)",
                       [t for t in title_rows if t[0] in keep])
        db.executemany("INSERT INTO anime_titles_fts(norm, anime_id) VALUES (?,?)", [f for f in fts if f[1] in keep])
        db.executemany("INSERT OR IGNORE INTO anime_ids(provider, provider_id, anime_id) VALUES (?,?,?)",
                       ids + [("mangabaka", str(s), s) for s in keep])
        db.executemany("INSERT INTO manga_extra VALUES (?,?,?,?,?,?)", extra)
        db.executemany("INSERT OR IGNORE INTO anime_relations(anime_id, related_id, relation, source) VALUES (?,?,?,'mangabaka')",
                       [r for r in relations if r[0] in keep and r[1] in keep])
        stats["tags"] = _save_tags(db, tags, picked_tags, keep)
        _save_staff(db, staff)
        _franchises(db, relations, keep)
        db.execute("UPDATE tags SET doc_freq=(SELECT count(*) FROM anime_tags x WHERE x.tag_id=tags.id)")
        db.kv_set("catalog.manga", {"date": date, "license": LICENSE, "imported_at": now, "series": len(series)})
    stats.update(series=len(series), titles=len(title_rows), links=len(ids), relations=len(relations))
    log.info("manga catalog imported (%s): %s", date, stats)
    return stats


def _follow_merges(db: Database, merged: dict[int, int], keep: set[int]) -> None:
    """MangaBaka merged two entries: your rating, status and decisions follow to the surviving one."""
    for table in ("user_anime", "rec_decisions", "watch_progress", "user_tags"):
        for (old,) in db.query(f"SELECT DISTINCT anime_id FROM {table}"):
            new = merged.get(old)
            if new and new in keep:
                db.execute("INSERT OR IGNORE INTO anime(id, title) VALUES (?, '')", (new,))
                db.execute(f"UPDATE OR IGNORE {table} SET anime_id=? WHERE anime_id=?", (new, old))
                db.execute(f"DELETE FROM {table} WHERE anime_id=?", (old,))


def _save_tags(db: Database, tags: dict[int, Any], picked: dict[int, list[tuple[int, float]]], keep: set[int]) -> int:
    local: dict[int, int] = {}
    known = {r["norm"]: r["id"] for r in db.query("SELECT id, norm FROM tags WHERE origin='provider'")}
    for tid, (_id, name, genre, path, _rating) in tags.items():
        n = norm_tag(name)
        if path.split(" > ")[0] in _SKIP_ROOTS or n in _SKIP_TAGS:
            continue
        if n not in known:
            known[n] = db.execute("INSERT INTO tags(name, norm, origin, is_genre) VALUES (?,?,'provider',?)",
                                  (name.lower(), n, int(genre))).lastrowid
        local[tid] = known[n]
    rows = [(sid, local[t], w) for sid, ts in picked.items() if sid in keep for t, w in ts if t in local]
    db.executemany("INSERT OR IGNORE INTO anime_tags(anime_id, tag_id, source, score) VALUES (?,?,'mangabaka',?)", rows)
    return len(rows)


def _save_staff(db: Database, staff: list[tuple[int, str, str]]) -> None:
    norms = {p: norm_title(p) for _s, p, _r in staff}
    db.executemany("INSERT OR IGNORE INTO staff(name, norm, provider, provider_id) VALUES (?,?,'mangabaka',?)",
                   [(p, n, n) for p, n in norms.items() if n])
    ids = {r[1]: r[0] for r in db.query("SELECT id, provider_id FROM staff WHERE provider='mangabaka'")}
    db.executemany("INSERT OR IGNORE INTO anime_staff(anime_id, staff_id, role) VALUES (?,?,?)",
                   [(s, ids[norms[p]], role) for s, p, role in staff if norms[p] in ids])


def _franchises(db: Database, relations: list[tuple[int, int, str]], keep: set[int]) -> None:
    parent: dict[int, int] = {}

    def find(x: int) -> int:
        while parent.get(x, x) != x:
            parent[x] = parent.get(parent[x], parent[x])
            x = parent[x]
        return x
    for a, b, kind in relations:
        if kind in _SAME_STORY and a in keep and b in keep:
            ra, rb = find(a), find(b)
            if ra != rb:
                parent[max(ra, rb)] = min(ra, rb)
    db.execute("UPDATE anime SET franchise_id=id")
    db.executemany("UPDATE anime SET franchise_id=? WHERE id=?", [(find(a), a) for a in parent])


__all__ = ["LICENSE", "download_dump", "import_dump"]
