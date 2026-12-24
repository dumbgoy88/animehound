"""Public search adapters for xdcc.rocks, SkullXDCC and xdcc.eu."""

import re
from html.parser import HTMLParser

import httpx

from .xdcc import UA, XdccPack, _size_text, register


_NETWORKS = {
    "rizon": "irc.rizon.net",
    "abjects": "irc.abjects.net",
    "irchighway": "irc.irchighway.net",
    "scenep2p": "irc.scenep2p.net",
    "xertion": "irc.xertion.org",
    "criten": "irc.criten.net",
    "abandoned": "irc.abandoned-irc.net",
    "abandoned-irc": "irc.abandoned-irc.net",
    "coreirc": "irc.coreirc.net",
    "openjoke": "irc.openjoke.org",
    "terrachat": "irc.terrachat.cl",
    "undernet": "irc.undernet.org",
    "williamgattone": "irc.williamgattone.it",
}
_HOST = re.compile(r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z][a-z0-9-]{0,62}")
_IRC_LINK = re.compile(r"ircs?://([^/:]+)(?::[0-9]+)?/", re.I)
_COMMAND = re.compile(r"(?:/msg\s+)?(\S+)\s+xdcc\s+send\s+#?([0-9]+)", re.I)
_SIZE = re.compile(r"[0-9]{1,20}(?:\.[0-9]{1,10})?\s*(?:[KMGT](?:i?B)?|B)?", re.I)
_EPISODE = re.compile(r"\s-\s+([0-9]{1,4}(?:\.[0-9]{1,2})?)(?:v[0-9]+)?"
                      r"(?=\s|\[|\.[a-z]|$)(?!\s*-\s*[0-9])", re.I)
_CHALLENGE = re.compile(
    r"/cdn-cgi/challenge-platform/|\bcf-chl-|\bid=['\"]anubis_challenge|"
    r"<title>\s*(?:just a moment|attention required!\s*\|\s*cloudflare)|"
    r"(?:verify (?:that )?you are human|enable javascript and cookies to continue)",
    re.I,
)


def _text(value: object) -> str:
    return value.strip() if isinstance(value, str) else ""


def _host(network: object) -> str:
    name = _text(network).lower().removesuffix(".")
    return _NETWORKS.get(name, name if _HOST.fullmatch(name) else "")


def _pack(source: str, network: str, channel: object, bot: object, number: object,
          filename: object, size: object, updated: object = None) -> XdccPack | None:
    channel = _text(channel)
    if channel and not channel.startswith("#"):
        channel = f"#{channel}"
    bot = _text(bot)
    name = _text(filename)
    slot = str(number) if type(number) is int else _text(number).removeprefix("#")
    # LIMITS-RESULTS[malformed]: packs with an unknown network or a broken bot, channel or number
    if (not network or not name or not re.fullmatch(r"[0-9]{1,10}", slot) or int(slot) == 0
            or not re.fullmatch(r"[^:\s,\x00-\x1f\x7f]+", bot)
            or not re.fullmatch(r"#[^\s,\x00-\x1f\x7f]+", channel)):
        return None

    size_text = _text(size)
    episode = _EPISODE.search(name)
    tls = not (network == "undernet.org" or network.endswith(".undernet.org"))
    return XdccPack(
        source=source, bot=bot, pack=int(slot), name=name,
        size=_size_text(size_text) if _SIZE.fullmatch(size_text) else None, size_text=size_text,
        network=network, port=6697 if tls else 6667, tls=tls, channels=[channel],
        episode=float(episode[1]) if episode else None, updated=_text(updated) or None,
    )


def _get(http: httpx.Client, site: str, url: str, params: dict[str, str], *,
         accept: str = "application/json") -> httpx.Response:
    response = http.get(url, params=params, headers={**UA, "Accept": accept}, follow_redirects=False)
    # The Rocks API can serve JSON as text/plain, so check the body for HTML.
    if (response.headers.get("cf-mitigated") == "challenge"
            or (response.text.lstrip().startswith("<") and _CHALLENGE.search(response.text))):
        raise RuntimeError(f"{site} blocked automated access")
    response.raise_for_status()
    return response


def _objects(parent: object, key: str):
    values = parent.get(key) if isinstance(parent, dict) else None
    if isinstance(values, list):
        yield from (value for value in values if isinstance(value, dict))


