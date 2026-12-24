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
