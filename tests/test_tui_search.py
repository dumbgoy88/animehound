"""TUI Search tab: one query searches nyaa and XDCC in parallel; results appear as
each source answers; ctrl+t cycles the sources and is remembered; files you
already have are marked; Enter asks before sending anything."""

from __future__ import annotations

import threading

import pytest

from animehound.downloads import Downloads
from animehound.downloads.nyaa import NyaaResult
from animehound.downloads.search import HaveIndex, next_mode, search, sources_for
from animehound.downloads.xdcc import XdccPack


def _nyaa(title, seeders=5, h="a"):
    return NyaaResult(title, "", "", h * 40, 1024, "1 KiB", seeders, 1, 3, False, False, None, "1_2")


def _pack(name, n=1):
    return XdccPack("idx", "Bot", n, name, 2048, "2 KiB", "irc.example.test", channels=["#x"])


async def _wait(pilot, cond, n=60):
    for _ in range(n):
        await pilot.pause(0.05)
        if cond():
            return True
    return False


def _fake(monkeypatch, calls, release: threading.Event | None = None):
    def nyaa_search(_d, q):
        calls.append(("nyaa", q))
        return [_nyaa("Sample Show - 01 [1080p]"), _nyaa("Sample Show - 02 [1080p]", h="b")], {}

    def xdcc_search(_d, q):
        calls.append(("xdcc", q))
        if release is not None:
            release.wait(5)          # a slow XDCC index must not hold back nyaa
        return [_pack("Sample Show - 03.mkv", 3), _pack("Sample Show - 01.mkv", 1)], {}
    monkeypatch.setattr(Downloads, "nyaa_search_all", nyaa_search)
    monkeypatch.setattr(Downloads, "xdcc_search", xdcc_search)


def test_modes_cycle():
    assert [next_mode(m) for m in ("both", "nyaa", "xdcc")] == ["nyaa", "xdcc", "both"]
    assert sources_for("both") == ["nyaa", "xdcc"] and sources_for("xdcc") == ["xdcc"]


def test_core_search_runs_both_and_marks_owned(db, monkeypatch, tmp_path):
    from animehound.config import Settings

    class Core:
        settings = Settings()
    Core.db = db
    calls = []
    _fake(monkeypatch, calls)
    root = db.execute("INSERT INTO library_roots(path, kind, enabled, added_at) VALUES (?,?,1,0)",
                      (str(tmp_path), "torrent")).lastrowid
    db.execute("INSERT INTO files(root_id, path, size, mtime_ns, kind, first_seen, last_seen) "
               "VALUES (?,?,1,1,'video',0,0)", (root, str(tmp_path / "Sample Show - 01.mkv")))
    hits = search(Downloads(Core()), "Sample Show", "both")
    assert {c[0] for c in calls} == {"nyaa", "xdcc"}
    assert [h.source for h in hits] == ["nyaa", "nyaa", "xdcc", "xdcc"]
    assert [h.title for h in hits if h.have] == ["Sample Show - 01.mkv"]
    assert HaveIndex(db).xdcc(_pack("sample show - 01.MKV"))          # case-insensitive


@pytest.mark.asyncio
async def test_search_tab(monkeypatch):
    monkeypatch.setenv("ANIMEHOUND_TUI_TEXT_ONLY", "1")
    from animehound.core import App as Core
    from animehound.tui.app import AnimeHoundTUI, Confirm, SearchView

    calls: list = []
    slow = threading.Event()
    _fake(monkeypatch, calls, release=slow)
    core = Core()
    core.settings.downloads.search_resolution = "1080p"
    app = AnimeHoundTUI(core)
    async with app.run_test(size=(180, 50)) as pilot:
        await pilot.press("8")
        view = app.query_one(SearchView)
        q = view.query_one(".search-q")
        assert app.focused is q
        for ch in "Sample Show 1080p":
            await pilot.press("space" if ch == " " else ch)
        await pilot.press("enter")
        table = view.query_one(".search-table")
        # nyaa shows up while XDCC is still searching
        assert await _wait(pilot, lambda: table.row_count == 2)
        assert view.state["xdcc"] == "searching…"
        slow.set()
        assert await _wait(pilot, lambda: table.row_count == 4)
        assert ("xdcc", "Sample Show") in calls and ("nyaa", "Sample Show 1080p") in calls   # resolution only for nyaa
        assert [h.source for h in view.hits] == ["nyaa", "nyaa", "xdcc", "xdcc"]

        # ctrl+t: nyaa only, remembered in settings, searches again
        calls.clear()
        view.action_cycle_source()
        assert core.settings.downloads.search_mode == "nyaa"
        assert core.reload_settings().downloads.search_mode == "nyaa"
        assert await _wait(pilot, lambda: table.row_count == 2 and view.state.get("nyaa", "").startswith("2"))
        assert {c[0] for c in calls} == {"nyaa"}

        # enter on a result asks first; "no" sends nothing
        sent = []
        monkeypatch.setattr(Downloads, "send_to_client", lambda *a, **k: sent.append(a) or "client")
        table.focus()
        await pilot.press("enter")
        assert await _wait(pilot, lambda: isinstance(app.screen, Confirm))
        await pilot.press("escape")
        await pilot.pause(0.1)
        assert sent == []


@pytest.mark.asyncio
async def test_picks_wait_for_the_torrent_client_and_go_out_from_downloads_screen(monkeypatch):
    monkeypatch.setenv("ANIMEHOUND_TUI_TEXT_ONLY", "1")
    from animehound.config import TorrentClientConfig
    from animehound.core import App as Core
    from animehound.torrents.manager import TorrentManager
    from animehound.tui.app import AnimeHoundTUI, Confirm, DownloadsScreen, SearchView

    up, added = [False], []

    class Fake:
        def test_connection(self):
            if not up[0]:
                raise OSError("Connection refused")

        def add_torrent(self, url, **kw):
            added.append(url)
    monkeypatch.setattr(TorrentManager, "client", lambda self, cfg: Fake())
    _fake(monkeypatch, [])
    core = Core()
    core.settings.downloads.search_mode = "nyaa"
    core.settings.torrent_clients = [TorrentClientConfig(name="qb", kind="qbittorrent", url="http://qb.local")]
    core.save_settings()                 # the background sender opens its own App from disk
    app = AnimeHoundTUI(core)
    async with app.run_test(size=(180, 50)) as pilot:
        await pilot.press("8")
        view = app.query_one(SearchView)
        for ch in "Sample":
            await pilot.press(ch)
        await pilot.press("enter")
        table = view.query_one(".search-table")
        assert await _wait(pilot, lambda: table.row_count == 2)
        table.focus()
        await pilot.press("enter")
        assert await _wait(pilot, lambda: isinstance(app.screen, Confirm))
        await pilot.press("y")
        assert await _wait(pilot, lambda: len(Downloads(core).waiting()) == 1)
        assert added == []

        await pilot.press("ctrl+d")
        assert await _wait(pilot, lambda: isinstance(app.screen, DownloadsScreen))
        banner = str(app.screen.query_one("#dl-waiting").render())
        assert "1 torrent(s) waiting" in banner
        up[0] = True
        await pilot.press("a")
        assert await _wait(pilot, lambda: len(added) == 1)
        assert await _wait(pilot, lambda: not Downloads(core).waiting())
