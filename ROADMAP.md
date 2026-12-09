# Roadmap

| Phase | Status | Scope |
| --- | --- | --- |
| 1. Foundation | Done | Python package and entry points, XDG settings and credentials, SQLite migrations, and offline catalog import. |
| 2. Library scanning | Done | Incremental scanning, name parsing, catalog matching, classification, overrides, and exclusion rules. |
| 3. File organization | Done | Per-file plans, templates, capability checks, conflict handling, verified execution, recovery, and rollback. |
| 4. Torrent integrations | Partial | Four implemented client adapters with mocked protocol tests, ownership and path mapping, and a relocation workflow. Live relocation validation remains open. |
| 5. Interfaces | Done | CLI, Textual TUI, and 17 Qt pages with a first-run Setup Wizard. GUI smoke tests run offscreen. |
| 6. Recommendation engine | Done | Offline hybrid ranking, candidate exclusions, configurable diversity, feedback, and explanations. |
| 7. Advanced discovery | Done | Seeded, obscure, mood, staff, rediscovery, and other modes, with saved runs, review, profiles, and clusters. |
| 8. Collection intelligence | Partial | Duplicate reports, completeness and franchise-gap estimates, smart collections, probe and playback integration, and exports. Duplicate cleanup and per-season completeness remain open. |
| 9. Local AI | Partial | Grounded `ask`, OpenAI-compatible adapters, and CLI embedding generation and semantic scoring. An embedding management UI remains open. |
| 10. Automation & refinement | Partial | Opt-in polling and safe rule-based organization. Event-driven watching and broader end-to-end verification remain open. |
| 11. Final integration | Partial | CLI setup, desktop launchers, systemd units, backups, and a synthetic benchmark, and a default automated suite. Live-client and on-screen desktop verification remain open. |

## Future ideas

- Add inotify-based watching with polling reconciliation for recovery.
- Explore Wikidata and AniDB title dumps as offline inputs.
- Generate NFO and artwork sidecars for Jellyfin and Kodi.
- Design a separately approved duplicate-cleanup workflow. Current duplicate tools report findings.
- Add episode-level progress integration for VLC.
- Calculate completeness per season.
- Provide an embedding model management UI.
- Package AnimeHound as an AUR PKGBUILD.
