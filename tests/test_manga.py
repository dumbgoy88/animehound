"""Manga mode: catalog import, reading history from a backup, links to anime, recommendations."""

from __future__ import annotations

import gzip
import json
import sqlite3
import struct

import pytest

from animehound.db import Database
from animehound.library import Library
from animehound.manga import links
from animehound.manga.backup import BackupError, import_reading, read_backup
from animehound.manga.catalog import import_dump
from animehound.recommend.engine import Recommender, RecParams

DAY = 86400.0

# id, title, English title, author, type, rating class, chapters, status, year, tags, anime end, ratings
SERIES = [
    (1, "Kuro no Machi", "Black Town", "Aoki Ren", "manga", "suggestive", 120, "completed", 2010, "Horror Psychological Crime", None, 9000),
    (2, "Shiroi Heya", "The White Room", "Aoki Ren", "manga", "suggestive", 45, "completed", 2014, "Horror Psychological Drama", None, 4000),
    (3, "Yoru no Tanbou", "Night Visit", "Mori Kei", "manga", "safe", 80, "completed", 2008, "Horror Psychological Mystery", None, 7000),
    (4, "Ame no Niwa", "Rain Garden", "Sato Yui", "manga", "safe", 30, "releasing", 2021, "Horror Mystery", None, 300),
    (5, "Mugi to Neko", "Mugi and the Cat", "Hara Nao", "manga", "safe", 60, "completed", 2012, "Comedy Cooking", None, 8000),
    (6, "Haru Biyori", "Spring Weather", "Hara Nao", "manga", "safe", 200, "completed", 2005, "Comedy School", None, 5000),
    (7, "Hidamari Sketch", "Sunshine Sketch", "Aoki Ume", "manga", "safe", 161, "releasing", 2004, "Comedy School", "Vol 1, Chap 12 (S1) / Vol 5, Chap 63 (S4)", 6000),
    (8, "Akai Kutsu", "Red Shoes", "Mori Kei", "manga", "safe", 1, "completed", 2016, "Horror", None, 900),
    (9, "Nobody Read This", None, "Unknown", "manga", "safe", 10, "completed", 2001, "Horror", None, 1),
    (10, "Forbidden Entry", None, "Someone", "manga", "erotica", 12, "completed", 2011, "Horror Lolicon", None, 5000),
    (11, "Kuro no Machi", "Black Town (another)", "Tani Jun", "manga", "safe", 15, "completed", 2019, "Romance", None, 20000),
    (12, "Seoul Night", "Seoul Night", "Kim Min", "manhwa", "safe", 90, "completed", 2018, "Horror Psychological", None, 5000),
    (13, "Fuyu no Kawa", "Winter River", "Mori Kei", "manga", "safe", 70, "completed", 2009, "Horror Psychological Drama", None, 6000),
    (14, "Adult Only", None, "X", "manga", "pornographic", 5, "completed", 2015, "Horror", None, 9000),
]


