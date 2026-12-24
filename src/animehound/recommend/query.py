"""Turn what you type into the Discover box into recommendation filters.

    cozy, 90s, no mecha, under 13 eps
    movie, 8+, hidden gems
    like Hidamari Sketch, -school

Plain rules, no AI: a word is a decade, a format, a length, a score, a level of
fame, a title after "like", or a theme from the catalog's own tags. Words that
mean nothing here are reported back instead of being silently dropped.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Callable

from rapidfuzz import fuzz, process

from ..catalog.normalize import norm_tag
from .safety import CHILD_CHARACTER_TAGS

ANIME_FORMATS = {"movie": "MOVIE", "movies": "MOVIE", "film": "MOVIE", "films": "MOVIE", "ova": "OVA", "ovas": "OVA",
                 "oav": "OVA", "ona": "ONA", "onas": "ONA", "special": "SPECIAL", "specials": "SPECIAL", "tv": "TV"}
MANGA_FORMATS = {"one-shot": "ONE_SHOT", "one-shots": "ONE_SHOT", "oneshot": "ONE_SHOT", "oneshots": "ONE_SHOT",
                 "manhwa": "MANHWA", "manhua": "MANHUA", "manga": "MANGA"}
FAME = {"famous": "mainstream", "popular": "mainstream", "mainstream": "mainstream", "well known": "mainstream",
        "lesser known": "less_mainstream", "hidden gem": "hidden_gems", "hidden gems": "hidden_gems",
        "obscure": "obscure", "deep cut": "deep_cuts", "deep cuts": "deep_cuts", "very obscure": "extremely_obscure"}
# everyday words -> catalog tags (those the catalog doesn't know are dropped)
MOODS = {"funny": ["comedy", "gag humor"], "dark": ["psychological", "tragedy", "dark fantasy"],
         "disturbing": ["psychological", "horror", "gore"], "cozy": ["iyashikei", "slice of life"],
         "cosy": ["iyashikei", "slice of life"], "relaxing": ["iyashikei"], "healing": ["iyashikei"],
         "cute": ["cute girls doing cute things", "moe"], "cute girls": ["cute girls doing cute things"], "weird": ["surreal", "avant garde", "absurdist humour"],
         "sad": ["tragedy"], "scary": ["horror"], "gay": ["boys' love"], "lesbian": ["girls' love"],
         "romantic": ["romance"], "animals": ["animals", "anthropomorphic", "pets"], "food": ["gourmet", "cooking"]}
# LIMITS-RESULTS[mood-words]: cozy, relaxing and healing leave out horror, thrillers, gore, tragedy and war
# a mood also says what it is not: one stray "slice of life" tag doesn't make a thriller cozy
MOOD_NOT = dict.fromkeys(("cozy", "cosy", "relaxing", "healing"),
                         ["horror", "thriller", "psychological", "gore", "tragedy", "suspense", "violence", "war"])
_NOISE = {"anime", "manga", "with", "and", "a", "an", "the", "some", "something", "show", "shows", "series", "that", "is", "from",
          "in", "of", "or", "but", "please", "find", "me", "eps", "episodes", "chapters", "more", "good"}
_YEAR = r"((?:19|20)\d{2})"


@dataclass
class Request:
    """RecParams overrides plus what to tell the user about how the text was read."""
    params: dict = field(default_factory=dict)
    seeds: list[int] = field(default_factory=list)
    understood: list[str] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)


def parse(text: str, tags: dict[str, int], find_title: Callable[[str], tuple[int, str] | None] | None = None,
          medium: str = "anime", *, mood_words: bool = True) -> Request:
    """``tags``: the catalog's normalized tag names (``Features.tag_norm_col``). ``mood_words``: see limits.py."""
    r = Request()
    formats = dict(MANGA_FORMATS if medium == "manga" else ANIME_FORMATS)
    unit = "chapters" if medium == "manga" else "episodes"
    for part in re.split(r"[,|;\n]+", text):
        part = part.strip()
        if part:
            _part(part, r, tags, formats, unit, find_title, mood_words)
    p = r.params
    for k in ("mood_tags", "exclude_tags", "formats", "exclude_formats", "decades"):
        if k in p:
            p[k] = list(dict.fromkeys(p[k]))
    return r


