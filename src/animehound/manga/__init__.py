"""Manga mode: a second catalog and reading list, driven by the same library and recommender.

``catalog``  imports MangaBaka's public dump into ``manga.sqlite3``
``backup``   reads a Mihon / Tachiyomi / Suwayomi backup (your reading history)
``links``    connects manga to their anime in both directions
"""

from __future__ import annotations

from pathlib import Path

from ..config import AppPaths

DB_NAME = "manga.sqlite3"


def db_file(paths: AppPaths) -> Path:
    return paths.data_dir / DB_NAME


__all__ = ["DB_NAME", "db_file"]
