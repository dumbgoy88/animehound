"""Taste modeling: training weights, tag affinity, clusters, manual profiles."""

from __future__ import annotations

import math
import time
from dataclasses import dataclass, field

import numpy as np
import scipy.sparse as sp

from ..catalog.normalize import norm_tag
from ..db import Database, jdump, jload
from .features import Features, _l2, medium_of

FEEDBACK_WEIGHT = {"loved": 2.0, "liked": 1.2, "more_like": 1.0, "disliked": -1.5, "less_like": -0.8,
                   "dropped": -1.0, "not_interested": -0.6, "reject": -0.25, "accept": 0.25, "save_later": 0.2}


@dataclass
class TasteModel:
    weights: dict[int, float]                 # anime_id -> training weight (+ like / - dislike)
    pos_vec: np.ndarray                       # tag-space positive profile (unit)
    neg_vec: np.ndarray                       # tag-space negative profile (unit or zeros)
    studio_aff: np.ndarray
    staff_aff: np.ndarray
    decade_pref: dict[int, float]
    format_pref: np.ndarray
    personal_pos: dict[int, float] = field(default_factory=dict)   # tag column -> weight from personal tags
    personal_neg: dict[int, float] = field(default_factory=dict)
    hidden_tags: set[int] = field(default_factory=set)              # tag columns
    n_positive: int = 0
    n_negative: int = 0


def training_weights(db: Database) -> dict[int, float]:
    """Explicit feedback dominates; ownership alone is a weak signal."""
    w: dict[int, float] = {}
    manga = medium_of(db) == "manga"
    for r in db.query("SELECT * FROM user_anime WHERE exclude_training=0"):
        a, v = r["anime_id"], 0.0
        if r["rating"] is not None:
            v += (r["rating"] - 5.5) / 2.0               # 10 -> +2.25, 3 -> -1.25
        elif manga and r["episodes_watched"] and r["status"] in ("completed", "watching"):
            v += min(1.5, 0.3 + 0.4 * math.log10(1 + r["episodes_watched"]))     # 10 chapters 0.7, 300 chapters 1.3
        elif r["status"] == "completed":
            v += 0.5
        if r["favorite"]:
            v += 1.5
        if r["status"] == "dropped":
            v -= 1.0
        if r["not_interested"]:
            v -= 0.6
        if v:
            w[a] = v
    for r in db.query("SELECT anime_id, kind, count(*) c FROM feedback WHERE undone=0 AND anime_id IS NOT NULL "
                      "GROUP BY 1, 2"):
        fw = FEEDBACK_WEIGHT.get(r["kind"])
        if fw:
            w[r["anime_id"]] = w.get(r["anime_id"], 0.0) + fw * min(2, r["c"])
    excluded = {r[0] for r in db.query("SELECT anime_id FROM user_anime WHERE exclude_training=1")}
    owned = db.query("SELECT DISTINCT eff_anime_id FROM release_effective WHERE eff_anime_id IS NOT NULL "
                     "AND eff_class IN ('anime','probable') AND status!='missing'")
    for (a,) in owned:
        if a not in w and a not in excluded:
            w[a] = 0.15  # "downloaded" is not "enjoyed"
    for a in excluded:
        w.pop(a, None)
    return {a: v for a, v in w.items() if abs(v) > 1e-9}


