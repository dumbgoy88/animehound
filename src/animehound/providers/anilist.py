"""AniList's public GraphQL metadata and manual title search."""

from __future__ import annotations

import re

from ..catalog.normalize import GENRE_TAGS, norm_tag, norm_title
from ..db import Database
from ._catalog import (
    clean_synopsis, local_id, numeric_id, set_fields, set_rating, set_recommendation, set_status,
)
from .base import ProviderError, ProviderHTTP

URL = "https://graphql.anilist.co"
BATCH_SIZE = 50
_MEDIA_QUERY = """
query AnimeHoundMedia($ids: [Int!]!) {
  Page(perPage: 50) {
    media(id_in: $ids, type: ANIME) {
      id idMal title { romaji english native } description(asHtml: false)
      format episodes duration seasonYear countryOfOrigin isAdult source
      popularity averageScore meanScore favourites genres
      tags { name rank isMediaSpoiler }
      studios { edges { isMain node { name } } }
      staff(perPage: 25) { edges { role node { id name { full native } } } }
      recommendations(perPage: 25, sort: RATING_DESC) {
        nodes { rating mediaRecommendation { id } }
      }
      relations { edges { relationType(version: 2) node { id type } } }
    }
  }
}
"""
_SEARCH_QUERY = """
query AnimeHoundSearch($s: String!) {
  Page(perPage: 10) {
    media(search: $s, type: ANIME) {
      id idMal title { romaji english native } format seasonYear episodes
    }
  }
}
"""
_RELATION_TYPES = {
    "SEQUEL", "PREQUEL", "SIDE_STORY", "PARENT", "SPIN_OFF", "ALTERNATIVE",
    "SUMMARY", "COMPILATION", "CONTAINS", "OTHER",
}
_STAFF_ROLES = {
    "animation director": "animation_director",
    "sound director": "sound_director",
    "art director": "art_director",
    "series composition": "writer",
    "script": "writer",
    "screenplay": "writer",
    "original creator": "original_creator",
    "original story": "original_creator",
    "character design": "character_design",
    "music": "composer",
}
_FILE_PATH = re.compile(
    r"^(?:~|[a-z]:|file:)|[/\\]|"
    r"\.(?:mkv|mp4|avi|mov|webm|m4v|ts|m2ts|wmv|mpg|mpeg|flv|ogm|torrent|ass|srt)$",
    re.IGNORECASE,
)


def fetch_media_batch(http: ProviderHTTP, anilist_ids: list[int]) -> list[dict]:
    ids = sorted({numeric_id(value) for value in anilist_ids})
    result = []
    for offset in range(0, len(ids), BATCH_SIZE):
        batch = ids[offset:offset + BATCH_SIZE]
        key = "media:v1:" + ",".join(map(str, batch))
        result.extend(_query(http, _MEDIA_QUERY, {"ids": batch}, key))
    return result


def search_title(http: ProviderHTTP, title: str) -> list[dict]:
    title = title.strip()
    if _FILE_PATH.search(title):
        return []
    normalized = norm_title(title)
    if not normalized:
        return []
    return _query(http, _SEARCH_QUERY, {"s": normalized}, f"search:v1:{normalized}")


def _query(http: ProviderHTTP, query: str, variables: dict, key: str) -> list[dict]:
    response = http.request(
        "anilist", "POST", URL, json={"query": query, "variables": variables}, cache_key=key,
    )
    if response is None and http.is_not_found("anilist", key):
        return []
    page = ((response or {}).get("data") or {}).get("Page") or {}
    media = page.get("media")
    if not isinstance(media, list) or any(not isinstance(item, dict) or "id" not in item for item in media):
        raise ProviderError("AniList media is unavailable")
    return media


def apply_media(db: Database, media: dict, now: float) -> None:
    with db.tx():
        anime_id = local_id(db, "anilist", media["id"])
        if anime_id is None:
            return
        english = ((media.get("title") or {}).get("english") or "").strip()
        popularity = media.get("popularity")
        set_fields(
            db, anime_id, "anilist", now, title_english=english or None,
            synopsis=clean_synopsis(media.get("description")),
            origin_country=media.get("countryOfOrigin"), is_adult=media.get("isAdult"),
            source_material=media.get("source"), popularity=popularity,
        )
        if english:
            norm = norm_title(english)
            inserted = db.execute(
                "INSERT INTO anime_titles(anime_id,title,norm,kind) VALUES(?,?,?,'english') "
                "ON CONFLICT(anime_id,title) DO NOTHING", (anime_id, english, norm),
            )
            if inserted.rowcount:
                db.execute("INSERT INTO anime_titles_fts(norm,anime_id) VALUES(?,?)", (norm, anime_id))

        set_rating(
            db, anime_id, "anilist", now, score=media.get("averageScore") or media.get("meanScore"),
            scale=100, popularity=popularity,
        )
        _apply_tags(db, anime_id, media)
        _apply_staff(db, anime_id, (media.get("staff") or {}).get("edges") or [])
        _apply_connections(db, anime_id, media)
        set_status(db, anime_id, "anilist", now, "ok")


