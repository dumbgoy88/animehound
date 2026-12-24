"""TMDB movie and TV lookups for non-anime classification evidence."""

from __future__ import annotations

from ..catalog.normalize import norm_title
from ._catalog import normalize_search_title
from .base import ProviderHTTP

URL = "https://api.themoviedb.org/3"
_ANIMATION = 16


def lookup_title(
    http: ProviderHTTP, creds: dict, title: str, year: int | None = None, kind: str | None = None, *,
    adult: bool = False,
) -> dict | None:
    read_token = creds.get("read_token")
    api_key = creds.get("api_key")
    if http.offline or not (read_token or api_key):
        return None
    normalized = normalize_search_title(title)
    if not normalized or (year is not None and (type(year) is not int or not 1000 <= year <= 9999)):
        return None

    # LIMITS-RESULTS[tmdb-adult]: adult entries in this lookup, which only helps identify files; it never hides anything from you
    params = {"query": normalized, "include_adult": "true" if adult else "false"}
    if year is not None:
        # Multi search does not document date filters, so also check dates locally.
        params.update(year=str(year), first_air_date_year=str(year))
    headers = {}
    if read_token:
        headers["Authorization"] = f"Bearer {read_token}"
    else:
        params["api_key"] = api_key
    response = http.request(
        "tmdb", "GET", f"{URL}/search/multi", params=params, headers=headers,
        cache_key=f"search:v1:{normalized}:{year or ''}" + (":adult" if adult else ""),
    )
    results = (response or {}).get("results")
    if not isinstance(results, list):
        return None

    kind = kind.lower() if kind else None
    matches = {}
    for item in results:
        result = _match(item, normalized, year, kind, adult)
        if result is not None:
            matches[result["media_type"], result["tmdb_id"]] = result
    # A same-title remake or adaptation needs more information to yield evidence.
    return next(iter(matches.values())) if len(matches) == 1 else None


def _match(item: dict, normalized: str, year: int | None, kind: str | None, adult: bool = False) -> dict | None:
    if not isinstance(item, dict):
        return None
    media_type = item.get("media_type")
    if media_type not in ("tv", "movie") or (kind and media_type != kind) or (item.get("adult") and not adult):
        return None
    if media_type == "tv":
        title, original, date = item.get("name"), item.get("original_name"), item.get("first_air_date")
    else:
        title, original, date = item.get("title"), item.get("original_title"), item.get("release_date")
    if not any(isinstance(name, str) and norm_title(name) == normalized for name in (title, original)):
        return None
    date_year = date[:4] if isinstance(date, str) else ""
    result_year = int(date_year) if len(date_year) == 4 and date_year.isdecimal() else None
    if year is not None and result_year != year:
        return None
    tmdb_id = item.get("id")
    genres = item.get("genre_ids")
    if type(tmdb_id) is not int or tmdb_id <= 0 or not isinstance(genres, list):
        return None
    countries = item.get("origin_country")
    return {
        "tmdb_id": tmdb_id,
        "media_type": media_type,
        "title": title or original,
        "year": result_year,
        "original_language": item.get("original_language"),
        "origin_country": countries if isinstance(countries, list) else [],
        "genre_ids": genres,
        "is_animation": _ANIMATION in genres,
    }


def tmdb_non_anime_evidence(result: dict | None) -> tuple[float, str] | None:
    if not result:
        return None
    if result.get("is_animation") is False:
        return -3.0, "TMDB matches a live-action title"
    language = result.get("original_language")
    if result.get("is_animation") is True and language and language != "ja":
        if "JP" not in (result.get("origin_country") or []):
            return -2.0, "TMDB matches an animated title from outside Japan"
    return None
