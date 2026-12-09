"""Catalog feature matrices for the recommender (built once, cached in-process).

All matrices are scipy CSR with one row per catalog entry:

* ``X``  tag matrix, IDF-weighted, rows L2-normalized (cosine-ready). Meta
  tags (production country, "based on a manga", ...) are excluded; tags from
  several sources merge by max relevance.
* ``S``  studio membership (main studios weight 1, producers 0.3), normalized.
* ``P``  staff matrix (directors/writers/composers/designers), normalized.
* ``G``  community recommendation graph (row-normalized transition matrix).
"""

from __future__ import annotations

import math
import threading
from dataclasses import dataclass

import numpy as np
import scipy.sparse as sp

from ..catalog.normalize import GENRE_TAGS, META_TAGS
from ..db import Database

ROLE_WEIGHTS = {"director": 1.0, "writer": 0.8, "original_creator": 0.8, "composer": 0.5,
                "character_design": 0.6, "art_director": 0.4, "animation_director": 0.3,
                "sound_director": 0.2}
FORMATS = ["TV", "MOVIE", "OVA", "ONA", "SPECIAL", "MUSIC", "UNKNOWN"]


def _l2(m: sp.csr_matrix) -> sp.csr_matrix:
    norms = np.sqrt(np.asarray(m.multiply(m).sum(axis=1)).ravel())
    norms[norms == 0] = 1
    return sp.csr_matrix(sp.diags(1 / norms) @ m)


@dataclass
class Features:
    ids: np.ndarray            # local anime ids
    index: dict[int, int]      # anime id -> row
    titles: list[str]
    X: sp.csr_matrix
    tag_ids: np.ndarray        # column -> tags.id
    tag_names: list[str]
    tag_idf: np.ndarray
    tag_col: dict[int, int]    # tags.id -> column
    tag_norm_col: dict[str, int]
    is_genre: np.ndarray
    n_tags: np.ndarray         # tags per row (metadata richness)
    S: sp.csr_matrix
    studio_names: list[str]
    P: sp.csr_matrix
    staff_names: list[str]
    G: sp.csr_matrix
    in_degree: np.ndarray
    year: np.ndarray           # float, nan unknown
    fmt: np.ndarray            # int index into FORMATS
    episodes: np.ndarray       # float, nan unknown
    duration: np.ndarray       # seconds per episode, nan unknown
    pop_rank: np.ndarray       # 0 popular .. 1 obscure
    score: np.ndarray          # nan unknown
    franchise: np.ndarray
    origin: list[str | None]
    adult: np.ndarray
    status: list[str | None]
    version: str
    duplicate: np.ndarray = None   # thin duplicate of another catalog entry

    @property
    def n(self) -> int:
        return len(self.ids)


_cache: dict[str, Features] = {}
_lock = threading.Lock()


def catalog_version(db: Database) -> str:
    r = db.one("SELECT count(*) n, max(updated_at) u, (SELECT count(*) FROM anime_tags) t, "
               "(SELECT count(*) FROM anime WHERE duplicate_of IS NOT NULL) d, "
               "(SELECT count(*) FROM anime_recs) g, (SELECT count(*) FROM anime_staff) s FROM anime")
    return f"{db.path}:{r['n']}:{r['u']}:{r['t']}:{r['g']}:{r['s']}:{r['d']}"


def load_features(db: Database, force: bool = False) -> Features:
    ver = catalog_version(db)
    with _lock:
        f = _cache.get(db.path)
        if f is not None and f.version == ver and not force:
            return f
        f = _build(db, ver)
        _cache[db.path] = f
        return f


