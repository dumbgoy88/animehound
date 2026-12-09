import json
import time

import httpx
import pytest

from animehound.config import Settings
from animehound.db import Database
from animehound.providers import anilist, jikan, kitsu
from animehound.providers.base import DAY, USER_AGENT, ProviderHTTP, RateLimiter
from animehound.providers.manager import ProviderManager


@pytest.fixture
def db(tmp_path):
    database = Database(tmp_path / "t.sqlite3")
    database.executemany("INSERT INTO anime(id,title) VALUES(?,?)", [(1, "First"), (2, "Second")])
    database.executemany(
        "INSERT INTO anime_ids(anime_id,provider,provider_id) VALUES(?,?,?)",
        [(1, "anilist", "11"), (2, "anilist", "22"), (1, "mal", "111"),
         (2, "mal", "222"), (1, "kitsu", "1")],
    )
    yield database
    database.close()


@pytest.fixture(autouse=True)
def no_throttle(monkeypatch):
    monkeypatch.setattr(RateLimiter, "acquire", lambda self: None)


@pytest.fixture
def transport(db):
    clients = []

    def make(handler, *, offline=False):
        client = httpx.Client(transport=httpx.MockTransport(handler))
        clients.append(client)
        return ProviderHTTP(db, client, offline=offline)

    yield make
    for client in clients:
        client.close()


def test_cache_and_offline(db, transport):
    calls = []

    def respond(request):
        calls.append(request)
        return httpx.Response(200, json={"data": {"title": "Anime"}})

    http = transport(respond)
    url = "https://api.jikan.moe/v4/anime/111/full"
    assert http.request("jikan", "GET", url, cache_key="cached") == {"data": {"title": "Anime"}}
    assert http.request("jikan", "GET", url, cache_key="cached") == {"data": {"title": "Anime"}}
    http.offline = True
    assert http.request("jikan", "GET", url, cache_key="cached") == {"data": {"title": "Anime"}}
    assert http.request("jikan", "GET", url, cache_key="uncached") is None
    assert len(calls) == 1
    assert calls[0].headers["User-Agent"] == USER_AGENT
    assert db.scalar("SELECT requests FROM provider_health WHERE provider='jikan'") == 1


def test_retry_after_and_health_reset(db, transport, monkeypatch):
    responses = iter([
        httpx.Response(429, headers={"Retry-After": "12"}),
        httpx.Response(200, json={"ok": True}),
    ])
    waits = []
    monkeypatch.setattr("animehound.providers.base.time.sleep", waits.append)
    http = transport(lambda _: next(responses))
    assert http.request("anilist", "POST", anilist.URL) == {"ok": True}
    assert waits == [12]
    health = db.one("SELECT * FROM provider_health WHERE provider='anilist'")
    assert health["requests"] == 2
    assert health["last_error_msg"] == "HTTP 429"
    assert health["consecutive_errors"] == 0
    assert health["last_ok"] >= health["last_error"]


def test_disables_after_five_failed_attempts(db, transport, monkeypatch):
    calls = []

    def unavailable(request):
        calls.append(request)
        raise httpx.ReadTimeout("test timeout", request=request)

    monkeypatch.setattr("animehound.providers.base.time.sleep", lambda _: None)
    http = transport(unavailable)
    for _ in range(3):
        assert http.request("jikan", "GET", jikan.URL) is None
    assert len(calls) == 5
    health = db.one("SELECT * FROM provider_health WHERE provider='jikan'")
    assert health["consecutive_errors"] == health["requests"] == 5
    assert time.time() + 590 < health["disabled_until"] <= time.time() + 600


