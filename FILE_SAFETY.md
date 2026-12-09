# File safety

AnimeHound treats your existing media and torrent data as irreplaceable. This
document lists the guarantees, how the code enforces each one, and the tests
that check it.

## Guarantees

| # | Guarantee | Enforced in | Tested by |
|---|-----------|-------------|-----------|
| 1 | **Scanning is read-only.** Scans only call `scandir`/`stat`. They never open media for writing and never create, rename or delete anything. | `scanner/__init__.py` (`Walker`) | `test_scan_is_read_only` (before/after tree snapshot incl. inode, size, mtime, nlink) |
| 2 | **A disconnected drive is never "deleted media".** An unreachable root, or an empty mount point on a different device, marks its releases `unavailable`. Only a root that is reachable can mark a release `missing`, and nothing is ever removed from the database automatically. | `scanner.root_available`, `_scan_root` | `test_disconnected_root_is_unavailable_not_deleted` |
| 3 | **Planning is a dry run.** `organize` creates a persistent plan. Nothing happens on disk until you approve items and apply the plan. | `organize/planner.py` | all `test_organize.py` tests |
| 4 | **No silent fallback.** A requested hardlink that is impossible (different filesystem or bind mount) is *blocked*; it is never turned into a copy or a move. `auto` picks hardlink → reflink → copy, and a copy is flagged with its size and excluded from "approve safe". | `Organizer._choose_op`, `approve(safe_only=True)` | `test_hardlink_organization_preserves_sources` |
| 5 | **Torrent data is protected.** A direct `move` is refused when a client owns the files *or when ownership is unknown* (torrent/incoming roots without a reachable client). Incomplete downloads (`.part`, `.!qB`, client progress < 100 %) are never imported. Mixed torrents only get their anime files planned. Relocating a whole torrent goes through the client's own API, then gets a recheck and verification. | `Organizer._choose_op`, `TorrentManager.ownership_for_files`, `TorrentManager.relocate` | `test_move_refused_for_unknown_torrent_ownership`, `test_incomplete_downloads_not_imported`, `test_mixed_torrent_only_anime_files` |
| 6 | **Never overwrite.** Final placement uses `renameat2(RENAME_NOREPLACE)` or `link()`, and both fail if the target exists. Conflicts are detected at plan time and checked again at execution. | `fsops._renameat2_noreplace`, `Executor.run` | `test_collision_never_overwrites` |
| 7 | **Journal first.** Every mutation writes a durable `intent` row before acting (source identity: dev, inode, size, mtime) and a `committed`/`failed` row afterwards. | `fsops.Journal`, `Executor.run` | `test_crash_recovery_removes_only_temp`, `test_interrupted_copy_is_recovered` |
| 8 | **Copies are verified before they count.** Data goes to a temp file in the destination directory (`O_EXCL`), is fsynced, its size is checked (optionally a BLAKE2 hash of both sides), then it is atomically placed. | `copy_file`, `Executor._verify_copy` | `test_copy_and_move_verified` |
| 9 | **An original is deleted only for an approved move, and only after verification.** For a cross-filesystem move the source is unlinked only after the verified copy is in place *and* the source is confirmed unchanged during the copy. A same-filesystem move is an atomic rename and deletes nothing. | `Executor._do("move")` | `test_copy_and_move_verified` |
| 10 | **Sources are re-validated just before acting.** If size, mtime or inode changed since planning, the operation is refused. | `Executor._validate_source` | `test_source_changed_since_plan_refused` |
| 11 | **Rollback verifies before undoing.** A hardlink is removed only if the original still exists as the same inode, so the library link is never the last copy. A copy is removed only if it is unchanged and the original still exists. A moved file goes back only if it is unchanged and the original path is free. If anything fails these checks, the operation is reported and left untouched. | `fsops.rollback` / `_rollback_one` | `test_rollback_restores_state`, `test_rollback_refuses_when_original_gone` |
| 12 | **No recursive deletion exists in the code base.** Deletions are limited to: our own temp files (named `.animehound-tmp-*`), a destination file we created (rollback, after verification), an empty directory we created (`rmdir`), the verified source of an approved move (or the `link()`+`unlink()` emulation of an atomic rename on filesystems without `renameat2`), AnimeHound's own SQLite `-wal`/`-shm` sidecars during a database restore, and cover-art cache blobs. | `grep -rn "rmtree\|unlink\|rmdir" src/` | code review |
| 13 | **Paths cannot escape the destination.** Templates allow only known variables (no attribute or index access, no `..`, no absolute paths). Every component is sanitized (NUL, control characters, `/`; Windows-reserved characters on NTFS/SMB/exFAT; reserved names; hidden dot-files; 240-byte limit). The final path is checked with `commonpath`. | `organize/templates.py`, `fsops.safe_join` | `test_path_traversal_blocked` |
| 14 | **Filenames and metadata are never executed.** External tools (ffprobe, mpv, xdg-open) get argument lists (no shell) with `--` before paths. | `library/media.py` | code review |
| 15 | **Hardlinked media is never opened for writing.** Executor writes only to new temp files. | `fsops` | code review |
| 16 | **Automation is off by default.** Even when enabled, it runs only the non-destructive operation named by an explicitly enabled rule, only on stable, complete, conflict-free releases classified `anime` (or `probable` if the rule allows it). It never moves or relocates. | `tasks/watcher.py` | `test_watcher_manual_mode_changes_nothing`, `test_watcher_auto_hardlink_rule` |
| 17 | **The destination is never re-imported as a source.** After applying a plan, the destination is registered as a `library` root. Library roots and nested roots are excluded from source scans. | `Organizer._register_library`, `Scanner._scan_root` | `test_library_root_not_reimported`, `test_watcher_auto_hardlink_rule` |
| 18 | **Root access is never required.** Nothing calls sudo, setuid or chown. | — | — |

## Hardlink notes

* A hardlink shares data with the torrent client's file: no extra space, and seeding is unaffected.
* Renaming the *library* link does not rename the torrent's file, and vice versa.
* Modifying the contents through either path modifies both. AnimeHound never does this, and you shouldn't either (for example, don't remux in place).
* Hardlinks need the same filesystem **and the same mount**. On Btrfs, different subvolumes cannot share hardlinks, but they can share reflinks. Capability detection probes this with temporary files **inside the destination**; it never creates anything in your source tree.

## Crash recovery

When any interface opens the database, `recover_interrupted()` handles journal rows left in `intent`:

* our own temp file exists → it is removed (it is never the only copy of anything);
* the destination exists and matches the source identity → marked `committed`;
* the destination exists but can't be verified → marked `abandoned` and **left on disk** for you to inspect;
* nothing was placed → marked `abandoned`; the source was never touched.

## Things AnimeHound will never do automatically

Delete duplicates, delete empty folders, delete "unnecessary" files, rename torrent-owned files, edit torrent-client databases or resume files, change client configuration, or download anime.
