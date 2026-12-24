"""Every limit on what you get to see, and its off switch.

LIMITS.md explains them, a ``LIMITS-RESULTS`` comment marks each one in the code, and
``tests/test_limits.py`` keeps the three in step. Switch them with
``animehound limits off NAME``, in the TUI's command palette (ctrl+p, type
"limit"), or in ``config.toml``.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from .config import Settings


@dataclass(frozen=True)
class Limit:
    name: str
    what: str                                             # what is left out while it is on
    off: dict[str, Any] = field(default_factory=dict)     # setting -> value that turns it off (empty: no switch)
    fixed: str = ""                                       # why there is no switch
    note: str = ""                                        # what else to do after switching


def _switch(name: str, what: str, note: str = "") -> Limit:
    return Limit(name, what, {f"limits.{name.replace('-', '_')}": False}, note=note)


_SAFETY = "safety rule by Claude, no switch"
_MANGA = "takes effect with the next manga catalog update (C in manga mode)"


LIMITS: tuple[Limit, ...] = (
    Limit("safety-minors", "explicit titles tagged with children or school-age characters, and titles that sexualize "
                           "children, in every recommendation", fixed=_SAFETY),
    Limit("safety-child-terms", "titles with any sexual content when you ask for child characters", fixed=_SAFETY),
    Limit("safety-child-taste", "child-character tags as a taste, reason or suggestion", fixed=_SAFETY),
    Limit("safety-manga-children", "sexual works tagged with child characters, in the manga catalog", fixed=_SAFETY),
    Limit("manga-pornographic", "works rated pornographic, in the manga catalog", fixed=_SAFETY),
    Limit("origin", "anime made outside Japan (recommendations; scans trust it less)",
          {"classification.include_donghua": True, "classification.include_korean": True,
           "classification.include_anime_inspired_western": True}),
    Limit("nyaa-category", "nyaa results outside Anime - English-translated", {"downloads.nyaa_category": "0_0"}),
    Limit("sukebei-category", "sukebei results outside Art - Anime", {"downloads.sukebei_category": "0_0"}),
    Limit("nyaa-filter", "remakes, or everything not trusted, when you set it", {"downloads.nyaa_filter": 0}),
    _switch("first-page", "torrent and XDCC results past the first page"),
    _switch("unreleased", "titles that are not out yet, in recommendations"),
    _switch("duplicates", "extra catalog entries for a show that is already listed under another name"),
    _switch("already-known", "recommendations you watched, rated, own or decided on, and other parts of series you know"),
    _switch("evidence", "recommendations with no link to anything you like"),
    _switch("one-per-franchise", "more than one title per franchise in a list"),
    _switch("resting", "titles you left undecided three times in 45 days"),
    _switch("mood-words", "horror, thrillers and the like when you type cozy, relaxing or healing"),
    _switch("music", "music videos in recommendations"),
    _switch("shelf-pool", "shelves with fewer than 3 titles, and picks past the best few hundred"),
    _switch("sweep", "OVAs, specials and further titles of a franchise in the seen-it sweep"),
    _switch("not-anime", "downloads whose match is uncertain, in the Library"),
    _switch("list-length", "rows past the first 25 to 100 in command output, and distant matches when picking a title"),
    _switch("tmdb-adult", "adult entries when a file name is checked against TMDB"),
    _switch("manga-types", "light novels and other non-comics, in the manga catalog", _MANGA),
    _switch("manga-min-ratings", "manga hardly anybody has rated", _MANGA),
    Limit("malformed", "search results that cannot be downloaded", fixed="they have no usable torrent hash, network or bot"),
    Limit("mode-filters", "what the obscure OVA and retro modes are not about", fixed="pick another mode"),
    Limit("your-decisions", "what you rejected, hid or excluded", fixed="undo the decision itself"),
    Limit("your-filters", "what your own filters leave out", fixed="clear the filter"),
)
BY_NAME = {x.name: x for x in LIMITS}


def _get(settings: Settings, path: str) -> Any:
    group, key = path.split(".")
    return getattr(getattr(settings, group), key)


def state(settings: Settings, limit: Limit) -> str:
    """"on", "off", "custom" (some of its settings changed), or "always" when it has no switch."""
    if not limit.off:
        return "always"
    if all(_get(settings, p) == v for p, v in limit.off.items()):
        return "off"
    default = Settings()
    return "on" if all(_get(settings, p) == _get(default, p) for p in limit.off) else "custom"


def switch(settings: Settings, name: str, on: bool) -> bool:
    """Turn one limit on (back to its default) or off. False when it has no switch. Save the settings afterwards."""
    limit = BY_NAME[name]
    default = Settings()
    for path, off in limit.off.items():
        group, key = path.split(".")
        setattr(getattr(settings, group), key, _get(default, path) if on else off)
    return bool(limit.off)


__all__ = ["BY_NAME", "LIMITS", "Limit", "state", "switch"]
