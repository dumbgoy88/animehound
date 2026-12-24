"""Nothing may limit results without a label: every marker in the code has a row in LIMITS.md and the other way round."""

from __future__ import annotations

import re
from pathlib import Path

import httpx
import pytest

from animehound.config import LimitSettings, Settings, load_settings
from animehound.library import EntryFilter, Library
from animehound.limits import BY_NAME, LIMITS, state, switch
from animehound.recommend.engine import RecParams, Recommender

ROOT = Path(__file__).resolve().parents[1]
MARK = re.compile(r"LIMITS-RESULTS\[([\w-]+)\]")


def test_every_limit_is_labelled_and_documented():
    code: dict[str, list[str]] = {}
    for path in [*(ROOT / "src").rglob("*.py"), *(ROOT / "scripts").glob("*.py")]:
        for name in MARK.findall(path.read_text(encoding="utf-8")):
            code.setdefault(name, []).append(path.name)
    documented = set(re.findall(r"^\| `([\w-]+)` \|", (ROOT / "LIMITS.md").read_text(encoding="utf-8"), re.M))
    assert code and set(code) - documented == set(), "add these to LIMITS.md"
    assert documented - set(code) == set(), "these rows in LIMITS.md have no LIMITS-RESULTS marker in the code"


# every reason the engine can give for dropping a title -> its row in LIMITS.md
DROPS = {
    "non-Japanese origin (policy)": "origin", "duplicate catalog entry": "duplicates", "unreleased": "unreleased",
    "adult": "your-filters", "rejected / marked non-anime": "your-decisions", "hidden franchise": "your-decisions",
    "excluded titles": "your-decisions", "hidden tag": "your-decisions", "seed titles": "your-filters",
    "shown in the last {p.avoid_runs} run(s)": "your-filters", "not owned": "already-known", "already watched": "already-known",
    "already watched / rated": "already-known", "already decided in review": "already-known",
    "already in your collection": "already-known", "not in a franchise you own": "already-known",
    "installment of a franchise you already have": "already-known", "format filter": "your-filters", "excluded formats": "music",
    "decade filter": "your-filters", "not retro (before 2005)": "mode-filters", "year range": "your-filters",
    "below minimum score": "your-filters", "too popular": "your-filters", "episode count": "your-filters",
    "missing tag '{t}'": "your-filters", "unknown tag '{t}'": "your-filters", "has excluded tag '{t}'": "your-filters",
    "sexual content involving minors": "safety-minors", "sexual content (you asked for child characters)": "safety-child-terms",
    "resting: shown {REST_AFTER:.0f}+ times without a decision": "resting", "not on the shortlist": "your-filters",
    "no '{group[0]}'": "your-filters", "not finished": "your-filters",
    "genre strictness": "your-filters", "no meaningful connection to your taste": "evidence",
}


def test_the_recommender_never_drops_titles_without_a_label():
    documented = set(re.findall(r"^\| `([\w-]+)` \|", (ROOT / "LIMITS.md").read_text(encoding="utf-8"), re.M))
    engine = (ROOT / "src/animehound/recommend/engine.py").read_text(encoding="utf-8")
    calls = re.findall(r"\bdrop\((?!name)", engine)
    reasons = re.findall(r"\bdrop\(\s*f?\"([^\"]+)\"", engine)
    assert len(reasons) == len(calls), "a drop() needs its reason written out"
    assert set(reasons) - set(DROPS) == set(), "label these: add them here and to LIMITS.md"
    assert set(DROPS.values()) <= documented


# ----------------------------------------------------------------- switches

def test_every_limit_has_a_switch_or_says_why_not():
    documented = set(re.findall(r"^\| `([\w-]+)` \|", (ROOT / "LIMITS.md").read_text(encoding="utf-8"), re.M))
    assert set(BY_NAME) == documented
    assert all(bool(x.off) != bool(x.fixed) for x in LIMITS)
    # every field of [limits] belongs to a limit
    assert {f"limits.{k}" for k in LimitSettings.model_fields} == {p for x in LIMITS for p in x.off if p.startswith("limits.")}


def test_switching_and_saving(isolated_home, capsys):
    from animehound.cli.main import main
    s = Settings()
    assert {x.name for x in LIMITS if state(s, x) == "off"} == {"nyaa-filter"}
    assert main(["limits", "off", "unreleased", "origin"]) == 0
    s = load_settings()
    assert not s.limits.unreleased and s.classification.include_korean and s.limits.evidence
    assert state(s, BY_NAME["unreleased"]) == state(s, BY_NAME["origin"]) == "off"
    s.classification.include_korean = False
    assert state(s, BY_NAME["origin"]) == "custom"
    assert main(["limits", "off", "all"]) == 0
    assert all(state(load_settings(), x) in ("off", "always") for x in LIMITS)
    for x in LIMITS:
        assert main(["limits", "on", x.name]) == 0
    assert load_settings().limits == LimitSettings() and load_settings().downloads.nyaa_category == "1_2"
    assert main(["limits", "off", "nonsense"]) == 2 and main(["limits"]) == 0
    assert "unreleased" in capsys.readouterr().out


