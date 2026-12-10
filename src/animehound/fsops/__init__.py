"""Filesystem capability detection and the journaled operation executor.

Safety rules enforced here (see FILE_SAFETY.md):

* Every mutation is preceded by a durable ``intent`` journal row and followed
  by ``committed``/``failed``. Crash recovery inspects intents on startup.
* Destinations are never overwritten: final placement uses
  ``renameat2(RENAME_NOREPLACE)`` or ``link()`` (both fail if the target
  exists). Copies go to a temp file in the destination directory first.
* Sources are re-validated (size + mtime + inode) right before acting; if a
  file changed since planning, the operation is refused.
* The only deletions this module ever performs are: a temp file it created,
  a destination file it created (rollback, after identity verification),
  an empty directory it created (``rmdir``), and the source of an
  explicitly approved *move* after the copy was verified. No recursive
  deletion exists anywhere in the code base.
* Hardlinked media contents are never opened for writing.
"""

from __future__ import annotations

import ctypes
import logging
import ctypes.util
import errno
import fcntl
import hashlib
import os
import shutil
import stat
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from ..db import Database

_log = logging.getLogger("animehound.fsops")
FICLONE = 0x40049409
RENAME_NOREPLACE = 1
AT_FDCWD = -100
TMP_PREFIX = ".animehound-tmp-"
CHUNK = 8 * 1024 * 1024

NO_HARDLINK_FS = {"vfat", "msdos", "exfat", "fuseblk-exfat"}
NETWORK_FS = {"cifs", "smb3", "smbfs", "nfs", "nfs4", "fuse.sshfs", "9p"}


class FsOpError(Exception):
    pass


class UnsafeOperation(FsOpError):
    pass


# ---------------------------------------------------------------------------
# Mount / capability detection
# ---------------------------------------------------------------------------

@dataclass
class MountInfo:
    mount_id: int
    mount_point: str
    fstype: str
    source: str
    dev: str      # major:minor
    options: str


def _unescape_mount(s: str) -> str:
    return s.replace("\\040", " ").replace("\\011", "\t").replace("\\012", "\n").replace("\\134", "\\")


def read_mounts() -> list[MountInfo]:
    out = []
    try:
        with open("/proc/self/mountinfo", encoding="utf-8", errors="surrogateescape") as fh:
            for line in fh:
                parts = line.split()
                sep = parts.index("-")
                out.append(MountInfo(int(parts[0]), _unescape_mount(parts[4]), parts[sep + 1],
                                     _unescape_mount(parts[sep + 2]), parts[2], parts[5]))
    except (OSError, ValueError):
        pass
    return out


def mount_for(path: str, mounts: list[MountInfo] | None = None) -> MountInfo | None:
    mounts = mounts if mounts is not None else read_mounts()
    p = os.path.realpath(path)
    best = None
    for m in mounts:
        mp = m.mount_point.rstrip("/") or "/"
        if p == mp or p.startswith(mp.rstrip("/") + "/") or mp == "/":
            if best is None or len(mp) >= len(best.mount_point):
                best = m
    return best


def _existing_ancestor(path: str) -> str:
    p = os.path.abspath(path)
    while not os.path.exists(p):
        parent = os.path.dirname(p)
        if parent == p:
            break
        p = parent
    return p


@dataclass
class Capabilities:
    same_device: bool
    same_mount: bool
    same_filesystem: bool
    src_fs: str | None
    dst_fs: str | None
    hardlink: bool
    reflink: bool
    symlink: bool
    dst_network: bool
    free_bytes: int
    notes: list[str]


_probe_cache: dict[tuple[str, str], bool] = {}


def _probe_in_dir(dst_dir: str, kind: str) -> bool:
    """Probe hardlink/reflink support with temporary files *inside the
    destination* (never in the source tree)."""
    key = (dst_dir, kind)
    if key in _probe_cache:
        return _probe_cache[key]
    a = os.path.join(dst_dir, f"{TMP_PREFIX}probe-{uuid.uuid4().hex}")
    b = a + "-2"
    ok = False
    try:
        with open(a, "xb") as fh:
            fh.write(b"animehound capability probe")
        if kind == "hardlink":
            os.link(a, b)
            ok = os.stat(a).st_ino == os.stat(b).st_ino
        elif kind == "reflink":
            with open(a, "rb") as s, open(b, "xb") as d:
                fcntl.ioctl(d.fileno(), FICLONE, s.fileno())
            ok = True
        elif kind == "symlink":
            os.symlink(a, b)
            ok = os.path.islink(b)
    except OSError:
        ok = False
    finally:
        for p in (b, a):
            try:
                os.unlink(p)
            except OSError:
                pass
    _probe_cache[key] = ok
    return ok


