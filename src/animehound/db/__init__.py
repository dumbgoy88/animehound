"""SQLite access: connection setup, migrations, small helpers.

All interfaces (GUI, TUI, CLI, background workers) open their own
connections to the same WAL-mode database; SQLite handles cross-process
coordination. Long-running writers keep transactions short.
"""

from __future__ import annotations

import json
import shutil
import sqlite3
import threading
import time
from contextlib import contextmanager
from importlib import resources
from pathlib import Path
from typing import Any, Iterator

from ..config import AppPaths, get_paths


class Database:
    def __init__(self, path: str | Path, *, readonly: bool = False):
        self.path = str(path)
        self.readonly = readonly
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        uri = f"file:{self.path}?mode=ro" if readonly else self.path
        self.conn = sqlite3.connect(uri, uri=readonly, timeout=30, isolation_level=None,
                                    check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        # One connection may be shared by a UI thread and a worker. Without this lock a
        # write from one thread would silently join (and be rolled back with) the other
        # thread's open transaction. Held for the whole of tx() and for each statement.
        self._lock = threading.RLock()
        c = self.conn
        c.execute("PRAGMA foreign_keys = ON")
        c.execute("PRAGMA busy_timeout = 30000")
        if not readonly and self.path != ":memory:":
            c.execute("PRAGMA journal_mode = WAL")
        c.execute("PRAGMA synchronous = NORMAL")
        c.execute("PRAGMA temp_store = MEMORY")
        c.execute("PRAGMA cache_size = -64000")
        if not readonly:
            migrate(self.conn)

    # -- helpers ---------------------------------------------------------
    def execute(self, sql: str, params: Any = ()) -> sqlite3.Cursor:
        with self._lock:
            return self.conn.execute(sql, params)

    def executemany(self, sql: str, seq) -> sqlite3.Cursor:
        with self._lock:
            return self.conn.executemany(sql, seq)

    def query(self, sql: str, params: Any = ()) -> list[sqlite3.Row]:
        with self._lock:
            return self.conn.execute(sql, params).fetchall()

    def one(self, sql: str, params: Any = ()) -> sqlite3.Row | None:
        with self._lock:
            return self.conn.execute(sql, params).fetchone()

    def scalar(self, sql: str, params: Any = ()) -> Any:
        with self._lock:
            row = self.conn.execute(sql, params).fetchone()
        return None if row is None else row[0]

    @contextmanager
    def tx(self, immediate: bool = True) -> Iterator[sqlite3.Connection]:
        """Explicit transaction. Nested use (same thread) joins the outer transaction;
        another thread sharing this connection waits until it ends."""
        with self._lock:
            if self.conn.in_transaction:
                yield self.conn
                return
            self.conn.execute("BEGIN IMMEDIATE" if immediate else "BEGIN")
            try:
                yield self.conn
            except BaseException:
                self.conn.execute("ROLLBACK")
                raise
            else:
                self.conn.execute("COMMIT")

    def kv_get(self, key: str, default: Any = None) -> Any:
        v = self.scalar("SELECT value FROM kv WHERE key=?", (key,))
        return default if v is None else json.loads(v)

    def kv_set(self, key: str, value: Any) -> None:
        self.execute("INSERT INTO kv(key,value) VALUES(?,?) "
                     "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                     (key, json.dumps(value)))

    def backup(self, dest: str | Path) -> Path:
        dest = Path(dest)
        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp = dest.with_suffix(dest.suffix + ".tmp")
        target = sqlite3.connect(tmp)
        with target:
            self.conn.backup(target)
        target.close()
        tmp.replace(dest)
        return dest

    def close(self) -> None:
        self.conn.close()


def migrate(conn: sqlite3.Connection) -> list[str]:
    """Apply pending ``migrations/*.sql`` files in name order.

    Applied migrations are tracked by filename, so independently developed
    features can add uniquely named files without renumbering conflicts.
    """
    conn.execute("CREATE TABLE IF NOT EXISTS schema_migrations "
                 "(name TEXT PRIMARY KEY, applied_at REAL NOT NULL)")
    done = {r[0] for r in conn.execute("SELECT name FROM schema_migrations")}
    pkg = resources.files(__package__) / "migrations"
    names = sorted(p.name for p in pkg.iterdir() if p.name.endswith(".sql"))
    applied = []
    for name in names:
        if name in done:
            continue
        sql = (pkg / name).read_text(encoding="utf-8")
        conn.execute("BEGIN IMMEDIATE")
        try:
            # re-check inside the write lock (another process may have migrated)
            if conn.execute("SELECT 1 FROM schema_migrations WHERE name=?", (name,)).fetchone():
                conn.execute("COMMIT")
                continue
            for stmt in _split_sql(sql):
                conn.execute(stmt)
            conn.execute("INSERT INTO schema_migrations VALUES (?,?)", (name, time.time()))
            conn.execute("COMMIT")
        except BaseException:
            conn.execute("ROLLBACK")
            raise
        applied.append(name)
    return applied


def _split_sql(sql: str) -> list[str]:
    out, buf = [], []
    for line in sql.splitlines():
        buf.append(line)
        chunk = "\n".join(buf)
        if line.rstrip().endswith(";") and sqlite3.complete_statement(chunk):
            out.append(chunk)
            buf = []
    rest = "\n".join(buf).strip()
    if rest and not all(l.strip().startswith("--") or not l.strip() for l in buf):
        out.append(rest)
    return out


def open_db(paths: AppPaths | None = None, *, readonly: bool = False) -> Database:
    paths = (paths or get_paths()).ensure()
    return Database(paths.db_file, readonly=readonly)


def backup_db(db: Database, paths: AppPaths | None = None) -> Path:
    paths = (paths or get_paths()).ensure()
    stamp = time.strftime("%Y%m%d-%H%M%S")
    return db.backup(paths.backup_dir / f"animehound-{stamp}.sqlite3")


def restore_db(backup_file: str | Path, paths: AppPaths | None = None) -> Path:
    """Restore a backup. The current DB is first preserved alongside it."""
    paths = (paths or get_paths()).ensure()
    cur = paths.db_file
    if cur.exists():
        keep = paths.backup_dir / f"pre-restore-{time.strftime('%Y%m%d-%H%M%S')}.sqlite3"
        src = Database(cur)
        src.backup(keep)
        src.close()
    tmp = cur.with_suffix(".restore.tmp")
    shutil.copy2(backup_file, tmp)
    for suffix in ("-wal", "-shm"):
        side = Path(str(cur) + suffix)
        if side.exists():
            side.unlink()
    tmp.replace(cur)
    return cur


def jdump(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"), default=str)


def jload(s: str | None, default: Any = None) -> Any:
    if s is None or s == "":
        return default
    return json.loads(s)
