"""Bounded, private cover-art cache shared by the GUI and TUI.

Ported from the author's manga_maintainer cover cache (same hardening):

* only public HTTPS URLs (hostnames must resolve to global addresses; every
  redirect is re-checked) -- no requests to LAN/loopback hosts;
* MIME allow-list, 3 MiB download cap, Pillow decompression-bomb guard and a
  pixel limit; images are re-encoded to a normalized PNG thumbnail;
* content-addressed blobs, an LRU size cap (256 MiB default) and a failure
  cooldown so broken URLs are not hammered.

Cover URLs come from the catalog itself (offline database / providers).
Disable fetching entirely with ``fetch_artwork = false``.
"""

from __future__ import annotations

import hashlib
import io
import ipaddress
import os
import socket
import sqlite3
import threading
import time
import urllib.parse
import urllib.request
import warnings
from contextlib import contextmanager
from pathlib import Path

MAX_DOWNLOAD_BYTES = 3 * 1024 * 1024
MAX_PIXELS = 20_000_000
THUMBNAIL_SIZE = (320, 460)
DEFAULT_MAX_CACHE_BYTES = 256 * 1024 * 1024
SUCCESS_TTL = 30 * 24 * 3600
FAILURE_COOLDOWN = 3600
_ALLOWED_MIME = ("image/png", "image/jpeg", "image/jpg", "image/webp", "image/gif")


def _public_url(url: str) -> bool:
    parsed = urllib.parse.urlparse(url)
    if parsed.username or parsed.password or parsed.fragment or parsed.scheme != "https":
        return False
    host = parsed.hostname
    if not host:
        return False
    try:
        addresses = socket.getaddrinfo(host, parsed.port or 443, type=socket.SOCK_STREAM)
    except OSError:
        return False
    return bool(addresses) and all(ipaddress.ip_address(info[4][0]).is_global for info in addresses)


class _CheckedRedirects(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, request, fp, code, msg, headers, newurl):
        if not _public_url(newurl):
            raise ValueError("cover redirect is not an allowed public HTTPS URL")
        return super().redirect_request(request, fp, code, msg, headers, newurl)


def _decode_thumbnail(data: bytes) -> bytes:
    from PIL import Image
    with warnings.catch_warnings():
        warnings.simplefilter("error", Image.DecompressionBombWarning)
        with Image.open(io.BytesIO(data)) as image:
            if image.width < 1 or image.height < 1 or image.width * image.height > MAX_PIXELS:
                raise ValueError("cover dimensions are outside safe limits")
            if image.format not in ("PNG", "JPEG", "WEBP", "GIF"):
                raise ValueError("unsupported cover image format")
            image.seek(0)
            image.load()
            thumb = image.convert("RGBA")
            thumb.thumbnail(THUMBNAIL_SIZE, Image.Resampling.LANCZOS)
            out = io.BytesIO()
            thumb.save(out, format="PNG", optimize=True)
            return out.getvalue()


