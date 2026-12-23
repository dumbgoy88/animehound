"""Run with uv run scripts/demo_home.py from a checkout. Only creates temporary data."""

import os
import sys
import tempfile
from pathlib import Path


def main():
    home = Path(tempfile.mkdtemp(prefix="animehound-demo-"))
    os.environ["ANIMEHOUND_HOME"] = str(home)
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tests"))
    from fixtures.catalog import fixture_catalog
    from fixtures.make_library import build_library

    from animehound.catalog.importer import import_offline_db
    from animehound.core import App

    core = App()
    core.settings.first_run_complete = True
    core.settings.fetch_artwork = False
    core.settings.auto_scan_hours = 0
    core.settings.quick_scan_seconds = 0
    core.save_settings()
    import_offline_db(core.db, fixture_catalog())
    root = home / "Anime"
    build_library(root)
    core.scanner().add_root(str(root), "media")
    core.scanner().scan()
    for title, score, seen in [
        ("Cowboy Bebop", 10, 2), ("Gakuen Alice", 8, 1), ("NHK ni Youkoso!", 9, 2),
        ("Banana Fish", 9, 7), ("Perfect Blue", 10, 0), ("Hellsing Ultimate", 8, 0),
    ]:
        anime_id = core.db.scalar("SELECT id FROM anime WHERE title=?", (title,))
        if anime_id is None:
            raise ValueError(f"Fixture catalog is missing {title}")
        core.library.set_rating([anime_id], score)
        if score == 10:
            core.library.set_favorite([anime_id])
        for episode in range(1, seen + 1):
            core.library.mark_episode(anime_id, episode)
    core.db.close()
    print(home)


if __name__ == "__main__":
    main()
