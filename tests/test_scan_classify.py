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


def test_rescan_restores_missing_files_without_rewriting_present_ones(db, settings, lib):
    root, _ = lib
    sc = Scanner(db, settings)
    sc.add_root(str(root))
    sc.scan()
    rid = db.scalar("SELECT release_id FROM files LIMIT 1")
    db.execute("UPDATE files SET status='unavailable' WHERE release_id=?", (rid,))
    seen_before = db.scalar("SELECT max(last_seen) FROM files WHERE release_id!=?", (rid,))
    sc.scan()
    assert db.scalar("SELECT count(*) FROM files WHERE status!='present'") == 0
    assert db.scalar("SELECT max(last_seen) FROM files WHERE release_id!=?", (rid,)) == seen_before


def test_quick_scan_finds_new_and_finished_downloads_only(db, settings, lib, monkeypatch):
    import time
    monkeypatch.setattr("animehound.scanner.YOUNG_RELEASE_HOURS", 0)   # only mtime/unfinished hints here
    root, _ = lib
    sc = Scanner(db, settings)
    sc.add_root(str(root))
    sc.scan()
    before = snapshot(root)
    n = db.scalar("SELECT count(*) FROM releases")
    st = sc.quick_scan()
    # nothing new: only the two unfinished downloads in the fixture are re-checked
    assert st.releases_seen == 2 and st.releases_new == st.releases_changed == 0
    since = time.time()
    time.sleep(0.01)
    show = root / "[Grp] Sousou no Frieren S2"
    show.mkdir()
    (show / "[Grp] Sousou no Frieren S2 - 01.mkv.!qB").write_bytes(b"x" * 1024)   # still downloading
    st = sc.quick_scan(since)
    assert st.releases_new == 1 and st.new_names == [show.name]
    assert db.scalar("SELECT incomplete FROM releases WHERE path=?", (str(show),)) == 1
    os.rename(show / "[Grp] Sousou no Frieren S2 - 01.mkv.!qB", show / "[Grp] Sousou no Frieren S2 - 01.mkv")
    st = sc.quick_scan(time.time() + 3600)        # even with no mtime hint, unfinished downloads are re-checked
    assert st.releases_changed == 1
    assert db.scalar("SELECT incomplete FROM releases WHERE path=?", (str(show),)) == 0
    assert db.scalar("SELECT count(*) FROM releases") == n + 1
    # read-only, and never marks anything missing (only full scans do)
    after = snapshot(root)
    assert {k: v for k, v in after.items() if not k.startswith(str(show))} == before
    assert db.scalar("SELECT count(*) FROM releases WHERE status='missing'") == 0
    assert db.scalar("SELECT max(finished_at) FROM scans WHERE status='completed'") < since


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


@pytest.mark.parametrize("name,title,year,coll", [
    ("[Group] Sample Show 2006+2009+Movie [1080p BD][AV1]", "Sample Show", 2006, True),
    ("Sample Comedy S01-S03+OVA 1080p Dual Audio BDRip 10 bits x265", "Sample Comedy", None, True),
    ("[Group] Short! + Extras [BD 1920x1080 x265 10Bit AC3]", "Short!", None, True),
    ("[Group] Metal Band Story [BD 1080p] [FLAC]", "Metal Band Story", None, False),
])
def test_collection_names(name, title, year, coll):
    from animehound.parsing import parse_name
    p = parse_name(name, is_dir=True)
    assert p.title == title and p.year == year and p.is_collection is coll
    assert p.format_hint not in ("OVA", "MOVIE", "SPECIAL")


def test_anime_sources_and_games():
    from animehound.classify import ReleaseFacts, classify, composition_category
    from animehound.config import ClassificationPolicy
    from animehound.parsing import parse_name
    game = ReleaseFacts(path="/x/SomeGame", name="SomeGame", parsed=parse_name("SomeGame", is_dir=True),
                        video_count=8, software_count=200, audio_count=50000, image_count=10000)
    assert composition_category(game) == "software"
    bd = ReleaseFacts(path="/x/s", name="s", parsed=parse_name("s", is_dir=True), video_count=12, image_count=300)
    assert composition_category(bd) is None
    n = "Sample.Show.S01E04.1080p.CR.WEB-DL.AAC2.0.H.264-GRP.mkv"
    v = classify(ReleaseFacts(path=n, name=n, parsed=parse_name(n), video_count=1), [], {}, ClassificationPolicy())
    assert any("streaming source" in r for r in v.reasons)
    n = "Some.Western.Movie.2016.1080p.BluRay.H264.AAC-GRP[TGx]"
    v = classify(ReleaseFacts(path=n, name=n, parsed=parse_name(n), video_count=1), [], {}, ClassificationPolicy())
    assert v.cls == "non_anime"


