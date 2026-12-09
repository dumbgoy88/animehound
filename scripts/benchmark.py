#!/usr/bin/env python3
"""Benchmark scanning, planning and recommendation on a large synthetic library.

Creates sparse files only (no real disk usage) in a temporary directory and a
throwaway ANIMEHOUND_HOME. Usage:

    uv run python scripts/benchmark.py --releases 20000 [--catalog path/to/aod.json]

Without --catalog the offline database is downloaded (or reused from cache).
Never touches your real library or configuration.
"""

from __future__ import annotations

import argparse
import os
import random
import shutil
import sys
import tempfile
import time


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--releases", type=int, default=5000)
    ap.add_argument("--episodes", type=int, default=6, help="episodes per batch release")
    ap.add_argument("--catalog", help="local anime-offline-database JSON")
    ap.add_argument("--keep", action="store_true")
    a = ap.parse_args()
    work = tempfile.mkdtemp(prefix="animehound-bench-")
    os.environ["ANIMEHOUND_HOME"] = os.path.join(work, "home")
    from animehound.core import App
    from animehound.organize.planner import PlanOptions
    from animehound.recommend.engine import RecParams

    app = App()
    t = time.perf_counter()
    if a.catalog:
        app.update_catalog(source=a.catalog)
    else:
        app.ensure_catalog()
    print(f"catalog import: {time.perf_counter() - t:.1f}s ({app.db.scalar('SELECT count(*) FROM anime')} entries)")

    rng = random.Random(1)
    titles = [r[0] for r in app.db.query("SELECT title FROM anime WHERE format IN ('TV','OVA','MOVIE') "
                                         "ORDER BY random() LIMIT ?", (a.releases,))]
    groups = ["SubsPlease", "Erai-raws", "Judas", "Commie", "Group", "ASW"]
    src = os.path.join(work, "torrents")
    os.makedirs(src)
    t = time.perf_counter()
    nfiles = 0
    for i, title in enumerate(titles):
        safe = title.replace("/", " ")[:120]
        g = rng.choice(groups)
        if i % 10 == 0:  # noise: non-anime
            open(os.path.join(src, f"Some.Show.{i}.S01E01.1080p.WEB.x264-GRP.mkv"), "wb").truncate(1 << 20)
            nfiles += 1
            continue
        if i % 3 == 0:
            open(os.path.join(src, f"[{g}] {safe} - 01 (1080p).mkv"), "wb").truncate(1 << 20)
            nfiles += 1
        else:
            d = os.path.join(src, f"[{g}] {safe} [BD 1080p]")
            os.makedirs(d, exist_ok=True)
            for e in range(1, a.episodes + 1):
                open(os.path.join(d, f"[{g}] {safe} - {e:02d} (1080p).mkv"), "wb").truncate(1 << 20)
                nfiles += 1
    print(f"generated {len(titles)} releases / {nfiles} sparse files in {time.perf_counter() - t:.1f}s")

    sc = app.scanner()
    sc.add_root(src)
    t = time.perf_counter()
    _, st = sc.scan()
    dt = time.perf_counter() - t
    print(f"initial scan: {dt:.1f}s ({st.releases_seen / dt:.0f} releases/s) {st.by_class}")
    t = time.perf_counter()
    _, st = sc.scan()
    print(f"incremental rescan (no changes): {time.perf_counter() - t:.1f}s, unchanged={st.releases_unchanged}")

    dest = os.path.join(work, "Anime")
    os.makedirs(dest)
    t = time.perf_counter()
    pid = app.organizer().create_plan(PlanOptions(destination=dest))
    print(f"plan generation: {time.perf_counter() - t:.1f}s ({app.db.scalar('SELECT count(*) FROM plan_items WHERE plan_id=?', (pid,))} items)")

    lib = app.library
    ids = [r[0] for r in app.db.query("SELECT DISTINCT eff_anime_id FROM release_effective WHERE eff_anime_id IS NOT NULL LIMIT 300")]
    for k, aid in enumerate(ids):
        lib.set_rating([aid], rng.choice([3, 5, 7, 8, 9, 10]))
    rec = app.recommender()
    for n in (100, 1000):
        t = time.perf_counter()
        res = rec.run(RecParams(count=n, seed=1))
        print(f"recommend {n}: {time.perf_counter() - t:.2f}s ({len(res.items)} items)")
    t = time.perf_counter()
    from animehound.library import EntryFilter
    rows = lib.entries(EntryFilter())
    print(f"library listing: {time.perf_counter() - t:.2f}s ({len(rows)} entries)")
    try:
        import resource
        print(f"peak RSS: {resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024:.0f} MiB")
    except ImportError:
        pass
    if not a.keep:
        app.db.close()
        shutil.rmtree(work)
    else:
        print(f"kept {work}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
