"""Hybrid, explainable recommendation engine.

Every candidate comes from the local catalog -- nothing is invented to fill
a quota. Independent signals are computed, normalized to [0, 1], combined
with mode-specific (user-adjustable) weights, then re-ranked for diversity
and franchise de-duplication. Scores are heuristic match scores, not
probabilities.
"""

from __future__ import annotations

import logging
import math
import time
from dataclasses import dataclass, field
from typing import Literal

import numpy as np
import scipy.sparse as sp
from pydantic import BaseModel, Field

from ..config import ClassificationPolicy, LimitSettings
from ..db import Database, jdump, jload
from . import fans, safety
from .features import Features, load_features
from .profile import (TasteModel, build_model, cluster_tastes, profile_vector, save_auto_profiles,
                      tags_vector)

Mode = Literal["general", "more_like", "combined", "hidden_gems", "retro", "obscure_ova", "deep_cuts",
               "staff", "mood", "experimental", "roulette", "contrasting", "rediscover", "complete",
               "shelves", "time_machine", "taste_gaps", "seen_sweep"]

# Share of the catalog that is more popular (used until real member counts are imported) ...
OBSCURITY_LEVELS = {"any": None, "mainstream": 0.08, "less_mainstream": 0.3, "hidden_gems": 0.6,
                    "obscure": 0.78, "deep_cuts": 0.88, "extremely_obscure": 0.96}
# ... and the same levels as "about this many people list it"
OBSCURITY_MEMBERS = {"mainstream": 600_000, "less_mainstream": 150_000, "hidden_gems": 30_000,
                     "obscure": 4_000, "deep_cuts": 800, "extremely_obscure": 100}

SIGNALS = ("tag_affinity", "similar_liked", "fans", "community", "staff", "era", "format", "reception",
           "obscurity_fit", "semantic", "cluster")
# Scored by rank on a log scale: being the best match of 30,000 must count for much more
# than being the 300th best, which a plain percentile (99.99% vs 99%) hides.
RANKED = {"tag_affinity", "similar_liked", "fans", "community", "staff", "reception", "semantic", "cluster"}

# Tuned on 300 people whose lists look like a niche viewer's and checked on 300 others: hide a fifth
# of what they liked, count how much of it returns in the top 50 (TESTING.md, "Recommendation quality").
BASE_WEIGHTS = {"tag_affinity": 0.6, "similar_liked": 0.1, "fans": 2.2, "community": 2.0, "staff": 0.25, "era": 0.05,
                "format": 0.05, "reception": 0.5, "obscurity_fit": 0.0, "semantic": 0.0, "cluster": 0.1,
                "negative": 0.5}
# what to use when the fan model, or the recommendation graph too, is not installed
NO_FANS = {"tag_affinity": 1.0, "staff": 0.4, "reception": 0.8}
NO_COMMUNITY = {"tag_affinity": 1.4, "similar_liked": 0.6, "staff": 0.5, "reception": 0.8, "cluster": 0.3,
                "era": 0.1, "format": 0.1}

MODE_WEIGHTS: dict[str, dict[str, float]] = {
    "general": {},
    "more_like": {"similar_liked": 1.2, "tag_affinity": 0.4, "cluster": 0.0},
    "combined": {"similar_liked": 1.2, "tag_affinity": 0.5, "cluster": 0.0},
    "hidden_gems": {"obscurity_fit": 1.6, "reception": 1.0},
    "retro": {"era": 0.15},
    "obscure_ova": {"obscurity_fit": 1.4, "reception": 0.3},
    "deep_cuts": {"community": 2.4, "fans": 1.2, "obscurity_fit": 1.4, "similar_liked": 0.3},
    "staff": {"staff": 3.5, "fans": 0.6, "community": 0.5},
    "mood": {"tag_affinity": 3.0, "similar_liked": 0.2, "fans": 0.8, "community": 0.5, "cluster": 0.0},
    "experimental": {"tag_affinity": 0.0, "similar_liked": 0.0, "fans": 0.8, "community": 0.0, "reception": 1.0,
                     "obscurity_fit": 0.5},
    "roulette": {},
    "contrasting": {"tag_affinity": 1.5, "similar_liked": 0.2, "fans": 1.0, "community": 0.8, "cluster": 0.0},
    "rediscover": {"obscurity_fit": 0.0},
    "complete": {},
}
# modes that answer "what should I watch?": titles you keep scrolling past rest for a while
RESTING_MODES = {"general", "hidden_gems", "retro", "obscure_ova", "deep_cuts", "staff", "mood", "experimental",
                 "roulette", "contrasting"}
# LIMITS-RESULTS[resting]: see run()
REST_DAYS = 45
REST_AFTER = 3.0        # undecided showings (a place below 25 counts half)


class RecParams(BaseModel):
    mode: Mode = "general"
    count: int = 50
    seed: int | None = None
    seed_anime: list[int] = Field(default_factory=list)       # more_like / combined
    profiles: list[int] = Field(default_factory=list)         # taste profile ids (cluster/manual)
    mood_tags: list[str] = Field(default_factory=list)
    tag_groups: list[list[str]] = Field(default_factory=list)  # one tag of every group is required (query.py)
    decades: list[int] = Field(default_factory=list)
    year_min: int | None = None
    year_max: int | None = None
    formats: list[str] = Field(default_factory=list)          # include only these
    # LIMITS-RESULTS[music]: music videos, unless you ask for that format
    exclude_formats: list[str] = Field(default_factory=lambda: ["MUSIC"])
    min_score: float | None = None                            # 1..10 aggregate
    obscurity: str = "any"                                    # OBSCURITY_LEVELS key
    max_popularity_rank: float | None = None                  # drop items MORE popular than this percentile
    min_episodes: int | None = None
    max_episodes: int | None = None
    status: Literal["FINISHED", "ONGOING"] | None = None      # only completed, or only running titles
    include_tags: list[str] = Field(default_factory=list)
    exclude_tags: list[str] = Field(default_factory=list)
    exclude_anime: list[int] = Field(default_factory=list)
    exclude_franchises: list[int] = Field(default_factory=list)
    only_anime: list[int] = Field(default_factory=list)       # pick from these ids only
    avoid_runs: int = 0                                       # never repeat titles shown in the last N runs
    include_adult: bool = True                                # catalog "adult" flag (hentai tags) is not filtered
    include_owned_unwatched: bool = False
    include_franchise_installments: bool = False
    franchise_dedupe: bool = True
    diversity: float = 0.35                                   # 0 = pure relevance
    novelty: float = 0.5                                      # 0 familiar .. 1 novel
    genre_strictness: float = 0.0                             # require share of top genres
    weights: dict[str, float] = Field(default_factory=dict)   # user overrides
    # LIMITS-RESULTS[evidence]: titles with no link to anything you like
    require_evidence: bool = True                             # drop titles with no link to your taste
    rest_seen: bool = True                                    # titles shown again and again without a decision rest
    name: str | None = None


