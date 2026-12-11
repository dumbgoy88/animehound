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
from typing import Callable

from ..db import jdump
from . import nyaa, xdcc

log = logging.getLogger("animehound.downloads")
_cancel: dict[int, threading.Event] = {}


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
    def nyaa_search(self, query: str) -> list[nyaa.NyaaResult]:
        res = nyaa.search(query, category=self.cfg.nyaa_category, filter_=self.cfg.nyaa_filter)
        return sorted(res, key=lambda r: (-r.seeders, -(r.published or 0)))

    def send_to_client(self, result: nyaa.NyaaResult, anime_id: int | None = None) -> str:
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
        cl.add_torrent(result.magnet, save_path=client_save, category=self.cfg.category or None,
                       paused=self.cfg.start_paused, sequential=self.cfg.sequential)
        self._record("nyaa", result.title, anime_id, {"info_hash": result.info_hash, "view": result.view_url,
                                                     "client": cfg.name, "save_path": client_save}, "sent",
                     total=result.size, path=save)
        log.info("sent to %s: %s (%s) -> %s", cfg.name, result.title, result.info_hash, client_save)
        return cfg.name

    # -- xdcc ------------------------------------------------------------------
    def xdcc_search(self, query: str) -> tuple[list[xdcc.XdccPack], dict[str, str]]:
        packs, errors = xdcc.search(query)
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


__all__ = ["Downloads", "nyaa", "xdcc", "human_size", "json"]
