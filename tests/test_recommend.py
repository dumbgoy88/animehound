"""Recommendation engine on the deterministic fixture catalog."""

from __future__ import annotations

import pytest

from animehound.library import Library
from animehound.recommend.engine import Recommender, RecParams, decide, refresh_clusters, run_items
from animehound.recommend.profile import cluster_tastes, save_manual_profile, training_weights
from animehound.recommend.features import load_features


def aid(db, title):
    a = db.scalar("SELECT id FROM anime WHERE title=?", (title,))
    assert a, title
    return a


@pytest.fixture
def rated(db):
    lib = Library(db)
    for t, r in [("NHK ni Youkoso!", 10), ("Serial Experiments Lain", 9), ("Mousou Dairinin", 9),
                 ("Hidamari Sketch", 8), ("Nichijou", 9), ("Odd Taxi", 10), ("Beastars", 8),
                 ("Generic Isekai Power Fantasy", 2)]:
        lib.set_rating([aid(db, t)], r)
    return lib


def titles(res):
    return [i["title"] for i in res.items]


def test_never_fabricates_and_explains_shortfall(db, rated):
    res = Recommender(db).run(RecParams(count=1000, seed=1))
    catalog = {r[0] for r in db.query("SELECT title FROM anime")}
    assert set(titles(res)) <= catalog
    assert len(res.items) < 1000 and res.note and "Only" in res.note


def test_excludes_rated_owned_and_rejected(db, rated):
    r = Recommender(db).run(RecParams(count=30, seed=1))
    assert "NHK ni Youkoso!" not in titles(r)
    victim = r.items[0]["anime_id"]
    decide(db, r.run_id, victim, "rejected")
    r2 = Recommender(db).run(RecParams(count=30, seed=1))
    assert victim not in [i["anime_id"] for i in r2.items]


def test_deterministic_with_seed(db, rated):
    a = Recommender(db).run(RecParams(mode="roulette", count=5, seed=42), save=False)
    b = Recommender(db).run(RecParams(mode="roulette", count=5, seed=42), save=False)
    assert titles(a) == titles(b)


def test_relevance_ordering(db, rated):
    r = Recommender(db).run(RecParams(count=10, seed=1))
    top = titles(r)[:6]
    # psychological/surreal/existential favourites -> similar titles rank high
    assert {"Texhnolyze", "Kaiba", "Yojouhan Shinwa Taikei", "Mononoke", "Bokurano", "Cat Soup",
            "Haibane Renmei", "Angel's Egg", "Perfect Blue"} & set(top)
    assert "Sore ike! Generic Kids Show" not in top


def test_explanations_are_specific(db, rated):
    r = Recommender(db).run(RecParams(count=5, seed=1))
    for it in r.items:
        ex = it["explanation"]
        assert ex["reasons"] and "signals" in ex and "metadata_confidence" in ex
        assert not any("may like this anime because it matches your interests" in x for x in ex["reasons"])


def test_franchise_dedupe(db, rated):
    r = Recommender(db).run(RecParams(count=40, seed=1, include_franchise_installments=True))
    fr = [db.scalar("SELECT franchise_id FROM anime WHERE id=?", (i["anime_id"],)) for i in r.items]
    assert len(fr) == len(set(fr))


def test_negative_feedback_does_not_eliminate_shared_trait(db, rated):
    # disliking one comedy must not remove every comedy
    Library(db).feedback(aid(db, "Pop Team Epic"), "disliked")
    r = Recommender(db).run(RecParams(count=40, seed=1))
    comedies = [t for t in titles(r) if t in ("Azumanga Daioh", "Popee the Performer", "Aggretsuko",
                                               "Kemono Friends", "Dead Leaves")]
    assert comedies


def test_more_like_and_modes(db, rated):
    rec = Recommender(db)
    r = rec.run(RecParams(mode="more_like", seed_anime=[aid(db, "Hidamari Sketch")], count=5, seed=1,
                          include_franchise_installments=True))
    assert r.items and r.items[0]["title"].startswith("Hidamari Sketch")
    ova = rec.run(RecParams(mode="obscure_ova", count=10, seed=1))
    assert all(i["format"] in ("OVA", "ONA", "SPECIAL", "MOVIE") for i in ova.items)
    retro = rec.run(RecParams(mode="retro", decades=[1980, 1990], count=10, seed=1))
    assert all(i["year"] and 1980 <= i["year"] < 2000 for i in retro.items)
    mood = rec.run(RecParams(mode="mood", mood_tags=["cozy", "iyashikei"], count=5, seed=1))
    assert {"Aria the Animation", "Yokohama Kaidashi Kikou", "Mushishi"} & set(titles(mood))
    gems = rec.run(RecParams(mode="hidden_gems", count=10, seed=1))
    assert gems.items


