# Changelog

This project follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and uses [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

## [0.1.0] - 2026-12-08

### Added

- **Foundation and catalog.** Python 3.14 package, XDG settings and separate credentials, SQLite WAL and migrations, searchable manami offline catalog with cross-provider IDs and alternate titles, and catalog-derived franchise and popularity estimates.
- **Library and scanning.** Incremental read-only discovery of multiple root kinds, release parsing and fuzzy title matching, classification evidence, persistent corrections and exclusion rules, a review queue, and personal ratings, favorites, watch status, tags, and feedback.
- **File organization.** Saved per-file dry-run plans, destination templates, hardlink-first selection, link/copy/move options, conflict and storage summaries, verified journaled execution, crash recovery, and rollback.
- **Torrent integration.** Read-only snapshots from qBittorrent, Transmission, Deluge, and rTorrent, `.torrent` metadata parsing, path mappings, ownership checks, mixed-torrent handling, and explicit client-coordinated relocation.
- **Interfaces and packaging.** CLI setup, diagnostics, and commands for core workflows. Textual TUI with rapid review, F-key navigation, and terminal cover art. Qt page implementations for dashboard, library, review, organization, and recommendations. Shared artwork cache, desktop launchers, and optional systemd user units.
- **Recommendations.** Catalog-only candidate ranking with a hybrid taste model, obscurity and discovery modes, diversity, franchise deduplication, explanatory signals, taste clusters, persisted runs, and rapid feedback.
- **Enrichment and AI.** Bounded, rate-limited AniList and Jikan enrichment, a Kitsu adapter, optional keyed MAL metadata, TMDB lookup helpers, rule-based or AI-assisted natural-language queries, and an optional embedding backend.
- **Collection intelligence and playback.** Duplicate reports, missing-episode and franchise-gap reports, smart collections, explicit ffprobe inspection, and external player launch with mpv IPC support.
- **Data portability and automation.** Local report exports, MAL XML and AniList JSON watch-list interchange, SQLite backup and restore, credential-free backup archives, and opt-in polling and rule-based organization.