def detect_capabilities(src: str, dst: str) -> Capabilities:
    mounts = read_mounts()
    dst_real = _existing_ancestor(dst)
    src_st, dst_st = os.stat(src), os.stat(dst_real)
    ms, md = mount_for(src, mounts), mount_for(dst_real, mounts)
    notes: list[str] = []
    same_dev = src_st.st_dev == dst_st.st_dev
    same_mount = bool(ms and md and ms.mount_id == md.mount_id) if ms and md else same_dev
    same_fs = bool(ms and md and ms.source == md.source and ms.fstype == md.fstype
                   and ms.source not in ("none", "tmpfs")) or same_dev
    src_fs, dst_fs = (ms.fstype if ms else None), (md.fstype if md else None)
    writable = os.access(dst_real, os.W_OK)
    hard = reflink = sym = False
    if writable:
        probe_dir = dst_real if os.path.isdir(dst_real) else os.path.dirname(dst_real)
        if same_dev and same_mount and dst_fs not in NO_HARDLINK_FS:
            hard = _probe_in_dir(probe_dir, "hardlink")
        elif same_dev and not same_mount:
            notes.append("same device but different mount (bind mount): hardlinks fail with EXDEV")
        if same_fs and dst_fs in ("btrfs", "xfs", "bcachefs", "ocfs2", "zfs"):
            reflink = _probe_in_dir(probe_dir, "reflink")
        sym = _probe_in_dir(probe_dir, "symlink")
    else:
        notes.append("destination not writable")
    if src_fs == "btrfs" and dst_fs == "btrfs" and same_fs and not same_dev:
        notes.append("different btrfs subvolumes: hardlinks impossible, reflinks possible")
    free = shutil.disk_usage(dst_real).free
    return Capabilities(same_dev, same_mount, same_fs, src_fs, dst_fs, hard, reflink, sym,
                        dst_fs in NETWORK_FS, free, notes)


# ---------------------------------------------------------------------------
# Low-level primitives
# ---------------------------------------------------------------------------

_libc = None


def _renameat2_noreplace(src: str, dst: str) -> None:
    """Atomic rename that fails with EEXIST if ``dst`` exists."""
    global _libc
    if _libc is None:
        _libc = ctypes.CDLL(ctypes.util.find_library("c") or "libc.so.6", use_errno=True)
    fn = getattr(_libc, "renameat2", None)
    if fn is not None:
        r = fn(AT_FDCWD, os.fsencode(src), AT_FDCWD, os.fsencode(dst), RENAME_NOREPLACE)
        if r == 0:
            return
        e = ctypes.get_errno()
        if e not in (errno.EINVAL, errno.ENOSYS, errno.ENOTSUP):
            raise OSError(e, os.strerror(e), dst)
    # Filesystem doesn't support NOREPLACE: link() also refuses to overwrite.
    try:
        os.link(src, dst)
    except OSError as e:
        if e.errno == errno.EEXIST:
            raise
        # no hardlinks either (e.g. vfat): narrow-race check + rename
        if os.path.lexists(dst):
            raise FileExistsError(errno.EEXIST, "destination exists", dst)
        os.rename(src, dst)
        return
    os.unlink(src)


def place_noreplace(tmp: str, dst: str) -> None:
    _renameat2_noreplace(tmp, dst)


def fsync_dir(path: str) -> None:
    try:
        fd = os.open(path, os.O_DIRECTORY)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)


def hash_file(path: str, algo: str = "blake2b", cancel: Callable[[], bool] | None = None) -> str:
    h = hashlib.new(algo)
    with open(path, "rb") as fh:
        while chunk := fh.read(CHUNK):
            h.update(chunk)
            if cancel and cancel():
                raise FsOpError("cancelled")
    return h.hexdigest()