def test_donghua_and_western_excluded_by_default(db, rated):
    r = Recommender(db).run(RecParams(count=100, seed=1))
    assert "Mo Dao Zu Shi" not in titles(r) and "Avatar: The Last Airbender" not in titles(r)


def test_clusters_and_profiles(db, rated):
    F = load_features(db)
    cl = cluster_tastes(F, training_weights(db))
    assert len(cl) >= 2
    assert refresh_clusters(db)
    pid = save_manual_profile(db, "cozy animals", [aid(db, "Kemono Friends")], ["animal characters", "cozy"])
    r = Recommender(db).run(RecParams(profiles=[pid], count=5, seed=1))
    assert r.items


def test_rediscover_and_complete(db, rated):
    # owned-but-unwatched: pretend we own Mushishi via user status None
    lib = Library(db)
    db.execute("INSERT INTO library_roots(path, kind) VALUES ('/x', 'torrent')")
    db.execute("INSERT INTO releases(root_id, path, name, is_dir, auto_class, auto_anime_id, first_seen, last_seen)"
               " VALUES (1, '/x/m', 'Mushishi', 1, 'anime', ?, 0, 0)", (aid(db, "Mushishi"),))
    db.execute("INSERT INTO releases(root_id, path, name, is_dir, auto_class, auto_anime_id, first_seen, last_seen)"
               " VALUES (1, '/x/h', 'Hidamari', 1, 'anime', ?, 0, 0)", (aid(db, "Hidamari Sketch"),))
    r = Recommender(db).run(RecParams(mode="rediscover", count=5, seed=1))
    assert titles(r) == ["Mushishi"]
    c = Recommender(db).run(RecParams(mode="complete", count=5, seed=1))
    assert {"Hidamari Sketch x 365", "Hidamari Sketch x Hoshimittsu"} <= set(titles(c))
    assert run_items(db, c.run_id)
    lib.feedback(None, "hide_franchise", target=str(db.scalar("SELECT franchise_id FROM anime WHERE id=?",
                                                               (aid(db, "Hidamari Sketch"),))))
    c2 = Recommender(db).run(RecParams(mode="complete", count=5, seed=1))
    assert not any(t.startswith("Hidamari") for t in titles(c2))


def test_review_session_persists_and_undo(db, rated):
    r = Recommender(db).run(RecParams(count=5, seed=1))
    a = r.items[0]["anime_id"]
    decide(db, r.run_id, a, "watchlist")
    assert run_items(db, r.run_id, "watchlist")[0]["anime_id"] == a
    from animehound.recommend.engine import undo_decision
    undo_decision(db, r.run_id)
    assert not run_items(db, r.run_id, "watchlist")
    assert db.scalar("SELECT count(*) FROM rec_decisions WHERE anime_id=?", (a,)) == 0


def test_thin_duplicates_are_merged(db, rated):
    from animehound.catalog.importer import compute_duplicates
    from animehound.catalog.normalize import norm_title
    real = aid(db, "Mushishi")
    dup = db.execute("INSERT INTO anime(title, format, year, episodes) VALUES ('Mushi-Shi', 'TV', 2005, 26)").lastrowid
    for t, kind in (("Mushi-Shi", "main"), ("Mushishi", "synonym")):
        db.execute("INSERT INTO anime_titles(anime_id, title, norm, kind) VALUES (?,?,?,?)", (dup, t, norm_title(t), kind))
    db.execute("INSERT INTO anime_ids(anime_id, provider, provider_id) VALUES (?, 'ann', '99999')", (dup,))
    assert compute_duplicates(db) >= 1
    assert db.scalar("SELECT duplicate_of FROM anime WHERE id=?", (dup,)) == real
    r = Recommender(db).run(RecParams(count=200, seed=1), save=False)
    assert dup not in [i["anime_id"] for i in r.items]
    links = dict(Library(db).external_links(dup))
    assert "MyAnimeList" in links and "Anime News Network" in links


