# Testing AnimeHound

Run the default suite from the repository root with Python 3.14 or newer and uv.

```sh
uv run pytest -q
```

The default suite passes 134 tests. Pytest deselects tests marked `network` by default. To narrow the default run, pass a module path, such as `uv run pytest -q tests/test_organize.py`.

## Test modules

| Module | Coverage |
| --- | --- |
| `test_artwork.py` | Public URL checks, image normalization and limits, and failed fetch cooldown. |
| `test_automation.py` | Manual watcher mode versus an `auto_hardlink` rule, recovery after SIGKILL during a copy, and TMDB evidence for weak versus strong catalog matches. |
| `test_gui_smoke.py` | Offscreen loading of all 17 pages, selected page actions, and Setup Wizard construction. |
| `test_bencode.py` | Bencode round trips, invalid input and resource limits, torrent layouts, metadata, and unsafe path detection. |
| `test_export_service.py` | Library and report exports, explicit and latest recommendation runs, backup consistency and secret exclusion, watch-list round trips, and generic XML rejection. |
| `test_exports.py` | Table formats and HTML escaping, MAL XML round trips and document validation, and AniList collection parsing. |
| `test_make_library.py` | Synthetic fixture manifests, sparse files, hardlink identity, broken symlink, and mixed torrent members. |
| `test_organize.py` | File selection, link/copy/move behavior, incomplete and mixed torrents, conflict handling, capabilities, and verified rollback and crash recovery. |
| `test_providers.py` | Request cache and offline behavior, retries and health, metadata precedence, negative caching, bounded enrichment, normalized search, batching, and cancellation. |
| `test_providers_keys.py` | Keyed MAL and TMDB behavior, authentication, caching, credential redaction, metadata precedence, and TMDB match confidence and evidence. |
| `test_recommend.py` | Grounded results, seeded ordering, exclusions, diversity by franchise, explanations, negative feedback, modes, profiles, and persisted review with undo. |
| `test_recommend_quality.py` | Fan model scoring and explanations, fallbacks without it, resting titles, the backtest, catalog details import, franchise grouping, plain-word requests, and the exclusion of sexual content involving minors in every mode. |
| `test_manga.py`, `test_tui_manga.py` | MangaBaka import and re-import, backup parsing and matching, links between manga and anime, and manga mode in the TUI from an empty install. |
| `test_scan_classify.py` | Read-only and incremental scanning, classifications, overrides, exclusion rules, disconnected and nested roots, mixed torrents, and cancellation. |
| `test_torrent_clients.py` | Mocked qBittorrent, Transmission, Deluge, and rTorrent protocol handling, authentication and errors, torrent and file lists, and action requests. |

Run the desktop smoke test with `QT_QPA_PLATFORM=offscreen uv run pytest -q tests/test_gui_smoke.py`. GUI verification is offscreen only.

## Fixtures and mocks

- `tests/fixtures/make_library.py` builds a synthetic tree of sparse media placeholders and a manifest of expected paths, titles, and classes. It includes single episodes, batches, nested episodes, Japanese names, sidecars, non-anime content, incomplete files, a broken symlink, and a hardlink. `build_mixed_torrent` places anime episodes beside software and a document, with expected verdicts for individual members.
- `tests/fixtures/catalog.py` supplies 42 deterministic entries in manami offline-database format, with fixture-local provider IDs. It includes alternate titles, tags, studio and franchise examples, and policy cases. `conftest.py` imports it once into a temporary SQLite template and gives each database test a fresh copy.
- Provider tests and torrent adapter tests use HTTPX mock transports and synthetic responses, including mocked XML-RPC for rTorrent. They exercise client behavior without network requests or running torrent clients.

## Safety regression coverage

- Scan snapshots verify that indexing leaves fixture media unchanged. Disconnected paths become unavailable and manual overrides survive rescans.
- Plans preserve hardlinked sources, exclude non-anime and partial downloads, select anime members of a mixed torrent, block moves with unknown torrent ownership, and refuse destination collisions.
- The executor rejects changed source identity and destination traversal. Copy and move verification, rollback, refusal to undo when an original is gone, and interrupted-operation cleanup run on disposable files.
- Torrent metadata tests check unsafe path components. Export tests exercise HTML escaping and reject XML doctypes, and archive tests verify that credentials stay out of backups.

Run destructive filesystem tests only inside temporary directories created for the test. The autouse fixture also points `ANIMEHOUND_HOME` at a fresh temporary tree for every test. Keep real media, settings, and torrent clients out of test fixtures.

## Recommendation quality

The scoring weights were tuned offline on public MyAnimeList lists, not by feel. From 354,000 people whose lists were not used to train the fan model, the 600 closest to one niche viewer's taste were picked. For each, a fifth of the titles they like was hidden, with everything related to them, and the whole catalog (33,390 candidates) ranked from the rest. The weights were chosen on 300 of these people and checked on the other 300. Hidden titles count more the less known they are.

| Hidden favourites found, 300 people not used for tuning | top 20 | top 50 | top 100 | median place |
| --- | --- | --- | --- | --- |
| Previous scoring: tags, studios and scores | 5.9% | 12.3% | 20.9% | 297 |
| With catalog details | 9.3% | 18.7% | 27.7% | 208 |
| With catalog details and the fan model | 13.4% | 23.5% | 35.7% | 135 |

Tried and dropped because they did not help: similarity of synopses (TF-IDF with SVD), and mixing a reader's manga taste into anime picks or the other way round.

`animehound backtest` runs the same kind of test on your own ratings, `animehound --manga backtest` on your reading.

## Benchmark

Run the synthetic benchmark from the repository root. It uses sparse files and an isolated temporary `ANIMEHOUND_HOME`. Omit `--catalog` to let the script fetch the offline catalog. Use `--episodes` to set the number of episodes per batch release (default six) and `--keep` to retain the generated data.

```sh
uv run python scripts/benchmark.py --releases 8000 --catalog /path/to/anime-offline-database-minified.json
```

Reference run on a Ryzen 7950X3D with 8,000 synthetic releases, 32,000 sparse files, and a 41,537-entry catalog.

| Measurement | Result |
| --- | --- |
| Catalog import | 11 s |
| Initial scan | 27 s (~300 releases/s) |
| Unchanged rescan | 0.4 s |
| Plan generation (18,500 items) | 0.9 s |
| 1,000 recommendations | ~2.4 s |
| Library listing | 0.6 s |
| Peak RSS | ~730 MiB |
