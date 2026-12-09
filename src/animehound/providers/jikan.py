"""Jikan v4 anime details and recommendations keyed by MyAnimeList ID."""

from __future__ import annotations

from ..db import Database
from ._catalog import (
    clean_synopsis, local_id, numeric_id, set_fields, set_rating, set_recommendation, set_status,
)
from .base import ProviderError, ProviderHTTP

URL = "https://api.jikan.moe/v4"


def fetch_anime_full(http: ProviderHTTP, mal_id: int) -> dict | None:
    return _fetch(http, mal_id, "full", dict)


def fetch_recommendations(http: ProviderHTTP, mal_id: int) -> list[dict] | None:
    return _fetch(http, mal_id, "recommendations", list)


def _fetch(http: ProviderHTTP, mal_id: int, endpoint: str, expected: type) -> dict | list | None:
    path = f"anime/{numeric_id(mal_id)}/{endpoint}"
    response = http.request("jikan", "GET", f"{URL}/{path}", cache_key=path)
    if response is None and http.is_not_found("jikan", path):
        return None
    data = (response or {}).get("data")
    if not isinstance(data, expected):
        raise ProviderError(f"Jikan {endpoint} is unavailable")
    return data


def apply_jikan(
    db: Database, mal_id: int, full: dict | None, recs: list[dict] | dict | None, now: float,
) -> None:
    with db.tx():
        anime_id = local_id(db, "mal", mal_id)
        if anime_id is None:
            return
        if full is None:
            set_status(db, anime_id, "jikan", now, "not_found")
            return

        data = full.get("data", full)
        current = db.one("SELECT synopsis,popularity FROM anime WHERE id=?", (anime_id,))
        members = data.get("members")
        set_fields(
            db, anime_id, "jikan", now,
            synopsis=clean_synopsis(data.get("synopsis")) if not (current["synopsis"] or "").strip() else None,
            popularity=members if current["popularity"] is None else None,
        )
        set_rating(
            db, anime_id, "mal", now, score=data.get("score"), scale=10,
            votes=data.get("scored_by"), popularity=members,
        )
        if isinstance(recs, dict):
            recs = recs.get("data")
        for rec in recs or []:
            target = local_id(db, "mal", (rec.get("entry") or {}).get("mal_id"))
            if target is not None and target != anime_id and rec.get("votes") is not None:
                set_recommendation(db, anime_id, target, "mal", rec["votes"])
        set_status(db, anime_id, "jikan", now, "ok")
