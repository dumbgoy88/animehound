"""Synopses, real popularity, staff, themes and fan recommendations for the whole catalog.

The offline anime database has titles, tags and studios, but no synopses, no
member counts, no staff and no "if you liked X, try Y" links. Live providers
have them, but only one title at a time, which means telling a website which
anime you own. This module reads one public dump instead (*Anime Dataset 2025*
by Aditya Ratan, CC BY-NC-SA 4.0, collected from MyAnimeList): the same five
files for everybody, so nothing about your library leaves the machine.

Everything is keyed by MyAnimeList id, fills only fields nobody better has
filled, and can be re-imported at any time.
"""

from __future__ import annotations

import ast
import csv
import logging
import re
import time
from pathlib import Path
from typing import Callable, Iterator

import httpx

from ..db import Database
from ..fetch import private_file, save
from .normalize import GENRE_TAGS, norm_tag, norm_title

log = logging.getLogger("animehound.catalog")

DATASET = "neelagiriaditya/anime-dataset-jan-1917-to-oct-2025"
URL = f"https://www.kaggle.com/api/v1/datasets/download/{DATASET}?fileName=datasets/"
FILES = ("details.csv", "recommendations.csv", "person_anime_works.csv", "person_details.csv")
SOURCE = "mal_dataset"
LICENSE = "CC BY-NC-SA 4.0"
MAX_FILE = 200 * 1024 * 1024

# first match wins; checked against each comma-separated credit without its "(ep 3)" note
_ROLES = [
    (re.compile(r"^(chief |series |general )?director$"), "director"),
    (re.compile(r"^(series composition|script|screenplay|story)$"), "writer"),
    (re.compile(r"^(original creator|original story|original work)$"), "original_creator"),
    (re.compile(r"^music$"), "composer"),
    (re.compile(r"^(original )?character design$"), "character_design"),
    (re.compile(r"^art director$"), "art_director"),
    (re.compile(r"^sound director$"), "sound_director"),
    (re.compile(r"^(chief )?animation director$"), "animation_director"),
]
_NOTE = re.compile(r"\s*\([^)]*\)")
# "(ep 4)": one episode of a long show says little about whose show it is
_ONE_EPISODE = re.compile(r"\((?:eps? |ep\.|op|ed|oped)", re.I)
_CREDIT = re.compile(r"\s*(?:\((?:source|adapted from)[^)]*\)|\[written by mal rewrite\])\s*$", re.I)

_SOURCES = {"Manga": "MANGA", "Web manga": "WEB_MANGA", "4-koma manga": "MANGA", "Light novel": "LIGHT_NOVEL",
            "Visual novel": "VISUAL_NOVEL", "Novel": "NOVEL", "Web novel": "WEB_NOVEL", "Original": "ORIGINAL",
            "Game": "VIDEO_GAME", "Card game": "GAME", "Picture book": "PICTURE_BOOK", "Book": "NOVEL",
            "Other": "OTHER", "Mixed media": "MULTIMEDIA_PROJECT"}


def download(dest: Path, progress: Callable[[str, int, int | None], None] | None = None,
             client: httpx.Client | None = None) -> list[Path]:
    """Fetch the dataset files that are not in ``dest`` yet (about 60 MB in total)."""
    dest.mkdir(parents=True, exist_ok=True)
    own = client is None
    client = client or httpx.Client(timeout=120.0, follow_redirects=True,
                                    headers={"User-Agent": "AnimeHound/0.1 (local catalog import)"})
    out = []
    try:
        for name in FILES:
            path = dest / name
            if not path.exists():
                with private_file(path) as fh, client.stream("GET", URL + name) as r:
                    save(r, fh, most=MAX_FILE, name=name,
                         progress=(lambda done, total, n=name: progress(n, done, total)) if progress else None)
            out.append(path)
    finally:
        if own:
            client.close()
    return out


def _rows(path: Path) -> Iterator[dict[str, str]]:
    csv.field_size_limit(10_000_000)
    with path.open(encoding="utf-8", newline="") as fh:
        yield from csv.DictReader(fh)


