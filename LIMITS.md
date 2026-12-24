# What limits your results

This page lists every place where AnimeHound can leave something out of a list, a search or the recommendations. In the code each one is marked `LIMITS-RESULTS[name]`, so you can find them all with:

```sh
grep -rn "LIMITS-RESULTS" src
```

`tests/test_limits.py` fails when the markers, this page and the switches in `src/animehound/limits.py` don't match, or when the recommender drops titles without a label.

## Turning a limit off

```sh
animehound limits                      # what is on right now
animehound limits off unreleased       # include it from now on
animehound limits off all              # everything that has a switch
animehound limits on unreleased        # back to the default
```

In the TUI, press `ctrl+p` and type `limit`. In `config.toml` the switches are under `[limits]` (`unreleased = false` means nothing is left out by it); those with their own setting are listed below.

## Safety rules

None. No title is left out because of its content. Titles the catalog flags as adult are included (`include_adult` is on).

## With a switch

| Name | What is left out | Notes |
| --- | --- | --- |
| `origin` | Anime made outside Japan: Chinese, Korean and Western titles are not recommended, and scans trust them less. Japanese co-productions are included. | `include_donghua`, `include_korean`, `include_anime_inspired_western` under `[classification]` |
| `nyaa-category` | On nyaa, everything outside "Anime - English-translated": raws, other languages, music, live action. | `nyaa_category` under `[downloads]`; `1_0` is all anime, off is `0_0`, everything |
| `sukebei-category` | On sukebei, everything outside "Art - Anime". | `sukebei_category` under `[downloads]`; off is `0_0`, everything |
| `nyaa-filter` | Nothing, unless you set `nyaa_filter` to `1` (no remakes) or `2` (trusted only). | Off by default |
| `first-page` | Search results past the newest 75 of nyaa and sukebei and the first page of xdcc.rocks. | The sites' feed has no pages. Off, each search is repeated in narrower slices (trusted only, no remakes, each subcategory), which reaches older releases and takes 3 to 12 seconds |
| `unreleased` | Titles that are not out yet, in recommendations. | |
| `duplicates` | The thinner of two catalog entries for the same title. | |
| `already-known` | Recommendations you watched, rated, own or already decided on, and other parts of series you know. | What you rejected stays out |
| `evidence` | Recommendations with no link to anything you like. | |
| `one-per-franchise` | More than one title per franchise in a list. | |
| `music` | Music videos in recommendations. | |
| `shelf-pool` | Shelves that would hold fewer than three titles, and picks past the best few hundred matches. | Off, shelves of any length from the best 2,000; slower |
| `sweep` | In the seen-it sweep: OVAs and specials, and all but one title per franchise. | |
| `not-anime` | Downloads whose match is uncertain are missing from the Library. | They are always listed in Review |
| `list-length` | Rows past the first 25 to 100 in command output, and all but the closest 20 to 40 matches when picking a title. | `--limit` for a single command |
| `tmdb-adult` | Adult entries when an unclear file name is checked against TMDB. | Only used to identify files |

## Without a switch

| Name | What is left out | Why |
| --- | --- | --- |
| `malformed` | Search results without a usable torrent hash, or XDCC packs with an unknown network or a broken bot name. | They cannot be downloaded |
| `mode-filters` | The obscure OVA mode leaves out TV series; the retro mode leaves out titles from 2005 on. | Pick another mode |
| `your-decisions` | What you rejected, marked as not interesting or not anime, and franchises, tags and folders you hid or excluded. | Undo the decision |
| `your-filters` | Whatever the filters you set leave out: years, formats, score, length, tags, "nothing from the last list". | Clear the filter |

## Adding a limit

Put `LIMITS-RESULTS[name]: what is left out` above the code, add the limit to `limits.py` with a switch, and add a row here. A rule based on what a title is about goes under **Safety rules** and says plainly who added it and whether it can be turned off.
