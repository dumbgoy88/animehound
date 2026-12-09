"""Protocol tests for torrent client adapters."""

import json
from urllib.parse import parse_qs
from xmlrpc import client as xmlrpc

import httpx
import pytest

from animehound.config import TorrentClientConfig
from animehound.torrents import (
    STATES,
    DelugeClient,
    QBittorrentClient,
    RTorrentClient,
    TorrentClientError,
    TorrentFileInfo,
    TransmissionClient,
    make_client,
)

HASH = "ab" * 20
OTHER_HASH = "cd" * 20


def _client(kind, handler, *, path="", username=None, password=None):
    cfg = TorrentClientConfig(
        name="test client", kind=kind, url=f"http://torrent.test{path}", username=username,
    )
    http = httpx.Client(transport=httpx.MockTransport(handler))
    return make_client(cfg, password, http=http)


@pytest.mark.parametrize(("version", "actions"), [
    ("v5.0.0", ["stop", "start"]),
    ("v4.6.7", ["stop", "pause", "start", "resume"]),
])
def test_qbittorrent(version, actions):
    cases = [
        ("uploading", 1, "seeding"), ("stalledUP", 1, "seeding"),
        ("forcedUP", 1, "seeding"), ("queuedUP", 1, "queued"),
        ("checkingUP", 1, "checking"), ("pausedUP", 1, "completed"),
        ("stoppedUP", 1, "completed"), ("downloading", 0.5, "downloading"),
        ("stalledDL", 0.5, "downloading"), ("metaDL", 0, "downloading"),
        ("forcedMetaDL", 0, "downloading"), ("forcedDL", 0.5, "downloading"),
        ("queuedDL", 0.5, "queued"), ("checkingDL", 0.5, "checking"),
        ("pausedDL", 0.5, "paused"), ("stoppedDL", 0.5, "paused"),
        ("moving", 0.5, "moving"), ("error", 0.5, "error"),
        ("missingFiles", 0.5, "error"), ("checkingResumeData", 0.5, "checking"),
        ("allocating", 0.5, "downloading"), ("unknown", 0, "unknown"),
        ("future-state", 0, "unknown"),
    ]
    rows = [
        {
            "hash": f"{i:040x}".upper(), "name": "Series", "save_path": "/media",
            "state": state, "progress": progress, "total_size": 300,
        }
        for i, (state, progress, _) in enumerate(cases)
    ]
    selected = {
        **rows[0], "hash": HASH.upper(), "content_path": "/media/renamed",
        "category": "series", "tags": "anime, subbed,",
    }
    posts = []
    logins = []

    def handler(request):
        assert request.headers["Origin"] == request.headers["Referer"] == "http://torrent.test/qb"
        endpoint = request.url.path.removeprefix("/qb/api/v2/")
        if endpoint == "auth/login":
            assert request.method == "POST"
            logins.append(parse_qs(request.content.decode()))
            return httpx.Response(200, text="Ok.", headers={"Set-Cookie": "SID=abc; Path=/"})
        assert request.headers["Cookie"] == "SID=abc"
        if request.method == "POST":
            action = endpoint.removeprefix("torrents/")
            posts.append((action, parse_qs(request.content.decode())))
            status = 404 if version.startswith("v4") and action in ("stop", "start") else 200
            return httpx.Response(status)
        if endpoint == "app/version":
            return httpx.Response(200, text=version)
        if endpoint == "torrents/info":
            hashes = request.url.params.get("hashes")
            return httpx.Response(200, json={None: rows, HASH: [selected], OTHER_HASH: []}[hashes])
        assert endpoint == "torrents/files"
        assert request.url.params["hash"] == HASH
        return httpx.Response(200, json=[{"name": "renamed/E01.mkv", "size": 300, "progress": 0.4}])

    client = _client("qbittorrent", handler, path="/qb/", username="user", password="pass")
    assert isinstance(client, QBittorrentClient)
    assert client.test_connection() == version
    torrents = client.list_torrents()
    assert [torrent.state for torrent in torrents] == [state for _, _, state in cases]
    assert {torrent.state for torrent in torrents} <= set(STATES)
    assert torrents[0].content_path == "/media/Series"
    assert torrents[0].client == "test client"
    torrent = client.get_torrent(HASH.upper())
    assert torrent.info_hash == HASH
    assert torrent.content_path == "/media/renamed"
    assert torrent.category == "series"
    assert torrent.tags == ["anime", "subbed"]
    assert torrent.total_size == 300
    assert client.get_torrent(OTHER_HASH) is None
    assert client.get_files(HASH.upper()) == [TorrentFileInfo("/media/renamed/E01.mkv", 300, 0.4)]
    assert client.get_files(OTHER_HASH) == []
    client.pause(HASH.upper())
    client.resume(HASH.upper())
    client.set_location(HASH, "/new")
    client.recheck(HASH)
    client.add_label(HASH, "anime")
    assert posts == [
        *((action, {"hashes": [HASH]}) for action in actions),
        ("setLocation", {"hashes": [HASH], "location": ["/new"]}),
        ("recheck", {"hashes": [HASH]}),
        ("addTags", {"hashes": [HASH], "tags": ["anime"]}),
    ]
    assert logins == [{"username": ["user"], "password": ["pass"]}]


