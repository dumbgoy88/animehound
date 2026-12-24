"""Watch history from Plex: matched by file, only ever added, and never a write to Plex."""

from __future__ import annotations

import time

import httpx
import pytest

from animehound.config import Settings
from animehound.db import Database
from animehound.library import Library
from animehound.library.media import episode_files, mark_watched_by_path, next_unwatched
from animehound.library.seasons import season_entries
from animehound.parsing import parse_name
from animehound.plex import PlexClient, PlexError, sync

SECRETS = {"plex": {"token": "tok-123"}}


def add_anime(db: Database, title: str, episodes: int, year: int = 2014, franchise: int | None = None, fmt: str = "TV") -> int:
    return db.execute("INSERT INTO anime(title, episodes, year, season, franchise_id, format) VALUES (?,?,?,?,?,?)",
                      (title, episodes, year, "SPRING", franchise, fmt)).lastrowid


def add_release(db: Database, name: str, anime_id: int | None, files, cls: str = "anime") -> list[str]:
    """files: (season, episode) pairs."""
    now = time.time()
    db.execute("INSERT OR IGNORE INTO library_roots(id, path, kind) VALUES (1, '/lib', 'torrent')")
    rid = db.execute("INSERT INTO releases(root_id, path, name, is_dir, auto_class, auto_anime_id, first_seen, last_seen) "
                     "VALUES (1,?,?,1,?,?,?,?)", (f"/lib/{name}", name, cls, anime_id, now, now)).lastrowid
    out = []
    for i, (s, e) in enumerate(files):
        p = f"/lib/{name}/{i:03d}.mkv"
        db.execute("INSERT INTO files(release_id, root_id, path, size, mtime_ns, kind, season, episode, first_seen, last_seen) "
                   "VALUES (?,1,?,1,1,'video',?,?,?,?)", (rid, p, s, e, now, now))
        out.append(p)
    return out


class FakePlex:
    """Answers like a Plex server and records what it was asked."""

    def __init__(self):
        self.shows: list[dict] = []
        self.episodes: list[dict] = []
        self.movies: list[dict] = []
        self.history: list[dict] = []
        self.requests: list[httpx.Request] = []

    def episode(self, show: str, s: int, e: int, path: str, at: int | None = None) -> dict:
        d = {"guid": f"plex://{show}/{s}/{e}", "ratingKey": f"{show}-{s}-{e}", "grandparentTitle": show, "grandparentRatingKey": show,
             "parentIndex": s, "index": e, "Media": [{"Part": [{"file": path}]}]}
        if at:
            d |= {"viewCount": 1, "lastViewedAt": at}
        self.episodes.append(d)
        return d

    def __call__(self, req: httpx.Request) -> httpx.Response:
        self.requests.append(req)
        if req.headers.get("X-Plex-Token") != "tok-123":
            return httpx.Response(401)
        q = req.url.params
        if req.url.path == "/library/sections":
            return httpx.Response(200, json={"MediaContainer": {"Directory": [{"key": "1", "type": "show"}, {"key": "2", "type": "movie"},
                                                                              {"key": "9", "type": "artist"}]}})
        rows = {"/library/sections/1/all": self.shows if q.get("type") == "2" else self.episodes,
                "/library/sections/2/all": self.movies, "/status/sessions/history/all": self.history}[req.url.path]
        a = int(q["X-Plex-Container-Start"])
        return httpx.Response(200, json={"MediaContainer": {"totalSize": len(rows), "Metadata": rows[a:a + 2]}})   # small pages


@pytest.fixture
def plex():
    return FakePlex()


def run(db, plex, **kw):
    return sync(db, Settings().plex, SECRETS, transport=httpx.MockTransport(plex), **kw)


def status(db, aid):
    r = db.one("SELECT status, rating, episodes_watched FROM user_anime WHERE anime_id=?", (aid,))
    return tuple(r) if r else None


