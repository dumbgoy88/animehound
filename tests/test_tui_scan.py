"""TUI: scanning is a visible action, runs in the background and refreshes the panes."""

from __future__ import annotations

import pytest

from fixtures.catalog import fixture_catalog
from fixtures.make_library import build_library

pytestmark = pytest.mark.asyncio


async def _wait(pilot, cond, n=100):
    for _ in range(n):
        await pilot.pause(0.1)
        if cond():
            return True
    return False


async def test_auto_scan_and_s_rescans_new_folders(tmp_path, monkeypatch):
    monkeypatch.setenv("ANIMEHOUND_TUI_TEXT_ONLY", "1")
    from animehound.catalog.importer import import_offline_db
    from animehound.core import App as Core
    from animehound.tui.app import AnimeHoundTUI, LibraryPane, ReviewPane

    core = Core()
    import_offline_db(core.db, fixture_catalog())
    build_library(tmp_path / "torrents")
    core.scanner().add_root(str(tmp_path / "torrents"))
    releases = lambda: core.db.scalar("SELECT count(*) FROM releases")  # noqa: E731
    assert releases() == 0

    app = AnimeHoundTUI(core)
    async with app.run_test(size=(180, 50)) as pilot:
        # never scanned: the TUI scans by itself at startup
        assert await _wait(pilot, lambda: app._scan_cancel is None and releases() > 0)
        before = releases()
        await pilot.press("2")
        lib_rows = app.query_one(LibraryPane).table.row_count
        review_rows = app.query_one(ReviewPane).table.row_count
        assert lib_rows + review_rows > 0                    # panes were refreshed after the scan

        new = tmp_path / "torrents" / "[Grp] Sousou no Frieren - 02 [1080p].mkv"
        with new.open("xb") as fh:
            fh.truncate(64 * 1024 * 1024)
        app.action_scan()
        first = app._scan_cancel
        app.action_scan()                                    # a second S doesn't start another scan
        assert first is not None and app._scan_cancel is first
        assert await _wait(pilot, lambda: app._scan_cancel is None)
        assert releases() == before + 1
        with new.with_name("[Grp] Sousou no Frieren - 03 [1080p].mkv").open("xb") as fh:
            fh.truncate(64 * 1024 * 1024)
        await pilot.press("S")                               # the key works from the Library tab
        assert await _wait(pilot, lambda: releases() == before + 2 and app._scan_cancel is None)
        assert app.title == "AnimeHound"                     # progress title restored

        # the periodic check (every quick_scan_seconds) adds new downloads by itself
        with new.with_name("[Grp] Sousou no Frieren - 04 [1080p].mkv").open("xb") as fh:
            fh.truncate(64 * 1024 * 1024)
        app._quick_tick()
        assert await _wait(pilot, lambda: releases() == before + 3 and not app._quick_running)
        assert any("Frieren - 04" in str(n.message) for n in app._notifications)


async def test_no_auto_scan_when_recent_or_disabled(tmp_path, monkeypatch):
    monkeypatch.setenv("ANIMEHOUND_TUI_TEXT_ONLY", "1")
    from animehound.catalog.importer import import_offline_db
    from animehound.core import App as Core
    from animehound.tui.app import AnimeHoundTUI

    core = Core()
    import_offline_db(core.db, fixture_catalog())
    build_library(tmp_path / "torrents")
    core.scanner().add_root(str(tmp_path / "torrents"))
    core.settings.auto_scan_hours = 0
    app = AnimeHoundTUI(core)
    async with app.run_test(size=(180, 50)) as pilot:
        await pilot.pause(0.3)
        assert app._scan_cancel is None
    assert core.db.scalar("SELECT count(*) FROM scans") == 0