@pytest.mark.parametrize("password", [None, "unused"])
def test_qbittorrent_without_username(password):
    def handler(request):
        assert request.method == "GET"
        assert request.url.path == "/api/v2/app/version"
        return httpx.Response(200, text="v5.0.0")

    assert _client("qbittorrent", handler, password=password).test_connection() == "v5.0.0"


def test_qbittorrent_uses_default_username_when_auth_is_required():
    def handler(request):
        if request.url.path == "/api/v2/auth/login":
            assert parse_qs(request.content.decode()) == {"username": ["admin"], "password": ["pass"]}
            return httpx.Response(200, text="Ok.", headers={"Set-Cookie": "SID=abc; Path=/"})
        assert request.url.path == "/api/v2/app/version"
        if request.headers.get("Cookie") != "SID=abc":
            return httpx.Response(403)
        return httpx.Response(200, text="v5.0.0")

    assert _client("qbittorrent", handler, password="pass").test_connection() == "v5.0.0"


def test_qbittorrent_rejects_failed_login():
    def handler(request):
        assert request.url.path == "/api/v2/auth/login"
        return httpx.Response(200, text="Fails.")

    with pytest.raises(TorrentClientError, match="login failed"):
        _client("qbittorrent", handler, username="user", password="bad").test_connection()


