"""XDCC: pack search engines + a small IRC/DCC client.

Search providers return :class:`XdccPack` rows that carry their own IRC
network and channel, so packs from different indexes/networks can be fetched.

Downloader safety:
* The bot-supplied filename is sanitized and confined to the download dir;
  data goes to a temp file and is placed with no-overwrite semantics.
* DCC connections are only made to public (global) IP addresses.
* The transfer must match the announced size; free space is checked first.
* Only active DCC (bot listens) is supported; passive/reverse DCC is refused.
"""

from __future__ import annotations

import ipaddress
import os
import random
import re
import shutil
import socket
import ssl
import struct
import time
import uuid
from dataclasses import dataclass, field
from typing import Callable, Protocol

import httpx

from ..fsops import TMP_PREFIX, place_noreplace, safe_join
from ..organize.templates import sanitize_component

UA = {"User-Agent": "AnimeHound/0.1 (personal library manager)", "Accept": "application/json"}


@dataclass
class XdccPack:
    source: str             # search engine name
    bot: str
    pack: int
    name: str
    size: int | None        # bytes (approximate)
    size_text: str
    network: str            # irc host
    port: int = 6697
    tls: bool = True
    channels: list[str] = field(default_factory=list)
    episode: float | None = None
    updated: str | None = None


class XdccSearch(Protocol):
    name: str

    def search(self, query: str, http: httpx.Client) -> list[XdccPack]: ...


def _size_text(t: str | None) -> int | None:
    m = re.match(r"([\d.]+)\s*([KMGT]?)i?B?", (t or "").strip(), re.I)
    if not m:
        return None
    return int(float(m.group(1)) * {"": 1, "K": 1024, "M": 1024 ** 2, "G": 1024 ** 3, "T": 1024 ** 4}[m.group(2).upper()])


class Nibl:
    """nibl.co.uk (Rizon #nibl). Uses the JSON endpoint behind its own search page;
    the old api.nibl.co.uk host no longer exists."""
    name = "nibl"
    base = "https://nibl.co.uk"

    def search(self, query: str, http: httpx.Client) -> list[XdccPack]:
        r = http.get(f"{self.base}/api/search/page", params={"query": query, "fuzzy": "0"}, headers=UA)
        r.raise_for_status()
        out = []
        for p in (r.json() or {}).get("data", []):
            try:
                out.append(XdccPack(
                    source=self.name, bot=str(p["bot_name"]), pack=int(p["number"]), name=str(p["name"]),
                    size=int(p.get("sizekbits") or 0) or _size_text(p.get("size")), size_text=str(p.get("size") or ""),
                    network="irc.rizon.net", port=6697, tls=True, channels=["#nibl"],
                    episode=p.get("episode_number") if (p.get("episode_number") or -1) >= 0 else None,
                    updated=p.get("last_modified")))
            except (KeyError, TypeError, ValueError):
                continue
        return out


SEARCHERS: dict[str, XdccSearch] = {"nibl": Nibl()}


def register(searcher: XdccSearch) -> None:
    SEARCHERS[searcher.name] = searcher


def search(query: str, engines: list[str] | None = None, http: httpx.Client | None = None,
           timeout: float = 20, *, all_pages: bool = False) -> tuple[list[XdccPack], dict[str, str]]:
    """Search all (or selected) engines. Returns (packs, errors-by-engine)."""
    client = http or httpx.Client(timeout=timeout, follow_redirects=True)
    packs, errors = [], {}
    try:
        for name in engines or list(SEARCHERS):
            eng = SEARCHERS.get(name)
            if eng is None:
                continue
            try:
                more = {"all_pages": True} if all_pages and getattr(eng, "paged", False) else {}
                packs.extend(eng.search(query, client, **more))
            except Exception as e:  # one engine failing must not hide the others
                errors[name] = f"{type(e).__name__}: {e}"
    finally:
        if http is None:
            client.close()
    # the same pack is often listed by several indexes: keep one (first engine wins)
    seen, unique = set(), []
    for p in packs:
        key = (p.network.lower(), p.bot.lower(), p.pack)
        if key not in seen:
            seen.add(key)
            unique.append(p)
    return unique, errors


# ---------------------------------------------------------------------------
# IRC + DCC
# ---------------------------------------------------------------------------

DCC_SEND = re.compile(r'DCC SEND (?:"([^"]+)"|(\S+)) (\S+) (\d+) (\d+)(?: (\d+))?', re.I)


class XdccError(Exception):
    pass


