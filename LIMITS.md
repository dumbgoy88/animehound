# What limits your results

This page lists every place where AnimeHound can leave something out of a list, a search or the recommendations. In the code each one is marked `LIMITS-RESULTS[name]`, so you can find them all with:

```sh
grep -rn "LIMITS-RESULTS" src
```

`tests/test_limits.py` fails when a marker is missing from this page, when a row here has no marker, or when the recommender drops titles without one.

## Safety rules

None. No title is left out because of its content. Titles the catalog flags as adult are included (`include_adult` is on).

## On by default, and you can change it

| Name | What is left out | How to change it |
| --- | --- | --- |
| `origin` | Anime made outside Japan: Chinese, Korean and Western titles are not recommended, and scans trust them less. Japanese co-productions are included. | `include_donghua`, `include_korean`, `include_anime_inspired_western`, `include_coproductions` under `[classification]` in `config.toml` |
| `nyaa-category` | On nyaa, everything outside "Anime - English-translated": raws, other languages, music, live action. | `nyaa_category` under `[downloads]`: `1_0` for all anime, `0_0` for everything |
| `sukebei-category` | On sukebei, everything outside "Art - Anime". | `sukebei_category`: `1_0` for all art, `0_0` for everything; `sukebei = false` skips the site |
| `nyaa-filter` | Nothing, unless you turn it on. | `nyaa_filter`: `1` hides remakes, `2` hides everything not trusted |
| `music` | Music videos in recommendations. | `animehound recommend --format MUSIC` |
| `evidence` | Recommendations with no link to anything you like. | Use the surprise, experimental or on-disk modes |
| `already-known` | Titles you watched, rated, own or already decided on, and other parts of series you know. | `--include-owned`; the "on disk, never watched" and "sequels" modes |
| `list-length` | Rows past the first 25 to 100 in command output, and all but the closest 20 to 40 matches when picking a title from the catalog. | `--limit` |

## Always on

| Name | What is left out | Why |
| --- | --- | --- |
| `first-page` | Search results past the first page of nyaa, sukebei and xdcc.rocks. Narrow the search to reach older releases. | One request per search |
| `malformed` | Search results without a usable torrent hash, or XDCC packs with an unknown network or a broken bot name. | They could not be downloaded |
| `duplicates` | The thinner of two catalog entries for the same title. | It would show up twice |
| `unreleased` | Titles that are not out yet, in recommendations. | Nothing to watch |
| `one-per-franchise` | More than one title per franchise in a list. | Otherwise long series fill it |
| `shelf-pool` | Shelves are cut from the best few hundred matches, and a shelf that would hold fewer than three titles is dropped. | |
| `sweep` | In the seen-it sweep: OVAs and specials, and all but one title per franchise. | |
| `mode-filters` | The obscure OVA mode leaves out TV series; the retro mode leaves out titles from 2005 on. | That is what those modes are for |
| `not-anime` | Downloads that were not recognised as anime are missing from the Library. | They are listed in Review |
| `tmdb-adult` | Adult entries when an unclear file name is checked against TMDB. | Only used to identify files; it hides nothing from you |

## Because you asked

| Name | What is left out |
| --- | --- |
| `your-decisions` | What you rejected, marked as not interesting or not anime, and franchises, tags and folders you hid or excluded. |
| `your-filters` | Whatever the filters you set leave out: years, formats, score, length, tags, "nothing from the last list". |

## Adding a limit

Put `LIMITS-RESULTS[name]: what is left out` above the code and add a row here. A rule based on what a title is about goes under **Safety rules** and says plainly who added it and whether it can be turned off.
