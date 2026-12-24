"""Release filename parsing.

Wraps `anitopy` (MPL-2.0, pure Python; unmaintained upstream but stable) and
repairs its known failure modes:

* titles ending in numbers ("Mob Psycho 100", "Hidamari Sketch x 365") get
  the number misread as an episode -> we emit alternative title candidates
  with the number kept, and let catalog matching pick;
* scene-style names ("Show.Name.S01E01.720p.BluRay.x264-GRP") are flagged
  (a weak non-anime signal) and the year/language words are stripped;
* bare episode files ("01.mkv") inherit the title from parent directories.

Parsing never touches the filesystem.
"""

from __future__ import annotations

import re
from functools import lru_cache
from pathlib import PurePosixPath
from typing import Any

import anitopy
from pydantic import BaseModel, Field

VIDEO_EXT = {"mkv", "mp4", "avi", "m4v", "mov", "wmv", "flv", "webm", "ogm", "ts", "m2ts",
             "mpg", "mpeg", "vob", "rmvb", "rm", "divx", "3gp", "iso"}
SUB_EXT = {"ass", "ssa", "srt", "sub", "idx", "vtt", "sup"}
AUDIO_EXT = {"flac", "mp3", "aac", "m4a", "ogg", "opus", "wav", "ape", "wv", "mka", "alac", "dts", "ac3"}
IMAGE_EXT = {"jpg", "jpeg", "png", "gif", "webp", "bmp", "tif", "tiff"}
ARCHIVE_EXT = {"zip", "rar", "7z", "tar", "gz", "xz", "bz2", "zst", "tgz"}
DOC_EXT = {"pdf", "epub", "mobi", "cbz", "cbr", "doc", "docx", "txt", "nfo", "md", "azw3", "djvu"}
SOFTWARE_EXT = {"exe", "msi", "dmg", "appimage", "deb", "rpm", "apk", "pkg", "bin", "sh", "jar", "dll", "so"}
TORRENT_EXT = {"torrent"}
PARTIAL_SUFFIXES = (".part", ".!qb", ".!ut", ".crdownload", ".incomplete", ".tmp", ".aria2")

_SCENE = re.compile(r"^[\w'&-]+(?:\.[\w'&-]+){3,}$")
_SXXEXX = re.compile(r"\bS(\d{1,2})[ ._-]?E(\d{1,4})(?:[-E](\d{1,4}))?\b", re.I)
_EP_RANGE = re.compile(r"(?<![\w.])(\d{1,4})\s*[-~～]\s*(\d{1,4})(?![\w.])")
_YEAR = re.compile(r"(?<!\d)(19[4-9]\d|20[0-4]\d)(?!\d)")
_ADDON_WORDS = r"(?:OVAs?|OADs?|OAVs?|Extras?|Specials?|SPs?|Movies?|Films?|Bonus)"
_ADDON = re.compile(rf"\+\s*(?:the\s+)?{_ADDON_WORDS}\b", re.I)
_TRAILING_ADDON = re.compile(rf"(?:\s*\+?\s*\b{_ADDON_WORDS}\b)+\s*$", re.I)
_YEAR_LIST = re.compile(r"(?<!\d)(19[4-9]\d|20[0-4]\d)(?:\s*\+\s*(?:19[4-9]\d|20[0-4]\d))+(?!\d)")
_COLLECTION = re.compile(r"\b(complete(?: series| collection)?|collection|batch)\b", re.I)
_BRACKETS = re.compile(r"\[[^\]]*\]|\([^)]*\)|\{[^}]*\}|【[^】]*】")
_TECH = re.compile(
    r"\b(?:\d{3,4}p|\d{3,4}x\d{3,4}|x26[45]|h\.?26[45]|hevc|avc|av1|10.?bit|8.?bit|hi10p?|"
    r"flac|aac|ac3|dts|opus|e-?ac-?3|dual[ -]?audio|multi[ -]?subs?|eng[ -]?subs?|bd(?:rip)?|"
    r"blu-?ray|web(?:-?dl|rip)?|dvd(?:rip)?|remux|batch|complete|uncensored|v\d)\b", re.I)
