"""nyaa RSS parsing, torrent-client hand-off and XDCC over a fake IRC bot."""

from __future__ import annotations

import json
import ipaddress
import os
import socket
import threading

import httpx
import pytest

from animehound.config import TorrentClientConfig
from animehound.downloads import nyaa, xdcc
from animehound.torrents.qbittorrent import QBittorrentClient

RSS = """<rss xmlns:atom="http://www.w3.org/2005/Atom" xmlns:nyaa="https://nyaa.si/xmlns/nyaa" version="2.0"><channel>
<item><title>[SubsPlease] Sousou no Frieren - 01 (1080p) [F02B9CEE].mkv</title>
<link>https://nyaa.si/download/1.torrent</link><guid isPermaLink="true">https://nyaa.si/view/1</guid>
<pubDate>Sat, 12 Sep 2026 15:45:00 -0000</pubDate><nyaa:seeders>37</nyaa:seeders><nyaa:leechers>4</nyaa:leechers>
<nyaa:downloads>1886</nyaa:downloads><nyaa:infoHash>ef3e7ad1b12bdd9fc341691d8866cd1fa8374a4b</nyaa:infoHash>
<nyaa:category>Anime - English-translated</nyaa:category><nyaa:size>1.4 GiB</nyaa:size>
<nyaa:trusted>Yes</nyaa:trusted><nyaa:remake>No</nyaa:remake></item>
<item><title>bad</title><nyaa:infoHash>nothex</nyaa:infoHash></item>
</channel></rss>"""


def test_nyaa_parse_and_magnet():
    res = nyaa.parse_rss(RSS)
    assert len(res) == 1
    r = res[0]
    assert r.seeders == 37 and r.trusted and r.size == int(1.4 * 1024 ** 3)
    assert r.magnet.startswith("magnet:?xt=urn:btih:ef3e7ad1b12bdd9fc341691d8866cd1fa8374a4b&dn=")
    with pytest.raises(ValueError):
        nyaa.parse_rss('<!DOCTYPE x [<!ENTITY a "b">]><rss/>')


def test_nyaa_search_sends_only_query():
    seen = []

    def handler(req: httpx.Request):
        seen.append(str(req.url))
        return httpx.Response(200, text=RSS)
    with httpx.Client(transport=httpx.MockTransport(handler)) as c:
        out = nyaa.search("Sousou no Frieren 1080p", http=c)
    assert out and "q=Sousou+no+Frieren+1080p" in seen[0] and "c=1_2" in seen[0]


def test_qbittorrent_add_torrent():
    calls = []

    def handler(req: httpx.Request):
        calls.append((req.url.path, req.content.decode()))
        return httpx.Response(200, text="Ok.")
    cfg = TorrentClientConfig(name="qb", kind="qbittorrent", url="http://qb.local")
    cl = QBittorrentClient(cfg, None, httpx.Client(transport=httpx.MockTransport(handler), base_url="http://qb.local"))
    cl.add_torrent("magnet:?xt=urn:btih:abc", save_path="/srv/torrents", category="anime")
    path, body = calls[-1]
    assert path.endswith("/api/v2/torrents/add") and "savepath=%2Fsrv%2Ftorrents" in body and "category=anime" in body
    assert "sequentialDownload" not in body
    cl.add_torrent("magnet:?xt=urn:btih:abc", sequential=True)
    body = calls[-1][1]
    assert "sequentialDownload=true" in body and "firstLastPiecePrio=true" in body


def test_parse_dcc_send_variants():
    o = xdcc.parse_dcc_send('DCC SEND "my file.mkv" 3232235777 5000 1234')
    assert o.filename == "my file.mkv" and o.host == "192.168.1.1" and o.size == 1234
    o = xdcc.parse_dcc_send("DCC SEND file.mkv 2001:db8::1 6000 99 7")
    assert o.host == "2001:db8::1" and o.token == "7"


