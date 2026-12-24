"""User-initiated downloads: nyaa results handed to the torrent client, and XDCC.

Nothing here runs on its own: every download starts from an explicit user
action in the TUI, GUI or CLI.
"""

from __future__ import annotations

import json
import logging
import os
import threading
import time
from dataclasses import dataclass
from typing import Callable

from ..db import jdump
from . import nyaa, xdcc

log = logging.getLogger("animehound.downloads")
_cancel: dict[int, threading.Event] = {}


@dataclass
class SendResult:
    id: int
    status: str              # sent | waiting (client offline, sent later) | failed (client refused it)
    client: str | None
    message: str

    def describe(self, title: str) -> str:
        if self.status == "sent":
            return f"sent to {self.client}: {title}"
        if self.status == "waiting":
            return (f"torrent client not reachable: kept on the downloads list (ctrl+d) and sent when "
                    f"it's back: {title}")
        return f"{self.message}: {title} (still on the downloads list; retry there)"


def _short(e: Exception) -> str:
    return (str(e) or type(e).__name__).splitlines()[0][:160]


def _magnet(info_hash: str, title: str) -> str:
    return nyaa.NyaaResult(title, "", "", info_hash, 0, "", 0, 0, 0, False, False, None, "").magnet


class Downloads:
    def __init__(self, app):
        self.app = app

    @property
    def db(self):
        return self.app.db

    @property
    def cfg(self):
        return self.app.settings.downloads

    # -- paths ----------------------------------------------------------------
    def default_save_path(self) -> str | None:
        if self.cfg.save_path:
            return self.cfg.save_path
        for kind in ("incoming", "torrent"):
            r = self.db.scalar("SELECT path FROM library_roots WHERE kind=? AND enabled=1 ORDER BY id LIMIT 1", (kind,))
            if r:
                return r
        return None

    def xdcc_dir(self) -> str | None:
        return self.cfg.xdcc_dir or self.default_save_path()

    def _record(self, source: str, title: str, anime_id: int | None, detail: dict, status: str,
                total: int | None = None, path: str | None = None) -> int:
        now = time.time()
        return self.db.execute(
            "INSERT INTO downloads(source, title, anime_id, detail, status, total, path, owner_pid, created_at, updated_at)"
            " VALUES (?,?,?,?,?,?,?,?,?,?)",
            (source, title, anime_id, jdump(detail), status, total, path, os.getpid(), now, now)).lastrowid

    def list(self, limit: int = 100) -> list[dict]:
        return [dict(r) for r in self.db.query("SELECT * FROM downloads ORDER BY id DESC LIMIT ?", (limit,))]

    # -- nyaa ------------------------------------------------------------------
    def torrent_sites(self) -> list[tuple[str, str]]:
        """(site, category) pairs the torrent search queries."""
        sites = [("nyaa", self.cfg.nyaa_category)]
        if self.cfg.sukebei:
            sites.append(("sukebei", self.cfg.sukebei_category))
        return sites

    def nyaa_search_all(self, query: str) -> tuple[list[nyaa.NyaaResult], dict[str, str]]:
        """Search nyaa (and sukebei when enabled) in parallel. Returns the merged
        results, best-seeded first and de-duplicated by info hash, plus a
        {site: error} dict for any site that failed; never raises."""
        from concurrent.futures import ThreadPoolExecutor
        sites = self.torrent_sites()
        find = nyaa.search if self.app.settings.limits.first_page else nyaa.search_wide
        res: list[nyaa.NyaaResult] = []
        errors: dict[str, str] = {}
        with ThreadPoolExecutor(max_workers=len(sites)) as ex:
            futs = {site: ex.submit(find, query, category=cat, filter_=self.cfg.nyaa_filter, site=site)
                    for site, cat in sites}
            for site, f in futs.items():
                try:
                    res.extend(f.result())
                except Exception as e:  # noqa: BLE001 - reported per site
                    errors[site] = f"{type(e).__name__}: {e}"
        seen: set[str] = set()
        out = []
        for r in sorted(res, key=lambda r: (-r.seeders, -(r.published or 0))):
            if r.info_hash not in seen:
                seen.add(r.info_hash)
                out.append(r)
        return out, errors

    def nyaa_search(self, query: str) -> list[nyaa.NyaaResult]:
        """Merged torrent search; raises only when every site failed."""
        res, errors = self.nyaa_search_all(query)
        if errors and len(errors) == len(self.torrent_sites()):
            raise RuntimeError("; ".join(f"{k}: {v}" for k, v in errors.items()))
        for site, e in errors.items():
            log.warning("%s search failed: %s", site, e)
        return res

    def _client(self):
        """(client, config, local save path, client-side save path); raises when unreachable."""
        tm = self.app.torrents()
        clients = tm.configured()
        if not clients:
            raise ValueError("no torrent client configured (Settings → Torrent clients, or animehound torrents add-client)")
        cfg = next((c for c in clients if c.name == self.cfg.torrent_client), clients[0])
        save = self.default_save_path()
        from ..torrents.manager import unmap_path
        client_save = unmap_path(save, cfg.path_map) if save else None
        cl = tm.client(cfg)
        cl.test_connection()
        return cl, cfg, save, client_save

    def _add(self, cl, magnet: str, client_save: str | None) -> None:
        cl.add_torrent(magnet, save_path=client_save, category=self.cfg.category or None,
                       paused=self.cfg.start_paused, sequential=self.cfg.sequential)

    def send_to_client(self, result: nyaa.NyaaResult, anime_id: int | None = None) -> SendResult:
        """Hand a nyaa result to the torrent client. It always lands on the downloads
        list: 'sent', or 'waiting' when the client can't be reached (sent later by
        retry_waiting), or 'failed' when the client refused it."""
        detail = {"info_hash": result.info_hash, "view": result.view_url, "magnet": result.magnet}
        did = self.db.scalar(
            "SELECT id FROM downloads WHERE source='nyaa' AND status IN ('waiting','failed') "
            "AND json_extract(detail,'$.info_hash')=? ORDER BY id DESC LIMIT 1", (result.info_hash,))
        if did is None:
            did = self._record("nyaa", result.title, anime_id, detail, "waiting", total=result.size)
        return self._send_row(did, result.title, detail)

    def _send_row(self, did: int, title: str, detail: dict, *, client=None) -> SendResult:
        now = time.time()
        try:
            cl, cfg, save, client_save = client or self._client()
        except Exception as e:  # noqa: BLE001 - client offline: keep it on the list
            msg = f"waiting for the torrent client ({_short(e)})"
            self.db.execute("UPDATE downloads SET status='waiting', message=?, updated_at=? WHERE id=?",
                            (msg[:300], now, did))
            log.info("torrent client unavailable, kept on the downloads list: %s (%s)", title, _short(e))
            return SendResult(did, "waiting", None, msg)
        magnet = detail.get("magnet") or _magnet(detail.get("info_hash", ""), title)
        try:
            self._add(cl, magnet, client_save)
        except Exception as e:  # noqa: BLE001 - the client said no; shown on the list, retryable
            msg = f"{cfg.name} refused it: {_short(e)}"
            self.db.execute("UPDATE downloads SET status='failed', message=?, updated_at=? WHERE id=?",
                            (msg[:300], now, did))
            log.warning("torrent not added: %s (%s)", title, e)
            return SendResult(did, "failed", cfg.name, msg)
        detail = dict(detail, client=cfg.name, save_path=client_save)
        self.db.execute("UPDATE downloads SET status='sent', message=NULL, detail=?, path=?, updated_at=? WHERE id=?",
                        (jdump(detail), save, now, did))
        log.info("sent to %s: %s (%s) -> %s", cfg.name, title, detail.get("info_hash"), client_save)
        return SendResult(did, "sent", cfg.name, "")

    def waiting(self) -> list[dict]:
        return [dict(r) for r in self.db.query(
            "SELECT * FROM downloads WHERE source='nyaa' AND status='waiting' ORDER BY id")]

    def retry(self, ids: list[int] | None = None) -> list[SendResult]:
        """Send waiting torrents (or the given waiting/failed ones) to the client.
        Connects once; if the client is still offline they all stay waiting."""
        if ids is None:
            rows = self.waiting()
        else:
            q = ",".join("?" * len(ids))
            rows = [dict(r) for r in self.db.query(
                f"SELECT * FROM downloads WHERE source='nyaa' AND status IN ('waiting','failed') AND id IN ({q}) "
                "ORDER BY id", tuple(ids))]
        if not rows:
            return []
        try:
            client = self._client()
        except Exception as e:  # noqa: BLE001
            msg = f"waiting for the torrent client ({_short(e)})"
            for r in rows:
                self.db.execute("UPDATE downloads SET status='waiting', message=?, updated_at=? WHERE id=?",
                                (msg[:300], time.time(), r["id"]))
            return [SendResult(r["id"], "waiting", None, msg) for r in rows]
        return [self._send_row(r["id"], r["title"], json.loads(r["detail"] or "{}"), client=client) for r in rows]

    def remove(self, download_id: int) -> bool:
        """Take a waiting or failed torrent off the to-send list (nothing is deleted on disk)."""
        return self.db.execute(
            "UPDATE downloads SET status='cancelled', message='removed from the list', updated_at=? "
            "WHERE id=? AND source='nyaa' AND status IN ('waiting','failed')",
            (time.time(), download_id)).rowcount > 0

    # -- xdcc ------------------------------------------------------------------
    def xdcc_search(self, query: str) -> tuple[list[xdcc.XdccPack], dict[str, str]]:
        packs, errors = xdcc.search(query, all_pages=not self.app.settings.limits.first_page)
        return packs, errors

    def start_xdcc(self, pack: xdcc.XdccPack, anime_id: int | None = None,
                   on_update: Callable[[int, str, int, int | None, str], None] | None = None) -> int:
        dest = self.xdcc_dir()
        if not dest:
            raise ValueError("no download directory: set downloads.xdcc_dir or add a torrent/incoming root")
        did = self._record("xdcc", pack.name, anime_id, {"bot": pack.bot, "pack": pack.pack, "network": pack.network,
                                                         "channels": pack.channels, "engine": pack.source},
                           "connecting", total=pack.size)
        ev = threading.Event()
        _cancel[did] = ev
        paths = self.app.paths
        nick = self.cfg.irc_nick

        def worker():
            from ..core import App
            core = App(paths=paths)
            last = [0.0]

            def progress(status, received, total, message):
                now = time.time()
                if status == "downloading" and now - last[0] < 1.0 and received != total:
                    return
                last[0] = now
                core.db.execute("UPDATE downloads SET status=?, received=?, total=coalesce(?, total), message=?, "
                                "updated_at=? WHERE id=?", (status, received, total, message[:300], now, did))
                if on_update:
                    on_update(did, status, received, total, message)
            try:
                path = xdcc.XdccDownload(pack, dest, nick=nick, progress=progress, cancel=ev.is_set).run()
                core.db.execute("UPDATE downloads SET status='done', path=?, updated_at=? WHERE id=?",
                                (path, time.time(), did))
                log.info("xdcc done: %s -> %s", pack.name, path)
                if on_update:
                    on_update(did, "done", pack.size or 0, pack.size, path)
            except Exception as e:  # noqa: BLE001 - recorded for the user
                st = "cancelled" if ev.is_set() else "failed"
                core.db.execute("UPDATE downloads SET status=?, message=?, updated_at=? WHERE id=?",
                                (st, str(e)[:300], time.time(), did))
                log.warning("xdcc %s: %s (%s)", st, pack.name, e)
                if on_update:
                    on_update(did, st, 0, pack.size, str(e))
            finally:
                _cancel.pop(did, None)
                core.db.close()
        threading.Thread(target=worker, name=f"xdcc-{did}", daemon=True).start()
        log.info("xdcc requested: %s #%s from %s on %s", pack.name, pack.pack, pack.bot, pack.network)
        return did

    def cancel(self, download_id: int) -> bool:
        ev = _cancel.get(download_id)
        if ev:
            ev.set()
            return True
        return False

    def mark_stale(self) -> None:
        """Downloads owned by processes that no longer exist can't be running."""
        for r in self.db.query("SELECT id, owner_pid FROM downloads WHERE status IN "
                               "('connecting','requested','queued','downloading')"):
            if r["owner_pid"] and not os.path.exists(f"/proc/{r['owner_pid']}"):
                self.db.execute("UPDATE downloads SET status='failed', message='interrupted (app closed)' "
                                "WHERE id=?", (r["id"],))


def human_size(n) -> str:
    n = float(n or 0)
    for u in ("B", "KiB", "MiB", "GiB", "TiB"):
        if n < 1024:
            return f"{n:.0f} {u}" if u == "B" else f"{n:.1f} {u}"
        n /= 1024
    return f"{n:.1f} PiB"


__all__ = ["Downloads", "SendResult", "nyaa", "xdcc", "human_size", "json"]
