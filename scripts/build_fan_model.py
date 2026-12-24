#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = ["httpx>=0.27", "numpy>=2", "scipy>=1.13", "pyarrow>=17"]
# ///
"""Build AnimeHound's fan model: "people who like X also like Y", for anime and manga.

    uv run scripts/build_fan_model.py            # about 0.8 GB of downloads, 3 minutes, 8 GB RAM
    uv run scripts/build_fan_model.py --groups 924   # every list instead of a quarter (2.1 GB)

Source: "Largest MyAnimeList User Dataset You'll Ever Find" on Kaggle (February 2026, CC BY-NC-SA 4.0,
non-commercial use). Only four columns are read, by HTTP range request: user, title id, status, score.
User names are replaced by a salted hash in memory and never stored; the profile file is not touched.
Nothing about you or your library is sent anywhere: everybody downloads the same rows.

The result (about 25 MB) holds title-to-title weights only (EASE, Steck 2019) and is read by
``animehound.recommend.fans``. Everything it is computed from is deleted afterwards unless --keep.
"""

from __future__ import annotations

import argparse
import hashlib
import io
import os
import secrets
import shutil
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import httpx
import numpy as np
import pyarrow.parquet as pq
import scipy.sparse as sp
from scipy.linalg import lapack

BASE = ("https://www.kaggle.com/api/v1/datasets/download/dousitekounarundarou/"
        "largest-myanimelist-user-dataset-youll-ever-find/")
COMPLETED, DROPPED, PLANNED = 2, 4, 6
CORES = os.cpu_count() or 4
T0 = time.time()


def say(msg: str) -> None:
    print(f"[{time.time() - T0:5.0f}s] {msg}", flush=True)


class RangeFile(io.RawIOBase):
    """A remote file that Parquet can seek in."""

    def __init__(self, name: str):
        self.http = httpx.Client(follow_redirects=True, timeout=90,
                                 headers={"User-Agent": "AnimeHound/0.1 (fan model build)"})
        r = self.http.get(BASE + name, headers={"Range": "bytes=0-0"})
        r.raise_for_status()
        self.url, self.pos = str(r.url), 0
        self.size = int(r.headers["content-range"].split("/")[1])

    def seekable(self) -> bool:
        return True

    def readable(self) -> bool:
        return True

    def tell(self) -> int:
        return self.pos

    def seek(self, offset: int, whence: int = 0) -> int:
        self.pos = {0: 0, 1: self.pos, 2: self.size}[whence] + offset
        return self.pos

    def read(self, n: int = -1) -> bytes:
        n = self.size - self.pos if n is None or n < 0 else min(n, self.size - self.pos)
        if n <= 0:
            return b""
        r = self.http.get(self.url, headers={"Range": f"bytes={self.pos}-{self.pos + n - 1}"})
        r.raise_for_status()
        self.pos += len(r.content)
        return r.content

    def readinto(self, buf) -> int:
        data = self.read(len(buf))
        buf[:len(data)] = data
        return len(data)


def fetch(kind: str, groups: int | None, cache: Path, salt: bytes) -> list[Path]:
    """Lists of one medium, one file per row group: a user hash per run of rows, then id, status and score."""
    name, col = f"ulist_{kind}.parquet", f"{kind}_id"
    total = pq.ParquetFile(RangeFile(name)).metadata.num_row_groups
    pick = np.unique(np.linspace(0, total - 1, min(groups or total, total)).astype(int))
    local = threading.local()
    done = [0]

    def job(g: int) -> Path:
        out = cache / f"{kind}-{g:04d}.npz"
        if not out.exists():
            for attempt in range(5):
                try:
                    if getattr(local, "file", None) is None:
                        local.file = pq.ParquetFile(RangeFile(name))
                    t = local.file.read_row_group(g, columns=["username", col, "status", "score"])
                    break
                except (httpx.HTTPError, OSError, KeyError):
                    local.file = None
                    if attempt == 4:
                        raise
                    time.sleep(2 * (attempt + 1))
            users = t["username"].combine_chunks()
            enc = users.dictionary_encode()
            enc = enc.combine_chunks() if hasattr(enc, "combine_chunks") else enc
            codes = enc.indices.to_numpy()
            start = np.concatenate([[0], np.flatnonzero(codes[1:] != codes[:-1]) + 1])
            digest = np.array([int.from_bytes(hashlib.blake2b(str(u).encode(), digest_size=8, key=salt).digest(), "little")
                               for u in enc.dictionary.to_pylist()], dtype=np.uint64)
            tmp = out.with_suffix(".tmp.npz")
            np.savez(tmp, user=digest[codes[start]], start=start.astype(np.int64),
                     item=t[col].to_numpy().astype(np.int32), status=t["status"].to_numpy().astype(np.int8),
                     score=t["score"].to_numpy().astype(np.int8))
            tmp.replace(out)
        done[0] += 1
        if done[0] % 40 == 0:
            say(f"  {kind}: {done[0]}/{len(pick)} parts")
        return out

    with ThreadPoolExecutor(12) as ex:
        return list(ex.map(job, pick.tolist()))