class FakeBot:
    """Minimal IRC server + XDCC bot: on 'XDCC SEND #n' it offers a DCC transfer."""

    def __init__(self, payload: bytes, filename: str = "[Grp] Show - 01.mkv", passive: bool = False):
        self.payload, self.filename, self.passive = payload, filename, passive
        self.irc = socket.socket()
        self.irc.bind(("127.0.0.1", 0))
        self.irc.listen(1)
        self.dcc = socket.socket()
        self.dcc.bind(("127.0.0.1", 0))
        self.dcc.listen(1)
        self.port = self.irc.getsockname()[1]
        threading.Thread(target=self._serve, daemon=True).start()

    def _serve(self):
        c, _ = self.irc.accept()
        f = c.makefile("rwb")
        nick = "x"
        while True:
            line = f.readline().decode().strip()
            if not line:
                return
            if line.startswith("NICK"):
                nick = line.split()[1]
            elif line.startswith("USER"):
                f.write(f":srv 001 {nick} :welcome\r\n".encode()); f.flush()
            elif line.startswith("JOIN"):
                ch = line.split()[1]
                f.write(f":{nick}!u@h JOIN {ch}\r\n:srv 366 {nick} {ch} :End\r\n".encode()); f.flush()
            elif "XDCC SEND" in line:
                ip = int(ipaddress.IPv4Address("127.0.0.1"))
                port = 0 if self.passive else self.dcc.getsockname()[1]
                f.write(f":Bot!b@h NOTICE {nick} :Sending you pack\r\n".encode())
                f.write(f':Bot!b@h PRIVMSG {nick} :\x01DCC SEND "{self.filename}" {ip} {port} {len(self.payload)}\x01\r\n'.encode())
                f.flush()
                if not self.passive:
                    d, _ = self.dcc.accept()
                    d.sendall(self.payload)
                    try:
                        while d.recv(4):
                            pass
                    except OSError:
                        pass
                    d.close()
            elif line.startswith("QUIT"):
                return


def _pack(bot: FakeBot) -> xdcc.XdccPack:
    return xdcc.XdccPack(source="test", bot="Bot", pack=7, name="x", size=len(bot.payload), size_text="",
                         network="127.0.0.1", port=bot.port, tls=False, channels=["#nibl"])


def _connect(host, port, tls):
    return socket.create_connection((host, port), timeout=5)


def test_xdcc_download_end_to_end(tmp_path):
    payload = os.urandom(300_000)
    bot = FakeBot(payload, filename="../../etc/[Grp] Show - 01.mkv")
    events = []
    path = xdcc.XdccDownload(_pack(bot), str(tmp_path), progress=lambda *a: events.append(a[0]),
                             allow_private=True, connect=_connect, offer_timeout=20).run()
    assert os.path.dirname(path) == str(tmp_path)          # path traversal in bot filename neutralized
    assert open(path, "rb").read() == payload
    assert "requested" in events and "done" in events
    assert not [p for p in os.listdir(tmp_path) if p.startswith(".animehound-tmp-")]


def test_xdcc_refuses_private_dcc_and_overwrite(tmp_path):
    bot = FakeBot(b"abc")
    with pytest.raises(xdcc.XdccError, match="non-public"):
        xdcc.XdccDownload(_pack(bot), str(tmp_path), connect=_connect, offer_timeout=20, allow_private_irc=True).run()
    (tmp_path / "[Grp] Show - 01.mkv").write_bytes(b"precious")
    bot2 = FakeBot(b"abc")
    with pytest.raises(xdcc.XdccError, match="already exists"):
        xdcc.XdccDownload(_pack(bot2), str(tmp_path), allow_private=True, connect=_connect, offer_timeout=20).run()
    assert (tmp_path / "[Grp] Show - 01.mkv").read_bytes() == b"precious"


def test_xdcc_passive_refused(tmp_path):
    bot = FakeBot(b"abc", passive=True)
    with pytest.raises(xdcc.XdccError, match="passive"):
        xdcc.XdccDownload(_pack(bot), str(tmp_path), allow_private=True, connect=_connect, offer_timeout=20).run()


def test_nibl_search_parsing():
    data = {"data": [{"id": 1, "bot_id": 2, "number": 14670, "name": "[SubsPlease] Frieren - 01 (1080p).mkv",
                      "size": "1.5G", "sizekbits": 1610612736, "episode_number": 1, "bot_name": "Gattsu",
                      "last_modified": "2026-12-06T08:49:20Z"}]}

    def handler(req):
        assert req.url.path == "/api/search/page" and req.url.params["query"] == "frieren"
        return httpx.Response(200, json=data)
    with httpx.Client(transport=httpx.MockTransport(handler)) as c:
        packs, errors = xdcc.search("frieren", engines=["nibl"], http=c)
    assert not errors and packs[0].bot == "Gattsu" and packs[0].pack == 14670 and packs[0].network == "irc.rizon.net"


@pytest.mark.parametrize("login", [(200, "Ok."), (204, "")])
def test_qbittorrent_login_old_and_new_api(login):
    """qBittorrent >= 5.2 answers a successful login with an empty 204."""
    calls = []

    def handler(req: httpx.Request):
        calls.append(req.url.path)
        if req.url.path.endswith("/auth/login"):
            return httpx.Response(login[0], text=login[1])
        return httpx.Response(200 if login[0] == 200 else 204, text="Ok." if login[0] == 200 else "")
    cfg = TorrentClientConfig(name="qb", kind="qbittorrent", url="http://qb.local", username="admin")
    cl = QBittorrentClient(cfg, "pw", httpx.Client(transport=httpx.MockTransport(handler), base_url="http://qb.local"))
    cl.add_torrent("magnet:?xt=urn:btih:abc")
    assert calls[0].endswith("/auth/login") and calls[-1].endswith("/torrents/add")


