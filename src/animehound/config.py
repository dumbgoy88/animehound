"""Application configuration, XDG paths and atomic config writes.

Settings live in ``$XDG_CONFIG_HOME/animehound/config.toml``. Secrets (API
tokens, torrent client passwords) live in a separate ``secrets.toml`` with
0600 permissions so the main config can be shared or backed up safely.

Every directory can be overridden with the ``ANIMEHOUND_HOME`` environment
variable (used by tests and portable installs): when set, config, data, cache
and state all live beneath it.
"""

from __future__ import annotations

import os
import tempfile
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

import tomli_w
from platformdirs import PlatformDirs
from pydantic import BaseModel, Field

APP_NAME = "animehound"


@dataclass(frozen=True)
class AppPaths:
    config_dir: Path
    data_dir: Path
    cache_dir: Path
    state_dir: Path

    @property
    def config_file(self) -> Path:
        return self.config_dir / "config.toml"

    @property
    def secrets_file(self) -> Path:
        return self.config_dir / "secrets.toml"

    @property
    def db_file(self) -> Path:
        return self.data_dir / "animehound.sqlite3"

    @property
    def log_dir(self) -> Path:
        return self.state_dir / "logs"

    @property
    def artwork_cache(self) -> Path:
        return self.cache_dir / "artwork"

    @property
    def catalog_cache(self) -> Path:
        return self.cache_dir / "catalog"

    @property
    def backup_dir(self) -> Path:
        return self.data_dir / "backups"

    def ensure(self) -> "AppPaths":
        for p in (self.config_dir, self.data_dir, self.cache_dir, self.state_dir,
                  self.log_dir, self.artwork_cache, self.catalog_cache, self.backup_dir):
            p.mkdir(parents=True, exist_ok=True)
        return self


def get_paths(home: str | os.PathLike | None = None) -> AppPaths:
    home = home or os.environ.get("ANIMEHOUND_HOME")
    if home:
        h = Path(home)
        return AppPaths(h / "config", h / "data", h / "cache", h / "state")
    d = PlatformDirs(APP_NAME, appauthor=False)
    return AppPaths(Path(d.user_config_dir), Path(d.user_data_dir),
                    Path(d.user_cache_dir), Path(d.user_state_dir))


# ---------------------------------------------------------------------------
# Settings model
# ---------------------------------------------------------------------------

AutomationMode = Literal[
    "manual",            # nothing automatic
    "scan_only",         # scan automatically, organize manually
    "auto_hardlink",     # auto-organize confirmed anime via hardlinks
    "auto_nondestructive",  # hardlink/reflink/copy per rules
    "auto_relocate",     # also client-coordinated torrent relocation
]


# LIMITS-RESULTS[origin]: these switches decide which origins count as anime, in scans and in recommendations
class ClassificationPolicy(BaseModel):
    """How non-Japanese animation is treated."""
    include_donghua: bool = False          # Chinese animation
    include_korean: bool = False           # Korean animation
    include_coproductions: bool = True     # JP international co-productions
    include_anime_inspired_western: bool = False
    # Confidence thresholds (0..1) for automatic classification buckets.
    confirmed_threshold: float = 0.85
    probable_threshold: float = 0.65
    uncertain_threshold: float = 0.35


class OrganizationSettings(BaseModel):
    destination: str | None = None
    template: str = "{title} ({year})"
    strategy: Literal["auto", "hardlink", "reflink", "copy", "symlink", "move", "catalog"] = "auto"
    rename_files: bool = False
    verify_hash: bool = False
    naming_convention: Literal["plain", "jellyfin", "plex", "kodi"] = "plain"
    max_copy_bytes_without_confirm: int = 2 * 1024**3
    probable_min_confidence: float | None = 0.8   # organize 'probable' releases this sure (None = never)
    # media-server library roots (e.g. a Plex TV library at the torrent folder) where AnimeHound
    # keeps a managed block in .plexignore hiding the destination and fully organized raw downloads;
    # refreshed after every apply and rollback. Empty = never touch any .plexignore.
    plexignore_dirs: list[str] = Field(default_factory=list)


