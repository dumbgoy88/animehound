"""HTTP transport, cache, and health tracking for public metadata providers."""

from __future__ import annotations

import logging
import math
import random
import time
from threading import Lock

import httpx

from ..db import Database, jdump, jload

DAY = 86_400
USER_AGENT = "AnimeHound/0.1 (personal library manager)"
_PROVIDER_RATES = {"anilist": 0.5, "jikan": 0.9, "kitsu": 1.0, "mal": 1.0, "tmdb": 4.0}

PROVIDER_DISCLOSURE: dict[str, str] = {
    "anilist": (
        "Receives AniList anime IDs for metadata lookups, or a normalized title "
        "for a manual search, as variables in a GraphQL query."
    ),
    "jikan": "Receives MyAnimeList anime IDs in requests for anime details and recommendations.",
    "kitsu": "Receives Kitsu anime IDs in requests for anime details.",
    "mal": "Receives numeric MyAnimeList anime IDs for metadata lookups.",
    "tmdb": "Receives a normalized title and optional year for movie and TV lookups.",
}


def _redact_tmdb_key(record: logging.LogRecord) -> bool:
    # HTTPX logs the request URL at INFO, including query-string authentication.
    if isinstance(record.args, tuple):
        record.args = tuple(
            arg.copy_remove_param("api_key")
            if isinstance(arg, httpx.URL) and arg.host == "api.themoviedb.org" and "api_key" in arg.params
            else arg
            for arg in record.args
        )
    return True


logging.getLogger("httpx").addFilter(_redact_tmdb_key)


class ProviderError(RuntimeError):
    """The provider did not return a usable response."""


class RateLimiter:
    """Thread-safe token bucket with one token by default to avoid bursts."""

    def __init__(self, rate: float, capacity: int = 1):
        if not math.isfinite(rate) or rate <= 0 or capacity < 1:
            raise ValueError("Rate and capacity must be positive")
        self.rate = rate
        self.capacity = capacity
        self._tokens = float(capacity)
        self._updated_at = time.monotonic()
        self._lock = Lock()

    def acquire(self) -> None:
        with self._lock:
            now = time.monotonic()
            self._tokens = min(self.capacity, self._tokens + (now - self._updated_at) * self.rate)
            self._tokens -= 1
            self._updated_at = now
            delay = max(0.0, -self._tokens / self.rate)
        if delay:
            time.sleep(delay)


class ProviderHTTP:
    def __init__(self, db: Database, client: httpx.Client | None = None, *, offline: bool = False):
        self.db = db
        self.offline = offline
        self.max_cache_age_s = math.inf
        self._owns_client = client is None
        self._client = client if client is not None else httpx.Client(timeout=20.0)
        self._limiters = {name: RateLimiter(rate) for name, rate in _PROVIDER_RATES.items()}
        self._db_lock = Lock()

    def close(self) -> None:
        if self._owns_client:
            self._client.close()

    def request(
        self, provider: str, method: str, url: str, *, params=None, json=None, headers=None,
        cache_key: str | None = None, ttl_s: float = 30 * DAY,
    ) -> dict | None:
        if cache_key is not None:
            cached = self._cached(provider, cache_key)
            if cached is not None:
                return jload(cached["body"])

        if self.offline:
            return None

        limiter = self._limiters.get(provider)
        for attempt in range(4):
            if self._disabled(provider):
                return None
            if limiter is not None:
                limiter.acquire()
            if self._disabled(provider):
                return None

            retry_after = 0.0
            try:
                response = self._client.request(
                    method, url, params=params, json=json,
                    headers={"User-Agent": USER_AGENT, **(headers or {})},
                    follow_redirects=False,
                )
            except httpx.RequestError as exc:
                error = type(exc).__name__
                retry = isinstance(exc, httpx.TimeoutException)
            else:
                status = response.status_code
                if status == 404:
                    self._record_success(provider, cache_key, status, None, 7 * DAY)
                    return None
                if response.is_success:
                    try:
                        body = response.json()
                    except ValueError:
                        body = None
                    if isinstance(body, dict) and not (provider == "anilist" and body.get("errors")):
                        self._record_success(provider, cache_key, status, body, min(ttl_s, self.max_cache_age_s))
                        return body
                    error, retry = "Invalid provider response", False
                else:
                    error = f"HTTP {status}"
                    retry = status == 429 or 500 <= status < 600
                    retry_after = _retry_after(response)

            self._record_error(provider, error)
            if not retry or attempt == 3 or self._disabled(provider):
                break
            time.sleep(max(retry_after, 2 ** attempt + random.uniform(0.0, 0.5)))
        return None

    def is_not_found(self, provider: str, cache_key: str) -> bool:
        cached = self._cached(provider, cache_key)
        return cached is not None and cached["status"] == 404

    def _cached(self, provider: str, key: str):
        now = time.time()
        with self._db_lock:
            return self.db.one(
                "SELECT status, body FROM provider_cache WHERE provider=? AND key=? AND expires_at>? "
                "AND (status=404 OR fetched_at>?)",
                (provider, key, now, now - self.max_cache_age_s),
            )

    def _disabled(self, provider: str) -> bool:
        with self._db_lock:
            until = self.db.scalar("SELECT disabled_until FROM provider_health WHERE provider=?", (provider,))
        return until is not None and until > time.time()

    def _record_success(
        self, provider: str, key: str | None, status: int, body: dict | None, ttl_s: float,
    ) -> None:
        now = time.time()
        with self._db_lock, self.db.tx():
            self.db.execute(
                "INSERT INTO provider_health(provider,last_ok,requests) VALUES(?,?,1) "
                "ON CONFLICT(provider) DO UPDATE SET last_ok=excluded.last_ok, "
                "requests=provider_health.requests+1, consecutive_errors=0, disabled_until=NULL",
                (provider, now),
            )
            if key is not None:
                self.db.execute(
                    "INSERT INTO provider_cache(provider,key,status,body,fetched_at,expires_at) "
                    "VALUES(?,?,?,?,?,?) ON CONFLICT(provider,key) DO UPDATE SET "
                    "status=excluded.status, body=excluded.body, fetched_at=excluded.fetched_at, "
                    "expires_at=excluded.expires_at",
                    (provider, key, status, jdump(body) if body is not None else None, now, now + ttl_s),
                )

    def _record_error(self, provider: str, message: str) -> None:
        now = time.time()
        with self._db_lock:
            self.db.execute(
                "INSERT INTO provider_health(provider,last_error,last_error_msg,consecutive_errors,requests) "
                "VALUES(?,?,?,1,1) ON CONFLICT(provider) DO UPDATE SET last_error=excluded.last_error, "
                "last_error_msg=excluded.last_error_msg, requests=provider_health.requests+1, "
                "consecutive_errors=provider_health.consecutive_errors+1, "
                "disabled_until=CASE WHEN provider_health.consecutive_errors+1>=5 THEN ? "
                "ELSE provider_health.disabled_until END",
                (provider, now, message, now + 600),
            )


def _retry_after(response: httpx.Response) -> float:
    try:
        seconds = float(response.headers.get("Retry-After", "0"))
    except ValueError:
        return 0.0
    return seconds if math.isfinite(seconds) and seconds > 0 else 0.0
