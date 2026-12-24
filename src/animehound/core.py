"""Application context shared by CLI, TUI and GUI."""

from __future__ import annotations

import logging
import logging.handlers
import os
from dataclasses import dataclass, field
from functools import cached_property

from .config import AppPaths, Settings, get_paths, load_secrets, load_settings, save_settings
from .db import Database, open_db


def setup_logging(paths: AppPaths, verbose: bool = False) -> None:
    paths.log_dir.mkdir(parents=True, exist_ok=True)
    root = logging.getLogger("animehound")
    if root.handlers:
        return
    h = logging.handlers.RotatingFileHandler(paths.log_dir / "animehound.log", maxBytes=5_000_000, backupCount=3)
    h.setFormatter(logging.Formatter("%(asctime)s %(levelname)-7s %(name)s [%(process)d] %(message)s",
                                     "%Y-%m-%d %H:%M:%S"))
    root.addHandler(h)
    root.setLevel(logging.DEBUG if verbose else logging.INFO)


@dataclass
class App:
    paths: AppPaths = field(default_factory=lambda: get_paths().ensure())
    _settings: Settings | None = None
    # crash recovery and one-off catalog fixes belong to app startup; background
    # workers of a running app pass recover=False
    recover: bool = True

    @cached_property
    def db(self) -> Database:
        db = open_db(self.paths)
        # Resolve any operations interrupted by a crash before doing anything else.
        from .fsops import recover_interrupted
        from .organize.planner import apply_lock
        msgs: list[str] = []
        if not self.recover:
            return db
        with apply_lock(db) as free:   # never "recover" the in-flight work of another process or thread
            if free:
                msgs = recover_interrupted(db)
                stale = db.execute("UPDATE plans SET status='partial' WHERE status='applying'").rowcount
                if stale:
                    msgs.append(f"{stale} plan(s) were interrupted while applying (marked partial; press ctrl+x "
                                "to resume)")
        if msgs:
            logging.getLogger("animehound.recovery").warning("; ".join(msgs))
            db.kv_set("recovery.last_messages", msgs)
        if (db.kv_get("catalog.dedupe_version") or 0) < 2 and db.scalar("SELECT count(*) FROM anime"):
            from .catalog.importer import compute_duplicates
            n = compute_duplicates(db)
            logging.getLogger("animehound.catalog").info("marked %d thin duplicate catalog entries", n)
        return db

    @property
    def settings(self) -> Settings:
        if self._settings is None:
            self._settings = load_settings(self.paths)
        return self._settings

    def save_settings(self) -> None:
        save_settings(self.settings, self.paths)

    def reload_settings(self) -> Settings:
        self._settings = load_settings(self.paths)
        return self._settings

    @property
    def secrets(self) -> dict:
        return load_secrets(self.paths)

    # convenience service accessors ---------------------------------------
    @cached_property
    def library(self):
        from .library import Library
        return Library(self.db, self.settings.limits)

    def scanner(self):
        from .scanner import Scanner
        return Scanner(self.db, self.settings)

    def torrents(self):
        from .torrents.manager import TorrentManager
        return TorrentManager(self.db, self.settings, self.secrets)

    def organizer(self):
        from .organize.planner import Organizer
        return Organizer(self.db, self.settings, self.torrents())

    def recommender(self):
        from .recommend.engine import Recommender
        return Recommender(self.db, self.settings.classification, limits=self.settings.limits)

    def catalog_ready(self) -> bool:
        return bool(self.db.scalar("SELECT count(*) FROM anime"))

    def ensure_catalog(self, progress=None) -> dict | None:
        """Download + import the offline catalog if it is missing."""
        if self.catalog_ready():
            return None
        return self.update_catalog(progress)

    def update_catalog(self, progress=None, source: str | None = None) -> dict:
        from .catalog.importer import download_offline_db, import_offline_db
        from pathlib import Path
        path = Path(source) if source else download_offline_db(self.paths.catalog_cache)
        stats = import_offline_db(self.db, path, progress=progress)
        if self.db.scalar("SELECT count(*) FROM releases"):
            self.scanner().reclassify()
        return stats


def env_display_available() -> bool:
    return bool(os.environ.get("WAYLAND_DISPLAY") or os.environ.get("DISPLAY"))