_SEASON_WORD = re.compile(r"\b(?:season|s)\s*0*(\d{1,2})\b|\b(\d{1,2})(?:st|nd|rd|th)\s+season\b", re.I)
_LANG_WORDS = re.compile(r"\b(?:JAPANESE|ENGLISH|FRENCH|GERMAN|KOREAN|CHINESE|MULTI|DUBBED|SUBBED)\b")
_GENERIC_DIRS = {"season", "seasons", "extras", "extra", "specials", "special", "sp", "ova", "ovas",
                 "bonus", "nced", "ncop", "menu", "menus", "scans", "subs", "subtitles", "fonts",
                 "featurettes", "cd1", "cd2", "disc 1", "disc 2", "bdmv", "stream", "video", "torrents",
                 "downloads", "complete", "completed", "anime", "movies", "tv"}
_EXTRA_DIRS = {"extras", "extra", "bonus", "nced", "ncop", "menu", "menus", "scans", "featurettes",
               "fonts", "creditless", "pv", "cm", "trailers"}
# folders holding bonus material: "Extra Sp", "NC OP ED", "Bonus Disc", "Omake"...
_EXTRA_DIR_RE = re.compile(r"\b(?:extras?|bonus(?:es)?|omake|tokuten|creditless|featurettes|nc\s*(?:op|ed)s?|"
                           r"ncop|nced|non[\s-]?credit)\b|^nc$", re.I)
# files named like bonus material: "Show - Extra #1", "Bonus 02", "NCOP1"
_EXTRA_FILE_RE = re.compile(r"\b(?:extra|bonus|omake)\s*#?\s*\d+\b|\bnc(?:op|ed)\s*\d*\b|\bcreditless\b", re.I)
# folders of specials/OVAs inside a release: their episode numbers are not the main
# series' (Specials/Ep01 is not episode 1), so they get season 0
_SPECIAL_DIR_RE = re.compile(r"(?:^|[\s_.\-\[(&+])(?:specials?|sps?|ovas?|oads?|oavs?)(?:$|[\s_.\-\])&+])", re.I)


def file_kind(name: str) -> str:
    low = name.lower()
    if low.endswith(PARTIAL_SUFFIXES):
        inner = low
        for suf in PARTIAL_SUFFIXES:
            if inner.endswith(suf):
                inner = inner[: -len(suf)]
        return file_kind(inner) if "." in inner else "other"
    ext = low.rsplit(".", 1)[-1] if "." in low else ""
    for kind, exts in (("video", VIDEO_EXT), ("subtitle", SUB_EXT), ("audio", AUDIO_EXT),
                       ("image", IMAGE_EXT), ("archive", ARCHIVE_EXT), ("document", DOC_EXT),
                       ("software", SOFTWARE_EXT), ("torrent", TORRENT_EXT)):
        if ext in exts:
            return kind
    return "other"


def is_partial(name: str) -> bool:
    return name.lower().endswith(PARTIAL_SUFFIXES)


class ParsedRelease(BaseModel):
    raw: str
    title: str | None = None
    title_candidates: list[str] = Field(default_factory=list)
    episode: float | None = None
    episode_end: float | None = None
    season: int | None = None
    year: int | None = None
    group: str | None = None
    resolution: str | None = None
    video_codec: str | None = None
    audio: str | None = None
    source: str | None = None        # BD / WEB / DVD / TV
    version: int | None = None
    format_hint: str | None = None   # MOVIE OVA ONA SPECIAL TV MUSIC
    is_batch: bool = False
    is_collection: bool = False      # "Complete", "+ OVA", "2006+2009+Movie": anchored on the main series
    is_scene_style: bool = False
    is_extra: bool = False           # NCOP/NCED/menus/extras directory
    has_bracket_group: bool = False
    has_japanese: bool = False
    language_words: list[str] = Field(default_factory=list)
    checksum: str | None = None


def _first(v: Any) -> Any:
    if isinstance(v, list):
        return v[0] if v else None
    return v


