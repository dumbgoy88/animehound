# Progress snapshot

## Current functionality

| Subsystem | Implemented |
| --- | --- |
| Catalog and settings | Offline catalog import and search, XDG configuration and credentials, optional enrichment, and SQLite migrations and backups. |
| Scan and review | Incremental scans, availability tracking, catalog and filename classification, review queues, persistent corrections, and exclusion rules. |
| Organization | Saved dry-run plans, templates, file capability checks, manual approval, journaled filesystem operations, crash recovery, and verified rollback. |
| Torrent clients | Snapshot adapters, file ownership and path mappings, and explicit relocation with polling, recheck, and file verification. |
| Interfaces | CLI setup and core commands, Textual TUI with Kitty cover support and fallback, and Qt dashboard, library, review, organize, and recommendation page implementations. |
| Discovery | Hybrid recommendations, modes and filters, taste profiles and clusters, saved runs and rapid review, and optional AI-assisted query parsing. |
| Collection management | Ratings, favorites, watch status and tags, missing-episode and franchise reports, duplicate comparisons, exports, explicit media probing, and playback. |
| Automation and portability | Optional watcher and daily scan units, enabled-rule organization, watch-list interchange, and backup archives excluding secrets. |

## Known limitations

- Popularity uses an offline estimate until enriched. Franchise grouping relies on heuristics over untyped offline relationships, so related titles can be missed or grouped imperfectly.
- Relocation requires a live configured client. Protocol tests use mocks, and real-client relocation is unverified. Client relocation sits outside filesystem journal rollback and is never automatic.
- GUI verification in this checkout is headless only. Startup fails because `gui.pages_extra` is missing, and the first-run path also references a missing `gui.wizard`. CLI setup and the TUI are available.
- The watcher polls and reconciles torrent and incoming roots. Automatic organization requires explicit rules and is limited to hardlinks, reflinks, copies, and symlinks.
- Live MAL and TMDB requests are unverified. Mock tests cover their adapters. TMDB lookup and classification evidence exist as helpers without a call from the scan or enrichment CLI workflow.
- ffprobe stream metadata becomes available after `animehound probe`. Scans use filename hints. Episode completeness is per catalog entry, and duplicate cleanup is report-only.
- Embedding helpers can build and store vectors. This checkout has no CLI or GUI command for building them and is still missing the benchmark script.

## Architectural decisions

- **Offline-first catalog.** Local catalog search, matching and ranking work without live provider calls once the database is populated. Enrichment adds missing signals on user-relevant titles.
- **Shared SQLite in WAL mode.** CLI, TUI, and GUI use the same persistent state for catalog data, media, personal choices, plans, and recommendations.
- **Per-file plan items.** The planner can choose operations, show collisions, and approve eligible files individually. Torrent relocation is whole-torrent.
- **Journal-first execution.** The filesystem executor records intent, checks identity and path safety, and verifies writes. Recovery and rollback use that journal.
- **Hardlink-first organization.** Compatible hardlinks preserve seeding paths and avoid a second data copy. Reflinks and full copies are planner alternatives.
- **Percentile-normalized hybrid scoring.** The ranker combines normalized content, community, staff, reception, popularity, and preference signals. Diversity and explanations use the same catalog-backed candidate data.
