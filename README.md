<p align="center"><img src="docs/banner.svg" alt="AnimeHound" width="100%"></p>

<p align="center">
  <img alt="Python 3.14+" src="https://img.shields.io/badge/python-3.14%2B-f4a7c3?style=for-the-badge&logo=python&logoColor=white&labelColor=2a2438">
  <img alt="Arch / CachyOS" src="https://img.shields.io/badge/arch%20%2F%20cachyos-ready-c3b1e1?style=for-the-badge&logo=archlinux&logoColor=white&labelColor=2a2438">
  <img alt="TUI + GUI + CLI" src="https://img.shields.io/badge/TUI%20%C2%B7%20GUI%20%C2%B7%20CLI-a8e6cf?style=for-the-badge&labelColor=2a2438">
  <img alt="Offline first" src="https://img.shields.io/badge/offline-first-ffd3b6?style=for-the-badge&labelColor=2a2438">
  <img alt="License: personal use" src="https://img.shields.io/badge/license-personal%20use-e8a25c?style=for-the-badge&labelColor=2a2438">
</p>

<p align="center"><b>A local, private anime library manager and discovery engine for Linux.</b><br>
Point it at your download folders: it figures out what is anime (and what isn't), matches each release
to a 40k-title offline catalog, organizes everything into a clean library <i>without breaking seeding</i>,
and recommends what to watch next, explaining why.</p>

<p align="center">
  <img src="docs/screenshots/tui-discover.png" alt="Discover tab in the terminal UI with cover art" width="92%">
</p>

## ✨ Highlights

| | |
| --- | --- |
| 🔎 **Knows anime when it sees it** | Parses messy fansub and scene names (`[Group] Show - 01v2 [1080p]`, `Show.S01E04.1080p.CR.WEB-DL.JPN`, `Show 2006+2009+Movie`), matches them against the [anime-offline-database](https://github.com/cedya77/anime-offline-database), and separates anime from live action, Western cartoons, games and music, with confidence scores and reasons. |
| 🗂️ **Organizes without fear** | Every plan is a dry run first. Hardlinks by default (zero extra space, torrents keep seeding), then reflinks, then copies only with approval. Every operation is journaled, never overwrites, and can be rolled back. |
| 🧲 **Torrent-client aware** | Reads (never writes) qBittorrent, Transmission, Deluge and rTorrent so it knows what is still seeding. |
| 💞 **Recommendations that explain themselves** | What fans of your favourites like (learned from public lists, computed on your machine), plus your ratings, tags and feedback. Ask in plain words (`cozy, 90s, no mecha`), get synopses and reasons, and titles you keep skipping step aside. |
| 📚 **Manga mode** | The same picks for manga from your Mihon backup, and the chapter to continue from when the anime stops. |
| 🖼️ **Pretty everywhere** | A Textual TUI with real cover art in Kitty (Sixel and half-block fallbacks), a PySide6 desktop app, and a scriptable CLI. |
| 📥 **Grab what you pick** | Search nyaa.si or XDCC indexes for a recommendation and hand it to your torrent client, only when you choose to. |
| 🔒 **Private by default** | Your library, paths and ratings stay on your machine. Online metadata lookups are optional and send only normalized titles. |

## 📸 Screenshots

![Home with Megawan, library counts and watch progress](docs/screenshots/tui-home-120x36-on.png)

Megawan uses a [set of illustrated reactions](docs/screenshots/megawan.png) in Kitty and the
[desktop sidebar](docs/screenshots/gui-megawan.png). Other terminals show a close-up
portrait or `U・ᴥ・U` in text-only mode. Press **Ctrl+P** in the terminal or open
**Settings** on the desktop to hide Megawan, turn off dialogue or reduce motion.

In the Library, Megawan [stands in for missing covers](docs/screenshots/tui-library-placeholder.png)
and [offers a hint when a search comes up empty](docs/screenshots/tui-library-empty.png).

Compare [Home without Megawan](docs/screenshots/tui-home-120x36-off.png) or see the wider
200×50 layout [with](docs/screenshots/tui-home-200x50-on.png) and
[without](docs/screenshots/tui-home-200x50-off.png) the mascot.

To try the fixture library in a temporary directory, run
`demo=$(uv run scripts/demo_home.py) && ANIMEHOUND_HOME="$demo" uv run animehound-tui` from this checkout.

![Manga mode: picks from your reading history, and the chapter to continue from after an anime](docs/screenshots/tui-manga.png)

Press **M** for manga mode: the same recommendations for manga, from your Mihon backup.

<table>
<tr><td><img src="docs/screenshots/tui-library.png" alt="Library in the TUI with cover art and rating meters"></td>
<td><img src="docs/screenshots/gui-recommend.png" alt="Recommendations in the desktop app with explanations"></td></tr>
<tr><td align="center"><sub>TUI library with covers (Kitty)</sub></td><td align="center"><sub>Desktop app: explainable recommendations</sub></td></tr>
<tr><td colspan="2"><img src="docs/screenshots/gui-library.png" alt="Library in the desktop app"></td></tr>
<tr><td colspan="2" align="center"><sub>Desktop app library: covers, star ratings, related titles</sub></td></tr>
</table>

<sub>Screenshots use a small demo library.</sub>

## What it does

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
| `catalog update\|details\|info\|search` | Update the anime catalog and its details (synopses, popularity, staff, fan recommendations), inspect their state, or search titles. |
| `manga update\|import\|info` | Get the manga catalog, import a Mihon / Tachiyomi / Suwayomi backup, or show the state. `animehound --manga COMMAND` runs `recommend`, `library`, `rate`, `tags`, `profiles` or `backtest` on manga. |
| `limits [off\|on NAME]` | List everything that can leave results out, and switch it off or on. |
| `roots list\|add\|remove` | Manage indexed directories and their kinds. |
| `scan` | Register optional paths and scan them, or scan configured roots. |
| `review` | List classification candidates, confirm releases, or correct verdicts and matches. |
| `organize` | Save a dry-run plan or approve and apply a saved plan. |
| `operations` | List plans or inspect the journal for a plan. |
| `rollback` | Preview and undo eligible journal entries by plan or batch. |
| `duplicates` | Report duplicate releases, hardlinks, and optional byte-level duplicate candidates. |
| `library` | List library entries with search, status, ownership, and sort options. |
| `rate` | Set ratings, watch status, favorites, personal tags, or feedback. |
| `recommend ["cozy, 90s, no mecha"]` | Generate and save recommendations from plain words, modes, tag filters, and weight presets. |
| `backtest` | Measure how well the recommendations know you by hiding titles you love. |
| `collections [NAME]` | List smart collections or show the titles in a named collection. |
| `rules list\|add\|remove` | Manage permanent classification rules. |
| `tags list\|add\|rename\|merge\|delete\|weight\|group\|starter` | Manage personal tags, weights, and groups or install starter tags. |
| `embed` | Build text embeddings for semantic similarity with `ai.enabled` set to true. |
| `profiles` | List taste profiles or refresh automatic clusters. |
| `completeness` | Report missing episodes and optional franchise gaps. |
| `export` | Export library data, reports, watch lists, or a backup archive. |
| `plex connect\|sync` | Bring in what you watched and rated in Plex. Try `plex sync --dry-run` first. |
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

## Watch history from Plex

```sh
animehound plex connect          # asks for the token, which goes to secrets.toml
animehound plex sync --dry-run   # shows what would be brought in
animehound plex sync
```

In the TUI, press `ctrl+p` and type `plex`. Syncing at startup is off until you turn it on there (`plex.sync_on_start`).

- Plex is only read. The token goes only to the address you connect to, and nothing about your library is sent.
- Episodes are recognised by their file, not by title. Only what you finished counts, not what you stopped halfway.
- Ratings and statuses you set in AnimeHound are never replaced, and an episode you unmark stays unmarked until you watch it again.
- The first sync saves a copy of the database beforehand.
- Left out, and listed after each sync: files that are not in a folder AnimeHound scans, matches you haven't confirmed yet, specials, and seasons of a batch that can't be told apart.
- For Plex in a container, set `path_map` under `[plex]` in `config.toml`, for example `path_map = { "/data" = "/home/you/media" }`.

Shows you finished no longer turn up as recommendations (`already-known` in [LIMITS.md](LIMITS.md)).

## Uninstall and keep your data

If you enabled the user units, disable the timer and watcher first.

```sh
systemctl --user disable --now animehound-scan.timer animehound-watch.service
scripts/uninstall.sh
systemctl --user daemon-reload
```

For a commands-only installation, run `uv tool uninstall animehound`. Both uninstall paths preserve the media library, configuration, database, and cache.

## Documentation

[User guide](USER_GUIDE.md) · [What limits your results](LIMITS.md) · [Testing](TESTING.md) · [Sources and privacy](SOURCES.md) · [Changelog](CHANGELOG.md) · [Roadmap](ROADMAP.md) · [Progress](PROGRESS.md)

## License

Free for personal use: you may install and run AnimeHound for yourself. Reusing, redistributing or selling the code
requires permission. See [LICENSE](LICENSE).