class XdccRocks:
    name = "xdcc.rocks"
    paged = True

    def search(self, query: str, http: httpx.Client, all_pages: bool = False) -> list[XdccPack]:
        packs, page = [], 1
        while True:
            # LIMITS-RESULTS[first-page]: only the first page of xdcc.rocks
            data = _get(http, self.name, "https://xdcc.rocks/search/", {"searchword": query, "page": str(page)}).json()
            packs += self._read(data)
            last = data.get("maxpages") if isinstance(data, dict) else 0
            page += 1
            if not all_pages or type(last) is not int or page > min(last, 50):
                return packs

    def _read(self, data: object) -> list[XdccPack]:
        packs = []
        for server in _objects(data, "results"):
            host = _host(server.get("serverhost")) or _host(server.get("servername"))
            for channel in _objects(server, "channels"):
                for bot in _objects(channel, "bots"):
                    for entry in _objects(bot, "files"):
                        file = entry.get("file")
                        if not isinstance(file, dict):
                            continue
                        pack = _pack(self.name, host, channel.get("channelname"), bot.get("botname"),
                                     entry.get("packnumber"), file.get("filename"), file.get("filesize"))
                        if pack is not None:
                            packs.append(pack)
        return packs


class SkullXdcc:
    name = "skullxdcc"

    def search(self, query: str, http: httpx.Client) -> list[XdccPack]:
        response = _get(http, self.name, "https://skullxdcc.com/ws.php", {"sterm": query})
        data = response.json()
        if isinstance(data, dict) and data.get("error") is True:
            raise RuntimeError(f"{self.name}: {_text(data.get('msg')) or 'search failed'}")
        packs = []
        for row in _objects(data, "data"):
            pack = _pack(self.name, _host(row.get("network")), row.get("channel"), row.get("bot"),
                         row.get("packnum"), row.get("fname"), row.get("fsize"), row.get("date"))
            if pack is not None:
                packs.append(pack)
        return packs


class _EuTable(HTMLParser):
    def __init__(self):
        super().__init__()
        self.rows: list[tuple[list[str], dict[str, str]]] = []
        self.in_results = False
        self.cells: list[list[str]] | None = None
        self.cell: list[str] | None = None
        self.links: dict[str, str] = {}

    def handle_starttag(self, tag, attrs):
        if tag == "table" and dict(attrs).get("id") == "table":
            self.in_results = True
        elif self.in_results and tag == "tr":
            self.cells, self.cell, self.links = [], None, {}
        elif self.cells is not None and tag == "td":
            self.cell = []
            self.cells.append(self.cell)
        elif self.cell is not None and tag == "a":
            for key, value in attrs:
                if value and (key in {"data-s", "data-c", "data-p"}
                              or (key == "href" and _IRC_LINK.match(value))):
                    self.links[key] = value

    def handle_endtag(self, tag):
        if tag == "td":
            self.cell = None
        elif tag == "tr":
            if self.cells is not None and len(self.cells) == 7:
                self.rows.append((["".join(cell).strip() for cell in self.cells], self.links))
            self.cells, self.cell = None, None
        elif tag == "table":
            self.in_results = False
            self.cells, self.cell = None, None

    def handle_data(self, data):
        if self.cell is not None:
            self.cell.append(data)


class XdccEu:
    name = "xdcc.eu"

    def search(self, query: str, http: httpx.Client) -> list[XdccPack]:
        response = _get(http, self.name, "https://www.xdcc.eu/search.php", {"searchkey": query},
                        accept="text/html")
        table = _EuTable()
        table.feed(response.text)
        table.close()
        packs = []
        for (network, channel, bot, number, _, size, name), links in table.rows:
            irc_link = _IRC_LINK.match(links.get("href", ""))
            host = _host(links.get("data-s")) or (_host(irc_link[1]) if irc_link else "") or _host(network)
            command = _COMMAND.fullmatch(links.get("data-p", ""))
            if command:
                bot, number = bot or command[1], number or command[2]
            pack = _pack(self.name, host, links.get("data-c") or channel, bot, number, name, size)
            if pack is not None:
                packs.append(pack)
        return packs


register(XdccRocks())
register(SkullXdcc())
register(XdccEu())
