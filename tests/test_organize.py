"""File organization: planning, hardlinks, conflicts, rollback, crash recovery."""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from fixtures.make_library import build_library, build_mixed_torrent
from test_scan_classify import snapshot

from animehound.fsops import (Executor, FileOp, UnsafeOperation, recover_interrupted, rollback,
                              detect_capabilities, safe_join)
from animehound.organize.planner import Organizer, PlanOptions
from animehound.organize.templates import render_template, sanitize_component, validate_template
from animehound.scanner import Scanner


@pytest.fixture
def scanned(db, settings, tmp_path):
    src = tmp_path / "torrents"
    manifest = build_library(src)
    dest = tmp_path / "Anime"
    dest.mkdir()
    sc = Scanner(db, settings)
    sc.add_root(str(src))
    sc.scan()
    return src, dest, manifest


def test_hardlink_organization_preserves_sources(db, settings, scanned):
    src, dest, _ = scanned
    before = {p: v for p, v in snapshot(src).items()}
    org = Organizer(db, settings)
    pid = org.create_plan(PlanOptions(destination=str(dest), template="title"))
    items = org.items(pid)
    assert items
    assert {i["operation"] for i in items if i["status"] == "pending"} <= {"hardlink"}
    assert org.approve(pid, safe_only=True) > 0
    res = org.apply(pid)
    assert res["failed"] == 0
    after = snapshot(src)
    # same files, same contents/mtimes; only link counts increased
    assert set(after) == set(before)
    for p, (mode, size, mtime, ino, nlink) in before.items():
        a = after[p]
        assert a[:4] == (mode, size, mtime, ino)
    for it in org.items(pid):
        if it["status"] == "done":
            assert os.stat(it["dest_path"]).st_ino == os.stat(it["source_path"]).st_ino


def test_non_anime_never_planned(db, settings, scanned):
    src, dest, manifest = scanned
    org = Organizer(db, settings)
    pid = org.create_plan(PlanOptions(destination=str(dest), template="title",
                                      include_classes=["anime", "probable", "uncertain"]))
    non_anime = [str(src / p) for p, e in manifest.items() if e["classification"] == "non_anime"]
    for it in org.items(pid):
        assert not any(it["source_path"] == p or it["source_path"].startswith(p + "/") for p in non_anime)


def test_incomplete_downloads_not_imported(db, settings, scanned):
    src, dest, _ = scanned
    org = Organizer(db, settings)
    pid = org.create_plan(PlanOptions(destination=str(dest)))
    for it in org.items(pid):
        if it["source_path"].endswith((".part", ".!qB")):
            assert it["status"] == "blocked"


def test_move_refused_for_unknown_torrent_ownership(db, settings, scanned):
    src, dest, _ = scanned
    org = Organizer(db, settings)
    pid = org.create_plan(PlanOptions(destination=str(dest), strategy="move"))
    items = org.items(pid)
    assert items and all(i["status"] in ("blocked", "skipped") for i in items)
    assert org.approve(pid) == 0


def test_collision_never_overwrites(db, settings, scanned):
    src, dest, _ = scanned
    org = Organizer(db, settings)
    pid = org.create_plan(PlanOptions(destination=str(dest)))
    first = next(i for i in org.items(pid) if i["status"] == "pending")
    Path(first["dest_path"]).parent.mkdir(parents=True, exist_ok=True)
    Path(first["dest_path"]).write_bytes(b"precious user file")
    pid2 = org.create_plan(PlanOptions(destination=str(dest)))
    clash = next(i for i in org.items(pid2) if i["dest_path"] == first["dest_path"])
    assert clash["conflict"]
    # the older plan was replaced and can't be applied by accident...
    with pytest.raises(ValueError, match="replaced"):
        org.apply(pid)
    # ...and even if forced through the executor, it refuses to overwrite
    db.execute("UPDATE plans SET status='draft' WHERE id=?", (pid,))
    org.approve(pid)
    org.apply(pid)
    assert Path(first["dest_path"]).read_bytes() == b"precious user file"


def test_rollback_restores_state(db, settings, scanned):
    src, dest, _ = scanned
    before_src = snapshot(src)
    org = Organizer(db, settings)
    pid = org.create_plan(PlanOptions(destination=str(dest)))
    org.approve(pid, safe_only=True)
    org.apply(pid)
    assert any(dest.iterdir())
    res = rollback(db, plan_id=pid)
    assert res.failed == 0
    assert list(dest.iterdir()) == []
    assert snapshot(src) == before_src