def quick_fingerprint(path: str, size: int | None = None) -> str:
    """Cheap partial fingerprint: size + 3 x 64 KiB samples (head/middle/tail)."""
    size = os.path.getsize(path) if size is None else size
    h = hashlib.blake2b(digest_size=16)
    h.update(str(size).encode())
    with open(path, "rb") as fh:
        for off in (0, max(0, size // 2 - 32768), max(0, size - 65536)):
            fh.seek(off)
            h.update(fh.read(65536))
    return h.hexdigest()


def copy_file(src: str, tmp: str, *, want_hash: bool, cancel: Callable[[], bool] | None = None,
              progress: Callable[[int], None] | None = None) -> str | None:
    """Copy ``src`` into a new file ``tmp`` (O_EXCL). Returns content hash if requested."""
    h = hashlib.blake2b() if want_hash else None
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)
    try:
        with open(src, "rb") as s, os.fdopen(fd, "wb", closefd=True) as d:
            used_fast = False
            if h is None:
                try:  # kernel-side copy (may itself reflink on btrfs/xfs)
                    size = os.fstat(s.fileno()).st_size
                    off = 0
                    while off < size:
                        n = os.copy_file_range(s.fileno(), d.fileno(), min(CHUNK * 8, size - off))
                        if n == 0:
                            break
                        off += n
                        if progress:
                            progress(n)
                        if cancel and cancel():
                            raise FsOpError("cancelled")
                    used_fast = off == size
                    if not used_fast:
                        s.seek(off)
                        d.seek(off)
                except (OSError, AttributeError):
                    s.seek(0)
                    d.seek(0)
                    d.truncate(0)
            if not used_fast:
                while chunk := s.read(CHUNK):
                    d.write(chunk)
                    if h:
                        h.update(chunk)
                    if progress:
                        progress(len(chunk))
                    if cancel and cancel():
                        raise FsOpError("cancelled")
            d.flush()
            os.fsync(d.fileno())
        shutil.copystat(src, tmp, follow_symlinks=False)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    return h.hexdigest() if h else None


def reflink_file(src: str, tmp: str) -> None:
    with open(src, "rb") as s:
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)
        try:
            fcntl.ioctl(fd, FICLONE, s.fileno())
            os.fsync(fd)
        except BaseException:
            os.close(fd)
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise
        os.close(fd)
    shutil.copystat(src, tmp, follow_symlinks=False)


def open_by_processes(path: str) -> list[int]:
    """PIDs (of this user) that have ``path`` open. Best effort."""
    target = os.path.realpath(path)
    pids = []
    for pid in os.listdir("/proc"):
        if not pid.isdigit():
            continue
        fd_dir = f"/proc/{pid}/fd"
        try:
            for fd in os.listdir(fd_dir):
                try:
                    if os.readlink(f"{fd_dir}/{fd}") == target:
                        pids.append(int(pid))
                        break
                except OSError:
                    continue
        except OSError:
            continue
    return pids


def safe_join(root: str, *parts: str) -> str:
    """Join and guarantee the result stays inside ``root``."""
    root_n = os.path.normpath(os.path.abspath(root))
    p = os.path.normpath(os.path.join(root_n, *parts))
    if os.path.commonpath([root_n, p]) != root_n:
        raise UnsafeOperation(f"path escapes destination root: {p}")
    return p


# ---------------------------------------------------------------------------
# Journaled executor
# ---------------------------------------------------------------------------

@dataclass
class FileOp:
    op: str              # hardlink reflink copy symlink move
    source: str
    dest: str
    expect_size: int | None = None
    expect_mtime_ns: int | None = None
    expect_inode: int | None = None
    plan_id: int | None = None
    plan_item_id: int | None = None


