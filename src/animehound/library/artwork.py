"""Cover-art disk cache shared by GUI and TUI.

Images come from the catalog's own picture/thumbnail URLs (HTTPS only),
are size-capped and stored under ``$XDG_CACHE_HOME/animehound/artwork``.
Disable network fetching with ``fetch_artwork = false``.
"""

from __future__ import annotations

import hashlib
import os

import httpx

MAX_BYTES = 3_000_000


def cache_path(cache_dir, url: str) -> str:
    return os.path.join(str(cache_dir), hashlib.sha1(url.encode()).hexdigest() + ".img")


def cached_cover(cache_dir, url: str | None, *, fetch: bool = True, timeout: float = 15) -> str | None:
    if not url or not url.startswith("https://"):
        return None
    p = cache_path(cache_dir, url)
    if os.path.exists(p):
        return p
    if not fetch:
        return None
    os.makedirs(str(cache_dir), exist_ok=True)
    try:
        r = httpx.get(url, timeout=timeout, follow_redirects=True,
                      headers={"User-Agent": "AnimeHound/0.1 (personal library manager)"})
    except httpx.HTTPError:
        return None
    if r.status_code != 200 or not r.headers.get("content-type", "").startswith("image/") or len(r.content) > MAX_BYTES:
        return None
    tmp = p + ".part"
    with open(tmp, "wb") as fh:
        fh.write(r.content)
    os.replace(tmp, p)
    return p
