# Architecture

AnimeHound is a single Python package (`src/animehound`). The GUI (PySide6), the TUI (Textual) and the CLI are thin layers over the same backend, and they share one SQLite database in WAL mode. Each process, and each background thread, opens its own connection. SQLite's locking coordinates concurrent interfaces, and every write transaction is short.

```mermaid
flowchart LR
  subgraph Interfaces
    GUI[GUI · PySide6] --- CORE
    TUI[TUI · Textual] --- CORE
    CLI[CLI · argparse/rich] --- CORE
  end
  CORE[core.App context] --> SCAN[scanner] & ORG[organize] & LIB[library] & REC[recommend] & TOR[torrents] & PROV[providers] & AI[ai] & WATCH[tasks.watcher]
  SCAN --> PARSE[parsing · anitopy+repairs] --> MATCH[catalog.match · FTS5+RapidFuzz] --> CLS[classify]
  ORG --> FS[fsops · journal/executor/rollback]
  ORG --> TOR
  REC --> FEAT[recommend.features · sparse matrices]
  PROV --> DB[(SQLite WAL)]
  SCAN & ORG & LIB & REC & TOR & FS --> DB
  IMPORT[catalog.importer · offline DB] --> DB
```

## Subsystems

| Subsystem | Module | Notes |
|-----------|--------|-------|
| Configuration | `config.py` | XDG paths (`ANIMEHOUND_HOME` overrides everything), pydantic `Settings` in `config.toml`, secrets in `secrets.toml` (0600), atomic writes (tmp + fsync + rename + dir fsync). |
| Database | `db/` | Migrations are SQL files tracked **by filename**, so independently developed features never collide on numbers. Holds the WAL connection, backup/restore and the `kv` table. |
| Offline catalog | `catalog/importer.py` | Imports manami-project's anime-offline-database (~41k entries). Idempotent re-import keeps local IDs stable by matching any shared provider ID. It derives tag document frequencies, franchises (union-find over relations, merging only titles with a real common prefix so crossovers don't chain franchises together) and an offline popularity estimate. |
| Filename parser | `parsing/` | `anitopy` plus repairs: number-suffixed titles ("Mob Psycho 100"), scene-style names, bare episode files that inherit the title from their folder, extras folders, partial-download suffixes. Results are LRU-cached. |
| Title matching | `catalog/match.py` | Exact normalized-title lookup, then FTS5 (stopwords dropped) and a CJK prefix search, then RapidFuzz scoring adjusted by year, format, season and episode-count agreement. |
| Classifier | `classify/` | Additive evidence → sigmoid confidence → anime / probable / uncertain / non_anime. Policy rules cover CN/KR/Western origins. Permanent rules (file, directory, title, franchise, glob, regex, category) are applied last; user overrides live in separate columns that scans never write. TMDB evidence is optional and only consulted for weak catalog matches. |
| Scanner | `scanner/` | Read-only walker: no symlink following by default, loop and mount guards, container folders, release depth for organized libraries, content signatures for incremental rescans, cancellation and resumption, unavailable vs. missing. |
| Filesystem ops | `fsops/` | Capability detection (mountinfo, probes in the destination only), journaled executor (hardlink, reflink via `FICLONE`, copy with `copy_file_range`, symlink, move), `RENAME_NOREPLACE` placement, crash recovery, verified rollback. See FILE_SAFETY.md. |
| Organizer | `organize/` | Templates (strict variable whitelist plus sanitization) and per-file plan items. Strategy selection never falls back silently. Approve, reject, apply and register the destination as a library root. |
| Torrents | `torrents/` | Read-only adapters (qBittorrent, Transmission, Deluge, rTorrent) behind one interface, a snapshot into `torrents`/`torrent_files`, path mapping, ownership (`True`/`False`/`None` = unknown → treated as seeding), client-coordinated relocation with recheck, and a safe `.torrent` reader. |
| Library | `library/` | Logical entries (all releases collapse onto one anime), personal data, tags (personal and provider kept distinct, plus suggestions), the feedback log, the review queue, rules, duplicates and release comparison, completeness, franchise gaps, smart collections, ffprobe inspection, player integration (mpv IPC progress at ≥ 90 %), and the hardened cover cache. |
| Providers | `providers/` | Token-bucket rate limits, cached responses (positive and negative), retries with backoff, health/disable windows, offline mode and per-field provenance. Sources: AniList, Jikan, Kitsu, MAL (key), TMDB (key). Enrichment is limited to user-relevant titles, never a crawl of the whole catalog. |
| Recommender | `recommend/` | See below. |
| AI (optional) | `ai/` | OpenAI-compatible client (Ollama, llama.cpp, hosted free tiers). The LLM only translates a request into structured parameters, which are then validated against the catalog and tag vocabulary. Also builds embeddings. |
| Automation | `tasks/watcher.py` | Reconciliation by polling, a stability check across ticks, rule-gated non-destructive organization. |
| Interfaces | `cli/`, `tui/`, `gui/` | All of them use `core.App`. Long work runs in threads with their own DB connections. |