class Journal:
    def __init__(self, db: Database):
        self.db = db

    def intent(self, op: str, source: str | None, dest: str, *, batch: str, plan_id=None,
               plan_item_id=None, src_st: os.stat_result | None = None, tmp: str | None = None) -> int:
        return self.db.execute(
            "INSERT INTO op_journal(plan_id, plan_item_id, batch, op, source, dest, tmp_path, src_dev,"
            " src_inode, src_size, src_mtime_ns, state, started_at) VALUES (?,?,?,?,?,?,?,?,?,?,?, 'intent', ?)",
            (plan_id, plan_item_id, batch, op, source, dest, tmp,
             src_st.st_dev if src_st else None, src_st.st_ino if src_st else None,
             src_st.st_size if src_st else None, src_st.st_mtime_ns if src_st else None, time.time())
        ).lastrowid

    def commit(self, jid: int, dest: str, hash_: str | None = None) -> None:
        st = os.lstat(dest)
        self.db.execute(
            "UPDATE op_journal SET state='committed', dst_dev=?, dst_inode=?, dst_size=?, dst_mtime_ns=?,"
            " hash=coalesce(?, hash), finished_at=? WHERE id=?",
            (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, hash_, time.time(), jid))

    def fail(self, jid: int, error: str, state: str = "failed") -> None:
        self.db.execute("UPDATE op_journal SET state=?, error=?, finished_at=? WHERE id=?",
                        (state, error[:2000], time.time(), jid))


