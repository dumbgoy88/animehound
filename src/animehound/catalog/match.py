"""Title matching engine: parsed release -> ranked catalog candidates."""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from rapidfuzz import fuzz

from ..db import Database
from ..parsing import ParsedRelease
from .normalize import _STOP, loose_title, norm_title


@dataclass
class MatchCandidate:
    anime_id: int
    score: float
    title: str
    matched_title: str
    reasons: list[str] = field(default_factory=list)
    year: int | None = None
    format: str | None = None


_NUM = re.compile(r"\b(\d{1,2})\b")


def _fts_query(norm: str, mode: str) -> str | None:
    toks = [t for t in norm.split() if t]
    content = [t for t in toks if t not in _STOP and t not in ("of", "season", "movie", "the")]
    if content:
        toks = content  # stopwords make FTS ranking slow and add no recall
    if not toks:
        return None
    quoted = ['"' + t.replace('"', '') + '"' for t in toks]
    if mode == "and":
        return " AND ".join(q + ("*" if i == len(quoted) - 1 else "") for i, q in enumerate(quoted))
    return " OR ".join(quoted)


class TitleMatcher:
    def __init__(self, db: Database):
        self.db = db
        self._titles_cache: dict[int, list[tuple[str, str]]] = {}
        self._meta_cache: dict[int, dict] = {}

    def _titles(self, aid: int) -> list[tuple[str, str, str]]:
        t = self._titles_cache.get(aid)
        if t is None:
            t = [(r["title"], r["norm"], "".join(w for w in r["norm"].split() if w not in _STOP))
                 for r in self.db.query("SELECT title, norm FROM anime_titles WHERE anime_id=?", (aid,))]
            if len(self._titles_cache) > 50000:
                self._titles_cache.clear()
            self._titles_cache[aid] = t
        return t

    def _meta(self, aid: int) -> dict:
        m = self._meta_cache.get(aid)
        if m is None:
            r = self.db.one("SELECT id, title, year, format, episodes, popularity_rank, duplicate_of FROM anime "
                            "WHERE id=?", (aid,))
            m = dict(r) if r else {}
            self._meta_cache[aid] = m
        return m

    def _retrieve(self, norm: str, limit: int = 40) -> set[int]:
        ids: set[int] = {r[0] for r in self.db.query(
            "SELECT anime_id FROM anime_titles WHERE norm=?", (norm,))}
        if len(ids) < 5:
            for mode in ("and", "or"):
                if mode == "or" and (len(ids) >= 3 or len(norm.split()) < 2):
                    break
                q = _fts_query(norm, mode)
                if not q:
                    break
                try:
                    rows = self.db.query(
                        "SELECT anime_id FROM anime_titles_fts WHERE anime_titles_fts MATCH ? "
                        "ORDER BY rank LIMIT ?", (q, limit))
                except Exception:
                    rows = []
                ids.update(int(r[0]) for r in rows)
                if len(ids) >= 5:
                    break
        if len(ids) < 3 and norm and not norm.isascii():
            prefix = norm[:2]
            ids.update(r[0] for r in self.db.query(
                "SELECT DISTINCT anime_id FROM anime_titles WHERE norm >= ? AND norm < ? LIMIT 200",
                (prefix, prefix + "\U0010ffff")))
        return ids

    def match(self, pr: ParsedRelease, limit: int = 8) -> list[MatchCandidate]:
        cands = [c for c in pr.title_candidates[:5] if c]
        if not cands:
            return []
        scored: dict[int, MatchCandidate] = {}
        for ci, cand in enumerate(cands):
            n = norm_title(cand)
            if not n:
                continue
            lo = loose_title(cand)
            cand_penalty = 0.03 * ci  # later candidates are less trustworthy
            for aid in self._retrieve(n, max(40, limit)):
                best, best_t = 0.0, ""
                for title, tn, tl in self._titles(aid):
                    if tn == n:
                        s = 1.0
                    elif tl == lo and lo:
                        s = 0.97
                    else:
                        s = max(fuzz.ratio(n, tn), 0.95 * fuzz.token_sort_ratio(n, tn)) / 100
                        # penalize matching only a prefix of a much longer title
                        if len(tn) > len(n) * 1.6:
                            s *= 0.9
                    if s > best:
                        best, best_t = s, title
                if best < 0.55:
                    continue
                meta = self._meta(aid)
                if meta.get("duplicate_of"):  # thin duplicate -> report the canonical entry
                    aid = meta["duplicate_of"]
                    meta = self._meta(aid)
                score, reasons = best - cand_penalty, [f"title '{best_t}' ~ '{cand}' ({best:.2f})"]
                score, reasons = self._adjust(pr, meta, best_t, score, reasons)
                prev = scored.get(aid)
                if prev is None or score > prev.score:
                    scored[aid] = MatchCandidate(aid, score, meta.get("title", ""), best_t, reasons,
                                                 meta.get("year"), meta.get("format"))
        out = sorted(scored.values(), key=lambda c: (-round(c.score, 3), c.year or 9999, c.anime_id))
        return out[:limit]

    @staticmethod
    def _adjust(pr: ParsedRelease, meta: dict, matched_title: str, score: float,
                reasons: list[str]) -> tuple[float, list[str]]:
        year, fmt, eps = meta.get("year"), meta.get("format"), meta.get("episodes")
        if pr.year and year:
            if abs(pr.year - year) <= 1:
                score += 0.08
                reasons.append(f"year {year} matches")
            else:
                score -= min(0.25, 0.05 * abs(pr.year - year))
                reasons.append(f"year {year} != {pr.year}")
        hint = pr.format_hint
        if hint and fmt:
            if hint == fmt:
                score += 0.05
            elif not (hint == "SPECIAL" and fmt == "OVA"):
                score -= 0.08
                reasons.append(f"format {fmt} != hint {hint}")
        elif fmt:
            # gentle prior toward main entries over recaps/specials/music
            score += {"TV": 0.02, "MOVIE": 0.01, "SPECIAL": -0.03, "MUSIC": -0.05}.get(fmt, 0)
            if pr.is_collection and score >= 0.9:
                # "Complete", "+ OVA", "2006+2009": a collection is anchored on its main series
                # (only as a tie-breaker between strong title matches)
                score += {"TV": 0.04, "SPECIAL": -0.03, "OVA": -0.02, "MOVIE": -0.02, "MUSIC": -0.04}.get(fmt, 0)
            if pr.episode and pr.episode > 1 and fmt == "MOVIE":
                score -= 0.06
        low = (matched_title + " | " + (meta.get("title") or "")).lower()
        if matched_title == meta.get("title"):
            score += 0.01
        if "recap" in low or "picture drama" in low:
            score -= 0.05
        if pr.season and pr.season >= 2:
            nums = {int(x) for x in _NUM.findall(low)}
            if pr.season in nums or re.search(rf"\b{pr.season}(st|nd|rd|th)\b", low) or \
                    ("ii" in low.split() and pr.season == 2):
                score += 0.07
                reasons.append(f"season {pr.season} in title")
            else:
                score -= 0.06
        elif pr.season in (None, 1):
            if re.search(r"\b(2nd|3rd|\d+th) season\b|\bseason [2-9]\b", low):
                score -= 0.04
        if fmt == "MOVIE" and ((pr.episode_end or 0) >= 3 or (pr.is_batch and pr.season)):
            score -= 0.3
            reasons.append("multi-episode/season release vs a single movie")
        top_ep = pr.episode_end or pr.episode
        if top_ep and eps and top_ep > eps + 1 and not pr.season:
            score -= 0.1
            reasons.append(f"episode {top_ep:g} > {eps} episodes")
        return score, reasons


