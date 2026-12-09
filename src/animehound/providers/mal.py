"""Official MyAnimeList v2 metadata keyed by MAL ID."""

from __future__ import annotations

from ..catalog.normalize import norm_tag
from ..db import Database
from ._catalog import (
    add_english_title, clean_synopsis, local_id, numeric_id, set_fields, set_rating,
    set_recommendation, set_status, set_tag,
)
from .base import ProviderError, ProviderHTTP

URL = "https://api.myanimelist.net/v2"
_FIELDS = (
    "id,title,alternative_titles,start_date,synopsis,mean,rank,popularity,num_list_users,"
    "num_scoring_users,media_type,status,genres,num_episodes,source,studios,related_anime,recommendations"
)


def fetch_anime(http: ProviderHTTP, client_id: str, mal_id: int) -> dict | None:
    mal_id = numeric_id(mal_id)
    path = f"anime/{mal_id}"
    response = http.request(
        "mal", "GET", f"{URL}/{path}", params={"fields": _FIELDS},
        headers={"X-MAL-CLIENT-ID": client_id}, cache_key=path,
    )
    if response is None and http.is_not_found("mal", path):
        return None
    if response is None or response.get("id") != mal_id:
        raise ProviderError("MyAnimeList anime is unavailable")
    return response


def apply_mal(db: Database, mal_id: int, data: dict | None, now: float) -> None:
    with db.tx():
        anime_id = local_id(db, "mal", mal_id)
        if anime_id is None:
            return
        if data is None:
            set_status(db, anime_id, "mal", now, "not_found")
            return

        current = db.one(
            "SELECT a.synopsis,a.title_english,a.popularity,p.provider AS popularity_source "
            "FROM anime AS a LEFT JOIN field_provenance AS p "
            "ON p.anime_id=a.id AND p.field='popularity' WHERE a.id=?",
            (anime_id,),
        )
        english = ((data.get("alternative_titles") or {}).get("en") or "").strip()
        members = data.get("num_list_users")
        use_members = current["popularity"] is None or current["popularity_source"] != "anilist"
        set_fields(
            db, anime_id, "mal", now,
            title_english=(english or None) if current["title_english"] is None else None,
            synopsis=clean_synopsis(data.get("synopsis")) if not (current["synopsis"] or "").strip() else None,
            popularity=members if use_members else None,
        )
        if english:
            add_english_title(db, anime_id, english)

        set_rating(
            db, anime_id, "mal", now, score=data.get("mean"), scale=10,
            votes=data.get("num_scoring_users"), popularity=members,
        )
        if "genres" in data:
            db.execute("DELETE FROM anime_tags WHERE anime_id=? AND source='mal'", (anime_id,))
            for genre in data.get("genres") or []:
                name = genre.get("name") or ""
                norm = norm_tag(name)
                if norm:
                    set_tag(db, anime_id, "mal", name, norm, True, 1.0)

        _apply_connections(db, anime_id, data)
        set_status(db, anime_id, "mal", now, "ok")


def _apply_connections(db: Database, anime_id: int, data: dict) -> None:
    for rec in data.get("recommendations") or []:
        target = local_id(db, "mal", (rec.get("node") or {}).get("id"))
        weight = rec.get("num_recommendations")
        if target is not None and target != anime_id and weight is not None:
            set_recommendation(db, anime_id, target, "mal", weight)

    for edge in data.get("related_anime") or []:
        target = local_id(db, "mal", (edge.get("node") or {}).get("id"))
        relation = edge.get("relation_type")
        if target is not None and target != anime_id and relation:
            db.execute(
                "INSERT INTO anime_relations(anime_id,related_id,relation,source) VALUES(?,?,?,'mal') "
                "ON CONFLICT(anime_id,related_id,relation) DO UPDATE SET source=excluded.source",
                (anime_id, target, relation.upper()),
            )
