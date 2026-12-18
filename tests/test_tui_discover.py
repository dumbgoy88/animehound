"""TUI Discover: shelves show their name on the first row of each group, and
r + digit marks a title seen and rates it."""

from __future__ import annotations

import shutil

import pytest


async def _wait(pilot, cond, n=100):
    for _ in range(n):
        await pilot.pause(0.05)
        if cond():
            return True
    return False


@pytest.mark.asyncio
async def test_discover_shelves_and_seen_rating(monkeypatch, _catalog_template):
    monkeypatch.setenv("ANIMEHOUND_TUI_TEXT_ONLY", "1")
    from animehound.config import get_paths
    shutil.copy(_catalog_template, get_paths().db_file)
    from animehound.core import App as Core
    from animehound.library import Library
    from animehound.tui.app import AnimeHoundTUI, DiscoverPane

    core = Core()
    lib = Library(core.db)
    for t, r in [("NHK ni Youkoso!", 10), ("Serial Experiments Lain", 9), ("Nichijou", 9), ("Odd Taxi", 10)]:
        lib.set_rating([core.db.scalar("SELECT id FROM anime WHERE title=?", (t,))], r)
    app = AnimeHoundTUI(core)
    async with app.run_test(size=(200, 50)) as pilot:
        await pilot.press("5")
        pane = app.query_one(DiscoverPane)
        assert pane.query_one("#rc-mode").value == "shelves"
        pane.table.focus()
        await pilot.press("R")
        assert await _wait(pilot, lambda: pane.run_id and pane.table.row_count > 0)
        t = pane.table
        first_shelf = str(t.get_cell_at((0, 1)))
        assert first_shelf and first_shelf == pane.items[t.coordinate_to_cell_key((0, 0)).row_key.value][
            "explanation"]["shelf"][:42]
        assert str(t.get_cell_at((1, 1))) == ""          # shelves have 3+ rows; the name is on the first only

        t.move_cursor(row=0)
        aid = int(t.coordinate_to_cell_key((0, 0)).row_key.value)
        await pilot.press("r")
        assert pane.query_one("#rc-rate-banner").display
        await pilot.press("7")
        assert await _wait(pilot, lambda: core.db.scalar("SELECT rating FROM user_anime WHERE anime_id=?", (aid,)) == 7)
        assert core.db.scalar("SELECT status FROM user_anime WHERE anime_id=?", (aid,)) == "completed"
        assert not pane.query_one("#rc-rate-banner").display
        assert app.query_one("TabbedContent").active == "disc"     # the digit didn't switch tabs