def test_rollback_refuses_when_original_gone(db, settings, tmp_path):
    src = tmp_path / "s"
    src.mkdir()
    f = src / "a.mkv"
    f.write_bytes(b"data")
    dest = tmp_path / "d"
    dest.mkdir()
    ex = Executor(db, dest_root=str(dest))
    ex.run(FileOp("hardlink", str(f), str(dest / "a.mkv")))
    f.unlink()  # user deleted the torrent; the library link is the only copy now
    res = rollback(db, batch=ex.batch)
    assert res.failed == 1
    assert (dest / "a.mkv").read_bytes() == b"data"


def test_copy_and_move_verified(db, settings, tmp_path):
    src = tmp_path / "s"
    src.mkdir()
    f = src / "a.mkv"
    f.write_bytes(os.urandom(300_000))
    data = f.read_bytes()
    dest = tmp_path / "d"
    dest.mkdir()
    ex = Executor(db, dest_root=str(dest), verify_hash=True)
    ex.run(FileOp("copy", str(f), str(dest / "copy.mkv")))
    assert (dest / "copy.mkv").read_bytes() == data and f.exists()
    ex.run(FileOp("move", str(f), str(dest / "moved.mkv")))
    assert (dest / "moved.mkv").read_bytes() == data and not f.exists()
    rollback(db, batch=ex.batch)
    assert f.read_bytes() == data
    assert not (dest / "moved.mkv").exists() and not (dest / "copy.mkv").exists()


def test_source_changed_since_plan_refused(db, tmp_path):
    src = tmp_path / "s"
    src.mkdir()
    f = src / "a.mkv"
    f.write_bytes(b"one")
    st = f.stat()
    f.write_bytes(b"three")
    dest = tmp_path / "d"
    dest.mkdir()
    ex = Executor(db, dest_root=str(dest))
    with pytest.raises(UnsafeOperation):
        ex.run(FileOp("hardlink", str(f), str(dest / "a.mkv"), expect_size=st.st_size))
    assert not (dest / "a.mkv").exists()


def test_crash_recovery_removes_only_temp(db, tmp_path):
    src = tmp_path / "s"
    src.mkdir()
    f = src / "a.mkv"
    f.write_bytes(b"payload")
    dest = tmp_path / "d"
    dest.mkdir()
    from animehound.fsops import TMP_PREFIX, Journal
    tmp = dest / f"{TMP_PREFIX}deadbeef"
    tmp.write_bytes(b"pay")  # half-written copy from a "crash"
    Journal(db).intent("copy", str(f), str(dest / "a.mkv"), batch="x", src_st=f.stat(), tmp=str(tmp))
    msgs = recover_interrupted(db)
    assert not tmp.exists() and f.read_bytes() == b"payload"
    assert db.scalar("SELECT state FROM op_journal") == "abandoned"
    assert msgs


def test_path_traversal_blocked(tmp_path):
    with pytest.raises(UnsafeOperation):
        safe_join(str(tmp_path), "..", "etc")
    assert "/" not in sanitize_component("a/../../b")
    assert sanitize_component("..") == "_"
    assert sanitize_component(".hidden").startswith("_")
    assert sanitize_component('a:b?', windows_safe=True) == "a_b_"
    assert validate_template("{title}/../{year}")
    assert validate_template("{title.__class__}")
    assert render_template("{title} ({year})", {"title": "ようこそ/x", "year": None}) == ["ようこそ∕x"]


def test_capabilities_same_fs(tmp_path):
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    caps = detect_capabilities(str(tmp_path / "a"), str(tmp_path / "b"))
    assert caps.same_device and caps.hardlink


def test_mixed_torrent_only_anime_files(db, settings, tmp_path):
    src = tmp_path / "t"
    manifest = build_mixed_torrent(src)
    dest = tmp_path / "Anime"
    dest.mkdir()
    sc = Scanner(db, settings)
    sc.add_root(str(src))
    sc.scan()
    db.execute("UPDATE releases SET user_class='anime'")
    org = Organizer(db, settings)
    pid = org.create_plan(PlanOptions(destination=str(dest), template="preserve"))
    for it in org.items(pid):
        assert it["source_path"].rsplit(".", 1)[-1].lower() in {"mkv", "mp4", "avi", "ass", "srt", "ssa",
                                                                 "mka", "ttf", "otf"}


