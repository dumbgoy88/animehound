"""TUI Library: filters and sort are remembered, size column/sort, copy, command palette."""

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


async def test_library_view_is_remembered_and_copy_works(tmp_path, monkeypatch):
    monkeypatch.setenv("ANIMEHOUND_TUI_TEXT_ONLY", "1")
    from textual.widgets import Select

    from animehound.catalog.importer import import_offline_db
    from animehound.core import App as Core
    from animehound.tui.app import AnimeHoundTUI, LibraryPane

    core = Core()
    import_offline_db(core.db, fixture_catalog())
    build_library(tmp_path / "torrents")
    core.scanner().add_root(str(tmp_path / "torrents"))
    core.scanner().scan()
    core.settings.auto_scan_hours = 0
    core.settings.quick_scan_seconds = 0
    some = core.db.scalar("SELECT eff_anime_id FROM release_effective WHERE eff_anime_id IS NOT NULL LIMIT 1")
    core.library.set_favorite([some], True)

    copied = []
    app = AnimeHoundTUI(core)
    monkeypatch.setattr(app, "copy_to_clipboard", copied.append)
    async with app.run_test(size=(180, 50)) as pilot:
        await pilot.press("2")
        lib = app.query_one(LibraryPane)
        total = lib.table.row_count
        assert total > 1
        lib.query_one("#lib-sort", Select).value = "size"
        lib.query_one("#lib-status", Select).value = "favorites"
        await pilot.pause(0.2)
        assert lib.table.row_count == 1
        lib.table.focus()
        await pilot.press("y")
        assert copied and copied[-1] == core.db.scalar("SELECT title FROM anime WHERE id=?", (some,))
        await pilot.press("Y")
        assert copied[-1].startswith(str(tmp_path / "torrents"))
        titles = [c.title for c in app.get_system_commands(app.screen)]
        assert any(t.startswith("Go to Library") for t in titles)
        assert any(t.startswith("Megawan:") for t in titles)
        app.toggle_setting("mascot_dialogue")
        assert core.reload_settings().mascot_dialogue is False

    app2 = AnimeHoundTUI(core)
    async with app2.run_test(size=(180, 50)) as pilot:
        await pilot.press("2")
        lib = app2.query_one(LibraryPane)
        assert lib.query_one("#lib-sort", Select).value == "size"
        assert lib.query_one("#lib-status", Select).value == "favorites"
        assert lib.table.row_count == 1
