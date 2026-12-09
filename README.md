<img src="assets/icon.svg" width="64" height="64" alt="">

# AnimeHound

AnimeHound is an anime library manager and discovery engine for CachyOS and Arch Linux. It indexes local media against an offline anime catalog, helps you correct matches and organize releases, and recommends catalog titles based on your ratings, tags, and feedback. It requires Python 3.14 or newer and provides a CLI, a Textual TUI, and a Qt GUI.

- Scan mixed media directories incrementally and review classifications, incomplete downloads, and disconnected roots.
- Preview organization by file, including destination conflicts and estimated extra storage. Use read-only snapshots from qBittorrent, Transmission, Deluge, or rTorrent to account for seeding.
- Track ratings, favorites, watch status, and tags. Explore explainable recommendations, missing episodes, franchise gaps, and duplicate reports.
- Optionally enrich the catalog, display cover art, run a polling watcher, or use an OpenAI-compatible endpoint for natural-language discovery.

## File safety

Scanning reads media and writes its findings to the local database. It moves, renames, and deletes no media. Duplicate reporting is read-only, and automatic organization is off by default. The default organization strategy tries hardlinks first, then reflinks, then copies. Copies require separate approval in a manual plan. Filesystem operations use a journal, refuse overwrites, and support verified rollback when the journaled paths are still safe to undo. An explicitly approved move can remove the original path after a verified copy. Torrent-client relocation is a separate manual operation.

## Quick start on CachyOS or Arch

From the repository root, install the tools and choose one installation method.

```sh
sudo pacman -S --needed uv ffmpeg mpv   # skip if `uv`, `ffprobe` and `mpv` already exist
scripts/install.sh
# Or install only the commands:
# uv tool install .
```

The script also installs desktop launchers, an icon, and optional systemd user units. Run `uv tool update-shell` if the installed commands are outside your PATH.

```sh
animehound setup
animehound scan /path/to/downloads
animehound review
mkdir -p /path/to/Anime
animehound organize --dry-run --dest /path/to/Anime
animehound organize --apply --plan-id N --approve-safe
```

Replace the example paths and use the plan ID printed by the dry run for `N`. Setup can scan the roots you add and fetches the offline catalog when needed. Review the saved plan before confirming the apply prompt. The safe approval option covers conflict-free hardlinks, reflinks, symlinks, and catalog-only items.

```sh
animehound-tui
animehound-gui
```

The Qt GUI includes a first-run Setup Wizard and 17 pages. Ctrl+1 through Ctrl+9 switch the first nine pages. The [user guide](USER_GUIDE.md#set-up-and-scan) lists the pages and shortcuts.

## CLI commands

Run `animehound COMMAND --help` for flags. With no command, `animehound` opens the GUI when a display is available and prints help otherwise.

| Command | Purpose |
| --- | --- |
| `doctor` | Check the runtime, catalog, roots, paths, tools, and display. |
| `setup` | Run interactive first-time configuration and an initial scan. |
| `catalog update\|info\|search` | Import the offline catalog, inspect its state, or search titles. |
| `roots list\|add\|remove` | Manage indexed directories and their kinds. |
| `scan` | Register optional paths and scan them, or scan configured roots. |
| `review` | List classification candidates, confirm releases, or correct verdicts and matches. |
| `organize` | Save a dry-run plan or approve and apply a saved plan. |
| `operations` | List plans or inspect the journal for a plan. |
| `rollback` | Preview and undo eligible journal entries by plan or batch. |
| `duplicates` | Report duplicate releases, hardlinks, and optional byte-level duplicate candidates. |
| `library` | List library entries with search, status, ownership, and sort options. |
| `rate` | Set ratings, watch status, favorites, personal tags, or feedback. |
| `recommend` | Generate and save recommendations with match explanations, tag filters, and weight presets. |
| `collections [NAME]` | List smart collections or show the titles in a named collection. |
| `rules list\|add\|remove` | Manage permanent classification rules. |
| `tags list\|add\|rename\|merge\|delete\|weight\|group\|starter` | Manage personal tags, weights, and groups or install starter tags. |
| `embed` | Build text embeddings for semantic similarity with `ai.enabled` set to true. |
| `profiles` | List taste profiles or refresh automatic clusters. |
| `completeness` | Report missing episodes and optional franchise gaps. |
| `export` | Export library data, reports, watch lists, or a backup archive. |
| `import` | Import watch status, progress, and scores from MAL XML or AniList JSON. |
| `enrich` | Fetch additional metadata for selected titles or use `--relevant` for library titles, rated titles, and recent recommendation candidates. |
| `torrents sync\|list\|add-client` | Refresh or list snapshots, or configure a torrent client. |
| `watch` | Run a polling watcher on torrent and incoming roots. |
| `backup` | Create or restore a SQLite snapshot. |
| `probe` | Inspect indexed videos locally with `ffprobe`. |
| `play` | Launch the next unwatched episode for an anime ID. |
| `ask` | Turn a natural-language query into a catalog-backed recommendation run. |

## Paths and optional credentials

| Contents | XDG location | Default |
| --- | --- | --- |
| Settings and credentials | `$XDG_CONFIG_HOME/animehound/{config,secrets}.toml` | `~/.config/animehound/` |
| SQLite database, backups, exports | `$XDG_DATA_HOME/animehound/` | `~/.local/share/animehound/` |
| Offline download and cover cache | `$XDG_CACHE_HOME/animehound/` | `~/.cache/animehound/` |
| Rotating `animehound.log` | `$XDG_STATE_HOME/animehound/logs/` | `~/.local/state/animehound/logs/` |

Set `ANIMEHOUND_HOME` to put these under its `config/`, `data/`, `cache/`, and `state/` directories. All keys are optional. Keep manually created `secrets.toml` at mode `0600`, which is also the mode AnimeHound uses when writing the file.

```toml
[providers.mal]
client_id = "YOUR_MAL_CLIENT_ID"

[providers.tmdb]
api_key = "YOUR_TMDB_API_KEY"
# read_token = "YOUR_TMDB_READ_ACCESS_TOKEN"

[ai]
api_key = "YOUR_ENDPOINT_API_KEY"
```

The MAL client ID opts into official MAL metadata enrichment when online enrichment runs. A TMDB key or read token enables an optional classification check for weak catalog matches (score below 0.9). A confident TMDB match to live action or non-Japanese animation lowers anime confidence. The optional AI key authenticates to the endpoint configured under `[ai]` in `config.toml`.

## Uninstall and keep your data

If you enabled the user units, disable the timer and watcher first.

```sh
systemctl --user disable --now animehound-scan.timer animehound-watch.service
scripts/uninstall.sh
systemctl --user daemon-reload
```

For a commands-only installation, run `uv tool uninstall animehound`. Both uninstall paths preserve the media library, configuration, database, and cache.

## Documentation

[User guide](USER_GUIDE.md) · [Testing](TESTING.md) · [Sources and privacy](SOURCES.md) · [Changelog](CHANGELOG.md) · [Roadmap](ROADMAP.md) · [Progress](PROGRESS.md)
