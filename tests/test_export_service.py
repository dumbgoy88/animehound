import csv
import json
import sqlite3
import tarfile
from contextlib import closing
from datetime import datetime

import pytest

from animehound.config import get_paths
from animehound.core import App
from animehound.exports.formats import parse_mal_xml, to_mal_xml
from animehound.exports.service import export, import_list
from animehound.library.collection import SmartCollections


@pytest.fixture
def app(db):
    app = App(paths=get_paths().ensure())
    app.__dict__["db"] = db
    return app


def _anime_id(db, mal_id=1001):
    return db.scalar("SELECT anime_id FROM anime_ids WHERE provider='mal' AND provider_id=?", (mal_id,))


def _user_data(db, anime_id):
    return tuple(db.one("SELECT status, rating, episodes_watched FROM user_anime WHERE anime_id=?", (anime_id,)))


def test_library_export(app, db, tmp_path):
    anime_id = _anime_id(db)
    db.execute("UPDATE anime SET title='作品 / & friends' WHERE id=?", (anime_id,))
    app.library.set_rating([anime_id], 8.5)
    app.library.tag([anime_id], app.library.create_tag("Favorite theme"))
    app.settings.external_links = {"Example": "https://example.org/?q={title_q}"}

    path = export(app, "library", "json")
    assert path.parent == app.paths.data_dir / "exports"
    datetime.strptime(path.name, "library-%Y%m%d-%H%M%S.json")
    row, = json.loads(path.read_text())
    assert row["title"] == "作品 / & friends"
    assert row["rating"] == 8.5
    assert row["year"] == 2004
    assert row["personal_tags"] == ["Favorite theme"]
    assert (row["mal_id"], row["anilist_id"]) == (1001, 5001)
    assert row["links"] == {"Example": "https://example.org/?q=%E4%BD%9C%E5%93%81%20%2F%20%26%20friends"}

    csv_path = tmp_path / "custom" / "library.csv"
    assert export(app, "library", "csv", str(csv_path)) == csv_path
    with csv_path.open(newline="") as file:
        csv_row, = csv.DictReader(file)
    assert json.loads(csv_row["personal_tags"]) == ["Favorite theme"]
    assert json.loads(csv_row["links"]) == row["links"]


@pytest.mark.parametrize(
    ("fmt", "title_fragment"),
    [("md", "作品 &amp; friends"), ("txt", "作品 & friends"), ("html", "<td>作品 &amp; friends</td>")],
)
def test_library_table_formats(app, db, fmt, title_fragment):
    anime_id = _anime_id(db)
    db.execute("UPDATE anime SET title='作品 & friends' WHERE id=?", (anime_id,))
    app.library.set_status([anime_id], "watching")
    path = export(app, "library", fmt)
    assert path.suffix == f".{fmt}"
    assert title_fragment in path.read_text()


def test_recommendation_export_uses_latest_or_explicit_run(app, db):
    db.executemany("INSERT INTO rec_runs(id, created_at, mode, params) VALUES (?, ?, 'discover', '{}')",
                   [(1, 100), (2, 200)])
    db.executemany(
        "INSERT INTO rec_items(run_id, anime_id, rank, score, signals, explanation) VALUES (?, ?, 1, .8, '{}', ?)",
        [(1, _anime_id(db, 1002), "{}"),
         (2, _anime_id(db), '{"reasons":["First reason","Second reason"],"matching_tags":["cute"]}')],
    )

    row, = json.loads(export(app, "recommendations", "json").read_text())
    assert (row["run_id"], row["rank"], row["title"], row["score"], row["status"]) == (2, 1, "Gakuen Alice", .8, "pending")
    assert (row["year"], row["format"], row["created_at"]) == (2004, "TV", 200)
    assert row["reasons"] == "First reason | Second reason"
    assert row["matching_tags"] == ["cute"]
    assert (row["mal_id"], row["anilist_id"]) == (1001, 5001)
    assert any("Gakuen%20Alice" in url for url in row["links"].values())
    old_row, = json.loads(export(app, "recommendations", "json", run_id=1).read_text())
    assert old_row["mal_id"] == 1002