def test_jellyfin_renaming(db, settings, scanned):
    src, dest, _ = scanned
    org = Organizer(db, settings)
    pid = org.create_plan(PlanOptions(destination=str(dest), rename_files=True, naming_convention="jellyfin"))
    dests = [i["dest_path"] for i in org.items(pid) if "Banana Fish" in i["dest_path"]]
    assert any(d.endswith("Banana Fish (2018)/Season 01/Banana Fish S01E07.mkv") for d in dests), dests[:3]


def test_episode_list_keeps_bonus_separate(db, settings, tmp_path):
    from animehound.library.media import episode_files
    root = tmp_path / "t"
    rel = root / "[Group] Gakuen Alice [1080p][BD]"
    (rel / "Bonus").mkdir(parents=True)
    for e in range(1, 4):
        (rel / f"[Group] Gakuen Alice - {e:02d} [1080p].mkv").write_bytes(b"v")
        (rel / "Bonus" / f"[Group] Gakuen Alice VOL.1 Bonus - {e:02d} [1080p].mkv").write_bytes(b"b")
    sc = Scanner(db, settings)
    sc.add_root(str(root))
    sc.scan()
    aid = db.scalar("SELECT id FROM anime WHERE title='Gakuen Alice'")
    main = episode_files(db, aid)
    assert [f["episode"] for f in main] == [1, 2, 3] and not any("Bonus" in f["path"] for f in main)
    assert len(episode_files(db, aid, include_extras=True)) == 6


def test_new_plan_keeps_decisions(db, settings, scanned):
    src, dest, _ = scanned
    org = Organizer(db, settings)
    pid = org.create_plan(PlanOptions(destination=str(dest)))
    pend = [i for i in org.items(pid) if i["status"] == "pending"]
    assert len(pend) >= 2
    org.approve(pid, [pend[0]["id"]])
    org.reject(pid, [pend[1]["id"]])
    pid2 = org.create_plan(PlanOptions(destination=str(dest)))
    by_src = {i["source_path"]: i["status"] for i in org.items(pid2)}
    assert by_src[pend[0]["source_path"]] == "approved"
    assert by_src[pend[1]["source_path"]] == "rejected"
    assert all(by_src[i["source_path"]] == "pending" for i in pend[2:])
    status = dict(db.query("SELECT id, status FROM plans WHERE id IN (?,?)", (pid, pid2)))
    assert status == {pid: "cancelled", pid2: "approved"}


def test_already_linked_counts_as_done_and_single_apply(db, settings, scanned):
    import fcntl
    src, dest, _ = scanned
    org = Organizer(db, settings)
    org.lock_wait = 0.2
    pid = org.create_plan(PlanOptions(destination=str(dest)))
    org.approve(pid, safe_only=True)
    first = next(i for i in org.items(pid) if i["status"] == "approved")
    Path(first["dest_path"]).parent.mkdir(parents=True, exist_ok=True)
    os.link(first["source_path"], first["dest_path"])       # linked by someone else already
    with open(db.path + ".apply.lock", "a") as held:          # another apply is running
        fcntl.flock(held, fcntl.LOCK_EX)
        with pytest.raises(ValueError, match="another plan"):
            org.apply(pid)
    res = org.apply(pid)
    assert res["failed"] == 0
    it = next(i for i in org.items(pid) if i["id"] == first["id"])
    assert it["status"] == "done" and "already in place" in it["error"]


def test_copy_already_placed_counts_as_done_but_different_file_fails(db, settings, scanned):
    import shutil
    src, dest, _ = scanned
    org = Organizer(db, settings)
    pid = org.create_plan(PlanOptions(destination=str(dest), strategy="copy"))
    # copying the whole fixture may not fit in a busy /tmp; only two items are applied here
    db.execute("UPDATE plan_items SET conflict=NULL WHERE plan_id=? AND conflict='insufficient space'", (pid,))
    items = [i for i in org.items(pid) if i["status"] == "pending" and i["operation"] == "copy"][:2]
    assert len(items) == 2
    org.approve(pid, [i["id"] for i in items])
    same, other = items[0], items[1]
    for it in (same, other):
        Path(it["dest_path"]).parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(same["source_path"], same["dest_path"])            # identical copy already there
    Path(other["dest_path"]).write_bytes(b"x" * os.path.getsize(other["source_path"]))  # same size, other bytes
    before = Path(other["dest_path"]).read_bytes()
    res = org.apply(pid)
    got = {i["id"]: i for i in org.items(pid)}
    assert got[same["id"]]["status"] == "done" and "already in place" in got[same["id"]]["error"]
    assert got[other["id"]]["status"] == "failed" and "never overwritten" in got[other["id"]]["error"]
    assert Path(other["dest_path"]).read_bytes() == before                 # never touched
    assert res["failed"] == 1