def test_anilist_apply_writes_catalog_and_fts(db):
    media = {
        "id": 11, "title": {"english": "First & Only"},
        "description": "<i>One &amp; two.</i><br />Three.", "countryOfOrigin": "JP",
        "isAdult": False, "source": "MANGA", "popularity": 100, "meanScore": 87,
        "genres": ["Action"],
        "tags": [{"name": "Action", "rank": 60}, {"name": "School Life", "rank": 80},
                 {"name": "Secret", "rank": 100, "isMediaSpoiler": True}],
        "staff": {"edges": [
            {"role": role, "node": {"id": index, "name": {"full": f"Staff {index}", "native": "人"}}}
            for index, role in enumerate([
                "Director", "Chief Animation Director", "Episode Director", "Script",
                "Original Story", "Character Design", "Music", "Art Director", "Sound Director",
            ], 1)
        ]},
        "recommendations": {"nodes": [
            {"rating": -4, "mediaRecommendation": {"id": 22}},
            {"rating": 52, "mediaRecommendation": {"id": 999}},
        ]},
        "relations": {"edges": [
            {"relationType": "SEQUEL", "node": {"id": 22, "type": "ANIME"}},
            {"relationType": "SIDE_STORY", "node": {"id": 22, "type": "MANGA"}},
            {"relationType": "ADAPTATION", "node": {"id": 22, "type": "ANIME"}},
        ]},
    }
    anilist.apply_media(db, media, 123)
    anilist.apply_media(db, media, 124)
    assert tuple(db.one(
        "SELECT title_english,synopsis,origin_country,is_adult,source_material,popularity FROM anime WHERE id=1"
    )) == ("First & Only", "One & two.\nThree.", "JP", 0, "MANGA", 100)
    assert [tuple(row) for row in db.query(
        "SELECT norm,is_genre,score FROM tags JOIN anime_tags ON tag_id=tags.id ORDER BY norm"
    )] == [("action", 1, 1.0), ("school", 0, 0.8)]
    assert dict(db.query("SELECT raw_role,role FROM anime_staff")) == {
        "Director": "director", "Chief Animation Director": "animation_director",
        "Script": "writer", "Original Story": "original_creator",
        "Character Design": "character_design", "Music": "composer",
        "Art Director": "art_director", "Sound Director": "sound_director",
    }
    assert [tuple(row) for row in db.query("SELECT * FROM anime_recs")] == [(1, 2, 1, "anilist")]
    assert [tuple(row) for row in db.query("SELECT * FROM anime_relations")] == [(1, 2, "SEQUEL", "anilist")]
    assert {tuple(row) for row in db.query("SELECT field,provider,fetched_at FROM field_provenance")} == {
        (field, "anilist", 124)
        for field in ("title_english", "synopsis", "origin_country", "is_adult", "source_material", "popularity")
    }
    assert tuple(db.one("SELECT score,scale_max,votes,popularity FROM provider_ratings")) == (87, 100, None, 100)
    assert tuple(db.one("SELECT kind,title FROM anime_titles")) == ("english", "First & Only")
    assert db.scalar("SELECT count(*) FROM anime_titles_fts WHERE anime_titles_fts MATCH 'only'") == 1
    assert db.scalar("SELECT status FROM anime_enrichment") == "ok"


def test_jikan_apply_preserves_existing_metadata(db):
    full = {"synopsis": "From MAL", "score": 8.1, "scored_by": 20, "members": 51}
    recs = [{"entry": {"mal_id": 222}, "votes": 7}, {"entry": {"mal_id": 999}, "votes": 5}]
    jikan.apply_jikan(db, 111, full, recs, 123)
    jikan.apply_jikan(db, 111, {**full, "synopsis": "Different", "members": 60}, recs, 124)
    assert tuple(db.one("SELECT synopsis,popularity FROM anime WHERE id=1")) == ("From MAL", 51)
    assert tuple(db.one("SELECT provider,score,scale_max,votes,popularity FROM provider_ratings")) == (
        "mal", 8.1, 10, 20, 60,
    )
    assert [tuple(row) for row in db.query("SELECT * FROM anime_recs")] == [(1, 2, 7, "mal")]
    assert {tuple(row) for row in db.query("SELECT field,provider,fetched_at FROM field_provenance")} == {
        ("synopsis", "jikan", 123), ("popularity", "jikan", 123),
    }
    assert db.scalar("SELECT status FROM anime_enrichment WHERE provider='jikan'") == "ok"


def test_anilist_batch_missing_id_and_freshness(db, transport):
    payloads = []

    def respond(request):
        payloads.append(json.loads(request.content))
        return httpx.Response(200, json={"data": {"Page": {"media": [{"id": 11, "popularity": 500}]}}})

    manager = ProviderManager(db, Settings(), transport(respond))
    assert manager.enrich([1, 2], ("anilist",)) == {
        "ok": 1, "not_found": 1, "error": 0, "skipped": 0, "cancelled": False,
    }
    assert manager.enrich([1, 2], ("anilist",))["skipped"] == 2
    assert [payload["variables"] for payload in payloads] == [{"ids": [11, 22]}]
    assert db.scalar("SELECT popularity_rank FROM anime WHERE id=1") is not None
    assert db.scalar("SELECT status FROM anime_enrichment WHERE anime_id=2") == "not_found"


def test_jikan_404_is_negative_cached(db, transport):
    calls = []

    def respond(request):
        calls.append(request.url.path)
        return httpx.Response(404)

    manager = ProviderManager(db, Settings(), transport(respond))
    assert manager.enrich([1], ("jikan",))["not_found"] == 1
    assert manager.enrich([1], ("jikan",), force=True)["not_found"] == 1
    assert calls == ["/v4/anime/111/full"]
    status, cache_age = db.one("SELECT status,expires_at-fetched_at FROM provider_cache")
    assert status == 404
    assert cache_age == 7 * DAY


