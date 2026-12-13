"""Managed .plexignore block: hides the organized destination and raw downloads
that are fully organized; follows apply and rollback; leaves user lines alone."""

from __future__ import annotations

import os

from fixtures.make_library import build_library

from animehound.fsops import rollback
from animehound.organize.planner import Organizer, PlanOptions
from animehound.organize.plexignore import BEGIN, END, escape, split_block
from animehound.scanner import Scanner


def _setup(db, settings, tmp_path):
    src = tmp_path / "torrents"
    build_library(src)
    dest = tmp_path / "Anime"
    dest.mkdir()
    sc = Scanner(db, settings)
    sc.add_root(str(src))
    sc.scan()
    return src, dest


def _apply(db, settings, dest):
    org = Organizer(db, settings)
    pid = org.create_plan(PlanOptions(destination=str(dest), template="title"))
    assert org.approve(pid, safe_only=True) > 0
    assert org.apply(pid)["failed"] == 0
    return org, pid


def _block(folder):
    return split_block((folder / ".plexignore").read_text())[1]


def test_not_configured_writes_nothing(db, settings, tmp_path):
    src, dest = _setup(db, settings, tmp_path)
    _apply(db, settings, dest)
    assert not (tmp_path / ".plexignore").exists()
    assert not (src / ".plexignore").exists()


def test_block_follows_apply_and_rollback(db, settings, tmp_path):
    src, dest = _setup(db, settings, tmp_path)
    (tmp_path / ".plexignore").write_text("# mine\nSomething Else/*\n")
    settings.organization.plexignore_dirs = [str(tmp_path)]
    org, pid = _apply(db, settings, dest)

    text = (tmp_path / ".plexignore").read_text()
    assert text.startswith("# mine\nSomething Else/*\n")          # user lines kept, first
    assert BEGIN in text and text.rstrip().endswith(END)
    entries = _block(tmp_path)
    assert "Anime/*" in entries
    raw = [e for e in entries if e.startswith("torrents/")]
    assert raw, entries

    # every hidden raw download has all its videos in the library (same inode)
    lib = {(os.stat(p).st_dev, os.stat(p).st_ino)
           for p, in db.query("SELECT path FROM files WHERE path LIKE ?", (str(dest) + "/%",))} | {
        (st.st_dev, st.st_ino) for st in (os.stat(os.path.join(r, f))
                                          for r, _, fs in os.walk(dest) for f in fs)}
    by_pattern = {escape(os.path.relpath(path, tmp_path)) + ("/*" if is_dir else ""): rid
                  for rid, path, is_dir in db.query("SELECT id, path, is_dir FROM releases")}
    for e in raw:
        rid = by_pattern.get(e)
        assert rid, e
        for p, partial in db.query("SELECT path, is_partial FROM files WHERE release_id=? AND kind='video'", (rid,)):
            assert not partial
            st = os.stat(p)
            assert (st.st_dev, st.st_ino) in lib

    # releases with an unfinished download or that weren't organized stay visible
    for path, in db.query("SELECT r.path FROM releases r WHERE EXISTS (SELECT 1 FROM files f WHERE "
                          "f.release_id=r.id AND f.is_partial=1) OR coalesce(r.user_class, r.auto_class)='non_anime'"):
        rel = os.path.relpath(path, tmp_path)
        assert escape(rel) + "/*" not in entries and escape(rel) not in entries

    # rollback removes the links, so the raw downloads must reappear
    rollback(db, plan_id=pid)
    org.refresh_media_ignores()
    assert _block(tmp_path) == ["Anime/*"]
    assert (tmp_path / ".plexignore").read_text().startswith("# mine\nSomething Else/*\n")


def test_escape_wildcards_and_comments():
    assert escape("[Grp] Show (2020) [1080p]") == "?Grp? Show (2020) ?1080p?"
    assert escape("#1 Show") == "?1 Show"
    assert escape("What? *Really*") == "What? ?Really?"


def test_split_block_without_end_marker_and_roundtrip():
    from animehound.organize.plexignore import render
    user, entries = split_block(f"a/*\n\n{BEGIN}\nx/*\ny\n")
    assert user.strip() == "a/*" and entries == ["x/*", "y"]
    text = render(user, ["x/*"])
    assert split_block(text) == (user.rstrip("\n"), ["x/*"])
    assert render("", ["x"]) == f"{BEGIN}\nx\n{END}\n"