class Executor:
    """Executes individual file operations with journaling and verification."""

    def __init__(self, db: Database, *, dest_root: str, verify_hash: bool = False,
                 cancel: Callable[[], bool] | None = None,
                 progress: Callable[[int], None] | None = None):
        self.db = db
        self.journal = Journal(db)
        self.dest_root = os.path.normpath(os.path.abspath(dest_root))
        self.verify_hash = verify_hash
        self.cancel = cancel
        self.progress = progress
        self.batch = uuid.uuid4().hex

    # -- helpers -------------------------------------------------------------
    def _ensure_dir(self, d: str, plan_id=None) -> None:
        d = safe_join(self.dest_root, os.path.relpath(d, self.dest_root))
        missing = []
        p = d
        while not os.path.isdir(p):
            if os.path.lexists(p):
                raise UnsafeOperation(f"{p} exists and is not a directory")
            missing.append(p)
            p = os.path.dirname(p)
            if os.path.normpath(p) == os.path.dirname(self.dest_root):
                break
        for m in reversed(missing):
            jid = self.journal.intent("mkdir", None, m, batch=self.batch, plan_id=plan_id)
            try:
                os.mkdir(m, 0o755)
            except FileExistsError:
                self.journal.fail(jid, "already existed", state="abandoned")
                continue
            except OSError as e:
                self.journal.fail(jid, str(e))
                raise
            self.journal.commit(jid, m)

    def _validate_source(self, f: FileOp) -> os.stat_result:
        try:
            st = os.lstat(f.source)
        except FileNotFoundError:
            raise FsOpError(f"source vanished: {f.source}")
        if not stat.S_ISREG(st.st_mode):
            raise UnsafeOperation(f"source is not a regular file: {f.source}")
        if f.expect_size is not None and st.st_size != f.expect_size:
            raise UnsafeOperation(f"source size changed since planning ({f.expect_size} -> {st.st_size})")
        if f.expect_mtime_ns is not None and st.st_mtime_ns != f.expect_mtime_ns:
            raise UnsafeOperation("source modified since planning")
        if f.expect_inode is not None and st.st_ino != f.expect_inode:
            raise UnsafeOperation("source replaced since planning (inode differs)")
        return st

    # -- main entry ---------------------------------------------------------
    def run(self, f: FileOp) -> int:
        """Execute one op. Returns journal id. Raises on failure (journaled)."""
        dest = safe_join(self.dest_root, os.path.relpath(f.dest, self.dest_root))
        if os.path.lexists(dest):
            raise FileExistsError(errno.EEXIST, "destination exists (never overwritten)", dest)
        st = self._validate_source(f)
        self._ensure_dir(os.path.dirname(dest), f.plan_id)
        tmp = None
        if f.op in ("copy", "reflink") or (f.op == "move" and not self._same_mount(f.source, dest)):
            tmp = os.path.join(os.path.dirname(dest), f"{TMP_PREFIX}{uuid.uuid4().hex}")
        jid = self.journal.intent(f.op, f.source, dest, batch=self.batch, plan_id=f.plan_id,
                                  plan_item_id=f.plan_item_id, src_st=st, tmp=tmp)
        try:
            h = self._do(f.op, f.source, dest, st, tmp)
        except BaseException as e:
            if tmp and os.path.lexists(tmp):
                try:
                    os.unlink(tmp)
                except OSError:
                    pass
            self.journal.fail(jid, f"{type(e).__name__}: {e}")
            raise
        self.journal.commit(jid, dest, h)
        return jid

    def _same_mount(self, a: str, b: str) -> bool:
        ma, mb = mount_for(a), mount_for(_existing_ancestor(b))
        return bool(ma and mb and ma.mount_id == mb.mount_id) and \
            os.stat(a).st_dev == os.stat(_existing_ancestor(b)).st_dev

    def _do(self, op: str, src: str, dest: str, st: os.stat_result, tmp: str | None) -> str | None:
        d = os.path.dirname(dest)
        if op == "hardlink":
            os.link(src, dest, follow_symlinks=False)
            dst_st = os.lstat(dest)
            if dst_st.st_ino != st.st_ino or dst_st.st_dev != st.st_dev:
                raise FsOpError("hardlink verification failed (inode mismatch)")
            fsync_dir(d)
            if self.progress:
                self.progress(st.st_size)
            return None
        if op == "symlink":
            os.symlink(src, dest)
            if os.readlink(dest) != src:
                raise FsOpError("symlink verification failed")
            fsync_dir(d)
            return None
        if op == "reflink":
            reflink_file(src, tmp)
            self._verify_copy(src, tmp, st, None)
            place_noreplace(tmp, dest)
            fsync_dir(d)
            if self.progress:
                self.progress(st.st_size)
            return None
        if op == "copy":
            h = copy_file(src, tmp, want_hash=self.verify_hash, cancel=self.cancel, progress=self.progress)
            self._verify_copy(src, tmp, st, h)
            place_noreplace(tmp, dest)
            fsync_dir(d)
            return h
        if op == "move":
            if tmp is None:  # same mount: atomic rename, no data copied
                pids = open_by_processes(src)
                if pids:
                    raise UnsafeOperation(f"file is open by processes {pids}")
                _renameat2_noreplace(src, dest)
                fsync_dir(d)
                fsync_dir(os.path.dirname(src))
                return None
            pids = open_by_processes(src)
            if pids:
                raise UnsafeOperation(f"file is open by processes {pids}")
            h = copy_file(src, tmp, want_hash=True, cancel=self.cancel, progress=self.progress)
            self._verify_copy(src, tmp, st, h)
            place_noreplace(tmp, dest)
            fsync_dir(d)
            # Only now, with a verified copy in place, remove the original.
            st2 = os.lstat(src)
            if (st2.st_size, st2.st_mtime_ns, st2.st_ino) != (st.st_size, st.st_mtime_ns, st.st_ino):
                raise UnsafeOperation("source changed during move; original kept, copy kept")
            os.unlink(src)
            fsync_dir(os.path.dirname(src))
            return h
        raise FsOpError(f"unknown operation {op}")

    def _verify_copy(self, src: str, tmp: str, st: os.stat_result, h: str | None) -> None:
        tst = os.stat(tmp)
        if tst.st_size != st.st_size:
            raise FsOpError(f"copy size mismatch ({tst.st_size} != {st.st_size})")
        if h is not None:
            if hash_file(tmp, cancel=self.cancel) != h:
                raise FsOpError("copy hash verification failed")
            # source must still match what we read
            if hash_file(src, cancel=self.cancel) != h:
                raise FsOpError("source changed while copying")


# ---------------------------------------------------------------------------
# Recovery and rollback
# ---------------------------------------------------------------------------

@dataclass
class RollbackResult:
    rolled_back: int = 0
    failed: int = 0
    skipped: int = 0
    messages: list[str] | None = None


