"""Anime / non-anime classification.

Combines independent evidence into a heuristic confidence:

* catalog match quality (title similarity + year/format/season agreement)
* production origin of the matched entry (JP vs CN/KR/western, per policy)
* release-naming conventions (fansub brackets, CRC32, known groups,
  Japanese script) vs scene conventions (dotted names, -GROUP suffix,
  language words like JAPANESE that usually indicate live action)
* file composition (no video -> music/software/documents)
* ambiguity between top candidates from different franchises

User corrections and permanent rules always win and are applied by the
caller via :func:`apply_rules` before automatic classification.
"""

from __future__ import annotations

import fnmatch
import math
import re
from dataclasses import dataclass, field
from typing import Iterable

from ..config import ClassificationPolicy
from ..catalog.match import MatchCandidate
from ..parsing import ParsedRelease

ANIME, PROBABLE, UNCERTAIN, NON_ANIME, IGNORED = "anime", "probable", "uncertain", "non_anime", "ignored"
CLASSES = (ANIME, PROBABLE, UNCERTAIN, NON_ANIME, IGNORED)

KNOWN_FANSUB_GROUPS = {
    "subsplease", "erai-raws", "horriblesubs", "judas", "commie", "gg", "doki", "coalgirls",
    "thora", "utw", "mezashite", "chihiro", "kametsu", "beatrice-raws", "reinforce", "vcb-studio",
    "asw", "ember", "yameii", "anime time", "dameshiki", "kawaiika-raws", "ohys-raws",
    "leopard-raws", "nc-raws", "lilith-raws", "sallysubs", "tsundere-raws", "moozzi2", "snow-raws",
    "exiled-destiny", "golumpa", "tenrai-sensei", "smol", "underwater", "fff", "kaleido-subs",
    "asakura", "a-l", "cbm", "dragon-releases", "dmonhiro", "nep_blanc", "kosaka", "eila",
    "anime-koi", "underwater-ffff", "gjm", "mtbb", "scy", "sxales", "beatrice", "hi10", "kh",
    "lostyears", "aergia", "arid", "okay-subs", "sokudo", "neko-raws", "pas", "mysteria",
}

_LIVE_ACTION_WORDS = {"JAPANESE", "KOREAN", "CHINESE"}

# Streaming sources / tags that (almost) only carry anime. Matched as whole tokens.
_ANIME_SOURCES = re.compile(r"(?<![A-Za-z])(CR|ADN|BILI|B-Global|HIDI|HIDIVE|FUNi|FUNIMATION|ABEMA)"
                            r"(?=[ ._\])-]+WEB|[ ._])", re.I)
_JPN_AUDIO = re.compile(r"(?<![A-Za-z])JPN(?![A-Za-z])")
# scene groups that release (nearly) only anime
_ANIME_SCENE_GROUPS = {"yurasuka", "iahd", "anihls", "animekaizoku", "smol", "dkb", "hr-sr", "kawaiika",
                       "hi10", "ctr", "anime-time", "aniflix"}
# general movie/TV groups: a weak catalog match with one of these is usually not anime
_WESTERN_GROUPS = re.compile(r"\b(YTS(?:\.[A-Z]{2,3})?|YIFY|RARBG|PSA|Pahe(?:\.in)?|ShAaNiG|GalaxyRG|TGx|EZTVx?)\b",
                             re.I)
_SCENE_GROUP = re.compile(r"-([A-Za-z0-9]+)(?:\.(?:mkv|mp4|avi|m2ts))?$", re.I)


@dataclass
class ReleaseFacts:
    """Everything the classifier needs to know about one release."""
    path: str
    name: str
    parsed: ParsedRelease
    video_count: int = 0
    audio_count: int = 0
    software_count: int = 0
    document_count: int = 0
    image_count: int = 0
    archive_count: int = 0
    total_files: int = 0
    partial_count: int = 0


@dataclass
class Classification:
    cls: str
    confidence: float
    anime_id: int | None
    category: str
    reasons: list[str] = field(default_factory=list)
    candidates: list[dict] = field(default_factory=list)


def _sigmoid(x: float) -> float:
    return 1 / (1 + math.exp(-x))


