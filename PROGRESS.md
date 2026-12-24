# Progress snapshot

## Current functionality

| Subsystem | Implemented |
| --- | --- |
| Catalog and settings | Offline catalog import and search, XDG configuration and credentials, optional enrichment, and SQLite migrations and backups. |
| Scan and review | Incremental scans, availability tracking, catalog and filename classification, review queues, persistent corrections, classification rules, and optional TMDB evidence for weak matches. |
| Organization | Saved dry-run plans, templates including Jellyfin, Plex, and Kodi episode naming, file capability checks, manual approval, journaled filesystem operations, crash recovery, and verified rollback. |
| Torrent clients | Snapshot adapters, file ownership and path mappings, and explicit relocation with polling, recheck, and file verification. |
| Interfaces | CLI setup and management commands, Textual TUI with terminal covers, and 17 Qt pages with a first-run Setup Wizard. The GUI and TUI share a hardened cover cache. |
| Discovery | Hybrid recommendations with an optional fan model, plain-word filters, shelves and other modes, resting of ignored titles, signal weight presets, taste profiles and clusters, saved runs and rapid review, a backtest on your own ratings, grounded natural-language queries, and CLI embedding generation. |
| Manga | Separate catalog and reading list, Mihon backup import, recommendations, and links to anime, in the TUI and CLI. |
| Collection management | Ratings, favorites, watch status, tag management, smart collections, release counts that exclude organized library copies, missing-episode and franchise reports, duplicate comparisons, exports, explicit media probing, and playback. |
| Automation and portability | Optional watcher and daily scan units, enabled-rule organization, watch-list interchange, and backup archives excluding secrets. |

The default suite passes 237 tests. [Benchmark usage and reference results](TESTING.md#benchmark)

## Known limitations

- Popularity uses an offline estimate until enriched. Franchise grouping relies on heuristics over untyped offline relationships, so related titles can be missed or grouped imperfectly.
- Relocation requires a live configured client. Torrent client protocol tests use mocks. Live client connections and relocation remain unverified. Client relocation sits outside filesystem journal rollback and is never automatic.
- GUI verification is offscreen only. The smoke test loads all pages and constructs the Setup Wizard.
- The watcher polls and reconciles torrent and incoming roots. Automatic organization requires explicit rules and is limited to hardlinks, reflinks, copies, and symlinks.
- Live MAL and TMDB requests are unverified. Mock tests cover their adapters.
- ffprobe stream metadata becomes available after `animehound probe`. Scans use filename hints. Episode completeness is per catalog entry, and duplicate cleanup is report-only.
- Natural-language queries use a rule-based parser without an LLM. Embedding generation is available from the CLI. A management UI remains open.

## Architectural decisions

- **Offline-first catalog.** Local catalog search, matching and ranking work without live provider calls once the database is populated. Enrichment adds missing signals on user-relevant titles.
- **Shared SQLite in WAL mode.** CLI, TUI, and GUI use the same persistent state for catalog data, media, personal choices, plans, and recommendations.
- **Per-file plan items.** The planner can choose operations, show collisions, and approve eligible files individually. Torrent relocation is whole-torrent.
- **Journal-first execution.** The filesystem executor records intent, checks identity and path safety, and verifies writes. Recovery and rollback use that journal.
- **Hardlink-first organization.** Compatible hardlinks preserve seeding paths and avoid a second data copy. Reflinks and full copies are planner alternatives.
- **Percentile-normalized hybrid scoring.** The ranker combines normalized content, community, staff, reception, popularity, and preference signals. Diversity and explanations use the same catalog-backed candidate data.
