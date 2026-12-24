"""Watch history from your own Plex server.

Only GET requests, only to the configured address, and the token travels in a
header, never in an address that could end up in a log. Nothing about your
AnimeHound library is sent. (Plex can delete files through the same API, which is
why this module has no way to send anything but a GET.)

Episodes are recognised by the exact file, not by title. What was watched is only
ever added: ratings, statuses and progress set in AnimeHound stay as they are, and
an episode you marked unwatched here stays unwatched until you watch it again.
"""

from __future__ import annotations

import json
import time
from collections import Counter, defaultdict
from dataclasses import dataclass, field

import httpx

from .config import PlexSettings
from .db import Database, backup_db
from .library import Library
from .library.seasons import EpisodeFinder
from .torrents.manager import map_path

PAGE = 1000
OWNER = 1          # the account id of the server's owner, on every server


class PlexError(Exception):
    """Message is meant for the user."""


class PlexClient:
    def __init__(self, url: str, token: str, transport: httpx.BaseTransport | None = None):
        if not url.startswith(("http://", "https://")):
            raise PlexError(f"not a web address: {url}")
        self.url = url
        # no proxies and no redirects: the token goes to this address and nowhere else
        self._http = httpx.Client(base_url=url, timeout=60, follow_redirects=False, trust_env=False, transport=transport,
                                  headers={"X-Plex-Token": token, "Accept": "application/json"})

    def __enter__(self) -> "PlexClient":
        return self

    def __exit__(self, *_exc) -> None:
        self._http.close()

    def get(self, path: str, **params) -> dict:
        try:
            r = self._http.get(path, params=params)
        except httpx.HTTPError as e:
            raise PlexError(f"Plex does not answer at {self.url} ({type(e).__name__}). Is it running?") from None
        if r.status_code in (401, 403):
            raise PlexError("Plex refused the token. Connect again with: animehound plex connect")
        if r.status_code != 200:
            raise PlexError(f"Plex answered with an error (HTTP {r.status_code}) for {path}")
        try:
            return r.json()["MediaContainer"]
        except (ValueError, KeyError, TypeError):
            raise PlexError(f"what answers at {self.url} does not look like Plex") from None

    def all(self, path: str, **params) -> list[dict]:
        out: list[dict] = []
        while True:
            page = self.get(path, **params, **{"X-Plex-Container-Start": len(out), "X-Plex-Container-Size": PAGE})
            items = page.get("Metadata") or []
            out += items
            if not items or len(out) >= int(page.get("totalSize") or 0):
                return out


@dataclass
class Report:
    new: dict[int, dict[float, float]] = field(default_factory=dict)    # anime id -> {episode: when}
    titles: dict[int, str] = field(default_factory=dict)
    ratings: dict[int, float] = field(default_factory=dict)
    episodes: int = 0                    # new episodes
    known: int = 0                       # were recorded already
    not_anime: Counter = field(default_factory=Counter)      # show -> episodes; each a reason for leaving it out
    unsure: Counter = field(default_factory=Counter)         # not a confirmed match yet: see Review
    unknown_file: Counter = field(default_factory=Counter)   # not in a folder AnimeHound scans
    no_episode: Counter = field(default_factory=Counter)     # specials, bonus, seasons that can't be told apart
    gone: Counter = field(default_factory=Counter)           # in the history, but no longer in Plex
    completed: list[int] = field(default_factory=list)
    backup: str | None = None

    def summary(self) -> str:
        if not self.episodes and not self.ratings:
            return "nothing new to bring in"
        s = f"{self.episodes} episode{'s' * (self.episodes != 1)} of {len(self.new)} anime" if self.episodes else ""
        if self.completed:
            s += f", {len(self.completed)} now completed"
        if self.ratings:
            s += (", " if s else "") + f"{len(self.ratings)} rating{'s' * (len(self.ratings) != 1)}"
        return s


@dataclass
class _Play:
    key: str
    show: str
    paths: list[str]
    at: float


def _files(item: dict) -> list[str]:
    return [p["file"] for m in item.get("Media") or [] for p in m.get("Part") or [] if p.get("file")]


def _show(item: dict) -> str:
    return item.get("grandparentTitle") or item.get("title") or "?"


def _place(item: dict) -> tuple:
    return _show(item).casefold(), item.get("parentIndex"), item.get("index")


