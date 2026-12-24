"""Discover modes that arrange recommendations into shelves instead of one list.

* ``shelves``       many short rows built from your taste: because you liked X,
                    more from a studio you like, top picks for a theme, movie
                    night, short binges, acclaimed, under the radar...
* ``time_machine``  the best unwatched anime of one year, ranked for you and
                    grouped by season; with no year given, a year you have
                    barely explored.
* ``taste_gaps``    themes, studios, decades and formats you've watched almost
                    nothing of, filled with what fans of your favourites rate.
* ``seen_sweep``    the most popular anime you haven't marked, so you can say
                    what you've already seen (v) or rate it (r + digit). Those
                    titles otherwise keep coming back and the taste profile
                    stays thin.

Every mode still produces an ordinary recommendation run: the item's
explanation carries a ``shelf`` name, and the interfaces show the shelf on the
first row of each group. Nothing here touches files or the network.
"""

from __future__ import annotations

from collections import Counter
from typing import TYPE_CHECKING, Callable

import numpy as np

if TYPE_CHECKING:
    from .engine import Recommender, RecParams, RecResult
    from .profile import TasteModel

SPECIAL_MODES = ("shelves", "time_machine", "taste_gaps", "seen_sweep")
SEASONS = ["WINTER", "SPRING", "SUMMER", "FALL"]
# shelves worth showing for a single title
SAME_STORY = {"You've read the manga", "Continue after the anime", "You know the anime"}


# LIMITS-RESULTS[shelf-pool]: shelves are cut from the best few hundred matches; a shelf that would hold under 3 is dropped
def run_special(rec: Recommender, p: RecParams, model: TasteModel, seed: int, save: bool) -> RecResult:
    from .engine import RecResult
    rng = np.random.default_rng(seed)
    fn = {"shelves": _shelves, "time_machine": _time_machine, "taste_gaps": _taste_gaps,
          "seen_sweep": _seen_sweep}[p.mode]
    items, note = fn(rec, p, model, rng)
    for rank, it in enumerate(items, 1):
        it["rank"] = rank
    run_id = rec._save(p, seed, items, note) if save else 0
    import logging
    logging.getLogger("animehound.recommend").info(
        "recommendation run #%s mode=%s: %d items in %d shelves (seed %s)", run_id, p.mode, len(items),
        len({it["explanation"].get("shelf") for it in items}), seed)
    return RecResult(run_id, items, note, {})


# --------------------------------------------------------------------- helpers

def _pool(rec: Recommender, p: RecParams, model: TasteModel, size: int, **over) -> list[dict]:
    """Ranked candidates (unsaved), honouring the user's filters (obscurity, avoid_runs...)."""
    q = p.model_copy(update={"mode": "general", "count": size, "diversity": 0.1, "name": None, **over})
    items = rec.run(q, model=model, save=False).items
    _note_first_installments(rec, items)
    return items


def _note_first_installments(rec: Recommender, items: list[dict]) -> None:
    """A recommended sequel says where the series starts."""
    F = rec.F
    frs = {int(F.franchise[_row(rec, it)]) for it in items} - {0}
    if not frs:
        return
    first: dict[int, int] = {}
    for j in np.where(np.isin(F.franchise, list(frs)) & ~np.isnan(F.year) & np.isin(F.fmt, [0, 1]))[0]:
        fr = int(F.franchise[j])
        if fr not in first or (F.year[j], F.pop_rank[j]) < (F.year[first[fr]], F.pop_rank[first[fr]]):
            first[fr] = int(j)
    for it in items:
        i = _row(rec, it)
        j = first.get(int(F.franchise[i]))
        if j is not None and j != i and not np.isnan(F.year[i]) and F.year[j] < F.year[i]:
            it["explanation"].setdefault("reasons", []).insert(0, f"Later part of a series: it starts with {F.titles[j]}")


def _row(rec: Recommender, it: dict) -> int:
    return rec.F.index[it["anime_id"]]


def _shelve(items: list[dict], name: str, reason: str) -> list[dict]:
    for it in items:
        ex = it["explanation"]
        ex["shelf"] = name
        if reason and (not ex.get("reasons") or ex["reasons"][0] != reason):
            ex.setdefault("reasons", []).insert(0, reason)
    return items


def _pool_size(rec: Recommender) -> int:
    return 600 if rec.limits.shelf_pool else 2000


def _shortest(rec: Recommender) -> int:
    return 3 if rec.limits.shelf_pool else 1