@pytest.fixture
def dump(tmp_path):
    """A miniature MangaBaka v2 database."""
    path = tmp_path / "series.sqlite"
    c = sqlite3.connect(path)
    c.executescript("""
        CREATE TABLE meta(key TEXT, value TEXT);
        CREATE TABLE tags(id INTEGER, merged_with INTEGER, is_genre INTEGER, name TEXT, name_path TEXT, content_rating TEXT);
        CREATE TABLE series(id INTEGER PRIMARY KEY, type TEXT, status TEXT, published_start_date TEXT, description TEXT,
            content_rating TEXT, total_chapters REAL, final_volume REAL, cover_url_template TEXT, anime_exists INTEGER,
            anime_start TEXT, anime_end TEXT, authors TEXT, artists TEXT, original_language TEXT DEFAULT 'ja');
        CREATE TABLE series_stats(series_id INTEGER PRIMARY KEY, rating REAL, rating_count INTEGER, popularity_global_current INTEGER);
        CREATE TABLE series_titles(series_id INTEGER, position INTEGER, language TEXT, traits TEXT, title TEXT, is_primary INTEGER);
        CREATE TABLE series_tags(series_id INTEGER, tag_id INTEGER, weight TEXT, is_spoiler INTEGER);
        CREATE TABLE series_sources(series_id INTEGER, provider TEXT, id TEXT);
        CREATE TABLE series_relationships(series_id INTEGER, to_series_id INTEGER, relation_type TEXT);
        CREATE TABLE series_merged(id INTEGER, merged_with INTEGER);
        INSERT INTO meta VALUES ('schema_version', '2.0');
        INSERT INTO series_merged VALUES (90, 3);
        INSERT INTO series_relationships VALUES (3, 13, 'sequel');
    """)
    names = sorted({t for s in SERIES for t in s[9].split()})
    c.executemany("INSERT INTO tags VALUES (?,NULL,?,?,?,'safe')",
                  [(i, int(n in ("Horror", "Comedy", "Drama")), n, f"Themes > {n}") for i, n in enumerate(names, 1)])
    order = sorted(SERIES, key=lambda s: -s[11])
    for s in SERIES:
        sid, title, english, author, kind, rating, chapters, status, year, tags, anime_end, ratings = s
        c.execute("INSERT INTO series VALUES (?,?,?,?,?,?,?,NULL,?,?,NULL,?,?,?,'ja')",
                  (sid, kind, status, f"{year}-04-01", f"**About** {title}.\n\n(Source: Somewhere)", rating, chapters,
                   "https://example.org/w{width}/x.{format}", int(bool(anime_end)), anime_end, json.dumps([author]), json.dumps([author])))
        c.execute("INSERT INTO series_stats VALUES (?,?,?,?)", (sid, 80.0, ratings, order.index(s) + 1))
        c.execute("INSERT INTO series_titles VALUES (?,0,'ja-Latn','[\"native\"]',?,1)", (sid, title))
        if english:
            c.execute("INSERT INTO series_titles VALUES (?,1,'en','[\"official\"]',?,1)", (sid, english))
        c.executemany("INSERT INTO series_tags VALUES (?,?,'core',0)", [(sid, names.index(t) + 1) for t in tags.split()])
        c.execute("INSERT INTO series_sources VALUES (?,'my_anime_list',?)", (sid, str(1000 + sid)))
    c.commit()
    c.close()
    return path


@pytest.fixture
def manga(tmp_path, dump):
    db = Database(tmp_path / "manga.sqlite3")
    import_dump(db, dump, date="2026-01-01")
    yield db
    db.close()


def _pb(number: int, value) -> bytes:
    def varint(n: int) -> bytes:
        out = bytearray()
        while n > 127:
            out.append(n & 127 | 128)
            n >>= 7
        return bytes(out + bytes([n]))
    if isinstance(value, float):
        return varint(number << 3 | 5) + struct.pack("<f", value)
    if isinstance(value, int):
        return varint(number << 3) + varint(value)
    raw = value.encode() if isinstance(value, str) else value
    return varint(number << 3 | 2) + varint(len(raw)) + raw


def write_backup(path, entries, now):
    """entries: (title, author, chapters in the source, chapters read, days since last read)"""
    out = b""
    for title, author, chapters, read, idle in entries:
        m = _pb(1, 1) + _pb(2, "/m") + _pb(3, title) + _pb(5, author)
        for n in range(1, chapters + 1):
            m += _pb(16, _pb(1, f"/c{n}") + _pb(2, f"Ch. {n}") + _pb(4, int(n <= read)) + _pb(9, float(n)))
        if read:
            m += _pb(104, _pb(1, "/c1") + _pb(2, int((now - idle * DAY) * 1000)))
        out += _pb(1, m)
    path.write_bytes(gzip.compress(out))
    return path


def status(db, sid):
    r = db.one("SELECT status, episodes_watched FROM user_anime WHERE anime_id=?", (sid,))
    return tuple(r) if r else None