## Data model (key tables)

* `anime`, `anime_titles` (+ `anime_titles_fts`), `anime_ids`, `anime_relations`, `anime_recs`, `tags`, `anime_tags`, `studios`, `staff`, `provider_ratings`, `field_provenance`: the catalog.
* `library_roots`, `scans`, `releases`, `files`, `exclusion_rules`: what is on disk. A release's verdict comes from `coalesce(user_*, auto_*)` (view `release_effective`).
* `torrents`, `torrent_files`: the client snapshot.
* `plans`, `plan_items`, `op_journal`: organization history and the recovery journal.
* `user_anime`, `user_tags`, `feedback` (append-only, undoable), `rec_decisions`, `hidden`, `watch_progress`: personal data.
* `taste_profiles`, `rec_runs`, `rec_items` (persistent review sessions), `presets`, `smart_collections`, `embeddings`, `tasks`, `kv`.

## Recommendation pipeline

1. **Features** (`features.py`): sparse matrices over the whole catalog, built once per catalog version (about 1 s for 41k titles). `X` holds tags weighted by IDF (generic genres down-weighted, meta tags dropped, L2-normalized). Alongside it: studios `S`, staff `P` (role-weighted), the recommendation graph `G`, and arrays for year, format, score, member count, popularity rank and franchise. `safety.py` adds two masks: titles with sexual content, and sexual content involving minors.
2. **Taste model** (`profile.py`): training weights come from explicit feedback first (rating → ±, favourite, dropped, disliked, more/less like this); ownership alone counts for only +0.15. Personal tags map onto provider tags by name using the user's tag weights. Liked titles are grouped with spherical k-means (deterministic farthest-first initialization) into named taste clusters. Manual profiles are stored too.
3. **Filters**: sexual content involving minors (always, no setting), origin policy, adult content (only when asked), unreleased titles, rejected / not interested, titles left undecided three times in 45 days, hidden franchises and tags, already watched or owned, franchise installments (optional), plus format, decade, year, score, popularity, episode and tag filters. Every exclusion is counted, so a shortfall can be explained.
4. **Signals**, each turned into a rank across the remaining pool and scored on a log scale, so that the best match of 30,000 counts for much more than the 300th best: the fan model (`fans.py`, title-to-title weights learned from public lists), tag affinity, similarity to liked or seed titles (top-3 weighted), community personalized PageRank (damped by hub degree; deep-cuts mode suppresses direct neighbours), staff/studio affinity, era, format, reception, obscurity fit, semantic (embeddings, optional), cluster match, and a negative-similarity penalty. Entries with sparse metadata are shrunk toward neutral so older anime aren't penalized.
5. **Combination**: base weights (tuned on held-out people, see TESTING.md; separate sets for when the fan model or the graph is missing), then mode overrides, then the novelty slider, then user overrides. There is an evidence floor (no connection → no recommendation).
6. **Diversification**: MMR (λ follows the diversity slider) plus franchise de-duplication. Roulette instead samples the relevant pool with a seeded RNG.
7. **Explanation**: concrete reasons (which of your favourites' fans like it, similar titles, distinctive shared tags, personal-tag hits, cluster, community path, shared staff or studio, decade, obscurity, reception), mismatches, per-signal values and contributions, metadata confidence and sources. Runs are stored, review decisions persist, and rejected titles never return unless reset.

`discover.py` cuts shelves out of the ranked pool, `query.py` turns plain words into parameters, and `backtest.py` measures the result on your own ratings.

## Manga mode

`manga.sqlite3` is a second database file with the same schema as the anime one (kv `medium` = `manga`; a manga is an `anime` row, chapters are `episodes`). `core.App(medium="manga")` opens it, and the library, recommender, covers and TUI panes work on it unchanged. `manga/catalog.py` imports MangaBaka's daily dump, `manga/backup.py` reads Mihon backups, and `manga/links.py` connects both catalogs by title: "you've read the manga" on one side, "the anime stops at chapter N" on the other. The two databases never share a connection or a transaction.

## Concurrency

* All writers keep transactions short; the busy timeout is 30 s.
* GUI and TUI background work uses separate `core.App` instances (separate connections).
* The scan that `animehound watch` runs uses the same incremental scanner, so it is cheap.
* Migrations take `BEGIN IMMEDIATE` and re-check, so two interfaces starting at once don't race.

## Decisions (and why)

* **SQLite, not a server DB**: a single user, local, zero setup, FTS5 built in, and WAL handles several interface processes.
* **Per-file plan items**: exact preview, exact journaling and exact rollback; mixed torrents are handled naturally.
* **Hardlink first**: zero extra space and zero impact on seeding; everything else needs explicit approval.
* **Offline catalog first**: recommendations over tens of thousands of candidates without any API calls, and it respects provider terms.
* **Percentile normalization**: signals with very different scales combine predictably, and the weights stay interpretable for users.
