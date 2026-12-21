# Changelog

This project follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and uses [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added

- **sukebei.nyaa.si in torrent search.** The nyaa search (TUI Search tab, GUI Get dialog, `animehound nyaa`) now also queries sukebei.nyaa.si in parallel; results are merged, de-duplicated by info hash and labelled by site. If one site is down the other's results still show, with the error beside them. Settings: `downloads.sukebei` (default on) and `downloads.sukebei_category` (default `1_1`, Art - Anime).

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
