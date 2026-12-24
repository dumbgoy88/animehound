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
from dataclasses import dataclass, field

import numpy as np
import scipy.sparse as sp

from ..catalog.normalize import GENRE_TAGS, META_TAGS
from ..db import Database
from . import safety

ROLE_WEIGHTS = {"director": 1.0, "writer": 0.8, "original_creator": 0.8, "composer": 0.5,
                "character_design": 0.6, "art_director": 0.4, "animation_director": 0.3,
                "sound_director": 0.2}
FORMATS = ["TV", "MOVIE", "OVA", "ONA", "SPECIAL", "MUSIC", "UNKNOWN"]
MANGA_FORMATS = ["MANGA", "ONE_SHOT", "MANHWA", "MANHUA", "OEL", "NOVEL", "UNKNOWN"]


def medium_of(db: Database) -> str:
    return db.kv_get("medium") or "anime"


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
    fmt: np.ndarray            # int index into ``formats``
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
    members: np.ndarray = None     # people who list the title (nan unknown)
    sexual: np.ndarray = None      # any sexual content, see safety.py
    # LIMITS-RESULTS[safety-minors]: safety rule by Claude, no switch: sexual content involving minors
    minors: np.ndarray = None      # sexual content involving minors: never recommended
    # LIMITS-RESULTS[safety-child-taste]: safety rule by Claude, no switch: child-character tags never count as a taste
    no_theme: np.ndarray = None    # tag columns that never count as part of your taste
    formats: list[str] = field(default_factory=lambda: FORMATS)
    medium: str = "anime"

    @property
    def n(self) -> int:
        return len(self.ids)


_cache: dict[str, Features] = {}
_lock = threading.Lock()


def catalog_version(db: Database) -> str:
    r = db.one("SELECT count(*) n, max(updated_at) u, (SELECT count(*) FROM anime_tags) t, "
               "(SELECT count(*) FROM anime WHERE duplicate_of IS NOT NULL) d, "
               "(SELECT count(*) FROM anime_recs) g, (SELECT count(*) FROM anime_staff) s, "
               "(SELECT count(*) FROM anime WHERE popularity IS NOT NULL) p FROM anime")
    return f"{db.path}:{r['n']}:{r['u']}:{r['t']}:{r['g']}:{r['s']}:{r['d']}:{r['p']}"


def load_features(db: Database, force: bool = False) -> Features:
    ver = catalog_version(db)
    with _lock:
        f = _cache.get(db.path)
        if f is not None and f.version == ver and not force:
            return f
        f = _build(db, ver)
        _cache[db.path] = f
        return f


def _table(db: Database, sql: str, width: int) -> np.ndarray:
    """A numeric query as a float array. Row by row in Python this takes seconds on a large catalog
    and keeps the interface from drawing meanwhile."""
    cur = db.conn.cursor()
    cur.row_factory = None
    with db._lock:
        rows = cur.execute(sql).fetchall()
    return np.array(rows, dtype=np.float64).reshape(-1, width)


def _positions(keys: np.ndarray, wanted: np.ndarray) -> np.ndarray:
    """Index of each wanted id in the sorted ``keys``, -1 where it is missing."""
    if not len(keys):
        return np.full(len(wanted), -1, dtype=np.int64)
    at = np.searchsorted(keys, wanted)
    at[at == len(keys)] = 0
    return np.where(keys[at] == wanted, at, -1)