def _list(text: str | None) -> list[str]:
    try:
        v = ast.literal_eval(text or "[]")
    except (ValueError, SyntaxError):
        return []
    return [str(x) for x in v] if isinstance(v, list) else []


def _int(text: str | None) -> int | None:
    try:
        return int(float(text or ""))
    except ValueError:
        return None


def clean_synopsis(text: str | None) -> str | None:
    """Drop the trailing "(Source: ...)" / "[Written by MAL Rewrite]" credits."""
    text = (text or "").strip()
    while True:
        cut = _CREDIT.sub("", text)
        if cut == text:
            return text or None
        text = cut


def staff_roles(position: str) -> set[str]:
    """Normalized roles in a credit line such as ``Script, Series Composition``."""
    out = set()
    for part in re.split(r",\s*(?![^()]*\))", position):
        if _ONE_EPISODE.search(part):
            continue
        name = _NOTE.sub("", part).strip().casefold()
        for rx, role in _ROLES:
            if rx.match(name):
                out.add(role)
                break
    return out


def import_details(db: Database, src: Path, progress: Callable[[str], None] | None = None, *,
                   derive: bool = True) -> dict[str, int]:
    """Import whichever dataset files exist in ``src``. All or nothing, and safe to repeat. The files are read
    first; the database is locked only to write. ``derive=False``: the caller runs recompute_derived itself."""
    from .importer import recompute_derived
    say = progress or (lambda _m: None)
    now = time.time()
    local: dict[int, int] = {}
    for a, pid in db.query("SELECT anime_id, provider_id FROM anime_ids WHERE provider='mal' ORDER BY anime_id DESC"):
        if pid.isdigit():
            local[int(pid)] = a
    stats = {"titles": 0, "synopses": 0, "tags": 0, "staff": 0, "recommendations": 0}
    write: list[Callable[[], None]] = []
    if (src / "details.csv").exists():
        say("synopses, popularity and themes")
        write.append(_import_titles(db, src / "details.csv", local, now, stats))
    if (src / "recommendations.csv").exists():
        say("fan recommendations")
        pairs = set()
        for r in _rows(src / "recommendations.csv"):
            a, b = local.get(_int(r.get("mal_id")) or -1), local.get(_int(r.get("recommendation_mal_id")) or -1)
            if a and b and a != b:
                pairs.add((a, b))
        stats["recommendations"] = len(pairs)

        def write_recs() -> None:
            db.execute("DELETE FROM anime_recs WHERE source=?", (SOURCE,))
            db.executemany("INSERT OR REPLACE INTO anime_recs(anime_id, rec_anime_id, weight, source) "
                           "VALUES (?,?,1,?)", [(a, b, SOURCE) for a, b in sorted(pairs)])
        write.append(write_recs)
    if (src / "person_anime_works.csv").exists() and (src / "person_details.csv").exists():
        say("staff")
        write.append(_import_staff(db, src, local, stats))
    say("saving")
    with db.tx():
        for step in write:
            step()
        db.kv_set("catalog.details", {"dataset": DATASET, "license": LICENSE, "imported_at": now, **stats})
    if derive:
        say("popularity ranks")
        recompute_derived(db)
    log.info("catalog details imported: %s", stats)
    return stats


