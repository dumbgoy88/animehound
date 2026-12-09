"""Kitsu JSON:API anime metadata keyed by Kitsu ID."""

from __future__ import annotations

from ..db import Database
from ._catalog import clean_synopsis, local_id, numeric_id, set_fields, set_rating, set_status
from .base import ProviderError, ProviderHTTP

URL = "https://kitsu.io/api/edge"


def fetch_anime(http: ProviderHTTP, kitsu_id: int) -> dict | None:
    path = f"anime/{numeric_id(kitsu_id)}"
    response = http.request("kitsu", "GET", f"{URL}/{path}", cache_key=path)
    if response is None and http.is_not_found("kitsu", path):
        return None
    data = (response or {}).get("data")
    if not isinstance(data, dict) or not isinstance(data.get("attributes"), dict):
        raise ProviderError("Kitsu anime is unavailable")
    return data


def apply_kitsu(db: Database, kitsu_id: int, anime: dict | None, now: float) -> None:
    with db.tx():
        anime_id = local_id(db, "kitsu", kitsu_id)
        if anime_id is None:
            return
        if anime is None:
            set_status(db, anime_id, "kitsu", now, "not_found")
            return
        data = anime.get("data", anime)
        attrs = data.get("attributes", data)
        current = db.scalar("SELECT synopsis FROM anime WHERE id=?", (anime_id,))
        if not (current or "").strip():
            set_fields(db, anime_id, "kitsu", now, synopsis=clean_synopsis(attrs.get("synopsis")))
        score = attrs.get("averageRating")
        set_rating(
            db, anime_id, "kitsu", now, score=float(score) if score not in (None, "") else None,
            scale=100, popularity=attrs.get("userCount"),
        )
        set_status(db, anime_id, "kitsu", now, "ok")