def test_transmission():
    cases = [
        (0, 0.5, "paused"), (0, 1, "completed"), (1, 0.4, "queued"), (2, 1, "checking"),
        (3, 0, "queued"), (4, 0.5, "downloading"), (5, 1, "queued"),
        (6, 1, "seeding"), (7, 0, "unknown"),
    ]
    fields = [
        "hashString", "name", "downloadDir", "status", "percentDone", "labels",
        "totalSize", "files", "fileStats",
    ]
    rows = [
        {
            "hashString": HASH.upper(), "name": "Series", "downloadDir": "/media",
            "status": status, "percentDone": progress, "labels": ["existing"], "totalSize": 300,
            "files": [
                {"name": "Series/E01.mkv", "length": 200, "bytesCompleted": 100},
                {"name": "Series/E02.mkv", "length": 100},
                {"name": "Series/empty", "length": 0, "bytesCompleted": 0},
            ],
            "fileStats": [{"bytesCompleted": 100}, {"bytesCompleted": 25}, {"bytesCompleted": 0}],
        }
        for status, progress, _ in cases
    ]
    requests = []

    def handler(request):
        assert request.url.path == "/transmission/rpc"
        assert request.headers["Authorization"] == "Basic dXNlcjpwYXNz"
        rpc = json.loads(request.content)
        requests.append(rpc)
        if len(requests) == 1:
            assert "X-Transmission-Session-Id" not in request.headers
            return httpx.Response(409, headers={"X-Transmission-Session-Id": "session"})
        assert request.headers["X-Transmission-Session-Id"] == "session"
        method = rpc["method"]
        args = rpc["arguments"]
        result = {}
        if method == "session-get":
            result = {"version": "4.0.6"}
        elif method == "torrent-get":
            ids = args.get("ids")
            if args["fields"] == ["labels"]:
                assert ids == [HASH]
                result = {"torrents": [{"labels": ["existing"]}]}
            else:
                assert args["fields"] == fields
                result = {"torrents": {None: rows, HASH: rows[:1], OTHER_HASH: []}[
                    ids[0] if ids else None
                ]}
        return httpx.Response(200, json={"result": "success", "arguments": result})

    client = _client("transmission", handler, path="/transmission/rpc", username="user", password="pass")
    assert isinstance(client, TransmissionClient)
    assert client.test_connection() == "Transmission 4.0.6"
    assert requests[0] == requests[1]
    assert [torrent.state for torrent in client.list_torrents()] == [state for _, _, state in cases]
    torrent = client.get_torrent(HASH.upper())
    assert torrent.info_hash == HASH
    assert torrent.content_path == "/media/Series"
    assert torrent.tags == ["existing"]
    assert torrent.progress == 0.5
    assert torrent.total_size == 300
    assert client.get_torrent(OTHER_HASH) is None
    assert client.get_files(HASH) == [
        TorrentFileInfo("/media/Series/E01.mkv", 200, 0.5),
        TorrentFileInfo("/media/Series/E02.mkv", 100, 0.25),
        TorrentFileInfo("/media/Series/empty", 0, 1.0),
    ]
    assert client.get_files(OTHER_HASH) == []
    client.set_location(HASH.upper(), "/new")
    client.recheck(HASH)
    client.pause(HASH)
    client.resume(HASH)
    client.add_label(HASH, "anime")
    client.add_label(HASH, "existing")
    assert requests[-7:] == [
        {"method": "torrent-set-location", "arguments": {"ids": [HASH], "location": "/new", "move": True}},
        {"method": "torrent-verify", "arguments": {"ids": [HASH]}},
        {"method": "torrent-stop", "arguments": {"ids": [HASH]}},
        {"method": "torrent-start", "arguments": {"ids": [HASH]}},
        {"method": "torrent-get", "arguments": {"ids": [HASH], "fields": ["labels"]}},
        {"method": "torrent-set", "arguments": {"ids": [HASH], "labels": ["existing", "anime"]}},
        {"method": "torrent-get", "arguments": {"ids": [HASH], "fields": ["labels"]}},
    ]


def test_transmission_409_without_session_id():
    client = _client("transmission", lambda request: httpx.Response(409))
    with pytest.raises(TorrentClientError, match="did not return a session ID"):
        client.test_connection()