def build_model(db: Database, F: Features, weights: dict[int, float] | None = None) -> TasteModel:
    weights = training_weights(db) if weights is None else weights
    rows = [(F.index[a], v) for a, v in weights.items() if a in F.index]
    pos = [(i, v) for i, v in rows if v > 0]
    neg = [(i, -v) for i, v in rows if v < 0]

    def agg(M: sp.csr_matrix, items) -> np.ndarray:
        if not items:
            return np.zeros(M.shape[1])
        idx = np.array([i for i, _ in items])
        ww = np.array([v for _, v in items])
        vec = np.asarray(M[idx].T @ ww).ravel()
        nrm = np.linalg.norm(vec)
        return vec / nrm if nrm else vec

    pos_vec, neg_vec = agg(F.X, pos), agg(F.X, neg)
    # LIMITS-RESULTS[safety-child-taste]: safety rule by Claude, no switch: child-character tags never count as a taste
    if F.no_theme is not None:
        pos_vec[F.no_theme] = 0      # never learned as a taste, see safety.py
    # Personal tags map onto provider tags by normalized name, with user weights.
    personal_pos, personal_neg = {}, {}
    for r in db.query("SELECT t.norm, t.weight, u.polarity, count(*) c FROM user_tags u JOIN tags t ON t.id=u.tag_id "
                      "WHERE u.confirmed=1 GROUP BY t.id, u.polarity"):
        col = F.tag_norm_col.get(r["norm"])
        if col is None:
            continue
        if r["polarity"] > 0:
            personal_pos[col] = personal_pos.get(col, 0) + r["weight"] * min(3.0, 1 + 0.2 * r["c"])
        elif r["polarity"] < 0:
            personal_neg[col] = personal_neg.get(col, 0) + r["weight"] * min(3.0, 1 + 0.2 * r["c"])
    if personal_pos:
        boost = np.zeros_like(pos_vec)
        for c, v in personal_pos.items():
            boost[c] = v * F.tag_idf[c]
        nb = np.linalg.norm(boost)
        if nb:
            pos_vec = pos_vec + 0.5 * boost / nb
            pos_vec /= np.linalg.norm(pos_vec)
    if personal_neg:
        nb = np.zeros_like(neg_vec)
        for c, v in personal_neg.items():
            nb[c] = v * F.tag_idf[c]
        neg_vec = neg_vec + nb / (np.linalg.norm(nb) or 1)
        neg_vec /= np.linalg.norm(neg_vec) or 1
    hidden = set()
    for (v,) in db.query("SELECT value FROM hidden WHERE kind='tag'"):
        c = F.tag_norm_col.get(norm_tag(v))
        if c is None and v.isdigit():
            nm = db.scalar("SELECT norm FROM tags WHERE id=?", (int(v),))
            c = F.tag_norm_col.get(nm) if nm else None
        if c is not None:
            hidden.add(c)
    decade: dict[int, float] = {}
    fmt = np.zeros(7)
    for i, v in pos:
        y = F.year[i]
        if not np.isnan(y):
            d = int(y) // 10 * 10
            decade[d] = decade.get(d, 0) + v
        fmt[F.fmt[i]] += v
    tot = sum(decade.values()) or 1
    decade = {d: v / tot for d, v in decade.items()}
    fmt = fmt / (fmt.sum() or 1)
    return TasteModel(weights=weights, pos_vec=pos_vec, neg_vec=neg_vec, studio_aff=agg(F.S, pos),
                      staff_aff=agg(F.P, pos), decade_pref=decade, format_pref=fmt,
                      personal_pos=personal_pos, personal_neg=personal_neg, hidden_tags=hidden,
                      n_positive=len(pos), n_negative=len(neg))


# ---------------------------------------------------------------------------
# Clustering
# ---------------------------------------------------------------------------

@dataclass
class Cluster:
    name: str
    members: list[int]          # anime ids
    centroid: np.ndarray
    top_tags: list[str]


