# Sources, dependencies, and privacy

## Offline catalog

AnimeHound imports the **anime-offline-database**, started by manami-project. The original repository was archived in July 2026; AnimeHound now reads [cedya77's continuation](https://github.com/cedya77/anime-offline-database), which was seeded from the final release and publishes weekly. The database is licensed under ODbL 1.0, and rights in the individual contents are licensed under DbCL 1.0. Keep the source and license attribution when sharing the database or derived catalog data, and follow the ODbL notice and share-alike requirements where applicable. [Original dataset](https://github.com/manami-project/anime-offline-database) · [License and attribution terms](https://github.com/manami-project/anime-offline-database/blob/master/LICENSE)

The importer downloads the minified release JSON from GitHub or reads a local copy. It imports titles and synonyms, recognized provider IDs, anime formats, episode counts, release status and seasons, durations in seconds, aggregate scores, artwork URLs, tags, studios, producers, and related-title links. Origin, metadata confidence, franchise groups, and fallback popularity are derived locally.

Recognized IDs include AniDB, AniList, Anime-Planet, AnimeCountdown, Anime News Network (ANN), aniSearch, Kitsu, LiveChart, MyAnimeList, SIMKL, and Notify. AniDB, Anime-Planet, and ANN IDs come from this catalog without direct API calls. AniDB's HTTP API requires client registration and can ban aggressive traffic. Anime-Planet has no suitable open API for this use. ANN offers a limited XML encyclopedia API with attribution and request limits, and AnimeHound has no direct ANN integration. Wikidata is a roadmap idea. [AniDB HTTP API](https://wiki.anidb.net/w/HTTP_API_Definition) · [ANN Encyclopedia API](https://www.animenewsnetwork.com/encyclopedia/api.php)

## Datasets

All of these are public files that are the same for everybody, so downloading them says nothing about your library. They are for personal, non-commercial use.

| Dataset | Used for | License |
| --- | --- | --- |
| [Anime Dataset 2025](https://www.kaggle.com/datasets/neelagiriaditya/anime-dataset-jan-1917-to-oct-2025) by Aditya Ratan, collected from MyAnimeList | Synopses, member counts, themes, staff and fan recommendations (`catalog/details.py`). The files with user profiles, ratings and favourites are not downloaded. | CC BY-NC-SA 4.0 |
| [Largest MyAnimeList User Dataset You'll Ever Find](https://www.kaggle.com/datasets/dousitekounarundarou/largest-myanimelist-user-dataset-youll-ever-find) | Input of `scripts/build_fan_model.py`. Only user, title, status and score are read; user names become salted hashes in memory and are never stored, and the profile file is not touched. The result holds title-to-title weights only. | CC BY-NC-SA 4.0 |
| [MangaBaka](https://mangabaka.org) database, merging AniList, Anime-Planet, Kitsu, MangaUpdates, MyAnimeList and Shikimori | The manga catalog (`manga/catalog.py`). | CC BY-NC-SA 4.0 for MangaBaka's own data; each source's terms for the rest |

The fan model uses EASE: H. Steck, *Embarrassingly Shallow Autoencoders for Sparse Data*, WWW 2019. [Paper](https://arxiv.org/abs/1905.03375)

## Online metadata

| Provider | Role |
| --- | --- |
| AniList GraphQL | Enrich known IDs with metadata such as popularity, tags, synopses, staff, and community recommendations. The provider module also supports manual title lookup. |
| Jikan v4 | Unofficial MyAnimeList API for anime details and recommendations by MAL ID. [Jikan API](https://docs.api.jikan.moe/) |
| MyAnimeList v2 | Official metadata API, enabled in the default enrichment set when a client ID is configured. [MAL API v2](https://myanimelist.net/apiconfig/references/api/v2) |
| Kitsu | Anime details by numeric Kitsu ID. Disabled by default and available through explicit provider selection in code. [Kitsu API docs](https://kitsu.docs.apiary.io/) |
| TMDB v3 | Optional movie/TV lookup for eligible video releases with catalog scores below 0.9 when credentials are configured. A confident live-action or non-Japanese animation match lowers anime confidence. [TMDB developer documentation](https://developer.themoviedb.org/docs/faq) |

AniList forbids mass collection. `animehound enrich --relevant` targets library titles, rated titles, and recent recommendation candidates. The CLI also accepts explicit IDs. Enrichment never crawls the full catalog. AnimeHound batches up to 50 IDs per AniList request and limits that provider to 30 requests per minute. AniList documents a regular limit of 90 per minute and a temporary degraded limit of 30. [AniList terms](https://docs.anilist.co/guide/terms-of-use) · [AniList rate limits](https://docs.anilist.co/guide/rate-limiting)

> This product uses the TMDB API but is not endorsed or certified by TMDB.

## What leaves the machine

| Destination | Data sent when that feature runs |
| --- | --- |
| GitHub release hosting | A request for the public offline catalog download. |
| Kaggle (and its Google storage) | Requests for the public dataset files above. |
| MangaBaka | Requests for the public manga catalog download, and for cover images of the manga you look at. |
| AniList | AniList anime IDs for metadata, or a normalized title for manual search, in GraphQL variables. |
| Jikan | MAL anime IDs for details and recommendations. |
| Kitsu | Kitsu anime IDs for details. |
| MyAnimeList API | Numeric MAL anime IDs and the configured MAL client ID in the request header. |
| TMDB | A normalized title, optional year, and the configured API key or read token when checking a weak catalog match. |
| Artwork hosts | HTTPS requests to the selected catalog image URLs. |
| Configured torrent client | Connection and authentication data and torrent identifiers for queries. An explicitly applied relocation also sends the client-side destination and action requests. |
| OpenAI-compatible AI endpoint | The query text and parser prompt for AI-assisted `ask`, plus an optional bearer key. When `animehound embed` runs with `ai.enabled`, it sends catalog text such as titles, tags, synopses, and related titles. |
| Browser link destinations | Provider page URLs opened at the user's request, such as a MAL title page. |

Public metadata lookups send identifiers and search terms. Media files, ratings, tags, your reading list and imported Mihon backups are stored locally by AnimeHound and never sent. Rules-based `ask`, scans against an existing catalog, and recommendation scoring can run locally. Set `[providers] offline_only = true` to disable provider networking, and control artwork, AI, torrent endpoints, and the initial catalog download independently.

## Cover artwork

The GUI and TUI share the cover cache in `library/artwork.py`, ported from the author's manga_maintainer project. Downloads require public HTTPS, with DNS checks and validation on every redirect. The cache enforces an image MIME allowlist and a 3 MiB download cap, guards against decompression bombs and excessive pixel counts, stores normalized PNG thumbnails, evicts least-recently-used data above 256 MiB, and applies a cooldown to failed fetches. Set `fetch_artwork = false` to use locally cached covers only.

## Python dependencies

Runtime requirements are declared in `pyproject.toml`. Pillow and Rich are installed transitively. The lockfile records the resolved dependencies.

| Package | License | Use |
| --- | --- | --- |
| anitopy | MPL-2.0 | Anime release filename parsing. The long-standing upstream parser has little maintenance activity, and AnimeHound uses the stable 2.1.1-era interface. [PyPI release history](https://pypi.org/project/anitopy/#history) |
| rapidfuzz | MIT | Fuzzy title matching. |
| textual | MIT | Terminal interface. |
| textual-image | LGPL-3.0-or-later | Terminal cover art. |
| PySide6 Essentials | LGPL-3.0 with GPL alternatives | Qt desktop interface. |
| pydantic | MIT | Settings and data validation. |
| httpx | BSD-3-Clause | HTTP requests and API clients. |
| numpy, scipy | BSD-3-Clause for the projects | Numeric ranking and sparse feature matrices. NumPy's wheel also lists bundled component licenses. |
| platformdirs | MIT | XDG application paths. |
| tomli-w | MIT | TOML writing. |
| Pillow | MIT-CMU, historically identified as HPND | Image processing for terminal artwork. |
| Rich | MIT | Console output and tables. |
| uv_build | MIT or Apache-2.0 | Build backend. [uv-build package](https://pypi.org/project/uv-build/) |
| pytest, pytest-asyncio, respx | MIT, Apache-2.0, and BSD-3-Clause, respectively | Development test dependencies. |

## External tools

- `ffprobe` from FFmpeg reads video, audio, and subtitle metadata when you run `animehound probe`. FFmpeg licensing depends on the build. [FFmpeg legal information](https://ffmpeg.org/legal.html)
- `mpv` is the default player. The interactive interfaces can use its local IPC socket for episode progress. [mpv](https://mpv.io/)
- `xdg-open` from xdg-utils opens local folders in the desktop file manager. [xdg-utils](https://www.freedesktop.org/wiki/Software/xdg-utils/)
- `uv` installs the Python project, and systemd user units optionally run scheduled scans and the watcher. [uv](https://docs.astral.sh/uv/) · [systemd](https://systemd.io/)
