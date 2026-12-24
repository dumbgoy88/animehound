"""The parts of the recommender that depend on imported fan data, on what was shown before, and on safety."""

from __future__ import annotations

import csv
import time
from pathlib import Path

import numpy as np
import pytest

from animehound.catalog.details import clean_synopsis, import_details, staff_roles
from animehound.library import Library
from animehound.recommend import fans
from animehound.recommend.backtest import backtest
from animehound.recommend.engine import RecParams, Recommender, _strength, decide
from animehound.recommend.features import load_features
from animehound.recommend.query import complete, parse, vocabulary


def aid(db, title):
    a = db.scalar("SELECT id FROM anime WHERE title=?", (title,))
    assert a, title
    return a


def mal(db, title):
    return int(db.scalar("SELECT provider_id FROM anime_ids WHERE provider='mal' AND anime_id=?", (aid(db, title),)))


def titles(res):
    return [i["title"] for i in res.items]


def add_anime(db, title, tags, *, adult=0, fmt="TV", year=2010):
    """One more catalog entry; tags are created as needed."""
    a = db.execute("INSERT INTO anime(title, format, year, episodes, score, is_adult, popularity_rank, origin_country, status) "
                   "VALUES (?,?,?,12,8.0,?,0.1,'JP','FINISHED')", (title, fmt, year, adult)).lastrowid
    db.execute("UPDATE anime SET franchise_id=id WHERE id=?", (a,))
    for t in tags:
        db.execute("INSERT OR IGNORE INTO tags(name, norm, origin) VALUES (?,?,'provider')", (t, t))
        db.execute("INSERT INTO anime_tags(anime_id, tag_id) SELECT ?, id FROM tags WHERE norm=? AND origin='provider'", (a, t))
    db.execute("UPDATE tags SET doc_freq=(SELECT count(*) FROM anime_tags x WHERE x.tag_id=tags.id)")
    db.execute("UPDATE anime SET updated_at=? WHERE id=?", (time.time(), a))
    return a


@pytest.fixture
def rated(db):
    lib = Library(db)
    for t, r in [("NHK ni Youkoso!", 10), ("Serial Experiments Lain", 9), ("Hidamari Sketch", 8), ("Nichijou", 9), ("Odd Taxi", 10)]:
        lib.set_rating([aid(db, t)], r)
    return lib


# ------------------------------------------------------------------- safety

EVERY_MODE = ("general", "shelves", "mood", "roulette", "seen_sweep", "hidden_gems", "experimental", "deep_cuts")


def test_sexual_content_about_minors_is_never_recommended(db, rated):
    base = ["psychological", "dark comedy", "drama"]
    bad = [add_anime(db, "Explicit Child", base + ["hentai", "loli"], adult=1),
           add_anime(db, "Explicit School", base + ["hentai", "high school"], adult=1),
           add_anime(db, "Sexualized", base + ["ecchi", "lolicon"]),
           add_anime(db, "Child Cast Ecchi", base + ["ecchi", "primarily child cast"])]
    adult = add_anime(db, "Explicit Adults", base + ["hentai", "primarily adult cast"], adult=1)
    tame = add_anime(db, "Little Sister Diary", base + ["loli"])
    rec = Recommender(db)
    for mode in EVERY_MODE:
        got = {i["anime_id"] for i in rec.run(RecParams(mode=mode, count=200, seed=1, rest_seen=False,
                                                        mood_tags=["psychological"] if mode == "mood" else []), save=False).items}
        assert not got & set(bad), mode
    got = {i["anime_id"] for i in rec.run(RecParams(count=200, seed=1), save=False).items}
    assert adult in got and tame in got            # adult titles stay in; so does an ordinary show with a child in it


def test_child_character_tags_are_not_a_taste(db, rated):
    liked = [add_anime(db, f"Liked {i}", ["loli", "drama"]) for i in range(3)]
    rated.set_rating(liked, 10)
    plain = add_anime(db, "Plain", ["loli", "drama"])
    ecchi = add_anime(db, "Ecchi", ["loli", "drama", "ecchi"])
    rec = Recommender(db)
    everything = rec.run(RecParams(mode="shelves", count=200, seed=1), save=False).items
    said = " ".join([i["explanation"]["shelf"] for i in everything]
                    + [r for i in everything for r in i["explanation"]["reasons"] + i["explanation"]["matching_tags"]])
    assert "loli" not in said.lower()
    # asked for by name: only titles without sexual content; the sexualizing words are not search terms at all
    asked = {i["anime_id"] for i in rec.run(RecParams(mood_tags=["loli"], count=200, seed=1), save=False).items}
    assert plain in asked and ecchi not in asked
    ignored = rec.run(RecParams(mood_tags=["lolicon"], count=200, seed=1), save=False)
    assert ignored.items and not any(rec.F.sexual[rec.F.index[i["anime_id"]]] for i in ignored.items)
    assert plain in {i["anime_id"] for i in ignored.items} and len(ignored.items) > len(asked)
    assert not {"loli", "lolicon"} & set(vocabulary(rec.F))


# ----------------------------------------------------------------- fan model