class Lists:
    """What each user likes: their own average score or better, and at least 6 of 10."""

    def __init__(self, files: list[Path], users: np.ndarray | None = None):
        with ThreadPoolExecutor(min(CORES, 12)) as ex:
            self.parts = list(ex.map(self._stats, files))
        self.users = np.unique(np.concatenate([p[0] for p in self.parts])) if users is None else users
        where = [np.searchsorted(self.users, p[0]) for p in self.parts]
        self.where = [np.where((w < len(self.users)) & (self.users[np.minimum(w, len(self.users) - 1)] == p[0]), w, -1)
                      for w, p in zip(where, self.parts)]
        n = np.zeros(len(self.users))
        total = np.zeros(len(self.users))
        for w, p in zip(self.where, self.parts):
            ok = w >= 0
            np.add.at(n, w[ok], p[1][ok])
            np.add.at(total, w[ok], p[2][ok])
        self.rated = n
        self.bar = np.clip(np.floor(total / np.maximum(n, 1)), 6, 9)
        self.files = files
        with ThreadPoolExecutor(min(CORES, 12)) as ex:
            rows = list(ex.map(self._liked, range(len(files))))
        self.row = np.concatenate([r for r, _ in rows])
        self.item = np.concatenate([i for _, i in rows])

    @staticmethod
    def _stats(path: Path):
        with np.load(path) as z:
            score = z["score"].astype(np.float32)
            return z["user"], np.add.reduceat((score > 0).astype(np.float32), z["start"]), np.add.reduceat(score, z["start"])

    def _liked(self, k: int):
        with np.load(self.files[k]) as z:
            score, status, item = z["score"], z["status"], z["item"]
            runs = np.diff(np.append(z["start"], len(item)))
            u = np.repeat(self.where[k], runs)
        ok = u >= 0
        rated = score > 0
        good = ok & (status != DROPPED) & (status != PLANNED) & (
            (rated & (score >= self.bar[u])) | (~rated & (status == COMPLETED) & (self.rated[u] < 5)))
        return u[good].astype(np.int32), item[good]


def likes_matrix(anime: Lists, manga: Lists, extra: int, rng) -> tuple[sp.csr_matrix, np.ndarray, np.ndarray]:
    n = len(anime.users)
    a, m = np.bincount(anime.row, minlength=n), np.bincount(manga.row, minlength=n)
    both = np.flatnonzero((a >= 10) & (a <= 1500) & (m >= 5) & (m <= 1500))
    only = np.flatnonzero((a >= 20) & (a <= 1000) & (m < 5))
    pick = np.concatenate([both, rng.choice(only, min(extra, len(only)), replace=False)])
    row = np.full(n, -1, np.int32)
    row[pick] = np.arange(len(pick), dtype=np.int32)
    out, first = [], 0
    ids = []
    for lists, least in ((anime, 80), (manga, 50)):
        ok = row[lists.row] >= 0
        r, i = row[lists.row[ok]], lists.item[ok]
        count = np.bincount(i)
        keep = np.flatnonzero(count >= least)
        col = np.full(len(count), -1, np.int32)
        col[keep] = np.arange(len(keep), dtype=np.int32) + first
        c = col[i]
        out.append((r[c >= 0], c[c >= 0]))
        ids.append(keep)
        first += len(keep)
    r, c = np.concatenate([x[0] for x in out]), np.concatenate([x[1] for x in out])
    X = sp.csr_matrix((np.ones(len(r), np.float32), (r, c)), shape=(len(pick), first))
    X.data[:] = 1
    say(f"{len(pick):,} users ({len(both):,} with anime and manga), {len(ids[0]):,} anime, {len(ids[1]):,} manga, "
        f"{X.nnz / 1e6:.0f}M likes")
    return X, ids[0], ids[1]