def recover_interrupted(db: Database) -> list[str]:
    """Resolve journal rows left in ``intent`` by a crash. Never deletes user data:
    only our own temp files are removed."""
    msgs = []
    for r in db.query("SELECT * FROM op_journal WHERE state='intent' ORDER BY id"):
        jid, op, src, dest, tmp = r["id"], r["op"], r["source"], r["dest"], r["tmp_path"]
        if tmp and os.path.lexists(tmp) and os.path.basename(tmp).startswith(TMP_PREFIX):
            try:
                os.unlink(tmp)
                msgs.append(f"removed incomplete temp file {tmp}")
            except OSError as e:
                msgs.append(f"could not remove temp file {tmp}: {e}")
        if op == "mkdir":
            if os.path.isdir(dest):
                Journal(db).commit(jid, dest)
            else:
                Journal(db).fail(jid, "interrupted before mkdir", "abandoned")
            continue
        if os.path.lexists(dest):
            try:
                dst = os.lstat(dest)
            except OSError:
                dst = None
            ok = False
            if dst is not None:
                if op == "hardlink":
                    ok = dst.st_ino == r["src_inode"] and dst.st_dev == r["src_dev"]
                elif op == "symlink":
                    ok = os.path.islink(dest) and os.readlink(dest) == src
                elif op in ("copy", "reflink"):
                    ok = dst.st_size == r["src_size"]
                elif op == "move":
                    ok = dst.st_size == r["src_size"]
            if ok:
                Journal(db).commit(jid, dest)
                note = ""
                if op == "move" and src and os.path.lexists(src):
                    note = " (original still present at source; nothing deleted)"
                msgs.append(f"op {jid} {op} -> {dest} completed before crash{note}")
            else:
                Journal(db).fail(jid, "interrupted; destination exists but could not be verified "
                                      "(left untouched for manual review)", "abandoned")
                msgs.append(f"op {jid}: destination {dest} unverified after crash; left as-is")
        else:
            Journal(db).fail(jid, "interrupted before completion; nothing placed", "abandoned")
            msgs.append(f"op {jid} {op} interrupted before completion; source untouched")
    return msgs


def rollback(db: Database, *, plan_id: int | None = None, batch: str | None = None,
             journal_ids: list[int] | None = None, dry_run: bool = False) -> RollbackResult:
    """Undo committed operations in reverse order, verifying each first."""
    where, params = ["state='committed'"], []
    if plan_id is not None:
        where.append("plan_id=?")
        params.append(plan_id)
    if batch is not None:
        where.append("batch=?")
        params.append(batch)
    if journal_ids:
        where.append(f"id IN ({','.join('?' * len(journal_ids))})")
        params.extend(journal_ids)
    rows = db.query(f"SELECT * FROM op_journal WHERE {' AND '.join(where)} ORDER BY id DESC", params)
    res = RollbackResult(messages=[])
    if not dry_run:
        _log.info("rollback started (plan=%s batch=%s): %d committed operations", plan_id, batch, len(rows))
    j = Journal(db)
    for r in rows:
        try:
            msg = _rollback_one(r, dry_run)
            res.rolled_back += 1
            res.messages.append(msg)
            if not dry_run:
                _log.info("rollback: %s", msg)
            if not dry_run:
                db.execute("UPDATE op_journal SET state='rolled_back', finished_at=? WHERE id=?",
                           (time.time(), r["id"]))
        except UnsafeOperation as e:
            res.failed += 1
            res.messages.append(f"UNSAFE, skipped op {r['id']} ({r['op']} {r['dest']}): {e}")
            if not dry_run:
                _log.warning("rollback refused for op %s (%s %s): %s", r["id"], r["op"], r["dest"], e)
            if not dry_run:
                db.execute("UPDATE op_journal SET state='rollback_failed', error=? WHERE id=?",
                           (str(e), r["id"]))
        except OSError as e:
            res.failed += 1
            res.messages.append(f"failed op {r['id']}: {e}")
            if not dry_run:
                db.execute("UPDATE op_journal SET state='rollback_failed', error=? WHERE id=?",
                           (str(e), r["id"]))
    if not dry_run:
        _prune_empty_parents(db, [r for r in rows if r["dest"]], res)
    return res