def _apply_tags(db: Database, anime_id: int, media: dict) -> None:
    if "genres" not in media and "tags" not in media:
        return
    tags: dict[str, tuple[str, bool, float]] = {}
    for tag in media.get("tags") or []:
        if tag and tag.get("name") and not tag.get("isMediaSpoiler"):
            name = tag["name"]
            norm = norm_tag(name)
            tags[norm] = (name, norm in GENRE_TAGS, (tag.get("rank") or 0) / 100)
    for genre in media.get("genres") or []:
        if genre:
            tags[norm_tag(genre)] = (genre, True, 1.0)

    db.execute("DELETE FROM anime_tags WHERE anime_id=? AND source='anilist'", (anime_id,))
    for norm, (name, genre, score) in tags.items():
        if not norm:
            continue
        tag_id = db.scalar(
            "INSERT INTO tags(name,norm,origin,is_genre) VALUES(?,?,'provider',?) "
            "ON CONFLICT(norm,origin) DO UPDATE SET is_genre=max(tags.is_genre,excluded.is_genre) "
            "RETURNING id",
            (name, norm, genre),
        )
        db.execute(
            "INSERT INTO anime_tags(anime_id,tag_id,source,score) VALUES(?,?,'anilist',?)",
            (anime_id, tag_id, score),
        )


def _staff_role(raw_role: str) -> str | None:
    text = raw_role.casefold()
    for phrase, role in _STAFF_ROLES.items():
        if phrase in text:
            return role
    if "director" in text and "episode director" not in text:
        return "director"
    return None


def _apply_staff(db: Database, anime_id: int, edges: list[dict]) -> None:
    for edge in edges:
        if not edge or not edge.get("node"):
            continue
        raw_role = edge.get("role") or edge.get("staffRole") or ""
        role = _staff_role(raw_role)
        node = edge["node"]
        name = node.get("name") or {}
        full = name.get("full") or name.get("native")
        if role is None or not full or node.get("id") is None:
            continue
        staff_id = db.scalar(
            "INSERT INTO staff(name,name_native,norm,provider,provider_id) VALUES(?,?,?,'anilist',?) "
            "ON CONFLICT(provider,provider_id) DO UPDATE SET name=excluded.name, "
            "name_native=excluded.name_native, norm=excluded.norm RETURNING id",
            (full, name.get("native"), norm_title(full), str(node["id"])),
        )
        db.execute(
            "INSERT INTO anime_staff(anime_id,staff_id,role,raw_role) VALUES(?,?,?,?) "
            "ON CONFLICT(anime_id,staff_id,role) DO UPDATE SET raw_role=excluded.raw_role",
            (anime_id, staff_id, role, raw_role),
        )


def _apply_connections(db: Database, anime_id: int, media: dict) -> None:
    for rec in (media.get("recommendations") or {}).get("nodes") or []:
        if not rec:
            continue
        rec_id = local_id(db, "anilist", (rec.get("mediaRecommendation") or {}).get("id"))
        if rec_id is not None and rec_id != anime_id:
            set_recommendation(db, anime_id, rec_id, "anilist", max(rec.get("rating") or 0, 0) + 1)

    for edge in (media.get("relations") or {}).get("edges") or []:
        if not edge:
            continue
        node = edge.get("node") or {}
        relation = edge.get("relationType")
        if node.get("type") != "ANIME" or relation not in _RELATION_TYPES:
            continue
        related_id = local_id(db, "anilist", node.get("id"))
        if related_id is not None and related_id != anime_id:
            db.execute(
                "INSERT INTO anime_relations(anime_id,related_id,relation,source) VALUES(?,?,?,'anilist') "
                "ON CONFLICT(anime_id,related_id,relation) DO UPDATE SET source=excluded.source",
                (anime_id, related_id, relation),
            )