def test_deluge():
    cases = [
        ("Downloading", 50, "downloading"), ("Seeding", 100, "seeding"),
        ("Paused", 50, "paused"), ("Paused", 100, "completed"),
        ("Checking", 50, "checking"), ("Queued", 0, "queued"),
        ("Moving", 100, "moving"), ("Error", 50, "error"),
        ("Allocating", 50, "downloading"), ("future-state", 0, "unknown"),
    ]
    rows = {
        (HASH.upper() if i == 0 else f"{i:040x}"): {
            "name": "Series", "save_path": r"D:\Media", "state": state,
            "progress": progress, "total_size": 300, "label": "series",
            "files": [
                {"index": 1, "path": "Series/E02.mkv", "size": 200},
                {"index": 0, "path": "Series/E01.mkv", "size": 100},
            ],
            "file_progress": [0.75, 0.25],
        }
        for i, (state, progress, _) in enumerate(cases)
    }
    calls = []

    def handler(request):
        assert request.method == "POST" and request.url.path == "/deluge/json"
        rpc = json.loads(request.content)
        method, args = rpc["method"], rpc["params"]
        calls.append((method, args))
        assert rpc["id"] == len(calls)
        if method != "auth.login":
            assert request.headers["Cookie"] == "_session_id=session"
        if method == "core.get_torrents_status":
            assert args == [{}, [
                "name", "save_path", "state", "progress", "total_size",
                "files", "file_progress", "label",
            ]]
        results = {
            "auth.login": True,
            "web.connected": False,
            "web.get_hosts": [["first", "localhost", 58846], ["second", "elsewhere", 58846]],
            "web.connect": ["core.get_torrents_status"],
            "daemon.get_version": "2.2.0",
            "core.get_torrents_status": rows,
        }
        headers = {"Set-Cookie": "_session_id=session; Path=/"} if method == "auth.login" else {}
        error = {"message": "Label already exists", "code": 4} if method == "label.add" else None
        return httpx.Response(
            200, json={"id": rpc["id"], "result": results.get(method), "error": error},
            headers=headers,
        )

    client = _client("deluge", handler, path="/deluge/", password="pass")
    assert isinstance(client, DelugeClient)
    assert client.test_connection() == "Deluge 2.2.0"
    assert calls == [
        ("auth.login", ["pass"]), ("web.connected", []), ("web.get_hosts", []),
        ("web.connect", ["first"]), ("daemon.get_version", []),
    ]
    assert [torrent.state for torrent in client.list_torrents()] == [state for _, _, state in cases]
    torrent = client.get_torrent(HASH.upper())
    assert torrent.info_hash == HASH
    assert torrent.content_path == r"D:\Media\Series"
    assert torrent.category == "series"
    assert torrent.progress == 0.5
    assert torrent.total_size == 300
    assert client.get_torrent(OTHER_HASH) is None
    assert client.get_files(HASH) == [
        TorrentFileInfo(r"D:\Media\Series\E02.mkv", 200, 0.25),
        TorrentFileInfo(r"D:\Media\Series\E01.mkv", 100, 0.75),
    ]
    assert client.get_files(OTHER_HASH) == []
    client.set_location(HASH.upper(), "/new")
    client.recheck(HASH)
    client.pause(HASH)
    client.resume(HASH)
    client.add_label(HASH, "Anime")
    assert calls[-6:] == [
        ("core.move_storage", [[HASH], "/new"]),
        ("core.force_recheck", [[HASH]]),
        ("core.pause_torrent", [[HASH]]),
        ("core.resume_torrent", [[HASH]]),
        ("label.add", ["anime"]),
        ("label.set_torrent", [HASH, "anime"]),
    ]


@pytest.mark.parametrize("missing_method", ["label.add", "label.set_torrent"])
def test_deluge_label_plugin_disabled(missing_method):
    def handler(request):
        rpc = json.loads(request.content)
        method = rpc["method"]
        assert method in {"auth.login", "web.connected", "label.add", "label.set_torrent"}
        error = {"message": "Unknown method", "code": 2} if method == missing_method else None
        return httpx.Response(200, json={"id": rpc["id"], "result": not error, "error": error})

    with pytest.raises(TorrentClientError, match="Label plugin must be enabled"):
        _client("deluge", handler).add_label(HASH, "anime")


def test_deluge_rejects_failed_login():
    def handler(request):
        rpc = json.loads(request.content)
        assert rpc["method"] == "auth.login"
        return httpx.Response(200, json={"id": rpc["id"], "result": False, "error": None})

    with pytest.raises(TorrentClientError, match="login failed"):
        _client("deluge", handler, password="bad").list_torrents()


