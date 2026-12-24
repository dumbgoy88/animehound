"""Catalog upkeep: franchise grouping, repeated imports, and library sorting."""

from __future__ import annotations

import time

from fixtures.catalog import fixture_catalog

from animehound.catalog.importer import _shared_name, import_offline_db, recompute_derived
from animehound.library import EntryFilter, Library


def aid(db, title):
    a = db.scalar("SELECT id FROM anime WHERE title=?", (title,))
    assert a, title
    return a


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


def test_renamed_sequels_share_a_franchise_but_crossovers_do_not_bridge(db):
    def add(title, *related):
        a = add_anime(db, title, ["comedy"])
        from animehound.catalog.normalize import norm_title
        db.execute("INSERT INTO anime_titles(anime_id, title, norm, kind) VALUES (?,?,?,'main')", (a, title, norm_title(title)))
        for r in related:
            db.execute("INSERT INTO anime_relations(anime_id, related_id, relation) VALUES (?,?,'RELATED')", (a, r))
        return a
    s1 = add("Moonlit Garden Club")
    s2 = add("Zoku Moonlit Garden Club", s1)
    m1 = add("Umimonogatari")
    m2 = add("Yamamonogatari", m1)
    cat = add("Hello Kitten Theater")
    robot = add("Mobile Robot Gundum")
    both = add("Hello Kitten Theater x Mobile Robot Gundum", cat, robot)
    recompute_derived(db)
    fr = {r[0]: r[1] for r in db.query("SELECT id, franchise_id FROM anime")}
    assert fr[s1] == fr[s2] and fr[m1] == fr[m2]
    assert fr[cat] != fr[robot] and fr[both] in (fr[cat], fr[both])
    assert not _shared_name("lupin 3 sei", "meitantei conan")


def test_library_sorts_by_size(db, tmp_path):
    db.execute("INSERT INTO library_roots(id, path) VALUES (1, ?)", (str(tmp_path),))
    for k, (t, size) in enumerate((("Mushishi", 5), ("Nichijou", 900), ("Odd Taxi", 70))):
        db.execute("INSERT INTO releases(root_id, path, name, is_dir, total_size, auto_class, auto_anime_id, first_seen, last_seen) "
                   "VALUES (1, ?, ?, 1, ?, 'anime', ?, 0, 0)", (f"/r{k}", t, size, aid(db, t)))
    assert [r["title"] for r in Library(db).entries(EntryFilter(sort="size", owned=True))] == ["Nichijou", "Odd Taxi", "Mushishi"]


def test_importing_again_keeps_ids_and_the_search_index(db):
    before = {tuple(r) for r in db.query("SELECT id, title FROM anime")}
    index = sorted(tuple(r) for r in db.query("SELECT norm, anime_id FROM anime_titles_fts"))
    assert index
    stats = import_offline_db(db, fixture_catalog())
    assert stats["inserted"] == 0 and {tuple(r) for r in db.query("SELECT id, title FROM anime")} == before
    assert sorted(tuple(r) for r in db.query("SELECT norm, anime_id FROM anime_titles_fts")) == index


# ------------------------------------------------------- one show, several rows

def entry(title, *ids, synonyms=(), year=2010, episodes=12):
    urls = {"mal": "https://myanimelist.net/anime/", "ann": "https://animenewsnetwork.com/encyclopedia/anime.php?id=",
            "anilist": "https://anilist.co/anime/", "kitsu": "https://kitsu.app/anime/"}
    return {"sources": [urls[p] + str(n) for p, n in ids], "title": title, "type": "TV", "episodes": episodes, "status": "FINISHED",
            "animeSeason": {"season": "SPRING", "year": year}, "synonyms": list(synonyms), "tags": ["comedy"], "studios": [],
            "producers": [], "relatedAnime": []}