def gram(X: sp.csr_matrix, step: int = 400) -> np.ndarray:
    """X'X, with each user scaled so that a list of 1000 does not count a hundred times one of 10."""
    k = np.maximum(np.diff(X.indptr), 1).astype(np.float32)
    W = (sp.diags(k ** -0.25).tocsr().astype(np.float32) @ X).tocsr()
    Wt, n = W.T.tocsr(), X.shape[1]
    G = np.zeros((n, n), np.float32, order="F")

    def job(a: int) -> None:
        b = min(n, a + step)
        G[:, a:b] = (Wt[a:b] @ W).toarray().T
    with ThreadPoolExecutor(CORES) as ex:
        list(ex.map(job, sorted(range(0, n, step), key=lambda a: -Wt[a:min(n, a + step)].nnz)))
    return G


def solve(G: np.ndarray, ridge: float, plus: int = 200, minus: int = 100) -> tuple[np.ndarray, np.ndarray]:
    """EASE in place, keeping the strongest positive and negative links of every title."""
    n = len(G)
    np.einsum("ii->i", G)[:] += ridge
    P, info = lapack.spotrf(G, lower=0, overwrite_a=1, clean=0)
    if info == 0:
        P, info = lapack.spotri(P, lower=0, overwrite_c=1)
    if info:
        raise RuntimeError(f"the model could not be solved (LAPACK {info}); try a larger --ridge")
    for a in range(0, n, 2000):          # LAPACK fills the upper triangle: mirror it
        b = min(n, a + 2000)
        block = P[a:b, a:b]
        low = np.tril_indices(b - a, -1)
        block[low] = block.T[low]
        P[b:, a:b] = P[a:b, b:].T
    diag = np.einsum("ii->i", P).copy()
    idx, val = np.zeros((n, plus + minus), np.uint16), np.zeros((n, plus + minus), np.float16)

    def job(i: int) -> None:
        r = -P[:, i] / diag              # P is symmetric: a column is the row, and contiguous
        r[i] = 0
        hi = np.argpartition(-r, plus)[:plus]
        lo = np.argpartition(r, minus)[:minus]
        idx[i] = np.concatenate([hi, lo])
        val[i] = np.concatenate([np.maximum(r[hi], 0), np.minimum(r[lo], 0)])
    with ThreadPoolExecutor(CORES) as ex:
        list(ex.map(job, range(n), chunksize=64))
    return idx, val


def default_out() -> Path:
    home = os.environ.get("ANIMEHOUND_HOME")
    data = Path(home) / "data" if home else Path(os.environ.get("XDG_DATA_HOME", "~/.local/share")).expanduser() / "animehound"
    return data / "fan-model.npz"


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--groups", type=int, default=231, help="how many of the 924 parts of the anime lists to read")
    ap.add_argument("--extra", type=int, default=250_000, help="users without manga lists to add")
    ap.add_argument("--ridge", type=float, default=300.0)
    ap.add_argument("--cache", type=Path, default=Path("~/.cache/animehound/fan-model").expanduser())
    ap.add_argument("--out", type=Path, default=default_out())
    ap.add_argument("--keep", action="store_true", help="keep the downloaded parts for another build")
    a = ap.parse_args()
    a.cache.mkdir(parents=True, exist_ok=True)
    a.out.parent.mkdir(parents=True, exist_ok=True)
    salt_file = a.cache / "salt"
    if not salt_file.exists():
        salt_file.write_bytes(secrets.token_bytes(16))
    salt = salt_file.read_bytes()
    say("reading manga lists")
    manga_files = fetch("manga", None, a.cache, salt)
    say("reading anime lists")
    anime_files = fetch("anime", a.groups, a.cache, salt)
    say("working out what everybody likes")
    anime = Lists(anime_files)
    manga = Lists(manga_files, anime.users)
    X, anime_ids, manga_ids = likes_matrix(anime, manga, a.extra, np.random.default_rng(1))
    likes = np.asarray(X.sum(axis=0)).ravel()
    del anime, manga
    if X.shape[1] > 65_535:
        raise RuntimeError("too many titles for the file format")
    G = gram(X)
    del X
    say("solving")
    idx, val = solve(G, a.ridge)
    tmp = a.out.with_suffix(".tmp.npz")
    np.savez_compressed(tmp, idx=idx, val=val, likes=likes.astype(np.int32), anime=anime_ids.astype(np.int32),
                        manga=manga_ids.astype(np.int32), built_at=np.array(time.strftime("%Y-%m-%d")))
    tmp.replace(a.out)
    say(f"wrote {a.out} ({a.out.stat().st_size / 1e6:.0f} MB)")
    if not a.keep:
        shutil.rmtree(a.cache)
    return 0


if __name__ == "__main__":
    sys.exit(main())