def test_plan_and_operations_exports(app, db):
    db.executemany(
        "INSERT INTO plans(id, created_at, status, destination, template, strategy) VALUES (?, 100, 'draft', '/lib', '', 'copy')",
        [(1,), (2,)],
    )
    db.executemany(
        "INSERT INTO plan_items(plan_id, source_path, dest_path, operation, size, extra_bytes, warnings, conflict, torrent) "
        "VALUES (?, ?, '/lib/show', 'copy', 100, 100, '[\"Warning\"]', 'Collision', '{\"hash\":\"abc\"}')",
        [(1, "/src/first"), (2, "/src/second")],
    )
    db.executemany(
        "INSERT INTO op_journal(plan_id, op, source, dest, state, started_at) VALUES (?, 'copy', ?, '/lib/show', 'committed', 100)",
        [(1, "/src/first"), (2, "/src/second")],
    )

    row, = json.loads(export(app, "plan", "json").read_text())
    assert row["plan_id"] == 2
    assert (row["source"], row["dest"], row["operation"], row["status"]) == ("/src/second", "/lib/show", "copy", "pending")
    assert row["size"] == row["extra_bytes"] == 100
    assert row["warnings"] == ["Warning"]
    assert row["conflict"] == "Collision"
    assert row["torrent"] == {"hash": "abc"}
    row, = json.loads(export(app, "plan", "json", plan_id=1).read_text())
    assert row["source"] == "/src/first"

    operations = json.loads(export(app, "operations", "json").read_text())
    assert [row["plan_id"] for row in operations] == [1, 2]
    row, = json.loads(export(app, "operations", "json", plan_id=2).read_text())
    assert row == operations[1]
    assert row["state"] == "committed"


def test_duplicates_and_missing_exports(app, db):
    anime_id = _anime_id(db, 1004)
    db.execute("INSERT INTO library_roots(id, path) VALUES (1, '/src')")
    for release_id, name in [(1, "First"), (2, "Second")]:
        path = f"/src/{name}"
        db.execute(
            "INSERT INTO releases(id, root_id, path, name, is_dir, auto_class, auto_anime_id, parsed, first_seen, last_seen) "
            "VALUES (?, 1, ?, ?, 1, 'anime', ?, ?, 100, 100)",
            (release_id, path, name, anime_id,
             '{"raw":"Episode 1","resolution":"1080p","video_codec":"HEVC","source":"BD"}'),
        )
        db.execute(
            "INSERT INTO files(release_id, root_id, path, size, mtime_ns, dev, inode, kind, episode, first_seen, last_seen) "
            "VALUES (?, 1, ?, 100, 0, 1, ?, 'video', 1, 100, 100)",
            (release_id, f"{path}/01.mkv", release_id),
        )

    duplicates = json.loads(export(app, "duplicates", "json").read_text())
    assert {row["release"] for row in duplicates} == {"First", "Second"}
    for row in duplicates:
        assert row["title"] == "Hidamari Sketch"
        assert row["path"] == f"/src/{row['release']}"
        assert (row["resolution"], row["codec"], row["source"], row["size"], row["episodes"]) == (
            "1080p", "HEVC", "BD", 100, [1],
        )

    missing = json.loads(export(app, "missing", "json").read_text())
    incomplete, = [row for row in missing if row["kind"] == "incomplete_series"]
    assert incomplete["title"] == "Hidamari Sketch"
    assert incomplete["missing"] == list(range(2, 13))
    gaps = [row for row in missing if row["kind"] == "franchise_gap"]
    assert {row["title"] for row in gaps} == {"Hidamari Sketch x 365", "Hidamari Sketch x Hoshimittsu"}
    assert all(row["have"] == ["Hidamari Sketch"] for row in gaps)


def test_collections_export_forces_json(app, db):
    SmartCollections(db).create("Rated", {"min_rating": 8})
    path = export(app, "collections", "csv")
    assert path.suffix == ".json"
    rows = {row["name"]: row for row in json.loads(path.read_text())}
    assert rows["Rated"]["definition"] == {"filter": {"min_rating": 8}}
    assert rows["Incomplete series"]["builtin"]


