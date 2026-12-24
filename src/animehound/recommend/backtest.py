"""How well does the recommender know you? Hide a title you love, see where it ranks.

For every title you rated highly, that title and everything related to it
(sequels, side stories, the whole franchise) is removed from your taste
profile. Then the whole catalog is ranked and the hidden title looked up. A
good engine puts it near the top. Nothing is saved.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field

import numpy as np

from .engine import Recommender, RecParams
from .profile import build_model, training_weights


@dataclass
class Backtest:
    pool: int = 0                                            # titles each hidden one competes with
    ranks: list[tuple[int, str]] = field(default_factory=list)      # (rank, title), best first

    def hits(self, k: int) -> int:
        return sum(1 for r, _t in self.ranks if r <= k)

    @property
    def median(self) -> int | None:
        return int(np.median([r for r, _t in self.ranks])) if self.ranks else None


def _relatives(db, F) -> dict[int, set[int]]:
    adj: dict[int, set[int]] = defaultdict(set)
    for a, b in db.query("SELECT anime_id, related_id FROM anime_relations"):
        i, j = F.index.get(a), F.index.get(b)
        if i is not None and j is not None:
            adj[i].add(j)
            adj[j].add(i)
    return adj


def related_rows(F, adj: dict[int, set[int]], i: int, depth: int = 3) -> set[int]:
    seen, edge = {i}, {i}
    for _ in range(depth):
        edge = {y for x in edge for y in adj.get(x, ())} - seen
        seen |= edge
        if len(seen) > 400:
            break
    return seen | set(np.flatnonzero(F.franchise == F.franchise[i]).tolist())


def backtest(rec: Recommender, *, min_rating: float = 8.0, limit: int = 60,
             params: RecParams | None = None, loved: list[int] | None = None) -> Backtest:
    db, F = rec.db, rec.F
    p = params or RecParams(seed=1)
    weights = training_weights(db)
    if loved is None:
        loved = [r[0] for r in db.query("SELECT anime_id FROM user_anime WHERE rating>=? OR favorite=1 "
                                        "ORDER BY rating DESC, anime_id LIMIT ?", (min_rating, limit))]
        if F.medium == "manga":          # few people rate chapters: finishing something long counts as loving it
            loved += [r[0] for r in db.query("SELECT anime_id FROM user_anime WHERE rating IS NULL AND episodes_watched>=40 "
                                             "AND status IN ('completed','watching') ORDER BY anime_id*7919 % 1009 LIMIT ?",
                                             (max(0, limit - len(loved)),))]
    loved = [a for a in loved if a in F.index]
    adj = _relatives(db, F)
    # LIMITS-RESULTS[safety-minors]: safety rule by Claude, no switch: the test ranks against what can be recommended
    base = rec._origin_ok() & ~F.minors & ~np.array([s == "UPCOMING" for s in F.status])
    base &= ~np.isin(F.fmt, [F.formats.index(f) for f in p.exclude_formats if f in F.formats])
    if F.duplicate is not None:
        base &= ~F.duplicate
    out = Backtest()
    for a in loved:
        i = F.index[a]
        hide = related_rows(F, adj, i)
        rest = {k: v for k, v in weights.items() if F.index.get(k) not in hide}
        if not any(v > 0 for v in rest.values()):
            continue
        mask = base.copy()
        mask[[F.index[k] for k in rest if k in F.index]] = False
        mask[list(hide)] = False
        mask[i] = True
        total = rec._rank(p, build_model(db, F, rest), mask, np.random.default_rng(0))[0]
        out.ranks.append((int((total[mask] > total[i]).sum()) + 1, F.titles[i]))
        out.pool = max(out.pool, int(mask.sum()))
    out.ranks.sort()
    return out


__all__ = ["Backtest", "backtest", "related_rows"]