def test_rtorrent():
    cases = [
        (1, 1, 1, 0, "seeding"), (0, 1, 1, 0, "downloading"),
        (1, 0, 0, 0, "completed"), (0, 0, 0, 0, "paused"),
        (0, 1, 0, 0, "paused"), (1, 1, 0, 3, "checking"),
    ]
    rows = [
        [
            HASH.upper() if i == 0 else f"{i:040x}", "Series", "/media/renamed/",
            "/media/renamed" if i != 2 else "", complete, started, active,
            300 if complete else 150, 300, "series", hashing,
        ]
        for i, (complete, started, active, hashing, _) in enumerate(cases)
    ]
    file_hash = "ef" * 20
    rows.append([file_hash.upper(), "episode.mkv", "/media", "", 0, 0, 0, 0, 120, "", 0])
    calls = []

    def handler(request):
        assert request.url.path == "/RPC2"
        assert request.headers["Content-Type"] == "text/xml"
        args, method = xmlrpc.loads(request.content)
        calls.append((method, args))
        if method == "d.multicall2":
            assert args == (
                "", "main", "d.hash=", "d.name=", "d.directory=", "d.base_path=", "d.complete=",
                "d.state=", "d.is_active=", "d.bytes_done=", "d.size_bytes=", "d.custom1=", "d.hashing=",
            )
            result = rows
        elif method == "f.multicall":
            assert args[1:] == ("", "f.path=", "f.size_bytes=", "f.completed_chunks=", "f.size_chunks=")
            result = {
                HASH.upper(): [["E01.mkv", 200, 1, 2], ["extras/E02.mkv", 100, 2, 2]],
                file_hash.upper(): [["episode.mkv", 120, 0, 2]],
            }[args[0]]
        elif method == "d.is_multi_file":
            result = int(args[0] != file_hash.upper())
        elif method == "system.client_version":
            assert args == ()
            result = "0.9.8"
        else:
            result = 0
        return httpx.Response(200, content=xmlrpc.dumps((result,), methodresponse=True))

    client = _client("rtorrent", handler, path="/RPC2")
    assert isinstance(client, RTorrentClient)
    assert client.test_connection() == "rTorrent 0.9.8"
    torrents = client.list_torrents()
    assert [torrent.state for torrent in torrents[:-1]] == [state for *_, state in cases]
    assert torrents[1].progress == 0.5
    assert torrents[2].content_path == "/media/renamed/"
    assert torrents[-1].content_path == "/media/episode.mkv"
    torrent = client.get_torrent(HASH.upper())
    assert torrent.info_hash == HASH
    assert torrent.save_path == "/media/renamed/"
    assert torrent.content_path == "/media/renamed"
    assert torrent.category == "series"
    assert torrent.total_size == 300
    assert client.get_torrent(OTHER_HASH) is None
    assert client.get_files(HASH) == [
        TorrentFileInfo("/media/renamed/E01.mkv", 200, 0.5),
        TorrentFileInfo("/media/renamed/extras/E02.mkv", 100, 1.0),
    ]
    assert client.get_files(file_hash) == [TorrentFileInfo("/media/episode.mkv", 120, 0.0)]
    assert client.get_files(OTHER_HASH) == []
    client.recheck(HASH)
    client.pause(HASH)
    client.resume(HASH)
    client.add_label(HASH, "anime")
    before = calls.copy()
    with pytest.raises(TorrentClientError, match="rTorrent cannot move data; relocation unsupported"):
        client.set_location(HASH, "/new")
    assert calls == before
    assert calls[-4:] == [
        ("d.check_hash", (HASH.upper(),)), ("d.stop", (HASH.upper(),)),
        ("d.start", (HASH.upper(),)), ("d.custom1.set", (HASH.upper(), "anime")),
    ]


def test_rtorrent_xmlrpc_fault():
    fault = xmlrpc.Fault(-1, "RPC unavailable")
    client = _client("rtorrent", lambda request: httpx.Response(200, content=xmlrpc.dumps(fault)))
    with pytest.raises(TorrentClientError, match="RPC unavailable"):
        client.list_torrents()