def test_backup_contains_consistent_database_and_excludes_secrets(app, db, tmp_path):
    anime_id = _anime_id(db)
    app.library.set_rating([anime_id], 7.5)
    app.paths.config_file.write_text("first_run_complete = true\n")
    app.paths.secrets_file.write_text('token = "private"\n')

    path = export(app, "backup", "csv")
    assert path.parent == app.paths.backup_dir
    assert path.name.endswith(".tar.gz")
    with tarfile.open(path) as archive:
        assert set(archive.getnames()) == {app.paths.db_file.name, "config.toml", "manifest.json"}
        assert archive.extractfile("config.toml").read() == b"first_run_complete = true\n"
        manifest = json.load(archive.extractfile("manifest.json"))
        assert manifest["version"]
        assert datetime.fromisoformat(manifest["created_at"]).tzinfo is not None
        snapshot = tmp_path / "snapshot.sqlite3"
        snapshot.write_bytes(archive.extractfile(app.paths.db_file.name).read())
    with closing(sqlite3.connect(snapshot)) as restored:
        assert restored.execute("PRAGMA integrity_check").fetchone() == ("ok",)
        assert restored.execute("SELECT rating FROM user_anime WHERE anime_id=?", (anime_id,)).fetchone() == (7.5,)


def test_mal_round_trip_preserves_existing_rating_for_unrated_entry(app, db, caplog):
    rated = _anime_id(db)
    unrated = _anime_id(db, 1002)
    app.library.set_status([rated], "watching")
    app.library.set_rating([rated], 8)
    app.library.mark_episode(rated, 1)
    app.library.set_status([unrated], "on_hold")

    path = export(app, "mal", "csv")
    assert path.suffix == ".xml"
    rows = parse_mal_xml(path.read_text())
    assert {row["mal_id"]: row["score"] for row in rows} == {1001: 8, 1002: 0}
    path.write_text(to_mal_xml([*rows, {**rows[0], "mal_id": 999999}]))
    db.execute("DELETE FROM user_anime")
    app.library.set_rating([unrated], 6)

    assert import_list(app, path, "mal") == 2
    assert _user_data(db, rated) == ("watching", 8, 1)
    assert _user_data(db, unrated) == ("on_hold", 6, 0)
    assert "Skipped 1 mal list entries" in caplog.text


def test_anilist_export_and_import(app, db, tmp_path):
    anime_id = _anime_id(db)
    app.library.set_rating([anime_id], 8)
    app.library.set_status([anime_id], "on_hold")
    app.library.mark_episode(anime_id, 1)

    exported = export(app, "anilist", "html")
    assert exported.suffix == ".json"
    row, = json.loads(exported.read_text())
    assert row == {"anilist_id": 5001, "mal_id": 1001, "title": "Gakuen Alice",
                   "status": "PAUSED", "score": 8, "progress": 1}

    source = tmp_path / "anilist.json"
    entries = [
        {"media": {"id": provider_id, "idMal": mal_id, "title": {}}, "status": status, "score": score, "progress": 5}
        for provider_id, mal_id, status, score in [
            (5001, 1001, "COMPLETED", 87),
            (5002, 1002, "REPEATING", 7.5),
            (5003, 1003, "PLANNING", 0),
            (99999, 1004, "DROPPED", 5),
        ]
    ]
    third = _anime_id(db, 1003)
    app.library.set_rating([third], 9)
    source.write_text(json.dumps({"data": {"MediaListCollection": {"lists": [{"entries": entries}]}}}))

    assert import_list(app, source, "anilist") == 3
    assert _user_data(db, anime_id) == ("completed", 8.7, 5)
    assert _user_data(db, _anime_id(db, 1002)) == ("watching", 7.5, 5)
    assert _user_data(db, third) == ("plan_to_watch", 9, 5)
    assert db.scalar("SELECT count(*) FROM user_anime") == 3


def test_rejects_generic_xml(app):
    with pytest.raises(ValueError, match="only available for MyAnimeList"):
        export(app, "library", "xml")
