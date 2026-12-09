"""Optional semantic similarity from locally stored text embeddings.

Embeddings are produced by an optional local model (Ollama / llama.cpp /
any OpenAI-compatible endpoint, see ``animehound.ai``) and stored in the
``embeddings`` table. When none exist this module returns ``None`` and the
recommender simply ignores the semantic signal.
"""

from __future__ import annotations

import threading

import numpy as np

from ..db import Database

_cache: dict[tuple[str, str], tuple[int, np.ndarray, np.ndarray]] = {}
_lock = threading.Lock()


def load_embeddings(db: Database, model: str | None = None):
    if not db.scalar("SELECT name FROM sqlite_master WHERE name='embeddings'"):
        return None
    model = model or db.scalar("SELECT model FROM embeddings GROUP BY model ORDER BY count(*) DESC LIMIT 1")
    if not model:
        return None
    n = db.scalar("SELECT count(*) FROM embeddings WHERE model=?", (model,))
    key = (db.path, model)
    with _lock:
        c = _cache.get(key)
        if c and c[0] == n:
            return c[1], c[2]
        rows = db.query("SELECT anime_id, dim, vec FROM embeddings WHERE model=?", (model,))
        if not rows:
            return None
        ids = np.array([r["anime_id"] for r in rows])
        M = np.vstack([np.frombuffer(r["vec"], dtype=np.float16).astype(np.float32) for r in rows])
        M /= np.linalg.norm(M, axis=1, keepdims=True).clip(1e-6)
        _cache[key] = (n, ids, M)
        return ids, M


def semantic_scores(db: Database, F, seed_rows, params) -> np.ndarray | None:
    emb = load_embeddings(db)
    if emb is None or not seed_rows:
        return None
    ids, M = emb
    pos = {int(a): k for k, a in enumerate(ids)}
    seeds = [(pos[int(F.ids[i])], w) for i, w in seed_rows if int(F.ids[i]) in pos]
    if not seeds:
        return None
    q = sum(M[k] * w for k, w in seeds)
    q /= np.linalg.norm(q) or 1
    sims = M @ q
    out = np.zeros(F.n)
    for k, a in enumerate(ids):
        i = F.index.get(int(a))
        if i is not None:
            out[i] = max(0.0, float(sims[k]))
    return out
