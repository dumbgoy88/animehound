"""Title and tag normalization shared by import, matching and dedup."""

from __future__ import annotations

import re
import unicodedata

_PUNCT = re.compile(r"[\s\W_]+", re.UNICODE)
_ROMAJI_FOLDS = [
    (re.compile(r"ou"), "o"), (re.compile(r"oo"), "o"), (re.compile(r"uu"), "u"),
    (re.compile(r"aa"), "a"), (re.compile(r"ii"), "i"), (re.compile(r"ee"), "e"),
]
_ORDINAL_SEASON = re.compile(
    r"\b(?:(\d+)(?:st|nd|rd|th)\s+season|season\s+(\d+)|s(\d+))\b", re.I)
_ROMAN = {"ii": "2", "iii": "3", "iv": "4", "v": "5", "vi": "6"}
_STOP = {"the", "a", "an", "no", "wo", "wa", "ga", "ni", "to", "de"}
_SYMBOLS = {"×": " x ", "☆": " ", "★": " ", "♪": " ", "・": " ", "&": " and ", "@": " at "}


def fold(text: str) -> str:
    """Unicode compatibility fold + lowercase + strip diacritics (keeps CJK)."""
    for k, v in _SYMBOLS.items():
        text = text.replace(k, v)
    text = unicodedata.normalize("NFKC", text).casefold()
    decomposed = unicodedata.normalize("NFKD", text)
    text = "".join(c for c in decomposed if not unicodedata.combining(c))
    return unicodedata.normalize("NFC", text)


def norm_title(title: str) -> str:
    """Canonical matching key: folded, punctuation-free, romaji long vowels folded."""
    t = fold(title)
    t = _PUNCT.sub(" ", t).strip()
    words = []
    for w in t.split():
        if w in _ROMAN:
            w = _ROMAN[w]
        if w.isascii() and w.isalpha():
            for rx, rep in _ROMAJI_FOLDS:
                w = rx.sub(rep, w)
        words.append(w)
    return " ".join(words)


def loose_title(title: str) -> str:
    """Even looser key: stopwords removed and spaces collapsed."""
    words = [w for w in norm_title(title).split() if w not in _STOP]
    return "".join(words)


def season_from_title(title: str) -> int | None:
    m = _ORDINAL_SEASON.search(title)
    if not m:
        return None
    return int(next(g for g in m.groups() if g))


# ---------------------------------------------------------------------------
# Tags
# ---------------------------------------------------------------------------

_TAG_ALIASES = {
    "scifi": "sci-fi", "sciencefiction": "sci-fi", "sciencefiction": "sci-fi",
    "sliceoflife": "slice of life", "schoollife": "school",
    "shonen": "shounen", "shojo": "shoujo", "shonenai": "shounen-ai",
    "shojoai": "shoujo-ai", "bl": "boys' love", "boyslove": "boys' love",
    "yaoi": "boys' love", "yuri": "girls' love", "girlslove": "girls' love",
    "psychological drama": "psychological", "lgbtq+ themes": "lgbtq",
    "cgdct": "cute girls doing cute things", "iyashikei": "iyashikei",
    "furry": "furry", "kemonomimi": "kemonomimi", "anthropomorphism": "anthropomorphic",
    "anthropomorphic": "anthropomorphic", "ova": "ova",
}

# Tags that describe production/meta rather than content. Excluded from taste
# similarity (still stored and filterable).
META_TAGS = {
    "japanese production", "present", "place", "time", "earth", "asia", "japan",
    "manga", "based on a manga", "original work", "multi-anime projects",
    "animation production", "awards", "noitamina", "newtype anime award",
    "short episodes", "shorts", "tv", "ova", "movie", "special", "ona",
    "speculative fiction", "chinese animation", "chinese production",
    "korean animation", "south korean production", "ai used in production",
    "crunchyroll co-production", "bilibili co-production", "funimation co-production",
    "hidive co-production", "sino-japanese co-production", "chinese co-production",
    "korean-japanese co-production", "indie production", "anime game production",
    "viz media co-production", "adult swim co-production", "americas", "united states",
    "past", "future", "fictional world", "alternative past", "alternative present",
    "unknown", "remastered", "based on a light novel", "based on a novel",
    "based on a video game", "based on a visual novel", "based on a web novel",
    "based on a webtoon", "based on a 4-koma manga", "novel", "light novel",
    "visual novel", "video game", "4-koma", "anime influenced", "foreign",
    # low-information / bookkeeping tags (AniDB-style meta)
    "award winning", "plot continuity", "footage reuse", "season", "diva", "male protagonist",
    "female protagonist", "primarily adult cast", "primarily female cast", "primarily male cast",
    "predominantly female cast", "predominantly male cast", "primarily teen cast", "primarily child cast",
    "heterosexual", "urban", "cast", "setting", "themes", "elements", "maintenance tags", "origin",
    "target audience", "technical aspects", "unsorted", "content indicators", "dynamic", "new",
    "censored uncensored version", "cgi", "3d cg animation", "multiple versions", "remake", "sequel",
    "prequel", "spin-off", "recap", "crossover", "collaboration", "advertisement", "promotional",
    "aniplex", "tv anime", "anime original", "manga adaptation", "light novel adaptation",
}

GENRE_TAGS = {
    "action", "adventure", "comedy", "drama", "fantasy", "horror", "mystery",
    "romance", "sci-fi", "slice of life", "sports", "supernatural", "thriller",
    "psychological", "mecha", "music", "ecchi", "mahou shoujo",
}


def norm_tag(tag: str) -> str:
    t = fold(tag).strip()
    t = re.sub(r"\s+", " ", t)
    key = re.sub(r"[\s\-_]+", "", t)
    if t in _TAG_ALIASES:
        return _TAG_ALIASES[t]
    if key in _TAG_ALIASES:
        return _TAG_ALIASES[key]
    return t


def origin_from_tags(tags: list[str]) -> tuple[str | None, bool]:
    """Return (country, is_coproduction) inferred from offline-db tags."""
    s = set(tags)
    co = any("co-production" in t for t in s)
    if s & {"chinese animation", "chinese production", "donghua"}:
        if "sino-japanese co-production" in s:
            return "JP", True
        return "CN", co
    if s & {"korean animation", "south korean production", "north korean production"}:
        if "korean-japanese co-production" in s:
            return "JP", True
        return "KR", co
    if "taiwanese production" in s:
        return "TW", co
    if "japanese production" in s:
        return "JP", co
    if "anime influenced" in s:
        return "WESTERN", co
    if any(t.endswith("-japanese co-production") for t in s):
        return "JP", True
    for t in s:
        if t.endswith(" production") and t.split()[0] in {
            "american", "french", "canadian", "british", "saudi", "thai", "singaporean", "russian"}:
            return t.split()[0][:2].upper(), co
    return None, co