def _build(db: Database, ver: str) -> Features:
    rows = db.query("SELECT id, title, year, format, episodes, duration_s, popularity_rank, score, franchise_id,"
                    " origin_country, is_adult, status, duplicate_of FROM anime ORDER BY id")
    n = len(rows)
    ids = np.array([r["id"] for r in rows], dtype=np.int64)
    index = {int(a): i for i, a in enumerate(ids)}
    fmt_idx = {f: i for i, f in enumerate(FORMATS)}

    def arr(key, default=np.nan):
        return np.array([r[key] if r[key] is not None else default for r in rows], dtype=np.float64)

    # --- tags
    tags = db.query("SELECT id, name, norm, is_genre, doc_freq FROM tags WHERE origin='provider' AND merged_into IS NULL")
    usable = [t for t in tags if t["norm"] not in META_TAGS and t["doc_freq"] > 0]
    tag_col = {t["id"]: i for i, t in enumerate(usable)}
    N = max(n, 1)
    idf = np.array([math.log((N + 1) / (t["doc_freq"] + 1)) + 0.1 for t in usable])
    is_genre = np.array([bool(t["is_genre"]) or t["norm"] in GENRE_TAGS for t in usable])
    idf[is_genre] *= 0.6  # generic genres matter less than distinctive tags
    r_idx, c_idx, vals = [], [], []
    seen: dict[tuple[int, int], int] = {}
    for a, t, s in db.query("SELECT anime_id, tag_id, max(score) FROM anime_tags GROUP BY anime_id, tag_id"):
        c = tag_col.get(t)
        i = index.get(a)
        if c is None or i is None:
            continue
        seen[(i, c)] = len(vals)
        r_idx.append(i)
        c_idx.append(c)
        vals.append(idf[c] * (0.5 + 0.5 * min(1.0, float(s or 1.0))))
    X_raw = sp.csr_matrix((vals, (r_idx, c_idx)), shape=(n, len(usable)))
    n_tags = np.diff(X_raw.indptr).astype(np.float64)
    X = _l2(X_raw)

    # --- studios
    studios = db.query("SELECT id, name FROM studios")
    s_col = {s["id"]: i for i, s in enumerate(studios)}
    sr, sc, sv = [], [], []
    for a, s, role in db.query("SELECT anime_id, studio_id, role FROM anime_studios"):
        if a in index and s in s_col:
            sr.append(index[a]); sc.append(s_col[s]); sv.append(1.0 if role == "studio" else 0.3)
    S = _l2(sp.csr_matrix((sv, (sr, sc)), shape=(n, max(1, len(studios)))))

    # --- staff
    staff = db.query("SELECT id, name FROM staff")
    p_col = {s["id"]: i for i, s in enumerate(staff)}
    pr, pc, pv = [], [], []
    for a, s, role in db.query("SELECT anime_id, staff_id, role FROM anime_staff"):
        w = ROLE_WEIGHTS.get(role)
        if w and a in index and s in p_col:
            pr.append(index[a]); pc.append(p_col[s]); pv.append(w)
    P = sp.csr_matrix((pv, (pr, pc)), shape=(n, max(1, len(staff))))
    P.sum_duplicates()
    P = _l2(P)

    # --- community graph
    gr, gc, gv = [], [], []
    for a, b, w in db.query("SELECT anime_id, rec_anime_id, sum(weight) FROM anime_recs GROUP BY 1, 2"):
        if a in index and b in index and a != b:
            gr.append(index[a]); gc.append(index[b]); gv.append(math.log1p(max(0.0, float(w))) + 0.5)
    G = sp.csr_matrix((gv, (gr, gc)), shape=(n, n))
    G = G + G.T  # recommendations are symmetric in spirit
    in_degree = np.asarray((G > 0).sum(axis=0)).ravel().astype(np.float64)
    rs = np.asarray(G.sum(axis=1)).ravel()
    rs[rs == 0] = 1
    G = sp.csr_matrix(sp.diags(1 / rs) @ G)

    return Features(
        ids=ids, index=index, titles=[r["title"] for r in rows], X=X,
        tag_ids=np.array([t["id"] for t in usable]), tag_names=[t["name"] for t in usable], tag_idf=idf,
        tag_col=tag_col, tag_norm_col={t["norm"]: i for i, t in enumerate(usable)}, is_genre=is_genre,
        n_tags=n_tags, S=S, studio_names=[s["name"] for s in studios], P=P,
        staff_names=[s["name"] for s in staff], G=G, in_degree=in_degree, year=arr("year"),
        fmt=np.array([fmt_idx.get(r["format"] or "UNKNOWN", 6) for r in rows]), episodes=arr("episodes"),
        duration=arr("duration_s"), pop_rank=arr("popularity_rank", 0.5), score=arr("score"),
        franchise=np.array([r["franchise_id"] or r["id"] for r in rows], dtype=np.int64),
        origin=[r["origin_country"] for r in rows], adult=np.array([bool(r["is_adult"]) for r in rows]),
        status=[r["status"] for r in rows], version=ver,
        duplicate=np.array([r["duplicate_of"] is not None for r in rows], dtype=bool))