def _part(part: str, r: Request, tags: dict[str, int], formats: dict[str, str], unit: str, find_title,
          mood_words: bool) -> None:
    p, s = r.params, " " + part.lower() + " "

    def take(rx: str) -> re.Match | None:
        nonlocal s
        m = re.search(rx, s)
        if m:
            s = s[:m.start()] + " " + s[m.end():]
        return m

    m = re.search(r"^\s*(?:something |more )?(?:like|similar to)\s+(.+?)\s*$", part, re.I)
    if m and find_title:
        hit = find_title(m.group(1))
        if hit:
            r.seeds.append(hit[0])
            r.understood.append(f"like {hit[1]}")
        else:
            r.problems.append(f"no title like “{m.group(1)}”")
        return
    if m := take(r"\s#?(\d{1,3}|\d{5,8})\s(?!\s*(?:ep|chap|min|\+))"):
        r.seeds.append(int(m.group(1)))
        r.understood.append(f"like #{m.group(1)}")
        return
    if m := take(rf"\s{_YEAR}\s*(?:-|–|to|until)\s*{_YEAR}\s"):
        p["year_min"], p["year_max"] = sorted((int(m.group(1)), int(m.group(2))))
        r.understood.append(f"{p['year_min']}–{p['year_max']}")
    if m := take(rf"\s(?:before|until|<=?)\s*{_YEAR}\s"):
        p["year_max"] = int(m.group(1)) - 1
        r.understood.append(f"before {m.group(1)}")
    if m := take(rf"\s(?:(?:after|since|from|>=?)\s*{_YEAR}|{_YEAR}\s*\+)\s"):
        p["year_min"] = int(m.group(1) or m.group(2))
        r.understood.append(f"{p['year_min']} or later")
    while m := take(r"\s(?:the )?((?:19|20)?\d0)'?s\s"):
        d = int(m.group(1))
        p.setdefault("decades", []).append(d if d > 100 else 1900 + d if d >= 50 else 2000 + d)
        r.understood.append(f"{p['decades'][-1]}s")
    if m := take(rf"\s{_YEAR}\s"):
        y = int(m.group(1))
        if y % 10 == 0:
            p.setdefault("decades", []).append(y)
            r.understood.append(f"{y}s")
        else:
            p["year_min"] = p["year_max"] = y
            r.understood.append(str(y))
    count = r"(\d{1,4})\s*(?:eps?|episodes?|chaps?|chapters?)"
    if m := take(rf"\s(?:under|below|up to|at most|max|less than|<=?|≤)\s*{count}\.?(?: or (?:less|fewer))?\s") \
            or take(rf"\s{count}\.?(?: or (?:less|fewer)| max)\s"):
        p["max_episodes"] = int(m.group(1))
        r.understood.append(f"up to {m.group(1)} {unit}")
    if m := take(rf"\s(?:over|at least|min|more than|>=?|≥)\s*{count}\.?\s") or take(r"\s(\d{1,4})\+\s*(?:eps?|episodes?|chaps?|chapters?)\s"):
        p["min_episodes"] = int(m.group(1))
        r.understood.append(f"at least {m.group(1)} {unit}")
    if m := take(r"\s(?:score|rated|rating)?\s*(?:over|above|>=?|≥)?\s*([5-9](?:\.\d)?)\s*(?:\+|or (?:better|higher)|/10)\s") \
            or take(r"\s(?:score|rated|rating)\s*(?:over|above|>=?|≥)?\s*([5-9](?:\.\d)?)\s"):
        p["min_score"] = float(m.group(1))
        r.understood.append(f"scored {m.group(1)}+")
    if take(r"\s(?:no adult|sfw|not adult|no hentai)\s"):
        p["include_adult"] = False
        r.understood.append("no adult titles")
    if take(r"\s(?:finished|completed?|ended)\s"):
        p["status"] = "FINISHED"
        r.understood.append("finished")
    elif take(r"\s(?:ongoing|running|airing|releasing)\s"):
        p["status"] = "ONGOING"
        r.understood.append("still running")
    for phrase in sorted(FAME, key=len, reverse=True):
        if take(rf"\s(?:not |non-?)?{re.escape(phrase)}\s"):
            p["obscurity"] = FAME[phrase]
            r.understood.append(FAME[phrase].replace("_", " "))
            break
    short, long = (30, 100) if unit == "chapters" else (13, 40)
    if not {"max_episodes", "min_episodes"} & set(p):
        if take(r"\sshort\s"):
            p["max_episodes"] = short
            r.understood.append(f"up to {short} {unit}")
        elif take(r"\slong\s"):
            p["min_episodes"] = long
            r.understood.append(f"at least {long} {unit}")

    negate = False
    words = [w for w in re.findall(r"-?[^\s()\"“”]+", s)]
    i = 0
    while i < len(words):
        w = words[i]
        if w in ("no", "not", "without", "except", "minus"):
            negate = True
            i += 1
            continue
        if w.startswith("-") and len(w) > 1:
            negate, w = True, w[1:]
            words[i] = w
        if w in _NOISE and not negate:
            i += 1
            continue
        if w in formats:
            p.setdefault("exclude_formats" if negate else "formats", []).append(formats[w])
            r.understood.append(("no " if negate else "") + formats[w].replace("_", "-").lower())
            i += 1
            negate = False
            continue
        for n in range(min(5, len(words) - i), 0, -1):
            phrase = " ".join(words[i:i + n]).strip(".!?")
            found = _tags(phrase, tags)
            if found:
                p.setdefault("exclude_tags" if negate else "mood_tags", []).extend(found)
                if not negate:
                    p.setdefault("tag_groups", []).append(found)
                    unwanted = [t for t in MOOD_NOT.get(phrase, ()) if t in tags and mood_words]
                    if unwanted:
                        p.setdefault("exclude_tags", []).extend(unwanted)
                r.understood.append(("no " if negate else "") + phrase)
                i += n
                break
        else:
            guess = _nearest(w, tags)
            if guess:
                p.setdefault("exclude_tags" if negate else "mood_tags", []).append(guess)
                if not negate:
                    p.setdefault("tag_groups", []).append([guess])
                r.problems.append(f"“{w}” read as “{guess}”")
            else:
                r.problems.append(f"“{w}” isn't a theme here")
            i += 1
        negate = False