def test_finished_and_half_watched(db, plex):
    a, b = add_anime(db, "Alpha Show", 2), add_anime(db, "Beta Show", 12)
    fa = add_release(db, "Alpha", a, [(None, 1), (None, 2)])
    fb = add_release(db, "Beta", b, [(None, n) for n in range(1, 13)])
    plex.episode("Alpha", 1, 1, fa[0], 1000)
    plex.episode("Alpha", 1, 2, fa[1], 2000)
    for n in range(1, 13):
        plex.episode("Beta", 1, n, fb[n - 1], 3000 if n <= 3 else None)

    dry = run(db, plex, dry_run=True)
    assert dry.episodes == 5 and status(db, a) is None and db.kv_get("plex.seen") is None

    r = run(db, plex)
    assert r.episodes == 5 and r.completed == [a] and r.backup
    assert status(db, a) == ("completed", None, 2) and status(db, b) == ("watching", None, 3)
    assert db.scalar("SELECT watched_at FROM watch_progress WHERE anime_id=? AND episode=1", (a,)) == 1000    # Plex's date
    assert next_unwatched(db, b)["episode"] == 4
    again = run(db, plex)
    assert again.episodes == 0 and again.summary() == "nothing new to bring in"
    # Plex was only ever read, and the token was never part of an address
    assert {q.method for q in plex.requests} == {"GET"} and not any("tok-123" in str(q.url) for q in plex.requests)


def test_what_you_set_here_wins(db, plex):
    a, b = add_anime(db, "Alpha Show", 12), add_anime(db, "Beta Show", 12)
    fa, fb = add_release(db, "Alpha", a, [(None, 1)]), add_release(db, "Beta", b, [(None, 1)])
    lib = Library(db)
    lib.set_status([a], "dropped")
    lib.set_rating([a], 3)
    e = plex.episode("Alpha", 1, 1, fa[0], 1000)
    plex.episode("Beta", 1, 1, fb[0], 1000)
    plex.shows = [{"ratingKey": "Alpha", "guid": "s/a", "userRating": 9.0}, {"ratingKey": "Beta", "guid": "s/b", "userRating": 8.0}]
    r = run(db, plex)
    assert status(db, a) == ("dropped", 3, 1) and status(db, b) == ("watching", 8, 1) and r.ratings == {b: 8.0}
    lib.mark_episode(a, 1, False)              # unmarked, and the rating removed, on purpose
    lib.set_rating([b], None)
    assert run(db, plex).episodes == 0 and status(db, b)[1] is None
    e["lastViewedAt"] = 5000                   # seen once more
    assert run(db, plex).episodes == 1


def test_only_confirmed_anime_and_real_episodes(db, plex):
    a = add_anime(db, "Alpha Show", 12)
    ok = add_release(db, "Alpha", a, [(None, 1), (0, 1)])
    tv = add_release(db, "Western", None, [(1, 1)], cls="non_anime")
    maybe = add_release(db, "Maybe", a, [(None, 5)], cls="probable")
    plex.episode("Alpha", 0, 1, ok[1], 1000)
    plex.episode("Western", 1, 1, tv[0], 1000)
    plex.episode("Maybe", 1, 5, maybe[0], 1000)
    plex.episode("Elsewhere", 1, 1, "/other/x.mkv", 1000)
    r = run(db, plex)
    assert r.episodes == 0 and status(db, a) is None
    assert dict(r.no_episode) == {"Alpha": 1} and dict(r.not_anime) == {"Western": 1}
    assert dict(r.unsure) == {"Maybe": 1} and dict(r.unknown_file) == {"Elsewhere": 1}


def test_movie_and_old_history(db, plex):
    m, a = add_anime(db, "Some Movie", 1, fmt="MOVIE"), add_anime(db, "Alpha Show", 12)
    fm, fa = add_release(db, "Movie", m, [(None, None)]), add_release(db, "Alpha", a, [(None, 1), (None, 2)])
    plex.movies = [{"guid": "m", "ratingKey": "m", "title": "Some Movie", "viewCount": 1, "lastViewedAt": 5, "Media": [{"Part": [{"file": fm[0]}]}]}]
    plex.episode("Alpha", 1, 1, fa[0])
    plex.episode("Alpha", 1, 2, fa[1])
    old = {"type": "episode", "grandparentTitle": "Alpha", "parentIndex": 1, "viewedAt": 77, "accountID": 1}
    plex.history = [old | {"index": 1},                                     # its item is gone: only the history knows
                    old | {"index": 2, "ratingKey": "Alpha-1-2"},           # still there and not watched: unmarked in Plex
                    old | {"index": 2, "accountID": 7},                     # someone else's
                    old | {"index": 1, "grandparentTitle": "Deleted Show"}]
    r = run(db, plex)
    assert status(db, m)[0] == "completed" and r.new[a] == {1: 77} and dict(r.gone) == {"Deleted Show": 1}