def _import_titles(db: Database, path: Path, local: dict[int, int], now: float,
                   stats: dict[str, int]) -> Callable[[], None]:
    """Read the file -> the step that writes it."""
    have = {r["id"]: r for r in db.query("SELECT id, synopsis, popularity, source_material, is_adult FROM anime")}
    owner = {(r["anime_id"], r["field"]): r["provider"] for r in db.query(
        "SELECT anime_id, field, provider FROM field_provenance WHERE field IN "
        "('synopsis','popularity','source_material','is_adult')")}
    updates: dict[str, list[tuple]] = {"synopsis": [], "popularity": [], "source_material": [], "is_adult": []}
    tags: set[tuple[int, str]] = set()
    names: dict[str, str] = {}
    for r in _rows(path):
        a = local.get(_int(r.get("mal_id")) or -1)
        if a is None:
            continue
        stats["titles"] += 1
        new = {"synopsis": clean_synopsis(r.get("synopsis")), "popularity": _int(r.get("members")) or None,
               "source_material": _SOURCES.get(r.get("source") or ""),
               "is_adult": 1 if (r.get("rating") or "").startswith("Rx") and not have[a]["is_adult"] else None}
        for field, value in new.items():
            mine = owner.get((a, field)) == SOURCE
            if value is not None and (mine or not have[a][field]):
                updates[field].append((value, a))
                stats["synopses"] += field == "synopsis"
        for col in ("genres", "themes", "demographics"):
            for name in _list(r.get(col)):
                n = norm_tag(name)
                names.setdefault(n, name.lower())
                tags.add((a, n))
    stats["tags"] = len(tags)

    def write() -> None:
        db.execute("DELETE FROM anime_tags WHERE source=?", (SOURCE,))
        db.executemany("INSERT OR IGNORE INTO tags(name, norm, origin, is_genre) VALUES (?,?,'provider',?)",
                       [(name, n, int(n in GENRE_TAGS)) for n, name in names.items()])
        tag_ids = {r["norm"]: r["id"] for r in db.query("SELECT id, norm FROM tags WHERE origin='provider'")}
        for field, rows in updates.items():     # field names are the fixed keys above
            db.executemany(f"UPDATE anime SET {field}=? WHERE id=?", rows)
            db.executemany("INSERT OR REPLACE INTO field_provenance(anime_id, field, provider, fetched_at) VALUES (?,?,?,?)",
                           [(a, field, SOURCE, now) for _v, a in rows])
        db.execute("UPDATE anime SET updated_at=? WHERE id=(SELECT min(id) FROM anime)", (now,))   # new feature version
        db.executemany("INSERT OR IGNORE INTO anime_tags(anime_id, tag_id, source, score) VALUES (?,?,?,1)",
                       sorted((a, tag_ids[n], SOURCE) for a, n in tags))
    return write


def _import_staff(db: Database, src: Path, local: dict[int, int], stats: dict[str, int]) -> Callable[[], None]:
    """Read the credits -> the step that writes them."""
    credits: set[tuple[int, int, str, str]] = set()
    for r in _rows(src / "person_anime_works.csv"):
        a, person = local.get(_int(r.get("anime_mal_id")) or -1), _int(r.get("person_mal_id"))
        if a and person:
            for role in staff_roles(r.get("position") or ""):
                credits.add((a, person, role, (r.get("position") or "")[:120]))
    need = {c[1] for c in credits}
    people = [(r["name"].strip(), norm_title(r["name"]), str(pid)) for r in _rows(src / "person_details.csv")
              if (pid := _int(r.get("person_mal_id"))) in need and (r.get("name") or "").strip()]
    # AniList credits are the same people under other ids: keep AniList where it has a title already
    done = {r[0] for r in db.query("SELECT DISTINCT x.anime_id FROM anime_staff x JOIN staff s ON s.id=x.staff_id "
                                   "WHERE s.provider='anilist'")}
    named = {int(p[2]) for p in people}
    rows = sorted(c for c in credits if c[1] in named and c[0] not in done)
    stats["staff"] = len(rows)

    def write() -> None:
        db.execute("DELETE FROM anime_staff WHERE staff_id IN (SELECT id FROM staff WHERE provider='mal')")
        db.executemany("INSERT INTO staff(name, norm, provider, provider_id) VALUES (?,?,'mal',?) "
                       "ON CONFLICT(provider, provider_id) DO UPDATE SET name=excluded.name, norm=excluded.norm", people)
        ids = {int(r[1]): r[0] for r in db.query("SELECT id, provider_id FROM staff WHERE provider='mal'")}
        db.executemany("INSERT OR IGNORE INTO anime_staff(anime_id, staff_id, role, raw_role) VALUES (?,?,?,?)",
                       [(a, ids[p], role, raw) for a, p, role, raw in rows])
    return write


__all__ = ["DATASET", "FILES", "clean_synopsis", "download", "import_details", "staff_roles"]
