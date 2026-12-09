"""Torrent integration manager: snapshotting clients, ownership lookup and
client-coordinated relocation.

Ownership semantics used by the organizer:

* ``managed=True``  -- a configured client owns these files.
* ``managed=False`` -- every configured client was queried successfully and
  none references these paths, *and* the root is not a torrent root.
* ``managed=None``  -- unknown. Treated exactly like "managed": no direct
  moves or renames, only non-destructive organization.
"""

from __future__ import annotations

import logging
import os
import time
from dataclasses import dataclass, field
from typing import Callable

from ..config import Settings, TorrentClientConfig, load_secrets
from ..db import Database, jdump, jload
from .base import TorrentClient, TorrentClientError, TorrentInfo


def map_path(path: str, path_map: dict[str, str]) -> str:
    """Translate a client-side path to a local path (longest prefix wins)."""
    for prefix in sorted(path_map, key=len, reverse=True):
        p = prefix.rstrip("/")
        if path == p or path.startswith(p + "/"):
            return path_map[prefix].rstrip("/") + path[len(p):]
    return path


def unmap_path(path: str, path_map: dict[str, str]) -> str:
    inv = {v: k for k, v in path_map.items()}
    return map_path(path, inv)


@dataclass
class Ownership:
    managed: bool | None
    client: str | None = None
    info_hash: str | None = None
    name: str | None = None
    state: str | None = None
    progress: float | None = None
    complete: bool | None = None
    mixed: bool = False           # torrent contains files outside this release/anime set
    content_path: str | None = None
    notes: list[str] = field(default_factory=list)

    def as_dict(self) -> dict:
        return {k: v for k, v in self.__dict__.items() if v not in (None, [], False) or k == "managed"}