def test_seasons_of_one_batch(db, plex):
    s1, s2 = add_anime(db, "Gamma", 3, 2014, 901), add_anime(db, "Gamma Second", 2, 2016, 901)
    paths = add_release(db, "Gamma S1-S2", s1, [(1, 1), (1, 2), (1, 3), (2, 1), (2, 2), (2, 3)])    # S02E03 is an OVA
    plex.episode("Gamma", 2, 1, paths[3], 1000)
    plex.episode("Gamma", 2, 3, paths[5], 1000)
    r = run(db, plex)
    assert r.new == {s2: {1: 1000}} and dict(r.no_episode) == {"Gamma": 1} and status(db, s1) is None
    # the player and the episode list count it the same way
    assert mark_watched_by_path(db, paths[4]) and status(db, s2)[0] == "completed"
    assert [f["watched"] for f in episode_files(db, s1)] == [False] * 3 + [True, True, False]
    for p in paths[:3]:
        mark_watched_by_path(db, p)
    assert status(db, s1)[0] == "completed" and next_unwatched(db, s1) is None


def test_a_season_that_does_not_fit_is_not_guessed(db):
    base = add_anime(db, "Delta", 3, 2014, 902)
    add_anime(db, "Delta Wan!", 3, 2015, 902)                       # a spin-off, not season 2
    add_anime(db, "Delta 2", 5, 2016, 902)
    add_release(db, "Delta S1-S3", base, [(1, 1), (1, 2), (1, 3), (2, 1), (2, 2), (2, 3), (2, 4), (3, 1)])
    t = season_entries(db, 1, base)
    assert t[1].anime_id == base and t[2] is None and t[3] is None
    long = add_anime(db, "Epsilon", 5)
    add_release(db, "Epsilon S1-S2", long, [(1, 1), (1, 2), (1, 3), (2, 1), (2, 2)])
    assert season_entries(db, 2, long)[2].offset == 3               # one entry: the numbering goes on


def test_errors_are_readable(db, plex):
    with pytest.raises(PlexError, match="plex connect"):
        sync(db, Settings().plex, {})
    with pytest.raises(PlexError, match="refused the token"):
        sync(db, Settings().plex, {"plex": {"token": "old"}}, transport=httpx.MockTransport(plex))

    def down(req):
        raise httpx.ConnectError("no")
    with pytest.raises(PlexError, match="Is it running"):
        sync(db, Settings().plex, SECRETS, transport=httpx.MockTransport(down))
    with pytest.raises(PlexError, match="web address"):
        PlexClient("file:///etc", "x")


def test_a_number_range_in_a_title_is_not_the_episode():
    p = parse_name("[Grp]_Zeta_6-17_03_[8DDE2DF1].mkv")
    assert (p.episode, p.episode_end) == (3, None)
    p = parse_name("[Grp] Zeta - 01-02 [1080p].mkv")
    assert (p.episode, p.episode_end) == (1, 2)


def test_from_the_tui(monkeypatch):
    import asyncio

    from animehound.core import App
    from animehound.plex import Report
    from animehound.tui.app import AnimeHoundTUI

    async def go():
        app = AnimeHoundTUI(App())
        said: list[tuple[str, str]] = []
        monkeypatch.setattr(app, "notify", lambda m, **k: said.append((str(m), k.get("severity", "information"))))
        async with app.run_test(size=(120, 40)) as pilot:
            async def sync_once():
                app.action_plex()
                for _ in range(200):
                    await pilot.pause(0.02)
                    if not app._plex_running:
                        break
                await pilot.pause(0.1)
            await sync_once()
            assert any("not connected" in m and sev == "error" for m, sev in said)
            monkeypatch.setattr(App, "sync_plex", lambda self, dry_run=False: Report(new={1: {1: 5}}, episodes=1, titles={1: "x"}))
            await sync_once()
            assert any("1 episode of 1 anime" in m for m, _ in said)
            app.toggle_plex_start()
            assert app.core.reload_settings().plex.sync_on_start
    asyncio.run(go())
