import logging

import httpx
import pytest

from animehound.config import Settings
from animehound.db import Database
from animehound.providers import mal, tmdb
from animehound.providers.base import ProviderHTTP, RateLimiter
from animehound.providers.manager import ProviderManager


@pytest.fixture
def db(tmp_path):
    database = Database(tmp_path / "catalog.sqlite3")
    database.executemany("INSERT INTO anime(id,title) VALUES(?,?)", [(1, "First"), (2, "Second")])
    database.executemany(
        "INSERT INTO anime_ids(anime_id,provider,provider_id) VALUES(?,'mal',?)",
        [(1, "111"), (2, "222")],
    )
    yield database
    database.close()


@pytest.fixture
def transport(db, monkeypatch):
    monkeypatch.setattr(RateLimiter, "acquire", lambda self: None)
    clients = []

    def make(handler, *, offline=False):
        client = httpx.Client(transport=httpx.MockTransport(handler))
        clients.append(client)
        return ProviderHTTP(db, client, offline=offline)

    yield make
    for client in clients:
        client.close()


def test_mal_applies_metadata_and_preserves_anilist_popularity(db):
    db.execute("UPDATE anime SET popularity=10 WHERE id=1")
    data = {
        "alternative_titles": {"en": " First in English "},
        "synopsis": "<b>First</b> &amp; Second",
        "mean": 8.2,
        "num_scoring_users": 94,
        "num_list_users": 120,
        "genres": [{"name": "Action"}],
        "recommendations": [{"node": {"id": 222}, "num_recommendations": 7}],
        "related_anime": [{"node": {"id": 222}, "relation_type": "sequel"}],
    }
    mal.apply_mal(db, 111, data, 123)
    assert tuple(db.one("SELECT title_english,synopsis,popularity FROM anime WHERE id=1")) == (
        "First in English", "First & Second", 120,
    )
    assert tuple(db.one("SELECT kind,title FROM anime_titles")) == ("english", "First in English")
    assert db.scalar("SELECT count(*) FROM anime_titles_fts WHERE anime_titles_fts MATCH 'english'") == 1
    assert tuple(db.one("SELECT provider,score,scale_max,votes,popularity FROM provider_ratings")) == (
        "mal", 8.2, 10, 94, 120,
    )
    assert tuple(db.one("SELECT * FROM anime_recs")) == (1, 2, 7, "mal")
    assert tuple(db.one("SELECT * FROM anime_relations")) == (1, 2, "SEQUEL", "mal")
    assert tuple(db.one("SELECT norm,is_genre,source FROM tags JOIN anime_tags ON tag_id=tags.id")) == (
        "action", 1, "mal",
    )
    assert {tuple(row) for row in db.query("SELECT field,provider,fetched_at FROM field_provenance")} == {
        (field, "mal", 123) for field in ("title_english", "synopsis", "popularity")
    }

    db.execute("UPDATE anime SET popularity=800 WHERE id=1")
    db.execute("UPDATE field_provenance SET provider='anilist' WHERE field='popularity'")
    mal.apply_mal(db, 111, {**data, "num_list_users": 140, "synopsis": "Other synopsis"}, 124)
    assert tuple(db.one("SELECT synopsis,popularity FROM anime WHERE id=1")) == ("First & Second", 800)
    assert db.scalar("SELECT popularity FROM provider_ratings WHERE provider='mal'") == 140
    assert tuple(db.one("SELECT provider,status,fetched_at FROM anime_enrichment")) == ("mal", "ok", 124)


def test_mal_key_enables_default_enrichment(db, transport, monkeypatch):
    calls = []
    client_id = "test-mal-client-id"
    monkeypatch.setattr(
        "animehound.providers.manager.load_secrets", lambda: {"providers": {"mal": {"client_id": client_id}}},
    )

    def respond(request):
        calls.append(request)
        return httpx.Response(200, json={"id": 111, "mean": 7})

    settings = Settings()
    settings.providers.enabled.update(anilist=False, jikan=False)
    manager = ProviderManager(db, settings, transport(respond))
    assert manager.enrich([1])["ok"] == 1
    assert len(calls) == 1
    request = calls[0]
    assert request.headers["X-MAL-CLIENT-ID"] == client_id
    assert request.method == "GET"
    assert request.url.host == "api.myanimelist.net"
    assert request.url.path == "/v2/anime/111"
    assert set(request.url.params["fields"].split(",")) >= {"num_scoring_users", "related_anime"}
    assert client_id not in str(request.url)
    assert db.scalar("SELECT key FROM provider_cache WHERE provider='mal'") == "anime/111"

    settings.providers.enabled["mal"] = False
    assert manager.enrich([2], ("mal",))["ok"] == 0
    assert len(calls) == 1