def _collect(plex: PlexClient, report: Report) -> tuple[list[_Play], list[tuple[str, float, list[str]]]]:
    """(finished plays, ratings as (key, 0-10, files))."""
    plays, ratings = [], []
    by_place: dict[tuple, list[dict]] = defaultdict(list)
    for sec in plex.get("/library/sections").get("Directory") or []:
        if sec.get("type") not in ("show", "movie"):
            continue
        path = f"/library/sections/{sec['key']}/all"
        items = plex.all(path, type=4 if sec["type"] == "show" else 1)
        for e in items:
            by_place[_place(e)].append(e)
            if e.get("viewCount"):
                plays.append(_Play(e.get("guid") or e["ratingKey"], _show(e), _files(e), float(e.get("lastViewedAt") or time.time())))
        rated = items
        if sec["type"] == "show":
            rated = plex.all(path, type=2)
            of_show = defaultdict(list)
            for e in items:
                of_show[e.get("grandparentRatingKey")] += _files(e)
        for x in rated:
            if x.get("userRating"):
                ratings.append((x.get("guid") or x["ratingKey"], float(x["userRating"]),
                                of_show[x["ratingKey"]] if sec["type"] == "show" else _files(x)))
    # Plays whose episode was removed from Plex (a rebuilt library, a moved folder) are only
    # in the history, without a file. The same episode of the same show, as it is in Plex now, has one.
    try:
        history = plex.all("/status/sessions/history/all", accountID=OWNER)
    except PlexError:
        history = []       # only the owner may read it; the watched marks above are complete without it
    gone = set()
    for h in history:
        if h.get("ratingKey") or h.get("type") not in ("episode", "movie") or h.get("accountID", OWNER) != OWNER:
            continue
        now = by_place.get(_place(h))
        if not now:
            if _place(h) not in gone:
                report.gone[_show(h)] += 1
            gone.add(_place(h))
            continue
        for e in now:
            plays.append(_Play(e.get("guid") or e["ratingKey"], _show(h), _files(e), float(h.get("viewedAt") or time.time())))
    return plays, ratings


def sync(db: Database, settings: PlexSettings, secrets: dict, *, paths=None, dry_run: bool = False,
         transport: httpx.BaseTransport | None = None) -> Report:
    token = (secrets.get("plex") or {}).get("token")
    if not token:
        raise PlexError("Plex is not connected yet. Run: animehound plex connect")
    report = Report()
    with PlexClient(settings.url, token, transport) as plex:
        plays, ratings = _collect(plex, report)

    files = {r["path"]: {**dict(r), "is_extra": bool(json.loads(r["parsed"] or "{}").get("is_extra"))} for r in db.query(
        "SELECT f.path, f.release_id, f.season, f.episode, f.episode_end, f.parsed, r.eff_class AS cls, r.eff_anime_id AS anime_id, "
        "a.title, a.episodes AS total FROM files f JOIN release_effective r ON r.id=f.release_id "
        "LEFT JOIN anime a ON a.id=r.eff_anime_id WHERE f.kind='video'")}
    finder = EpisodeFinder(db)

    def local(paths_: list[str]) -> list[dict]:
        return [files[q] for p in paths_ if (q := map_path(p, settings.path_map)) in files]

    before = db.kv_get("plex.seen")
    seen: dict[str, float] = dict(before or {})
    done: dict[str, float] = {}
    counted: set[str] = set()
    for p in sorted(plays, key=lambda p: -p.at):       # the latest play of an episode decides its date
        if p.key in counted:
            continue
        counted.add(p.key)
        found = local(p.paths)
        if not found:
            report.unknown_file[p.show] += 1
            continue
        anime = [f for f in found if f["cls"] == "anime" and f["anime_id"] is not None]
        if not anime:
            (report.not_anime if all(f["cls"] in ("non_anime", "ignored") for f in found) else report.unsure)[p.show] += 1
            continue
        targets = set()
        for f in anime:
            if f["episode"] is None and f["total"] == 1 and not f["is_extra"]:
                f = {**f, "episode": 1.0}               # a movie has no episode number
            t = finder.find(f)
            targets.add((t[0], tuple(t[1])) if t else None)
        if len(targets) != 1 or None in targets:        # nothing, or files that are not the same episode
            report.no_episode[p.show] += 1
            continue
        done[p.key] = p.at
        if seen.get(p.key, 0) >= p.at:
            report.known += 1
            continue
        anime_id, episodes = targets.pop()
        for e in episodes:
            report.new.setdefault(anime_id, {}).setdefault(e, p.at)

    for key, stars, paths_ in ratings:
        ids = {f["anime_id"] for f in local(paths_) if f["cls"] == "anime" and f["anime_id"] is not None and f["season"] != 0}
        if len(ids) != 1:
            continue
        anime_id = ids.pop()
        done["rating:" + key] = stars
        if seen.get("rating:" + key) != stars and \
                db.scalar("SELECT rating FROM user_anime WHERE anime_id=?", (anime_id,)) is None:
            report.ratings[anime_id] = min(stars, 10.0)

    for anime_id in list(report.new):
        have = {r[0] for r in db.query("SELECT episode FROM watch_progress WHERE anime_id=?", (anime_id,))}
        report.known += len(have & set(report.new[anime_id]))
        report.new[anime_id] = {e: at for e, at in report.new[anime_id].items() if e not in have}
        if not report.new[anime_id]:
            del report.new[anime_id]
    report.episodes = sum(map(len, report.new.values()))
    for i in {*report.new, *report.ratings}:
        report.titles[i] = db.scalar("SELECT title FROM anime WHERE id=?", (i,)) or "?"
    if dry_run:
        return report

    if before is None and (report.new or report.ratings):
        report.backup = str(backup_db(db, paths))       # the first sync can change a lot at once
    lib = Library(db)
    status = "SELECT status FROM user_anime WHERE anime_id=?"
    with db.tx():
        for anime_id, episodes in report.new.items():
            was = db.scalar(status, (anime_id,))
            lib.record_watched(anime_id, episodes)
            if was != "completed" and db.scalar(status, (anime_id,)) == "completed":
                report.completed.append(anime_id)
        for anime_id, stars in report.ratings.items():
            lib.set_rating([anime_id], stars)
        db.kv_set("plex.seen", {**seen, **done})
        db.kv_set("plex.last_sync", time.time())
    return report