def _tags(phrase: str, tags: dict[str, int]) -> list[str]:
    n = norm_tag(phrase)
    known = [t for t in MOODS.get(phrase, ()) if norm_tag(t) in tags]
    if n in tags:
        return [n]
    if known:
        return known
    for alt in (n + "s", n.rstrip("s"), n.replace("-", " "), n.replace(" ", "-")):
        if alt in tags:
            return [alt]
    return []


def _nearest(word: str, tags: dict[str, int]) -> str | None:
    if len(word) < 4:
        return None
    # LIMITS-RESULTS[safety-child-taste]: safety rule by Claude, no switch: child-character tags are not offered as a typo fix
    hit = process.extractOne(norm_tag(word), [t for t in tags if t not in CHILD_CHARACTER_TAGS], scorer=fuzz.ratio, score_cutoff=82)
    return hit[0] if hit else None


def vocabulary(F) -> list[str]:
    """Words worth completing, most common first."""
    import numpy as np
    freq = np.asarray((F.X > 0).sum(axis=0)).ravel()
    # LIMITS-RESULTS[safety-child-taste]: safety rule by Claude, no switch: nor completed while typing
    skip = F.no_theme if F.no_theme is not None else np.zeros(len(freq), dtype=bool)
    tags = sorted((t for t, c in F.tag_norm_col.items() if not skip[c] and freq[c] >= 5), key=lambda t: -freq[F.tag_norm_col[t]])
    words = list(MANGA_FORMATS if F.medium == "manga" else ANIME_FORMATS) + list(MOODS) + list(FAME) + ["finished", "ongoing"]
    return list(dict.fromkeys(tags[:60] + words + tags[60:]))


def complete(text: str, names: list[str]) -> str | None:
    """Finish the word being typed: "surreal, coz" -> "surreal, cozy". ``names`` best first."""
    m = re.search(r"([^,|;]*)$", text)
    raw = m.group(1).lstrip() if m else ""
    word = re.sub(r"^(?:-|no |not |without )", "", raw.lower())
    if len(word) < 2:
        return None
    hit = next((n for n in names if n.startswith(word) and n != word), None)
    return text + hit[len(word):] if hit else None


__all__ = ["Request", "complete", "parse", "vocabulary"]
