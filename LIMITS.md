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

These were added by Claude, the AI assistant that wrote this code. They have **no switch**.

| Name | What is left out | How much |
| --- | --- | --- |
| `safety-minors` | Explicit titles tagged with children or school-age characters, and titles that sexualize children, from every recommendation mode. The exact tags are in `recommend/safety.py`. | 347 of 41,537 anime and 2,342 of 77,776 manga |
| `safety-child-terms` | The words "lolicon", "shotacon" and "toddlercon" are ignored in the filter box. Asking for child characters ("loli", "shota", "elementary school" …) returns no title with any sexual content, including ecchi. | Per search |
| `safety-child-taste` | Child-character tags never count as part of your taste and are not shown as a reason, shelf, typo fix or suggestion. | 6 tags |
| `safety-manga-children` | Sexual works tagged with child characters are not imported into the manga catalog. | At import |
| `manga-pornographic` | Works rated pornographic are not imported into the manga catalog, whatever they are about, because their tags are not reliable enough to tell which involve minors. | About 70,800 of MangaBaka's 310,000 entries |

These rules apply to recommendations and manga mode only. They do not touch the torrent and XDCC search, scanning, organizing or your Library. Other anime the catalog flags as adult is included (1,794 titles).

## With a switch

| Name | What is left out | Notes |
| --- | --- | --- |
| `origin` | Anime made outside Japan: Chinese, Korean and Western titles are not recommended, and scans trust them less. Japanese co-productions are included. | `include_donghua`, `include_korean`, `include_anime_inspired_western` under `[classification]` |
| `nyaa-category` | On nyaa, everything outside "Anime - English-translated": raws, other languages, music, live action. | `nyaa_category` under `[downloads]`; `1_0` is all anime, off is `0_0`, everything |
| `sukebei-category` | On sukebei, everything outside "Art - Anime". | `sukebei_category` under `[downloads]`; off is `0_0`, everything |
| `nyaa-filter` | Nothing, unless you set `nyaa_filter` to `1` (no remakes) or `2` (trusted only). | Off by default |
| `first-page` | Search results past the newest 75 of nyaa and sukebei and the first page of xdcc.rocks. | The sites' feed has no pages. Off, each search is repeated in narrower slices (trusted only, no remakes, each subcategory), which reaches older releases and takes 3 to 12 seconds |
| `unreleased` | Titles that are not out yet, in recommendations. | |
| `duplicates` | Extra catalog entries for a show that is already listed, usually under its English name: about 4,100 of 42,800. | The entry that stays has the ratings, notes and releases of all of them |
| `already-known` | Recommendations you watched, rated, own or already decided on, and other parts of series you know. | What you rejected stays out |
| `evidence` | Recommendations with no link to anything you like. | |
| `one-per-franchise` | More than one title per franchise in a list. | |
| `resting` | Titles you left undecided three times in 45 days (twice in the seen-it sweep). | |
| `mood-words` | Typing "cozy", "relaxing" or "healing" also leaves out horror, thrillers, gore, tragedy and war, because one stray tag would let them in. | |
| `music` | Music videos in recommendations. | |
| `shelf-pool` | Shelves that would hold fewer than three titles, and picks past the best few hundred matches. | Off, shelves of any length from the best 2,000; slower |
| `sweep` | In the seen-it sweep: OVAs and specials, and all but one title per franchise. | |
| `not-anime` | Downloads whose match is uncertain are missing from the Library. | They are always listed in Review |
| `list-length` | Rows past the first 25 to 100 in command output, and all but the closest 20 to 40 matches when picking a title. | `--limit` for a single command |
| `tmdb-adult` | Adult entries when an unclear file name is checked against TMDB. | Only used to identify files |
| `manga-types` | Light novels and other non-comics in the manga catalog. | Update the manga catalog after switching (`C` in manga mode) |
| `manga-min-ratings` | Manga fewer than 5 people have rated (1 for the last two years), unless they are on your list. | As above; the catalog gets about 2.5 times bigger |

## Without a switch

| Name | What is left out | Why |
| --- | --- | --- |
| `malformed` | Search results without a usable torrent hash, or XDCC packs with an unknown network or a broken bot name. | They cannot be downloaded |
| `mode-filters` | The obscure OVA mode leaves out TV series; the retro mode leaves out titles from 2005 on. | Pick another mode |
| `your-decisions` | What you rejected, marked as not interesting or not anime, and franchises, tags and folders you hid or excluded. | Undo the decision |
| `your-filters` | Whatever the filters you set leave out: years, formats, score, length, themes, finished or running, "nothing from the last list". | Clear the filter |

## Adding a limit

Put `LIMITS-RESULTS[name]: what is left out` above the code, add the limit to `limits.py` with a switch, and add a row here. A rule based on what a title is about goes under **Safety rules** and says plainly who added it and whether it can be turned off.
