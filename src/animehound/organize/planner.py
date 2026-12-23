"""Organization planning and plan application.

A plan is a persistent list of per-file operations, generated read-only,
reviewed by the user, then applied through the journaled executor. Nothing
in this module touches the filesystem except :meth:`Organizer.apply`.
"""

from __future__ import annotations

import os
import stat
import time
from collections import defaultdict
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Callable, Literal

import logging

from pydantic import BaseModel, Field

from ..config import Settings
from ..db import Database, jdump, jload
from ..fsops import (Capabilities, Executor, FileOp, FsOpError, UnsafeOperation, detect_capabilities,
                     path_is_within, safe_join)
from ..parsing import ParsedRelease
from ..torrents.manager import Ownership, TorrentManager
from .templates import (FORMAT_DIRS, PRESETS, episode_filename, render_template, sanitize_component,
                        validate_template)

Strategy = Literal["auto", "hardlink", "reflink", "copy", "symlink", "move", "catalog", "relocate"]
_log = logging.getLogger("animehound.organize")
SAFE_OPS = {"hardlink", "reflink", "symlink", "catalog"}
FONT_EXT = {"ttf", "otf", "ttc"}
AUDIO_TRACK_EXT = {"mka", "ac3", "dts", "eac3"}


class PlanOptions(BaseModel):
    destination: str
    template: str = "title"                 # preset name or template string
    strategy: Strategy = "auto"
    rename_files: bool = False
    naming_convention: Literal["plain", "jellyfin", "plex", "kodi"] = "plain"
    include_classes: list[str] = Field(default_factory=lambda: ["anime"])
    release_ids: list[int] | None = None
    root_ids: list[int] | None = None
    release_subfolders: Literal["auto", "always", "never"] = "auto"
    include_extras: bool = True
    verify_hash: bool = False
    windows_safe: bool | None = None        # None = detect from destination filesystem
    probable_min_confidence: float | None = None   # also include 'probable' releases at/above this

    def allows(self, cls: str | None, confidence: float | None) -> bool:
        return cls in self.include_classes or (
            cls == "probable" and self.probable_min_confidence is not None
            and (confidence or 0) >= self.probable_min_confidence)


@dataclass
class PlanSummary:
    items: int = 0
    releases: int = 0
    files: int = 0
    bytes: int = 0
    extra_bytes: int = 0
    by_op: dict = field(default_factory=dict)
    conflicts: int = 0
    blocked: int = 0
    seeding_affected: int = 0
    warnings: list[str] = field(default_factory=list)
    free_bytes: int | None = None


def _template_string(t: str) -> str:
    return PRESETS.get(t, t)


def decade(year: int | None) -> str:
    return f"{year // 10 * 10}s" if year else "Unknown era"


def apply_lock_path(db: Database) -> str:
    return (db.path if db.path != ":memory:" else "/tmp/animehound-memdb") + ".apply.lock"


def apply_running(db: Database) -> bool:
    """True if some process is applying a plan right now (holds the apply flock)."""
    with apply_lock(db) as got:
        return not got


@contextmanager
def apply_lock(db: Database, wait: float = 0.0):
    """Hold the apply flock (yields True) or yield False if someone else holds it.
    Crash recovery runs under it too, so it can't mistake a plan that starts applying
    at that very moment for an interrupted one. ``wait`` retries for that many seconds."""
    import fcntl
    fh = open(apply_lock_path(db), "a")
    try:
        deadline = time.monotonic() + wait
        while True:
            try:
                fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    yield False
                    return
                time.sleep(0.1)
        yield True
    finally:
        fh.close()


def _class_sql(opts: "PlanOptions") -> tuple[str, list]:
    """SQL condition (on releases ``r``) selecting the classes a plan includes."""
    cls_sql = "coalesce(r.user_class, r.auto_class) IN (%s)" % ",".join("?" * len(opts.include_classes))
    params: list = list(opts.include_classes)
    if opts.probable_min_confidence is not None and "probable" not in opts.include_classes:
        cls_sql = f"({cls_sql} OR (r.user_class IS NULL AND r.auto_class='probable' AND r.auto_confidence>=?))"
        params.append(opts.probable_min_confidence)
    return cls_sql, params


def _same_file(a: str, b: str) -> bool:
    try:
        return os.path.samefile(a, b)
    except OSError:
        return False