@pytest.fixture
def model(db):
    """Fans of NHK like Mushishi best; fans of Hidamari Sketch dislike it."""
    ids = np.array(sorted(int(r[0]) for r in db.query("SELECT provider_id FROM anime_ids WHERE provider='mal'")))
    col = {m: i for i, m in enumerate(ids)}
    n = len(ids)
    idx, val = np.tile(np.arange(2), (n, 1)), np.zeros((n, 2))
    nhk, hidamari, target, other = (col[mal(db, t)] for t in ("NHK ni Youkoso!", "Hidamari Sketch", "Mushishi", "Beastars"))
    idx[nhk], val[nhk] = (target, other), (0.9, 0.1)
    idx[hidamari], val[hidamari] = (target, other), (-0.2, 0.0)
    fans.save(Path(db.path).parent / fans.FILE, idx=idx, val=val, likes=np.full(n, 500), anime=ids, manga=np.array([7]),
              built_at="2026-01-01")
    return fans.load(db)


def test_fan_model_drives_and_explains_picks(db, rated, model):
    assert model.built_at == "2026-01-01" and model.first == {"anime": 0, "manga": len(model.ids["anime"])}
    res = Recommender(db).run(RecParams(count=10, seed=1), save=False)
    top = res.items[0]
    assert top["title"] == "Mushishi" and top["explanation"]["signals"]["fans"] == 1.0
    assert "Fans of NHK ni Youkoso! love this too" in top["explanation"]["reasons"]
    assert top["explanation"]["related_library"][0] == "NHK ni Youkoso!"
    # a dislike turns the same link around
    rated.set_rating([aid(db, "NHK ni Youkoso!")], 1)
    after = Recommender(db).run(RecParams(count=60, seed=1), save=False)
    assert next(i for i in after.items if i["title"] == "Mushishi")["explanation"]["signals"]["fans"] == 0


def test_recommender_works_without_fan_model(db, rated):
    assert fans.load(db) is None
    res = Recommender(db).run(RecParams(count=5, seed=1), save=False)
    assert res.items and all(1 <= i["explanation"]["match"] <= 99 for i in res.items)
    assert not any("Fans of" in r for i in res.items for r in i["explanation"]["reasons"])


def test_rank_scale_separates_the_top():
    n = 30_000
    pct = np.arange(n) / (n - 1)
    s = _strength(pct, np.ones(n, bool))
    assert s[-1] == pytest.approx(1.0) and s[-10] == pytest.approx(0.78, abs=0.02) and s[-1000] == pytest.approx(0.33, abs=0.02)
    assert np.all(np.diff(s) >= 0) and s[0] == 0


# ------------------------------------------------------------------- resting

def test_titles_you_keep_skipping_rest(db, rated):
    first = Recommender(db).run(RecParams(count=5, seed=1))
    left_alone, chosen = first.items[0]["anime_id"], first.items[1]["anime_id"]
    decide(db, first.run_id, chosen, "skipped")
    for _ in range(2):
        Recommender(db).run(RecParams(count=60, seed=1))
    db.execute("UPDATE rec_items SET rank=1 WHERE anime_id=? AND status='pending'", (left_alone,))
    res = Recommender(db).run(RecParams(count=60, seed=1), save=False)
    assert left_alone not in [i["anime_id"] for i in res.items]
    assert any(k.startswith("resting") for k in res.excluded)
    assert left_alone in [i["anime_id"] for i in Recommender(db).run(RecParams(count=60, seed=1, rest_seen=False), save=False).items]
    # not forever: old runs stop counting
    db.execute("UPDATE rec_runs SET created_at=created_at-60*86400")
    assert left_alone in [i["anime_id"] for i in Recommender(db).run(RecParams(count=60, seed=1), save=False).items]


def test_backtest_hides_the_title_and_its_relatives(db, rated):
    b = backtest(Recommender(db))
    assert {t for _r, t in b.ranks} == {"NHK ni Youkoso!", "Serial Experiments Lain", "Hidamari Sketch", "Nichijou", "Odd Taxi"}
    assert b.median and all(1 <= r <= b.pool for r, _t in b.ranks) and b.hits(b.pool) == 5
    assert not db.scalar("SELECT count(*) FROM rec_runs")


# ------------------------------------------------------------------- details

