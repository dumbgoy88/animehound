# Changelog

This project follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and uses [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added

- **Manga mode** (`M` in the TUI, `animehound --manga`): recommendations and a reading list for manga with a catalog of 78,000 series from MangaBaka. Imports your history from a Mihon, Tachiyomi or Suwayomi backup, tells you which chapter to continue from after an anime, and shows anime made from manga you've read.
- **Watch history from Plex**: `animehound plex connect`, then `animehound plex sync` or `ctrl+p` → "Sync watch history from Plex". Finished episodes, dates and star ratings come over, matched by file. Plex itself is only read, and nothing you set in AnimeHound is replaced.
- **Recommendations learned from other fans.** An optional model built from public lists knows what people with your taste like (`scripts/build_fan_model.py`), and `animehound catalog update` now also brings synopses, real popularity, staff and fan recommendations. On people not used for tuning, twice as many hidden favourites come back in the top 50 (23.5% instead of 12.3%). `animehound backtest` measures it on your own ratings.
- **Filter Discover in plain words** (`/`): `cozy, 90s, no mecha, under 13 eps`, `movie 8+`, `like Hidamari Sketch`, with word completion and a line that says what was understood. Also in the desktop app and `animehound recommend "…"`.
- **Discover, redesigned**: your decisions, the year, type, length and fit are always in view, shelf names are rows of their own, and synopsis, length, studio and popularity sit next to the cover. `[` and `]` return to earlier lists.

- **Megawan**, the resident archivist: an original bespectacled dog-boy mascot with a mood for every app state (scanning, new finds, no results, errors, offline drives, backlog, organizing done, favourites, sleepy at night…). Kitty shows real artwork, other terminals a half-block sprite, text-only mode a tiny emote. Occasional one-line remarks only quote real numbers. Toggles: `show_mascot`, `mascot_dialogue`, `reduced_motion` (GUI Settings, or `ctrl+p` in the TUI).
- **Kawaii theme** for the TUI and the desktop app (midnight pastel palette, hand-drawn navigation icons), and a decluttered Home tab: stat stickers, continue watching, last scan, activity log; quick-start hints only when the library is empty.
- **Command palette** (`ctrl+p`) in the TUI listing every tab and global action.
- **Library tab**: size-on-disk column and sort, favourites / unrated / not-on-disk filters, the filter and sort are remembered, `y` / `Y` copy titles / paths.
- **Discover quick picks**: *tonight* (short things you already own but haven't watched), *short binge* (≤ 13 episodes), *movie night*, *surprise me*, *80s & 90s*; every mode is described in plain words and the last one is remembered.

- **sukebei.nyaa.si in torrent search.** The nyaa search (TUI Search tab, GUI Get dialog, `animehound nyaa`) now also queries sukebei.nyaa.si in parallel; results are merged, de-duplicated by info hash and labelled by site. If one site is down the other's results still show, with the error beside them. Settings: `downloads.sukebei` (default on) and `downloads.sukebei_category` (default `1_1`, Art - Anime).

- **[LIMITS.md](LIMITS.md)** lists everything that can leave something out of a list, a search or the recommendations, and how to change it. Each place is marked `LIMITS-RESULTS[name]` in the code, and a test fails when one has no label.
- **Switches for all of them**: `animehound limits off NAME` (or `all`), or `ctrl+p` in the TUI and type `limit`. With `first-page` off, torrent searches reach releases beyond the newest 75.

### Fixed

- **The anime catalog was frozen at July 2026.** The database it came from was archived; updates now come from its maintained continuation.
- **Updating the catalog** took many minutes because the search index was rewritten one title at a time (now under a minute).
- **Pressing `C` twice** started two updates that wrote to the same temporary file, so both failed. A second press now only says that one is running, every download has a file of its own, and a cut-off download is refused instead of being imported.
- **One show, several names**: a catalog update now merges entries the catalog itself recognizes as the same show, so it is not recommended again under its English name and its releases match with more confidence. Ratings, notes, tags and progress from every copy are kept.
- **Releases that are gone from the disk** kept no verdict: a catalog update called them "not anime", and they would have come back as that.
- **Catalog updates show what they do**: progress in the title bar, and a message when they finish or fail. They also no longer block the app for 20 seconds: ratings can be saved meanwhile.
- **Batches with several seasons**: playing or marking an episode of season 2 counted as season 1. Each season now counts for its own entry, and a season that can't be told apart is not marked at all.
- **Number ranges in a title** (`Show 6-17 - 03`) were read as the episode number, so all files looked like the same episode.
- **Repeats in Discover**: the same undecided titles came back run after run. They now rest for 45 days after three showings.
- **Scoring** squeezed every signal into percentiles, which hid the difference between the best match and the 300th best.
- **Franchises**: sequels whose title starts differently (Zoku …) count as the same series again, so they no longer fill a list.
- **Library** "size on disk" sorted by title.
- **Safety**: sexual content involving minors is excluded from every recommendation mode.
- **Data integrity:** a write made on a database connection shared between the TUI and one of its workers (e.g. rating a show while a plan applies) silently joined the worker's open transaction and was lost if that transaction rolled back. Statements and transactions on a shared connection are now serialized, and the TUI's apply and Discover workers use their own connections.
- **Crash recovery** now runs under the apply lock, so it can never mistake a plan that starts applying at that moment for an interrupted one, and background workers never run it.
- **Terminal escape injection:** Rich and Textual only strip a few control characters, so a file, torrent or bot name containing ESC/C1 sequences reached the terminal (OSC 52 clipboard writes, window titles, Kitty graphics commands). They are stripped from everything the TUI and CLI show. Destination names also drop C1 controls and bidi overrides.
- **Scanner:** one file or folder whose name isn't valid UTF-8 (old Shift-JIS torrents) aborted the whole scan; it is now skipped and reported in the Home log.
- **Organize:** apply re-checks free space before each copy or cross-device move (plans are kept for days) and refuses rather than filling the disk; 1 GiB always stays free for the torrent client.
- **Classifier v5:** an unmatched release named with a Japanese episode counter (第01話) goes to Review instead of being called non-anime.
- **Resource leak:** the TUI's once-a-minute download check opened a database connection every time and never closed it.
- **Crash:** a failing Discover run no longer takes the TUI down.

### Performance

- Plan generation looked up already-organized copies by scanning every file of the same size; it now uses a path range on the index (17 k items: 130 s → 1.8 s).
- Library search waits for a pause in typing instead of re-listing on every keystroke.

## [0.1.0] - 2026-12-08

### Added

- **Foundation and catalog.** Python 3.14 package, XDG settings and separate credentials, SQLite WAL and migrations, searchable manami offline catalog with cross-provider IDs and alternate titles, and catalog-derived franchise and popularity estimates.
- **Library and scanning.** Incremental read-only discovery of multiple root kinds, release parsing and fuzzy title matching, classification evidence, persistent corrections and exclusion rules, a review queue, and personal ratings, favorites, watch status, tags, and feedback.
- **File organization.** Saved per-file dry-run plans, destination templates, hardlink-first selection, link/copy/move options, conflict and storage summaries, verified journaled execution, crash recovery, rollback, and Jellyfin, Plex, and Kodi season and episode naming.
- **Torrent integration.** Read-only snapshots from qBittorrent, Transmission, Deluge, and rTorrent, `.torrent` metadata parsing, path mappings, ownership checks, mixed-torrent handling, and explicit client-coordinated relocation.
- **Interfaces and packaging.** CLI setup, diagnostics, and commands for core workflows. Textual TUI with rapid review, 1–7 and F1–F7 tab navigation, and covers via Kitty, Sixel, or Unicode half-cells that clear behind dialogs. Qt GUI with 17 pages, a first-run Setup Wizard, Ctrl+1–9 navigation, a cover grid, and lazy table thumbnails. Desktop launchers and optional systemd user units.
- **Recommendations.** Catalog-only candidate ranking with a hybrid taste model, obscurity and discovery modes, diversity, franchise deduplication, explanatory signals, taste clusters, persisted runs, rapid feedback, tag filters, and reusable signal weight presets.
- **Enrichment and AI.** Bounded, rate-limited AniList and Jikan enrichment, a Kitsu adapter, optional keyed MAL metadata, `enrich --relevant` for library titles, rated titles, and recent recommendation candidates, optional TMDB classification evidence for weak matches, grounded rule-based or AI-assisted natural-language queries, and `embed` for optional semantic similarity.
- **Collection intelligence and playback.** Duplicate reports, missing-episode and franchise-gap reports, smart collections, CLI rule and tag management, release counts that exclude organized library copies, explicit ffprobe inspection, and external player launch with mpv IPC support.
- **Data portability and automation.** Local report exports, MAL XML and AniList JSON watch-list interchange, SQLite backup and restore, credential-free backup archives, and opt-in polling and rule-based organization.
- **Cover cache.** Ported from the author's manga_maintainer project with public HTTPS checks, MIME and size limits, decompression guards, PNG thumbnails, a 256 MiB LRU cap, and failed fetch cooldown. Controls include `fetch_artwork`, `tui_covers`, and `ANIMEHOUND_TUI_TEXT_ONLY=1`.
- **Verification and benchmarks.** Added artwork, watcher and crash recovery, TMDB classification, offscreen GUI, keyed provider, and export service coverage. The default suite passes 134 tests. Added a synthetic benchmark with [reference measurements](TESTING.md#benchmark).
