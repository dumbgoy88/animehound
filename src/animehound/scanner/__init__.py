"""Read-only library scanner.

Guarantees
----------
* Never writes, renames or deletes anything on disk: only ``os.scandir`` and
  ``lstat``/``stat`` calls. (Verified by tests that snapshot trees.)
* Symlinks are not followed by default; directory (dev, inode) pairs are
  tracked so loops terminate even when following is enabled.
* Mount boundaries are not crossed by default.
* An unavailable root (unmounted drive, dead network share) marks its
  releases ``unavailable`` -- never ``missing`` and never deleted.
* Unchanged releases (same member paths/sizes/mtimes) are skipped.
* Paths inside a destination library root are never treated as source
  material, and nested roots are scanned only once.
"""

from __future__ import annotations

import hashlib
import os
import stat
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Iterator

import logging

from ..catalog.match import TitleMatcher
from ..classify import ReleaseFacts, Rule, apply_rules, classify
from ..config import Settings
from ..db import Database, jdump, jload
from ..parsing import file_kind, is_partial, parse_path

SKIP_NAMES = {"lost+found", ".Trash", ".Trash-1000", "$RECYCLE.BIN", "System Volume Information",
              ".snapshots", "@eaDir", ".stfolder", ".sync"}
CONTAINER_NAMES = {"anime", "tv", "movies", "series", "shows", "downloads", "completed", "complete",
                   "torrents", "incoming", "seeding", "media", "videos", "video"}
MAX_DEPTH = 12
# Bump when parsing/matching/classification logic changes: the next scan then re-checks
# every release (automatic verdicts only -- user corrections are never touched).
CLASSIFIER_VERSION = 5
log = logging.getLogger("animehound.scanner")


class ScanCancelled(Exception):
    pass


@dataclass
class FileEntry:
    path: str
    rel: str
    size: int
    mtime_ns: int
    dev: int
    inode: int
    nlink: int
    kind: str
    partial: bool


@dataclass
class ReleaseEntry:
    path: str
    name: str
    is_dir: bool
    files: list[FileEntry] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)

    def signature(self) -> str:
        h = hashlib.blake2b(digest_size=16)
        for f in sorted(self.files, key=lambda f: f.path):
            h.update(f"{f.path}\0{f.size}\0{f.mtime_ns}\n".encode("utf-8", "surrogateescape"))
        return h.hexdigest()


@dataclass
class ScanStats:
    releases_seen: int = 0
    releases_new: int = 0
    releases_changed: int = 0
    releases_unchanged: int = 0
    releases_missing: int = 0
    files_seen: int = 0
    roots_unavailable: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    by_class: dict[str, int] = field(default_factory=dict)
    new_names: list[str] = field(default_factory=list)   # first few new releases, for notifications


ProgressFn = Callable[[int, int, str], None]
YOUNG_RELEASE_HOURS = 6   # quick scans keep re-checking releases this new (downloads may still be running)


def root_available(path: str, expected_dev: int | None = None) -> tuple[bool, str]:
    """Is the root present and (if it was a mount) still the same mount?"""
    try:
        st = os.stat(path)
    except FileNotFoundError:
        return False, "path does not exist (drive disconnected?)"
    except PermissionError:
        return False, "permission denied"
    except OSError as e:
        return False, f"{e.strerror or e}"
    if not stat.S_ISDIR(st.st_mode):
        return False, "not a directory"
    if not os.access(path, os.R_OK | os.X_OK):
        return False, "not readable"
    if expected_dev is not None and st.st_dev != expected_dev:
        # A different device now sits here. If the directory is empty this is
        # almost certainly an unmounted mount point.
        try:
            with os.scandir(path) as it:
                empty = next(it, None) is None
        except OSError:
            empty = True
        if empty:
            return False, "mount point is empty (drive not mounted?)"
    return True, "ok"


def _utf8_name(name: str) -> bool:
    try:
        name.encode("utf-8")
    except UnicodeEncodeError:   # undecodable bytes surface as lone surrogates
        return False
    return True


def mount_point_of(path: str) -> str:
    p = os.path.realpath(path)
    while not os.path.ismount(p):
        parent = os.path.dirname(p)
        if parent == p:
            break
        p = parent
    return p


