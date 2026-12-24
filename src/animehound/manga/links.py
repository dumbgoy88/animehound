"""The same story in two media: which anime you know as manga, and the other way round."""

from __future__ import annotations

import re
import threading
from collections import defaultdict
from dataclasses import dataclass, field

from ..catalog.normalize import season_from_title
from ..db import Database
from ..recommend import fans

_CHAPTER = re.compile(r"\bChap(?:ter)?s?\.?\s*(\d+)(?:\.\d+)?(\s*Page)?", re.I)
_SEASON = re.compile(r"\(S(\d+)")


@dataclass
class CrossMedia:
    """What the other medium adds to a recommender (``Recommender.cross``)."""
    seeds: list[tuple[int, float, str]] = field(default_factory=list)      # fan-model column, weight, title
    known: dict[int, dict] = field(default_factory=dict)                   # id here -> what you know from there


def adapted_until(anime_end: str | None, seen_season: int | None = None) -> tuple[int, int, int | None] | None:
    """Where the anime stops -> (last chapter, chapter to continue from, season this is about or None for all).

    "Vol 8, Chap 63 (S1) / Vol 16, Chap 137 (S2)" is one entry per season. Only the first chapter of an
    entry counts: remarks such as "Skips 71 - Also adapted Chap 108" follow it. A chapter that was only
    adapted up to some page is the one to continue with."""
    stops = []
    for part in (anime_end or "").split(" / "):
        m = _CHAPTER.search(part)
        if m:
            season = _SEASON.search(part)
            n = int(m.group(1))
            stops.append((n, n if m.group(2) else n + 1, int(season.group(1)) if season else None))
    if not stops:
        return None
    last = max(stops, key=lambda s: s[0])
    if seen_season is not None and last[2] is not None and last[2] > seen_season:
        known = [s for s in stops if s[2] is not None and s[2] <= seen_season]
        if known:
            return max(known, key=lambda s: s[0])
    return last[0], last[1], None


_cache: dict[tuple, dict[int, int]] = {}
_lock = threading.Lock()


def adaptations(anime_db: Database, manga_db: Database) -> dict[int, int]:
    """anime id -> series id of the manga it adapts, matched by title.

    MangaBaka knows that a manga has an anime but not which one, so both sides
    must agree: a shared title, the anime not older than the manga, and nothing
    on the anime's side saying it came from somewhere else."""
    key = (anime_db.path, manga_db.path, str(anime_db.kv_get("catalog.offline_db.imported_at")),
           str(anime_db.kv_get("catalog.details")), str(manga_db.kv_get("catalog.manga")))
    with _lock:
        if key in _cache:
            return _cache[key]
        by_title: dict[str, list[tuple[int, int, int, float]]] = defaultdict(list)
        for sid, norm, year, has, rank in manga_db.query(
                "SELECT t.anime_id, t.norm, a.year, x.has_anime, a.popularity_rank FROM anime_titles t "
                "JOIN anime a ON a.id=t.anime_id JOIN manga_extra x ON x.series_id=a.id "
                "WHERE x.has_anime=1 AND length(t.norm)>=3"):
            by_title[norm].append((sid, year or 0, has, rank if rank is not None else 1.0))
        votes: dict[int, dict[int, int]] = defaultdict(lambda: defaultdict(int))
        for aid, norm, year, source in anime_db.query(
                "SELECT t.anime_id, t.norm, a.year, a.source_material FROM anime_titles t JOIN anime a ON a.id=t.anime_id "
                "WHERE a.duplicate_of IS NULL AND a.format!='MUSIC'"):
            for sid, began, has, _rank in by_title.get(norm, ()):
                adapted = has and source in ("MANGA", "WEB_MANGA", None, "OTHER")
                if adapted and (not year or not began or began <= year + 1):
                    votes[aid][sid] += 1
        rank = {s[0]: s[3] for rows in by_title.values() for s in rows}
        out = {aid: max(v, key=lambda s: (v[s], -rank[s])) for aid, v in votes.items()}
        _cache.clear()
        _cache[key] = out
        return out