class CoverCache:
    def __init__(self, root, max_bytes: int = DEFAULT_MAX_CACHE_BYTES):
        self.root = Path(root)
        self.blobs = self.root / "blobs"
        self.blobs.mkdir(parents=True, exist_ok=True)
        self.db_path = self.root / "index.sqlite3"
        self.max_bytes = max_bytes
        self._lock = threading.Lock()
        with self._db() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS covers (
                  url TEXT PRIMARY KEY, blob_hash TEXT, status TEXT NOT NULL, error TEXT,
                  fetched_at REAL NOT NULL, expires_at REAL NOT NULL,
                  last_accessed REAL NOT NULL, size_bytes INTEGER NOT NULL DEFAULT 0);
                CREATE INDEX IF NOT EXISTS idx_cover_access ON covers(last_accessed);
            """)

    @contextmanager
    def _db(self):
        db = sqlite3.connect(self.db_path, timeout=10)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("PRAGMA busy_timeout=10000")
        try:
            with db:
                yield db
        finally:
            db.close()

    def lookup(self, url: str) -> tuple[str, Path | None, float] | None:
        """(status, path, expires_at) or None if never fetched."""
        with self._db() as db:
            row = db.execute("SELECT * FROM covers WHERE url=?", (url,)).fetchone()
            if not row:
                return None
            path = self.blobs / (row["blob_hash"] + ".png") if row["blob_hash"] else None
            if path and not path.is_file():
                path = None
            if path:
                db.execute("UPDATE covers SET last_accessed=? WHERE url=?", (time.time(), url))
            return row["status"], path, row["expires_at"]

    def cached_path(self, url: str | None) -> Path | None:
        if not url:
            return None
        hit = self.lookup(url)
        return hit[1] if hit else None

    def fetch(self, url: str, *, force: bool = False) -> Path | None:
        now = time.time()
        hit = self.lookup(url)
        if hit and not force and now < hit[2] and (hit[1] or hit[0] == "unavailable"):
            return hit[1]
        if hit and hit[1] and not force:
            return hit[1]  # stale but present: still usable offline
        if not _public_url(url):
            self._failed(url, "cover URL is unavailable or not allowed")
            return None
        try:
            opener = urllib.request.build_opener(_CheckedRedirects())
            req = urllib.request.Request(url, headers={"User-Agent": "AnimeHound/0.1 (personal library manager)"})
            with opener.open(req, timeout=15) as resp:
                if resp.headers.get_content_type() not in _ALLOWED_MIME:
                    raise ValueError("cover response is not a supported image type")
                if int(resp.headers.get("Content-Length", "0") or 0) > MAX_DOWNLOAD_BYTES:
                    raise ValueError("cover exceeds download size limit")
                data = resp.read(MAX_DOWNLOAD_BYTES + 1)
                if len(data) > MAX_DOWNLOAD_BYTES:
                    raise ValueError("cover exceeds download size limit")
            png = _decode_thumbnail(data)
        except Exception as exc:  # noqa: BLE001 - any failure -> cooldown entry
            self._failed(url, str(exc)[:200])
            return None
        digest = hashlib.sha256(png).hexdigest()
        target = self.blobs / (digest + ".png")
        if not target.exists():
            tmp = self.blobs / f"{digest}.{os.getpid()}.{threading.get_ident()}.tmp"
            tmp.write_bytes(png)
            os.replace(tmp, target)
        with self._db() as db:
            db.execute("INSERT OR REPLACE INTO covers VALUES (?,?, 'ready', NULL, ?,?,?,?)",
                       (url, digest, now, now + SUCCESS_TTL, now, len(png)))
        self.cleanup()
        return target

    def _failed(self, url: str, message: str) -> None:
        now = time.time()
        with self._db() as db:
            db.execute("INSERT OR REPLACE INTO covers VALUES (?, NULL, 'unavailable', ?, ?, ?, ?, 0)",
                       (url, message, now, now + FAILURE_COOLDOWN, now))

    def stats(self) -> dict:
        with self._db() as db:
            rows = db.execute("SELECT status, count(*) c, coalesce(sum(size_bytes),0) b FROM covers GROUP BY status").fetchall()
        return {"items": {r["status"]: r["c"] for r in rows}, "bytes": sum(r["b"] for r in rows),
                "limit_bytes": self.max_bytes}

    def cleanup(self) -> None:
        with self._lock, self._db() as db:
            rows = db.execute("SELECT url, blob_hash, size_bytes FROM covers WHERE blob_hash IS NOT NULL "
                              "ORDER BY last_accessed DESC").fetchall()
            keep, total = set(), 0
            for r in rows:
                if total + r["size_bytes"] <= self.max_bytes:
                    keep.add(r["url"])
                    total += r["size_bytes"]
            db.executemany("DELETE FROM covers WHERE url=?", ((r["url"],) for r in rows if r["url"] not in keep))
            used = {r[0] for r in db.execute("SELECT DISTINCT blob_hash FROM covers WHERE blob_hash IS NOT NULL")}
        for p in self.blobs.glob("*.png"):
            if p.stem not in used:
                try:
                    p.unlink()  # only our own cache blobs
                except OSError:
                    pass


_caches: dict[str, CoverCache] = {}


def cover_cache(cache_dir) -> CoverCache:
    key = str(cache_dir)
    if key not in _caches:
        _caches[key] = CoverCache(cache_dir)
    return _caches[key]


def cached_cover(cache_dir, url: str | None, *, fetch: bool = True) -> str | None:
    if not url:
        return None
    cc = cover_cache(cache_dir)
    p = cc.fetch(url) if fetch else cc.cached_path(url)
    return str(p) if p else None