def test_catalog_import_keeps_what_can_be_recommended(manga):
    have = {r["id"]: r for r in manga.query("SELECT * FROM anime")}
    assert 9 not in have                                  # hardly anybody rated it
    assert 14 not in have and 10 not in have              # pornographic; sexual work about children
    a = have[1]
    assert (a["title"], a["title_english"], a["format"], a["episodes"], a["origin_country"]) == \
        ("Kuro no Machi", "Black Town", "MANGA", 120, "JP")
    assert a["synopsis"] == "About Kuro no Machi."        # markup and source credit gone
    assert a["thumbnail_url"] == "https://example.org/w240/x.jpg"
    assert have[8]["format"] == "ONE_SHOT" and have[12]["origin_country"] == "KR"
    assert have[3]["franchise_id"] == have[13]["franchise_id"]
    assert manga.kv_get("medium") == "manga"
    assert ("MangaBaka", "https://mangabaka.org/1") in Library(manga).external_links(1)
    assert ("MyAnimeList", "https://myanimelist.net/manga/1001") in Library(manga).external_links(1)


def test_catalog_switches_and_what_stays_out(tmp_path, dump):
    from animehound.config import LimitSettings
    c = sqlite3.connect(dump)
    c.execute("INSERT INTO series VALUES (20,'novel','completed','2012-01-01','x','safe',30,NULL,NULL,0,NULL,NULL,'[]','[]','ja')")
    c.execute("INSERT INTO series_stats VALUES (20, 80, 5000, 20)")
    c.execute("INSERT INTO series_titles VALUES (20,0,'en','[]','A Light Novel',1)")
    c.commit()
    c.close()

    def ids(**switches):
        db = Database(tmp_path / f"m{len(switches)}{''.join(switches)}.sqlite3")
        import_dump(db, dump, limits=LimitSettings(**switches))
        out = {r[0]: r[1] for r in db.query("SELECT id, format FROM anime")}
        db.close()
        return out
    assert not {9, 20} & set(ids())
    assert 9 in ids(manga_min_ratings=False) and ids(manga_types=False)[20] == "NOVEL"
    assert not {10, 14} & set(ids(manga_min_ratings=False, manga_types=False))       # safety rules: no switch


def test_reimport_keeps_your_list_and_follows_merges(manga, dump):
    lib = Library(manga)
    lib.set_rating([1], 9)
    manga.execute("INSERT INTO anime(id, title) VALUES (90, 'Old entry')")
    lib.set_rating([90], 7)                               # MangaBaka has since merged 90 into 3
    import_dump(manga, dump)
    assert manga.scalar("SELECT rating FROM user_anime WHERE anime_id=1") == 9
    assert manga.scalar("SELECT rating FROM user_anime WHERE anime_id=3") == 7
    assert manga.scalar("SELECT count(*) FROM user_anime WHERE anime_id=90") == 0


def test_backup_becomes_a_reading_list(manga, tmp_path):
    now = 1_700_000_000.0
    f = write_backup(tmp_path / "x.tachibk", [
        ("Black Town", "Aoki Ren", 120, 120, 5),          # finished; the more popular namesake is by somebody else
        ("Night Visit", "", 80, 3, 400),                  # tried once, long ago
        ("Rain Garden", "Sato Yui", 30, 30, 2),           # caught up with a running series
        ("Spring Weather", "Hara Nao", 50, 50, 9),        # the source stops at 50 of 200: not finished
        ("Mugi to Neko", "", 60, 0, 0),
        ("Mugi to Neko", "", 60, 10, 1),                  # same series from a second source
        ("Entirely Unknown Thing", "", 5, 5, 1)], now)
    r = import_reading(manga, read_backup(f), now=now)
    assert r["series"] == 5 and r["unmatched"] == ["Entirely Unknown Thing"]
    assert status(manga, 1) == ("completed", 120) and status(manga, 11) is None
    assert status(manga, 3) == ("on_hold", 3)
    assert status(manga, 4) == ("watching", 30)
    assert status(manga, 6) == ("watching", 50)
    assert status(manga, 5) == ("watching", 10)
    # what you mark yourself wins, and importing again changes nothing
    Library(manga).set_rating([1], 10)
    Library(manga).set_status([3], "dropped")
    import_reading(manga, read_backup(f), now=now)
    assert status(manga, 3) == ("dropped", 3) and manga.scalar("SELECT rating FROM user_anime WHERE anime_id=1") == 10


