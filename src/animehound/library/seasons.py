"""Which catalog entry and episode a video file is.

Catalogs list every season of a show as its own entry, but a batch often holds
several seasons, and the whole release is matched to the first one. Counting
"S02E01" of such a batch as episode 1 of season 1 would be wrong, so the seasons
are told apart here. The rule is strict on purpose: a season that does not
clearly belong to one entry gets no answer instead of a guess.
"""

from __future__ import annotations

import json
from dataclasses import dataclass

from ..db import Database

_QUARTER = {"WINTER": 0, "SPRING": 1, "SUMMER": 2, "FALL": 3}
_SURPLUS = 2        # specials that a batch numbers after the last episode
_MAX_RANGE = 4      # "01-02" in a file name is a double episode; "6-17" is part of a title


@dataclass(frozen=True)
class SeasonEntry:
    anime_id: int
    episodes: int | None      # numbers above this are specials, not episodes
    offset: int = 0           # seasons of one long entry continue its numbering


def _main_episodes(db: Database, release_id: int) -> dict[int, set[float]]:
    out: dict[int, set[float]] = {}
    for r in db.query("SELECT season, episode, parsed FROM files WHERE release_id=? AND kind='video' "
                      "AND is_partial=0", (release_id,)):
        season = 1 if r["season"] is None else r["season"]
        if season == 0 or r["episode"] is None or json.loads(r["parsed"] or "{}").get("is_extra"):
            continue
        out.setdefault(season, set()).add(r["episode"])
    return out


def season_entries(db: Database, release_id: int, anime_id: int) -> dict[int, SeasonEntry | None]:
    """For a release with several seasons: season number -> its catalog entry (None = can't tell).
    Empty for every other release, where the release's own match counts."""
    eps = _main_episodes(db, release_id)
    if len(eps) < 2:
        return {}
    out: dict[int, SeasonEntry | None] = dict.fromkeys(eps)
    base = db.one("SELECT franchise_id, format, episodes FROM anime WHERE id=?", (anime_id,))
    if base is None:
        return out
    if 1 in eps:
        out[1] = SeasonEntry(anime_id, None)
    # one entry for the whole run: the seasons add up to exactly its episode count
    if base["episodes"] and sorted(eps) == list(range(1, len(eps) + 1)) and \
            sum(len(e) for e in eps.values()) == base["episodes"] and all(_complete(e, len(e)) for e in eps.values()):
        offset = 0
        for s in sorted(eps):
            out[s] = SeasonEntry(anime_id, len(eps[s]), offset)
            offset += len(eps[s])
        return out
    if base["franchise_id"] is None:
        return out
    chain = [dict(r) for r in db.query(
        "SELECT id, year, season, episodes FROM anime WHERE franchise_id=? AND format=? AND year IS NOT NULL "
        "AND episodes > 1 AND duplicate_of IS NULL", (base["franchise_id"], base["format"]))]
    chain.sort(key=lambda a: (a["year"], _QUARTER.get(str(a["season"]).upper(), 4), a["id"]))
    if not chain or chain[0]["id"] != anime_id:
        return out
    exact, near = {}, {}
    for s, e in eps.items():
        a = chain[s - 1] if 0 < s <= len(chain) else None
        if a and _complete(e, a["episodes"]):
            entry = SeasonEntry(a["id"], a["episodes"])
            near[s] = entry
            if len(e) == a["episodes"]:
                exact[s] = entry
    # a few extra files are fine when every season fits; if one doesn't, the order may be off
    out.update(near if len(near) == len(eps) else exact)
    return out


def _complete(have: set[float], episodes: int) -> bool:
    return set(range(1, episodes + 1)) <= have and len(have) <= episodes + _SURPLUS and max(have) <= episodes + _SURPLUS


class EpisodeFinder:
    """Answers ``find(file)`` for many files; season tables are worked out once per release."""

    def __init__(self, db: Database):
        self.db = db
        self._tables: dict[tuple[int, int], dict[int, SeasonEntry | None]] = {}

    def find(self, f: dict) -> tuple[int, list[float]] | None:
        """(anime id, episode numbers) of a main episode. ``f`` needs release_id, anime_id,
        season, episode, episode_end and is_extra. None for bonus material, specials
        (their numbering is not the episode numbering) and seasons that can't be told apart."""
        if f["anime_id"] is None or f["is_extra"] or f["season"] == 0 or f["episode"] is None:
            return None
        key = (f["release_id"], f["anime_id"])
        if key not in self._tables:
            self._tables[key] = season_entries(self.db, *key)
        table = self._tables[key]
        first, last = f["episode"], f["episode_end"]
        eps = [first]
        if last is not None and first < last < first + _MAX_RANGE and float(first).is_integer():
            eps = [float(n) for n in range(int(first), int(last) + 1)]
        if not table:
            return f["anime_id"], eps
        entry = table.get(1 if f["season"] is None else f["season"])
        if entry is None or (entry.episodes is not None and eps[-1] > entry.episodes):
            return None
        return entry.anime_id, [e + entry.offset for e in eps]