class Walker:
    def __init__(self, root: str, *, follow_symlinks: bool = False, cross_mounts: bool = False,
                 exclude_prefixes: list[str] | None = None, cancel: threading.Event | None = None,
                 release_depth: int = 1, containers: bool = True):
        self.root = root.rstrip("/") or "/"
        self.follow = follow_symlinks
        self.cross = cross_mounts
        self.exclude = [p.rstrip("/") for p in (exclude_prefixes or [])]
        self.cancel = cancel
        self.release_depth = max(1, release_depth)
        self.containers = containers
        self.root_dev = os.stat(self.root).st_dev
        self.errors: list[str] = []

    def _excluded(self, path: str) -> bool:
        return any(path == e or path.startswith(e + "/") for e in self.exclude)

    def _check_cancel(self) -> None:
        if self.cancel is not None and self.cancel.is_set():
            raise ScanCancelled()

    def top_level(self) -> Iterator[os.DirEntry]:
        yield from self._entries(self.root, top=True)

    def _entries(self, path: str, top: bool = False) -> Iterator[os.DirEntry]:
        try:
            with os.scandir(path) as it:
                entries = sorted(it, key=lambda e: e.name)
        except OSError as e:
            self.errors.append(f"{path}: {e.strerror or e}")
            return
        for e in entries:
            if e.name.startswith(".") or e.name in SKIP_NAMES:
                continue
            if not _utf8_name(e.name):
                # e.g. Shift-JIS names from old torrents: can't be stored or matched as text;
                # skip just this entry (it used to abort the whole scan) and say so
                shown = os.fsencode(e.path).decode("utf-8", "backslashreplace")
                self.errors.append(f"{shown}: name is not valid UTF-8 (skipped; rename it to include it)")
                continue
            if self._excluded(e.path):
                continue
            yield e

    def releases(self) -> Iterator[ReleaseEntry]:
        for e in self.top_level():
            self._check_cancel()
            yield from self._release_or_container(e, depth=0)

    def _is_dir(self, e: os.DirEntry) -> bool:
        try:
            return e.is_dir(follow_symlinks=self.follow)
        except OSError:
            return False

    def _release_or_container(self, e: os.DirEntry, depth: int) -> Iterator[ReleaseEntry]:
        if self._is_dir(e):
            if depth < self.release_depth - 1 or (
                    self.containers and e.name.lower() in CONTAINER_NAMES and depth < 2):
                for sub in self._entries(e.path):
                    self._check_cancel()
                    yield from self._release_or_container(sub, depth + 1)
                return
            rel = ReleaseEntry(e.path, e.name, True)
            self._collect(e.path, rel, set(), 0)
            yield rel
        else:
            fe = self._file_entry(e, e.name)
            if fe is not None:
                rel = ReleaseEntry(e.path, e.name, False, [fe])
                yield rel

    def _file_entry(self, e: os.DirEntry, rel: str) -> FileEntry | None:
        try:
            if e.is_symlink() and not self.follow:
                return None
            st = e.stat(follow_symlinks=self.follow)
        except OSError as err:  # broken symlink, permission, vanished
            self.errors.append(f"{e.path}: {err.strerror or err}")
            return None
        if not stat.S_ISREG(st.st_mode):
            return None
        return FileEntry(e.path, rel, st.st_size, st.st_mtime_ns, st.st_dev, st.st_ino, st.st_nlink,
                         file_kind(e.name), is_partial(e.name))

    def _collect(self, path: str, rel: ReleaseEntry, seen: set, depth: int) -> None:
        if depth > MAX_DEPTH:
            rel.errors.append(f"max depth reached at {path}")
            return
        try:
            st = os.stat(path) if self.follow else os.lstat(path)
        except OSError as err:
            rel.errors.append(f"{path}: {err.strerror or err}")
            return
        key = (st.st_dev, st.st_ino)
        if key in seen:
            return  # symlink loop
        seen.add(key)
        if not self.cross and st.st_dev != self.root_dev:
            rel.errors.append(f"skipped mount point {path}")
            return
        for e in self._entries(path):
            self._check_cancel()
            if self._is_dir(e):
                self._collect(e.path, rel, seen, depth + 1)
            else:
                fe = self._file_entry(e, os.path.relpath(e.path, rel.path))
                if fe is not None:
                    rel.files.append(fe)


# ---------------------------------------------------------------------------