def composition_category(f: ReleaseFacts) -> str | None:
    """Category decided purely by file types, or None if video is present."""
    if f.video_count > 0:
        # Games / visual novels ship cutscene videos next to executables and
        # thousands of assets: a few videos don't make it an anime release.
        assets = f.audio_count + f.image_count + f.document_count
        if f.software_count >= 3 and f.video_count <= f.software_count and assets > 20 * f.video_count:
            return "software"
        return None
    counts = {"music": f.audio_count, "software": f.software_count,
              "document": f.document_count, "image": f.image_count, "archive": f.archive_count}
    best = max(counts, key=counts.get)
    return best if counts[best] else "other"


# 話 is the counter Japanese uses for TV anime episodes (Chinese releases say 集)
_JP_EPISODE = re.compile(r"第\s*[0-9０-９一二三四五六七八九十百]+\s*話|(?<![0-9])[0-9０-９]{1,4}話")


def classify(facts: ReleaseFacts, matches: list[MatchCandidate],
             meta: dict[int, dict], policy: ClassificationPolicy,
             extra: list[tuple[float, str]] | None = None) -> Classification:
    """``meta`` maps anime_id -> {origin_country, franchise_id, format}."""
    reasons: list[str] = []
    pr = facts.parsed
    cand_dump = [{"anime_id": m.anime_id, "score": round(m.score, 3), "title": m.title,
                  "year": m.year, "format": m.format} for m in matches[:5]]

    comp = composition_category(facts)
    if comp is not None:
        return Classification(NON_ANIME, 0.95, None, comp,
                              [f"no video files ({comp} content)" if facts.video_count == 0 else
                               f"software/game: {facts.software_count} programs and {facts.video_count} "
                               f"cutscene-like videos among many assets"], cand_dump)

    score = 0.0
    top = matches[0] if matches else None
    s = top.score if top else 0.0
    if s >= 0.95:
        score += 2.2
    elif s >= 0.85:
        score += 1.4
    elif s >= 0.75:
        score += 0.6
    else:
        score -= 0.6
        reasons.append("no convincing catalog match")
    if top and s >= 0.75:
        reasons.append(f"matches '{top.title}' ({top.year or '?'}, {top.format}) score {s:.2f}")

    category = "anime"
    origin = meta.get(top.anime_id, {}).get("origin_country") if top and s >= 0.75 else None
    if origin == "JP":
        score += 0.8
        reasons.append("Japanese production")
    elif origin == "CN":
        category = "donghua"
        # LIMITS-RESULTS[origin]: lowers the confidence of anime made outside Japan (also below)
        if not policy.include_donghua:
            score -= 3.0
            reasons.append("Chinese animation (excluded by policy)")
    elif origin in ("KR",):
        category = "korean_animation"
        if not policy.include_korean:
            score -= 3.0
            reasons.append("Korean animation (excluded by policy)")
    elif origin == "WESTERN":
        category = "western_animation"
        if not policy.include_anime_inspired_western:
            score -= 3.2
            reasons.append("anime-influenced Western animation (excluded by policy)")
    elif origin:
        category = "foreign_animation"
        score -= 1.5
        reasons.append(f"production origin {origin}")

    group = (pr.group or "").lower()
    if pr.has_bracket_group:
        score += 0.5
        reasons.append("fansub-style [group] prefix")
    if group in KNOWN_FANSUB_GROUPS:
        score += 0.8
        reasons.append(f"known anime release group '{pr.group}'")
    if pr.checksum:
        score += 0.4
    if pr.has_japanese:
        score += 0.5
        reasons.append("Japanese script in name")
    if _JP_EPISODE.search(facts.name):
        score += 0.6
        reasons.append("Japanese episode counter (第N話 / N話)")
    if pr.is_scene_style:
        score -= 0.8
        reasons.append("scene-style naming (common for non-anime)")
    raw = facts.name
    scene_group = (_SCENE_GROUP.search(raw).group(1).lower() if _SCENE_GROUP.search(raw) else "")
    if _ANIME_SOURCES.search(raw) or _JPN_AUDIO.search(raw):
        score += 1.2
        reasons.append("anime streaming source / Japanese audio tag (CR, ADN, BILI, HIDIVE, JPN…)")
    elif scene_group in _ANIME_SCENE_GROUPS or group in _ANIME_SCENE_GROUPS:
        score += 1.0
        reasons.append(f"anime-focused release group '{scene_group or group}'")
    if _WESTERN_GROUPS.search(raw) and s < 0.97:
        score -= 1.2
        reasons.append("general movie/TV release group (YTS, RARBG…)")
    lw = set(pr.language_words) & _LIVE_ACTION_WORDS
    if lw:
        score -= 0.7
        reasons.append(f"language tag {','.join(sorted(lw))} (typical of live action)")
        if category == "anime" and s < 0.85:
            category = "live_action"
    if pr.format_hint == "MUSIC" and s < 0.85:
        category = "amv"
        reasons.append("looks like an AMV / music video")
    if len(matches) >= 2 and top:
        second = matches[1]
        f1 = meta.get(top.anime_id, {}).get("franchise_id")
        f2 = meta.get(second.anime_id, {}).get("franchise_id")
        if top.score - second.score < 0.03 and f1 != f2:
            score -= 0.6
            reasons.append(f"ambiguous with '{second.title}'")

    for w, why in extra or []:
        score += w
        reasons.append(why)
        if w < 0 and category == "anime":
            category = "live_action" if "live" in why else "western_animation" if "outside Japan" in why else category
    conf = _sigmoid(score - 1.2)
    if conf >= policy.confirmed_threshold:
        cls = ANIME
    elif conf >= policy.probable_threshold:
        cls = PROBABLE
    elif conf >= policy.uncertain_threshold or category == "amv":
        cls = UNCERTAIN
    else:
        cls = NON_ANIME
        if category == "anime":
            category = "live_action" if lw else "unknown"
    if cls == NON_ANIME:
        conf = 1 - conf  # confidence in the non-anime verdict
    anime_id = top.anime_id if top and cls in (ANIME, PROBABLE, UNCERTAIN) and s >= 0.75 else None
    if facts.partial_count and facts.partial_count >= facts.video_count:
        reasons.append("download incomplete")
    return Classification(cls, round(conf, 3), anime_id, category, reasons, cand_dump)