def _build(db: Database, ver: str) -> Features:
    rows = db.query("SELECT id, title, year, format, episodes, duration_s, popularity_rank, score, franchise_id,"
                    " origin_country, is_adult, status, duplicate_of, popularity FROM anime ORDER BY id")
    n = len(rows)
    ids = np.array([r["id"] for r in rows], dtype=np.int64)
    index = {int(a): i for i, a in enumerate(ids)}
    medium = medium_of(db)
    formats = MANGA_FORMATS if medium == "manga" else FORMATS
    fmt_idx = {f: i for i, f in enumerate(formats)}

    def arr(key, default=np.nan):
        return np.array([r[key] if r[key] is not None else default for r in rows], dtype=np.float64)

    # --- tags
    tags = db.query("SELECT id, name, norm, is_genre, doc_freq FROM tags WHERE origin='provider' AND merged_into IS NULL")
    usable = [t for t in tags if t["norm"] not in META_TAGS and t["doc_freq"] > 0]
    tag_col = {t["id"]: i for i, t in enumerate(usable)}
    N = max(n, 1)
    idf = np.array([math.log((N + 1) / (t["doc_freq"] + 1)) + 0.1 for t in usable], dtype=np.float64)
    is_genre = np.array([bool(t["is_genre"]) or t["norm"] in GENRE_TAGS for t in usable], dtype=bool)
    idf[is_genre] *= 0.6  # generic genres matter less than distinctive tags
    order = np.argsort([t["id"] for t in usable]) if usable else np.array([], dtype=np.int64)
    tag_sorted = np.array([usable[i]["id"] for i in order], dtype=np.int64)
    at = _table(db, "SELECT anime_id, tag_id, max(score) FROM anime_tags GROUP BY anime_id, tag_id", 3)
    r, c = _positions(ids, at[:, 0].astype(np.int64)), _positions(tag_sorted, at[:, 1].astype(np.int64))
    ok = (r >= 0) & (c >= 0)
    r, c = r[ok], order[c[ok]].astype(np.int64)
    rel = np.where(at[ok, 2] > 0, np.minimum(at[ok, 2], 1.0), 1.0)
    X_raw = sp.csr_matrix((idf[c] * (0.5 + 0.5 * rel) if len(c) else np.zeros(0), (r, c)), shape=(n, len(usable)))
    n_tags = np.diff(X_raw.indptr).astype(np.float64)
    X = _l2(X_raw)

    # --- studios
    studios = db.query("SELECT id, name FROM studios ORDER BY id")
    st = _table(db, "SELECT anime_id, studio_id, role='studio' FROM anime_studios", 3)
    r, c = _positions(ids, st[:, 0].astype(np.int64)), _positions(np.array([x["id"] for x in studios], dtype=np.int64),
                                                                 st[:, 1].astype(np.int64))
    ok = (r >= 0) & (c >= 0)
    S = _l2(sp.csr_matrix((np.where(st[ok, 2] > 0, 1.0, 0.3), (r[ok], c[ok])), shape=(n, max(1, len(studios)))))

    # --- staff
    staff = db.query("SELECT id, name FROM staff ORDER BY id")
    roles = " ".join(f"WHEN '{k}' THEN {v}" for k, v in ROLE_WEIGHTS.items())      # fixed names from above
    cr = _table(db, f"SELECT anime_id, staff_id, CASE role {roles} ELSE 0 END FROM anime_staff", 3)
    r, c = _positions(ids, cr[:, 0].astype(np.int64)), _positions(np.array([x["id"] for x in staff], dtype=np.int64),
                                                                 cr[:, 1].astype(np.int64))
    ok = (r >= 0) & (c >= 0) & (cr[:, 2] > 0)
    P = sp.csr_matrix((cr[ok, 2], (r[ok], c[ok])), shape=(n, max(1, len(staff))))
    P.sum_duplicates()
    P = _l2(P)

    # --- community graph
    ed = _table(db, "SELECT anime_id, rec_anime_id, sum(weight) FROM anime_recs GROUP BY 1, 2", 3)
    r, c = _positions(ids, ed[:, 0].astype(np.int64)), _positions(ids, ed[:, 1].astype(np.int64))
    ok = (r >= 0) & (c >= 0) & (r != c)
    G = sp.csr_matrix((np.log1p(np.maximum(0.0, ed[ok, 2])) + 0.5, (r[ok], c[ok])), shape=(n, n))
    G = G + G.T  # recommendations are symmetric in spirit
    in_degree = np.asarray((G > 0).sum(axis=0)).ravel().astype(np.float64)
    rs = np.asarray(G.sum(axis=1)).ravel()
    rs[rs == 0] = 1
    G = sp.csr_matrix(sp.diags(1 / rs) @ G)

    adult = np.array([bool(r["is_adult"]) for r in rows], dtype=bool)
    sexual, minors = safety.masks(db, index, adult)
    return Features(
        ids=ids, index=index, titles=[r["title"] for r in rows], X=X,
        tag_ids=np.array([t["id"] for t in usable]), tag_names=[t["name"] for t in usable], tag_idf=idf,
        tag_col=tag_col, tag_norm_col={t["norm"]: i for i, t in enumerate(usable)}, is_genre=is_genre,
        n_tags=n_tags, S=S, studio_names=[s["name"] for s in studios], P=P,
        staff_names=[s["name"] for s in staff], G=G, in_degree=in_degree, year=arr("year"),
        fmt=np.array([fmt_idx.get(r["format"] or "UNKNOWN", 6) for r in rows]), episodes=arr("episodes"),
        duration=arr("duration_s"), pop_rank=arr("popularity_rank", 0.5), score=arr("score"),
        franchise=np.array([r["franchise_id"] or r["id"] for r in rows], dtype=np.int64),
        origin=[r["origin_country"] for r in rows], adult=adult,
        status=[r["status"] for r in rows], version=ver,
        duplicate=np.array([r["duplicate_of"] is not None for r in rows], dtype=bool), members=arr("popularity"),
        sexual=sexual, minors=minors, formats=formats, medium=medium,
        no_theme=np.array([t["norm"] in safety.CHILD_CHARACTER_TAGS for t in usable], dtype=bool))
