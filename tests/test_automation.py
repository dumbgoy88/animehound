"""Watcher automation, crash simulation and external classification evidence."""

from __future__ import annotations

import os
import subprocess
import sys
import textwrap

from animehound.config import AutomationRule
from animehound.core import App
from animehound.config import get_paths
from animehound.fsops import recover_interrupted
from animehound.scanner import Scanner
from animehound.tasks.watcher import Watcher


def make_app(db, settings):
    app = App(paths=get_paths().ensure())
    app.__dict__["db"] = db
    app._settings = settings
    app.save_settings = lambda: None
    return app


def setup_inbox(tmp_path):
    inbox = tmp_path / "inbox"
    (inbox / "[Group] Gakuen Alice [BD 1080p]").mkdir(parents=True)
    for e in range(1, 4):
        (inbox / "[Group] Gakuen Alice [BD 1080p]" / f"[Group] Gakuen Alice - {e:02d}.mkv").write_bytes(b"v" * 100)
    (inbox / "Breaking.Bad.S01E01.720p.BluRay.x264-DEMAND.mkv").write_bytes(b"x")
    dest = tmp_path / "Anime"
    dest.mkdir()
    return inbox, dest


def test_watcher_manual_mode_changes_nothing(db, settings, tmp_path):
    inbox, dest = setup_inbox(tmp_path)
    app = make_app(db, settings)
    Scanner(db, settings).add_root(str(inbox), "incoming")
    w = Watcher(app)
    w.tick(log=lambda m: None)
    w.tick(log=lambda m: None)
    assert list(dest.iterdir()) == []


def test_watcher_auto_hardlink_rule(db, settings, tmp_path):
    inbox, dest = setup_inbox(tmp_path)
    settings.automation_mode = "auto_hardlink"
    settings.automation_rules = [AutomationRule(source=str(inbox), destination=str(dest), operation="hardlink",
                                                enabled=True)]
    app = make_app(db, settings)
    Scanner(db, settings).add_root(str(inbox), "incoming")
    w = Watcher(app)
    r1 = w.tick(log=lambda m: None)          # first sighting: not yet stable
    assert r1["auto_applied"] == 0
    r2 = w.tick(log=lambda m: None)          # unchanged -> stable -> organized
    assert r2["auto_applied"] == 3
    linked = list((dest / "Gakuen Alice (2004)").iterdir())
    assert len(linked) == 3 and all(p.stat().st_nlink == 2 for p in linked)
    # non-anime never touched
    assert not any("Breaking" in p.name for p in dest.rglob("*"))
    # destination is registered as a library root and not re-imported as incoming
    assert db.scalar("SELECT kind FROM library_roots WHERE path=?", (str(dest),)) == "library"


def test_interrupted_copy_is_recovered(db, tmp_path):
    """Kill the process mid-copy; recovery must remove only our temp file."""
    src = tmp_path / "src"
    src.mkdir()
    f = src / "big.mkv"
    f.write_bytes(os.urandom(20 * 1024 * 1024))
    dest = tmp_path / "dest"
    dest.mkdir()
    script = textwrap.dedent(f"""
        import os, signal
        from animehound.db import Database
        from animehound.fsops import Executor, FileOp
        db = Database({str(db.path)!r})
        state = {{"n": 0}}
        def progress(n):
            state["n"] += 1
            if state["n"] == 1:
                os.kill(os.getpid(), signal.SIGKILL)
        ex = Executor(db, dest_root={str(dest)!r}, verify_hash=True, progress=progress)
        ex.run(FileOp("copy", {str(f)!r}, {str(dest / "big.mkv")!r}))
    """)
    p = subprocess.run([sys.executable, "-c", script], capture_output=True)
    assert p.returncode != 0  # killed
    assert db.scalar("SELECT state FROM op_journal ORDER BY id DESC LIMIT 1") == "intent"
    leftovers = [x for x in dest.rglob("*") if x.is_file()]
    assert leftovers  # partial temp file exists
    recover_interrupted(db)
    assert not [x for x in dest.rglob("*") if x.is_file()]
    assert f.stat().st_size == 20 * 1024 * 1024
    assert db.scalar("SELECT state FROM op_journal WHERE op='copy'") == "abandoned"


def test_external_evidence_demotes_live_action(db, settings, tmp_path, monkeypatch):
    root = tmp_path / "t"
    root.mkdir()
    (root / "[SubsPlease] Mononoke Hime - 01 (1080p).mkv").write_bytes(b"x")
    calls = []

    def fake(title, year):
        calls.append(title)
        return (-3.0, "TMDB matches a live-action title")
    sc = Scanner(db, settings)
    monkeypatch.setattr(sc, "_external_evidence", fake)
    sc.add_root(str(root))
    sc.scan()
    r = db.one("SELECT auto_class, auto_reasons FROM releases")
    assert calls, "weak catalog match should consult external evidence"
    assert r["auto_class"] == "non_anime" and "live-action" in r["auto_reasons"]


def test_strong_match_ignores_external_evidence(db, settings, tmp_path, monkeypatch):
    root = tmp_path / "t"
    root.mkdir()
    (root / "[SubsPlease] Gakuen Alice - 01 (1080p).mkv").write_bytes(b"x")
    sc = Scanner(db, settings)
    monkeypatch.setattr(sc, "_external_evidence", lambda t, y: (-3.0, "TMDB matches a live-action title"))
    sc.add_root(str(root))
    sc.scan()
    assert db.scalar("SELECT auto_class FROM releases") == "anime"