def test_backup_errors_are_explained(tmp_path):
    (tmp_path / "a").write_bytes(b"not a backup")
    (tmp_path / "b").write_bytes(gzip.compress(b"\xff\xff\xff"))
    for name in "ab":
        with pytest.raises(BackupError):
            read_backup(tmp_path / name)


def test_recommendations_follow_your_reading(manga, tmp_path):
    lib = Library(manga)
    lib.set_status([1], "completed")
    manga.execute("UPDATE user_anime SET episodes_watched=120 WHERE anime_id=1")
    lib.set_rating([3], 9)
    res = Recommender(manga).run(RecParams(count=5, seed=1))
    got = [i["title"] for i in res.items]
    assert set(got[:2]) == {"Shiroi Heya", "Ame no Niwa"}      # same themes, one by the same author
    assert "Fuyu no Kawa" not in got                      # the sequel of one you know belongs to another mode
    assert "Seoul Night" not in got                       # Korean titles follow the setting for anime
    assert all(i["format"] in ("MANGA", "ONE_SHOT") for i in res.items)
    done = [i["title"] for i in Recommender(manga).run(RecParams(count=5, seed=1, status="FINISHED"), save=False).items]
    assert "Shiroi Heya" in done and "Ame no Niwa" not in done             # still running
    from animehound.recommend.backtest import backtest
    b = backtest(Recommender(manga))
    assert b.ranks and b.ranks[0][0] <= 4


def test_links_between_manga_and_anime(db, manga):
    hidamari = db.scalar("SELECT id FROM anime WHERE title='Hidamari Sketch'")
    two = "Vol 1, Chap 12 (S1) / Vol 5, Chap 63 Page 14 (S4)"
    assert links.adapted_until(two) == (63, 63, None)                    # stops mid-chapter: read that one again
    assert links.adapted_until(two, 1) == (12, 13, 1) and links.adapted_until(two, 4) == (63, 63, None)
    remarks = "Vol 24, Chap 99 (S7 + Movie 2) Skips 31.5, 71 - Also adapted Chap 108"
    assert links.adapted_until(remarks, 7) == (99, 100, None)            # not 109: that would skip chapters
    assert links.adapted_until(None) is None and links.adapted_until("Anime original") is None
    assert links.adaptations(db, manga)[hidamari] == 7
    # you know the anime -> where the manga goes on
    Library(db).set_rating([hidamari], 9)
    note = links.for_manga(db, manga).known[7]["note"]
    assert "rated the anime 9/10" in note and "season 1 stops at chapter 12 of 161, so continue from 13" in note
    rec = Recommender(manga, cross=links.for_manga(db, manga))
    shelves = {i["explanation"]["shelf"]: i for i in rec.run(RecParams(mode="shelves", count=30, seed=2)).items}
    assert shelves["Continue after the anime"]["title"] == "Hidamari Sketch"
    assert shelves["Continue after the anime"]["explanation"]["match"] >= 85
    # you read the manga -> its anime
    Library(manga).set_status([7], "completed")
    manga.execute("UPDATE user_anime SET episodes_watched=161 WHERE anime_id=7")
    assert links.for_anime(db, manga).known[hidamari]["note"] == "You've read the manga (Hidamari Sketch, 161 chapters)"


def test_core_keeps_the_two_media_apart(isolated_home, dump):
    from animehound.core import App
    anime = App()
    assert anime.other_medium() is None and anime.recommender().cross is None
    m = App(medium="manga")
    import_dump(m.db, dump)
    assert m.db.path != anime.db.path and m.library.medium == "manga" and anime.library.medium == "anime"
    assert not anime.db.scalar("SELECT count(*) FROM anime")
    assert m.recommender().medium == "manga" and anime.other_medium().medium == "manga"
