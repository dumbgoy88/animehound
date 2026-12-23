"""Destination path templates and filename sanitization."""

from __future__ import annotations

import re
import string
import unicodedata

PRESETS = {
    "preserve": "",                                   # A: original release names
    "title": "{title} ({year})",                       # B
    "franchise": "{franchise}/{title} ({year})",       # C
    "format": "{format}/{title} ({year})",             # D
    "era": "{decade}/{title} ({year})",                # E
    "season": "{title} ({year})/Season {season}",
    "jellyfin": "{title} ({year})",
}

FORMAT_DIRS = {"TV": "TV", "MOVIE": "Movies", "OVA": "OVA", "ONA": "ONA", "SPECIAL": "Specials",
               "MUSIC": "Music Videos", "UNKNOWN": "Other"}

VARIABLES = ["title", "english_title", "japanese_title", "romanized_title", "year", "decade",
             "franchise", "season", "episode", "format", "studio", "resolution", "codec",
             "release_group", "source", "provider_id", "release_name"]

_WIN_BAD = re.compile(r'[<>:"\\|?*]')
# C0/C1 controls and bidi overrides (a "\u202e" name can disguise its extension)
_CTRL = re.compile(r"[\x00-\x1f\x7f-\x9f\u200e\u200f\u202a-\u202e\u2066-\u2069]")
_RESERVED = {"con", "prn", "aux", "nul", *(f"com{i}" for i in range(1, 10)), *(f"lpt{i}" for i in range(1, 10))}
MAX_COMPONENT_BYTES = 240  # leave room for temp prefixes under the 255-byte limit


def sanitize_component(name: str, *, windows_safe: bool = False, placeholder: str = "_") -> str:
    """Make one path component safe. Keeps Japanese and other Unicode."""
    name = unicodedata.normalize("NFC", str(name))
    name = _CTRL.sub("", name).replace("/", "∕").replace("\x00", "")
    if windows_safe:
        name = _WIN_BAD.sub(placeholder, name)
    name = re.sub(r"\s+", " ", name).strip()
    name = name.strip(" .") if windows_safe else name.strip()
    if name in ("", ".", ".."):
        name = placeholder
    if name.startswith("."):
        name = placeholder + name[1:]  # never create hidden entries
    if windows_safe and name.split(".")[0].lower() in _RESERVED:
        name = placeholder + name
    b = name.encode("utf-8")
    if len(b) > MAX_COMPONENT_BYTES:
        stem, dot, ext = name.rpartition(".")
        if dot and len(ext) <= 8:
            keep = MAX_COMPONENT_BYTES - len(ext.encode()) - 1
            name = stem.encode("utf-8")[:keep].decode("utf-8", "ignore").rstrip() + "." + ext
        else:
            name = b[:MAX_COMPONENT_BYTES].decode("utf-8", "ignore").rstrip()
    return name


class _SafeDict(dict):
    def __missing__(self, key):  # unknown variables render as empty
        return ""


class _Fmt(string.Formatter):
    def format_field(self, value, spec):
        if value in (None, ""):
            return ""
        try:
            return super().format_field(value, spec)
        except (ValueError, TypeError):
            return str(value)


def validate_template(template: str) -> list[str]:
    errs = []
    try:
        fields = [f for _, f, _, _ in string.Formatter().parse(template) if f]
    except ValueError as e:
        return [f"invalid template syntax: {e}"]
    for f in fields:
        base = re.split(r"[.\[!:]", f)[0]
        if base not in VARIABLES:
            errs.append(f"unknown variable {{{base}}}")
        if "." in f or "[" in f:
            errs.append(f"attribute/index access not allowed: {{{f}}}")
    if template.startswith("/"):
        errs.append("template must be relative to the destination")
    if any(p == ".." for p in template.split("/")):
        errs.append("'..' not allowed")
    return errs


def render_template(template: str, values: dict, *, windows_safe: bool = False) -> list[str]:
    """Render to a list of sanitized path components (empty components dropped)."""
    if validate_template(template):
        raise ValueError("; ".join(validate_template(template)))
    out = []
    for part in template.split("/"):
        if not part:
            continue
        rendered = _Fmt().vformat(part, (), _SafeDict(values))
        rendered = re.sub(r"\(\s*\)|\[\s*\]", "", rendered)  # "Title ()" when year unknown
        rendered = re.sub(r"\s{2,}", " ", rendered).strip(" -_")
        if rendered:
            out.append(sanitize_component(rendered, windows_safe=windows_safe))
    return out


def episode_filename(values: dict, ext: str, convention: str) -> str | None:
    """Optional standardized filename (only when renaming is enabled)."""
    title, ep, season = values.get("title"), values.get("episode"), values.get("season")
    season = 1 if season is None else season   # 0 = specials (S00Exx)
    if not title:
        return None
    if values.get("format") == "MOVIE" or ep is None:
        y = f" ({values['year']})" if values.get("year") else ""
        return f"{title}{y}.{ext}"
    e = int(ep) if float(ep).is_integer() else ep
    if convention in ("jellyfin", "plex", "kodi"):
        return f"{title} S{int(season):02d}E{e:02d}.{ext}" if isinstance(e, int) else f"{title} S{int(season):02d}E{e}.{ext}"
    return f"{title} - {e:02d}.{ext}" if isinstance(e, int) else f"{title} - {e}.{ext}"
