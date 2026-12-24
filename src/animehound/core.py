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
    # "manga" opens the manga catalog and reading list (its own database file, see animehound.manga)
    medium: str = "anime"

    @cached_property
    def db(self) -> Database:
        if self.medium == "manga":
            from .manga import db_file
            return Database(db_file(self.paths.ensure()))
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

    def other_medium(self) -> "App | None":
        """The anime side of manga mode and the other way round; None while there is no manga catalog."""
        from .manga import db_file
        if not db_file(self.paths).exists():
            return None
        return App(paths=self.paths, _settings=self._settings, recover=False,
                   medium="anime" if self.medium == "manga" else "manga")

    def recommender(self):
        from .recommend.engine import Recommender
        return Recommender(self.db, self.settings.classification, cross=self._cross_media(),
                           limits=self.settings.limits)

    def _cross_media(self):
        """What the other medium knows about this one. Never worth failing a recommendation run for."""
        other = self.other_medium()
        if other is None:
            return None
        try:
            from .manga import links
            if self.medium == "anime":
                return links.for_anime(self.db, other.db)
            # until there is a reading list, your anime taste is the best guess at your manga taste
            known = self.db.scalar("SELECT count(*) FROM user_anime WHERE rating IS NOT NULL OR episodes_watched>0")
            return links.for_manga(other.db, self.db, seed_scale=0.6 if (known or 0) < 10 else 0.0)
        except Exception:  # noqa: BLE001
            logging.getLogger("animehound.manga").exception("could not link manga and anime")
            return None
        finally:
            other.db.close()

    def catalog_ready(self) -> bool:
        return bool(self.db.scalar("SELECT count(*) FROM anime"))

    def ensure_catalog(self, progress=None) -> dict | None:
        """Download + import the offline catalog if it is missing."""
        if self.catalog_ready():
            return None
        return self.update_catalog(progress)

    def update_catalog(self, progress=None, source: str | None = None, say=None) -> dict:
        """Download and import the anime catalog and its details. ``say(text)`` hears about every step."""
        from pathlib import Path

        from .catalog.importer import download_offline_db, import_offline_db, recompute_derived
        say = say or (lambda _text: None)

        def percent(what: str):
            return lambda done, total: say(f"{what} {done * 100 // total}%" if total else what)
        say("downloading the catalog")
        path = Path(source) if source else download_offline_db(self.paths.catalog_cache, progress=percent("downloading the catalog"))
        reading = percent("reading the catalog")

        def step(i: int, n: int) -> None:
            reading(i, n)
            if progress:
                progress(i, n)
        stats = import_offline_db(self.db, path, progress=step, derive=False)
        try:
            say("adding synopses, popularity and fan recommendations")
            stats["details"] = self.update_details(derive=False)
        except Exception as e:  # noqa: BLE001 - synopses and fan data are extras: the catalog itself is in
            logging.getLogger("animehound.catalog").warning("catalog details not updated: %s", e)
            stats["details_error"] = str(e)
        say("grouping franchises")
        recompute_derived(self.db)
        if self.db.scalar("SELECT count(*) FROM releases"):
            say("checking your releases against it")
            self.scanner().reclassify()
        return stats


    def sync_plex(self, dry_run: bool = False):
        """Bring in what you watched and rated in Plex; returns a plex.Report."""
        from . import plex
        return plex.sync(self.db, self.settings.plex, self.secrets, paths=self.paths, dry_run=dry_run)

    def update_details(self, folder: str | None = None, progress=None, derive: bool = True) -> dict:
        """Synopses, real popularity, staff and fan recommendations for the whole catalog (one public
        dump, the same for everybody)."""
        from pathlib import Path

        from .catalog.details import download, import_details
        src = Path(folder) if folder else self.paths.cache_dir / "details"
        if folder is None:
            download(src)
        return import_details(self.db, src, progress, derive=derive)


def env_display_available() -> bool:
    return bool(os.environ.get("WAYLAND_DISPLAY") or os.environ.get("DISPLAY"))