def release_facts(rel: ReleaseEntry, root_path: str):
    """Parse a release and compute composition facts."""
    rel_name = os.path.relpath(rel.path, root_path)
    videos = [f for f in rel.files if f.kind == "video"]
    if rel.is_dir:
        pr = parse_path(rel_name, is_dir=True)
        # If the directory name is weak (no title), borrow from first video.
        if not pr.title and videos:
            pr = parse_path(os.path.join(rel_name, videos[0].rel))
        elif videos and pr.year is None:
            vp = parse_path(os.path.join(rel_name, videos[0].rel))
            pr.year = vp.year
            for c in vp.title_candidates:
                if c not in pr.title_candidates:
                    pr.title_candidates.append(c)
        # episode range from member files
        eps = [parse_path(f.rel).episode for f in videos[:400]]
        eps = [e for e in eps if e is not None]
        if len(videos) > 1:
            pr.is_batch = True
            if eps:
                pr.episode, pr.episode_end = min(eps), max(eps)
        if any(parse_path(f.rel).format_hint == "MOVIE" for f in videos[:3]) and len(videos) <= 2:
            pr.format_hint = pr.format_hint or "MOVIE"
    else:
        pr = parse_path(rel_name)
    kinds: dict[str, int] = {}
    for f in rel.files:
        kinds[f.kind] = kinds.get(f.kind, 0) + 1
    facts = ReleaseFacts(
        path=rel.path, name=rel.name, parsed=pr, video_count=kinds.get("video", 0),
        audio_count=kinds.get("audio", 0), software_count=kinds.get("software", 0),
        document_count=kinds.get("document", 0), image_count=kinds.get("image", 0),
        archive_count=kinds.get("archive", 0), total_files=len(rel.files),
        partial_count=sum(1 for f in rel.files if f.partial))
    return facts