class TorrentManager:
    def __init__(self, db: Database, settings: Settings, secrets: dict | None = None,
                 client_factory: Callable[[TorrentClientConfig, str | None], TorrentClient] | None = None):
        self.db = db
        self.settings = settings
        self.secrets = secrets if secrets is not None else load_secrets()
        self._factory = client_factory
        self.last_sync_ok: dict[str, bool] = {}

    # -- clients ------------------------------------------------------------
    def client(self, cfg: TorrentClientConfig) -> TorrentClient:
        pw = (self.secrets.get("torrent_clients", {}).get(cfg.name, {}) or {}).get("password")
        if self._factory:
            return self._factory(cfg, pw)
        from . import make_client  # provided by adapters package
        return make_client(cfg, pw)

    def configured(self) -> list[TorrentClientConfig]:
        return [c for c in self.settings.torrent_clients if c.enabled]

    # -- snapshot ------------------------------------------------------------
    def sync(self, with_files: bool = True) -> dict[str, str]:
        """Read-only snapshot of all clients into the database."""
        report = {}
        for cfg in self.configured():
            try:
                cl = self.client(cfg)
                version = cl.test_connection()
                torrents = cl.list_torrents()
                if with_files:
                    for t in torrents:
                        if t.files is None:
                            try:
                                t.files = cl.get_files(t.info_hash)
                            except TorrentClientError:
                                t.files = None
                self._store(cfg, torrents)
                self.last_sync_ok[cfg.name] = True
                report[cfg.name] = f"ok ({version}, {len(torrents)} torrents)"
            except Exception as e:  # never let a client failure break scanning
                self.last_sync_ok[cfg.name] = False
                report[cfg.name] = f"error: {e}"
        logging.getLogger("animehound.torrents").info("torrent client sync: %s", report)
        self.db.kv_set("torrents.last_sync", {"at": time.time(), "ok": self.last_sync_ok})
        self.link_releases()
        return report

    def _store(self, cfg: TorrentClientConfig, torrents: list[TorrentInfo]) -> None:
        now = time.time()
        pm = cfg.path_map
        with self.db.tx():
            self.db.execute("DELETE FROM torrent_files WHERE client=?", (cfg.name,))
            self.db.execute("DELETE FROM torrents WHERE client=?", (cfg.name,))
            for t in torrents:
                self.db.execute(
                    "INSERT INTO torrents VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                    (cfg.name, t.info_hash.lower(), t.name, map_path(t.save_path, pm),
                     map_path(t.content_path, pm), t.state, t.progress, t.category, jdump(t.tags),
                     t.total_size, now))
                for f in t.files or []:
                    self.db.execute("INSERT OR REPLACE INTO torrent_files VALUES (?,?,?,?,?)",
                                    (cfg.name, t.info_hash.lower(), map_path(f.path, pm), f.size, f.progress))

    def link_releases(self) -> int:
        """Associate releases with torrents by content path / file membership."""
        n = 0
        rows = self.db.query("SELECT client, info_hash, content_path FROM torrents")
        by_path = {r["content_path"].rstrip("/"): r["info_hash"] for r in rows if r["content_path"]}
        with self.db.tx():
            for rel in self.db.query("SELECT id, path FROM releases"):
                h = by_path.get(rel["path"])
                if h is None:
                    r = self.db.one("SELECT tf.info_hash FROM files f JOIN torrent_files tf ON tf.path=f.path "
                                    "WHERE f.release_id=? LIMIT 1", (rel["id"],))
                    h = r[0] if r else None
                self.db.execute("UPDATE releases SET torrent_hash=? WHERE id=?", (h, rel["id"]))
                n += h is not None
        return n

    # -- ownership -----------------------------------------------------------
    def clients_all_ok(self) -> bool:
        cfgs = self.configured()
        if not cfgs:
            return False
        last = self.db.kv_get("torrents.last_sync") or {}
        ok = last.get("ok", {})
        fresh = time.time() - last.get("at", 0) < 6 * 3600
        return fresh and all(ok.get(c.name) for c in cfgs)

    def ownership_for_files(self, paths: list[str], root_kind: str) -> Ownership:
        if not paths:
            return Ownership(managed=None, notes=["no files"])
        q = ",".join("?" * len(paths))
        rows = self.db.query(
            f"SELECT tf.path, tf.progress AS fprog, t.* FROM torrent_files tf JOIN torrents t "
            f"ON t.client=tf.client AND t.info_hash=tf.info_hash WHERE tf.path IN ({q})", paths)
        if not rows:
            # maybe the torrent content path covers them (files not listed)
            for p in paths[:1]:
                parent = p
                while parent not in ("/", ""):
                    r = self.db.one("SELECT * FROM torrents WHERE content_path=?", (parent,))
                    if r:
                        rows = [dict(r) | {"path": p, "fprog": None}]
                        break
                    parent = os.path.dirname(parent)
        if rows:
            r = rows[0]
            hashes = {x["info_hash"] for x in rows}
            o = Ownership(managed=True, client=r["client"], info_hash=r["info_hash"], name=r["name"],
                          state=r["state"], progress=r["progress"], content_path=r["content_path"])
            fprogs = [x["fprog"] for x in rows if x["fprog"] is not None]
            o.complete = (min(fprogs) >= 0.9999) if fprogs else (r["progress"] or 0) >= 0.9999
            total = self.db.scalar("SELECT count(*) FROM torrent_files WHERE client=? AND info_hash=?",
                                   (r["client"], r["info_hash"]))
            o.mixed = bool(total and total > len(rows)) or len(hashes) > 1
            if len(hashes) > 1:
                o.notes.append("files belong to multiple torrents")
            return o
        if self.clients_all_ok() and root_kind not in ("torrent", "incoming"):
            return Ownership(managed=False)
        if self.clients_all_ok():
            return Ownership(managed=False, notes=["not found in any configured client"])
        why = "no torrent client configured" if not self.configured() else "torrent client unreachable"
        return Ownership(managed=None if root_kind in ("torrent", "incoming") else False,
                         notes=[why + "; treating torrent-root files as potentially seeding"]
                         if root_kind in ("torrent", "incoming") else [why])

    # -- relocation ------------------------------------------------------------
    def relocate(self, client_name: str, info_hash: str, new_save_dir_local: str, *,
                 log: Callable[[str], None] = print, timeout_s: float = 6 * 3600,
                 poll_s: float = 2.0) -> bool:
        """Client-coordinated relocation of an *entire* torrent.

        Steps: identify torrent & files -> validate destination -> preview is
        done by the caller -> ask the client to move -> monitor -> recheck ->
        verify -> restore previous running state -> update database.
        """
        cfg = next((c for c in self.configured() if c.name == client_name), None)
        if cfg is None:
            raise TorrentClientError(f"unknown client {client_name}")
        cl = self.client(cfg)
        cl.test_connection()
        t = cl.get_torrent(info_hash)
        if t is None:
            raise TorrentClientError("torrent not found in client")
        if not t.complete:
            raise TorrentClientError("refusing to relocate an incomplete torrent")
        files_before = cl.get_files(info_hash)
        if not os.path.isdir(new_save_dir_local):
            raise TorrentClientError(f"destination directory does not exist: {new_save_dir_local}")
        client_dest = unmap_path(new_save_dir_local, cfg.path_map)
        was_active = t.state not in ("paused", "completed")
        log(f"requesting relocation of '{t.name}' to {client_dest}")
        cl.set_location(info_hash, client_dest)
        deadline = time.time() + timeout_s
        while True:
            time.sleep(poll_s)
            cur = cl.get_torrent(info_hash)
            if cur is None:
                raise TorrentClientError("torrent disappeared during relocation")
            if cur.state == "error":
                raise TorrentClientError("client reported an error after relocation")
            if cur.state != "moving" and os.path.normpath(cur.save_path) == os.path.normpath(client_dest):
                break
            if time.time() > deadline:
                raise TorrentClientError("relocation timed out; check the client")
        log("relocation reported complete; requesting recheck")
        cl.recheck(info_hash)
        while True:
            time.sleep(poll_s)
            cur = cl.get_torrent(info_hash)
            if cur and cur.state != "checking":
                break
            if time.time() > deadline:
                raise TorrentClientError("recheck timed out")
        if cur.progress < 0.9999:
            raise TorrentClientError(f"recheck reports {cur.progress:.1%} complete after relocation!")
        files_after = cl.get_files(info_hash)
        missing = [f.path for f in files_after if not os.path.exists(map_path(f.path, cfg.path_map))]
        if missing:
            raise TorrentClientError(f"{len(missing)} files missing after relocation")
        if was_active and cur.state in ("paused", "completed"):
            cl.resume(info_hash)
        log(f"verified {len(files_after)} files (was {len(files_before)}); updating library")
        self.sync()
        return True