def _fill(shelves: list[tuple[str, str, Callable[[dict], bool]]], pool: list[dict], per: int,
          total: int, rng, min_size: int = 3) -> list[dict]:
    """Give each shelf its best unused candidates; drop shelves that come out too short."""
    used: set[int] = set()
    titles: set[str] = set()
    out: list[dict] = []
    for name, reason, pred in shelves:
        if len(out) >= total:
            break
        # a little randomness within the shelf so R shows different titles
        cands = [it for it in pool if it["anime_id"] not in used and it["title"].casefold() not in titles
                 and pred(it)]
        uniq: dict[str, dict] = {}
        for it in cands:
            uniq.setdefault(it["title"].casefold(), it)
        cands = list(uniq.values())[: per * 2]
        if len(cands) < (1 if name in SAME_STORY else min_size):
            continue
        keep = sorted(rng.choice(len(cands), size=min(per, len(cands)), replace=False,
                                 p=_rank_weights(len(cands))))
        got = [cands[k] for k in keep]
        used.update(it["anime_id"] for it in got)
        titles.update(it["title"].casefold() for it in got)
        out += _shelve(got, name, reason)
    return out


def _studio(rec: Recommender, s: int) -> str:
    name = rec.F.studio_names[s]
    return name.title() if name == name.lower() else name


def _rank_weights(n: int) -> np.ndarray:
    w = 1.0 / (1.0 + np.arange(n) / 3.0)
    return w / w.sum()