def _prune_empty_parents(db: Database, rows, res: "RollbackResult") -> None:
    """Remove folders a rolled-back plan left empty, never above the plan's
    destination root and never a folder that still contains anything."""
    roots = {r["plan_id"]: db.scalar("SELECT destination FROM plans WHERE id=?", (r["plan_id"],))
             for r in rows if r["plan_id"] is not None}
    for r in rows:
        root = roots.get(r["plan_id"])
        if not root:
            continue
        d = os.path.dirname(r["dest"])
        while d != root and path_is_within(d, root):
            try:
                os.rmdir(d)              # fails (and stops) unless the directory is empty
            except OSError:
                break
            res.messages.append(f"removed empty folder {d}")
            d = os.path.dirname(d)


def _rollback_one(r, dry_run: bool) -> str:
    op, src, dest = r["op"], r["source"], r["dest"]
    if op == "mkdir":
        if not os.path.isdir(dest):
            return f"directory already gone: {dest}"
        with os.scandir(dest) as it:
            if next(it, None) is not None:
                raise UnsafeOperation("directory not empty; left in place")
        if not dry_run:
            os.rmdir(dest)
        return f"removed empty directory {dest}"
    try:
        dst = os.lstat(dest)
    except FileNotFoundError:
        if op == "move":
            raise UnsafeOperation("moved file no longer at destination; cannot move back")
        return f"already absent: {dest}"
    unchanged = (dst.st_ino == r["dst_inode"] and dst.st_size == r["dst_size"]
                 and dst.st_mtime_ns == r["dst_mtime_ns"])
    if op == "hardlink":
        if dst.st_ino != r["src_inode"]:
            raise UnsafeOperation("destination is no longer the same file")
        try:
            sst = os.lstat(src)
        except FileNotFoundError:
            raise UnsafeOperation("original torrent file is gone; library link is now the only copy")
        if sst.st_ino != dst.st_ino:
            raise UnsafeOperation("original path now holds a different file; library link is the only copy")
        if not dry_run:
            os.unlink(dest)
        return f"removed hardlink {dest}"
    if op == "symlink":
        if not (stat.S_ISLNK(dst.st_mode) and os.readlink(dest) == src):
            raise UnsafeOperation("symlink changed")
        if not dry_run:
            os.unlink(dest)
        return f"removed symlink {dest}"
    if op in ("copy", "reflink"):
        if not unchanged:
            raise UnsafeOperation("copied file was modified after the operation")
        if not os.path.lexists(src):
            raise UnsafeOperation("original source is gone; the copy is now the only one")
        if not dry_run:
            os.unlink(dest)
        return f"removed copy {dest}"
    if op == "move":
        if not unchanged:
            raise UnsafeOperation("moved file was modified after the operation")
        if os.path.lexists(src):
            raise UnsafeOperation("original location is occupied")
        if not dry_run:
            os.makedirs(os.path.dirname(src), exist_ok=True)
            if os.stat(dest).st_dev == os.stat(os.path.dirname(src)).st_dev:
                _renameat2_noreplace(dest, src)
            else:
                tmp = os.path.join(os.path.dirname(src), f"{TMP_PREFIX}{uuid.uuid4().hex}")
                h = copy_file(dest, tmp, want_hash=True)
                if hash_file(tmp) != h or os.path.getsize(tmp) != dst.st_size:
                    os.unlink(tmp)
                    raise FsOpError("verification failed moving back")
                place_noreplace(tmp, src)
                os.unlink(dest)
        return f"moved back {dest} -> {src}"
    raise UnsafeOperation(f"no rollback for op {op}")


def cleanup_stale_tmp(dest_root: str) -> list[str]:
    """Remove our own leftover temp files (name-prefixed) under ``dest_root``."""
    removed = []
    for dirpath, _dirs, files in os.walk(dest_root):
        for f in files:
            if f.startswith(TMP_PREFIX):
                p = os.path.join(dirpath, f)
                try:
                    os.unlink(p)
                    removed.append(p)
                except OSError:
                    pass
    return removed


def path_is_within(path: str, root: str) -> bool:
    p, r = os.path.normpath(os.path.abspath(path)), os.path.normpath(os.path.abspath(root))
    return p == r or p.startswith(r.rstrip("/") + "/")


__all__ = ["Capabilities", "detect_capabilities", "Executor", "FileOp", "FsOpError", "UnsafeOperation",
           "recover_interrupted", "rollback", "safe_join", "hash_file", "quick_fingerprint",
           "path_is_within", "read_mounts", "mount_for", "Path"]
