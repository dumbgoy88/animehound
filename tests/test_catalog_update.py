"""Updating the catalogs: a second update never damages the first, nothing half-downloaded is used, and the app says what it does."""

from __future__ import annotations

import json
import shutil
import threading
import time

import httpx
import pytest

from fixtures.catalog import fixture_catalog

from animehound.catalog import importer
from animehound.db import Database


def _site(body: bytes, *, slow: float = 0.0, cut: int | None = None):
    def chunks():
        sent = body if cut is None else body[:cut]
        for i in range(0, len(sent), 4096):
            time.sleep(slow)
            yield sent[i:i + 4096]

    def answer(_request):
        return httpx.Response(200, headers={"content-length": str(len(body))}, content=chunks())
    return httpx.Client(transport=httpx.MockTransport(answer))


def test_two_downloads_at_once_do_not_damage_each_other(tmp_path):
    body = json.dumps(fixture_catalog()).encode()
    results, errors = [], []

    def run(slow):
        try:
            path = importer.download_offline_db(tmp_path, client=_site(body, slow=slow))
            results.append(json.loads(path.read_text("utf-8")))       # what the import does next
        except Exception as e:  # noqa: BLE001
            errors.append(e)
    threads = [threading.Thread(target=run, args=(s,)) for s in (0.004, 0.002, 0.003)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert not errors and len(results) == 3
    assert [p.name for p in tmp_path.iterdir()] == ["anime-offline-database-minified.json"]       # no leftovers


def test_a_cut_off_download_keeps_the_old_file(tmp_path):
    good = tmp_path / "anime-offline-database-minified.json"
    good.write_text("the last good one")
    with pytest.raises(ValueError, match="cut off"):
        importer.download_offline_db(tmp_path, client=_site(b"x" * 50_000, cut=20_000))
    assert good.read_text() == "the last good one" and len(list(tmp_path.iterdir())) == 1


def test_ratings_can_be_saved_while_the_catalog_is_read(db, monkeypatch):
    """The slow part of an import must not hold the database."""
    other = Database(db.path)
    other.execute("PRAGMA busy_timeout = 50")
    a = other.scalar("SELECT min(id) FROM anime")
    seen = []
    real = importer._prepare

    def prepare(entry):
        other.execute("INSERT OR REPLACE INTO user_anime(anime_id, rating) VALUES (?, 9)", (a,))    # "locked" would raise
        seen.append(entry)
        return real(entry)
    monkeypatch.setattr(importer, "_prepare", prepare)
    importer.import_offline_db(db, fixture_catalog())
    assert len(seen) == len(fixture_catalog()["data"]) and db.scalar("SELECT rating FROM user_anime WHERE anime_id=?", (a,)) == 9
    other.close()


async def _wait(pilot, cond, n=200):
    for _ in range(n):
        await pilot.pause(0.02)
        if cond():
            return True
    return False


@pytest.mark.asyncio
async def test_pressing_c_twice_updates_once_and_says_so(monkeypatch, _catalog_template, isolated_home):
    monkeypatch.setenv("ANIMEHOUND_TUI_TEXT_ONLY", "1")
    from animehound.config import get_paths
    from animehound.core import App as Core
    from animehound.tui.app import AnimeHoundTUI
    shutil.copy(_catalog_template, get_paths().db_file)
    go, calls, said = threading.Event(), [], []

    def update(self, progress=None, source=None, say=None):
        calls.append(1)
        say("downloading the catalog 40%")
        go.wait(5)
        if len(calls) == 2:
            raise ValueError("the anime catalog was cut off")
        self.db.kv_set("catalog.offline_db.last_update", "2030-01-01")
        return {"inserted": 1234, "updated": 1, "total": 2}
    monkeypatch.setattr(Core, "update_catalog", update)
    core = Core()
    core.settings.quick_scan_seconds = 0
    app = AnimeHoundTUI(core)
    real = app.notify
    monkeypatch.setattr(app, "notify", lambda message, **kw: said.append(f"{kw.get('title', '')} {message}") or real(message, **kw))
    async with app.run_test(size=(140, 40)) as pilot:
        await pilot.press("C")
        assert await _wait(pilot, lambda: "40%" in app.title)
        await pilot.press("C", "C")
        assert len(calls) == 1 and sum("already being updated" in s for s in said) == 2
        go.set()
        assert await _wait(pilot, lambda: any("1,234 new anime; the catalog is from 2030-01-01" in s for s in said))
        assert app.title == app.TITLE
        # a failure is explained, and C works again
        await pilot.press("C")
        assert await _wait(pilot, lambda: any("could not be updated" in s and "cut off" in s and "try again" in s for s in said))
        await pilot.press("C")
        assert await _wait(pilot, lambda: len(calls) == 3)