def _per_shelf(count: int) -> int:
    return max(5, min(12, count // 8))


def _main_studios(rec: Recommender, i: int) -> list[int]:
    row = rec.F.S[i]
    if not row.nnz:
        return []
    top = row.data.max()
    return [int(c) for c, v in zip(row.indices, row.data) if v >= 0.6 * top]


def _has_tag(rec: Recommender, i: int, col: int) -> bool:
    X = rec.F.X
    return bool((X.indices[X.indptr[i]:X.indptr[i + 1]] == col).any())


def _known_rows(rec: Recommender, model: TasteModel) -> np.ndarray:
    """Rows of everything the user has seen, rated or owns."""
    st = rec._state_sets()
    ids = st["watched"] | st["rated"] | st["owned"] | {a for a, w in model.weights.items() if w > 0}
    return np.array(sorted(rec.F.index[a] for a in ids if a in rec.F.index), dtype=np.int64)


def _bare(rec: Recommender, i: int, score: float, reasons: list[str]) -> dict:
    """An item for modes that aren't ranked by taste (seen-it sweep)."""
    F = rec.F
    row = F.X[i]
    tags = [F.tag_names[c] for c, _ in sorted(zip(row.indices, row.data), key=lambda t: -t[1])[:6]]
    y = F.year[i]
    return {"anime_id": int(F.ids[i]), "rank": 0, "score": round(float(score), 4), "title": F.titles[i],
            "year": None if np.isnan(y) else int(y), "format": F.formats[F.fmt[i]],
            "explanation": {"reasons": reasons, "mismatches": [], "matching_tags": tags, "related_library": [],
                            "signals": {}, "contributions": {}, "metadata_confidence": None,
                            "sources": ["offline catalog"],
                            "popularity_percentile": round(float(1 - F.pop_rank[i]), 3)}}


def _is_niche(F, i: int) -> bool:
    return F.pop_rank[i] >= 0.6 if np.isnan(F.members[i]) else F.members[i] < (8_000 if F.medium == "manga" else 60_000)


def _fame(F, i: int) -> str:
    n = F.members[i]
    if np.isnan(n):
        return "Listed by nearly every database."
    return f"{int(n):,} people {'rated' if F.medium == 'manga' else 'list'} it."


def _distinct_tags(rec: Recommender, model: TasteModel, n: int) -> list[int]:
    F = rec.F
    pv = model.pos_vec
    cols = [int(c) for c in np.argsort(-pv) if pv[c] > 0]
    # LIMITS-RESULTS[safety-child-taste]: safety rule by Claude, no switch: nor as a shelf
    return [c for c in cols if not F.is_genre[c] and not F.no_theme[c]][:n]


def _genre_tags(rec: Recommender, model: TasteModel, n: int) -> list[int]:
    F = rec.F
    pv = model.pos_vec
    return [int(c) for c in np.argsort(-pv) if pv[c] > 0 and F.is_genre[c]][:n]


def _pick(rng, xs: list, k: int) -> list:
    if len(xs) <= k:
        return list(xs)
    w = _rank_weights(len(xs))
    return [xs[j] for j in sorted(rng.choice(len(xs), size=k, replace=False, p=w))]


# --------------------------------------------------------------------- shelves

def _shelves(rec: Recommender, p: RecParams, model: TasteModel, rng) -> tuple[list[dict], str | None]:
    F = rec.F
    per = _per_shelf(p.count)
    pool = _pool(rec, p, model, max(_pool_size(rec), p.count * 8))
    if not pool:
        return [], "Nothing to recommend yet: rate a few anime in the Library first (r then a digit)."
    personal: list[tuple[str, str, Callable]] = []
    general: list[tuple[str, str, Callable]] = []

    # the same story in the other medium
    cross_pool: list[dict] = []
    if rec.cross and rec.cross.known:
        cross_pool = _pool(rec, p, model, max(40, per * 4), only_anime=list(rec.cross.known), require_evidence=False,
                           rest_seen=False)
        ids = {it["anime_id"] for it in cross_pool}
        pool += [it for it in cross_pool if it["anime_id"] not in {x["anime_id"] for x in pool}]
        if F.medium == "manga":
            more = {i for i in ids if rec.cross.known[i].get("end")}
            personal.append(("Continue after the anime", "", lambda it: it["anime_id"] in more))
            personal.append(("You know the anime", "", lambda it: it["anime_id"] in ids))
        else:
            personal.append(("You've read the manga", "", lambda it: it["anime_id"] in ids))

    # because you liked X: the library titles candidates most often resemble
    liked = {F.titles[F.index[a]] for a, w in model.weights.items() if w >= 0.5 and a in F.index}
    src = Counter(t for it in pool for t in it["explanation"].get("related_library", [])[:1])
    because = [t for t, c in src.most_common(12) if c >= 3]
    because = sorted(because, key=lambda t: t not in liked)  # favourites first
    for t in _pick(rng, because, 3):
        personal.append((f"Because you liked {t}", f"Close to {t}",
                         lambda it, t=t: t in it["explanation"].get("related_library", [])))

    # authors you like (manga; for anime the staff list is too long to mean "by")
    if F.medium == "manga" and model.staff_aff.any():
        P = F.P.tocsr()
        by = Counter(int(c) for it in pool for c in P.indices[P.indptr[_row(rec, it)]:P.indptr[_row(rec, it) + 1]])
        authors = [int(c) for c in np.argsort(-model.staff_aff)[:400] if model.staff_aff[c] > 0 and by[int(c)] >= 3][:6]
        for c in _pick(rng, authors, 2):
            name = F.staff_names[c]
            personal.append((f"More by {name}", f"By {name}, whose work you've read",
                             lambda it, c=c: c in P.indices[P.indptr[_row(rec, it)]:P.indptr[_row(rec, it) + 1]]))

    # studios you like
    studio_n = Counter(s for it in pool for s in _main_studios(rec, _row(rec, it)))
    studios = [s for s in np.argsort(-model.studio_aff) if model.studio_aff[s] > 0 and studio_n[int(s)] >= 3][:6]
    for s in _pick(rng, [int(s) for s in studios], 2):
        name = _studio(rec, s)
        personal.append((f"More from {name}", f"Made by {name}, a studio behind anime you like",
                         lambda it, s=s: s in _main_studios(rec, _row(rec, it))))

    # themes and genres you like
    for c in _pick(rng, _distinct_tags(rec, model, 15), 3):
        tag = F.tag_names[c]
        personal.append((f"{tag.capitalize()} you haven't {'read' if F.medium == 'manga' else 'seen'}",
                         f"Has '{tag}', a theme you keep coming back to",
                         lambda it, c=c: _has_tag(rec, _row(rec, it), c)))
    for c in _pick(rng, _genre_tags(rec, model, 5), 1):
        tag = F.tag_names[c]
        personal.append((f"Best {tag} for you", "", lambda it, c=c: _has_tag(rec, _row(rec, it), c)))

    fmt = lambda it: it["format"]  # noqa: E731
    eps = lambda it: F.episodes[_row(rec, it)]  # noqa: E731
    score = lambda it: F.score[_row(rec, it)]  # noqa: E731
    sig = lambda it, k: it["explanation"].get("signals", {}).get(k, 0)  # noqa: E731
    general += [
        ("Fans of your favourites love these", "", lambda it: sig(it, "fans") >= 0.995),
        ("Acclaimed (8.0+)", "", lambda it: score(it) >= 8.0),
        ("Under the radar", "Well liked, but few people know it",
         lambda it: _is_niche(F, _row(rec, it)) and (np.isnan(score(it)) or score(it) >= 7.0)),
        ("Old-school (before 2000)", "", lambda it: (it["year"] or 9999) < 2000),
        ("Recent (2020 and later)", "", lambda it: (it["year"] or 0) >= 2020),
    ]
    general += [
        ("One-shots", "A complete story in one sitting", lambda it: fmt(it) == "ONE_SHOT"),
        ("Short and finished (up to 40 chapters)", "Complete, and short enough for a weekend",
         lambda it: 2 <= eps(it) <= 40 and F.status[_row(rec, it)] == "FINISHED"),
        ("Long and finished (150+ chapters)", "Complete: no waiting for the next chapter",
         lambda it: eps(it) >= 150 and F.status[_row(rec, it)] == "FINISHED"),
    ] if F.medium == "manga" else [
        ("Movie night", "A film: one evening, done", lambda it: fmt(it) == "MOVIE"),
        ("Short binges (13 episodes or fewer)", "A short series you can finish in a weekend",
         lambda it: fmt(it) == "TV" and eps(it) <= 13),
        ("OVAs and specials", "", lambda it: fmt(it) in ("OVA", "ONA", "SPECIAL")),
        ("Long runs to sink into (40+ episodes)", "", lambda it: fmt(it) == "TV" and eps(it) >= 40),
    ]
    rng.shuffle(general)
    if len(personal) > 1:     # keep one "because you liked" first, vary the rest
        rest = personal[1:]
        rng.shuffle(rest)
        personal = personal[:1] + rest
    # interleave so personal shelves aren't all at the top
    order: list = []
    while personal or general:
        if personal:
            order.append(personal.pop(0))
        if general:
            order.append(general.pop(0))
    order.append(("More for you", "", lambda it: True))
    items = _fill(order, pool, per, p.count, rng, _shortest(rec))
    note = None
    if model.n_positive < 10:
        note = (f"Your taste profile has only {model.n_positive} liked title(s). Rate a few more (Library: r then "
                "a digit), or run the seen-it sweep, for sharper shelves.")
    return items, note


# ---------------------------------------------------------------- time machine

def _time_machine(rec: Recommender, p: RecParams, model: TasteModel, rng) -> tuple[list[dict], str | None]:
    F = rec.F
    known = _known_rows(rec, model)
    seen_years = Counter(int(F.year[i]) for i in known if not np.isnan(F.year[i]))
    year = p.year_min or p.year_max
    picked = year is None
    if picked:
        years = np.nan_to_num(F.year, nan=0).astype(int)
        good = (np.nan_to_num(F.score, nan=0) >= 7.0) & (p.include_adult | ~F.adult)
        cand = list(range(1975, int(years.max())))
        w = np.array([float(np.sum(good & (years == y))) / (1 + 3 * seen_years.get(y, 0)) for y in cand])
        if w.sum() <= 0:
            return [], "No year with enough rated anime to explore."
        year = int(cand[int(rng.choice(len(cand), p=w / w.sum()))])
    pool = _pool(rec, p, model, max(200, p.count * 3), year_min=year, year_max=year, require_evidence=False,
                 weights={**p.weights, "reception": 0.9, "community": 0.8})
    seasons = {r[0]: r[1] for r in rec.db.query(
        f"SELECT id, season FROM anime WHERE id IN ({','.join('?' * len(pool))})", [it["anime_id"] for it in pool])} \
        if pool else {}
    pool = pool[: p.count]
    groups: dict[str, list[dict]] = {}
    for it in pool:
        s = (seasons.get(it["anime_id"]) or "").upper()
        label = f"{s.capitalize()} {year}" if s in SEASONS else f"{year}, season unknown"
        groups.setdefault(label, []).append(it)
    order = sorted(groups, key=lambda g: next((k for k, s in enumerate(SEASONS) if g.upper().startswith(s)), 9))
    items = []
    for g in order:
        items += _shelve(groups[g], g, f"Among the best of {year} for you")
    n_seen = seen_years.get(year, 0)
    note = (f"Time machine: {year}{' (picked at random from years you have barely explored)' if picked else ''}. "
            f"You know {n_seen} {rec.medium} from {year}. Type a year in the box (e.g. 1994) to pick one.")
    return items, note


# ------------------------------------------------------------------ taste gaps

def _taste_gaps(rec: Recommender, p: RecParams, model: TasteModel, rng) -> tuple[list[dict], str | None]:
    F = rec.F
    per = _per_shelf(p.count)
    pool = _pool(rec, p, model, max(_pool_size(rec), p.count * 8), novelty=1.0, include_franchise_installments=False,
                 weights={**p.weights, "tag_affinity": 0.25, "similar_liked": 0.5, "community": 1.5,
                          "reception": 0.7, "cluster": 0.0})
    if not pool:
        return [], "Nothing to work from yet: rate a few anime in the Library first."
    known = _known_rows(rec, model)
    nk = max(1, len(known))
    top = pool[:400]
    rows = [_row(rec, it) for it in top]
    rank_w = 1.0 / (1.0 + np.arange(len(top)) / 50.0)
    gaps: list[tuple[float, str, str, Callable]] = []

    # themes: common among what fans of your favourites like, rare in what you've watched
    Xk = F.X[known] if len(known) else None
    seen_tag = np.asarray((Xk > 0).sum(axis=0)).ravel() if Xk is not None else np.zeros(F.X.shape[1])
    Xc = F.X[rows]
    support = np.asarray((Xc > 0).T @ rank_w).ravel()
    count = np.asarray((Xc > 0).sum(axis=0)).ravel()
    disliked = model.neg_vec > 0.05 if model.neg_vec.any() else np.zeros(F.X.shape[1], dtype=bool)
    hidden = np.zeros(F.X.shape[1], dtype=bool)
    hidden[list(model.hidden_tags)] = True
    # LIMITS-RESULTS[safety-child-taste]: safety rule by Claude, no switch: child-character tags are not offered as a gap
    hidden |= F.no_theme
    for c in np.argsort(-support)[:300]:
        c = int(c)
        if count[c] < 4 or disliked[c] or hidden[c]:
            continue
        # a gap: much rarer in what you know than among what fans of your favourites like
        seen_share, cand_share = seen_tag[c] / nk, count[c] / len(top)
        if seen_share >= 0.35 * cand_share:
            continue
        tag = F.tag_names[c]
        k = int(seen_tag[c])
        gaps.append((float(support[c]) * (1 - seen_share / cand_share), f"Under-explored: {tag} (you know {k})",
                     f"You know {k} {rec.medium} with '{tag}', fewer than your taste suggests",
                     lambda it, c=c: _has_tag(rec, _row(rec, it), c)))

    # studios you've never watched that keep showing up
    seen_studio = Counter(s for i in known for s in _main_studios(rec, int(i)))
    studio_w: Counter = Counter()
    for w, i in zip(rank_w, rows):
        for s in _main_studios(rec, i):
            studio_w[s] += w
    for s, w in studio_w.most_common(30):
        if seen_studio[s] == 0 and sum(1 for i in rows if s in _main_studios(rec, i)) >= 4:
            name = _studio(rec, s)
            gaps.append((w * 0.8, f"Under-explored: studio {name} (you know none)",
                         f"You haven't seen anything from {name}",
                         lambda it, s=s: s in _main_studios(rec, _row(rec, it))))

    # decades and formats
    dec_seen = Counter(int(F.year[i]) // 10 * 10 for i in known if not np.isnan(F.year[i]))
    dec_w: Counter = Counter()
    for w, it in zip(rank_w, top):
        if it["year"]:
            dec_w[it["year"] // 10 * 10] += w
    for d, w in dec_w.items():
        n_d = sum(1 for it in top if it["year"] and it["year"] // 10 * 10 == d)
        if n_d >= 4 and dec_seen[d] / nk < 0.35 * n_d / len(top):
            gaps.append((w * 0.7, f"Under-explored: the {d}s (you know {dec_seen[d]})", f"From the {d}s, a decade you've skipped",
                         lambda it, d=d: bool(it["year"]) and it["year"] // 10 * 10 == d))
    fmt_seen = Counter(F.formats[F.fmt[i]] for i in known)
    for f, label in ((("ONE_SHOT", "one-shots"), ("MANHWA", "Korean manhwa")) if F.medium == "manga" else
                     (("MOVIE", "movies"), ("OVA", "OVAs"))):
        n_f = sum(1 for it in top if it["format"] == f)
        if n_f >= 4 and fmt_seen[f] / nk < 0.35 * n_f / len(top):
            gaps.append((0.5, f"Under-explored: {label} (you know {fmt_seen[f]})", f"You rarely watch {label}",
                         lambda it, f=f: it["format"] == f))

    gaps.sort(key=lambda g: -g[0])
    total_support = float(rank_w.sum()) or 1.0
    gaps = [(w / total_support, n, r, f) for w, n, r, f in gaps]
    chosen = _pick(rng, gaps[:24], max(4, p.count // per + 2))
    items = _fill([(n, r, f) for _, n, r, f in chosen], pool, per, p.count, rng, _shortest(rec))
    note = None if items else ("No clear gaps found: either you've watched widely, or the taste profile is still thin "
                               "(rate more anime, or try seen_sweep).")
    return items, note


# ------------------------------------------------------------------ seen sweep

# LIMITS-RESULTS[sweep]: TV, films and ONA only, one per franchise
def _seen_sweep(rec: Recommender, p: RecParams, model: TasteModel, rng) -> tuple[list[dict], str | None]:
    F = rec.F
    st = rec._state_sets()
    skip = st["watched"] | st["rated"] | st["decided"] | st["owned"] | st["not_interested"]
    # LIMITS-RESULTS[safety-minors]: safety rule by Claude, no switch: sexual content involving minors
    ok = rec._origin_ok() & ~F.minors & (p.include_adult | ~F.adult)
    if rec.limits.sweep:
        ok &= np.isin(F.fmt, [F.formats.index(f) for f in ("TV", "MOVIE", "ONA", "MANGA", "MANHWA") if f in F.formats])
    if F.duplicate is not None and rec.limits.duplicates:
        ok &= ~F.duplicate
    if p.decades:
        dm = np.zeros(F.n, dtype=bool)
        for d in p.decades:
            dm |= (F.year >= d) & (F.year < d + 10)
        ok &= dm
    # LIMITS-RESULTS[resting]: in the sweep, titles offered twice and left alone
    if p.rest_seen:
        for a, points in rec._shown_undecided().items():      # offered twice and left alone: probably never seen
            i = F.index.get(a)
            if i is not None and points >= 2:
                ok[i] = False
    order = np.argsort(F.pop_rank, kind="stable")
    fr_seen: set[int] = set()
    for a in skip:  # seen one installment = probably know the franchise; offer the next most popular only once
        i = F.index.get(a)
        if i is not None and F.franchise[i]:
            fr_seen.add(int(F.franchise[i]))
    members: dict[int, list[int]] = {}
    for i in np.where(ok & (F.franchise != 0))[0]:
        members.setdefault(int(F.franchise[i]), []).append(int(i))
    picked: list[int] = []
    for i in order:
        i = int(i)
        if not ok[i] or int(F.ids[i]) in skip:
            continue
        fr = int(F.franchise[i]) if rec.limits.sweep else 0
        if fr and fr in fr_seen:
            continue
        if fr:
            fr_seen.add(fr)
            # the most popular entry is often a sequel: offer the earliest similarly well-known one
            near = [j for j in members.get(fr, [i]) if F.pop_rank[j] <= F.pop_rank[i] + 0.03
                    and not np.isnan(F.year[j]) and int(F.ids[j]) not in skip]
            if near:
                i = min(near, key=lambda j: (F.year[j], F.fmt[j] != 0, F.pop_rank[j]))
        picked.append(i)
        if len(picked) >= p.count:
            break
    groups: dict[str, list[dict]] = {}
    for i in picked:
        y = F.year[i]
        label = f"{int(y) // 10 * 10}s hits" if not np.isnan(y) else "Hits, year unknown"
        groups.setdefault(label, []).append(
            _bare(rec, i, 1 - F.pop_rank[i],
                  [_fame(F, i) + (" Read it? v = read" if F.medium == "manga" else " Seen it? v = seen")
                   + ", r then 1-9 = also rate it, n = not interested, s = not sure"]))
    items = []
    for g in sorted(groups, key=lambda g: g, reverse=True):
        for it in groups[g]:
            it["explanation"]["shelf"] = g
        items += groups[g]
    note = ("Seen-it sweep: mark what you've already watched (v, or r then a digit to rate it too). It keeps those "
            "titles out of your recommendations and sharpens the taste profile.")
    return items, note


__all__ = ["SPECIAL_MODES", "run_special"]