def cluster_tastes(F: Features, weights: dict[int, float], k: int | None = None, seed: int = 7,
                   min_weight: float = 0.5) -> list[Cluster]:
    liked = [(F.index[a], v) for a, v in weights.items() if v >= min_weight and a in F.index]
    liked = [(i, v) for i, v in liked if F.n_tags[i] > 0]
    if len(liked) < 2:
        return []
    idx = np.array([i for i, _ in liked])
    w = np.array([v for _, v in liked])
    Xl = F.X[idx].toarray()
    # LIMITS-RESULTS[safety-child-taste]: safety rule by Claude, no switch: nor do they name a taste cluster
    if F.no_theme is not None:
        Xl[:, F.no_theme] = 0
    k = k or int(np.clip(round(np.sqrt(len(liked) / 2)), 1, 8))
    k = min(k, len(liked))
    # farthest-first init (deterministic), then spherical k-means
    rng = np.random.default_rng(seed)
    centers = [int(np.argmax(w))]
    for _ in range(1, k):
        sims = np.max(Xl @ Xl[centers].T, axis=1)
        centers.append(int(np.argmin(sims)))
    C = Xl[centers].copy()
    assign = np.zeros(len(liked), dtype=int)
    for _ in range(25):
        new = np.argmax(Xl @ C.T, axis=1)
        if (new == assign).all() and _:
            break
        assign = new
        for j in range(k):
            m = assign == j
            if m.any():
                c = (Xl[m] * w[m, None]).sum(axis=0)
                C[j] = c / (np.linalg.norm(c) or 1)
            else:
                C[j] = Xl[rng.integers(len(liked))]
    out = []
    for j in range(k):
        m = assign == j
        if not m.any():
            continue
        top = np.argsort(-C[j])[:6]
        names = [F.tag_names[t] for t in top if C[j][t] > 0]
        distinct = [nm for t, nm in zip(top, names) if not F.is_genre[t]][:3] or names[:3]
        out.append(Cluster(name=" / ".join(distinct) or f"cluster {j + 1}",
                           members=[int(F.ids[idx[i]]) for i in np.where(m)[0]], centroid=C[j],
                           top_tags=names))
    return sorted(out, key=lambda c: -len(c.members))


def save_auto_profiles(db: Database, clusters: list[Cluster]) -> None:
    with db.tx():
        db.execute("DELETE FROM taste_profiles WHERE kind='auto'")
        for c in clusters:
            name = c.name
            n = 2
            while db.scalar("SELECT 1 FROM taste_profiles WHERE name=?", (name,)):
                name = f"{c.name} ({n})"
                n += 1
            db.execute("INSERT INTO taste_profiles(name, kind, definition, updated_at) VALUES (?, 'auto', ?, ?)",
                       (name, jdump({"seed_anime": c.members, "tags": c.top_tags}), time.time()))


def profile_vector(db: Database, F: Features, profile_id: int) -> tuple[str, np.ndarray, list[int]]:
    """A manual or auto profile -> (name, unit tag vector, seed anime ids)."""
    r = db.one("SELECT * FROM taste_profiles WHERE id=?", (profile_id,))
    if r is None:
        raise KeyError(profile_id)
    d = jload(r["definition"], {})
    seeds = [a for a in d.get("seed_anime", []) if a in F.index]
    vec = np.zeros(F.X.shape[1])
    if seeds:
        vec += np.asarray(F.X[[F.index[a] for a in seeds]].sum(axis=0)).ravel()
    tags = d.get("tags", [])
    tw = d.get("tag_weights", {})
    for t in tags:
        c = F.tag_norm_col.get(norm_tag(t))
        if c is not None:
            vec[c] += float(tw.get(t, 1.0)) * F.tag_idf[c] * (0.3 if seeds else 1.0)
    nrm = np.linalg.norm(vec)
    return r["name"], (vec / nrm if nrm else vec), seeds


def tags_vector(F: Features, tag_names: list[str]) -> np.ndarray:
    vec = np.zeros(F.X.shape[1])
    for t in tag_names:
        c = F.tag_norm_col.get(norm_tag(t))
        if c is not None:
            vec[c] = F.tag_idf[c]
    nrm = np.linalg.norm(vec)
    return vec / nrm if nrm else vec


def save_manual_profile(db: Database, name: str, seed_anime: list[int], tags: list[str],
                        tag_weights: dict[str, float] | None = None) -> int:
    db.execute("INSERT INTO taste_profiles(name, kind, definition, updated_at) VALUES (?, 'manual', ?, ?) "
               "ON CONFLICT(name) DO UPDATE SET definition=excluded.definition, updated_at=excluded.updated_at",
               (name, jdump({"seed_anime": seed_anime, "tags": tags, "tag_weights": tag_weights or {}}), time.time()))
    return db.scalar("SELECT id FROM taste_profiles WHERE name=?", (name,))