def _parse_ip(s: str) -> str:
    if s.isdigit():
        return str(ipaddress.IPv4Address(int(s)))
    return str(ipaddress.ip_address(s))


@dataclass
class DccOffer:
    filename: str
    host: str
    port: int
    size: int
    token: str | None


def parse_dcc_send(text: str) -> DccOffer | None:
    m = DCC_SEND.search(text)
    if not m:
        return None
    return DccOffer(m.group(1) or m.group(2), _parse_ip(m.group(3)), int(m.group(4)), int(m.group(5)), m.group(6))


Progress = Callable[[str, int, int | None, str], None]  # status, received, total, message


class XdccDownload:
    def __init__(self, pack: XdccPack, dest_dir: str, *, nick: str | None = None,
                 progress: Progress | None = None, cancel: Callable[[], bool] | None = None,
                 offer_timeout: float = 600, idle_timeout: float = 120, allow_private: bool = False,
                 connect=None, allow_private_irc: bool | None = None):
        self.pack, self.dest_dir = pack, os.path.abspath(dest_dir)
        self.nick = nick or f"ah{random.randrange(16 ** 6):06x}"
        self.progress = progress or (lambda *a: None)
        self.cancel = cancel or (lambda: False)
        self.offer_timeout, self.idle_timeout = offer_timeout, idle_timeout
        self.allow_private = allow_private          # tests only
        self.allow_private_irc = allow_private if allow_private_irc is None else allow_private_irc
        self._connect = connect or self._default_connect

    # -- IRC -------------------------------------------------------------
    def _default_connect(self, host: str, port: int, tls: bool) -> socket.socket:
        s = socket.create_connection((host, port), timeout=30)
        if tls:
            s = ssl.create_default_context().wrap_socket(s, server_hostname=host)
        return s

    def _send(self, line: str) -> None:
        self.sock.sendall((line + "\r\n").encode("utf-8", "replace"))

    def _lines(self):
        buf = b""
        self.sock.settimeout(5)
        while True:
            if self.cancel():
                raise XdccError("cancelled")
            try:
                chunk = self.sock.recv(4096)
            except (socket.timeout, TimeoutError):
                yield None
                continue
            if not chunk:
                raise XdccError("IRC server closed the connection")
            buf += chunk
            while b"\r\n" in buf or b"\n" in buf:
                line, _, buf = buf.partition(b"\n")
                yield line.rstrip(b"\r").decode("utf-8", "replace")

    def _validate(self) -> None:
        """Search results come from third-party sites: never let them inject IRC
        commands (CR/LF), pick odd ports, or point us at a private address."""
        p = self.pack
        bad = re.compile(r"[\x00-\x20\x7f,:]")
        if not p.bot or bad.search(p.bot) or not 0 < int(p.pack) < 10 ** 10:
            raise XdccError(f"refusing pack with an invalid bot name/number: {p.bot!r} #{p.pack}")
        if any(not ch.startswith(("#", "&")) or bad.search(ch[1:]) or len(ch) > 64 for ch in p.channels):
            raise XdccError(f"refusing invalid channel name(s): {p.channels!r}")
        if not re.fullmatch(r"[A-Za-z0-9.-]{1,253}", p.network or "") or not 1 <= int(p.port) <= 65535:
            raise XdccError(f"refusing invalid IRC server {p.network!r}:{p.port}")
        if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_\-\[\]\\^{}|`]{0,29}", self.nick):
            raise XdccError("invalid IRC nick")
        if not self.allow_private_irc:
            try:
                addrs = {a[4][0] for a in socket.getaddrinfo(p.network, p.port, type=socket.SOCK_STREAM)}
            except OSError as e:
                raise XdccError(f"cannot resolve {p.network}: {e}") from e
            if not addrs or any(not ipaddress.ip_address(a.split("%")[0]).is_global for a in addrs):
                raise XdccError(f"refusing IRC server {p.network}: not a public address")

    def run(self) -> str:
        p = self.pack
        self._validate()
        self.progress("connecting", 0, p.size, f"connecting to {p.network}")
        self.sock = self._connect(p.network, p.port, p.tls)
        try:
            self._send(f"NICK {self.nick}")
            self._send(f"USER {self.nick} 0 * :AnimeHound")
            requested = False
            registered_at = None
            joined = set()
            deadline = time.monotonic() + self.offer_timeout
            for line in self._lines():
                now = time.monotonic()
                if now > deadline:
                    raise XdccError("no DCC offer from the bot in time (bot offline or queue too long)")
                if line is None:
                    if registered_at and not requested and (now - registered_at > 8 or
                                                            joined >= set(map(str.lower, p.channels))):
                        self._request()
                        requested = True
                    continue
                if line.startswith("PING"):
                    self._send("PONG" + line[4:])
                    continue
                parts = line.split(" ")
                if len(parts) < 2:
                    continue
                cmd = parts[1]
                if cmd == "001":
                    registered_at = now
                    for ch in p.channels:
                        self._send(f"JOIN {ch}")
                elif cmd == "433":
                    self.nick += "_"
                    self._send(f"NICK {self.nick}")
                elif cmd in ("366", "JOIN") and registered_at:
                    m = re.search(r"(#\S+)", " ".join(parts[2:]))
                    if m:
                        joined.add(m.group(1).lstrip(":").lower())
                    if not requested and joined >= set(map(str.lower, p.channels)):
                        self._request()
                        requested = True
                elif cmd in ("PRIVMSG", "NOTICE") and line.startswith(":"):
                    sender = parts[0][1:].split("!")[0]
                    text = line.split(" :", 1)[1] if " :" in line else ""
                    if sender.lower() != p.bot.lower():
                        continue
                    if "\x01DCC" in text:
                        offer = parse_dcc_send(text.strip("\x01"))
                        if not offer:
                            raise XdccError(f"unsupported DCC message: {text[:80]!r}")
                        return self._receive(offer)
                    clean = re.sub(r"[\x00-\x1f]", "", text)[:200]
                    if re.search(r"invalid pack|no such pack|denied|not allowed|closed|you can only", clean, re.I):
                        raise XdccError(f"bot refused: {clean}")
                    self.progress("queued", 0, p.size, f"{sender}: {clean}")
                elif cmd in ("471", "473", "474", "475", "477"):
                    self.progress("connecting", 0, p.size, " ".join(parts[3:])[:120].lstrip(":"))
            raise XdccError("connection ended")
        finally:
            try:
                self._send("QUIT :bye")
            except OSError:
                pass
            self.sock.close()

    def _request(self) -> None:
        self.progress("requested", 0, self.pack.size, f"asking {self.pack.bot} for pack #{self.pack.pack}")
        self._send(f"PRIVMSG {self.pack.bot} :XDCC SEND #{self.pack.pack}")

    # -- DCC -------------------------------------------------------------
    def _receive(self, offer: DccOffer) -> str:
        if offer.port == 0:
            raise XdccError("bot offered passive (reverse) DCC, which is not supported")
        ip = ipaddress.ip_address(offer.host)
        if not ip.is_global and not self.allow_private:
            raise XdccError(f"refusing DCC connection to non-public address {offer.host}")
        name = sanitize_component(os.path.basename(offer.filename.replace("\\", "/")) or self.pack.name)
        os.makedirs(self.dest_dir, exist_ok=True)
        dest = safe_join(self.dest_dir, name)
        if os.path.lexists(dest):
            raise XdccError(f"{name} already exists in {self.dest_dir} (never overwritten)")
        free = shutil.disk_usage(self.dest_dir).free
        if offer.size > free - 256 * 1024 * 1024:
            raise XdccError(f"not enough free space for {offer.size} bytes")
        tmp = os.path.join(self.dest_dir, f"{TMP_PREFIX}{uuid.uuid4().hex}")
        self.progress("downloading", 0, offer.size, name)
        conn = socket.create_connection((offer.host, offer.port), timeout=30)
        conn.settimeout(self.idle_timeout)
        received = 0
        last = 0.0
        try:
            with open(tmp, "xb") as fh:
                while received < offer.size:
                    if self.cancel():
                        raise XdccError("cancelled")
                    chunk = conn.recv(min(1 << 20, offer.size - received))
                    if not chunk:
                        break
                    fh.write(chunk)
                    received += len(chunk)
                    conn.sendall(struct.pack("!I", received & 0xFFFFFFFF))
                    if time.monotonic() - last > 1:
                        last = time.monotonic()
                        self.progress("downloading", received, offer.size, name)
                fh.flush()
                os.fsync(fh.fileno())
            if received != offer.size:
                raise XdccError(f"transfer ended early ({received} of {offer.size} bytes)")
            place_noreplace(tmp, dest)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise
        finally:
            conn.close()
        self.progress("done", received, offer.size, dest)
        return dest
from . import xdcc_engines as _engines  # noqa: E402,F401