@dataclass
class RecResult:
    run_id: int
    items: list[dict]
    note: str | None
    excluded: dict[str, int] = field(default_factory=dict)


def _pct(v: np.ndarray, mask: np.ndarray) -> np.ndarray:
    """Rank-percentile normalization over the candidate pool (robust to scale)."""
    out = np.zeros_like(v, dtype=np.float64)
    idx = np.where(mask)[0]
    if len(idx) == 0:
        return out
    vals = v[idx]
    if np.allclose(vals, vals[0]):
        out[idx] = 0.0 if vals[0] == 0 else 0.5
        return out
    order = vals.argsort(kind="stable")
    ranks = np.empty(len(vals))
    ranks[order] = np.arange(len(vals))
    # ties share the max rank; zeros stay zero (no evidence = no credit)
    out[idx] = ranks / (len(vals) - 1)
    out[idx[vals <= 0]] = 0.0
    return out


def _minmax(v: np.ndarray, mask: np.ndarray) -> np.ndarray:
    out = np.zeros_like(v, dtype=np.float64)
    vals = v[mask]
    if vals.size == 0:
        return out
    lo, hi = float(vals.min()), float(vals.max())
    if hi - lo < 1e-12:
        out[mask] = 0.0 if hi <= 0 else 1.0
        return out
    out[mask] = (vals - lo) / (hi - lo)
    return out


def _strength(pct: np.ndarray, mask: np.ndarray) -> np.ndarray:
    """Percentile -> 0..1 on a log-rank scale: rank 1 = 1.0, rank 10 of 30,000 = 0.78, rank 1000 = 0.33."""
    n = max(int(mask.sum()), 2)
    return np.where(pct > 0, -np.log10(np.clip(1.0 - pct, 0.0, 1.0) + 1.0 / n) / math.log10(n), 0.0).clip(0.0, 1.0)


def _join(names: list[str]) -> str:
    return names[0] if len(names) == 1 else f"{', '.join(names[:-1])} and {names[-1]}"