def test_confident_probable_releases_are_planned(db, settings, scanned):
    src, dest, _ = scanned
    org = Organizer(db, settings)
    rid = db.scalar("SELECT id FROM releases WHERE auto_class='anime' AND user_class IS NULL LIMIT 1")
    db.execute("UPDATE releases SET auto_class='probable', auto_confidence=0.85 WHERE id=?", (rid,))
    off = org.create_plan(PlanOptions(destination=str(dest)))
    assert not [i for i in org.items(off) if i["release_id"] == rid]
    on = org.create_plan(PlanOptions(destination=str(dest), probable_min_confidence=0.8))
    mine = [i for i in org.items(on) if i["release_id"] == rid]
    assert mine and "probable match" in mine[0]["warnings"]
    hi = org.create_plan(PlanOptions(destination=str(dest), probable_min_confidence=0.9))
    assert not [i for i in org.items(hi) if i["release_id"] == rid]


def test_startup_recovery_respects_running_apply(tmp_path, monkeypatch):
    import fcntl
    monkeypatch.setenv("ANIMEHOUND_HOME", str(tmp_path / "home"))
    from animehound.core import App
    from animehound.organize.planner import apply_lock_path
    a = App()
    a.db.execute("INSERT INTO plans(created_at, status, destination, template, strategy) VALUES (0,'applying','/x','t','auto')")
    with open(apply_lock_path(a.db), "a") as held:
        fcntl.flock(held, fcntl.LOCK_EX)
        assert App().db.scalar("SELECT status FROM plans") == "applying"   # someone is applying: untouched
    assert App().db.scalar("SELECT status FROM plans") == "partial"         # nobody is: stale, marked partial


def test_rollback_prunes_only_empty_folders(db, settings, scanned):
    src, dest, _ = scanned
    org = Organizer(db, settings)
    pid = org.create_plan(PlanOptions(destination=str(dest)))
    org.approve(pid, safe_only=True)
    org.apply(pid)
    done = [i for i in org.items(pid) if i["status"] == "done"]
    keep_dir = Path(done[0]["dest_path"]).parent
    (keep_dir / "my notes.txt").write_text("mine")                  # user added a file afterwards
    db.execute("DELETE FROM op_journal WHERE op='mkdir'")            # dirs not journaled (e.g. made by another plan)
    rollback(db, plan_id=pid)
    assert (keep_dir / "my notes.txt").read_text() == "mine"         # folder with content survives
    assert dest.exists()                                             # the destination root itself is never removed
    left = [p for p in dest.rglob("*") if p.is_dir() and not any(p.iterdir())]
    assert not left                                                  # no empty folders left behind


def test_continue_watching(db, settings, tmp_path):
    from animehound.library import Library
    from animehound.library.media import continue_watching
    from animehound.scanner import Scanner
    root = tmp_path / "t" / "[Group] Gakuen Alice [1080p]"
    root.mkdir(parents=True)
    for e in (1, 2, 3):
        (root / f"[Group] Gakuen Alice - {e:02d} [1080p].mkv").write_bytes(bytes([e]))
    sc = Scanner(db, settings)
    sc.add_root(str(tmp_path / "t"))
    sc.scan()
    aid = db.scalar("SELECT id FROM anime WHERE title='Gakuen Alice'")
    Library(db).mark_episode(aid, 1)
    cw = continue_watching(db)
    assert cw and cw[0]["anime_id"] == aid and cw[0]["next_episode"] == 2
    Library(db).set_status([aid], "completed")
    assert not continue_watching(db)


def test_watching_updates_status(db):
    from animehound.library import Library
    lib = Library(db)
    aid = db.scalar("SELECT id FROM anime WHERE episodes=2 LIMIT 1") or db.scalar("SELECT id FROM anime WHERE episodes>1 LIMIT 1")
    total = db.scalar("SELECT episodes FROM anime WHERE id=?", (aid,))
    lib.set_status([aid], "plan_to_watch")
    lib.mark_episode(aid, 1)
    assert db.scalar("SELECT status FROM user_anime WHERE anime_id=?", (aid,)) == "watching"
    for e in range(2, total + 1):
        lib.mark_episode(aid, e)
    assert db.scalar("SELECT status FROM user_anime WHERE anime_id=?", (aid,)) == "completed"
    lib.set_status([aid], "dropped")
    lib.mark_episode(aid, 1)
    assert db.scalar("SELECT status FROM user_anime WHERE anime_id=?", (aid,)) == "dropped"


