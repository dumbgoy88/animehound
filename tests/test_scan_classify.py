"""Scanner + classifier against the synthetic messy library."""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from fixtures.make_library import build_library, build_mixed_torrent

from animehound.scanner import Scanner


def snapshot(root: Path) -> dict:
    out = {}
    for dirpath, dirs, files in os.walk(root):
        for name in dirs + files:
            p = os.path.join(dirpath, name)
            st = os.lstat(p)
            out[p] = (st.st_mode, st.st_size, st.st_mtime_ns, st.st_ino, st.st_nlink)
    return out


@pytest.fixture
def lib(tmp_path):
    root = tmp_path / "torrents"
    manifest = build_library(root)
    return root, manifest


def test_scan_is_read_only(db, settings, lib):
    root, _ = lib
    before = snapshot(root)
    sc = Scanner(db, settings)
    sc.add_root(str(root))
    sc.scan()
    sc.scan(force=True)
    assert snapshot(root) == before


def test_classification_matches_manifest(db, settings, lib):
    root, manifest = lib
    sc = Scanner(db, settings)
    sc.add_root(str(root))
    sc.scan()
    rows = {r["path"]: r for r in db.query(
        "SELECT r.*, a.title AS atitle FROM releases r LEFT JOIN anime a ON a.id=r.auto_anime_id")}
    wrong = []
    for rel_path, exp in manifest.items():
        r = rows.get(str(root / rel_path))
        if r is None:
            continue  # fixture entries that are not releases (e.g. symlinks)
        got = r["auto_class"]
        ok = (got in ("anime", "probable") if exp["classification"] == "anime"
              else got == "non_anime" if exp["classification"] == "non_anime" else True)
        if not ok:
            wrong.append((rel_path, exp["classification"], got, r["auto_reasons"]))
    assert not wrong, wrong
    # anime with known catalog titles resolved to the right entry
    gakuen = [r for p, r in rows.items() if "Gakuen Alice" in p]
    assert gakuen and all(r["atitle"] == "Gakuen Alice" for r in gakuen)


def test_incremental_rescan_skips_unchanged(db, settings, lib):
    root, _ = lib
    sc = Scanner(db, settings)
    sc.add_root(str(root))
    _, s1 = sc.scan()
    _, s2 = sc.scan()
    assert s2.releases_unchanged == s1.releases_seen
    assert s2.releases_new == 0 and s2.releases_changed == 0


def test_user_override_survives_rescan(db, settings, lib):
    root, _ = lib
    sc = Scanner(db, settings)
    sc.add_root(str(root))
    sc.scan()
    rid = db.scalar("SELECT id FROM releases WHERE name LIKE 'Breaking%'")
    db.execute("UPDATE releases SET user_class='anime', review_state='confirmed' WHERE id=?", (rid,))
    sc.scan(force=True)
    r = db.one("SELECT user_class, review_state FROM releases WHERE id=?", (rid,))
    assert r["user_class"] == "anime" and r["review_state"] == "confirmed"


def test_disconnected_root_is_unavailable_not_deleted(db, settings, lib, tmp_path):
    root, _ = lib
    sc = Scanner(db, settings)
    sc.add_root(str(root))
    sc.scan()
    n = db.scalar("SELECT count(*) FROM releases")
    os.rename(root, tmp_path / "unplugged")      # simulate the drive vanishing
    _, stats = sc.scan()
    assert stats.roots_unavailable
    assert db.scalar("SELECT count(*) FROM releases") == n
    assert db.scalar("SELECT count(*) FROM releases WHERE status='missing'") == 0
    assert db.scalar("SELECT count(*) FROM releases WHERE status='unavailable'") == n
    os.rename(tmp_path / "unplugged", root)
    sc.scan()
    assert db.scalar("SELECT count(*) FROM releases WHERE status='present'") == n


def test_exclusion_rules(db, settings, lib):
    root, _ = lib
    sc = Scanner(db, settings)
    sc.add_root(str(root))
    db.execute("INSERT INTO exclusion_rules(level, pattern, action) VALUES ('glob', '*Gakuen Alice*', 'exclude')")
    sc.scan()
    classes = {r[0] for r in db.query("SELECT auto_class FROM releases WHERE name LIKE '%Gakuen Alice%'")}
    assert classes == {"ignored"}


def test_library_root_not_reimported(db, settings, tmp_path):
    src = tmp_path / "torrents"
    (src / "Anime").mkdir(parents=True)
    (src / "[Group] Gakuen Alice - 01 [1080p].mkv").write_bytes(b"x")
    (src / "Anime" / "Gakuen Alice (2004)").mkdir()
    (src / "Anime" / "Gakuen Alice (2004)" / "ep.mkv").write_bytes(b"x")
    sc = Scanner(db, settings)
    sc.add_root(str(src))
    sc.add_root(str(src / "Anime"), "library")
    sc.scan()
    torrent_root = db.scalar("SELECT id FROM library_roots WHERE kind='torrent'")
    paths = [r[0] for r in db.query("SELECT path FROM releases WHERE root_id=?", (torrent_root,))]
    assert all("/Anime/" not in p for p in paths)


def test_mixed_torrent_scans(db, settings, tmp_path):
    root = tmp_path / "t"
    build_mixed_torrent(root)
    sc = Scanner(db, settings)
    sc.add_root(str(root))
    sc.scan()
    assert db.scalar("SELECT count(*) FROM releases") >= 1


def test_cancel(db, settings, lib):
    import threading
    root, _ = lib
    sc = Scanner(db, settings)
    sc.add_root(str(root))
    ev = threading.Event()
    ev.set()
    sid, _ = sc.scan(cancel=ev)
    assert db.scalar("SELECT status FROM scans WHERE id=?", (sid,)) == "cancelled"
    sid2, _ = sc.scan(resume_scan_id=sid)
    assert db.scalar("SELECT status FROM scans WHERE id=?", (sid2,)) == "completed"


def test_not_anime_applies_to_same_match_and_plans_skip_it(db, settings, tmp_path):
    from animehound.library import Library
    from animehound.organize.planner import Organizer, PlanOptions
    root = tmp_path / "t"
    (root / "Gakuen Alice Complete").mkdir(parents=True)
    (root / "Gakuen Alice Complete" / "Gakuen Alice - 01.mkv").write_bytes(b"x")
    (root / "[Group] Gakuen Alice - 02 [1080p].mkv").write_bytes(b"y")
    dest = tmp_path / "Anime"
    dest.mkdir()
    sc = Scanner(db, settings)
    sc.add_root(str(root))
    sc.scan()
    org = Organizer(db, settings)
    pid = org.create_plan(PlanOptions(destination=str(dest)))
    org.approve(pid)
    lib = Library(db)
    first = db.scalar("SELECT id FROM releases WHERE name LIKE 'Gakuen Alice Complete'")
    lib.correct_release([first], cls="non_anime")
    assert lib.last_propagated == 1
    assert {r[0] for r in db.query("SELECT coalesce(user_class, auto_class) FROM releases")} == {"non_anime"}
    res = org.apply(pid)  # stale plan: reclassified releases are skipped, nothing is linked
    assert res["done"] == 0 and not list(dest.rglob("*.mkv"))
    sc.scan(force=True)   # rule persists for future scans
    assert {r[0] for r in db.query("SELECT coalesce(user_class, auto_class) FROM releases")} == {"non_anime"}