def aid(db, title):
    return db.scalar("SELECT id FROM anime WHERE title=?", (title,))


def picks(db, off: str | None = None, **params):
    limits = LimitSettings(**({off: False} if off else {}))
    res = Recommender(db, limits=limits).run(RecParams(**{"count": 500, "seed": 1, **params}), save=False)
    return [i["title"] for i in res.items]


@pytest.fixture
def rated(db):
    lib = Library(db)
    for t, r in [("NHK ni Youkoso!", 10), ("Serial Experiments Lain", 9), ("Nichijou", 9), ("Odd Taxi", 10)]:
        lib.set_rating([aid(db, t)], r)
    return lib


def test_recommendation_switches(db, rated):
    add = "INSERT INTO anime(title, format, year, episodes, score, status, origin_country, popularity_rank) VALUES (?,?,2010,12,8,?,'JP',0.2)"
    tag = "INSERT INTO anime_tags(anime_id, tag_id) SELECT ?, id FROM tags WHERE norm='psychological'"
    ids = {}
    for title, fmt, status in (("Coming Soon", "TV", "UPCOMING"), ("Thin Copy", "TV", "FINISHED"), ("Song", "MUSIC", "FINISHED"),
                               ("Series One", "TV", "FINISHED"), ("Series Two", "TV", "FINISHED"), ("Unrelated", "TV", "FINISHED")):
        ids[title] = db.execute(add, (title, fmt, status)).lastrowid
        db.execute("UPDATE anime SET franchise_id=id WHERE id=?", (ids[title],))
        if title != "Unrelated":
            db.execute(tag, (ids[title],))
    for name in ("golf", "tractors", "banking", "beekeeping", "knitting", "geology"):       # nothing you like has these
        t = db.execute("INSERT INTO tags(name, norm, doc_freq) VALUES (?,?,1)", (name, name)).lastrowid
        db.execute("INSERT INTO anime_tags(anime_id, tag_id) VALUES (?,?)", (ids["Unrelated"], t))
    db.execute("UPDATE anime SET duplicate_of=? WHERE id=?", (aid(db, "Mushishi"), ids["Thin Copy"]))
    db.execute("UPDATE anime SET franchise_id=? WHERE id=?", (ids["Series One"], ids["Series Two"]))
    on = picks(db)
    for off, title in (("unreleased", "Coming Soon"), ("duplicates", "Thin Copy"), ("music", "Song"), ("evidence", "Unrelated"),
                       ("already_known", "NHK ni Youkoso!")):
        assert title not in on, off
        assert title in picks(db, off), off
    both = {"Series One", "Series Two"}
    assert len(both & set(on)) == 1 and both <= set(picks(db, "one_per_franchise"))
    rated.feedback(aid(db, "Mushishi"), "reject")                       # your own decision, not a limit
    assert "Mushishi" not in picks(db, "already_known")


def test_resting_and_mood_switches(db, rated):
    from animehound.recommend.features import load_features
    from animehound.recommend.query import parse
    for _ in range(3):
        first = Recommender(db).run(RecParams(count=60, seed=1)).items[0]
    db.execute("UPDATE rec_items SET rank=1 WHERE anime_id=?", (first["anime_id"],))
    assert first["title"] not in picks(db) and first["title"] in picks(db, "resting")
    tags = load_features(db).tag_norm_col
    assert "horror" in parse("cozy", tags).params["exclude_tags"]
    assert "exclude_tags" not in parse("cozy", tags, mood_words=False).params


def test_safety_rules_are_listed_and_cannot_be_switched(isolated_home, capsys):
    from animehound.cli.main import main
    rules = [x for x in LIMITS if "safety rule" in x.fixed]
    assert {x.name for x in rules} == {"safety-minors", "safety-child-terms", "safety-child-taste", "safety-manga-children",
                                       "manga-pornographic"}
    assert main(["limits"]) == 0
    shown = capsys.readouterr().out
    assert all(x.name[:12] in shown for x in rules) and "safety rule by Claude" in " ".join(shown.split())
    assert main(["limits", "off", "safety-minors"]) == 0 and "has no switch" in capsys.readouterr().err


def test_sweep_and_shelf_switches(db, rated):
    on, off = picks(db, mode="seen_sweep"), picks(db, "sweep", mode="seen_sweep")
    formats = {r[0]: r[1] for r in db.query("SELECT title, format FROM anime")}
    assert "OVA" not in {formats[t] for t in on} and "OVA" in {formats[t] for t in off} and len(off) > len(on)

    def shortest(limits):
        shelves: dict[str, int] = {}
        for i in Recommender(db, limits=limits).run(RecParams(mode="shelves", count=400, seed=1), save=False).items:
            shelves[i["explanation"]["shelf"]] = shelves.get(i["explanation"]["shelf"], 0) + 1
        return min(shelves.values())
    assert shortest(LimitSettings()) >= 3 > shortest(LimitSettings(shelf_pool=False))


