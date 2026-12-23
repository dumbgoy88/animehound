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
        assert len(tui.query(Megawan)) == int(mode != "hidden")
        assert bool(tui.query("#speech")) == (mode in ("pixels", "kitty"))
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