def test_mal_skips_without_key(db, transport):
    http = transport(lambda _: pytest.fail("unexpected provider request"))
    manager = ProviderManager(db, Settings(), http, secrets={})
    assert manager.enrich([1], ("mal",)) == {
        "ok": 0, "not_found": 0, "error": 0, "skipped": 1, "cancelled": False,
    }
    assert db.scalar("SELECT count(*) FROM provider_cache") == 0


_SHOW = {
    "id": 123, "media_type": "tv", "name": "Test Show", "origin_country": ["US"],
    "first_air_date": "2020-01-02", "original_language": "en", "genre_ids": [18],
}


@pytest.mark.parametrize("use_token", [True, False])
def test_tmdb_auth_search_cache_and_paths(db, transport, caplog, use_token):
    caplog.set_level(logging.INFO, logger="httpx")
    calls = []
    creds = {"api_key": "test-secret-tmdb-key"}
    if use_token:
        creds["read_token"] = "test-secret-tmdb-token"

    def respond(request):
        calls.append(request)
        return httpx.Response(200, json={"results": [
            {"id": 1, "media_type": "person", "name": "Test Show"},
            {**_SHOW, "id": 2, "first_air_date": "2010-01-02"},
            _SHOW,
        ]})

    manager = ProviderManager(db, Settings(), transport(respond), secrets={"providers": {"tmdb": creds}})
    assert manager.tmdb_lookup("  TEST Show!  ", 2020) == {
        "tmdb_id": 123, "media_type": "tv", "title": "Test Show", "year": 2020,
        "original_language": "en", "origin_country": ["US"], "genre_ids": [18], "is_animation": False,
    }
    assert manager.tmdb_lookup("test show", 2020)["tmdb_id"] == 123
    for title in ("/library/Test Show.mkv", r"C:\library\Test Show", "folder／Test Show", "Test Show.mp4"):
        assert manager.tmdb_lookup(title, 2020) is None
    assert len(calls) == 1

    request = calls[0]
    assert request.url.path == "/3/search/multi"
    assert request.url.params["query"] == "test show"
    assert request.url.params["year"] == request.url.params["first_air_date_year"] == "2020"
    assert request.url.params["include_adult"] == "false"
    if use_token:
        assert request.headers["Authorization"] == f"Bearer {creds['read_token']}"
        assert "api_key" not in request.url.params
    else:
        assert "Authorization" not in request.headers
        assert request.url.params["api_key"] == creds["api_key"]
    key, body = db.one("SELECT key,body FROM provider_cache WHERE provider='tmdb'")
    assert key == "search:v1:test show:2020"
    assert "/" not in key and "\\" not in key
    for secret in creds.values():
        assert secret not in key and secret not in body and secret not in caplog.text

    manager.settings.providers.offline_only = True
    assert manager.tmdb_lookup("test show", 2020) is None
    assert len(calls) == 1


def test_tmdb_requires_a_confident_match_and_can_filter_kind(transport):
    movie = {"id": 15, "media_type": "movie", "title": "Test Show", "genre_ids": [16]}
    http = transport(lambda _: httpx.Response(200, json={"results": [_SHOW, movie]}))
    creds = {"read_token": "token"}
    assert tmdb.lookup_title(http, creds, "Test Show") is None
    assert tmdb.lookup_title(http, creds, "Test Show", kind="movie")["is_animation"] is True
    assert tmdb.lookup_title(http, creds, "Test Show Returns") is None
    assert tmdb.lookup_title(http, creds, "Test Show", 2001) is None


@pytest.mark.parametrize("offline,secrets", [
    (True, {"providers": {"tmdb": {"read_token": "token"}}}),
    (False, {}),
])
def test_tmdb_skips_offline_or_without_credentials(db, transport, offline, secrets):
    http = transport(lambda _: pytest.fail("unexpected provider request"), offline=offline)
    assert ProviderManager(db, Settings(), http, secrets=secrets).tmdb_lookup("Test Show") is None


@pytest.mark.parametrize("is_animation,language,countries,reason", [
    (False, "ja", ["JP"], "live-action"),
    (True, "en", ["US"], "outside Japan"),
    (True, "ja", [], None),
    (True, "en", ["JP", "US"], None),
    (True, None, [], None),
])
def test_tmdb_non_anime_evidence(is_animation, language, countries, reason):
    result = tmdb.tmdb_non_anime_evidence({
        "is_animation": is_animation, "original_language": language, "origin_country": countries,
    })
    if reason is None:
        assert result is None
    else:
        weight, explanation = result
        assert weight < 0 and reason in explanation
    assert tmdb.tmdb_non_anime_evidence(None) is None
