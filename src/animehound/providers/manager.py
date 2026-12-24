"""Orchestrate catalog enrichment through enabled public providers."""

from __future__ import annotations

import logging
import sqlite3
import time
from collections.abc import Callable, Iterable

from ..catalog.importer import recompute_derived
from ..config import Settings, load_secrets
from ..db import Database, jdump
from . import anilist, jikan, kitsu, mal, tmdb
from ._catalog import numeric_id, set_status
from .base import DAY, ProviderError, ProviderHTTP

_LOG = logging.getLogger(__name__)
_ID_PROVIDER = {"anilist": "anilist", "jikan": "mal", "kitsu": "kitsu", "mal": "mal"}
_PROVIDER_FAILURES = (ProviderError, ValueError, TypeError, KeyError, AttributeError, sqlite3.IntegrityError)


class ProviderManager:
    def __init__(
        self, db: Database, settings: Settings, http: ProviderHTTP | None = None, *,
        secrets: dict | None = None,
    ):
        self.db = db
        self.settings = settings
        secrets = load_secrets() if secrets is None else secrets
        self._credentials = secrets.get("providers", {})
        self._owns_http = http is None
        self.http = http if http is not None else ProviderHTTP(db)
        self._http_offline = self.http.offline
        self._configure_http()

    def close(self) -> None:
        if self._owns_http:
            self.http.close()

    def _configure_http(self) -> None:
        providers = self.settings.providers
        self.http.offline = self._http_offline or providers.offline_only
        self.http.max_cache_age_s = providers.cache_days * DAY

    def enrich(
        self,
        anime_ids: Iterable[int],
        providers: Iterable[str] | None = None,
        progress: Callable[[int, int, str], None] | None = None,
        cancel: Callable[[], bool] | None = None,
        *,
        force: bool = False,
    ) -> dict:
        """Count outcomes per anime and enabled provider, with progress after each unit."""
        settings = self.settings.providers
        self._configure_http()
        now = time.time()
        unique_ids = list(dict.fromkeys(anime_ids))
        ids = jdump(unique_ids)
        mal_client_id = self._credentials.get("mal", {}).get("client_id")
        if providers is None:
            providers = ("anilist", "jikan", "mal") if mal_client_id else ("anilist", "jikan")
        enabled = [
            name for name in dict.fromkeys(providers)
            if name in _ID_PROVIDER and settings.enabled.get(name, name == "mal")
        ]
        stats = {"ok": 0, "not_found": 0, "error": 0, "skipped": 0, "cancelled": False}
        total = len(enabled) * len(unique_ids)
        done = 0
        for provider in enabled:
            jobs = self._jobs(ids, provider, now, force)
            pending = []
            for job in jobs:
                if job["provider_id"] is None or job["fresh"] or (provider == "mal" and not mal_client_id):
                    stats["skipped"] += 1
                    done += 1
                    if progress:
                        progress(done, total, provider)
                else:
                    pending.append(job)
            size = anilist.BATCH_SIZE if provider == "anilist" else 1
            for offset in range(0, len(pending), size):
                if cancel and cancel():
                    stats["cancelled"] = True
                    break
                statuses = self._run(provider, pending[offset:offset + size])
                for status in statuses.values():
                    stats[status] += 1
                    done += 1
                    if progress:
                        progress(done, total, provider)
            if stats["cancelled"]:
                break
        if stats["ok"]:
            recompute_derived(self.db)
        return stats

    def enrich_relevant(self, limit: int = 500, *, force: bool = False, progress=None, cancel=None) -> dict:
        """Enrich only titles that matter to *this* user: the library, rated
        titles and recent recommendation candidates (in that order).

        AniList's terms forbid mass collection, so the catalog as a whole is
        never crawled; popularity elsewhere uses the offline estimate.
        """
        rows = self.db.query(
            "SELECT a FROM ("
            " SELECT eff_anime_id a, 0 p FROM release_effective WHERE eff_anime_id IS NOT NULL"
            " UNION SELECT anime_id, 1 FROM user_anime"
            " UNION SELECT anime_id, 2 FROM rec_items WHERE run_id IN (SELECT id FROM rec_runs ORDER BY id DESC LIMIT 5)"
            ") GROUP BY a ORDER BY min(p) LIMIT ?", (limit,))
        return self.enrich([r[0] for r in rows], force=force, progress=progress, cancel=cancel)

    # Backwards-compatible name; deliberately bounded (see enrich_relevant).
    def enrich_popularity_bulk(self, limit: int | None = None) -> dict:
        return self.enrich_relevant(limit or 500)

    def health(self) -> list[dict]:
        return [dict(row) for row in self.db.query("SELECT * FROM provider_health ORDER BY provider")]

    def tmdb_lookup(self, title: str, year: int | None = None) -> dict | None:
        self._configure_http()
        if not self.settings.providers.enabled.get("tmdb", True):
            return None
        return tmdb.lookup_title(self.http, self._credentials.get("tmdb", {}), title, year,
                                 adult=not self.settings.limits.tmdb_adult)

    def _jobs(self, ids: str, provider: str, now: float, force: bool) -> list[sqlite3.Row]:
        return self.db.query(
            "SELECT requested.value AS anime_id, "
            "(SELECT provider_id FROM anime_ids WHERE anime_id=requested.value AND provider=? "
            " ORDER BY provider_id LIMIT 1) AS provider_id, "
            "(NOT ? AND e.status IN ('ok','not_found') AND e.fetched_at > "
            " CASE e.status WHEN 'not_found' THEN ? ELSE ? END) AS fresh "
            "FROM json_each(?) AS requested "
            "LEFT JOIN anime_enrichment AS e ON e.anime_id=requested.value AND e.provider=? "
            "ORDER BY requested.key",
            (_ID_PROVIDER[provider], force, now - min(self.http.max_cache_age_s, 7 * DAY),
             now - self.http.max_cache_age_s, ids, provider),
        )

    def _run(self, provider: str, jobs: list[sqlite3.Row]) -> dict[int, str]:
        now = time.time()
        statuses: dict[int, str] = {}
        remote_ids: dict[int, int] = {}
        for job in jobs:
            anime_id = job["anime_id"]
            try:
                remote_ids[anime_id] = numeric_id(job["provider_id"])
            except ValueError as exc:
                statuses[anime_id] = self._failed(anime_id, provider, now, exc)

        if not remote_ids:
            return statuses
        if provider == "anilist":
            try:
                media = {
                    item["id"]: item
                    for item in anilist.fetch_media_batch(self.http, list(remote_ids.values()))
                }
            except _PROVIDER_FAILURES as exc:
                statuses.update({
                    anime_id: self._failed(anime_id, provider, now, exc) for anime_id in remote_ids
                })
                return statuses
        else:
            media = {}

        for anime_id, remote_id in remote_ids.items():
            try:
                statuses[anime_id] = self._apply(provider, anime_id, remote_id, media, now)
            except _PROVIDER_FAILURES as exc:
                statuses[anime_id] = self._failed(anime_id, provider, now, exc)
        return statuses

    def _apply(
        self, provider: str, anime_id: int, remote_id: int, media: dict[int, dict], now: float,
    ) -> str:
        if provider == "anilist":
            if remote_id not in media:
                set_status(self.db, anime_id, provider, now, "not_found")
                return "not_found"
            anilist.apply_media(self.db, media[remote_id], now)
        elif provider == "jikan":
            full = jikan.fetch_anime_full(self.http, remote_id)
            recs = jikan.fetch_recommendations(self.http, remote_id) if full is not None else None
            jikan.apply_jikan(self.db, remote_id, full, recs, now)
            if full is None:
                return "not_found"
        elif provider == "mal":
            client_id = self._credentials["mal"]["client_id"]
            anime = mal.fetch_anime(self.http, client_id, remote_id)
            mal.apply_mal(self.db, remote_id, anime, now)
            if anime is None:
                return "not_found"
        else:
            anime = kitsu.fetch_anime(self.http, remote_id)
            kitsu.apply_kitsu(self.db, remote_id, anime, now)
            if anime is None:
                return "not_found"
        return "ok"

    def _failed(self, anime_id: int, provider: str, now: float, exc: Exception) -> str:
        if self.http.offline and isinstance(exc, ProviderError):
            return "skipped"
        _LOG.warning("%s enrichment failed for catalog ID %d (%s)", provider, anime_id, type(exc).__name__)
        set_status(self.db, anime_id, provider, now, "error")
        return "error"