class AutomationRule(BaseModel):
    source: str
    destination: str
    operation: Literal["hardlink", "reflink", "copy", "symlink"] = "hardlink"
    min_confidence: Literal["confirmed", "probable"] = "confirmed"
    require_completed: bool = True
    unknown_media: Literal["review", "ignore"] = "review"
    non_anime: Literal["ignore"] = "ignore"
    allow_relocation: bool = False
    enabled: bool = False


class TorrentClientConfig(BaseModel):
    name: str
    kind: Literal["qbittorrent", "transmission", "deluge", "rtorrent"]
    url: str
    username: str | None = None
    # Password lives in secrets.toml under [torrent_clients.<name>].
    enabled: bool = True
    path_map: dict[str, str] = Field(default_factory=dict)  # client path prefix -> local prefix
    anime_category: str | None = None   # only applied when user explicitly asks


class ProviderSettings(BaseModel):
    enabled: dict[str, bool] = Field(default_factory=lambda: {
        "offline_db": True, "anilist": True, "jikan": True, "kitsu": False,
    })
    concurrency: int = 2
    offline_only: bool = False
    cache_days: int = 30


class DownloadSettings(BaseModel):
    """Only used when the user explicitly picks something to download."""
    torrent_client: str | None = None        # name of the configured client (default: first)
    save_path: str | None = None             # local path; default: first torrent/incoming root
    category: str | None = "anime"           # client category/label ("" = none)
    start_paused: bool = False
    sequential: bool = True                  # qBittorrent: download in order (watch while downloading)
    # LIMITS-RESULTS[nyaa-category]: nyaa searches English-translated anime only; "1_0" = all anime, "0_0" = everything
    nyaa_category: str = "1_2"               # 1_2 = Anime - English-translated, 1_0 = all anime
    # LIMITS-RESULTS[nyaa-filter]: off by default; 1 hides remakes, 2 hides everything not trusted
    nyaa_filter: int = 0                     # 0 all, 1 no remakes, 2 trusted only
    sukebei: bool = True                     # torrent search also queries sukebei.nyaa.si
    # LIMITS-RESULTS[sukebei-category]: sukebei searches Art - Anime only; "0_0" = everything
    sukebei_category: str = "1_1"            # 1_1 = Art - Anime, 1_0 = all art, 0_0 = everything
    xdcc_dir: str | None = None              # where XDCC files are written; default: save_path
    irc_nick: str | None = None              # default: random "ah" + hex
    search_resolution: str = ""              # appended to prefilled searches, e.g. "1080p" ("" = none)
    search_mode: Literal["both", "nyaa", "xdcc"] = "both"   # Search tab / Get dialog sources (ctrl+t cycles)


class PlexSettings(BaseModel):
    """Watch history from a Plex server (plex.py). Reads only; the token is in secrets.toml."""
    url: str = "http://127.0.0.1:32400"
    sync_on_start: bool = False              # also sync each time the TUI starts
    path_map: dict[str, str] = Field(default_factory=dict)  # Plex path prefix -> local prefix (Plex in a container)


class LimitSettings(BaseModel):
    """Switches for limits.py and LIMITS.md: true = the limit is on, false = nothing is left out by it."""
    first_page: bool = True
    unreleased: bool = True
    duplicates: bool = True
    already_known: bool = True
    evidence: bool = True
    one_per_franchise: bool = True
    resting: bool = True
    mood_words: bool = True
    music: bool = True
    shelf_pool: bool = True
    sweep: bool = True
    not_anime: bool = True
    list_length: bool = True
    tmdb_adult: bool = True
    manga_types: bool = True
    manga_min_ratings: bool = True


class PlayerSettings(BaseModel):
    command: list[str] = Field(default_factory=lambda: ["mpv", "--"])