def _num(v: Any) -> float | None:
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def _clean_title(t: str) -> str:
    t = _BRACKETS.sub(" ", t)
    t = _TECH.sub(" ", t)
    t = _LANG_WORDS.sub(" ", t)
    t = re.sub(r"[._]+", " ", t)
    t = re.sub(r"\s+-\s*$", "", t)
    t = re.sub(r"\s{2,}", " ", t).strip(" -_.~")
    return t


_JP = re.compile(r"[぀-ヿ一-鿿]")


def parse_name(name: str, *, is_dir: bool = False) -> ParsedRelease:
    """Parse a single file or directory name (no path separators)."""
    stem = name
    try:
        data = anitopy.parse(name, options={"parse_file_name": not is_dir}) or {}
    except Exception:  # anitopy can choke on odd input; degrade gracefully
        data = {}
    pr = ParsedRelease(raw=name)
    pr.group = data.get("release_group")
    pr.has_bracket_group = bool(re.match(r"^\s*[\[【]", name))
    pr.resolution = _first(data.get("video_resolution"))
    vt = data.get("video_term")
    vt = vt if isinstance(vt, list) else [vt] if vt else []
    for term in vt:
        if re.search(r"265|hevc", term, re.I):
            pr.video_codec = "HEVC"
        elif re.search(r"264|avc", term, re.I) and not pr.video_codec:
            pr.video_codec = "AVC"
        elif re.search(r"av1", term, re.I):
            pr.video_codec = "AV1"
    pr.audio = _first(data.get("audio_term"))
    src = _first(data.get("source"))
    if src:
        s = src.lower()
        pr.source = ("BD" if "b" in s[:2] or "blu" in s else "WEB" if "web" in s
                     else "DVD" if "dvd" in s else "TV" if s in {"tv", "hdtv", "tvrip"} else src)
    pr.version = int(data["release_version"]) if str(data.get("release_version", "")).isdigit() else None
    pr.checksum = data.get("file_checksum")
    atype = _first(data.get("anime_type"))
    if atype:
        a = atype.upper()
        pr.format_hint = ("MOVIE" if a in {"MOVIE", "GEKIJOUBAN", "FILM"} else
                          "OVA" if a in {"OVA", "OAV", "OAD"} else
                          "ONA" if a == "ONA" else "SPECIAL" if a in {"SP", "SPECIAL", "SPECIALS"} else
                          "MUSIC" if a in {"PV", "MV", "AMV"} else None)
        if a in {"NCOP", "NCED", "OP", "ED", "OPENING", "ENDING", "PREVIEW", "MENU", "CM", "PV"}:
            pr.is_extra = True
    rel = data.get("release_information")
    rel_l = [rel] if isinstance(rel, str) else rel or []
    pr.is_batch = any(str(r).lower() in {"batch", "complete", "completed"} for r in rel_l)

    pr.is_scene_style = bool(_SCENE.match(stem.rsplit(".", 1)[0] if not is_dir else stem)) \
        and not pr.has_bracket_group
    pr.language_words = sorted({m.group(0).upper() for m in _LANG_WORDS.finditer(name)})
    pr.has_japanese = bool(_JP.search(name))

    year = data.get("anime_year")
    if year and str(year).isdigit():
        pr.year = int(year)
    season = _first(data.get("anime_season"))
    if season and str(season).isdigit():
        pr.season = int(season)

    ep = data.get("episode_number")
    if isinstance(ep, list) and len(ep) >= 2:
        pr.episode, pr.episode_end = _num(ep[0]), _num(ep[-1])
        if not is_dir or (pr.episode_end or 0) > (pr.episode or 0):
            pr.is_batch = pr.is_batch or is_dir
        # "Nanaka 6-17 01 [crc]": the range belongs to the title, the number after it is the episode
        own = None if is_dir else re.search(r"\d+-\d+[\s_]+(?:-[\s_]*)?(\d{2})(?:v\d)?[\s_]*(?:[\[(]|\.\w+$|$)", name)
        if own:
            pr.episode, pr.episode_end = float(own.group(1)), None
    else:
        pr.episode = _num(ep)

    m = _SXXEXX.search(name)
    if m:
        pr.season = int(m.group(1))
        pr.episode = float(m.group(2))
        if m.group(3):
            pr.episode_end = float(m.group(3))

    title = data.get("anime_title") or ""
    cands: list[str] = []
    if pr.is_scene_style and not title:
        title = name
    if title:
        t = _clean_title(title)
        if pr.is_scene_style:
            # "Shoplifters 2018 JAPANESE" -> title + year
            ym = _YEAR.search(t)
            if ym and ym.start() > 0:
                pr.year = pr.year or int(ym.group(1))
                t = t[: ym.start()].strip()
        cands.append(t)
    # Trailing-number repair: "Mob Psycho" + episode 100 in a directory name,
    # or "Hidamari Sketch x" + 365.
    if pr.episode is not None and title and (is_dir or title.rstrip().endswith((" x", " X", "×"))):
        ep_s = data.get("episode_number")
        ep_s = ep_s if isinstance(ep_s, str) else None
        if ep_s:
            cands.insert(0 if title.rstrip().endswith((" x", " X", "×")) else len(cands),
                         f"{_clean_title(title)} {ep_s.lstrip('0') or '0'}")
            if is_dir and not pr.is_batch:
                pr.episode = None
    # Generic fallback: strip bracketed tags and tech tokens from the raw name.
    raw_clean = _clean_title(re.sub(r"\.[A-Za-z0-9]{2,4}$", "", name) if not is_dir else name)
    if pr.is_scene_style:
        raw_clean = re.sub(r"\s*-[A-Za-z0-9]+$", "", raw_clean)
    raw_clean = _EP_RANGE.sub(" ", raw_clean)
    raw_clean = _SXXEXX.sub(" ", raw_clean)
    raw_clean = re.sub(r"\s+-\s+\d{1,4}(?:v\d)?\s*$", "", raw_clean)
    raw_clean = _YEAR.sub(" ", raw_clean) if pr.year else raw_clean
    raw_clean = re.sub(r"\s{2,}", " ", raw_clean).strip(" -")
    if raw_clean and raw_clean not in cands:
        cands.append(raw_clean)
    # Title variants split on common separators (subtitle after " - " / ":").
    for c in list(cands):
        for sep in (" - ", ": ", " ~ "):
            if sep in c:
                head = c.split(sep)[0].strip()
                if len(head) >= 3 and head not in cands:
                    cands.append(head)
    sm = _SEASON_WORD.search(" ".join(cands))
    if sm and pr.season is None:
        pr.season = int(next(g for g in sm.groups() if g))
    # "Show S01-S10", "Show S02" (directory names): season ranges are not part of the title
    sr = re.search(r"\bS(\d{1,2})\s*[-–]\s*S(\d{1,2})\b", name, re.I)
    if sr:
        pr.season = pr.season or int(sr.group(1))
        pr.is_batch = True
    cands = [re.sub(r"\s*\bS\d{1,2}(?:\s*[-–]\s*S\d{1,2})?$", "", c, flags=re.I).strip() for c in cands]
    if pr.year is None:  # "(1968-)", "(1971- 360p ...)", "(1968-2003)"
        ym = re.search(r"\((19[4-9]\d|20[0-4]\d)\s*[-–]", name)
        if ym:
            pr.year = int(ym.group(1))
    # Collections: "Show + OVA", "Show (Ep 01-12 + Extras)", "Show 2006+2009+Movie", "(Complete)".
    # The add-ons are not part of the title and must not turn the release into an OVA/movie.
    addon = bool(_ADDON.search(name))
    ylist = _YEAR_LIST.search(name)
    if addon or ylist or _COLLECTION.search(name):
        pr.is_batch = pr.is_batch or is_dir
        pr.is_collection = True
    if ylist:
        pr.year = int(ylist.group(1))
    if addon or ylist:
        cands = [_TRAILING_ADDON.sub("", _YEAR_LIST.sub(" ", c)).strip(" -+") for c in cands]
        cands = [re.sub(r"\s*\bS\d{1,2}(?:\s*[-–]\s*S\d{1,2})?$", "", c, flags=re.I).strip() for c in cands]
        cands = [c for c in cands if not _TRAILING_ADDON.search(c)] or cands
        if pr.format_hint in ("OVA", "SPECIAL", "MOVIE"):
            pr.format_hint = None
    cands = [c for c in dict.fromkeys(c.strip() for c in cands) if c and not c.isdigit()]
    pr.title_candidates = cands
    pr.title = cands[0] if cands else None
    if pr.title and re.search(r"\b(movie|gekijouban|the movie|film)\b", pr.title, re.I):
        pr.format_hint = pr.format_hint or "MOVIE"
    if pr.title and re.search(r"\b(OVA|OAV|OAD)\b", pr.title):
        pr.format_hint = pr.format_hint or "OVA"
    if re.search(r"\bAMV\b", name):
        pr.format_hint = "MUSIC"
    return pr