def test_provider_error_is_not_not_found_and_does_not_stop_run(db, transport):
    def respond(request):
        if request.url.host == "graphql.anilist.co":
            return httpx.Response(200, json={"errors": [{"message": "Bad query"}]})
        if request.url.path.endswith("/full"):
            return httpx.Response(200, json={"data": {"score": 6}})
        return httpx.Response(200, json={"data": []})

    manager = ProviderManager(db, Settings(), transport(respond))
    stats = manager.enrich([1])
    assert stats["error"] == stats["ok"] == 1
    assert {tuple(row) for row in db.query("SELECT provider,status FROM anime_enrichment")} == {
        ("anilist", "error"), ("jikan", "ok"),
    }
    assert db.scalar("SELECT count(*) FROM provider_cache WHERE provider='anilist'") == 0


def test_manager_offline_and_kitsu_opt_in(db, transport):
    paths = []

    def respond(request):
        paths.append(request.url.path)
        return httpx.Response(200, json={
            "data": {"attributes": {"averageRating": "81.25", "userCount": 42, "synopsis": "Kitsu"}},
        })

    http = transport(respond)
    settings = Settings()
    manager = ProviderManager(db, settings, http)
    assert manager.enrich([1], ("kitsu",))["ok"] == 0
    assert paths == []
    settings.providers.enabled["kitsu"] = True
    settings.providers.offline_only = True
    assert manager.enrich([1], ("kitsu",))["skipped"] == 1
    assert paths == []
    settings.providers.offline_only = False
    assert manager.enrich([1], ("kitsu",))["ok"] == 1
    assert paths == ["/api/edge/anime/1"]
    assert tuple(db.one("SELECT score, scale_max, popularity FROM provider_ratings")) == (81.25, 100, 42)
    assert db.scalar("SELECT synopsis FROM anime WHERE id=1") == "Kitsu"


def test_manual_search_sends_normalized_titles_only(transport):
    variables = []

    def respond(request):
        variables.append(json.loads(request.content)["variables"])
        return httpx.Response(200, json={"data": {"Page": {"media": [{"id": 11}]}}})

    http = transport(respond)
    assert anilist.search_title(http, "/media/library/First.mkv") == []
    assert anilist.search_title(http, "library/Anime/First") == []
    assert anilist.search_title(http, "C:\\Library\\First.mkv") == []
    assert anilist.search_title(http, "  FIRST!  ") == [{"id": 11}]
    assert variables == [{"s": "first"}]


def test_bulk_prefers_missing_popularity_in_catalog_order(db, transport):
    batches = []

    def respond(request):
        ids = json.loads(request.content)["variables"]["ids"]
        batches.append(ids)
        return httpx.Response(200, json={
            "data": {"Page": {"media": [{"id": number, "popularity": 123} for number in ids]}},
        })

    db.execute("UPDATE anime SET popularity=99 WHERE id=1")
    db.execute("INSERT INTO anime(id,title) VALUES(3,'No provider ID')")
    db.execute("INSERT INTO anime_enrichment VALUES(2,'anilist',?,'ok')", (time.time(),))
    manager = ProviderManager(db, Settings(), transport(respond))
    assert manager.enrich_popularity_bulk(limit=1)["ok"] == 1
    assert batches == [[22]]
    assert [row["popularity"] for row in db.query("SELECT popularity FROM anime ORDER BY id")] == [99, 123, None]
    assert all(
        row["popularity_rank"] is not None for row in db.query("SELECT popularity_rank FROM anime")
    )


def test_batch_size_and_cancellation(db, transport):
    db.executemany("INSERT INTO anime(id,title) VALUES(?,'Anime')", [(n,) for n in range(3, 53)])
    db.executemany(
        "INSERT INTO anime_ids(anime_id,provider,provider_id) VALUES(?,'anilist',?)",
        [(n, str(100 + n)) for n in range(3, 53)],
    )
    batches = []
    progress = []

    def respond(request):
        ids = json.loads(request.content)["variables"]["ids"]
        batches.append(ids)
        return httpx.Response(200, json={"data": {"Page": {"media": [{"id": n} for n in ids]}}})

    manager = ProviderManager(db, Settings(), transport(respond))
    stats = manager.enrich(
        range(1, 53), ("anilist",),
        progress=lambda *args: progress.append(args), cancel=lambda: bool(batches),
    )
    assert stats["cancelled"]
    assert stats["ok"] == 50
    assert [len(batch) for batch in batches] == [50]
    assert progress[-1] == (50, 52, "anilist")