def _already_in_place(db: Database, op: str, src: str, dst: str) -> str | None:
    """Why `dst` already holds this item (so an EEXIST is not a failure), or None.

    hardlink: same inode. copy/reflink: an earlier committed journal entry put
    exactly this file there and it is unchanged since, or (no journal) the two
    files are byte-for-byte identical. Never deletes or overwrites anything."""
    if op == "hardlink":
        return "already in place (same file)" if _same_file(src, dst) else None
    if op not in ("copy", "reflink"):
        return None
    try:
        s, d = os.stat(src), os.stat(dst)
    except OSError:
        return None
    if not (os.path.isfile(src) and os.path.isfile(dst)) or s.st_size != d.st_size:
        return None
    j = db.one("SELECT plan_id FROM op_journal WHERE source=? AND dest=? AND state='committed' AND op IN "
               "('copy','reflink') AND dst_inode=? AND dst_size=? AND dst_mtime_ns=? ORDER BY id DESC LIMIT 1",
               (src, dst, d.st_ino, d.st_size, d.st_mtime_ns))
    if j:
        return f"already in place (copied by plan {j['plan_id']})"
    import filecmp
    try:
        if filecmp.cmp(src, dst, shallow=False):
            return "already in place (identical file)"
    except OSError:
        pass
    return None


