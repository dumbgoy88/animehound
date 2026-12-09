import re

import httpx
import pytest

from animehound.downloads.xdcc import SEARCHERS, search


# Trimmed first-page responses from the public search endpoints.
ROCKS = {"page": 1, "maxpages": 10, "results": [{
    "servername": "rizon", "serverhost": "irc.rizon.net", "serverport": 6667,
    "channels": [{"channelname": "#nibl", "bots": [{"botname": "CHK|OP-Dump", "files": [{
        "packnumber": 898, "file": {"filename": "[HorribleSubs] One Piece - 907 [720p].mkv",
                                    "filesize": "703M"},
    }]}]}],
}]}
SKULL = {"error": False, "pages": 1, "data": [{
    "network": "irc.abandoned-irc.net", "channel": "#zombie-warez", "bot": "Zombie-Blood",
    "packnum": 1136, "fname": "ubuntu-26.04.1-desktop-amd64.iso", "fsize": "6.0G",
    "date": "2026-12-09 01:09:47",
}]}
EU_ROW = """<tr><td>Abandoned-IRC</td><td>#zombie-warez<br/>
<a href="irc://irc.abandoned-irc.net/zombie-warez"><img src="connect.png"></a>
<a href="#" data-s="irc.abandoned-irc.net" data-c="#zombie-warez"
 data-p="Zombie-Blood xdcc send #1136"><img src="info.png"></a></td>
<td>Zombie-Blood</td><td>#1136</td><td>3x</td><td>6.0G</td>
<td><span class="hit">ubuntu</span>-26.04.1-desktop-amd64.iso</td></tr>"""
ANUBIS = """<html><head><title>Oh noes!</title>
<script id="anubis_challenge" type="application/json">null</script></head>
<body><p>Access Denied</p></body></html>"""


@pytest.mark.parametrize(
    "engine, url, params, response, expected",
    [
        ("xdcc.rocks", "https://xdcc.rocks/search/", {"searchword": "one piece", "page": "1"},
         {"json": ROCKS}, ("irc.rizon.net", "#nibl", "CHK|OP-Dump", 898,
                           "[HorribleSubs] One Piece - 907 [720p].mkv", 703 * 1024**2, 907, None)),
        ("skullxdcc", "https://skullxdcc.com/ws.php", {"sterm": "one piece"},
         {"json": SKULL}, ("irc.abandoned-irc.net", "#zombie-warez", "Zombie-Blood", 1136,
                           "ubuntu-26.04.1-desktop-amd64.iso", 6 * 1024**3, None, "2026-12-09 01:09:47")),
        ("xdcc.eu", "https://www.xdcc.eu/search.php", {"searchkey": "one piece"},
         {"text": f'<table id="table"><tbody>{EU_ROW}</tbody></table>'},
         ("irc.abandoned-irc.net", "#zombie-warez", "Zombie-Blood", 1136,
          "ubuntu-26.04.1-desktop-amd64.iso", 6 * 1024**3, None, None)),
    ],
)
def test_public_search(engine, url, params, response, expected):
    requests = []

    def handler(request):
        requests.append(request)
        assert request.url == httpx.URL(url, params=params)
        assert request.headers["User-Agent"] == "AnimeHound/0.1 (personal library manager)"
        assert request.extensions["timeout"]["read"] == 7
        return httpx.Response(200, **response)

    with httpx.Client(transport=httpx.MockTransport(handler), timeout=7) as client:
        packs, errors = search("one piece", [engine], http=client)

    assert not errors
    assert len(requests) == 1
    pack, = packs
    assert pack.source == engine
    assert (pack.network, *pack.channels, pack.bot, pack.pack, pack.name,
            pack.size, pack.episode, pack.updated) == expected
    assert (pack.port, pack.tls) == (6697, True)


