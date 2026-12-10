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
    assert seen and seen[0][1] > 0                       # i/total shown
    assert core.db.scalar("SELECT status FROM plans WHERE id=?", (pid,)) == "applied"
    assert all(os.path.exists(i["dest_path"]) for i in org.items(pid) if i["status"] == "done")
