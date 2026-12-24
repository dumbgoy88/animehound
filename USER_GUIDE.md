# AnimeHound user guide

## Set up and scan

Run `animehound setup` to choose source directories, an optional dedicated destination, a torrent client, an organization layout, a title language, classification preferences, and online lookup settings. Setup imports the catalog if needed and scans the sources you added. The GUI opens the Setup Wizard on first run. You can reopen it from the Dashboard.

The GUI sidebar lists Dashboard, Library, Incoming media, Scan & review, File organization, Duplicates & releases, Completeness, Tag manager, Taste profiles, Recommendations, Discovery tools, Watchlist, Rejected, Torrent clients, Providers, Operation history, and Settings. Ctrl+1 through Ctrl+9 switch to the first nine pages in that order.

```sh
animehound roots add /mnt/media --kind media
animehound scan
animehound roots list
animehound roots remove --id 2
```

| Root kind | Use |
| --- | --- |
| `torrent` | Torrent downloads or seeding data. The default for paths passed to `scan` or `roots add`. |
| `media` | General media sources to index. |
| `incoming` | A staging directory. The watcher polls this kind and `torrent` roots. |
| `library` | An organized collection to index. These roots are excluded as organization sources and skipped when nested under sources. |

Passing a directory to `scan` registers it and scans the supplied paths. Reuse the existing kind with `--kind` when passing a previously registered path. With no paths, `scan` visits enabled roots. Incremental scans skip unchanged releases. Use `scan --force` to reclassify unchanged releases. Disconnected roots keep their catalog entries and mark them unavailable. Removing a root forgets its index entries in the database and leaves the files on disk.

In the TUI, press `S` (shown in the footer) to rescan every enabled root in the background while you keep working. Progress appears in the title bar, and the Library and Review tabs refresh when the scan ends. The Home tab shows when the last scan finished. The TUI also starts this scan by itself at launch when the last one is more than `auto_scan_hours` old (12 by default; set it to `0` in `config.toml` to turn this off). Scans only read your folders. The GUI Dashboard has a **Scan all roots** button.