def test_fresh_run_never_repeats_last_run(db, rated):
    first = Recommender(db).run(RecParams(count=5, seed=1))
    fresh = Recommender(db).run(RecParams(count=5, seed=1, avoid_runs=1))
    assert first.items and fresh.items
    assert not {i["anime_id"] for i in first.items} & {i["anime_id"] for i in fresh.items}
    assert any("last 1 run" in k for k in fresh.excluded)


def _shelves(res):
    out: dict[str, list[str]] = {}
    for i in res.items:
        out.setdefault(i["explanation"]["shelf"], []).append(i["title"])
    return out


def test_shelves_are_rows_of_unseen_picks(db, rated):
    res = Recommender(db).run(RecParams(mode="shelves", count=30, seed=3))
    shelves = _shelves(res)
    assert len(shelves) >= 2 and all(len(v) >= 3 for v in shelves.values())
    ids = [i["anime_id"] for i in res.items]
    assert len(ids) == len(set(ids))
    assert "NHK ni Youkoso!" not in titles(res)
    assert [i["rank"] for i in res.items] == list(range(1, len(ids) + 1))
    # shelves survive a reload of the run (what the TUI/GUI show)
    saved = run_items(db, res.run_id)
    assert [i["explanation"]["shelf"] for i in saved] == [i["explanation"]["shelf"] for i in res.items]
    # another seed reshuffles
    other = Recommender(db).run(RecParams(mode="shelves", count=30, seed=4), save=False)
    assert list(_shelves(other)) != list(shelves) or titles(other) != titles(res)


def test_time_machine_one_year_by_season(db, rated):
    rec = Recommender(db)
    years = [r[0] for r in db.query("SELECT year FROM anime WHERE year IS NOT NULL GROUP BY year ORDER BY count(*) DESC")]
    y = years[0]
    res = rec.run(RecParams(mode="time_machine", year_min=y, year_max=y, count=20, seed=1), save=False)
    assert res.items and all(i["year"] == y for i in res.items)
    assert all(str(y) in s for s in _shelves(res))
    assert f"Time machine: {y}." in res.note
    rnd = rec.run(RecParams(mode="time_machine", count=10, seed=1), save=False)
    assert "picked at random" in rnd.note
    picked = int(rnd.note.split(":")[1].split()[0])
    assert all(i["year"] == picked for i in rnd.items)


def test_taste_gaps_name_what_is_under_explored(db, rated):
    res = Recommender(db).run(RecParams(mode="taste_gaps", count=30, seed=2), save=False)
    assert res.items or res.note
    assert all(s.startswith("Under-explored") for s in _shelves(res))
    assert "NHK ni Youkoso!" not in titles(res)


def test_seen_sweep_offers_popular_unmarked_titles_once(db, rated):
    rec = Recommender(db)
    res = rec.run(RecParams(mode="seen_sweep", count=15, seed=1))
    assert res.items and all(s.endswith("hits") or s.startswith("Hits") for s in _shelves(res))
    assert not {"NHK ni Youkoso!", "Odd Taxi"} & set(titles(res))
    frs = [db.scalar("SELECT franchise_id FROM anime WHERE id=?", (i["anime_id"],)) for i in res.items]
    frs = [f for f in frs if f]
    assert len(frs) == len(set(frs))
    first = res.items[0]["anime_id"]
    decide(db, res.run_id, first, "watched")
    assert db.scalar("SELECT status FROM user_anime WHERE anime_id=?", (first,)) == "completed"
    again = rec.run(RecParams(mode="seen_sweep", count=15, seed=1), save=False)
    assert first not in [i["anime_id"] for i in again.items]


def test_adult_titles_are_not_filtered_unless_asked(db, rated):
    first = Recommender(db).run(RecParams(mode="seen_sweep", count=5, seed=1), save=False).items[0]["anime_id"]
    db.execute("UPDATE anime SET is_adult=1, updated_at=updated_at+1 WHERE id=?", (first,))
    rec = Recommender(db)
    assert rec.F.adult[rec.F.index[first]]
    assert first in [i["anime_id"] for i in rec.run(RecParams(mode="seen_sweep", count=5, seed=1), save=False).items]
    assert first not in [i["anime_id"] for i in rec.run(RecParams(mode="seen_sweep", count=5, seed=1,
                                                                  include_adult=False), save=False).items]