class AISettings(BaseModel):
    enabled: bool = False
    endpoint: str = "http://127.0.0.1:11434/v1"   # OpenAI-compatible (Ollama default)
    model: str = "qwen2.5:7b-instruct"
    embedding_model: str = "nomic-embed-text"


class Settings(BaseModel):
    first_run_complete: bool = False
    title_language: Literal["romaji", "english", "japanese"] = "romaji"
    classification: ClassificationPolicy = Field(default_factory=ClassificationPolicy)
    organization: OrganizationSettings = Field(default_factory=OrganizationSettings)
    automation_mode: AutomationMode = "manual"
    automation_rules: list[AutomationRule] = Field(default_factory=list)
    torrent_clients: list[TorrentClientConfig] = Field(default_factory=list)
    providers: ProviderSettings = Field(default_factory=ProviderSettings)
    player: PlayerSettings = Field(default_factory=PlayerSettings)
    downloads: DownloadSettings = Field(default_factory=DownloadSettings)
    plex: PlexSettings = Field(default_factory=PlexSettings)
    limits: LimitSettings = Field(default_factory=LimitSettings)
    ai: AISettings = Field(default_factory=AISettings)
    external_links: dict[str, str] = Field(default_factory=lambda: {
        "MyAnimeList search": "https://myanimelist.net/anime.php?q={title_q}",
        "AniList search": "https://anilist.co/search/anime?search={title_q}",
        "AniDB search": "https://anidb.net/anime/?adb.search={title_q}",
        "Justwatch": "https://www.justwatch.com/us/search?q={title_q}",
    })
    gui_theme_accent: str = "#f4a7c3"
    fetch_artwork: bool = True          # cover images from the catalog's CDN URLs, cached locally
    tui_covers: Literal["auto", "off"] = "auto"
    # the TUI rescans (read-only) in the background at startup when the last
    # scan is older than this many hours; 0 turns it off
    auto_scan_hours: float = 12.0
    # while the TUI is open, check this often (seconds) for new downloads: lists only
    # the top level of each folder and scans what's new or modified; 0 turns it off
    quick_scan_seconds: int = 60
    show_mascot: bool = True
    mascot_dialogue: bool = True        # Megawan's occasional one-line remarks
    reduced_motion: bool = False        # no mascot animation / transitions


def atomic_write_text(path: Path, text: str, mode: int = 0o644) -> None:
    """Write ``text`` to ``path`` atomically (tmp file + fsync + rename)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(tmp, mode)
        os.replace(tmp, path)
        dfd = os.open(path.parent, os.O_DIRECTORY)
        try:
            os.fsync(dfd)
        finally:
            os.close(dfd)
    except BaseException:
        try:
            os.unlink(tmp)
        except FileNotFoundError:
            pass
        raise


def _strip_none(obj: Any) -> Any:
    if isinstance(obj, dict):
        return {k: _strip_none(v) for k, v in obj.items() if v is not None}
    if isinstance(obj, list):
        return [_strip_none(v) for v in obj]
    return obj


def load_settings(paths: AppPaths | None = None) -> Settings:
    paths = paths or get_paths()
    if not paths.config_file.exists():
        return Settings()
    with paths.config_file.open("rb") as fh:
        return Settings.model_validate(tomllib.load(fh))


def save_settings(settings: Settings, paths: AppPaths | None = None) -> None:
    paths = paths or get_paths()
    data = _strip_none(settings.model_dump(mode="json"))
    atomic_write_text(paths.config_file, tomli_w.dumps(data))


def load_secrets(paths: AppPaths | None = None) -> dict[str, Any]:
    paths = paths or get_paths()
    if not paths.secrets_file.exists():
        return {}
    with paths.secrets_file.open("rb") as fh:
        return tomllib.load(fh)


def save_secrets(secrets: dict[str, Any], paths: AppPaths | None = None) -> None:
    paths = paths or get_paths()
    atomic_write_text(paths.secrets_file, tomli_w.dumps(_strip_none(secrets)), mode=0o600)