def test_qbittorrent_bad_password():
    from animehound.torrents.base import TorrentClientError

    def handler(req):
        return httpx.Response(200, text="Fails.")
    cfg = TorrentClientConfig(name="qb", kind="qbittorrent", url="http://qb.local", username="admin")
    cl = QBittorrentClient(cfg, "pw", httpx.Client(transport=httpx.MockTransport(handler)))
    with pytest.raises(TorrentClientError, match="wrong username/password"):
        cl.add_torrent("magnet:?xt=urn:btih:abc")


@pytest.mark.parametrize("field,value", [("bot", "Bot\r\nQUIT"), ("channels", ["#nibl\r\nPRIVMSG x :y"]),
                                         ("network", "evil host"), ("port", 0)])
def test_xdcc_refuses_injection(tmp_path, field, value):
    pack = xdcc.XdccPack(source="t", bot="Bot", pack=1, name="x", size=1, size_text="", network="irc.example.net",
                         channels=["#c"])
    setattr(pack, field, value)
    with pytest.raises(xdcc.XdccError, match="refusing"):
        xdcc.XdccDownload(pack, str(tmp_path), allow_private=True, connect=_connect).run()


def test_xdcc_refuses_private_irc_server(tmp_path):
    pack = xdcc.XdccPack(source="t", bot="Bot", pack=1, name="x", size=1, size_text="", network="localhost",
                         channels=["#c"])
    with pytest.raises(xdcc.XdccError, match="not a public address"):
        xdcc.XdccDownload(pack, str(tmp_path), connect=_connect).run()


def test_external_links_are_https_and_escaped(db):
    from animehound.library import Library
    aid = db.scalar("SELECT id FROM anime LIMIT 1")
    db.execute("INSERT OR REPLACE INTO anime_ids(anime_id, provider, provider_id) VALUES (?, 'mal', '1/../x?y')", (aid,))
    for _, url in Library(db).external_links(aid):
        assert url.startswith("https://") and "/../" not in url


def test_sends_are_sequential_by_default(tmp_path, monkeypatch):
    monkeypatch.setenv("ANIMEHOUND_HOME", str(tmp_path / "home"))
    from animehound.core import App
    from animehound.downloads import Downloads
    from animehound.torrents.manager import TorrentManager

    sent = []

    class Fake:
        def test_connection(self):
            pass

        def add_torrent(self, url, **kw):
            sent.append(kw)
    app = App()
    app.settings.torrent_clients = [TorrentClientConfig(name="qb", kind="qbittorrent", url="http://qb.local")]
    monkeypatch.setattr(TorrentManager, "client", lambda self, cfg: Fake())
    r = nyaa.NyaaResult("Example", "", "", "a" * 40, 1, "1 B", 1, 0, 0, True, False, None, "1_2")
    Downloads(app).send_to_client(r)
    assert sent[-1]["sequential"] is True
    app.settings.downloads.sequential = False
    Downloads(app).send_to_client(r)
    assert sent[-1]["sequential"] is False


