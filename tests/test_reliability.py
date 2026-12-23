"""Regression tests for concurrency and data-integrity fixes."""

from __future__ import annotations

import threading
import time

from animehound.db import Database


def test_shared_connection_write_is_not_swallowed_by_other_threads_transaction(tmp_path):
    """A UI write made while a worker's transaction is open on the same connection
    must not join that transaction (and vanish when the worker rolls back)."""
    db = Database(tmp_path / "t.sqlite3")
    db.execute("CREATE TABLE t(x)")
    started = threading.Event()

    def worker():
        try:
            with db.tx():
                db.execute("INSERT INTO t VALUES('worker')")
                started.set()
                time.sleep(0.3)
                raise RuntimeError("item failed")
        except RuntimeError:
            pass

    th = threading.Thread(target=worker)
    th.start()
    started.wait(2)
    with db.tx():
        db.execute("INSERT INTO t VALUES('user rating')")
    th.join()
    assert [r[0] for r in db.query("SELECT x FROM t")] == ["user rating"]
    db.close()


def test_nested_tx_same_thread_still_joins(tmp_path):
    db = Database(tmp_path / "t.sqlite3")
    db.execute("CREATE TABLE t(x)")
    try:
        with db.tx():
            db.execute("INSERT INTO t VALUES(1)")
            with db.tx():
                db.execute("INSERT INTO t VALUES(2)")
            raise RuntimeError
    except RuntimeError:
        pass
    assert db.scalar("SELECT count(*) FROM t") == 0
    db.close()


def test_recovery_skips_while_apply_lock_held(monkeypatch):
    """Startup recovery must never touch a plan whose apply holds the lock, and
    background workers (recover=False) never run recovery at all."""
    from animehound import fsops
    from animehound.core import App
    from animehound.organize.planner import apply_lock

    calls = []
    monkeypatch.setattr(fsops, "recover_interrupted", lambda db: calls.append(1) or [])
    first = App()
    first.db  # runs recovery normally
    assert calls == [1]
    with apply_lock(first.db) as got:
        assert got
        App().db
        assert calls == [1]           # lock held elsewhere: skipped
    App(recover=False).db
    assert calls == [1]
    App().db
    assert calls == [1, 1]


def test_terminal_escapes_in_untrusted_names_are_stripped():
    from rich.console import Console
    from rich.text import Text
    from textual.content import Content

    from animehound.termsafe import clean, harden
    harden()
    evil = "Show \x1b]52;c;cHduZWQ=\x07- 01 \x1b[2J\x9b31m\x7f.mkv"
    for plain in (Text(evil).plain, Content(evil).plain, Content.from_markup(evil).plain, clean(evil)):
        assert not any(ord(ch) < 0x20 or 0x7F <= ord(ch) < 0xA0 for ch in plain), repr(plain)
        assert "Show" in plain and ".mkv" in plain
    con = Console(record=True, width=200, color_system=None, force_terminal=True)
    con.print(evil)
    assert "\x1b]52" not in con.export_text(styles=False)
    assert "a\tb\nc" == Text("a\tb\nc").plain   # tabs and newlines survive


def test_destination_names_drop_controls_and_bidi_overrides():
    from animehound.organize.templates import sanitize_component
    assert sanitize_component("Show\u202evkm.exe") == "Showvkm.exe"
    assert sanitize_component("a\x1b]0;x\x07b\x9bc") == "a]0;xbc"
    assert sanitize_component("進撃の巨人 - 01.mkv") == "進撃の巨人 - 01.mkv"


def test_undecodable_file_name_is_skipped_not_fatal(tmp_path, db, settings):
    """Old torrents can carry Shift-JIS names; one of them used to abort the whole scan."""
    import os
    from animehound.scanner import Scanner
    root = tmp_path / "dl"
    root.mkdir()
    (root / "Gakuen Alice - 01.mkv").write_bytes(b"x")
    with open(os.path.join(os.fsencode(root), b"[Grp] \x83A\x83j\x83\x81 - 01.mkv"), "wb") as fh:
        fh.write(b"x")
    sc = Scanner(db, settings)
    sc.add_root(str(root))
    _, st = sc.scan()
    assert st.releases_seen == 1
    assert any("not valid UTF-8" in e for e in st.errors)


def test_unmatched_japanese_episode_names_go_to_review_not_non_anime(tmp_path, db, settings):
    from animehound.scanner import Scanner
    root = tmp_path / "dl"
    root.mkdir()
    (root / "[字幕組] 見知らぬ番組 第01話 [1080p].mp4").write_bytes(b"x")
    sc = Scanner(db, settings)
    sc.add_root(str(root))
    sc.scan()
    assert db.scalar("SELECT auto_class FROM releases") == "uncertain"