def test_merged_shows_keep_everything_of_yours(empty_db):
    db = empty_db
    lone = entry("Another Show", ("mal", 9), ("anilist", 9), ("kitsu", 9))
    import_offline_db(db, {"data": [entry("Neko to Chikyuu", ("mal", 1), ("anilist", 1), ("kitsu", 1)),
                                    entry("The Cat and the Earth", ("ann", 5), year=2011), lone]})
    lib = Library(db)
    cat, english = aid(db, "Neko to Chikyuu"), aid(db, "The Cat and the Earth")
    lib.set_status([cat], "completed")
    lib.set_notes(cat, "watched with friends")
    db.execute("UPDATE user_anime SET updated_at=1 WHERE anime_id=?", (cat,))
    lib.set_rating([english], 10)
    lib.set_favorite([english])
    lib.set_notes(english, "rewatch!")
    lib.feedback(english, "more_like")
    lib.tag([english], lib.create_tag("cozy"))
    db.execute("INSERT INTO downloads(source, title, anime_id, status, created_at, updated_at) VALUES ('nyaa','x',?,'sent',0,0)", (english,))
    # the catalog finds out that both are one show
    merged = {"data": [entry("Neko to Chikyuu", ("mal", 1), ("anilist", 1), ("kitsu", 1), ("ann", 5),
                             synonyms=["The Cat and the Earth"]), lone]}
    for _ in range(2):          # and repeating the update changes nothing
        import_offline_db(db, merged)
        assert db.scalar("SELECT duplicate_of FROM anime WHERE id=?", (english,)) == cat
        assert db.scalar("SELECT count(*) FROM anime WHERE duplicate_of IS NOT NULL") == 1
        u = db.one("SELECT * FROM user_anime")
        assert db.scalar("SELECT count(*) FROM user_anime") == 1
        assert (u["anime_id"], u["status"], u["rating"], u["favorite"]) == (cat, "completed", 10, 1)
        assert set(u["notes"].split("\n")) == {"watched with friends", "rewatch!"}
        assert db.scalar("SELECT anime_id FROM feedback") == db.scalar("SELECT anime_id FROM downloads") == cat
        assert [t["name"] for t in lib.details(cat)["personal_tags"]] == ["cozy"]
    from animehound.recommend.engine import Recommender, RecParams
    got = [i["title"] for i in Recommender(db).run(RecParams(count=9, seed=1, require_evidence=False), save=False).items]
    assert got == ["Another Show"]                     # not the same show again under its English name


def test_a_confirmed_match_to_a_vanished_row_is_matched_again(empty_db, tmp_path):
    db = empty_db
    first = entry("Skate Forever", ("mal", 1), ("anilist", 1), ("kitsu", 1), year=2021, synonyms=["Skate the Infinite"])
    second = entry("Skate Forever 2nd Season", ("mal", 2), ("anilist", 2), ("kitsu", 2), year=2027)
    import_offline_db(db, {"data": [first, second, entry("Skate the Infinite", ("ann", 7), year=None)]})
    stray, s1, s2 = (aid(db, t) for t in ("Skate the Infinite", "Skate Forever", "Skate Forever 2nd Season"))
    db.execute("INSERT INTO library_roots(id, path) VALUES (1, ?)", (str(tmp_path),))
    add = ("INSERT INTO releases(root_id, path, name, is_dir, auto_class, auto_anime_id, user_class, user_anime_id, review_state, "
           "first_seen, last_seen) VALUES (1, ?, 'Skate the Infinite', 1, 'anime', ?, 'anime', ?, 'confirmed', 0, 0)")
    db.execute(add, ("/confirmed", stray, stray))      # you agreed with the automatic match
    db.execute(add, ("/picked", s1, stray))            # you picked this title yourself
    second["sources"].append("https://animenewsnetwork.com/encyclopedia/anime.php?id=7")
    import_offline_db(db, {"data": [first, second]})
    r = {x["path"]: x for x in db.query("SELECT * FROM releases")}
    assert r["/confirmed"]["user_anime_id"] is None and r["/confirmed"]["user_class"] == "anime"
    assert r["/confirmed"]["review_state"] == "confirmed" and r["/picked"]["user_anime_id"] == s2


def test_gone_releases_keep_their_verdict(db, tmp_path):
    from animehound.config import Settings
    from animehound.scanner import Scanner
    folder = tmp_path / "[Group] Mushishi [1080p]"
    folder.mkdir()
    for n in range(1, 4):
        (folder / f"[Group] Mushishi - {n:02d} [1080p].mkv").write_bytes(b"x" * 1000)
    sc = Scanner(db, Settings())
    sc.add_root(str(tmp_path), "torrent")
    sc.scan()
    before = db.one("SELECT auto_class, auto_anime_id FROM releases")
    assert before["auto_class"] in ("anime", "probable") and before["auto_anime_id"] == aid(db, "Mushishi")
    folder.rename(tmp_path.parent / "elsewhere")
    sc.scan()
    assert db.scalar("SELECT status FROM releases") == "missing"
    sc.reclassify()
    after = db.one("SELECT auto_class, auto_anime_id FROM releases")
    assert tuple(after) == tuple(before)               # not "no video files", and so not "not anime"
