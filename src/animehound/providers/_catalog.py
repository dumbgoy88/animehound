"""Catalog writes shared by public metadata adapters."""

from html.parser import HTMLParser

from ..db import Database


class _SynopsisParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []

    def handle_starttag(self, tag, attrs):
        if tag == "br":
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag in {"p", "div", "li"}:
            self.parts.append("\n")

    def handle_data(self, data):
        self.parts.append(data)


def clean_synopsis(value: str | None) -> str | None:
    if not value:
        return None
    parser = _SynopsisParser()
    parser.feed(value)
    parser.close()
    return "".join(parser.parts).strip() or None


def local_id(db: Database, provider: str, provider_id: int | str | None) -> int | None:
    if provider_id is None:
        return None
    return db.scalar(
        "SELECT anime_id FROM anime_ids WHERE provider=? AND provider_id=?",
        (provider, str(provider_id)),
    )


def set_fields(db: Database, anime_id: int, provider: str, now: float, **fields) -> None:
    for field, value in fields.items():
        if value is None:
            continue
        # Field names are fixed keyword arguments supplied by the adapters.
        db.execute(f"UPDATE anime SET {field}=?, updated_at=? WHERE id=?", (value, now, anime_id))
        db.execute(
            "INSERT INTO field_provenance(anime_id,field,provider,fetched_at) VALUES(?,?,?,?) "
            "ON CONFLICT(anime_id,field) DO UPDATE SET provider=excluded.provider, "
            "fetched_at=excluded.fetched_at",
            (anime_id, field, provider, now),
        )


def set_rating(
    db: Database, anime_id: int, provider: str, now: float, *, score: float | None,
    scale: int, popularity: int | None, votes: int | None = None,
) -> None:
    db.execute(
        "INSERT INTO provider_ratings(anime_id,provider,score,scale_max,votes,popularity,fetched_at) "
        "VALUES(?,?,?,?,?,?,?) ON CONFLICT(anime_id,provider) DO UPDATE SET score=excluded.score, "
        "scale_max=excluded.scale_max, votes=excluded.votes, popularity=excluded.popularity, "
        "fetched_at=excluded.fetched_at",
        (anime_id, provider, score, scale, votes, popularity, now),
    )


def set_status(db: Database, anime_id: int, provider: str, now: float, status: str) -> None:
    db.execute(
        "INSERT INTO anime_enrichment(anime_id,provider,fetched_at,status) VALUES(?,?,?,?) "
        "ON CONFLICT(anime_id,provider) DO UPDATE SET fetched_at=excluded.fetched_at, "
        "status=excluded.status",
        (anime_id, provider, now, status),
    )


def set_recommendation(
    db: Database, anime_id: int, target_id: int, source: str, weight: float,
) -> None:
    db.execute(
        "INSERT INTO anime_recs(anime_id,rec_anime_id,weight,source) VALUES(?,?,?,?) "
        "ON CONFLICT(anime_id,rec_anime_id,source) DO UPDATE SET weight=excluded.weight",
        (anime_id, target_id, weight, source),
    )


def numeric_id(value: int | str) -> int:
    key = str(value)
    if not key.isascii() or not key.isdecimal() or int(key) <= 0:
        raise ValueError("Expected a positive numeric provider ID")
    return int(key)