def test_accept_whole_show(db, settings, tmp_path):
    from animehound.library import Library
    from animehound.scanner import Scanner
    root = tmp_path / "t"
    root.mkdir()
    for e in (1, 2, 3):
        (root / f"Gakuen.Alice.S01E0{e}.1080p.WEB-DL.mkv").write_bytes(b"x")
    sc = Scanner(db, settings)
    sc.add_root(str(root))
    sc.scan()
    lib = Library(db)
    ids = [r[0] for r in db.query("SELECT id FROM releases ORDER BY id")]
    aid = db.scalar("SELECT eff_anime_id FROM release_effective WHERE id=?", (ids[0],))
    assert aid and all(db.scalar("SELECT eff_anime_id FROM release_effective WHERE id=?", (i,)) == aid for i in ids)
    db.execute("UPDATE releases SET auto_class='probable', review_state='needs_review'")
    assert sorted(lib.same_show_queued([ids[0]])) == sorted(ids)
    lib.confirm_releases(lib.same_show_queued([ids[0]]))
    assert not lib.review_queue(states=("needs_review",))


def test_quick_scan_rechecks_young_releases_written_in_place(db, settings, lib):
    """Clients that preallocate files write into them without renaming anything,
    so the folder's mtime never changes; new releases are re-checked anyway."""
    import time
    root, _ = lib
    sc = Scanner(db, settings)
    sc.add_root(str(root))
    show = root / "[Grp] Sousou no Frieren S3"
    show.mkdir()
    ep = show / "[Grp] Sousou no Frieren S3 - 01.mkv"
    ep.write_bytes(b"\0" * 4096)              # preallocated while downloading
    sc.scan()
    old = os.stat(show).st_mtime_ns
    with ep.open("r+b") as fh:                # the client fills the file in
        fh.write(b"x" * 4096)
    os.utime(show, ns=(old, old))
    st = sc.quick_scan(time.time() + 1)
    assert st.releases_changed == 1


def test_extras_and_specials_never_shadow_episodes():
    from animehound.parsing import parse_path
    extra = parse_path("Extra Sp/Sample Show - Extra #1.mkv")
    assert extra.is_extra
    assert parse_path("NC OP ED/Show NCOP1.mkv").is_extra
    sp = parse_path("Specials/[G] Show - 02.mkv")
    assert not sp.is_extra and sp.season == 0
    assert parse_path("Season 1/Specials/[G] Show - S00E01.mkv").season == 0
    assert parse_path("Season 2/Show - 05.mkv").season == 2
    ep = parse_path("Sample Show. - 01.mkv")
    assert ep.episode == 1 and not ep.is_extra and ep.season is None
    assert parse_path("Sparkle/Show - 01.mkv").season is None      # "sp" inside a word is not specials


def test_episode_list_puts_real_episodes_first(db, settings, tmp_path):
    from animehound.library.media import episode_files
    root = tmp_path / "t"
    show = root / "[Grp] Sousou no Frieren (BD)"
    for rel in ["Extra Sp/Sousou no Frieren - Extra #1.mkv", "Extra Sp/Sousou no Frieren - Extra #2.mkv",
                "Specials/[Grp] Sousou no Frieren - 01.mkv",
                "[Grp] Sousou no Frieren - 01.mkv", "[Grp] Sousou no Frieren - 02.mkv"]:
        (show / rel).parent.mkdir(parents=True, exist_ok=True)
        (show / rel).write_bytes(b"x" * 1024)
    sc = Scanner(db, settings)
    sc.add_root(str(root))
    sc.scan()
    aid = db.scalar("SELECT coalesce(user_anime_id, auto_anime_id) FROM releases")
    assert aid
    files = episode_files(db, aid, include_extras=True)
    names = [os.path.basename(f["path"]) for f in files]
    assert names[:2] == ["[Grp] Sousou no Frieren - 01.mkv", "[Grp] Sousou no Frieren - 02.mkv"]
    assert files[2]["season"] == 0                                  # the special, after the series
    assert [f["is_extra"] for f in files[3:]] == [True, True]