@pytest.mark.parametrize("size_text, size", [
    ("1.4G", int(1.4 * 1024**3)), ("700M", 700 * 1024**2),
    ("1.2 GB", int(1.2 * 1024**3)), ("not a size", None), ("1.2.3M", None),
])
def test_skull_network_mapping_size_and_malformed_rows(size_text, size):
    valid = {**SKULL["data"][0], "network": "iRcHiGhWaY", "channel": "anime",
             "fsize": size_text, "fname": "Series - 05v2 [1080p].mkv"}
    rows = [None, {**valid, "network": "unknown network"}, {**valid, "packnum": []},
            {**valid, "bot": "bot\r\nJOIN #x"}, valid]
    transport = httpx.MockTransport(lambda _: httpx.Response(200, json={"data": rows}))
    with httpx.Client(transport=transport) as client:
        pack, = SEARCHERS["skullxdcc"].search("series", client)

    assert (pack.network, pack.channels, pack.episode) == ("irc.irchighway.net", ["#anime"], 5)
    assert (pack.size_text, pack.size) == (size_text, size)


def test_eu_uses_command_and_network_name_when_cells_lack_details():
    row = """<tr><td>UnderNet</td><td>anime <a data-p="/msg pack-bot XDCC SEND #42"></a></td>
    <td></td><td></td><td>1x</td><td>700 MiB</td><td>Series - 01-12.mkv</td></tr>"""
    transport = httpx.MockTransport(lambda _: httpx.Response(
        200, text=f'<table id="table"><tr><td>bad row</td></tr>{row}</table>'))
    with httpx.Client(transport=transport) as client:
        pack, = SEARCHERS["xdcc.eu"].search("series", client)

    assert (pack.network, pack.port, pack.tls) == ("irc.undernet.org", 6667, False)
    assert (pack.channels, pack.bot, pack.pack, pack.episode) == (["#anime"], "pack-bot", 42, None)


@pytest.mark.parametrize("engine, status, body, headers", [
    ("xdcc.rocks", 503, "<html><title>Just a moment...</title></html>", {}),
    ("skullxdcc", 403, ANUBIS, {}),
    ("xdcc.eu", 200, "<html>Verify you are human</html>", {}),
    ("xdcc.eu", 403, "Please wait", {"cf-mitigated": "challenge"}),
])
def test_challenge_detection(engine, status, body, headers):
    transport = httpx.MockTransport(lambda _: httpx.Response(status, text=body, headers=headers))
    with httpx.Client(transport=transport) as client:
        with pytest.raises(RuntimeError, match=rf"^{re.escape(engine)} blocked automated access$"):
            SEARCHERS[engine].search("series", client)


def test_redirect_does_not_issue_a_second_request():
    requests = []

    def handler(request):
        requests.append(request)
        return httpx.Response(302, headers={"Location": "/another-page"})

    with httpx.Client(transport=httpx.MockTransport(handler), follow_redirects=True) as client:
        with pytest.raises(httpx.HTTPStatusError):
            SEARCHERS["xdcc.eu"].search("series", client)

    assert len(requests) == 1


def test_default_search_continues_after_a_blocked_engine():
    def handler(request):
        if request.url.host == "nibl.co.uk":
            return httpx.Response(200, json={"data": [{"bot_name": "Gattsu", "number": 14670,
                                                      "name": "[SubsPlease] Frieren - 01 (1080p).mkv"}]})
        if request.url.host == "xdcc.rocks":
            return httpx.Response(200, json=ROCKS)
        if request.url.host == "skullxdcc.com":
            return httpx.Response(403, text=ANUBIS)
        assert request.url.host == "www.xdcc.eu"
        return httpx.Response(200, text=f'<table id="table">{EU_ROW}</table>')

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        packs, errors = search("anime", http=client)

    assert [pack.source for pack in packs] == ["nibl", "xdcc.rocks", "xdcc.eu"]
    assert errors == {"skullxdcc": "RuntimeError: skullxdcc blocked automated access"}
