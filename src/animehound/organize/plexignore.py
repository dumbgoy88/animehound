"""Keep a media server from listing anime twice.

When a Plex (or similar) library is rooted at a torrent folder that also holds
the organized destination, every organized show appears twice: once from the raw
download and once from its hardlink in the destination. This module maintains a
marked block in ``<folder>/.plexignore`` that hides

* the organized destination itself (it belongs in its own library), and
* raw downloads whose every video file is already in the organized library
  (same inode, or a verified copy recorded in the journal).

Downloads that are partly organized, still downloading, or anime movies (which a
Movies library matches better than a TV library) stay visible. Lines outside the
block are the user's and are never changed. Only folders listed in
``organization.plexignore_dirs`` are touched.
"""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass, field
from pathlib import Path

from ..config import Settings, atomic_write_text
from ..db import Database

log = logging.getLogger("animehound.plexignore")

FILENAME = ".plexignore"
BEGIN = "# BEGIN AnimeHound (managed; edits inside this block are replaced)"
END = "# END AnimeHound"


@dataclass
class IgnoreResult:
    folder: str
    path: str
    entries: list[str] = field(default_factory=list)
    added: list[str] = field(default_factory=list)
    removed: list[str] = field(default_factory=list)
    written: bool = False
    error: str | None = None


def escape(rel: str) -> str:
    """Plex patterns treat ``* ? [ ]`` as wildcards and ``#`` as a comment; any of
    them in a real name is replaced by ``?`` (matches exactly one character)."""
    out = "".join("?" if c in "*?[]" else c for c in rel)
    return "?" + out[1:] if out.startswith("#") else out


def _inside(path: str, folder: str) -> bool:
    return path == folder or path.startswith(folder.rstrip("/") + "/")


def _library_dirs(db: Database, settings: Settings) -> list[str]:
    dirs = {r["path"] for r in db.query("SELECT path FROM library_roots WHERE kind='library'")}
    if settings.organization.destination:
        dirs.add(settings.organization.destination)
    return sorted(os.path.normpath(d) for d in dirs)


def _organized_keys(db: Database, library_dirs: list[str]) -> tuple[set[tuple[int, int]], set[str]]:
    """(dev, inode) of every video in the organized library, and source paths of
    copies whose destination still exists unchanged."""
    # library files known to the scanner, plus everything apply placed there since
    # (a fresh apply's links aren't scanned yet)
    paths: set[str] = set()
    for d in library_dirs:
        paths.update(p for (p,) in db.query("SELECT path FROM files WHERE kind='video' AND status='present' "
                                            "AND path LIKE ? ESCAPE '\\'", (_like_prefix(d),)))
    copied: set[str] = set()
    for r in db.query("SELECT op, source, dest, dst_size FROM op_journal WHERE state='committed' "
                      "AND op IN ('hardlink','copy','reflink') AND source IS NOT NULL"):
        if not any(_inside(r["dest"], d) for d in library_dirs):
            continue
        if r["op"] == "hardlink":
            paths.add(r["dest"])
            continue
        try:
            if os.stat(r["dest"]).st_size == r["dst_size"]:
                copied.add(r["source"])
        except OSError:
            continue
    inodes: set[tuple[int, int]] = set()
    for p in paths:
        try:
            st = os.stat(p)
        except OSError:
            continue
        inodes.add((st.st_dev, st.st_ino))
    return inodes, copied


def _like_prefix(d: str) -> str:
    d = d.rstrip("/").replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return d + "/%"


def compute_entries(db: Database, settings: Settings, folder: str) -> list[str]:
    """Patterns (relative to ``folder``) for the managed block, sorted."""
    folder = os.path.normpath(folder)
    library_dirs = _library_dirs(db, settings)
    entries: set[str] = set()
    for d in library_dirs:
        if _inside(d, folder) and d != folder:
            entries.add(escape(os.path.relpath(d, folder)) + "/*")
    inodes, copied = _organized_keys(db, library_dirs)
    rels = db.query(
        "SELECT r.id, r.path, r.is_dir, a.format FROM releases r "
        "LEFT JOIN anime a ON a.id = coalesce(r.user_anime_id, r.auto_anime_id) "
        "WHERE r.status != 'missing' AND r.path LIKE ? ESCAPE '\\'", (_like_prefix(folder),))
    for r in rels:
        if any(_inside(r["path"], d) for d in library_dirs) or (r["format"] or "") == "MOVIE":
            continue
        files = db.query("SELECT path, is_partial FROM files WHERE release_id=? AND kind='video' "
                         "AND status='present'", (r["id"],))
        if not files or any(f["is_partial"] for f in files):
            continue
        ok = True
        for f in files:
            if f["path"] in copied:
                continue
            try:
                st = os.stat(f["path"])
            except OSError:
                ok = False
                break
            if (st.st_dev, st.st_ino) not in inodes:
                ok = False
                break
        if not ok:
            continue
        rel = escape(os.path.relpath(r["path"], folder))
        entries.add(rel + "/*" if r["is_dir"] else rel)
    return sorted(entries, key=str.lower)


def split_block(text: str) -> tuple[str, list[str]]:
    """(user text outside the block, current block entries)."""
    if BEGIN not in text:
        return text, []
    head, rest = text.split(BEGIN, 1)
    if END in rest:
        block, tail = rest.split(END, 1)
    else:
        block, tail = rest, ""
    entries = [ln.strip() for ln in block.splitlines() if ln.strip() and not ln.lstrip().startswith("#")]
    user = head.rstrip("\n") + ("\n" + tail.lstrip("\n") if tail.strip() else "")
    return user, entries


def render(user: str, entries: list[str]) -> str:
    user = user.rstrip("\n")
    block = "\n".join([BEGIN, *entries, END]) + "\n"
    return (user + "\n\n" + block) if user else block


def update_folder(db: Database, settings: Settings, folder: str, *, dry_run: bool = False) -> IgnoreResult:
    path = os.path.join(folder, FILENAME)
    res = IgnoreResult(folder=folder, path=path)
    if not os.path.isdir(folder):
        res.error = "folder not found (unmounted?)"
        return res
    try:
        res.entries = compute_entries(db, settings, folder)
        current = Path(path).read_text(encoding="utf-8") if os.path.exists(path) else ""
    except OSError as e:
        res.error = str(e)
        return res
    user, old = split_block(current)
    res.added = sorted(set(res.entries) - set(old), key=str.lower)
    res.removed = sorted(set(old) - set(res.entries), key=str.lower)
    new = render(user, res.entries)
    if new != current and not dry_run:
        try:
            atomic_write_text(Path(path), new)
        except OSError as e:
            res.error = str(e)
            return res
        res.written = True
    return res


def refresh(db: Database, settings: Settings, *, dry_run: bool = False) -> list[IgnoreResult]:
    """Update every configured folder. Never raises: problems are logged and
    reported in the results."""
    out = []
    for folder in settings.organization.plexignore_dirs:
        try:
            r = update_folder(db, settings, folder, dry_run=dry_run)
        except Exception as e:  # noqa: BLE001 - an ignore file must never break apply/rollback
            r = IgnoreResult(folder=folder, path=os.path.join(folder, FILENAME), error=str(e))
        if r.error:
            log.warning("plexignore %s: %s", folder, r.error)
        elif r.written:
            log.info("plexignore %s: %d entries (+%d -%d)", r.path, len(r.entries), len(r.added), len(r.removed))
        out.append(r)
    return out