def test_torrents_picked_while_client_is_closed_wait_and_go_out_later(tmp_path, monkeypatch):
    monkeypatch.setenv("ANIMEHOUND_HOME", str(tmp_path / "home"))
    from animehound.core import App
    from animehound.downloads import Downloads
    from animehound.downloads.search import HaveIndex
    from animehound.torrents.manager import TorrentManager

    state = {"up": False, "refuse": set()}
    added = []

    class Fake:
        def test_connection(self):
            if not state["up"]:
                raise OSError("[Errno 111] Connection refused")

        def add_torrent(self, url, **kw):
            if any(h in url for h in state["refuse"]):
                raise RuntimeError("Fails.")
            added.append(url)
    app = App()
    app.settings.torrent_clients = [TorrentClientConfig(name="qb", kind="qbittorrent", url="http://qb.local")]
    monkeypatch.setattr(TorrentManager, "client", lambda self, cfg: Fake())
    d = Downloads(app)
    a = nyaa.NyaaResult("Show A", "", "", "a" * 40, 10, "10 B", 1, 0, 0, True, False, None, "1_2")
    b = nyaa.NyaaResult("Show B", "", "", "b" * 40, 20, "20 B", 1, 0, 0, True, False, None, "1_2")
    c = nyaa.NyaaResult("Show C", "", "", "c" * 40, 30, "30 B", 1, 0, 0, True, False, None, "1_2")

    # client closed: nothing is lost, each pick is on the list as waiting (picking twice doesn't duplicate)
    ra = d.send_to_client(a, None)
    assert ra.status == "waiting" and "Connection refused" in ra.message
    assert "kept on the downloads list" in ra.describe("Show A")
    d.send_to_client(b)
    d.send_to_client(a)
    d.send_to_client(c)
    assert [r["title"] for r in d.waiting()] == ["Show A", "Show B", "Show C"]
    assert added == []
    assert HaveIndex(app.db).nyaa(a)            # search marks it as already picked

    # still closed: retry keeps them waiting
    assert {r.status for r in d.retry()} == {"waiting"}

    # removing one takes it off the to-send list
    cid = next(r["id"] for r in d.waiting() if r["title"] == "Show C")
    assert d.remove(cid) and not d.remove(cid)
    assert not HaveIndex(app.db).nyaa(c)

    # client back: everything waiting goes out with its magnet; one refusal is kept as failed
    state["up"], state["refuse"] = True, {"b" * 40}
    res = {r.id: r for r in d.retry()}
    assert sorted(r.status for r in res.values()) == ["failed", "sent"]
    assert len(added) == 1 and "a" * 40 in added[0] and "dn=Show%20A" in added[0]
    assert d.waiting() == []
    rows = {r["title"]: r for r in d.list()}
    assert rows["Show A"]["status"] == "sent" and rows["Show A"]["message"] is None
    assert json.loads(rows["Show A"]["detail"])["client"] == "qb"
    assert rows["Show B"]["status"] == "failed" and "refused" in rows["Show B"]["message"]
    assert rows["Show C"]["status"] == "cancelled"

    # a failed one isn't retried automatically, only when picked again
    assert d.retry() == []
    state["refuse"] = set()
    assert [r.status for r in d.retry([rows["Show B"]["id"]])] == ["sent"]
    assert len(added) == 2

    # with the client up, a send is immediate
    e = nyaa.NyaaResult("Show E", "", "", "e" * 40, 1, "1 B", 1, 0, 0, True, False, None, "1_2")
    assert d.send_to_client(e).status == "sent" and len(added) == 3


SUKEBEI_RSS = """<rss xmlns:atom="http://www.w3.org/2005/Atom" xmlns:nyaa="https://sukebei.nyaa.si/xmlns/nyaa" version="2.0">
<channel><item><title>[Group] Show - 01</title>
<link>https://sukebei.nyaa.si/download/9.torrent</link><guid isPermaLink="true">https://sukebei.nyaa.si/view/9</guid>
<pubDate>Sat, 04 Jul 2026 10:48:18 -0000</pubDate><nyaa:seeders>50</nyaa:seeders><nyaa:leechers>1</nyaa:leechers>
<nyaa:downloads>2310</nyaa:downloads><nyaa:infoHash>004343cad51e1b1734aba5ccbda7d6de4976c35f</nyaa:infoHash>
<nyaa:category>Art - Anime</nyaa:category><nyaa:size>209.3 MiB</nyaa:size>
<nyaa:trusted>No</nyaa:trusted><nyaa:remake>No</nyaa:remake></item></channel></rss>"""


def test_sukebei_parse_uses_its_own_namespace():
    (r,) = nyaa.parse_rss(SUKEBEI_RSS, "sukebei")
    assert r.site == "sukebei" and r.seeders == 50 and r.size_text == "209.3 MiB"
    assert r.info_hash == "004343cad51e1b1734aba5ccbda7d6de4976c35f"


def test_torrent_search_merges_sites(monkeypatch):
    from types import SimpleNamespace

    from animehound.config import DownloadSettings, LimitSettings
    from animehound.downloads import Downloads

    calls = []

    def fake(query, *, category, filter_, site):
        calls.append((site, category))
        if site == "sukebei":
            return nyaa.parse_rss(SUKEBEI_RSS, "sukebei")
        return nyaa.parse_rss(RSS)

    monkeypatch.setattr(nyaa, "search", fake)
    d = Downloads(SimpleNamespace(settings=SimpleNamespace(downloads=DownloadSettings(), limits=LimitSettings())))
    res, errs = d.nyaa_search_all("x")
    assert sorted(calls) == [("nyaa", "1_2"), ("sukebei", "1_1")] and not errs
    assert [r.site for r in res] == ["sukebei", "nyaa"]          # best-seeded first

    def half(query, *, category, filter_, site):
        if site == "sukebei":
            raise OSError("down")
        return nyaa.parse_rss(RSS)
    monkeypatch.setattr(nyaa, "search", half)
    res, errs = d.nyaa_search_all("x")
    assert [r.site for r in res] == ["nyaa"] and "sukebei" in errs
    assert len(d.nyaa_search("x")) == 1                         # partial failure doesn't raise

    d.app.settings.downloads.sukebei = False
    calls.clear()
    monkeypatch.setattr(nyaa, "search", fake)
    d.nyaa_search_all("x")
    assert calls == [("nyaa", "1_2")]
