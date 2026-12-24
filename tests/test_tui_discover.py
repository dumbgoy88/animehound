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
        # a shelf name is a row of its own, and the cursor steps over it
        head = t.coordinate_to_cell_key((0, 0)).row_key.value
        assert head.startswith("shelf:") and t.cursor_row == 1
        first = pane.items[t.coordinate_to_cell_key((1, 0)).row_key.value]
        assert str(t.get_cell_at((0, 1))) == first["explanation"]["shelf"][:60]
        await pilot.press("k")
        assert await _wait(pilot, lambda: t.cursor_row == 1) and pane.cursor_key() == str(first["anime_id"])
        second_shelf = next(r for r in range(2, t.row_count)
                            if t.coordinate_to_cell_key((r, 0)).row_key.value.startswith("shelf:"))
        t.move_cursor(row=second_shelf - 1)
        await pilot.press("j")
        assert await _wait(pilot, lambda: t.cursor_row == second_shelf + 1)
        assert "eps" in [str(c.label) for c in t.columns.values()] and first["explanation"]["match"]

        t.move_cursor(row=1)
        await pilot.pause()
        aid = int(t.coordinate_to_cell_key((1, 0)).row_key.value)
        await pilot.press("r")
        assert pane.query_one("#rc-rate-banner").display
        await pilot.press("7")
        assert await _wait(pilot, lambda: core.db.scalar("SELECT rating FROM user_anime WHERE anime_id=?", (aid,)) == 7)
        assert core.db.scalar("SELECT status FROM user_anime WHERE anime_id=?", (aid,)) == "completed"
        assert not pane.query_one("#rc-rate-banner").display
        assert app.query_one("TabbedContent").active == "disc"     # the digit didn't switch tabs
        assert str(t.get_cell(str(aid), "mark")) == "👁"            # the decision shows in the first column

        # select everything: shelf rows are not titles
        await pilot.press("ctrl+a")
        assert pane.selected == set(pane.items)
        await pilot.press("escape")
        # a new run keeps the old list reachable
        old = pane.run_id
        await pilot.press("R")
        assert await _wait(pilot, lambda: pane.run_id != old)
        await pilot.press("left_square_bracket")
        assert pane.run_id == old
        await pilot.press("right_square_bracket")
        assert pane.run_id > old


@pytest.mark.asyncio
async def test_discover_filter_box_reads_plain_words(monkeypatch, _catalog_template):
    monkeypatch.setenv("ANIMEHOUND_TUI_TEXT_ONLY", "1")
    from animehound.config import get_paths
    shutil.copy(_catalog_template, get_paths().db_file)
    from animehound.core import App as Core
    from animehound.library import Library
    from animehound.tui.app import AnimeHoundTUI, DiscoverPane

    core = Core()
    lib = Library(core.db)
    for t, r in [("NHK ni Youkoso!", 10), ("Nichijou", 9), ("Odd Taxi", 10)]:
        lib.set_rating([core.db.scalar("SELECT id FROM anime WHERE title=?", (t,))], r)
    app = AnimeHoundTUI(core)
    async with app.run_test(size=(150, 40)) as pilot:
        await pilot.press("5")
        pane = app.query_one(DiscoverPane)
        assert await _wait(pilot, lambda: pane.run_id and pane.table.row_count)     # the first visit isn't empty
        assert await _wait(pilot, lambda: "psychological" in pane.vocabulary)
        pane.query_one("#rc-mode").value = "general"
        await pilot.press("slash")
        box = pane.query_one("#rc-extra")
        assert box.has_focus
        box.value = "psychological, before 2010, no comedy, xyzzy"
        before = pane.run_id
        await pilot.press("enter")
        assert await _wait(pilot, lambda: pane.run_id != before)
        assert pane.items and all(i["year"] < 2010 for i in pane.items.values())
        for i in pane.items.values():
            tags = core.library.details(i["anime_id"])["provider_tags"]
            assert "psychological" in tags and "comedy" not in tags
        said = str(pane.query_one("#rc-hint").content)
        assert "before 2010" in said and "xyzzy" in said                       # what was understood, and what wasn't
        assert pane.table.has_focus

        box.value = "like Hidamari Sketch"
        before = pane.run_id
        pane.action_run()
        assert await _wait(pilot, lambda: pane.run_id != before)
        assert core.db.scalar("SELECT mode FROM rec_runs WHERE id=?", (pane.run_id,)) == "more_like"


@pytest.mark.asyncio
async def test_discover_presets_apply_filters_and_mode_is_remembered(monkeypatch, _catalog_template):
    monkeypatch.setenv("ANIMEHOUND_TUI_TEXT_ONLY", "1")
    from animehound.config import get_paths
    shutil.copy(_catalog_template, get_paths().db_file)
    from animehound.core import App as Core
    from animehound.library import Library
    from animehound.tui.app import AnimeHoundTUI, DiscoverPane

    core = Core()
    lib = Library(core.db)
    for t, r in [("NHK ni Youkoso!", 10), ("Serial Experiments Lain", 9), ("Nichijou", 9)]:
        lib.set_rating([core.db.scalar("SELECT id FROM anime WHERE title=?", (t,))], r)
    seen = []
    from animehound.recommend import engine
    real = engine.Recommender.run

    def run(self, p, **kw):
        if kw.get("save", True):        # not the candidate pools the shelves are cut from
            seen.append(p)
        return real(self, p, **kw)
    monkeypatch.setattr(engine.Recommender, "run", run)
    app = AnimeHoundTUI(core)
    async with app.run_test(size=(200, 50)) as pilot:
        await pilot.press("5")
        pane = app.query_one(DiscoverPane)
        assert await _wait(pilot, lambda: pane.run_id)          # the first visit runs by itself
        assert [p.mode for p in seen] == ["shelves"]
        first = pane.run_id
        pane.query_one("#rc-mode").value = "movie_night"
        pane.action_run()
        assert await _wait(pilot, lambda: pane.run_id != first)
        assert seen[-1].mode == "general" and seen[-1].formats == ["MOVIE"]
        assert all(i["format"] == "MOVIE" for i in pane.items.values())
        pane.query_one("#rc-mode").value = "tonight"
        pane.action_run()
        assert await _wait(pilot, lambda: len(seen) == 3)
        assert seen[-1].mode == "rediscover" and seen[-1].max_episodes == 13
    app2 = AnimeHoundTUI(core)
    async with app2.run_test(size=(200, 50)) as pilot:
        assert app2.query_one(DiscoverPane).query_one("#rc-mode").value == "tonight"