class Scanner:
    def __init__(self, db: Database, settings: Settings):
        self.db = db
        self.settings = settings
        self.matcher = TitleMatcher(db)

    # -- roots ------------------------------------------------------------
    def add_root(self, path: str, kind: str = "torrent", *, follow_symlinks: bool = False,
                 cross_mounts: bool = False) -> int:
        p = os.path.abspath(os.path.expanduser(path)).rstrip("/") or "/"
        ok, why = root_available(p)
        if not ok:
            raise ValueError(f"cannot add root {p}: {why}")
        st = os.stat(p)
        self.db.execute(
            "INSERT INTO library_roots(path, kind, follow_symlinks, cross_mounts, device_id, mount_point,"
            " last_available) VALUES (?,?,?,?,?,?,?) ON CONFLICT(path) DO UPDATE SET kind=excluded.kind,"
            " enabled=1", (p, kind, int(follow_symlinks), int(cross_mounts), st.st_dev,
                           mount_point_of(p), time.time()))
        return self.db.scalar("SELECT id FROM library_roots WHERE path=?", (p,))

    def remove_root(self, root_id: int) -> None:
        """Forget a root (database only; nothing on disk is touched)."""
        self.db.execute("DELETE FROM library_roots WHERE id=?", (root_id,))

    def roots(self) -> list[dict]:
        return [dict(r) for r in self.db.query("SELECT * FROM library_roots ORDER BY id")]

    # -- scanning ---------------------------------------------------------
    def scan(self, root_ids: list[int] | None = None, *, cancel: threading.Event | None = None,
             progress: ProgressFn | None = None, force: bool = False,
             resume_scan_id: int | None = None) -> tuple[int, ScanStats]:
        roots = [r for r in self.roots() if r["enabled"] and (root_ids is None or r["id"] in root_ids)]
        done_roots: list[int] = []
        if resume_scan_id:
            row = self.db.one("SELECT * FROM scans WHERE id=?", (resume_scan_id,))
            done_roots = (jload(row["resume_state"], {}) or {}).get("done_roots", []) if row else []
            scan_id = resume_scan_id
            self.db.execute("UPDATE scans SET status='running' WHERE id=?", (scan_id,))
        else:
            scan_id = self.db.execute(
                "INSERT INTO scans(started_at, status, root_ids) VALUES (?, 'running', ?)",
                (time.time(), jdump([r["id"] for r in roots]))).lastrowid
        stats = ScanStats()
        upgrade = (self.db.kv_get("classifier.version") or 0) < CLASSIFIER_VERSION
        if upgrade:
            force = True
            log.info("classifier updated: re-checking all releases (your corrections are kept)")
        all_roots = self.roots()
        library_paths = [r["path"] for r in all_roots if r["kind"] == "library"]
        status = "completed"
        log.info("scan #%d started: %d root(s)%s", scan_id, len(roots), " (forced re-classification)" if force else "")
        t0 = time.time()
        try:
            for root in roots:
                if root["id"] in done_roots:
                    continue
                self._scan_root(root, all_roots, library_paths, scan_id, stats, cancel, progress, force)
                done_roots.append(root["id"])
                self.db.execute("UPDATE scans SET resume_state=? WHERE id=?",
                                (jdump({"done_roots": done_roots}), scan_id))
            if upgrade and root_ids is None:
                self.db.kv_set("classifier.version", CLASSIFIER_VERSION)
        except ScanCancelled:
            status = "cancelled"
        except BaseException as e:
            status = "failed"
            stats.errors.append(repr(e))
            raise
        finally:
            log.info("scan #%d %s in %.1fs: %d releases (%d new, %d changed, %d unchanged, %d gone), %d files; %s",
                     scan_id, status, time.time() - t0, stats.releases_seen, stats.releases_new,
                     stats.releases_changed, stats.releases_unchanged, stats.releases_missing, stats.files_seen,
                     ", ".join(f"{k}={v}" for k, v in sorted(stats.by_class.items())))
            self.db.execute("UPDATE scans SET finished_at=?, status=?, stats=? WHERE id=?",
                            (time.time(), status, jdump(stats.__dict__), scan_id))
        return scan_id, stats

    @staticmethod
    def _walker(root: dict, all_roots: list[dict], library_paths: list[str], cancel) -> Walker:
        path = root["path"]
        # never treat nested roots or destination libraries as part of this root
        exclude = [r["path"] for r in all_roots
                   if r["id"] != root["id"] and r["path"].startswith(path.rstrip("/") + "/")]
        if root["kind"] != "library":
            exclude += [lp for lp in library_paths if lp.startswith(path.rstrip("/") + "/")]
        return Walker(path, follow_symlinks=bool(root["follow_symlinks"]),
                      cross_mounts=bool(root["cross_mounts"]), exclude_prefixes=exclude, cancel=cancel,
                      release_depth=root["release_depth"] if root["kind"] == "library" else 1,
                      containers=root["kind"] != "library")

    def quick_scan(self, since: float | None = None, *, cancel: threading.Event | None = None) -> ScanStats:
        """Cheap check for new downloads: list only the top level of each root and
        scan just the entries that are new, were modified after ``since`` (default:
        the last completed scan) or still held an unfinished download. Read-only like
        every scan; never marks anything missing (that needs a full scan)."""
        stats = ScanStats()
        if since is None:
            since = self.db.scalar("SELECT max(finished_at) FROM scans WHERE status='completed'") or 0.0
        all_roots = self.roots()
        library_paths = [r["path"] for r in all_roots if r["kind"] == "library"]
        rules = [Rule(r["level"], r["pattern"], r["action"])
                 for r in self.db.query("SELECT level, pattern, action FROM exclusion_rules")]
        scan_id = None
        for root in all_roots:
            if not root["enabled"] or not root_available(root["path"], root["device_id"])[0]:
                continue
            known: set[str] = set()
            unfinished: set[str] = set()
            base = root["path"].rstrip("/") + "/"
            # recently added releases are re-checked too: a client writing into files it
            # already created (no .part/.!qB names) doesn't change the folder's mtime
            young = time.time() - YOUNG_RELEASE_HOURS * 3600
            for r in self.db.query("SELECT path, incomplete, first_seen FROM releases WHERE root_id=? AND "
                                   "status='present'", (root["id"],)):
                top = base + r["path"][len(base):].split("/", 1)[0]
                known.add(top)
                if r["incomplete"] or r["first_seen"] > young:
                    unfinished.add(top)
            walker = self._walker(root, all_roots, library_paths, cancel)
            todo = []
            for e in walker.top_level():
                try:
                    mtime = e.stat(follow_symlinks=bool(root["follow_symlinks"])).st_mtime
                except OSError:
                    continue
                if e.path not in known or e.path in unfinished or mtime > since:
                    todo.append(e)
            if not todo:
                continue
            if scan_id is None:
                scan_id = self.db.execute(
                    "INSERT INTO scans(started_at, status, root_ids) VALUES (?, 'running', '[]')",
                    (time.time(),)).lastrowid
            for e in todo:
                if cancel is not None and cancel.is_set():
                    break
                for rel in walker._release_or_container(e, 0):
                    self._process_release(rel, root, scan_id, stats, rules, False)
        if scan_id is not None:
            # recorded as 'quick' so it never counts as the last full scan
            self.db.execute("UPDATE scans SET finished_at=?, status='quick', stats=? WHERE id=?",
                            (time.time(), jdump(stats.__dict__), scan_id))
        if stats.releases_new or stats.releases_changed:
            log.info("quick scan: %d new, %d changed release(s)", stats.releases_new, stats.releases_changed)
        return stats

    def _scan_root(self, root: dict, all_roots: list[dict], library_paths: list[str], scan_id: int,
                   stats: ScanStats, cancel, progress, force: bool) -> None:
        path = root["path"]
        ok, why = root_available(path, root["device_id"])
        if not ok:
            stats.roots_unavailable.append(f"{path}: {why}")
            log.warning("root unavailable, entries kept and marked unavailable: %s (%s)", path, why)
            self.db.execute("UPDATE releases SET status='unavailable' WHERE root_id=? AND status='present'",
                            (root["id"],))
            self.db.execute("UPDATE files SET status='unavailable' WHERE root_id=? AND status='present'",
                            (root["id"],))
            return
        walker = self._walker(root, all_roots, library_paths, cancel)
        now = time.time()
        self.db.execute("UPDATE library_roots SET last_available=?, last_scan_id=? WHERE id=?",
                        (now, scan_id, root["id"]))
        rules = [Rule(r["level"], r["pattern"], r["action"])
                 for r in self.db.query("SELECT level, pattern, action FROM exclusion_rules")]
        seen_paths: set[str] = set()
        top = list(walker.top_level())
        total = len(top)
        log.info("scanning root %s [%s]: %d top-level entries", path, root["kind"], total)
        i = 0
        for entry in top:
            if cancel is not None and cancel.is_set():
                raise ScanCancelled()
            for rel in walker._release_or_container(entry, 0):
                seen_paths.add(rel.path)
                self._process_release(rel, root, scan_id, stats, rules, force)
            i += 1
            if progress:
                progress(i, total, entry.name)
        stats.errors.extend(walker.errors[:200])
        for e in walker.errors[:50]:
            log.warning("skipped: %s", e)
        # Mark releases no longer present (root is available, so absence is real).
        gone = [r["id"] for r in self.db.query(
            "SELECT id, path FROM releases WHERE root_id=? AND status!='missing'", (root["id"],))
            if r["path"] not in seen_paths]
        if gone:
            log.info("%d release(s) no longer present under %s (marked missing, nothing deleted)", len(gone), path)
            stats.releases_missing += len(gone)
            with self.db.tx():
                self.db.executemany("UPDATE releases SET status='missing' WHERE id=?", [(g,) for g in gone])
                self.db.executemany("UPDATE files SET status='missing' WHERE release_id=?", [(g,) for g in gone])

    def _process_release(self, rel: ReleaseEntry, root: dict, scan_id: int, stats: ScanStats,
                         rules: list[Rule], force: bool) -> None:
        stats.releases_seen += 1
        stats.files_seen += len(rel.files)
        sig = rel.signature()
        now = time.time()
        existing = self.db.one("SELECT id, content_sig, auto_class, user_class FROM releases WHERE path=?",
                               (rel.path,))
        if existing and existing["content_sig"] == sig and not force:
            stats.releases_unchanged += 1
            # unchanged: one row for the release; file rows are only touched if they
            # had been marked missing/unavailable (rewriting ~500k rows per scan was
            # most of a scan's time)
            with self.db.tx():
                self.db.execute("UPDATE releases SET status='present', last_seen=?, last_scan_id=? WHERE id=?",
                                (now, scan_id, existing["id"]))
                self.db.execute("UPDATE files SET status='present', last_seen=? WHERE release_id=? "
                                "AND status!='present'", (now, existing["id"]))
            cls = existing["user_class"] or existing["auto_class"]
            stats.by_class[cls] = stats.by_class.get(cls, 0) + 1
            return
        facts = release_facts(rel, root["path"])
        verdict = self.classify_facts(facts, rules, root)
        match = next((c for c in verdict.candidates if c["anime_id"] == verdict.anime_id), None)
        log.info("%-9s %.2f %s%s  <- %s", verdict.cls, verdict.confidence,
                 f"'{match['title']}' ({match.get('year') or '?'})" if match else f"[{verdict.category}]",
                 "" if existing is None else " (re-checked)", rel.name)
        log.debug("  reasons: %s", "; ".join(verdict.reasons))
        with self.db.tx():
            if existing:
                rid = existing["id"]
                stats.releases_changed += 1
                self.db.execute(
                    "UPDATE releases SET name=?, is_dir=?, parsed=?, video_count=?, total_size=?,"
                    " content_sig=?, auto_class=?, auto_confidence=?, auto_anime_id=?, auto_reasons=?,"
                    " candidates=?, auto_category=?, incomplete=?, status='present', last_seen=?,"
                    " last_scan_id=?, review_state=CASE WHEN user_class IS NULL AND user_anime_id IS NULL"
                    " THEN ? ELSE review_state END WHERE id=?",
                    (rel.name, int(rel.is_dir), facts.parsed.model_dump_json(), facts.video_count,
                     sum(f.size for f in rel.files), sig, verdict.cls, verdict.confidence,
                     verdict.anime_id, jdump(verdict.reasons), jdump(verdict.candidates),
                     verdict.category, int(facts.partial_count > 0), now, scan_id,
                     _review_state(verdict.cls), rid))
            else:
                stats.releases_new += 1
                if len(stats.new_names) < 20:
                    stats.new_names.append(rel.name)
                rid = self.db.execute(
                    "INSERT INTO releases(root_id, path, name, is_dir, parsed, video_count, total_size,"
                    " content_sig, auto_class, auto_confidence, auto_anime_id, auto_reasons, candidates,"
                    " auto_category, incomplete, review_state, status, first_seen, last_seen, last_scan_id)"
                    " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?, 'present', ?,?,?)",
                    (root["id"], rel.path, rel.name, int(rel.is_dir), facts.parsed.model_dump_json(),
                     facts.video_count, sum(f.size for f in rel.files), sig, verdict.cls,
                     verdict.confidence, verdict.anime_id, jdump(verdict.reasons),
                     jdump(verdict.candidates), verdict.category, int(facts.partial_count > 0),
                     _review_state(verdict.cls), now, now, scan_id)).lastrowid
            self._upsert_files(rid, root["id"], rel, now)
        cls = (existing["user_class"] if existing else None) or verdict.cls
        stats.by_class[cls] = stats.by_class.get(cls, 0) + 1

    def classify_facts(self, facts: ReleaseFacts, rules: list[Rule], root: dict | None = None):
        matches = self.matcher.match(facts.parsed) if facts.video_count else []
        meta = {}
        for m in matches[:3]:
            r = self.db.one("SELECT origin_country, franchise_id, format FROM anime WHERE id=?", (m.anime_id,))
            if r:
                meta[m.anime_id] = dict(r)
        verdict = classify(facts, matches, meta, self.settings.classification)
        top = matches[0].score if matches else 0.0
        if (facts.video_count and top < 0.9 and verdict.cls in ("anime", "probable", "uncertain")
                and facts.parsed.title):
            ev = self._external_evidence(facts.parsed.title, facts.parsed.year)
            if ev:
                verdict = classify(facts, matches, meta, self.settings.classification, extra=[ev])
        fid = meta.get(verdict.anime_id, {}).get("franchise_id") if verdict.anime_id else None
        return apply_rules(rules, verdict, facts.path, fid)

    _pm = None
    _pm_checked = False

    def _external_evidence(self, title: str, year: int | None):
        """Optional TMDB check (only with a configured key, only for weak catalog
        matches; sends the normalized title + year, never paths)."""
        if not self._pm_checked:
            self._pm_checked = True
            try:
                from ..config import load_secrets
                creds = (load_secrets().get("providers") or {}).get("tmdb") or {}
                if creds and not self.settings.providers.offline_only:
                    from ..providers.manager import ProviderManager
                    self._pm = ProviderManager(self.db, self.settings)
            except Exception:
                self._pm = None
        if self._pm is None:
            return None
        try:
            from ..providers.tmdb import tmdb_non_anime_evidence
            return tmdb_non_anime_evidence(self._pm.tmdb_lookup(title, year))
        except Exception:
            return None

    def _upsert_files(self, release_id: int, root_id: int, rel: ReleaseEntry, now: float) -> None:
        keep = set()
        for f in rel.files:
            keep.add(f.path)
            pr = parse_path(f.rel) if f.kind in ("video", "subtitle") else None
            self.db.execute(
                "INSERT INTO files(release_id, root_id, path, size, mtime_ns, dev, inode, nlink, ext, kind,"
                " parsed, episode, episode_end, season, is_partial, status, first_seen, last_seen)"
                " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?, 'present', ?, ?)"
                " ON CONFLICT(path) DO UPDATE SET release_id=excluded.release_id, size=excluded.size,"
                " mtime_ns=excluded.mtime_ns, dev=excluded.dev, inode=excluded.inode, nlink=excluded.nlink,"
                " kind=excluded.kind, parsed=excluded.parsed, episode=excluded.episode,"
                " episode_end=excluded.episode_end, season=excluded.season, is_partial=excluded.is_partial,"
                " status='present', last_seen=excluded.last_seen,"
                " quick_fp=CASE WHEN files.size=excluded.size AND files.mtime_ns=excluded.mtime_ns"
                "   THEN files.quick_fp ELSE NULL END,"
                " full_hash=CASE WHEN files.size=excluded.size AND files.mtime_ns=excluded.mtime_ns"
                "   THEN files.full_hash ELSE NULL END",
                (release_id, root_id, f.path, f.size, f.mtime_ns, f.dev, f.inode, f.nlink,
                 f.path.rsplit(".", 1)[-1].lower() if "." in f.path else None, f.kind,
                 pr.model_dump_json() if pr else None, pr.episode if pr else None,
                 pr.episode_end if pr else None, pr.season if pr else None, int(f.partial), now, now))
        old = self.db.query("SELECT id, path FROM files WHERE release_id=? AND status!='missing'", (release_id,))
        gone = [(r["id"],) for r in old if r["path"] not in keep]
        if gone:
            self.db.executemany("UPDATE files SET status='missing' WHERE id=?", gone)

    def reclassify(self, release_ids: list[int] | None = None) -> int:
        """Re-run automatic classification (e.g. after catalog/policy/rule changes)."""
        rules = [Rule(r["level"], r["pattern"], r["action"])
                 for r in self.db.query("SELECT level, pattern, action FROM exclusion_rules")]
        q = "SELECT r.*, lr.path AS root_path FROM releases r JOIN library_roots lr ON lr.id=r.root_id"
        rows = self.db.query(q) if release_ids is None else [
            r for r in self.db.query(q) if r["id"] in set(release_ids)]
        n = 0
        for r in rows:
            inside = r["path"].rstrip("/") + "/"        # relpath() on every file of a large library takes many seconds
            files = [FileEntry(f["path"], (f["path"][len(inside):] if f["path"].startswith(inside) else
                                           os.path.relpath(f["path"], r["path"])) if r["is_dir"] else
                               os.path.basename(f["path"]), f["size"], f["mtime_ns"], f["dev"] or 0,
                               f["inode"] or 0, f["nlink"] or 1, f["kind"], bool(f["is_partial"]))
                     # a release that is gone from the disk is judged by the files it had: judging it by none
                     # would call it "not anime", and it would come back as that
                     for f in self.db.query("SELECT * FROM files WHERE release_id=? AND (status!='missing' OR ?)",
                                            (r["id"], r["status"] == "missing"))]
            rel = ReleaseEntry(r["path"], r["name"], bool(r["is_dir"]), files)
            facts = release_facts(rel, r["root_path"])
            v = self.classify_facts(facts, rules)
            self.db.execute(
                "UPDATE releases SET parsed=?, auto_class=?, auto_confidence=?, auto_anime_id=?, auto_reasons=?,"
                " candidates=?, auto_category=?, review_state=CASE WHEN user_class IS NULL AND"
                " user_anime_id IS NULL THEN ? ELSE review_state END WHERE id=?",
                (facts.parsed.model_dump_json(), v.cls, v.confidence, v.anime_id, jdump(v.reasons),
                 jdump(v.candidates), v.category, _review_state(v.cls), r["id"]))
            n += 1
        return n


def _review_state(cls: str) -> str:
    return "needs_review" if cls in ("probable", "uncertain") else "pending"
