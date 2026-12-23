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
