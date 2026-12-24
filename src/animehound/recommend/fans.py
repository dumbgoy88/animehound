"""What people with your taste like: an item-to-item model over anime and manga.

``scripts/build_fan_model.py`` turns public MyAnimeList lists (half a million
anonymous users) into one compact file, ``fan-model.npz``. For every title it
holds the titles its fans like more, or less, than anime viewers in general
(EASE, Steck 2019). Scoring is a weighted sum over what you liked, so it runs
locally in milliseconds, needs no account, and can say which of your
favourites a pick comes from.

Without the file the recommender simply skips this signal.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

from ..db import Database

FILE = "fan-model.npz"


@dataclass
class FanModel:
    idx: np.ndarray            # (items, k) columns of the strongest links of each item
    val: np.ndarray            # (items, k) link weight, may be negative
    likes: np.ndarray          # how many sampled people like each item
    ids: dict[str, np.ndarray]                    # medium -> MyAnimeList ids, in column order
    first: dict[str, int]                         # medium -> first column
    built_at: str = ""
    _cols: dict[tuple, np.ndarray] = field(default_factory=dict)

    @property
    def n(self) -> int:
        return len(self.idx)

    def columns(self, db: Database, F, medium: str = "anime") -> np.ndarray:
        """Model column of every catalog row (-1 = nobody in the sample lists it)."""
        key = (F.version, medium)
        if key not in self._cols:
            of = {int(m): self.first[medium] + k for k, m in enumerate(self.ids[medium])}
            out = np.full(F.n, -1, dtype=np.int64)
            for a, pid in db.query("SELECT coalesce(a.duplicate_of, a.id), i.provider_id FROM anime_ids i "
                                   "JOIN anime a ON a.id=i.anime_id WHERE i.provider='mal'"):
                i, c = F.index.get(a), of.get(int(pid)) if pid.isdigit() else None
                if i is not None and c is not None and (out[i] < 0 or self.likes[c] > self.likes[out[i]]):
                    out[i] = c
            self._cols.clear()
            self._cols[key] = out
        return self._cols[key]

    def scores(self, seeds: list[tuple[int, float]], beta: float = 0.2) -> np.ndarray:
        """Score of every column given liked (positive) and disliked (negative) columns.

        ``beta`` discounts famous titles: 0 favours what everybody has seen."""
        out = np.zeros(self.n, dtype=np.float64)
        if seeds:
            c = np.array([s for s, _ in seeds])
            w = np.array([v for _, v in seeds], dtype=np.float64)
            np.add.at(out, self.idx[c].ravel(), (self.val[c] * w[:, None]).ravel())
        return out / np.power(self.likes + 50.0, beta)

    def sources(self, seeds: list[tuple[int, float]], col: int, share: float = 0.12) -> list[int]:
        """The liked columns that contribute most to ``col``, strongest first."""
        if col < 0 or not seeds:
            return []
        c = np.array([s for s, w in seeds if w > 0])
        w = np.array([w for _, w in seeds if w > 0], dtype=np.float64)
        if not len(c):
            return []
        got = np.where(self.idx[c] == col, self.val[c], 0).sum(axis=1) * w
        total = got[got > 0].sum()
        return [int(c[k]) for k in np.argsort(-got)[:3] if got[k] > 0 and got[k] >= share * total]


_cache: dict[str, tuple[float, FanModel]] = {}
_lock = threading.Lock()


def model_path(db: Database) -> Path | None:
    return None if db.path == ":memory:" else Path(db.path).parent / FILE


def load(db: Database) -> FanModel | None:
    path = model_path(db)
    if path is None or not path.exists():
        return None
    stamp = path.stat().st_mtime
    with _lock:
        hit = _cache.get(str(path))
        if hit and hit[0] == stamp:
            return hit[1]
        with np.load(path) as z:
            anime, manga = z["anime"], z["manga"]
            m = FanModel(idx=z["idx"].astype(np.int64), val=z["val"].astype(np.float32),
                         likes=z["likes"].astype(np.float64), ids={"anime": anime, "manga": manga},
                         first={"anime": 0, "manga": len(anime)},
                         built_at=str(z["built_at"]) if "built_at" in z.files else "")
        _cache[str(path)] = (stamp, m)
        return m


def save(path: Path, *, idx: np.ndarray, val: np.ndarray, likes: np.ndarray, anime: np.ndarray,
         manga: np.ndarray, built_at: str = "") -> Path:
    tmp = path.with_suffix(".tmp.npz")
    np.savez_compressed(tmp, idx=idx.astype(np.uint16), val=val.astype(np.float16), likes=likes.astype(np.int32),
                        anime=anime.astype(np.int32), manga=manga.astype(np.int32), built_at=np.array(built_at))
    tmp.replace(path)
    return path


__all__ = ["FILE", "FanModel", "load", "model_path", "save"]
