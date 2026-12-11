"""TUI: applying a plan shows a progress meter and finishes the work."""

from __future__ import annotations

import os

import pytest

from fixtures.catalog import fixture_catalog
from fixtures.make_library import build_library

pytestmark = pytest.mark.asyncio


async def test_apply_shows_progress(tmp_path, monkeypatch):
    monkeypatch.setenv("ANIMEHOUND_TUI_TEXT_ONLY", "1")
    from animehound.catalog.importer import import_offline_db
    from animehound.core import App as Core
    from animehound.organize.planner import PlanOptions
    from animehound.tui.app import AnimeHoundTUI, OrganizePane

    core = Core()
    import_offline_db(core.db, fixture_catalog())
    build_library(tmp_path / "torrents")
    dest = tmp_path / "Anime"
    dest.mkdir()
    sc = core.scanner()
    sc.add_root(str(tmp_path / "torrents"))
    sc.scan()
    org = core.organizer()
    pid = org.create_plan(PlanOptions(destination=str(dest)))
    assert org.approve(pid, safe_only=True) > 0

    seen = []
    orig = OrganizePane._progress_update
    monkeypatch.setattr(OrganizePane, "_progress_update", lambda self, *a: (seen.append(a), orig(self, *a)))
    app = AnimeHoundTUI(core)
    async with app.run_test(size=(180, 50)) as pilot:
        await pilot.press("4")
        pane = app.query_one(OrganizePane)
        pane.plan_id = pid
        pane.reload()
        await pilot.press("ctrl+x")
        await pilot.pause(0.2)
        await pilot.press("y")
        for _ in range(50):
            await pilot.pause(0.1)
            if not pane._applying and seen:
                break
        await pilot.pause(0.2)
        items = org.items(pid)
        todo = [i for i in items if i["status"] in OrganizePane.TODO]
        assert len(items) > len(todo)
        assert pane.table.row_count == len(todo)          # done/skipped items are hidden by default
        await pilot.press("v")
        assert pane.table.row_count == len(items)         # v shows everything
        pane.table.focus()
        await pilot.press("end")
        assert pane.table.cursor_row == pane.table.row_count - 1   # End: last row
        await pilot.press("home")
        assert pane.table.cursor_row == 0                           # Home: first row
        await pilot.press("v")
        assert pane.table.row_count == len(todo)
    assert seen and seen[0][1] > 0                       # i/total shown
    assert core.db.scalar("SELECT status FROM plans WHERE id=?", (pid,)) == "applied"
    assert all(os.path.exists(i["dest_path"]) for i in org.items(pid) if i["status"] == "done")


async def test_apply_continues_on_other_tabs_and_quit_asks(tmp_path, monkeypatch):
    monkeypatch.setenv("ANIMEHOUND_TUI_TEXT_ONLY", "1")
    from animehound.tui.app import AnimeHoundTUI, OrganizePane
    app = AnimeHoundTUI()
    async with app.run_test(size=(180, 50)) as pilot:
        pane = app.query_one(OrganizePane)
        pane._applying = True                      # pretend an apply is running
        await pilot.press("2")
        await pilot.press("q")
        await pilot.pause(0.2)
        assert app.is_running and type(app.screen).__name__ == "Confirm"
        await pilot.press("y")
        await pilot.pause(0.2)
        assert pane._stop_apply and app.is_running   # waits for the apply to stop
        pane._applying = False
        await pilot.pause(0.5)
    assert not app.is_running


async def test_untrusted_names_never_break_markup(tmp_path, monkeypatch):
    monkeypatch.setenv("ANIMEHOUND_TUI_TEXT_ONLY", "1")
    from textual.widgets import Static
    from animehound.catalog.importer import import_offline_db
    from animehound.core import App as Core
    from animehound.tui.app import AnimeHoundTUI
    from fixtures.catalog import fixture_catalog

    core = Core()
    import_offline_db(core.db, fixture_catalog())
    root = tmp_path / "t"
    (root / "[Grp] Gakuen Alice [b] [link=x]").mkdir(parents=True)
    (root / "[Grp] Gakuen Alice [b] [link=x]" / "[Grp] Gakuen Alice - 01.mkv").write_bytes(b"x")
    sc = core.scanner()
    sc.add_root(str(root))
    sc.scan()
    app = AnimeHoundTUI(core)
    async with app.run_test(size=(180, 50)) as pilot:
        app.notify("bot says [/] closed")
        app.log_line("scan [/] weird")
        await pilot.press("2")
        await pilot.pause(0.5)
        await pilot.press("down", "up")
        await pilot.pause(0.5)
        text = str(app.query_one("#lib-detail", Static).render())
        assert "[Grp] Gakuen Alice [b] [link=x]" in text
        assert app.is_running