def parse_path(rel_path: str | PurePosixPath, *, is_dir: bool = False) -> ParsedRelease:
    """Cached wrapper: returns a fresh copy (callers may mutate it)."""
    return _parse_path_cached(str(rel_path), is_dir).model_copy(deep=True)


@lru_cache(maxsize=65536)
def _parse_path_cached(rel_path: str, is_dir: bool) -> ParsedRelease:
    return _parse_path(rel_path, is_dir=is_dir)


def _parse_path(rel_path: str | PurePosixPath, *, is_dir: bool = False) -> ParsedRelease:
    """Parse a path relative to a library root, using directory context.

    The deepest component is parsed first; missing title/season/year fall
    back to parent directories (skipping generic names like "Season 1").
    """
    parts = list(PurePosixPath(str(rel_path)).parts)
    if not parts:
        return ParsedRelease(raw="")
    leaf_name = parts[-1]
    while is_partial(leaf_name):
        leaf_name = leaf_name[: leaf_name.rfind(".")]
    leaf = parse_name(leaf_name, is_dir=is_dir)
    parents = [p for p in reversed(parts[:-1])]
    if (any(p.lower() in _EXTRA_DIRS or _EXTRA_DIR_RE.search(p) for p in parents)
            or (not is_dir and _EXTRA_FILE_RE.search(leaf_name))):
        leaf.is_extra = True
    elif leaf.season is None and not is_dir and any(_SPECIAL_DIR_RE.search(p) for p in parents):
        leaf.season = 0
    leaf_has_title = bool(leaf.title) and not re.fullmatch(
        r"(?:e?p?\s*\d+(?:v\d)?|episode\s*\d+|第?\d+[話话])", leaf.title, re.I)
    for p in parents:
        low = p.lower().strip()
        sm = re.fullmatch(r"(?:season|s)\s*0*(\d{1,2})", low)
        if sm:
            leaf.season = int(sm.group(1)) if leaf.season is None else leaf.season
            continue
        if low in _GENERIC_DIRS:
            continue
        pp = parse_name(p, is_dir=True)
        leaf.year = leaf.year or pp.year
        leaf.group = leaf.group or pp.group
        leaf.source = leaf.source or pp.source
        leaf.resolution = leaf.resolution or pp.resolution
        leaf.has_japanese = leaf.has_japanese or pp.has_japanese
        if pp.season and leaf.season is None:
            leaf.season = pp.season
        if not leaf_has_title:
            leaf.title_candidates = pp.title_candidates + [
                c for c in leaf.title_candidates if c not in pp.title_candidates]
            leaf.title = pp.title
            leaf.format_hint = leaf.format_hint or pp.format_hint
            leaf_has_title = bool(pp.title)
        else:
            # parent titles are useful secondary candidates
            for c in pp.title_candidates:
                if c not in leaf.title_candidates:
                    leaf.title_candidates.append(c)
    if not leaf_has_title and leaf.title and re.fullmatch(r"\d+(?:v\d)?", leaf.title):
        # "01.mkv" alone -> the number is an episode, not a title
        leaf.episode = leaf.episode or float(re.match(r"\d+", leaf.title).group(0))
        leaf.title_candidates = [c for c in leaf.title_candidates if c != leaf.title]
        leaf.title = leaf.title_candidates[0] if leaf.title_candidates else None
    if leaf.title and leaf.title.isdigit() and leaf.episode is None:
        leaf.episode = float(leaf.title)
    return leaf