While the TUI is open, it checks for new downloads every `quick_scan_seconds` (60 by default; `0` turns it off). The check lists only the top level of each root, which takes milliseconds, and scans just the entries that are new, were modified since the previous check, held an unfinished download, or were first seen in the last 6 hours (clients that preallocate files fill them in without changing the folder's timestamp). New shows appear in Library or Review within a minute, with a notification. Only full scans mark removed releases as missing. Unchanged releases are cheap in full scans too: their file rows aren't rewritten, so a rescan costs little more than walking the folders.

## Review classifications

AnimeHound combines catalog matches, origin metadata, filename cues, and file composition. Inspect probable and uncertain results in Review, including the reasons and alternate matches. The classifier uses these default thresholds after scoring. Strong policy penalties and composition checks also affect the verdict.

| Class | Meaning |
| --- | --- |
| `anime` | High-confidence match at 0.85 or above, or a user-confirmed anime verdict. |
| `probable` | Confidence from 0.65 up to 0.85. Accepting this verdict promotes it to `anime`. |
| `uncertain` | Confidence from 0.35 up to 0.65, or ambiguous media such as a suspected AMV. |
| `non_anime` | Lower anime confidence or non-video content such as music, software, and documents. |
| `ignored` | Excluded by a rule or marked ignored by the user. |

```sh
animehound review
animehound catalog search "Cowboy Bebop"
animehound review --release 12 --set-anime 42
animehound review --release 13 --set-class non_anime
animehound review --release 14 --confirm
```

A release ID identifies the indexed files or folder. An anime ID identifies a catalog title. Use `--confirm-all-probable` only after checking the probable queue. Corrections are persistent overrides and survive rescans.

Use permanent rules for future matches. Run `animehound rules list`, add a rule with `animehound rules add --level directory --pattern /path/to/exclude --rule-action exclude`, or remove one with `animehound rules remove --id ID`. The GUI offers directory/file, title, glob, and regular expression. The TUI installs a rule for each selected path, using directory or exact file according to the release. The library service additionally supports franchise and category rules. Precedence is exact file, directory prefix, title ID, franchise ID, glob, regular expression, then category. These rules update automatic verdicts. Existing user overrides still take precedence.

Japanese production is positive evidence. Donghua, Korean animation, and anime-inspired Western animation receive penalties by default. Adjust `include_donghua`, `include_korean`, and `include_anime_inspired_western` under `[classification]` and rescan with `--force`. These flags remove classification penalties and also affect recommendation eligibility by origin. `include_coproductions` controls recommendation eligibility for catalog entries marked as co-productions.

With a TMDB key or read token configured and provider networking enabled, the scanner checks eligible video releases whose best catalog match scores below 0.9. It sends the normalized title and optional year. A confident match to live action or non-Japanese animation lowers anime confidence.

> **TUI Review** `a` accept verdict · `n` not anime · `i` ignore · `c` change match · `e` exclusion rule for directory

> **GUI Review** A accept · N not anime · I ignore · C change match · E permanent exclusion · bulk-select with shift/ctrl. User corrections always survive rescans.

## Organize an anime library

Create the destination directory before planning. A dry run saves a plan in SQLite and may create and remove temporary capability probes in the destination. It leaves media unchanged. Review its per-file paths, conflicts, warnings, and extra bytes. Plans select `anime` by default. Use `--include-probable` to include probable releases deliberately.

| Layout | Destination directory |
| --- | --- |
| `preserve` | Preserve release folder or file names without a title template. |
| `title`, `jellyfin` | `{title} ({year})` |
| `franchise` | `{franchise}/{title} ({year})` |
| `format` | `{format}/{title} ({year})` |
| `era` | `{decade}/{title} ({year})` |
| `season` | `{title} ({year})/Season {season}` |

A custom `--template` is relative to the destination. Supported fields are `{title}`, `{english_title}`, `{japanese_title}`, `{romanized_title}`, `{year}`, `{decade}`, `{franchise}`, `{season}`, `{episode}`, `{format}`, `{studio}`, `{resolution}`, `{codec}`, `{release_group}`, `{source}`, `{provider_id}`, and `{release_name}`. Episode data in folders comes from the release name when available. `--rename` opts into destination video naming. For eligible episodes, enable `--rename` and select `--naming jellyfin`, `--naming plex`, or `--naming kodi` to insert a season directory and use season/episode filenames. With the title layout and release subfolders disabled, the result is `Title (Year)/Season NN/Title SNNENN.ext`. The plain convention uses episode numbers. Unidentified releases need the `preserve` layout.

**Media servers.** Point a Plex, Jellyfin, or Emby TV library at the destination folder itself, so each show folder sits at the top of the library. If an existing library is rooted at a parent folder (for example, the torrent folder that contains the destination), the server treats the whole destination as a single show and matches every file to one title. Exclude it from that library: for Plex, add a `.plexignore` containing `anime/*` (the destination folder's name) in the parent folder. Then give the destination its own library.

AnimeHound can maintain that file for you: `animehound plexignore --add /path/to/plex-library-folder`. It keeps a marked block (`# BEGIN AnimeHound` … `# END AnimeHound`) in that folder's `.plexignore` that hides the destination and every raw download whose video files are all already in the organized library (as hardlinks, or as verified copies). Then each show is listed once, in the destination's library. Partly organized or unfinished downloads and anime movies stay visible. The block is rewritten after every apply and rollback, so undoing a plan makes its raw downloads visible again. Lines outside the block are never changed. `--dry-run` shows what would change, and `--remove` stops maintaining a folder. Plex applies the change at its next library scan.

| Strategy | Planner behavior |
| --- | --- |
| `auto` | Hardlink if possible, otherwise reflink if possible, otherwise propose a full copy with a size warning. |
| `hardlink` | Share the source inode on a compatible mount, saving space and preserving the seeding path. |
| `reflink` | Clone with copy-on-write on supported storage. |
| `copy` | Create independent file data using additional space. |
| `symlink` | Point to the original path, which must remain accessible. |
| `move` | Available only when ownership is classified unmanaged. On a different filesystem, the executor copies and verifies before removing the original. |
| `catalog` | Record a catalog-only plan item with no media write. |
| `relocate` | Ask the torrent client to move the entire torrent. This is a separate release-level operation. |

Explicit unsupported link operations are blocked. Partial files or incomplete releases are skipped by the per-file strategy selector. Mixed torrent plans can select anime members and eligible companion files while leaving unrelated content in place.

### Torrent clients and relocation

Configure qBittorrent, Transmission, Deluge, or rTorrent in setup or with `torrents add-client --name NAME --kind KIND --url URL`. Put client passwords under `[torrent_clients.NAME]` in `secrets.toml` or use `--password-stdin`. Each client can map remote path prefixes to local paths with its `path_map` config. The longest matching prefix wins. Torrents you send to qBittorrent from AnimeHound download in sequential order with the first and last pieces first, so you can start watching early. Set `sequential = false` under `[downloads]` in `config.toml` to turn this off. Other clients ignore the setting.

`animehound torrents sync` gets versions, torrent status, paths, and file membership without changing the client. `torrents list` reads that local snapshot. Ownership is managed if the snapshot matches files or a content path. If unmatched and all enabled clients synced successfully within six hours, it is unmanaged. With no fresh successful sync, unmatched `torrent` and `incoming` entries are unknown and direct moves are blocked. The manager treats unmatched `media` and `library` entries as unmanaged even when clients are unconfigured or unreachable.

For relocation, sync first, then preview with `organize --dry-run --strategy relocate --dest /path/to/Anime`. Relocation requires a known complete torrent and blocks torrents identified as mixed. Approve and apply manually. The client receives the mapped destination, then AnimeHound waits for the move and requests a recheck. It verifies completion and the presence of reported files, resumes previously active torrents when appropriate, and refreshes the snapshot. The filesystem journal does not undo client relocation.

### Apply and roll back

```sh
animehound organize --dry-run --dest /path/to/Anime --manifest plan.json
animehound organize --apply --plan-id N --approve-safe
animehound operations --plan-id N
animehound rollback --plan-id N
```

Replace `N` with the reported ID. `--approve-safe` approves pending conflict-free hardlinks, reflinks, symlinks, and catalog items. Use `--approve-all` to include other eligible operations, including copies, moves, and relocation. The CLI asks for confirmation before applying approved items. Use the TUI or GUI to approve selected items. The executor checks source identity and destination safety, journals its intent before writing, and refuses overwrites. Rollback previews eligible entries and checks file identities before undoing them. It leaves changed destinations and other unsafe entries alone. Rollback can also target `--batch`.

A plan is a snapshot of what was scanned when you made it. When later scans find releases the plan would include, the Organize tab says how many and asks you to press `n` for a fresh plan. Your approve and reject decisions carry over.

> **TUI Organize** `n` new plan · `A` approve safe (hardlink/reflink/symlink) · `a` approve selected · `r` reject selected
> `ctrl+x` apply approved (asks to confirm) · `u` rollback this plan · `v` toggle between what's left to do
> (pending, approved, failed; the default) and every item, including done, skipped, blocked and rejected

## Watch incoming downloads

`animehound watch` polls enabled torrent and incoming roots every 120 seconds by default. Use `--once` for one scan tick. The installed systemd timer can run a daily read-only scan. The installed watcher service and timer require explicit enablement.

The default `automation_mode = "manual"` permits scanning when you start the watcher, with automatic organization disabled. `scan_only` also only scans. To enable file operations, configure a mode and an enabled source/destination rule in `config.toml`.

```toml
automation_mode = "auto_hardlink"

[[automation_rules]]
source = "/path/to/downloads"
destination = "/path/to/Anime"
operation = "hardlink"
min_confidence = "confirmed"
require_completed = true
enabled = true
```

The watcher uses the first enabled rule whose source and watched root overlap. It acts on newly stable releases after successive observations with the same signature. Existing releases first seen more than ten minutes ago are treated as already stable on startup. `auto_hardlink` uses hardlink rules only. `auto_nondestructive` allows explicit hardlink, reflink, copy, or symlink rules. The mode named `auto_relocate` is subject to the same four-operation limit. The watcher applies only conflict-free items matching the rule operation. Probable releases require `min_confidence = "probable"`, and incomplete items are blocked. Uncertain items stay in the review flow. There is no automatic move, torrent relocation, or deletion of media.

## Manage, rate, and tag the library

Use `animehound library --search "Bebop"` to find an anime ID or browse Library in the TUI or GUI. The GUI has a cover grid, a table with lazy thumbnails for visible rows, and watch status filtering. Entry details show associated releases and catalog metadata. Organized library copies, typically hardlinks, do not inflate the library release count. Use `animehound rate 42 --rating 8 --status completed --favorite --tag cozy` to add personal signals. For a negative CLI tag, use the equals form, such as `--tag=-gore`. Ratings, favorite status, personal tags, and feedback influence recommendations.

Use `animehound collections` to list smart collections and `animehound collections NAME` to show their titles. The `animehound tags` subcommands are `list`, `add`, `rename`, `merge`, `delete`, `weight`, `group`, and `starter`.

The shortcut labels below match the applications' own help and headers.

> **TUI Global** `1`/`F1` Dashboard · `2`/`F2` Library · `3`/`F3` Review · `4`/`F4` Organize · `5`/`F5` Discover · `6`/`F6` Duplicates · `7`/`F7` History · `8`/`F8` Search · `?` help · `ctrl+p` command palette · `q` quit

> **TUI Lists** `j/k` move · `g/G` top/bottom · `space` select · `ctrl+a` select all visible · `/` search · `esc` clear selection

> **TUI Library** `r` then `1-9`/`0` rate (0 = 10; `r -` clears) · `f` favourite · `w` completed · `p` plan to watch · `d` dropped
> `t` tag selection · `T` negative tag · `x` exclude from training · `enter`/`e` episode picker (`enter` play · `a` play from here · `w` watched · `x` extras) · `o` open folder · `P` play next episode · `y`/`Y` copy title/path
> The status picker also filters favourites, unrated and not-on-disk titles; sort by size on disk to find what eats your drives. Both pickers are remembered.

> **GUI Library** Space/ctrl/shift to multi-select · 1–9,0 rate · F favourite · W completed · P plan · D dropped · T tag · Enter details · O open folder · ctrl+P play next

`animehound probe` fills missing stream metadata for present, complete video files, including codecs and available audio/subtitle languages. Scanning alone derives media hints from filenames. `animehound play ANIME_ID` or the interface shortcuts launch the next unwatched file. The GUI and TUI can use mpv IPC to record a numbered episode at 90% playback while the interface stays open. The CLI launches the player and exits.

Terminal Library and Discover can show catalog cover art via `textual-image`. The renderer supports the Kitty graphics protocol, Sixel, and a Unicode half-cell fallback. Covers clear behind modal dialogs. Set `ANIMEHOUND_TUI_COVERS=halfcell` to force plain half-block covers (any terminal), or `ANIMEHOUND_TUI_TEXT_ONLY=1` before launching the TUI or set `tui_covers = "off"` to disable terminal covers. The GUI and TUI share the cover cache. Set `fetch_artwork = false` to use cached artwork only.

## Discover anime

Press `5` in the TUI. Discover opens with **For you**: rows of picks by theme ("Because you liked …", "You've read the manga", "Under the radar"), each with its synopsis, length, studio, how many people list it, and why it was picked. The menu also has one long list of best matches, quick picks (**tonight**, **short binge**, **movie night**, **surprise me**, **80s & 90s**) and every other mode in plain words.

Press `/` and say what you want in plain words. Commas are optional, `→` finishes the word you are typing, and the line below shows what was understood:

| Type | Get |
| --- | --- |
| `cozy, 90s, no mecha, under 13 eps` | Themes, decades, exclusions and length together. Every theme you type is required. |
| `movie 8+`, `obscure ova` | Formats, a minimum score, how well known it should be. |
| `1994`, `2005+`, `before 2000`, `1990-1995` | Years. |
| `finished`, `ongoing` | Complete stories only, or ones still running. |
| `like Hidamari Sketch` | Titles close to one you name. |

Titles you leave undecided three times rest for 45 days, so `R` keeps bringing new ones. `[` and `]` walk through earlier lists.

### What the picks are based on

Without extra data, picks rest on tags, studios and average scores. Two additions make them much better, and neither tells anybody what you watch, because everyone downloads the same files:

1. **Catalog details** (60 MB, fetched by `C` in the TUI or `animehound catalog update`; on its own: `animehound catalog details`): synopses, real popularity, staff, themes and "if you liked this" links between titles.
2. **The fan model** (built on your machine in about 3 minutes from 0.8 GB of public lists): what people who like the same things as you also like, for anime and manga. Run `uv run scripts/build_fan_model.py` in the source folder.

`animehound backtest` shows how well the result knows you: it hides each title you rated 8 or higher, together with its sequels, and reports where it lands among the whole catalog. [How the scoring was tuned and measured](TESTING.md#recommendation-quality)

Titles the catalog flags as adult are included. Sexual content involving minors is never recommended, and there is no setting for that. [Everything that limits your results](LIMITS.md)


```sh
animehound recommend "cozy, 90s, no mecha, under 13 eps"
animehound recommend "like Hidamari Sketch" --count 25
animehound recommend --mode shelves --count 60
animehound recommend --mode time_machine --year-min 1994 --year-max 1994
animehound recommend --mode more_like --like 42 --count 25 --seed 7
animehound recommend --mode retro --decade 1990 --format TV OVA --min-score 7
animehound recommend --weight community=1.5 --include-tag mystery --exclude-tag gore --save-preset mystery
animehound recommend --preset mystery
animehound profiles --refresh
animehound ask "obscure psychological OVAs from the 1990s"
```

| Modes | Use |
| --- | --- |
| `shelves` | Rows of picks instead of one list: "Because you liked …", "More from <studio>", themes you like, movie night, short binges, OVAs, acclaimed, under the radar, old-school, recent, long runs. Each run reshuffles which rows appear. The TUI's default mode. |
| `seen_sweep` | The most watched anime you haven't marked yet, grouped by decade, one per franchise (its first well-known entry). Mark what you've already seen (`v`, or `r` then a digit to rate it too) so those titles stop coming back and your taste profile gets sharper. |
| `time_machine` | The best unwatched anime of one year, ranked for you and grouped by season. Type a year in the box (TUI/GUI) or pass `--year-min`/`--year-max`. With no year, it picks a year you've barely explored. |
| `taste_gaps` | Themes, studios, decades and formats that are much rarer in what you've seen or own than in what fans of your favourites like, each as an "Under-explored" row. |
| `general` | Rank against your overall taste. |
| `more_like`, `combined` | Start from selected anime or blend several seeds. |
| `hidden_gems`, `deep_cuts`, `obscure_ova` | Favor lesser-known titles, with community signals in deep cuts and a default OVA/ONA/special/movie filter in obscure OVA. |
| `retro` | Explore titles before 2005 unless you supply specific decades. |
| `staff`, `mood` | Favor shared staff/studios or matching mood tags. |
| `experimental`, `roulette`, `contrasting` | Explore unusual titles, randomize ordering, or lean away from familiar tastes. |
| `rediscover`, `complete` | Surface owned unwatched titles or missing entries in familiar franchises. |

Obscurity levels are `any`, `mainstream`, `less_mainstream`, `hidden_gems`, `obscure`, `deep_cuts`, and `extremely_obscure`. They aim for about 600,000, 150,000, 30,000, 4,000, 800 and 100 people listing a title; until the catalog details are imported, popularity is estimated from how many databases know it. Use CLI filters for decades, year ranges, formats, minimum aggregate score, profiles, and inclusion of owned unwatched titles. By default, recommendations screen out titles such as watched, rated, rejected, and hidden-franchise entries. Diversity, set on the CLI from 0 to 1 or as a percentage in the GUI, reduces repetition from similar tags. Franchise deduplication also limits most runs to one installment per franchise.

`--weight SIGNAL=VALUE` overrides a signal weight. Repeat it or the `--include-tag` and `--exclude-tag` filters to supply multiple values. Save and reuse recommendation settings with `--save-preset NAME` and `--preset NAME`.

Open a result for its matching tags or related titles, source IDs, metadata confidence, and possible mismatches. "Fit" is a heuristic score, not a probability. A run can return fewer results when filters or deduplication narrow the candidate pool. `profiles --refresh` groups positive training examples into named taste clusters when enough signals exist. Reuse profile IDs with `recommend --profile ID`. Rating, favorites, and feedback refine the taste model.

Runs and review decisions persist. The TUI opens the latest list; `[` goes back to earlier ones. The GUI can select earlier sessions, filter to unreviewed titles, and name runs. The CLI accepts `recommend --name` and can export a specific run. Use the review undo shortcut for the latest decision in that run.

> **TUI Discover** `y` want to watch · `n` not interested · `v` know it · `r` + digit know it and rate it (1-9, 0 = 10) · `m` / `l` more / less like this · `D` download · `/` filter · `R` new picks · `F` new picks without anything from the last list · `[` / `]` earlier / later lists
> `u` undo · `s` skip · `h` hide the franchise · `x` not anime · `o` web page · `space` select several · `w` watchlist (same as `y`)

> **GUI Recommendations** Rapid review: Y accept · N reject · W watchlist · S skip · H hide franchise · M more like this · L less like this · X not anime · V already watched · O open page · ctrl+Z undo. Scores are heuristic, not probabilities.

Run `animehound embed` with `[ai] enabled = true` and a configured embedding-capable endpoint to build catalog text embeddings for semantic similarity.

`ask` works with a rule-based parser. With `[ai] enabled = true` and an OpenAI-compatible endpoint, it can also ask a model to interpret the query. Suggestions are grounded in catalog IDs and known tags before the local recommender runs. Use `--no-llm` to keep parsing local. The default endpoint is `http://127.0.0.1:11434/v1`. See [provider and endpoint disclosures](SOURCES.md#what-leaves-the-machine).

## Manga mode

Press `M` in the TUI (and `M` again to go back). Manga mode has its own catalog and reading list in a separate database, with the same Discover, filter box, ratings and covers.

1. `C` downloads the catalog from [MangaBaka](https://mangabaka.org) (about 200 MB; 78,000 series after leaving out novels, works rated pornographic, sexual works about children, and titles hardly anybody has rated). Press it again whenever you want newer titles.
2. `I` imports a Mihon, Tachiyomi or Suwayomi backup (`.tachibk`, in Mihon: *Settings → Data and storage → Create backup*). The file is only read. Series count as finished, in progress or paused by comparing what you read with the catalog's chapter count. Import a newer backup at any time; ratings and anything you marked yourself stay.

Picks follow what you read: a long series read to the end counts as a favourite even without a rating. With an empty reading list they follow your anime taste instead. The two media also help each other:

- **Continue after the anime** (manga): "You rated the anime 9/10; season 1 stops at chapter 63 of 161, so continue from 64."
- **You've read the manga** (anime): anime made from manga on your reading list.

The filter box knows manga lengths and formats: `horror, under 50 chapters`, `one-shot 8+`, `like Berserk, no fantasy`. The reading list (`2`) sorts by recently read, most read, or most left to read. Korean and Chinese comics follow the same `include_korean` and `include_donghua` settings as anime.

```sh
animehound manga update
animehound manga import ~/backup.tachibk
animehound --manga recommend "psychological, finished, no romance"
animehound --manga library --sort left
```

Manga mode recommends and keeps track; it does not download or organize manga files. The desktop app has no manga mode yet.

## Search and download

In the TUI, press `8` (or F8) for the **Search** tab. Type a name and press Enter. AnimeHound searches nyaa.si, sukebei.nyaa.si and the XDCC indexes at the same time and lists each source's results as soon as they arrive, nyaa first. Press `ctrl+t` to cycle between both, nyaa only, and XDCC only. The choice is saved as `downloads.search_mode`. When both are searched, the `downloads.search_resolution` word is sent to nyaa only, because XDCC pack names rarely include it. Dimmed rows are releases you already have: a scanned torrent hash, a matching folder or video file name, or an earlier send. Press Enter on a result to get it after a confirmation. A nyaa result goes to your torrent client, and an XDCC pack is downloaded over IRC into `downloads.xdcc_dir`. `ctrl+d` shows progress. The `D` key in Library and Discover opens the same search for the selected show. Torrent results are labelled `nyaa` or `sukebei`; set `downloads.sukebei = false` to search nyaa alone, or change `downloads.sukebei_category` (default `1_1`, Art - Anime). Only the search text is sent to nyaa, sukebei and the XDCC indexes.

Nothing you pick is lost when the torrent client is closed. The pick stays on the downloads list (`ctrl+d`, or `animehound downloads`) as **waiting**. While the TUI or GUI is open, AnimeHound checks every minute and sends waiting torrents once the client is reachable. In the downloads screen, press `a` to send all waiting torrents now, `r` to send the selected one again (also for one the client refused), and `c` to take one off the list. From the CLI, use `animehound downloads --retry` and `animehound downloads --remove ID`.

## Check completeness and duplicates

`animehound completeness --franchises` compares parsed episode numbers with catalog counts and reports related catalog titles you lack. Treat ambiguous numbering and untyped franchise relationships as estimates. The report is per anime entry. The duplicate report compares releases of the same title and groups paths that share an inode. Run `animehound duplicates --physical` to look for separately stored files with matching fingerprints. Candidate size groups start with videos of at least 50 MiB. Add `--full-hash` to verify contents. Duplicate cleanup is report-only.

## Export, import, and back up

- Export `library`, `recommendations`, `plan`, `operations`, `duplicates`, or `missing` as CSV, JSON, Markdown (`md`), text (`txt`), or HTML. Use `--run-id` for a saved recommendation run or `--plan-id` for a specific plan or its operation journal. `collections` exports JSON, `mal` exports XML, and `anilist` exports JSON.
- Run `animehound import list.xml --format mal` or `animehound import list.json --format anilist`. Imports match known provider IDs, skip unknown titles, and set watch status, episode counts, and nonzero scores.
- Run `animehound backup` for a consistent SQLite snapshot. Close other AnimeHound interfaces and stop the watcher before `animehound backup --restore /path/to/snapshot.sqlite3`. Restore first saves the current database to a separate backup.
- Run `animehound export backup -o animehound.tar.gz` to archive the database, existing `config.toml`, and a manifest. The archive excludes credentials and media. Extract its SQLite file before using `backup --restore`.

## Megawan

Megawan is the resident archivist. He lives on the Home tab (and the desktop sidebar), reacts to what the app is doing (sniffing through a scan, excited about new finds, puzzled by empty searches, worried by errors or offline drives, sleepy late at night) and now and then makes a one-line remark. Remarks that mention numbers use your real data. Errors, warnings and confirmations always stay plain.

Turn him off with `show_mascot = false`, keep him but silence the remarks with `mascot_dialogue = false`, or stop all animation with `reduced_motion = true`, either in `config.toml`, in the GUI Settings page, or from the TUI command palette (`ctrl+p`, type "Megawan"). He uses timers only (a blink every few seconds, a nap after ten idle minutes), so he costs no CPU while idle.

## Providers, privacy, and troubleshooting

The offline catalog is the basis for scanning and recommendations. Update it with `C` in the TUI or `animehound catalog update`: new seasons only appear after an update. `animehound enrich --relevant` fetches optional metadata for library titles, rated titles, and recent recommendation candidates. Enrichment never crawls the full catalog because AniList forbids mass collection. `[providers] offline_only = true` disables live provider lookups. Artwork fetching and the optional AI endpoint have independent settings. To seed an offline installation from a local download, run `animehound catalog update --file /path/to/anime-offline-database-minified.json` before setup or scanning. [Sources and privacy](SOURCES.md)

Run `animehound doctor` to check active config and database paths, catalog state, root availability, configured torrent clients, ffprobe, mpv, display, mounts, and any recorded journal recovery. Use `torrents sync` to check actual client connectivity. For stale classifications, check the selected root kind, review overrides, and run `scan --force`. Run `animehound -v recommend` to include mismatch explanations in CLI output. See the log path in the [README](README.md#paths-and-optional-credentials).