# ---------------------------------------------------------------------------
# Permanent rules
# ---------------------------------------------------------------------------

@dataclass
class Rule:
    level: str
    pattern: str
    action: str


# LIMITS-RESULTS[your-decisions]: exclusion rules you added in Review or with `animehound rules`
def rule_applies(rule: Rule, path: str, anime_id: int | None, franchise_id: int | None,
                 category: str | None) -> bool:
    lvl, pat = rule.level, rule.pattern
    if lvl == "file":
        return path == pat
    if lvl == "directory":
        p = pat.rstrip("/")
        return path == p or path.startswith(p + "/")
    if lvl == "glob":
        return fnmatch.fnmatchcase(path, pat) or fnmatch.fnmatchcase(path.rsplit("/", 1)[-1], pat)
    if lvl == "regex":
        try:
            return re.search(pat, path) is not None
        except re.error:
            return False
    if lvl == "title":
        return anime_id is not None and str(anime_id) == pat
    if lvl == "franchise":
        return franchise_id is not None and str(franchise_id) == pat
    if lvl == "category":
        return category == pat
    return False


def apply_rules(rules: Iterable[Rule], c: Classification, path: str,
                franchise_id: int | None) -> Classification:
    """Apply permanent rules (most specific level first). Returns a new verdict."""
    order = {"file": 0, "directory": 1, "title": 2, "franchise": 3, "glob": 4, "regex": 5, "category": 6}
    for r in sorted(rules, key=lambda r: order.get(r.level, 9)):
        if rule_applies(r, path, c.anime_id, franchise_id, c.category):
            if r.action == "exclude":
                return Classification(IGNORED, 1.0, c.anime_id, c.category,
                                      [f"excluded by {r.level} rule '{r.pattern}'"] + c.reasons, c.candidates)
            if r.action == "force_non_anime":
                return Classification(NON_ANIME, 1.0, None, c.category,
                                      [f"non-anime by {r.level} rule '{r.pattern}'"] + c.reasons, c.candidates)
            if r.action == "force_anime":
                return Classification(ANIME, max(c.confidence, 0.9), c.anime_id, "anime",
                                      [f"anime by {r.level} rule '{r.pattern}'"] + c.reasons, c.candidates)
    return c
