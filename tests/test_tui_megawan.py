"""Exercise the Home strip with and without terminal graphics."""

import pytest


@pytest.mark.parametrize("mode", ["hidden", "text", "pixels", "kitty"])
async def test_home_reactions(mode, monkeypatch):
    from textual_image import renderable
    from textual_image.renderable import tgp
    from textual_image.widget import HalfcellImage, TGPImage

    from animehound.core import App
    from animehound.tui import app
    from animehound.tui.mascot import Megawan

    core = App()
    core.settings.show_mascot = mode != "hidden"
    core.settings.reduced_motion = mode == "text"
    core.settings.mascot_dialogue = mode != "text"
    messages = []
    if mode == "kitty":
        monkeypatch.setattr(renderable, "Image", renderable.TGPImage)
        monkeypatch.setattr(tgp, "_send_tgp_message", lambda **data: messages.append(data))
    monkeypatch.setattr(app, "CoverImage", {"kitty": TGPImage, "pixels": HalfcellImage}.get(mode))
    tui = app.AnimeHoundTUI(core)
    async with tui.run_test(size=(120, 36)) as pilot:
        await pilot.pause()
        assert tui.query_one(Megawan).display == (mode != "hidden")
        assert tui.query_one("#speech").display == (mode in ("pixels", "kitty"))
        for mood in app.MASCOT_MOODS:
            tui.megawan(mood, count=5)
            if mode != "hidden":
                dog = tui.query_one(Megawan)
                assert not dog.can_focus
                assert dog.mood == mood
                dog.react(mood, "Test [literal]")
        if mode == "kitty":
            assert messages and dog.portrait.image.name == "night.png"
            await pilot.press("?")
            assert dog.portrait.image is None
            dog.react("favorite")
            assert dog.portrait.image is None
            await pilot.press("escape")
            assert dog.portrait.image.name == "favorite.png"
        elif mode == "text":
            assert dog._nap is None and dog.text_only
        elif mode == "pixels":
            assert "▀" in dog.face.content.plain
        await pilot.resize_terminal(80, 24)
        await pilot.pause()
        assert tui.query_one("#log").size.height > 0


@pytest.mark.parametrize("visible", [True, False])
async def test_live_mascot_settings(visible):
    from animehound.core import App
    from animehound.tui.app import AnimeHoundTUI
    from animehound.tui.mascot import Megawan

    core = App()
    core.settings.show_mascot = visible
    core.settings.reduced_motion = False
    tui = AnimeHoundTUI(core)
    async with tui.run_test(size=(120, 36)) as pilot:
        dog = tui.query_one(Megawan)
        speech = tui.query_one("#speech")
        desk = tui.query_one("#desk")
        if not visible:
            tui.toggle_setting("show_mascot")
        await pilot.pause()
        height = desk.size.height
        assert dog.display and speech.display and speech.content
        assert dog._blink_timer and dog._nap
        tui.toggle_setting("reduced_motion")
        dog.wake()
        assert dog._blink_timer is dog._nap is None
        tui.toggle_setting("reduced_motion")
        assert dog._blink_timer and dog._nap
        tui.toggle_setting("mascot_dialogue")
        tui.megawan("match")
        assert not speech.display and not speech.content
        tui.toggle_setting("show_mascot")
        await pilot.pause()
        assert not dog.display and desk.size.height < height
        assert dog._blink_timer is dog._nap is None
        tui.toggle_setting("mascot_dialogue")
        assert not speech.display
        tui.toggle_setting("show_mascot")
        await pilot.pause()
        assert dog.display and speech.display and desk.size.height == height


async def test_home_context(monkeypatch, tmp_path):
    import shutil
    from types import SimpleNamespace

    from fixtures.catalog import fixture_catalog

    from animehound.catalog.importer import import_offline_db
    from animehound.core import App
    from animehound.tui import app
    from animehound.tui.mascot import Megawan

    core = App()
    core.settings.auto_scan_hours = core.settings.quick_scan_seconds = 0
    import_offline_db(core.db, fixture_catalog())
    core.db.execute("INSERT INTO user_anime(anime_id, status) SELECT id, 'plan_to_watch' FROM anime LIMIT 27")
    core.scanner().add_root(str(tmp_path))
    clock = SimpleNamespace(tm_hour=12)
    monkeypatch.setattr(app, "time", SimpleNamespace(localtime=lambda: clock))
    usage = SimpleNamespace(total=100 * 2**30, free=5 * 2**30)
    monkeypatch.setattr(shutil, "disk_usage", lambda path: usage)
    tui = app.AnimeHoundTUI(core)
    async with tui.run_test() as pilot:
        await pilot.pause()
        dog = tui.query_one(Megawan)
        home = tui.query_one(app.Dashboard)
        assert dog.mood == "backlog" and "27 titles" in dog.last_line
        for hour, expected in [(23, "night"), (4, "night"), (5, "backlog")]:
            clock.tm_hour = hour
            home.refresh_stats(core)
            await pilot.pause()
            assert dog.mood == expected
        usage.free = int(1.25 * 2**30)
        dog._spoke -= 13
        home.refresh_stats(core)
        await pilot.pause()
        assert dog.mood == "error" and "1.25 GiB" in dog.last_line

        def unavailable(path):
            raise FileNotFoundError(path)

        monkeypatch.setattr(shutil, "disk_usage", unavailable)
        home.refresh_stats(core)
        await pilot.pause()
        assert dog.mood == "offline"


async def test_empty_remarks_follow_live_settings(monkeypatch):
    from textual_image.widget import HalfcellImage

    from fixtures.catalog import fixture_catalog

    from animehound.catalog.importer import import_offline_db
    from animehound.core import App
    from animehound.tui import app
    from animehound.tui.mascot import EmptyState

    monkeypatch.setattr(app, "CoverImage", HalfcellImage)
    core = App()
    core.settings.fetch_artwork = False
    import_offline_db(core.db, fixture_catalog())
    tui = app.AnimeHoundTUI(core)
    async with tui.run_test(size=(120, 36)) as pilot:
        await pilot.pause()
        remarks = list(tui.query(EmptyState))
        assert len(remarks) == 3 and all(r.display for r in remarks)
        tui.toggle_setting("mascot_dialogue")
        assert not any(r.display for r in remarks)
        tui.toggle_setting("mascot_dialogue")
        core.library.set_status([core.db.scalar("SELECT min(id) FROM anime")], "plan_to_watch")
        await pilot.press("2")
        lib = tui.query_one(app.LibraryPane)
        assert not lib.query_one(EmptyState).display
        await tui.workers.wait_for_complete()
        cover = lib.query_one("#lib-cover")
        assert cover.has_class("mascot-cover") and cover.display
        tui.toggle_setting("show_mascot")
        assert not cover.display and not any(r.display for r in remarks)
        tui.toggle_setting("show_mascot")
        assert cover.display and not lib.query_one(EmptyState).display
