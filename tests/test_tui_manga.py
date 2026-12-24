"""TUI manga mode: guided setup, its own Discover and reading list, and the way back."""

from __future__ import annotations

import pytest

from test_manga import dump, write_backup  # noqa: F401 - the miniature MangaBaka fixture

pytestmark = pytest.mark.asyncio


async def _wait(pilot, cond, n=150):
    for _ in range(n):
        await pilot.pause(0.05)
        if cond():
            return True
    return False


async def test_manga_mode_from_empty_to_picks(monkeypatch, tmp_path, dump, db):  # noqa: F811
    monkeypatch.setenv("ANIMEHOUND_TUI_TEXT_ONLY", "1")
    import shutil
    import time

    from textual.widgets import Input

    from animehound.config import get_paths
    from animehound.core import App as Core
    from animehound.manga import catalog, db_file
    from animehound.tui.app import AnimeHoundTUI, DiscoverPane, LibraryPane, MangaScreen
    shutil.copy(db.path, get_paths().db_file)
    monkeypatch.setattr(catalog, "download_dump", lambda dest, progress=None: (shutil.copy(dump, tmp_path / "s.sqlite"), "2026-01-01")
                        and (tmp_path / "s.sqlite", "2026-01-01"))
    core = Core()
    core.settings.quick_scan_seconds = 0
    app = AnimeHoundTUI(core)
    async with app.run_test(size=(170, 45)) as pilot:
        await pilot.press("5")                       # typing M in Discover's filter box must not switch
        app.query_one(DiscoverPane).query_one("#rc-extra").focus()
        await pilot.press("M")
        assert not isinstance(app.screen, MangaScreen)
        app.query_one(DiscoverPane).table.focus()
        await pilot.press("M")
        assert await _wait(pilot, lambda: isinstance(app.screen, MangaScreen))
        screen = app.screen
        assert "needs its catalog" in str(screen.query_one("#manga-setup").content)
        await pilot.press("C")
        assert await _wait(pilot, lambda: screen.query_one("TabbedContent").display)
        assert "reading list is empty" in str(screen.query_one("#manga-setup").content)
        assert not (tmp_path / "s.sqlite").exists()                       # the unpacked download is not kept

        backup = write_backup(tmp_path / "b.tachibk", [("Black Town", "Aoki Ren", 120, 120, 5), ("Night Visit", "", 80, 80, 9)],
                              time.time())
        await pilot.press("I")
        assert await _wait(pilot, lambda: bool(app.screen.query(Input)) and app.screen is not screen)
        app.screen.query_one(Input).value = str(backup)
        await pilot.press("enter")
        pane = screen.query_one(DiscoverPane)
        assert await _wait(pilot, lambda: pane.run_id and pane.table.row_count > 0)
        assert not screen.query_one("#manga-setup").display
        assert {i["format"] for i in pane.items.values()} <= {"MANGA", "ONE_SHOT"}
        assert "ch" in [str(c.label) for c in pane.table.columns.values()]

        # a decision lands on the reading list, not in the anime library
        pane.table.focus()
        key = pane.cursor_key()
        await pilot.press("y")
        manga = screen.medium_core.db
        assert await _wait(pilot, lambda: manga.scalar("SELECT status FROM user_anime WHERE anime_id=?", (int(key),)) == "plan_to_watch")
        assert not core.db.scalar("SELECT count(*) FROM user_anime")
        await pilot.press("D")                       # there is nothing to download here
        assert app.screen is screen

        await pilot.press("2")
        lib = screen.query_one(LibraryPane)
        assert await _wait(pilot, lambda: screen.query_one("TabbedContent").active == "manga-lib" and lib.table.row_count == 3)
        cells = [str(lib.table.get_cell_at((r, 3))) for r in range(3)]
        assert "120/120" in cells
        await pilot.press("4")                       # anime tabs don't move behind your back
        assert isinstance(app.screen, MangaScreen) and app.query_one("TabbedContent").active == "disc"
        await pilot.press("M")
        assert await _wait(pilot, lambda: not isinstance(app.screen, MangaScreen))
        assert db_file(core.paths).exists()