class Organizer:
    lock_wait = 5.0   # seconds apply waits for the lock (startup recovery holds it briefly)

    def __init__(self, db: Database, settings: Settings, torrents: TorrentManager | None = None):
        self.db = db
        self.settings = settings
        self.torrents = torrents or TorrentManager(db, settings, secrets={})
        self._caps: dict[tuple[int, str], Capabilities] = {}

    # ------------------------------------------------------------------
    def anime_values(self, anime_id: int | None, parsed: ParsedRelease | None, release_name: str) -> dict:
        v: dict = {"release_name": release_name}
        if parsed:
            v.update(season=parsed.season, episode=parsed.episode, resolution=parsed.resolution,
                     codec=parsed.video_codec, release_group=parsed.group, source=parsed.source)
        if anime_id is None:
            v.update(title=(parsed.title if parsed else None) or release_name, format="Unknown")
            return v
        a = self.db.one("SELECT * FROM anime WHERE id=?", (anime_id,))
        if a is None:
            return v
        lang = self.settings.title_language
        title = a["title"]
        if lang == "english" and a["title_english"]:
            title = a["title_english"]
        elif lang == "japanese" and a["title_japanese"]:
            title = a["title_japanese"]
        fr = self.db.one(
            "SELECT title FROM anime WHERE franchise_id=? ORDER BY (format='TV') DESC, year, id LIMIT 1",
            (a["franchise_id"],)) if a["franchise_id"] else None
        studio = self.db.scalar("SELECT s.name FROM anime_studios x JOIN studios s ON s.id=x.studio_id "
                                "WHERE x.anime_id=? AND x.role='studio' LIMIT 1", (anime_id,))
        pid = self.db.scalar("SELECT provider || '-' || provider_id FROM anime_ids WHERE anime_id=? "
                             "ORDER BY provider='anilist' DESC, provider='mal' DESC LIMIT 1", (anime_id,))
        v.update(title=title, english_title=a["title_english"] or a["title"],
                 japanese_title=a["title_japanese"] or a["title"], romanized_title=a["title"],
                 year=a["year"], decade=decade(a["year"]), franchise=fr["title"] if fr else a["title"],
                 format=FORMAT_DIRS.get(a["format"] or "UNKNOWN", "Other"), studio=studio,
                 provider_id=pid)
        return v

    def _capabilities(self, root_id: int, root_path: str, dest: str) -> Capabilities:
        key = (root_id, dest)
        if key not in self._caps:
            self._caps[key] = detect_capabilities(root_path, dest)
        return self._caps[key]

    # ------------------------------------------------------------------
    def create_plan(self, opts: PlanOptions) -> int:
        dest_root = os.path.normpath(os.path.abspath(os.path.expanduser(opts.destination)))
        template = _template_string(opts.template)
        errs = validate_template(template) if template else []
        if errs:
            raise ValueError("; ".join(errs))
        if not os.path.isdir(dest_root):
            raise ValueError(f"destination does not exist: {dest_root}")
        for r in self.db.query("SELECT path FROM library_roots WHERE kind!='library'"):
            if path_is_within(dest_root, r["path"]) and dest_root != r["path"]:
                pass  # destination inside a source root is allowed; scanner excludes it
            if path_is_within(r["path"], dest_root):
                raise ValueError(f"source root {r['path']} lies inside the destination")
        windows_safe = opts.windows_safe
        if windows_safe is None:
            from ..fsops import mount_for
            m = mount_for(dest_root)
            windows_safe = bool(m and m.fstype in {"ntfs", "ntfs3", "fuseblk", "vfat", "exfat", "cifs", "smb3"})

        cls_sql, params = _class_sql(opts)
        where = ["r.status='present'", cls_sql]
        if opts.release_ids:
            where.append("r.id IN (%s)" % ",".join("?" * len(opts.release_ids)))
            params += opts.release_ids
        if opts.root_ids:
            where.append("r.root_id IN (%s)" % ",".join("?" * len(opts.root_ids)))
            params += opts.root_ids
        where.append("lr.kind != 'library'")
        releases = self.db.query(
            "SELECT r.*, coalesce(r.user_anime_id, r.auto_anime_id) AS eff_anime_id,"
            " coalesce(r.user_class, r.auto_class) AS eff_class, lr.path AS root_path, lr.kind AS root_kind"
            f" FROM releases r JOIN library_roots lr ON lr.id=r.root_id WHERE {' AND '.join(where)}"
            " ORDER BY r.path", params)

        plan_id = self.db.execute(
            "INSERT INTO plans(created_at, status, destination, template, strategy, options) VALUES (?,?,?,?,?,?)",
            (time.time(), "draft", dest_root, template, opts.strategy, opts.model_dump_json())).lastrowid
        summary = PlanSummary()
        per_anime_releases: dict[int | None, int] = defaultdict(int)
        for r in releases:
            per_anime_releases[r["eff_anime_id"]] += 1
        planned_dests: dict[str, int] = {}
        items = []
        for r in releases:
            items.extend(self._plan_release(r, opts, dest_root, template, windows_safe,
                                            per_anime_releases, planned_dests, summary))
        with self.db.tx():
            for it in items:
                it["plan_id"] = plan_id
                cols = ",".join(it)
                self.db.execute(f"INSERT INTO plan_items({cols}) VALUES ({','.join('?' * len(it))})",
                                list(it.values()))
        # space check per destination filesystem
        free = None
        try:
            import shutil
            free = shutil.disk_usage(dest_root).free
        except OSError:
            pass
        summary.free_bytes = free
        if free is not None and summary.extra_bytes > free * 0.95:
            summary.warnings.append(
                f"insufficient space: needs {summary.extra_bytes:,} bytes, {free:,} free")
            self.db.execute("UPDATE plan_items SET conflict=coalesce(conflict,'insufficient space') "
                            "WHERE plan_id=? AND extra_bytes>0", (plan_id,))
        summary.releases = len(releases)
        _log.info("plan #%d (dry run) -> %s [%s, %s]: %d files in %d releases, ops %s, extra %d bytes, "
                 "conflicts %d, blocked %d", plan_id, dest_root, template or "preserve", opts.strategy,
                 summary.files, summary.releases, summary.by_op, summary.extra_bytes, summary.conflicts,
                 summary.blocked)
        self.db.execute("UPDATE plans SET summary=? WHERE id=?", (jdump(summary.__dict__), plan_id))
        # only a full plan replaces earlier ones (the watcher makes narrow per-release plans)
        carried = 0 if (opts.release_ids or opts.root_ids) else self._carry_over_decisions(plan_id, dest_root)
        if carried:
            _log.info("plan #%d: kept %d approve/reject decisions from earlier unapplied plans", plan_id, carried)
        return plan_id

    def _carry_over_decisions(self, plan_id: int, dest_root: str) -> int:
        """A new plan replaces earlier unapplied plans for the same destination.
        Approve/reject decisions are kept for items that are planned identically
        (same source, destination and operation, still conflict-free); the old
        plans are marked 'cancelled' so only one plan is live."""
        old = [r["id"] for r in self.db.query(
            "SELECT id FROM plans WHERE id<? AND destination=? AND status IN ('draft','approved') ORDER BY id",
            (plan_id, dest_root))]
        decided: dict[tuple, str] = {}
        # a rejection sticks: whatever you rejected in any earlier plan stays rejected
        # (select it and press a to approve it after all)
        for r in self.db.query("SELECT i.source_path, i.dest_path, i.operation FROM plan_items i "
                               "JOIN plans p ON p.id=i.plan_id WHERE p.id<? AND p.destination=? "
                               "AND i.status='rejected'", (plan_id, dest_root)):
            decided[(r["source_path"], r["dest_path"], r["operation"])] = "rejected"
        if not old and not decided:
            return 0
        for pid in old:  # newer plans override older ones
            for r in self.db.query("SELECT source_path, dest_path, operation, status FROM plan_items "
                                   "WHERE plan_id=? AND status IN ('approved','rejected')", (pid,)):
                decided[(r["source_path"], r["dest_path"], r["operation"])] = r["status"]
        n = 0
        with self.db.tx():
            for it in self.db.query("SELECT id, source_path, dest_path, operation FROM plan_items "
                                    "WHERE plan_id=? AND status='pending' AND conflict IS NULL", (plan_id,)):
                st = decided.get((it["source_path"], it["dest_path"], it["operation"]))
                if st:
                    self.db.execute("UPDATE plan_items SET status=? WHERE id=?", (st, it["id"]))
                    n += 1
            if old:
                self.db.execute(f"UPDATE plans SET status='cancelled' WHERE id IN ({','.join('?' * len(old))})",
                                old)
            if self.db.scalar("SELECT 1 FROM plan_items WHERE plan_id=? AND status='approved' LIMIT 1", (plan_id,)):
                self.db.execute("UPDATE plans SET status='approved' WHERE id=?", (plan_id,))
        return n

    def _plan_release(self, r, opts: PlanOptions, dest_root: str, template: str, windows_safe: bool,
                      per_anime: dict, planned: dict[str, int], summary: PlanSummary) -> list[dict]:
        parsed = ParsedRelease.model_validate_json(r["parsed"]) if r["parsed"] else None
        aid = r["eff_anime_id"]
        files = self.db.query("SELECT * FROM files WHERE release_id=? AND status='present' ORDER BY path",
                              (r["id"],))
        wanted = []
        for f in files:
            ext = (f["ext"] or "").lower()
            if f["kind"] == "video" or f["kind"] == "subtitle" or ext in AUDIO_TRACK_EXT or ext in FONT_EXT:
                wanted.append(f)
        out: list[dict] = []
        base_warn: list[str] = []
        if r["eff_class"] == "probable":
            base_warn.append(f"probable match ({r['auto_confidence']:.2f}) — not reviewed yet")
        if not wanted:
            return out
        if aid is None and template:
            return out  # unidentified media is only organized in "preserve" mode
        own = self.torrents.ownership_for_files([f["path"] for f in wanted], r["root_kind"])
        incomplete = bool(r["incomplete"]) or own.complete is False
        if own.managed and own.state in ("seeding", "downloading", "checking", "queued"):
            base_warn.append(f"torrent is {own.state}")
        if own.mixed:
            base_warn.append("torrent contains other content (mixed torrent): only anime files are planned")
        caps = self._capabilities(r["root_id"], r["root_path"], dest_root)
        values = self.anime_values(aid, parsed, r["name"])
        if template:
            comps = render_template(template, values, windows_safe=windows_safe)
        else:
            comps = []
        sub = opts.release_subfolders == "always" or (
            opts.release_subfolders == "auto" and (per_anime.get(aid, 0) > 1 or not template))
        if sub and r["is_dir"]:
            comps.append(sanitize_component(r["name"], windows_safe=windows_safe))

        if opts.strategy == "relocate":
            return [self._relocate_item(r, own, dest_root, comps, wanted, summary)]

        for f in wanted:
            rel = os.path.relpath(f["path"], r["path"]) if r["is_dir"] else os.path.basename(f["path"])
            rel_parts = [sanitize_component(p, windows_safe=windows_safe) for p in rel.split(os.sep)]
            if not opts.include_extras and len(rel_parts) > 1 and rel_parts[0].lower() in (
                    "extras", "extra", "bonus", "nced", "ncop", "menus", "menu", "scans"):
                continue
            if opts.rename_files and f["kind"] == "video" and len(rel_parts) == 1:
                fp = ParsedRelease.model_validate_json(f["parsed"]) if f["parsed"] else None
                vals = dict(values)
                if fp:
                    vals.update(episode=fp.episode,
                                season=fp.season if fp.season is not None else values.get("season"))
                new = episode_filename(vals, f["ext"] or "mkv", opts.naming_convention)
                if new and fp and not fp.is_extra and (fp.episode is not None or values.get("format") == "Movies"):
                    rel_parts[-1] = sanitize_component(new, windows_safe=windows_safe)
                    if opts.naming_convention in ("jellyfin", "plex", "kodi") and fp.episode is not None \
                            and values.get("format") != "Movies":
                        season = int(fp.season if fp.season is not None else (values.get("season") or 1))
                        rel_parts.insert(-1, f"Season {season:02d}")
            try:
                dest = safe_join(dest_root, *comps, *rel_parts)
            except UnsafeOperation as e:
                out.append(self._item(r, aid, f, "", "blocked", 0, own, [str(e)], "unsafe path"))
                continue
            warnings = list(base_warn)
            op, block = self._choose_op(opts.strategy, own, caps, r["root_kind"], f, incomplete)
            conflict = None
            if block:
                warnings.append(block)
            placed = self._already_placed(f, dest_root)
            twin = None if placed else self._library_twin(f, dest_root, dest)
            if placed and os.path.abspath(placed) != os.path.abspath(dest):
                # organized before, into a folder it no longer maps to (e.g. the release was
                # re-matched): it's in the library already, so don't link/copy it a second time
                conflict = (f"already organized at {os.path.relpath(placed, dest_root)} "
                            f"(would now go to {os.path.relpath(dest, dest_root)})")
            elif twin and os.path.abspath(twin) != os.path.abspath(dest):
                conflict = (f"already organized (same name and size: a second copy of this release is at "
                            f"{os.path.relpath(twin, dest_root)})")
            elif placed:
                conflict = "already organized (same file)"
            elif os.path.lexists(dest):
                try:
                    dst = os.lstat(dest)
                    if (dst.st_dev, dst.st_ino) == (f["dev"], f["inode"]):
                        conflict = "already organized (same file)"
                    elif stat.S_ISREG(dst.st_mode) and dst.st_size == f["size"]:
                        # same name and size already in the library: another download of the
                        # same release (e.g. on a second drive). Skipped; nothing is touched.
                        conflict = "already organized (same name and size: a second copy of this release)"
                    else:
                        conflict = "destination file already exists (never overwritten)"
                except OSError:
                    conflict = "destination exists"
            elif dest in planned:
                conflict = "another planned file targets the same destination"
            planned[dest] = f["id"]
            extra = f["size"] if op == "copy" or (op == "move" and not caps.same_filesystem) else 0
            if op == "move" and not caps.same_filesystem:
                extra = 0  # net zero once the original is removed; temp space checked by free_bytes
                warnings.append("cross-filesystem move: copy + verify + delete original")
            if op == "copy":
                warnings.append(f"full copy: +{f['size'] / 1e9:.2f} GB")
            if op == "symlink":
                warnings.append("symlink depends on the original path staying available")
            if op == "move" and own.managed is not False:
                pass
            status = "blocked" if block else "pending"
            out.append(self._item(r, aid, f, dest, op, extra, own, warnings, conflict, status))
            summary.items += 1
            summary.files += 1
            summary.bytes += f["size"]
            if not block and not conflict:
                summary.extra_bytes += extra
            summary.by_op[op] = summary.by_op.get(op, 0) + 1
            summary.conflicts += bool(conflict)
            summary.blocked += bool(block)
            summary.seeding_affected += bool(op == "move" and own.managed)
        return out

    def _already_placed(self, f, dest_root: str) -> str | None:
        """Where this source file already sits in the library under ``dest_root``, if
        anywhere: a hardlink to it (same inode, from the library scan) or a copy/reflink
        an earlier plan made that is still there unchanged (from the journal)."""
        prefix = dest_root.rstrip("/") + "/"
        if f["inode"] is not None:
            for row in self.db.query("SELECT path FROM files WHERE dev=? AND inode=? AND status='present' "
                                     "AND substr(path, 1, ?)=? AND path!=?",
                                     (f["dev"], f["inode"], len(prefix), prefix, f["path"])):
                try:
                    st = os.lstat(row["path"])
                except OSError:
                    continue
                if (st.st_dev, st.st_ino) == (f["dev"], f["inode"]):
                    return row["path"]
        for j in self.db.query("SELECT dest, dst_inode, dst_size, dst_mtime_ns FROM op_journal WHERE source=? "
                               "AND state='committed' AND op IN ('hardlink','copy','reflink') "
                               "AND substr(dest, 1, ?)=? ORDER BY id DESC", (f["path"], len(prefix), prefix)):
            try:
                st = os.lstat(j["dest"])
            except OSError:
                continue
            if (st.st_ino, st.st_size, st.st_mtime_ns) == (j["dst_inode"], j["dst_size"], j["dst_mtime_ns"]) \
                    or (st.st_dev, st.st_ino) == (f["dev"], f["inode"]):
                return j["dest"]
        return None

    def _library_twin(self, f, dest_root: str, dest: str) -> str | None:
        """A file with this file's name and size in the same show folder of the library:
        another download of the same release (e.g. on a second drive) is already
        organized. Read-only lookup."""
        show = os.path.relpath(dest, dest_root).split(os.sep, 1)[0]
        prefix = os.path.join(dest_root, show) + "/"
        name = os.path.basename(f["path"])
        # a range on the unique path index: only this show folder's rows are read
        # (substr() forced a scan of every file of that size; slow on big libraries)
        for row in self.db.query("SELECT path, size FROM files WHERE path > ? AND path < ? AND status='present' "
                                 "AND path != ?", (prefix, prefix[:-1] + "0", f["path"])):
            if row["size"] != f["size"]:
                continue
            if os.path.basename(row["path"]) == name and os.path.isfile(row["path"]):
                return row["path"]
        return None

    def _choose_op(self, strategy: str, own: Ownership, caps: Capabilities, root_kind: str, f,
                   incomplete: bool) -> tuple[str, str | None]:
        """Return (operation, blocking_reason_or_None). Never silently degrades."""
        if f["is_partial"] or incomplete:
            return ("skip", "incomplete download: not imported")
        torrent_maybe = own.managed is not False
        if strategy == "catalog":
            return ("catalog", None)
        if strategy == "auto":
            if caps.hardlink:
                return ("hardlink", None)
            if caps.reflink:
                return ("reflink", None)
            return ("copy", None)  # flagged with size warning; never auto-approved
        if strategy == "hardlink":
            return ("hardlink", None if caps.hardlink else
                    "hardlink impossible here (different filesystem/mount); choose reflink/copy/symlink")
        if strategy == "reflink":
            return ("reflink", None if caps.reflink else "reflinks not supported between these locations")
        if strategy == "symlink":
            return ("symlink", None if caps.symlink else "destination filesystem does not support symlinks")
        if strategy == "copy":
            return ("copy", None)
        if strategy == "move":
            if torrent_maybe:
                why = ("file is managed by a torrent client" if own.managed else
                       "torrent ownership unknown (treated as seeding)")
                return ("move", f"direct move refused: {why}; use hardlink/copy or client relocation")
            return ("move", None)
        return (strategy, f"unknown strategy {strategy}")

    def _relocate_item(self, r, own: Ownership, dest_root: str, comps: list[str], wanted, summary) -> dict:
        warnings, block = [], None
        if not own.managed:
            block = "relocation requires a torrent known to a configured client"
        elif own.mixed:
            block = "torrent contains non-anime content; relocate refused (link anime files instead)"
        elif not own.complete:
            block = "torrent incomplete"
        dest_dir = safe_join(dest_root, *comps) if comps else dest_root
        size = sum(f["size"] for f in wanted)
        summary.items += 1
        summary.by_op["relocate"] = summary.by_op.get("relocate", 0) + 1
        summary.blocked += bool(block)
        summary.seeding_affected += 1
        warnings.append("client will move data; seeding pauses during the move")
        if block:
            warnings.append(block)
        return dict(release_id=r["id"], anime_id=r["eff_anime_id"], source_path=own.content_path or r["path"],
                    dest_path=dest_dir, is_dir=1, operation="relocate", file_count=len(wanted), size=size,
                    extra_bytes=0, confidence=r["auto_confidence"], torrent=jdump(own.as_dict()),
                    warnings=jdump(warnings), conflict=None, status="blocked" if block else "pending")

    @staticmethod
    def _item(r, aid, f, dest, op, extra, own: Ownership, warnings, conflict, status="pending") -> dict:
        return dict(release_id=r["id"], anime_id=aid, source_path=f["path"], dest_path=dest, is_dir=0,
                    operation=op, file_count=1, size=f["size"], extra_bytes=extra,
                    confidence=1.0 if r["user_class"] else r["auto_confidence"],
                    torrent=jdump(own.as_dict()), warnings=jdump(warnings), conflict=conflict,
                    status="skipped" if conflict and conflict.startswith("already organized") else status)

    # ------------------------------------------------------------------
    def items(self, plan_id: int) -> list[dict]:
        return [dict(r) for r in self.db.query("SELECT * FROM plan_items WHERE plan_id=? ORDER BY id", (plan_id,))]

    def approve(self, plan_id: int, item_ids: list[int] | None = None, *, safe_only: bool = False,
                min_confidence: float = 0.0) -> int:
        """Approve pending items. ``safe_only`` restricts to non-destructive, zero-copy
        operations on conflict-free items."""
        q = ("UPDATE plan_items SET status='approved' WHERE plan_id=? AND status='pending' AND conflict IS NULL"
             " AND coalesce(confidence,0) >= ?")
        params: list = [plan_id, min_confidence]
        if safe_only:
            q += " AND operation IN ('hardlink','reflink','symlink','catalog')"
        if item_ids is not None:
            q += f" AND id IN ({','.join('?' * len(item_ids))})" if item_ids else " AND 0"
            params += item_ids
        n = self.db.execute(q, params).rowcount
        self.db.execute("UPDATE plans SET status='approved' WHERE id=? AND status='draft'", (plan_id,))
        return n

    def reject(self, plan_id: int, item_ids: list[int]) -> int:
        if not item_ids:
            return 0
        return self.db.execute(
            f"UPDATE plan_items SET status='rejected' WHERE plan_id=? AND status IN ('pending','approved') "
            f"AND id IN ({','.join('?' * len(item_ids))})", [plan_id, *item_ids]).rowcount

    def apply(self, plan_id: int, *, cancel: Callable[[], bool] | None = None,
              progress: Callable[[int, int, str], None] | None = None,
              log: Callable[[str], None] | None = None) -> dict:
        """Apply the approved items. Only one plan may be applied at a time (an
        flock next to the database; released automatically if the process dies)."""
        with apply_lock(self.db, wait=self.lock_wait) as got:   # wait out a moment of startup recovery
            if not got:
                raise ValueError("another plan is being applied right now; wait for it to finish")
            res = self._apply(plan_id, cancel=cancel, progress=progress, log=log)
        self.refresh_media_ignores(log=log)
        return res

    def refresh_media_ignores(self, log: Callable[[str], None] | None = None) -> None:
        """Rewrite the managed .plexignore blocks (no-op unless configured)."""
        from .plexignore import refresh
        for r in refresh(self.db, self.settings):
            if log and r.written:
                log(f"{r.path}: {len(r.entries)} hidden (+{len(r.added)} −{len(r.removed)})")
            elif log and r.error:
                log(f"{r.path}: not updated ({r.error})")

    def _apply(self, plan_id: int, *, cancel, progress, log) -> dict:
        plan = self.db.one("SELECT * FROM plans WHERE id=?", (plan_id,))
        if plan is None:
            raise ValueError("no such plan")
        if plan["status"] == "cancelled":
            raise ValueError(f"plan {plan_id} was replaced by a newer plan; apply that one instead")
        opts = PlanOptions.model_validate_json(plan["options"])
        items = self.db.query("SELECT * FROM plan_items WHERE plan_id=? AND status='approved' ORDER BY id",
                              (plan_id,))
        self.db.execute("UPDATE plans SET status='applying' WHERE id=?", (plan_id,))
        _log.info("applying plan #%d: %d approved operations", plan_id, len(items))
        ex = Executor(self.db, dest_root=plan["destination"], verify_hash=opts.verify_hash, cancel=cancel)
        done = failed = 0
        organized_dirs: dict[str, int] = {}
        for i, it in enumerate(items):
            if cancel and cancel():
                break
            if it["release_id"] is not None and it["operation"] != "relocate":
                row = self.db.one("SELECT coalesce(user_class, auto_class) c, auto_confidence FROM releases "
                                  "WHERE id=?", (it["release_id"],))
                cls = row["c"] if row else None
                if not opts.allows(cls, row["auto_confidence"] if row else None):
                    self.db.execute("UPDATE plan_items SET status='skipped', error=? WHERE id=?",
                                    (f"release is now classified '{cls}' (changed after planning)", it["id"]))
                    _log.info("skipped %s: reclassified as %s after planning", it["source_path"], cls)
                    continue
            if progress:
                progress(i, len(items), it["source_path"])
            try:
                if it["operation"] == "catalog":
                    pass
                elif it["operation"] == "relocate":
                    t = jload(it["torrent"], {})
                    os.makedirs(it["dest_path"], exist_ok=True)
                    self.torrents.relocate(t["client"], t["info_hash"], it["dest_path"],
                                           log=log or (lambda m: None))
                else:
                    if not os.path.lexists(it["dest_path"]):   # an existing one is judged by the executor
                        self._check_space(plan["destination"], it["extra_bytes"] or 0)
                    f = self.db.one("SELECT size, mtime_ns, inode FROM files WHERE path=?", (it["source_path"],))
                    ex.run(FileOp(it["operation"], it["source_path"], it["dest_path"],
                                  expect_size=f["size"] if f else None,
                                  expect_mtime_ns=f["mtime_ns"] if f else None,
                                  expect_inode=f["inode"] if f else None,
                                  plan_id=plan_id, plan_item_id=it["id"]))
                self.db.execute("UPDATE plan_items SET status='done', error=NULL WHERE id=?", (it["id"],))
                _log.info("%s %s -> %s", it["operation"], it["source_path"], it["dest_path"])
                done += 1
                if it["anime_id"] and it["operation"] != "catalog":
                    top = self._library_release_dir(plan["destination"], it["dest_path"], plan["template"])
                    organized_dirs[top] = it["anime_id"]
            except (FsOpError, UnsafeOperation, OSError, Exception) as e:  # noqa: BLE001 - journaled
                if cancel and cancel() and "cancelled" in str(e):
                    break   # interrupted mid-copy: temp file removed, item stays approved for next time
                why = (_already_in_place(self.db, it["operation"], it["source_path"], it["dest_path"])
                       if isinstance(e, FileExistsError) or "exists" in str(e) else None)
                if why:
                    # placed earlier (e.g. by another plan): nothing to do, not a failure
                    self.db.execute("UPDATE plan_items SET status='done', error=? WHERE id=?", (why, it["id"]))
                    done += 1
                    if it["anime_id"]:
                        top = self._library_release_dir(plan["destination"], it["dest_path"], plan["template"])
                        organized_dirs[top] = it["anime_id"]
                    continue
                failed += 1
                self.db.execute("UPDATE plan_items SET status='failed', error=? WHERE id=?",
                                (f"{type(e).__name__}: {e}"[:2000], it["id"]))
                _log.error("FAILED %s %s: %s", it["operation"],
                                                               it["source_path"], e)
                if log:
                    log(f"FAILED {it['source_path']}: {e}")
        status = "applied" if failed == 0 and done == len(items) else ("partial" if done else "failed")
        if cancel and cancel() and done < len(items):
            status = "partial"
        self.db.execute("UPDATE plans SET status=?, applied_at=? WHERE id=?", (status, time.time(), plan_id))
        self._register_library(plan["destination"], plan["template"], organized_dirs)
        return {"done": done, "failed": failed, "status": status, "batch": ex.batch}

    SPACE_RESERVE = 1 << 30   # never fill the destination past this: torrent clients write there too

    def _check_space(self, dest_root: str, need: int) -> None:
        """Space may have changed since the plan was made (plans keep for days): refuse an
        operation that needs new space before it fills the disk, instead of failing mid-copy."""
        if need <= 0:
            return
        import errno
        import shutil
        try:
            free = shutil.disk_usage(dest_root).free
        except OSError:
            return   # the executor reports a missing destination itself
        if free - need < self.SPACE_RESERVE:
            raise OSError(errno.ENOSPC, f"not enough free space at the destination: needs {need:,} bytes, "
                                        f"{free:,} free (keeps {self.SPACE_RESERVE >> 20} MiB free)")

    @staticmethod
    def _library_release_dir(dest_root: str, dest_path: str, template: str) -> str:
        depth = max(1, len([p for p in template.split("/") if p])) if template else 1
        rel = os.path.relpath(dest_path, dest_root).split(os.sep)
        return os.path.join(dest_root, *rel[:min(depth, len(rel) - 1 or 1)])

    def _register_library(self, dest_root: str, template: str, organized: dict[str, int]) -> None:
        """Make sure the destination is a *library* root (never re-imported as
        source) and remember which anime each organized folder holds."""
        depth = max(1, len([p for p in template.split("/") if p])) if template else 1
        row = self.db.one("SELECT id FROM library_roots WHERE path=?", (dest_root,))
        if row is None:
            st = os.stat(dest_root)
            rid = self.db.execute(
                "INSERT INTO library_roots(path, kind, device_id, release_depth) VALUES (?, 'library', ?, ?)",
                (dest_root, st.st_dev, depth)).lastrowid
        else:
            rid = row["id"]
            self.db.execute("UPDATE library_roots SET kind='library', release_depth=? WHERE id=?", (depth, rid))
        now = time.time()
        for path, aid in organized.items():
            if not os.path.isdir(path) and not os.path.isfile(path):
                continue
            self.db.execute(
                "INSERT INTO releases(root_id, path, name, is_dir, user_class, user_anime_id, review_state,"
                " status, first_seen, last_seen) VALUES (?,?,?,?, 'anime', ?, 'confirmed', 'present', ?, ?)"
                " ON CONFLICT(path) DO UPDATE SET user_anime_id=excluded.user_anime_id,"
                " user_class='anime', review_state='confirmed'",
                (rid, path, os.path.basename(path), int(os.path.isdir(path)), aid, now, now))

    def newer_releases(self, plan_id: int) -> int:
        """How many releases this plan would include that were first scanned after
        it was made (a plan is a snapshot: those need a fresh plan)."""
        plan = self.db.one("SELECT created_at, options FROM plans WHERE id=?", (plan_id,))
        if not plan or not plan["options"]:
            return 0
        opts = PlanOptions.model_validate_json(plan["options"])
        if opts.release_ids or opts.root_ids:      # narrow plans (watcher) are about specific releases
            return 0
        cls_sql, params = _class_sql(opts)
        return self.db.scalar(
            "SELECT count(*) FROM releases r JOIN library_roots lr ON lr.id=r.root_id WHERE r.status='present' "
            f"AND lr.kind!='library' AND {cls_sql} AND r.first_seen > ? AND r.id NOT IN "
            "(SELECT release_id FROM plan_items WHERE plan_id=? AND release_id IS NOT NULL)",
            [*params, plan["created_at"], plan_id]) or 0

    def summary(self, plan_id: int) -> dict:
        p = self.db.one("SELECT * FROM plans WHERE id=?", (plan_id,))
        return jload(p["summary"], {}) if p else {}