def _csv(path, rows):
    with path.open("w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)


def test_details_fill_gaps_and_can_be_repeated(db, tmp_path):
    a, b = aid(db, "Mushishi"), aid(db, "Nichijou")
    db.execute("UPDATE anime SET synopsis='mine' WHERE id=?", (b,))
    row = dict(mal_id=0, synopsis="", members="", source="Manga", rating="PG-13 - Teens 13 or older", genres="[]", themes="[]",
               demographics="[]")
    _csv(tmp_path / "details.csv", [
        {**row, "mal_id": mal(db, "Mushishi"), "synopsis": "Ginko travels.\n\n(Source: ANN)", "members": 900000,
         "genres": "['Mystery']", "themes": "['Iyashikei']", "demographics": "['Seinen']"},
        {**row, "mal_id": mal(db, "Nichijou"), "synopsis": "Theirs", "members": 50, "rating": "Rx - Hentai"},
        {**row, "mal_id": 999999, "synopsis": "not in the catalog"}])
    _csv(tmp_path / "recommendations.csv", [dict(mal_id=mal(db, "Mushishi"), recommendation_mal_id=mal(db, "Nichijou")),
                                            dict(mal_id=mal(db, "Mushishi"), recommendation_mal_id=5)])
    _csv(tmp_path / "person_anime_works.csv", [
        dict(person_mal_id=1, position="Director, Script", anime_mal_id=mal(db, "Mushishi")),
        dict(person_mal_id=2, position="Key Animation (ep 3)", anime_mal_id=mal(db, "Mushishi"))])
    _csv(tmp_path / "person_details.csv", [dict(person_mal_id=1, name="Nagahama Hiroshi"), dict(person_mal_id=2, name="Someone")])
    for _ in range(2):
        st = import_details(db, tmp_path)
        assert st["titles"] == 2 and st["recommendations"] == 1 and st["staff"] == 2
    r = db.one("SELECT synopsis, popularity, source_material FROM anime WHERE id=?", (a,))
    assert tuple(r) == ("Ginko travels.", 900000, "MANGA")
    assert db.scalar("SELECT synopsis FROM anime WHERE id=?", (b,)) == "mine" and db.scalar("SELECT is_adult FROM anime WHERE id=?", (b,))
    assert db.scalar("SELECT popularity_rank FROM anime WHERE id=?", (a,)) < db.scalar("SELECT popularity_rank FROM anime WHERE id=?", (b,))
    assert {"iyashikei", "seinen", "mystery"} <= set(Library(db).details(a)["provider_tags"])
    assert {(s["name"], s["role"]) for s in Library(db).details(a)["staff"]} == \
        {("Nagahama Hiroshi", "director"), ("Nagahama Hiroshi", "writer")}


def test_credit_lines_and_synopsis_credits():
    assert staff_roles("Character Design, Chief Animation Director") == {"character_design", "animation_director"}
    assert staff_roles("Animation Director (ep 4)") == set() and staff_roles("Theme Song Performance (OP)") == set()
    assert staff_roles("Producer (Animation Producer)") == set() and staff_roles("Series Composition") == {"writer"}
    assert clean_synopsis("A.\n\n(Source: MU)\n\n[Written by MAL Rewrite]") == "A." and clean_synopsis("  ") is None


def test_obscurity_levels_use_real_member_counts(db, rated):
    for i, (a,) in enumerate(db.query("SELECT id FROM anime ORDER BY id")):
        db.execute("UPDATE anime SET popularity=? WHERE id=?", (30_000 if i % 2 else 2_000_000, a))
    res = Recommender(db).run(RecParams(obscurity="hidden_gems", count=8, seed=1), save=False)
    assert all(i["explanation"]["members"] == 30_000 for i in res.items[:5])


# ------------------------------------------------------------------ requests

def test_requests_in_plain_words(db):
    F = load_features(db)
    find = lambda name: (7, "Hidamari Sketch") if "hidamari" in name.lower() else None  # noqa: E731
    def ask(text, medium="anime"):
        return parse(text, F.tag_norm_col, find, medium)
    r = ask("psychological, 90s, no comedy, under 13 eps")
    assert r.params == {"mood_tags": ["psychological"], "tag_groups": [["psychological"]], "decades": [1990],
                        "exclude_tags": ["comedy"], "max_episodes": 13} and not r.problems
    assert ask("movie 8+ hidden gems").params == {"min_score": 8.0, "obscurity": "hidden_gems", "formats": ["MOVIE"]}
    assert ask("like Hidamari Sketch, -school").seeds == [7] and ask("like Hidamari Sketch, -school").params == {"exclude_tags": ["school"]}
    assert ask("like Nothing Known").problems and ask("1994").params == {"year_min": 1994, "year_max": 1994}
    assert ask("1990-1999").params == {"year_min": 1990, "year_max": 1999} and ask("before 2000").params == {"year_max": 1999}
    assert ask("psycological").params["mood_tags"] == ["psychological"]        # a typo is corrected, and said so
    assert "psychological" in ask("psycological").problems[0]
    assert "xyzzy" in ask("xyzzy").problems[0] and ask("").params == {}
    assert ask("one-shot, short", "manga").params == {"max_episodes": 30, "formats": ["ONE_SHOT"]}
    assert ask("psychological, finished, no drama", "manga").params["status"] == "FINISHED" and ask("ongoing").params == {"status": "ONGOING"}
    words = vocabulary(F)
    assert complete("comedy, psychol", words) == "comedy, psychological" and complete("no psychol", words) == "no psychological"
    assert complete("", words) is None


def test_every_typed_theme_is_required(db, rated):
    res = Recommender(db).run(RecParams(mood_tags=["psychological", "drama"], tag_groups=[["psychological"], ["drama"]],
                                        count=50, seed=1), save=False)
    assert res.items
    for i in res.items:
        assert {"psychological", "drama"} <= set(rated.details(i["anime_id"])["provider_tags"])