def _likes(db: Database, medium: str, model: fans.FanModel | None, scale: float) -> list[tuple[int, float, str]]:
    from ..recommend.profile import training_weights
    if model is None:
        return []
    col = {int(m): model.first[medium] + k for k, m in enumerate(model.ids[medium])}
    weights = {a: w for a, w in training_weights(db).items() if w >= 0.5}
    out = []
    for a, pid, title in db.query("SELECT i.anime_id, i.provider_id, a.title FROM anime_ids i JOIN anime a ON a.id=i.anime_id "
                                  "WHERE i.provider='mal'"):
        if a in weights and pid.isdigit() and int(pid) in col:
            out.append((col[int(pid)], scale * weights[a], title))
    return out


def for_anime(anime_db: Database, manga_db: Database) -> CrossMedia:
    """What your reading says about the anime catalog. Only direct adaptations: in testing, a
    reader's manga taste as a whole did not predict which anime they love."""
    read = {r["anime_id"]: dict(r) for r in manga_db.query(
        "SELECT u.anime_id, u.status, u.rating, coalesce(u.episodes_watched,0) AS read, a.title, a.episodes AS total "
        "FROM user_anime u JOIN anime a ON a.id=u.anime_id WHERE u.status IN ('completed','watching','on_hold') "
        "AND u.not_interested=0")}
    out = CrossMedia()
    for aid, sid in adaptations(anime_db, manga_db).items():
        m = read.get(sid)
        if m and (m["read"] >= 5 or m["status"] == "completed" or (m["rating"] or 0) >= 7):
            chapters = f", {m['read']} chapters" if m["read"] else ""
            out.known[aid] = {**m, "note": f"You've read the manga ({m['title']}{chapters})"}
    return out


def for_manga(anime_db: Database, manga_db: Database, seed_scale: float = 0.0) -> CrossMedia:
    """The manga behind anime you know, and where to continue after the last episode."""
    seen = {r["anime_id"]: dict(r) for r in anime_db.query(
        "SELECT u.anime_id, u.status, u.rating, u.favorite, a.title, a.franchise_id FROM user_anime u "
        "JOIN anime a ON a.id=u.anime_id WHERE (u.rating IS NOT NULL OR u.status IN ('completed','watching') OR u.favorite=1) "
        "AND u.not_interested=0")}
    ends = {r[0]: r[1] for r in manga_db.query("SELECT series_id, anime_end FROM manga_extra WHERE anime_end IS NOT NULL")}
    total = {r[0]: r[1] for r in manga_db.query("SELECT id, episodes FROM anime WHERE episodes IS NOT NULL")}
    # how far into each series you got: "2nd Season" and the like among the titles you know
    season: dict[int, int] = {}
    for a in seen.values():
        season[a["franchise_id"]] = max(season.get(a["franchise_id"], 1), season_from_title(a["title"]) or 1)
    out = CrossMedia()
    if seed_scale:
        out.seeds = _likes(anime_db, "anime", fans.load(manga_db), seed_scale)
    for aid, sid in adaptations(anime_db, manga_db).items():
        a = seen.get(aid)
        if a is None or (a["rating"] is not None and a["rating"] < 6):
            continue
        have = out.known.get(sid)
        if have and (have["rating"] or 0) >= (a["rating"] or 0):
            continue
        stop = adapted_until(ends.get(sid), season[a["franchise_id"]])
        liked = f"You rated the anime {a['rating']:g}/10" if a["rating"] else "You've seen the anime"
        note = f"{liked} ({a['title']})"
        more = bool(stop and total.get(sid) and total[sid] > stop[0])
        if more:
            what = f"season {stop[2]}" if stop[2] else "it"
            note += f"; {what} stops at chapter {stop[0]} of {total[sid]}, so continue from {stop[1]}"
        out.known[sid] = {**a, "end": stop[0] if more else None, "note": note}
    return out


__all__ = ["CrossMedia", "adaptations", "adapted_until", "for_anime", "for_manga"]