class Recommender:
    def __init__(self, db: Database, policy: ClassificationPolicy | None = None, *, cross=None,
                 limits: LimitSettings | None = None):
        self.db = db
        self.limits = limits or LimitSettings()
        # what you know from the other medium (manga.links.CrossMedia), if there is one
        self.cross = cross
        self.extra_seeds: list[tuple[int, float, str]] = list(cross.seeds) if cross else []
        self.policy = policy or ClassificationPolicy()
        self.F: Features = load_features(db)
        self.medium = self.F.medium

    # ------------------------------------------------------------------ pools
    def _state_sets(self) -> dict[str, set[int]]:
        q = lambda s, p=(): {r[0] for r in self.db.query(s, p)}  # noqa: E731
        return {
            "owned": q("SELECT DISTINCT eff_anime_id FROM release_effective WHERE eff_anime_id IS NOT NULL AND "
                       "eff_class IN ('anime','probable') AND status!='missing'"),
            "watched": q("SELECT anime_id FROM user_anime WHERE status IN ('completed','watching','dropped')"),
            "rated": q("SELECT anime_id FROM user_anime WHERE rating IS NOT NULL"),
            "decided": q("SELECT anime_id FROM rec_decisions"),
            "rejected": q("SELECT anime_id FROM rec_decisions WHERE decision IN ('rejected','non_anime')"),
            "not_interested": q("SELECT anime_id FROM user_anime WHERE not_interested=1"),
            "hidden_fr": {int(v) for v in q("SELECT value FROM hidden WHERE kind='franchise'") if str(v).lstrip('-').isdigit()},
            "planned": q("SELECT anime_id FROM user_anime WHERE status='plan_to_watch'"),
        }

    # LIMITS-RESULTS[origin]: anime made outside Japan, unless [classification] include_* allows it
    def _origin_ok(self) -> np.ndarray:
        pol = self.policy
        ok = []
        for o in self.F.origin:
            if o in (None, "JP"):
                ok.append(True)
            elif o == "CN":
                ok.append(pol.include_donghua)
            elif o == "KR":
                ok.append(pol.include_korean)
            elif o == "WESTERN":
                ok.append(pol.include_anime_inspired_western)
            else:
                ok.append(pol.include_coproductions)
        return np.array(ok)

    def _switched_off(self, p: RecParams) -> RecParams:
        """The request without the limits you turned off (limits.py)."""
        on, change = self.limits, {}
        if not on.evidence:
            change["require_evidence"] = False
        if not on.one_per_franchise:
            change["franchise_dedupe"] = False
        if not on.resting:
            change["rest_seen"] = False
        if not on.music:
            change["exclude_formats"] = [f for f in p.exclude_formats if f != "MUSIC"]
        return p.model_copy(update=change) if change else p

    # ------------------------------------------------------------------- run
    def run(self, p: RecParams, *, model: TasteModel | None = None, save: bool = True) -> RecResult:
        F = self.F
        n = F.n
        # LIMITS-RESULTS[safety-child-terms]: safety rule by Claude, no switch: words that sexualize children are ignored as search terms
        mood, child_mood = safety.usable_terms(p.mood_tags)
        inc, child_inc = safety.usable_terms(p.include_tags)
        child_terms = child_mood or child_inc
        if len(mood) != len(p.mood_tags) or len(inc) != len(p.include_tags):
            groups = [g for g in (safety.usable_terms(g)[0] for g in p.tag_groups) if g]
            p = p.model_copy(update={"mood_tags": mood, "include_tags": inc, "tag_groups": groups})
        seed = p.seed if p.seed is not None else int(time.time()) % 100000
        rng = np.random.default_rng(seed)
        model = model or build_model(self.db, F)
        p = self._switched_off(p)
        from .discover import SPECIAL_MODES, run_special
        if p.mode in SPECIAL_MODES:
            return run_special(self, p, model, seed, save)
        st = self._state_sets()
        excluded: dict[str, int] = {}

        mask = np.ones(n, dtype=bool)

        def drop(name: str, m: np.ndarray) -> None:
            nonlocal mask
            hit = mask & m
            if hit.any():
                excluded[name] = excluded.get(name, 0) + int(hit.sum())
            mask &= ~m

        def idmask(ids) -> np.ndarray:
            m = np.zeros(n, dtype=bool)
            for a in ids:
                i = F.index.get(a)
                if i is not None:
                    m[i] = True
            return m

        owned_m, watched_m = idmask(st["owned"]), idmask(st["watched"])
        # LIMITS-RESULTS[origin]: see _origin_ok
        drop("non-Japanese origin (policy)", ~self._origin_ok())
        # LIMITS-RESULTS[duplicates]: extra catalog entries for a show that is already listed
        if F.duplicate is not None and self.limits.duplicates:
            drop("duplicate catalog entry", F.duplicate)
        # LIMITS-RESULTS[safety-minors]: safety rule by Claude, no switch: explicit titles with minors, titles that sexualize children
        drop("sexual content involving minors", F.minors)
        # LIMITS-RESULTS[safety-child-terms]: safety rule by Claude, no switch: asking for child characters returns no title with sexual content
        if child_terms:
            drop("sexual content (you asked for child characters)", F.sexual)
        if not p.include_adult:
            drop("adult", F.adult)
        # LIMITS-RESULTS[unreleased]: titles the catalog lists as not out yet
        if self.limits.unreleased:
            drop("unreleased", np.array([s == "UPCOMING" for s in F.status]))
        # LIMITS-RESULTS[your-decisions]: what you rejected, hid or excluded yourself
        drop("rejected / marked non-anime", idmask(st["rejected"] | st["not_interested"]))
        drop("hidden franchise", np.isin(F.franchise, list(st["hidden_fr"] | set(p.exclude_franchises))))
        drop("excluded titles", idmask(p.exclude_anime))
        # LIMITS-RESULTS[your-filters]: picks from a given shortlist
        if p.only_anime:
            drop("not on the shortlist", ~idmask(p.only_anime))
        # LIMITS-RESULTS[your-filters]: F / --fresh: nothing from the last list
        if p.avoid_runs > 0:
            recent = {r[0] for r in self.db.query(
                "SELECT DISTINCT anime_id FROM rec_items WHERE run_id IN "
                "(SELECT id FROM rec_runs ORDER BY id DESC LIMIT ?)", (p.avoid_runs,))}
            drop(f"shown in the last {p.avoid_runs} run(s)", idmask(recent))
        # LIMITS-RESULTS[already-known]: watched, rated, decided or owned titles, and other parts of series you know
        if p.mode == "rediscover":
            drop("not owned", ~owned_m)
            drop("already watched", watched_m | idmask(st["rated"]))
        elif self.limits.already_known or p.mode == "complete":
            drop("already watched / rated", watched_m | idmask(st["rated"]))
            drop("already decided in review", idmask(st["decided"] - st["planned"]))
            if not p.include_owned_unwatched:
                drop("already in your collection", owned_m)
            if p.mode == "complete":
                lib_fr = set(F.franchise[owned_m | watched_m | idmask(model.weights)])
                drop("not in a franchise you own", ~np.isin(F.franchise, list(lib_fr)))
            elif not p.include_franchise_installments:
                fr = set(F.franchise[owned_m | watched_m | idmask(st["rated"])]) - {0}
                drop("installment of a franchise you already have", np.isin(F.franchise, list(fr)))
        drop("seed titles", idmask(p.seed_anime))
        # LIMITS-RESULTS[your-decisions]: tags you hid
        if model.hidden_tags:
            hid = np.asarray((F.X[:, sorted(model.hidden_tags)] > 0).sum(axis=1)).ravel() > 0
            drop("hidden tag", hid)
        # LIMITS-RESULTS[your-filters]: formats, years, score, popularity, length and tags you asked for
        # --- explicit filters
        fmts = list(p.formats)
        # LIMITS-RESULTS[mode-filters]: the obscure OVA mode only offers OVA, ONA, specials and films
        if p.mode == "obscure_ova" and not fmts:
            fmts = ["OVA", "ONA", "SPECIAL", "MOVIE"]
        if fmts:
            drop("format filter", ~np.isin(F.fmt, [F.formats.index(f) for f in fmts if f in F.formats]))
        ex_f = [f for f in p.exclude_formats if f not in fmts]
        if ex_f:
            drop("excluded formats", np.isin(F.fmt, [F.formats.index(f) for f in ex_f if f in F.formats]))
        years = F.year
        if p.decades:
            dm = np.zeros(n, dtype=bool)
            for d in p.decades:
                dm |= (years >= d) & (years < d + 10)
            drop("decade filter", ~dm)
        # LIMITS-RESULTS[mode-filters]: the retro mode only offers titles before 2005
        elif p.mode == "retro":
            drop("not retro (before 2005)", ~(years < 2005))
        if p.year_min:
            drop("year range", ~(years >= p.year_min))
        if p.year_max:
            drop("year range", ~(years <= p.year_max))
        if p.min_score is not None:
            drop("below minimum score", ~(np.nan_to_num(F.score, nan=0) >= p.min_score))
        if p.max_popularity_rank is not None:
            drop("too popular", F.pop_rank < p.max_popularity_rank)
        if p.min_episodes:
            drop("episode count", ~(np.nan_to_num(F.episodes, nan=0) >= p.min_episodes))
        if p.max_episodes:
            drop("episode count", ~(np.nan_to_num(F.episodes, nan=1e9) <= p.max_episodes))
        # LIMITS-RESULTS[your-filters]: finished or running titles only
        if p.status:
            drop("not finished" if p.status == "FINISHED" else "not running any more",
                 np.array([s != p.status for s in F.status]))
        for t in p.include_tags:
            v = tags_vector(F, [t])
            if v.any():
                drop(f"missing tag '{t}'", ~(np.asarray(F.X @ v).ravel() > 0))
            else:
                drop(f"unknown tag '{t}'", np.ones(n, dtype=bool))
        # LIMITS-RESULTS[your-filters]: every theme you type is required
        for group in p.tag_groups or ([p.mood_tags] if p.mood_tags else []):
            v = tags_vector(F, group)
            if v.any():
                drop(f"no '{group[0]}'" if len(group) == 1 else "none of the themes you asked for",
                     ~(np.asarray(F.X @ v).ravel() > 0))
        for t in p.exclude_tags:
            v = tags_vector(F, [t])
            if v.any():
                drop(f"has excluded tag '{t}'", np.asarray(F.X @ v).ravel() > 0)

        # LIMITS-RESULTS[resting]: titles you left undecided three times in 45 days, in modes that ask what to watch (rest_seen)
        rest = np.zeros(n)
        if p.rest_seen and p.mode in RESTING_MODES:
            for a, points in self._shown_undecided().items():
                i = F.index.get(a)
                if i is not None:
                    rest[i] = points
            drop(f"resting: shown {REST_AFTER:.0f}+ times without a decision", rest >= REST_AFTER)

        total, signals, ctx, weights = self._rank(p, model, mask, rng)
        total -= 0.06 * ctx["best"] * np.minimum(rest, REST_AFTER)     # offered once or twice already: give others a turn
        # LIMITS-RESULTS[your-filters]: genre strictness, off unless set
        if p.genre_strictness > 0 and ctx.get("top_genres") is not None:
            share = signals["genre_share"]
            drop("genre strictness", share < p.genre_strictness * 0.8)
        # LIMITS-RESULTS[evidence]: titles with no link to anything you like
        # need *some* evidence of relevance (except special modes)
        if p.require_evidence and p.mode not in ("roulette", "rediscover", "complete", "experimental"):
            evidence = (signals["tag_affinity"] + signals["similar_liked"] + signals["community"]
                        + signals["fans"] + signals["staff"] + signals["cluster"])
            if model.n_positive or p.seed_anime or p.profiles or p.mood_tags:
                drop("no meaningful connection to your taste", evidence <= 0.05)
        total[~mask] = -np.inf

        pool = np.where(mask)[0]
        pool = pool[np.argsort(-total[pool], kind="stable")]
        if p.mode == "roulette":
            top = pool[:max(300, p.count * 3)]
            if len(top):
                pr = np.maximum(total[top] - total[top].min() + 1e-3, 1e-3)
                pick = rng.choice(len(top), size=min(p.count, len(top)), replace=False, p=pr / pr.sum())
                chosen = list(top[pick])
            else:
                chosen = []
        else:
            chosen = self._diversify(pool, total, p)
        items = [self._explain(int(i), rank, total, signals, ctx, model, p, weights)
                 for rank, i in enumerate(chosen, 1)]
        note = None
        if len(items) < p.count:
            top_ex = sorted(excluded.items(), key=lambda kv: -kv[1])[:5]
            reason = ", ".join(f"{k}: {v}" for k, v in top_ex)
            note = (f"Only {len(items)} of {p.count} requested recommendations met your criteria "
                    f"(from {n} catalog entries). Largest exclusions — {reason}.")
            if model.n_positive < 3 and p.mode in ("general", "hidden_gems", "retro", "deep_cuts"):
                note += " Rate or favourite a few more anime to widen the taste profile."
        run_id = self._save(p, seed, items, note) if save else 0
        if save:
            logging.getLogger("animehound.recommend").info(
                "recommendation run #%s mode=%s: %d/%d items (seed %s)%s", run_id, p.mode, len(items), p.count, seed,
                f"; {note}" if note else "")
        return RecResult(run_id, items, note, excluded)

    def _rank(self, p: RecParams, model: TasteModel, mask: np.ndarray, rng) -> tuple[np.ndarray, dict, dict, dict]:
        """Score every catalog row in ``mask`` -> (total, signals, context, weights)."""
        signals, ctx = self._signals(p, model, mask, rng)
        weights = dict(BASE_WEIGHTS)
        if not ctx.get("fans_available"):
            weights.update(NO_FANS if ctx.get("community_available") else NO_COMMUNITY)
        weights.update(MODE_WEIGHTS.get(p.mode, {}))
        if p.mood_tags and p.mode != "mood":
            weights["tag_affinity"] = max(weights["tag_affinity"], 1.8)
        if signals["obscurity_fit"].any():
            weights["obscurity_fit"] = max(weights["obscurity_fit"], 2.0 if p.obscurity != "any" else 0.0)
            weights["reception"] = max(weights["reception"], 0.6)  # obscure != bad
        # novelty slider trades similarity for exploration (it also sets how much fame counts, see _signals)
        nov = float(np.clip(p.novelty, 0, 1))
        weights["similar_liked"] *= 1.3 - 0.6 * nov
        weights["tag_affinity"] *= 1.2 - 0.4 * nov
        weights["community"] *= 0.8 + 0.4 * nov
        if ctx.get("semantic_available"):
            weights["semantic"] = max(weights["semantic"], 0.3)
        weights.update({k: v for k, v in p.weights.items() if k in weights})
        strength = {k: _strength(signals[k], mask) if k in RANKED else signals[k] for k in SIGNALS}
        ctx["strength"] = strength
        # the score a title would get if it were the best match on everything that is known here
        ctx["best"] = sum(w for k, w in weights.items() if k in strength and w > 0 and strength[k][mask].any()) or 1.0
        total = -weights["negative"] * signals["negative"]
        for k in SIGNALS:
            if weights.get(k):
                total = total + weights[k] * strength[k]
        return total, signals, ctx, weights

    def _shown_undecided(self) -> dict[int, float]:
        """Titles recent runs offered and you left alone -> how often (a place below 25 counts half)."""
        return {r[0]: r[1] for r in self.db.query(
            "SELECT i.anime_id, sum(CASE WHEN i.rank<=25 THEN 1.0 ELSE 0.5 END) FROM rec_items i "
            "JOIN rec_runs r ON r.id=i.run_id WHERE i.status='pending' AND r.created_at>? AND r.mode NOT IN "
            "('rediscover','complete','more_like','combined') GROUP BY 1", (time.time() - REST_DAYS * 86400,))}

    def _obscurity_fit(self, level: str) -> np.ndarray:
        """1 = as well known as the level asks for, falling to 0 about ten times above or below it."""
        F = self.F
        known = ~np.isnan(F.members)
        if known.sum() > 0.2 * F.n:
            want = math.log10(OBSCURITY_MEMBERS[level])
            have = np.log10(np.maximum(np.nan_to_num(F.members, nan=0), 1))
            # not on MyAnimeList: next to nobody lists it, unless it is too new to be counted
            have[~known] = np.where(F.pop_rank[~known] < 0.35, 3.3, 1.5)
            return 1 - np.minimum(1, np.abs(have - want) / 1.1)
        return 1 - np.minimum(1, np.abs(F.pop_rank - OBSCURITY_LEVELS[level]) * 2.5)

    # -------------------------------------------------------------- signals
    def _signals(self, p: RecParams, m: TasteModel, mask: np.ndarray, rng) -> tuple[dict, dict]:
        F = self.F
        n = F.n
        X = F.X
        sig: dict[str, np.ndarray] = {}
        ctx: dict = {}
        richness = F.n_tags / (F.n_tags + 3.0)  # shrink sparse-metadata entries toward neutral

        # base vectors depending on mode
        pos_vec = m.pos_vec.copy()
        seed_rows: list[tuple[int, float]] = []
        if p.mode in ("more_like", "combined") and p.seed_anime:
            seed_rows = [(F.index[a], 1.0) for a in p.seed_anime if a in F.index]
            if seed_rows:
                v = np.asarray(X[[i for i, _ in seed_rows]].sum(axis=0)).ravel()
                pos_vec = v / (np.linalg.norm(v) or 1)
        else:
            seed_rows = [(F.index[a], w) for a, w in m.weights.items() if w > 0 and a in F.index]
        prof_vecs = []
        for pid in p.profiles:
            try:
                name, vec, seeds = profile_vector(self.db, F, pid)
                prof_vecs.append((name, vec))
                seed_rows += [(F.index[a], 0.8) for a in seeds if a in F.index]
            except KeyError:
                pass
        if p.mood_tags:
            mv = tags_vector(F, p.mood_tags)
            prof_vecs.append(("mood: " + ", ".join(p.mood_tags), mv))
            if p.mode == "mood":
                pos_vec = mv if not pos_vec.any() else (0.75 * mv + 0.25 * pos_vec)
                pos_vec /= np.linalg.norm(pos_vec) or 1
        if prof_vecs and p.mode not in ("contrasting",):
            combo = sum(v for _, v in prof_vecs)
            pos_vec = 0.6 * combo / (np.linalg.norm(combo) or 1) + 0.4 * pos_vec
            pos_vec /= np.linalg.norm(pos_vec) or 1
        # LIMITS-RESULTS[safety-child-taste]: safety rule by Claude, no switch: child-character tags never count as a taste
        if F.no_theme is not None and not p.mood_tags:
            pos_vec = np.where(F.no_theme, 0.0, pos_vec)
        ctx["pos_vec"] = pos_vec

        aff = np.asarray(X @ pos_vec).ravel()
        aff = aff * richness + (1 - richness) * np.median(aff[mask]) if mask.any() else aff
        if p.mode == "experimental":
            # prefer the "adjacent possible": moderately (not highly) similar
            q = np.quantile(aff[mask], 0.6) if mask.any() else 0
            aff = np.maximum(0, 1 - np.abs(aff - q) / (q + 1e-6)) * (aff > 0)
        sig["tag_affinity"] = _pct(aff, mask)

        neg = np.asarray(X @ m.neg_vec).ravel() if m.neg_vec.any() else np.zeros(n)
        sig["negative"] = _minmax(np.maximum(0, neg - 0.15), mask) * (0.4 if p.mode == "experimental" else 1.0)

        # similarity to liked/seed items: weighted mean of top-3 similarities
        top_sim = np.zeros(n)
        best_src = np.full((n, 3), -1, dtype=np.int64)
        if seed_rows:
            seed_rows = sorted(seed_rows, key=lambda t: -t[1])
            near = seed_rows[:120]          # beyond your favourites these are owned-but-unrated titles
            sidx = np.array([i for i, _ in near])
            sw = np.array([w for _, w in near])
            sw = sw / sw.max()
            S = ((X @ X[sidx].T).toarray() * sw[None, :]).astype(np.float32)           # n x L
            k = min(3, S.shape[1])
            part = np.argpartition(-S, k - 1, axis=1)[:, :k]
            vals = np.take_along_axis(S, part, axis=1)
            order = np.argsort(-vals, axis=1)
            part = np.take_along_axis(part, order, axis=1)
            vals = np.take_along_axis(vals, order, axis=1)
            top_sim = (vals * np.array([0.5, 0.3, 0.2][:k])).sum(axis=1)
            best_src[:, :k] = np.where(vals > 0.12, sidx[part], -1)
            if p.mode == "combined" and len(sidx) > 1:
                # must resemble *all* seeds: geometric mean over seeds
                top_sim = np.exp(np.log(np.clip(S, 1e-4, None)).mean(axis=1)) * (S.min(axis=1) > 0.05)
        top_sim = top_sim * richness
        sig["similar_liked"] = _pct(top_sim, mask)
        ctx["best_src"] = best_src
        ctx["top_sim"] = top_sim

        # community graph: personalized PageRank from liked/seed items
        comm = np.zeros(n)
        if F.G.nnz and seed_rows:
            r0 = np.zeros(n)
            for i, w in seed_rows:
                r0[i] += max(w, 0)
            r0 /= r0.sum() or 1
            r = r0.copy()
            GT = F.G.T.tocsr()
            alpha = 0.75 if p.mode == "deep_cuts" else 0.6
            hops = []
            cur = r0.copy()
            for _ in range(4):
                cur = GT @ cur
                hops.append(cur.copy())
            for _ in range(15):
                r = alpha * (GT @ r) + (1 - alpha) * r0
            comm = r - (1 - alpha) * r0
            if p.mode == "deep_cuts":
                direct = hops[0] > 0
                comm = np.where(direct, comm * 0.2, comm)
            comm = comm / np.sqrt(1 + F.in_degree)  # dampen hubs (popular titles)
            ctx["direct_rec"] = hops[0] > 0
            ctx["community_available"] = True
        ctx["seed_rows"] = seed_rows
        sig["community"] = _pct(comm, mask)

        # what people who like the same things like (scripts/build_fan_model.py)
        crowd = np.zeros(n)
        fm = fans.load(self.db)
        if fm is not None:
            cols = fm.columns(self.db, F, self.medium)
            fan_seeds = [(int(cols[i]), float(w)) for i, w in seed_rows if cols[i] >= 0 and w > 0]
            if p.mode not in ("more_like", "combined"):
                fan_seeds += [(int(cols[F.index[a]]), 0.5 * w) for a, w in m.weights.items()
                              if w < 0 and a in F.index and cols[F.index[a]] >= 0]
            if p.mode not in ("more_like", "combined"):
                fan_seeds += [(c, w) for c, w, _t in self.extra_seeds]
            beta = 0.4 * float(np.clip(p.novelty, 0, 1))
            has = cols >= 0
            if p.mode == "combined" and len(fan_seeds) > 1:       # liked by the fans of *all* seeds
                per = np.stack([np.clip(fm.scores([(c, 1.0)], beta), 1e-7, None) for c, _w in fan_seeds])
                crowd[has] = np.exp(np.log(per).mean(axis=0))[cols[has]]
                crowd[crowd <= 1.01e-7] = 0
            elif fan_seeds:
                crowd[has] = fm.scores(fan_seeds, beta)[cols[has]]
            crowd = np.maximum(crowd, 0)
            if fan_seeds and crowd[mask].any():
                ctx.update(fans_available=True, fan_model=fm, fan_cols=cols, fan_seeds=fan_seeds)
        sig["fans"] = _pct(crowd, mask)

        staff = np.zeros(n)
        if m.studio_aff.any():
            staff += 0.6 * np.asarray(F.S @ m.studio_aff).ravel()
        if m.staff_aff.any():
            staff += 1.0 * np.asarray(F.P @ m.staff_aff).ravel()
        if p.mode in ("more_like", "combined", "staff") and seed_rows:
            idx = [i for i, _ in seed_rows[:50]]
            sv = np.asarray(F.S[idx].sum(axis=0)).ravel()
            pv = np.asarray(F.P[idx].sum(axis=0)).ravel()
            staff += 0.6 * np.asarray(F.S @ (sv / (np.linalg.norm(sv) or 1))).ravel()
            staff += np.asarray(F.P @ (pv / (np.linalg.norm(pv) or 1))).ravel()
        sig["staff"] = _pct(staff, mask)

        era = np.zeros(n)
        if m.decade_pref:
            dec = np.where(np.isnan(F.year), -1, (np.nan_to_num(F.year) // 10 * 10)).astype(int)
            for d, v in m.decade_pref.items():
                era[dec == d] = v
        if p.decades:
            era = np.maximum(era, np.isin((np.nan_to_num(F.year) // 10 * 10).astype(int), p.decades) * 1.0)
        sig["era"] = _minmax(era, mask)
        sig["format"] = _minmax(m.format_pref[F.fmt], mask)

        # an unrated title sits in the middle, neither praised nor blamed
        mid = float(np.nanmedian(F.score[mask])) if mask.any() and not np.isnan(F.score[mask]).all() else 6.5
        sig["reception"] = _pct(np.where(np.isnan(F.score), mid, F.score), mask)

        level = p.obscurity if OBSCURITY_LEVELS.get(p.obscurity) is not None else \
            {"hidden_gems": "hidden_gems", "obscure_ova": "obscure", "deep_cuts": "obscure"}.get(p.mode)
        sig["obscurity_fit"] = self._obscurity_fit(level) if level else np.zeros(n)

        sig["semantic"] = np.zeros(n)
        try:
            from .semantic import semantic_scores
            sem = semantic_scores(self.db, F, seed_rows, p)
            if sem is not None:
                sig["semantic"] = _pct(sem, mask)
                ctx["semantic_available"] = True
        except Exception:
            pass

        # cluster / profile signal: best match to any taste cluster centroid
        clus = np.zeros(n)
        names: list[str] = []
        centroids = []
        if p.mode == "contrasting" and len(prof_vecs) >= 2:
            a = np.asarray(X @ prof_vecs[0][1]).ravel()
            b = np.asarray(X @ prof_vecs[1][1]).ravel()
            inter = np.sqrt(np.clip(a, 0, None) * np.clip(b, 0, None))
            sig["tag_affinity"] = _pct(inter * richness, mask)
            ctx["contrast"] = (prof_vecs[0][0], prof_vecs[1][0])
        elif p.mode == "contrasting":
            cl = cluster_tastes(F, m.weights)
            if len(cl) >= 2:
                a = np.asarray(X @ cl[0].centroid).ravel()
                b = np.asarray(X @ cl[1].centroid).ravel()
                inter = np.sqrt(np.clip(a, 0, None) * np.clip(b, 0, None))
                sig["tag_affinity"] = _pct(inter * richness, mask)
                ctx["contrast"] = (cl[0].name, cl[1].name)
        if p.mode in ("general", "hidden_gems", "retro", "obscure_ova", "deep_cuts", "staff"):
            cl = cluster_tastes(F, m.weights)
            if cl:
                C = np.vstack([c.centroid for c in cl])
                cs = np.asarray(X @ C.T)
                best = cs.argmax(axis=1)
                clus = cs.max(axis=1) * richness
                names = [c.name for c in cl]
                ctx["cluster_best"] = best
                ctx["cluster_names"] = names
        sig["cluster"] = _pct(clus, mask)
        ctx["cluster_raw"] = clus

        # genre share for strictness
        if p.genre_strictness > 0:
            g_cols = np.where(F.is_genre)[0]
            top_g = g_cols[np.argsort(-pos_vec[g_cols])[:4]]
            ctx["top_genres"] = top_g
            Xg = (F.X[:, top_g] > 0).astype(np.float64)
            sig["genre_share"] = np.asarray(Xg.sum(axis=1)).ravel() / max(1, len(top_g))
        ctx["aff_raw"] = aff
        ctx["neg_raw"] = neg
        return sig, ctx

    # -------------------------------------------------------------- ranking
    def _diversify(self, pool: np.ndarray, total: np.ndarray, p: RecParams) -> list[int]:
        F = self.F
        want = p.count
        cand = pool[:max(want * 4, want + 50)]
        if len(cand) == 0:
            return []
        lam = 1.0 - 0.6 * float(np.clip(p.diversity, 0, 1))
        rel = total[cand]
        rel = (rel - rel.min()) / ((rel.max() - rel.min()) or 1)
        Xc = F.X[cand]
        max_sim = np.zeros(len(cand))
        taken = np.zeros(len(cand), dtype=bool)
        fr_seen: dict[int, int] = {}
        out: list[int] = []
        # LIMITS-RESULTS[one-per-franchise]: one title per franchise in a list
        fr_limit = 1 if p.franchise_dedupe and p.mode != "complete" else 10**9
        while len(out) < want:
            score = lam * rel - (1 - lam) * max_sim
            score[taken] = -np.inf
            j = int(np.argmax(score))
            if score[j] == -np.inf:
                break
            taken[j] = True
            i = int(cand[j])
            fr = int(F.franchise[i])
            if fr_seen.get(fr, 0) >= fr_limit:
                continue
            fr_seen[fr] = fr_seen.get(fr, 0) + 1
            out.append(i)
            sims = np.asarray(Xc @ F.X[i].T.toarray()).ravel()
            max_sim = np.maximum(max_sim, sims)
            if taken.all() and len(out) < want and len(cand) < len(pool):
                # pool exhausted by dedupe: extend
                extra = pool[len(cand): len(cand) + want * 2]
                cand = np.concatenate([cand, extra])
                rel = total[cand]
                rel = (rel - rel.min()) / ((rel.max() - rel.min()) or 1)
                Xc = F.X[cand]
                max_sim = np.concatenate([max_sim, np.zeros(len(extra))])
                taken = np.concatenate([taken, np.zeros(len(extra), dtype=bool)])
                for k, ci in enumerate(cand):
                    if ci in out:
                        taken[k] = True
        return out

    # ---------------------------------------------------------- explanation
    def _explain(self, i: int, rank: int, total, sig, ctx, m: TasteModel, p: RecParams, weights) -> dict:
        F = self.F
        aid = int(F.ids[i])
        reasons: list[str] = []
        mism: list[str] = []
        contrib = {k: round(float(weights.get(k, 0) * ctx["strength"][k][i]), 4) for k in SIGNALS if weights.get(k)}
        signals = {k: round(float(sig[k][i]), 3) for k in SIGNALS}
        signals["negative"] = round(float(sig["negative"][i]), 3)
        # nothing is ever the best match on every count: about 3/4 of the maximum is as good as it gets
        match = int(np.clip(round(133 * float(total[i]) / ctx["best"]), 1, 99)) if np.isfinite(total[i]) else None

        # liked by the people who like the same things
        fan_src = self._fan_sources(i, ctx)
        if fan_src and sig["fans"][i] > 0.9:
            reasons.append(f"Fans of {_join(fan_src)} love this too")
        # similar to liked
        srcs = [int(s) for s in ctx["best_src"][i] if s >= 0]
        if srcs:
            names = [F.titles[s] for s in srcs]
            strong = any(m.weights.get(int(F.ids[s_]), 0) >= 0.5 for s_ in srcs)
            label = ("the anime you picked" if p.mode in ("more_like", "combined") else
                     "your favourites" if strong else "titles in your library")
            if len(names) >= 3:
                reasons.append(f"Similar in theme to {len(names)} of {label}: {', '.join(names)}")
            else:
                reasons.append(f"Similar in theme to {' and '.join(names)}")
        # matching distinctive tags
        row = F.X[i]
        pv = ctx["pos_vec"]
        # LIMITS-RESULTS[safety-child-taste]: safety rule by Claude, no switch: nor are they shown as a reason
        hush = F.no_theme if F.no_theme is not None else np.zeros(F.X.shape[1], dtype=bool)
        tag_contrib = [(F.tag_names[c], v * pv[c]) for c, v in zip(row.indices, row.data) if pv[c] > 0 and not hush[c]]
        tag_contrib.sort(key=lambda t: -t[1])
        matching = [t for t, _ in tag_contrib[:6]]
        distinct = [t for t, _ in tag_contrib if not F.is_genre[F.tag_norm_col.get(t.lower(), 0)]][:3]
        personal_hits = [F.tag_names[c] for c in row.indices if c in m.personal_pos][:3]
        if personal_hits:
            reasons.append(f"Contains themes you tag positively: {', '.join(personal_hits)}")
        elif distinct:
            reasons.append(f"Shares distinctive themes you like: {', '.join(distinct)}")
        if "contrast" in ctx and sig["tag_affinity"][i] > 0.5:
            a, b = ctx["contrast"]
            reasons.append(f"Rare intersection of your '{a}' and '{b}' tastes")
        if len(reasons) < 2 and "cluster_best" in ctx and ctx["cluster_raw"][i] > 0.25:
            reasons.append(f"Strong match for your “{ctx['cluster_names'][ctx['cluster_best'][i]]}” profile")
        if sig["community"][i] > 0.9:
            linked = [F.titles[j] for j in self._recommended_from(i, ctx)]
            if linked:
                reasons.append(f"MyAnimeList users recommend it if you liked {_join(linked)}")
            elif sig["community"][i] > 0.98:
                reasons.append("A few recommendations away from several of your favourites")
        if sig["staff"][i] > 0.6:
            shared = self._shared_staff(aid, [int(F.ids[s]) for s in srcs] or
                                        [a for a, w in sorted(m.weights.items(), key=lambda t: -t[1])[:30]])
            if shared:
                reasons.append(shared)
        if self.cross and aid in self.cross.known:
            other = self.cross.known[aid]
            reasons.insert(0, other["note"])
            # you know this very story: that says more than any statistic about its neighbours
            loved = (other.get("rating") or 0) >= 8 or (other["rating"] is None and (other.get("read") or 0) >= 40)
            match = max(match or 0, 85 if loved else 65)
        y = F.year[i]
        if not np.isnan(y):
            d = int(y) // 10 * 10
            if len(reasons) < 2 and m.decade_pref.get(d, 0) >= 0.25 and not p.decades:
                reasons.append(f"From the {d}s, a decade you particularly enjoy")
        pr = F.pop_rank[i]
        members = None if np.isnan(F.members[i]) else int(F.members[i])
        if members is not None and members < 5000:
            reasons.append(f"Obscure: only {members:,} people " + ("rated it" if F.medium == "manga" else "on MyAnimeList list it"))
        elif members is None and pr >= 0.85:
            reasons.append("Very obscure: few databases even list it")
        if not np.isnan(F.score[i]) and F.score[i] >= 8.0:
            reasons.append(f"Well received (aggregate score {F.score[i]:.1f})")
        if p.mode == "rediscover":
            reasons.insert(0, "Already in your collection but not yet watched")
        if p.mode == "complete":
            reasons.insert(0, "Missing installment of a franchise in your library")
        if not reasons:
            reasons.append("Matches your overall tag profile" if signals["tag_affinity"] > 0.5
                           else "Picked for variety from your relevant pool")
        # mismatches
        if m.neg_vec.any() and signals["negative"] >= 0.25:
            # only what you dislike more than you like: a theme shared by one rejected title proves nothing
            bad = [(F.tag_names[c], v * m.neg_vec[c]) for c, v in zip(row.indices, row.data)
                   if m.neg_vec[c] > 0.08 and m.neg_vec[c] > 2 * m.pos_vec[c] and not hush[c]]
            bad.sort(key=lambda t: -t[1])
            if bad:
                mism.append(f"Has tags you tend to dislike: {', '.join(t for t, _ in bad[:3])}")
        if F.n_tags[i] < 4:
            mism.append(f"Sparse metadata (only {int(F.n_tags[i])} tags known) — match is less certain")
        if np.isnan(F.score[i]):
            mism.append("No aggregate rating available")
        conf = float(min(1.0, F.n_tags[i] / 12)) * 0.6 + 0.4 * (0 if np.isnan(F.score[i]) else 1)
        sources = ["offline catalog"] + [r[0] for r in self.db.query(
            "SELECT provider FROM anime_enrichment WHERE anime_id=? AND status='ok'", (aid,))]
        return {"anime_id": aid, "rank": rank, "score": round(float(total[i]), 4), "title": F.titles[i],
                "year": None if np.isnan(y) else int(y), "format": F.formats[F.fmt[i]],
                "explanation": {"reasons": reasons, "mismatches": mism, "matching_tags": matching, "match": match,
                                "members": members,
                                "related_library": list(dict.fromkeys(fan_src + [F.titles[s] for s in srcs])),
                                "signals": signals,
                                "contributions": contrib, "metadata_confidence": round(conf, 2),
                                "sources": sources, "popularity_percentile": round(float(1 - pr), 3)}}

    def _fan_sources(self, i: int, ctx) -> list[str]:
        """Titles of yours whose fans like row ``i`` most (strongest first)."""
        fm = ctx.get("fan_model")
        if fm is None:
            return []
        if "fan_titles" not in ctx:
            cols = ctx["fan_cols"]
            ctx["fan_titles"] = {c: t for c, _w, t in self.extra_seeds}
            ctx["fan_titles"].update({int(cols[j]): self.F.titles[j] for j in np.where(cols >= 0)[0]})
        got = fm.sources(ctx["fan_seeds"], int(ctx["fan_cols"][i]))
        return list(dict.fromkeys(ctx["fan_titles"][c] for c in got if c in ctx["fan_titles"]))

    def _recommended_from(self, i: int, ctx) -> list[int]:
        """Your favourites that MyAnimeList users directly connect to row ``i``."""
        G = self.F.G
        near = set(G.indices[G.indptr[i]:G.indptr[i + 1]].tolist())
        return [r for r, w in sorted(ctx["seed_rows"], key=lambda t: -t[1]) if r in near and w >= 0.3][:3]

    def _shared_staff(self, aid: int, liked: list[int]) -> str | None:
        if not liked:
            return None
        q = ",".join("?" * len(liked))
        r = self.db.one(
            f"SELECT s.name, x.role, a.title FROM anime_staff x JOIN anime_staff y ON y.staff_id=x.staff_id "
            f"JOIN staff s ON s.id=x.staff_id JOIN anime a ON a.id=y.anime_id WHERE x.anime_id=? "
            f"AND y.anime_id IN ({q}) AND x.role IN ('director','writer','original_creator','composer',"
            f"'character_design') ORDER BY x.role='director' DESC LIMIT 1", (aid, *liked))
        if r:
            role = {"director": "director", "writer": "writer", "original_creator": "creator",
                    "composer": "composer", "character_design": "character designer"}[r["role"]]
            return f"Shares a {role} ({r['name']}) with {r['title']}"
        r = self.db.one(
            f"SELECT st.name, a.title FROM anime_studios x JOIN anime_studios y ON y.studio_id=x.studio_id "
            f"JOIN studios st ON st.id=x.studio_id JOIN anime a ON a.id=y.anime_id WHERE x.anime_id=? "
            f"AND x.role='studio' AND y.role='studio' AND y.anime_id IN ({q}) LIMIT 1", (aid, *liked))
        if r:
            return f"Same studio ({r['name']}) as {r['title']}"
        return None

    # ----------------------------------------------------------------- save
    def _save(self, p: RecParams, seed: int, items: list[dict], note: str | None) -> int:
        with self.db.tx():
            rid = self.db.execute("INSERT INTO rec_runs(created_at, mode, params, seed, note, name) VALUES (?,?,?,?,?,?)",
                                  (time.time(), p.mode, p.model_dump_json(), seed, note, p.name)).lastrowid
            self.db.executemany(
                "INSERT INTO rec_items(run_id, anime_id, rank, score, signals, explanation) VALUES (?,?,?,?,?,?)",
                [(rid, it["anime_id"], it["rank"], it["score"], jdump(it["explanation"]["signals"]),
                  jdump(it["explanation"])) for it in items])
        return rid


# ---------------------------------------------------------------------------
# Run/session helpers used by interfaces
# ---------------------------------------------------------------------------

def refresh_clusters(db: Database) -> list[dict]:
    F = load_features(db)
    m = build_model(db, F)
    cl = cluster_tastes(F, m.weights)
    save_auto_profiles(db, cl)
    return [{"name": c.name, "size": len(c.members), "tags": c.top_tags,
             "members": [F.titles[F.index[a]] for a in c.members[:8]]} for c in cl]


def run_items(db: Database, run_id: int, status: str | None = None) -> list[dict]:
    q = ("SELECT ri.*, a.title, a.year, a.format, a.episodes, a.thumbnail_url, a.score AS agg_score "
         "FROM rec_items ri JOIN anime a ON a.id=ri.anime_id WHERE ri.run_id=?")
    params: list = [run_id]
    if status:
        q += " AND ri.status=?"
        params.append(status)
    out = []
    for r in db.query(q + " ORDER BY ri.rank", params):
        d = dict(r)
        d["explanation"] = jload(d["explanation"], {})
        d["signals"] = jload(d["signals"], {})
        out.append(d)
    return out


def decide(db: Database, run_id: int, anime_id: int, status: str) -> None:
    """Record a review decision on a recommendation (persists across sessions)."""
    from ..library import Library
    lib = Library(db)
    db.execute("UPDATE rec_items SET status=?, decided_at=? WHERE run_id=? AND anime_id=?",
               (status, time.time(), run_id, anime_id))
    kind = {"accepted": "accept", "rejected": "reject", "watchlist": "save_later", "watched": "watched",
            "non_anime": "non_anime", "skipped": "skip", "more_like": "more_like", "less_like": "less_like",
            "hide_franchise": "hide_franchise"}.get(status)
    if kind:
        lib.feedback(anime_id, kind, context={"run_id": run_id})
    if status == "accepted":
        # "accept" means "I want to watch this": it goes onto the watchlist
        db.execute("INSERT OR IGNORE INTO user_anime(anime_id) VALUES (?)", (anime_id,))
        db.execute("UPDATE user_anime SET status='plan_to_watch', updated_at=? WHERE anime_id=? AND status IS NULL",
                   (time.time(), anime_id))


def undo_decision(db: Database, run_id: int) -> dict | None:
    from ..library import Library
    r = db.one("SELECT anime_id FROM rec_items WHERE run_id=? AND status!='pending' ORDER BY decided_at DESC LIMIT 1",
               (run_id,))
    if not r:
        return None
    db.execute("UPDATE rec_items SET status='pending', decided_at=NULL WHERE run_id=? AND anime_id=?",
               (run_id, r["anime_id"]))
    last = db.one("SELECT id FROM feedback WHERE anime_id=? AND undone=0 ORDER BY id DESC LIMIT 1", (r["anime_id"],))
    if last:
        Library(db).undo_last_feedback() if db.scalar("SELECT max(id) FROM feedback WHERE undone=0") == last["id"] \
            else db.execute("UPDATE feedback SET undone=1 WHERE id=?", (last["id"],))
    db.execute("DELETE FROM rec_decisions WHERE anime_id=?", (r["anime_id"],))
    return dict(r)
