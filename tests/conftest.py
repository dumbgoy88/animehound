from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))

from fixtures.catalog import fixture_catalog  # noqa: E402

from animehound.catalog.importer import import_offline_db  # noqa: E402
from animehound.config import Settings, get_paths  # noqa: E402
from animehound.db import Database  # noqa: E402


@pytest.fixture(autouse=True)
def isolated_home(tmp_path_factory, monkeypatch):
    """Every test gets its own ANIMEHOUND_HOME; never touches real config/data."""
    home = tmp_path_factory.mktemp("ah-home")
    monkeypatch.setenv("ANIMEHOUND_HOME", str(home))
    get_paths().ensure()
    return home


@pytest.fixture(scope="session")
def _catalog_template(tmp_path_factory):
    path = tmp_path_factory.mktemp("catalog") / "catalog.sqlite3"
    db = Database(path)
    import_offline_db(db, fixture_catalog())
    db.close()
    return path


@pytest.fixture
def db(tmp_path, _catalog_template):
    """Fresh database pre-loaded with the deterministic fixture catalog."""
    import shutil
    p = tmp_path / "test.sqlite3"
    shutil.copy(_catalog_template, p)
    d = Database(p)
    yield d
    d.close()


@pytest.fixture
def empty_db(tmp_path):
    d = Database(tmp_path / "empty.sqlite3")
    yield d
    d.close()


@pytest.fixture
def settings():
    return Settings()