def test_plan_reports_releases_scanned_after_it(db, settings, scanned, tmp_path):
    from animehound.scanner import Scanner
    src, dest, _ = scanned
    org = Organizer(db, settings)
    pid = org.create_plan(PlanOptions(destination=str(dest)))
    assert org.newer_releases(pid) == 0
    (src / "[SubsPlease] Sousou no Frieren - 05 (1080p) [ABCD9999].mkv").write_bytes(b"x" * 4096)
    Scanner(db, settings).scan()
    assert org.newer_releases(pid) == 1
    fresh = org.create_plan(PlanOptions(destination=str(dest)))
    assert org.newer_releases(fresh) == 0


def test_organized_files_never_come_back(db, settings, scanned, tmp_path):
    """Once a release is in the library it stays done: after being re-matched to another
    show, with a second download of it elsewhere, and rejections stick across applies."""
    import shutil
    src, dest, _ = scanned
    org = Organizer(db, settings)
    pid = org.create_plan(PlanOptions(destination=str(dest)))
    org.approve(pid, safe_only=True)
    pending = [i for i in org.items(pid) if i["status"] == "pending"]
    if pending:
        org.reject(pid, [pending[0]["id"]])
    org.apply(pid)
    done = [i for i in org.items(pid) if i["status"] == "done"]
    assert done
    Scanner(db, settings).scan()                                 # library folder gets indexed

    # 1) the release is re-matched to a different anime: it's already in the library
    rid = done[0]["release_id"]
    other = db.scalar("SELECT id FROM anime WHERE id != ? ORDER BY id LIMIT 1", (done[0]["anime_id"],))
    db.execute("UPDATE releases SET user_anime_id=? WHERE id=?", (other, rid))
    # 2) a second, identical download of another release on a "second drive"
    dup_src = next(i for i in done if i["release_id"] != rid)
    rel_path = db.scalar("SELECT path FROM releases WHERE id=?", (dup_src["release_id"],))
    drive2 = tmp_path / "drive2"
    drive2.mkdir()
    sc = Scanner(db, settings)
    if os.path.isdir(rel_path):
        shutil.copytree(rel_path, drive2 / os.path.basename(rel_path))
    else:
        shutil.copy2(rel_path, drive2 / os.path.basename(rel_path))
    sc.add_root(str(drive2))
    sc.scan()

    pid2 = org.create_plan(PlanOptions(destination=str(dest)))
    items = org.items(pid2)
    moved = [i for i in items if i["release_id"] == rid]
    assert moved and all(i["status"] == "skipped" and i["conflict"].startswith("already organized at")
                         for i in moved)
    second = [i for i in items if i["source_path"].startswith(str(drive2))]
    assert second and all(i["status"] == "skipped" and "second copy" in i["conflict"] for i in second), [(i["status"], i["conflict"], i["dest_path"][-50:]) for i in second]
    if pending:
        again = next(i for i in items if i["source_path"] == pending[0]["source_path"])
        assert again["status"] == "rejected"                     # rejection survived the apply
    assert not [i for i in items if i["status"] == "pending" and i["release_id"] in (rid,)]


def test_apply_refuses_copies_when_space_ran_out_since_planning(db, settings, scanned, monkeypatch):
    import shutil
    from collections import namedtuple
    src, dest, _ = scanned
    org = Organizer(db, settings)
    pid = org.create_plan(PlanOptions(destination=str(dest), strategy="copy"))
    db.execute("UPDATE plan_items SET conflict=NULL WHERE plan_id=? AND conflict='insufficient space'", (pid,))
    items = [i for i in org.items(pid) if i["status"] == "pending" and i["operation"] == "copy"][:2]
    org.approve(pid, [i["id"] for i in items])
    Usage = namedtuple("Usage", "total used free")
    monkeypatch.setattr(shutil, "disk_usage", lambda p: Usage(10 << 30, (10 << 30) - (512 << 20), 512 << 20))
    res = org.apply(pid)
    assert res["failed"] == 2 and res["done"] == 0
    for it in org.items(pid):
        if it["id"] in {i["id"] for i in items}:
            assert it["status"] == "failed" and "not enough free space" in it["error"]
            assert not os.path.exists(it["dest_path"])