def test_library_switches(db, tmp_path):
    db.execute("INSERT INTO library_roots(id, path) VALUES (1, ?)", (str(tmp_path),))
    db.execute("INSERT INTO releases(root_id, path, name, is_dir, auto_class, auto_anime_id, first_seen, last_seen) "
               "VALUES (1, '/r', 'r', 1, 'uncertain', ?, 0, 0)", (aid(db, "Mushishi"),))
    assert not Library(db).entries(EntryFilter(owned=True))
    assert [e["title"] for e in Library(db, LimitSettings(not_anime=False)).entries(EntryFilter(owned=True))] == ["Mushishi"]
    few, many = (len(Library(db, LimitSettings(list_length=v)).search_catalog("Hidamari Sketch", limit=2)) for v in (True, False))
    assert few <= 2 < many
    assert len(Library(db, LimitSettings(list_length=False)).search_catalog("Mushishi", limit=1)) == 1     # one title was meant


def test_wide_torrent_search_reaches_past_the_first_page(monkeypatch, isolated_home):
    from animehound.core import App
    from animehound.downloads import Downloads, nyaa
    asked = []

    def feed(query, *, category, filter_, site="nyaa", **_kw):
        asked.append((site, category, filter_))
        base = {0: 0, 2: 1000, 1: 2000}[filter_]
        return [nyaa.NyaaResult(f"r{base + k}", "", "", f"{base + k:040x}", 1, "", 1, 0, 0, False, False, None, category, site)
                for k in range(75 if site == "nyaa" else 3)]
    monkeypatch.setattr(nyaa, "search", feed)
    app = App()
    assert len(Downloads(app).nyaa_search("x")) == 75 + 0 and asked.count(("nyaa", "1_2", 0)) == 1 and len(asked) == 2
    asked.clear()
    app.settings.limits.first_page = False
    assert len(Downloads(app).nyaa_search("x")) == 225
    assert [a for a in asked if a[0] == "nyaa"] == [("nyaa", "1_2", 0), ("nyaa", "1_2", 2), ("nyaa", "1_2", 1)]
    assert [a for a in asked if a[0] == "sukebei"] == [("sukebei", "1_1", 0)]          # all on one page: no need to ask again


def test_xdcc_pages_and_tmdb_switch(db):
    from animehound.downloads import xdcc
    from animehound.providers.base import ProviderHTTP
    from animehound.providers.tmdb import lookup_title

    def rocks(request):
        page = int(request.url.params["page"])
        return httpx.Response(200, json={"maxpages": 3, "results": [{"serverhost": "irc.rizon.net", "channels": [
            {"channelname": "#x", "bots": [{"botname": "bot", "files": [
                {"packnumber": page, "file": {"filename": f"f{page}.mkv", "filesize": "1G"}}]}]}]}]})
    http = httpx.Client(transport=httpx.MockTransport(rocks))
    assert [p.pack for p in xdcc.search("q", ["xdcc.rocks"], http)[0]] == [1]
    assert [p.pack for p in xdcc.search("q", ["xdcc.rocks"], http, all_pages=True)[0]] == [1, 2, 3]

    seen = []

    def tmdb(request):
        seen.append(request.url.params["include_adult"])
        return httpx.Response(200, json={"results": [{"id": 1, "media_type": "movie", "title": "Some Film", "adult": True,
                                                      "genre_ids": [16], "release_date": "2001-01-01"}]})
    ph = ProviderHTTP(db, httpx.Client(transport=httpx.MockTransport(tmdb)))
    assert lookup_title(ph, {"api_key": "k"}, "Some Film") is None
    assert lookup_title(ph, {"api_key": "k"}, "Some Film", adult=True)["tmdb_id"] == 1 and seen == ["false", "true"]


@pytest.mark.asyncio
async def test_palette_switches_a_limit(monkeypatch, isolated_home):
    monkeypatch.setenv("ANIMEHOUND_TUI_TEXT_ONLY", "1")
    from animehound.core import App
    from animehound.tui.app import AnimeHoundTUI
    app = AnimeHoundTUI(App())
    async with app.run_test(size=(120, 40)) as pilot:
        titles = [c.title for c in app.get_system_commands(app.screen)]
        assert "Limit unreleased: on → turn off" in titles and not any("malformed" in t for t in titles)
        app.toggle_limit("unreleased")
        await pilot.pause()
        assert load_settings().limits.unreleased is False
        assert "Limit unreleased: off → turn on" in [c.title for c in app.get_system_commands(app.screen)]
