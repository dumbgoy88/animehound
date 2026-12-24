"""Command-line interface.

Commands that change files require an explicit plan id *and* confirmation
(``--yes`` for non-interactive use). Scanning and planning never modify
media.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import threading
import time
from pathlib import Path

from rich.console import Console
from rich.progress import BarColumn, Progress, TextColumn, TimeElapsedColumn
from rich.table import Table

from ..core import App, env_display_available, setup_logging

from ..termsafe import harden as _harden_terminal

_harden_terminal()   # untrusted names must not carry raw escape sequences to the terminal
con = Console()
err = Console(stderr=True)


def human(n: float | int | None) -> str:
    if n is None:
        return "-"
    n = float(n)
    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if abs(n) < 1024 or unit == "TiB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return str(n)


def confirm(msg: str, assume_yes: bool) -> bool:
    if assume_yes:
        return True
    if not sys.stdin.isatty():
        err.print("[red]Refusing: confirmation required (use --yes for non-interactive runs).[/red]")
        return False
    return con.input(f"{msg} [y/N] ").strip().lower() in ("y", "yes")


# ---------------------------------------------------------------- commands

def cmd_doctor(app: App, a) -> int:
    from ..fsops import read_mounts
    from ..library.media import ffprobe_available
    t = Table(title="AnimeHound doctor", show_lines=False)
    t.add_column("Check")
    t.add_column("Status")
    t.add_row("Python", sys.version.split()[0])
    import sqlite3
    t.add_row("SQLite", f"{sqlite3.sqlite_version} (FTS5 ok)")
    t.add_row("Config", str(app.paths.config_file))
    t.add_row("Database", f"{app.paths.db_file} ({human(app.paths.db_file.stat().st_size) if app.paths.db_file.exists() else 'new'})")
    t.add_row("Catalog", f"{app.db.scalar('SELECT count(*) FROM anime')} entries "
                         f"(offline db {app.db.kv_get('catalog.offline_db.last_update', 'not imported')})")
    t.add_row("ffprobe", "found" if ffprobe_available() else "[yellow]missing (pacman -S ffmpeg)[/yellow]")
    import shutil
    t.add_row("mpv", "found" if shutil.which("mpv") else "not found")
    for r in app.scanner().roots():
        from ..scanner import root_available
        ok, why = root_available(r["path"], r["device_id"])
        t.add_row(f"root [{r['kind']}]", f"{r['path']} — {'[green]ok[/green]' if ok else f'[red]{why}[/red]'}")
    for c in app.settings.torrent_clients:
        t.add_row(f"torrent client {c.name}", c.kind + (" (disabled)" if not c.enabled else ""))
    t.add_row("GUI display", "available" if env_display_available() else "none (TUI/CLI only)")
    rec = app.db.kv_get("recovery.last_messages")
    if rec:
        t.add_row("crash recovery", "; ".join(rec)[:200])
    t.add_row("mounts", str(len(read_mounts())))
    con.print(t)
    return 0


def cmd_catalog(app: App, a) -> int:
    if a.action == "update":
        with Progress(TextColumn("{task.description}"), BarColumn(), TimeElapsedColumn(), console=con) as p:
            task = p.add_task("Importing offline anime database", total=None)
            stats = app.update_catalog(progress=lambda i, n: p.update(task, completed=i, total=n), source=a.file)
        con.print(stats)
    elif a.action == "details":
        con.print(app.update_details(a.file, progress=lambda m: con.print(f"[dim]{m}…[/dim]")))
    elif a.action == "info":
        from ..recommend import fans
        model = fans.load(app.db)
        con.print({"entries": app.db.scalar("SELECT count(*) FROM anime"),
                   "details": app.db.kv_get("catalog.details") or "not imported (animehound catalog details)",
                   "fan_model": f"{model.n} titles, built {model.built_at}" if model else
                   "not installed (scripts/build_fan_model.py)",
                   "offline_db": app.db.kv_get("catalog.offline_db.last_update"),
                   "license": app.db.kv_get("catalog.offline_db.license"),
                   "enriched_anilist": app.db.scalar("SELECT count(*) FROM anime_enrichment WHERE provider='anilist' "
                                                     "AND status='ok'"),
                   "with_popularity": app.db.scalar("SELECT count(*) FROM anime WHERE popularity IS NOT NULL"),
                   "community_edges": app.db.scalar("SELECT count(*) FROM anime_recs")})
    elif a.action == "search":
        t = Table("id", "title", "year", "format", "score")
        for r in app.library.search_catalog(" ".join(a.query)):
            t.add_row(str(r["id"]), r["title"], str(r["year"] or ""), r["format"] or "", f"{r['score']:.2f}")
        con.print(t)
    return 0


def cmd_limits(app: App, a) -> int:
    """List or switch everything that can leave results out (limits.py, LIMITS.md)."""
    from ..limits import BY_NAME, LIMITS, state, switch
    if a.action != "list":
        names = [x.name for x in LIMITS if x.off] if a.names == ["all"] else a.names
        unknown = [n for n in names if n not in BY_NAME]
        if unknown or not names:
            err.print(f"which one? {', '.join(unknown) + ' is not a limit. ' if unknown else ''}See: animehound limits", markup=False)
            return 2
        for n in names:
            if switch(app.settings, n, a.action == "on"):
                con.print(f"{n}: {a.action}" + (f" ({BY_NAME[n].note})" if BY_NAME[n].note else ""), markup=False)
            else:
                err.print(f"{n} has no switch: {BY_NAME[n].fixed}", markup=False)
        app.save_settings()
        return 0
    t = Table("limit", "now", "leaves out")
    colors = {"on": "yellow", "off": "green", "custom": "cyan"}
    for x in LIMITS:
        s = state(app.settings, x)
        t.add_row(x.name, f"[{colors.get(s, 'dim')}]{s}[/]", x.what + (f" ({x.fixed})" if x.fixed else ""))
    con.print(t)
    con.print("turn one off with: animehound limits off NAME   (or: off all, on NAME)")
    return 0


def cmd_manga(app: App, a) -> int:
    """The manga catalog and reading list (everything else: animehound --manga recommend, library, rate...)."""
    m = app if app.medium == "manga" else App(paths=app.paths, recover=False, medium="manga")
    if a.action == "update":
        from ..manga.catalog import download_dump, import_dump
        if a.file:
            path, date = Path(a.file), ""
        else:
            with Progress(TextColumn("{task.description}"), BarColumn(), TimeElapsedColumn(), console=con) as p:
                task = p.add_task("Downloading the MangaBaka catalog", total=None)
                path, date = download_dump(app.paths.cache_dir / "mangabaka",
                                           lambda d, n: p.update(task, completed=d, total=n))
        con.print(import_dump(m.db, path, date=date, limits=app.settings.limits, progress=lambda s: con.print(f"[dim]{s}…[/dim]")))
        if not a.file:
            path.unlink(missing_ok=True)
        return 0
    if not m.catalog_ready():
        err.print("no manga catalog yet: animehound manga update")
        return 1
    if a.action == "import":
        if not a.file:
            err.print("which backup? animehound manga import FILE.tachibk")
            return 2
        from ..manga.backup import import_reading, read_backup
        r = import_reading(m.db, read_backup(a.file))
        con.print(f"{r['series']} series on your reading list {r['by_status']}")
        if r["unmatched"]:
            con.print("not recognised: " + "; ".join(r["unmatched"]), markup=False)
        return 0
    con.print({"catalog": m.db.kv_get("catalog.manga"), "reading_list": m.db.scalar("SELECT count(*) FROM user_anime"),
               "chapters_read": m.db.scalar("SELECT sum(episodes_watched) FROM user_anime")})
    return 0


def cmd_backtest(app: App, a) -> int:
    from ..recommend.backtest import backtest
    con.print("Hiding each title you love, with everything related to it, and looking up where it ranks…")
    b = backtest(app.recommender(), limit=a.limit)
    if not b.ranks:
        con.print("nothing to test yet: rate a few titles 8 or higher")
        return 1
    n = len(b.ranks)
    con.print(f"{n} titles against a catalog of {b.pool:,}: median place {b.median:,}")
    for k in (20, 50, 100, 250, 1000):
        con.print(f"  in the top {k:<5}{b.hits(k):>3} of {n}")
    if a.verbose or a.all:
        for rank, title in b.ranks:
            con.print(f"{rank:>7,}  {title}", markup=False)
    return 0


def cmd_roots(app: App, a) -> int:
    sc = app.scanner()
    if a.action == "add":
        for p in a.paths:
            rid = sc.add_root(p, a.kind)
            con.print(f"added root {rid}: {os.path.abspath(p)} ({a.kind})")
    elif a.action == "remove":
        sc.remove_root(a.id)
        con.print("removed (database only; files untouched)")
    else:
        t = Table("id", "kind", "path", "enabled", "last available")
        for r in sc.roots():
            t.add_row(str(r["id"]), r["kind"], r["path"], "yes" if r["enabled"] else "no",
                      time.strftime("%Y-%m-%d %H:%M", time.localtime(r["last_available"])) if r["last_available"] else "-")
        con.print(t)
    return 0


def cmd_scan(app: App, a) -> int:
    if not app.catalog_ready():
        con.print("Catalog empty — importing the offline anime database first…")
        app.ensure_catalog()
    sc = app.scanner()
    if a.paths:
        for p in a.paths:
            sc.add_root(p, a.kind)
    if not sc.roots():
        err.print("No library roots configured. Use: animehound scan PATH  (or: animehound roots add PATH)")
        return 2
    if app.settings.torrent_clients:
        rep = app.torrents().sync()
        if not a.quiet:
            con.print(f"torrent clients: {rep}")
    cancel = threading.Event()
    ids = [r["id"] for r in sc.roots() if not a.paths or r["path"] in {os.path.abspath(p).rstrip('/') for p in a.paths}]
    try:
        if a.quiet:
            sid, stats = sc.scan(ids, cancel=cancel, force=a.force)
        else:
            with Progress(TextColumn("{task.description}"), BarColumn(), TextColumn("{task.completed}/{task.total}"),
                          TimeElapsedColumn(), console=con) as p:
                task = p.add_task("Scanning", total=None)
                sid, stats = sc.scan(ids, cancel=cancel, force=a.force,
                                     progress=lambda i, n, name: p.update(task, completed=i, total=n,
                                                                          description=f"Scanning {name[:40]}"))
    except KeyboardInterrupt:
        cancel.set()
        err.print("cancelled — resume with: animehound scan --resume")
        return 130
    if app.settings.torrent_clients:
        app.torrents().link_releases()
    if not a.quiet:
        con.print(f"scan #{sid}: {stats.releases_seen} releases ({stats.releases_new} new, "
                  f"{stats.releases_changed} changed, {stats.releases_unchanged} unchanged, "
                  f"{stats.releases_missing} gone)")
        con.print("by class: " + ", ".join(f"{k}={v}" for k, v in sorted(stats.by_class.items())))
        for u in stats.roots_unavailable:
            con.print(f"[yellow]unavailable root: {u} (entries kept, marked unavailable)[/yellow]")
        n = app.db.scalar("SELECT count(*) FROM releases WHERE review_state='needs_review'")
        if n:
            con.print(f"{n} release(s) need review: animehound review")
    return 0


def cmd_review(app: App, a) -> int:
    lib = app.library
    if a.confirm_all_probable:
        rows = lib.review_queue(classes=["probable"])
        lib.confirm_releases([r["id"] for r in rows])
        con.print(f"confirmed {len(rows)} probable releases")
        return 0
    if a.set_anime is not None:
        lib.correct_release(a.release, anime_id=a.set_anime)
    elif a.set_class:
        lib.correct_release(a.release, cls=a.set_class)
    elif a.confirm:
        lib.confirm_releases(a.release)
    if a.release:
        con.print("updated")
        return 0
    rows = lib.review_queue(classes=a.classes or None, states=("needs_review",) if not a.all else ())
    t = Table("id", "class", "conf", "release", "match", "reasons")
    for r in rows[: a.limit]:
        t.add_row(str(r["id"]), r["eff_class"], f"{r['auto_confidence']:.2f}", r["name"][:60],
                  f"{r['anime_title'] or '-'} ({r['anime_year'] or '?'})", "; ".join(r["reasons"][:2])[:80])
    con.print(t)
    con.print(f"{len(rows)} shown. Fix with: animehound review --release ID --set-anime ANIME_ID | "
              f"--set-class non_anime | --confirm")
    return 0


def cmd_organize(app: App, a) -> int:
    from ..organize.planner import PlanOptions
    org = app.organizer()
    if a.apply:
        if a.plan_id is None:
            err.print("--apply requires --plan-id (generate one with --dry-run)")
            return 2
        s = org.summary(a.plan_id)
        if a.approve_safe:
            con.print(f"approved {org.approve(a.plan_id, safe_only=True)} safe items")
        if a.approve_all:
            con.print(f"approved {org.approve(a.plan_id)} items (including copies/moves)")
        n = app.db.scalar("SELECT count(*) FROM plan_items WHERE plan_id=? AND status='approved'", (a.plan_id,))
        ops = {r[0]: r[1] for r in app.db.query("SELECT operation, count(*) FROM plan_items WHERE plan_id=? AND "
                                                 "status='approved' GROUP BY 1", (a.plan_id,))}
        extra = app.db.scalar("SELECT sum(extra_bytes) FROM plan_items WHERE plan_id=? AND status='approved'",
                              (a.plan_id,))
        if not n:
            err.print("Nothing approved. Use --approve-safe (hardlinks/reflinks/symlinks) or --approve-all.")
            return 1
        con.print(f"Plan {a.plan_id}: {n} approved operations {ops}; additional storage {human(extra)}")
        if not confirm("Apply these filesystem operations?", a.yes):
            return 1
        with Progress(TextColumn("{task.description}"), BarColumn(), TextColumn("{task.completed}/{task.total}"),
                      console=con) as p:
            task = p.add_task("Applying", total=n)
            res = org.apply(a.plan_id, progress=lambda i, t, s: p.update(task, completed=i, total=t),
                            log=lambda m: con.print(m))
        con.print(res)
        con.print(f"Undo with: animehound rollback --plan-id {a.plan_id}")
        return 0 if res["failed"] == 0 else 1
    dest = a.dest or app.settings.organization.destination
    if not dest:
        err.print("No destination. Use --dest /path/to/Anime (or set it in settings).")
        return 2
    opts = PlanOptions(destination=dest, template=a.template or app.settings.organization.template,
                       strategy=a.strategy or app.settings.organization.strategy,
                       rename_files=a.rename, naming_convention=a.naming or app.settings.organization.naming_convention,
                       include_classes=["anime", "probable"] if a.include_probable else ["anime"],
                       verify_hash=a.verify_hash,
                       probable_min_confidence=app.settings.organization.probable_min_confidence)
    pid = org.create_plan(opts)
    items = org.items(pid)
    s = org.summary(pid)
    t = Table("id", "op", "status", "source", "→ destination", "notes", show_lines=False)
    shown = 0
    for it in items:
        if shown >= a.limit:
            break
        notes = "; ".join(json.loads(it["warnings"] or "[]") + ([it["conflict"]] if it["conflict"] else []))
        t.add_row(str(it["id"]), it["operation"], it["status"], it["source_path"][-60:],
                  os.path.relpath(it["dest_path"], dest) if it["dest_path"] else "-", notes[:70])
        shown += 1
    con.print(t)
    con.print(f"[bold]Plan {pid}[/bold] (dry run, nothing changed): {s['files']} files in {s['releases']} releases, "
              f"{human(s['bytes'])}; ops {s['by_op']}; additional storage {human(s['extra_bytes'])}; "
              f"conflicts {s['conflicts']}; blocked {s['blocked']}; seeding affected {s['seeding_affected']}")
    for w in s.get("warnings", []):
        con.print(f"[yellow]{w}[/yellow]")
    if a.manifest:
        Path(a.manifest).write_text(json.dumps({"plan": pid, "summary": s, "items": items}, indent=2, default=str))
        con.print(f"manifest written to {a.manifest}")
    con.print(f"Apply safe operations: animehound organize --apply --plan-id {pid} --approve-safe")
    return 0


def cmd_operations(app: App, a) -> int:
    if a.plan_id:
        t = Table("id", "op", "state", "source", "dest", "error")
        for r in app.db.query("SELECT * FROM op_journal WHERE plan_id=? ORDER BY id", (a.plan_id,)):
            t.add_row(str(r["id"]), r["op"], r["state"], (r["source"] or "")[-50:], r["dest"][-50:], (r["error"] or "")[:40])
        con.print(t)
        return 0
    t = Table("plan", "created", "status", "destination", "strategy", "items", "done", "failed")
    for r in app.db.query("SELECT p.*, (SELECT count(*) FROM plan_items i WHERE i.plan_id=p.id) n, "
                          "(SELECT count(*) FROM plan_items i WHERE i.plan_id=p.id AND status='done') d, "
                          "(SELECT count(*) FROM plan_items i WHERE i.plan_id=p.id AND status='failed') f "
                          "FROM plans p ORDER BY id DESC LIMIT ?", (a.limit,)):
        t.add_row(str(r["id"]), time.strftime("%Y-%m-%d %H:%M", time.localtime(r["created_at"])), r["status"],
                  r["destination"], r["strategy"], str(r["n"]), str(r["d"]), str(r["f"]))
    con.print(t)
    return 0


def cmd_rollback(app: App, a) -> int:
    from ..fsops import rollback
    if a.plan_id is None and a.batch is None:
        err.print("specify --plan-id or --batch")
        return 2
    preview = rollback(app.db, plan_id=a.plan_id, batch=a.batch, dry_run=True)
    for m in preview.messages[:50]:
        con.print("  " + m)
    con.print(f"{preview.rolled_back} operations can be undone, {preview.failed} cannot (left untouched).")
    if not preview.rolled_back or not confirm("Undo these operations?", a.yes):
        return 1
    res = rollback(app.db, plan_id=a.plan_id, batch=a.batch)
    con.print(f"rolled back {res.rolled_back}, failed {res.failed}")
    if a.plan_id:
        app.db.execute("UPDATE plans SET status='rolled_back' WHERE id=?", (a.plan_id,))
        app.db.execute("UPDATE plan_items SET status='rolled_back' WHERE plan_id=? AND status='done'", (a.plan_id,))
    app.organizer().refresh_media_ignores(log=lambda m: con.print(m))
    return 0 if res.failed == 0 else 1


def cmd_plex(app: App, a) -> int:
    """Connect to a Plex server and bring in what you watched there (read-only towards Plex)."""
    from ..plex import PlexClient, PlexError
    if app.medium != "anime":
        err.print("Plex history is for anime; run it without --manga")
        return 2
    try:
        if a.action == "connect":
            from ..config import save_secrets
            url = (a.url or app.settings.plex.url).rstrip("/")
            if a.token_stdin:
                token = sys.stdin.readline().strip()
            else:
                import getpass
                con.print("In Plex Web, open one episode, then ⋯ → Get Info → View XML. The token is the text after "
                          "X-Plex-Token= in the address bar.", markup=False)
                token = getpass.getpass("Plex token (not shown): ").strip()
            with PlexClient(url, token) as p:
                n = len(p.get("/library/sections").get("Directory") or [])
            app.settings.plex.url = url
            app.save_settings()
            sec = app.secrets
            sec["plex"] = {"token": token}
            save_secrets(sec, app.paths)
            con.print(f"connected to Plex ({n} libraries). Next: animehound plex sync --dry-run", markup=False)
            return 0
        r = app.sync_plex(dry_run=a.dry_run)
    except PlexError as e:
        err.print(str(e), markup=False)
        return 1
    if r.new:
        t = Table("anime", "new episodes")
        for i, eps in sorted(r.new.items(), key=lambda x: r.titles[x[0]].casefold()):
            t.add_row(r.titles[i], ", ".join(f"{e:g}" for e in sorted(eps)))
        con.print(t)
    for i, stars in r.ratings.items():
        con.print(f"rating {stars:g}: {r.titles[i]}", markup=False)
    con.print(("would bring in: " if a.dry_run else "brought in: ") + r.summary() + (f" ({r.known} known already)" if r.known else ""),
              markup=False)
    for shows, why in ((r.unsure, "not a confirmed anime match yet; confirm it in Review and sync again"),
                       (r.no_episode, "specials, or a season that can't be told apart"),
                       (r.unknown_file, "the file is not in a folder AnimeHound scans"),
                       (r.gone, "no longer in Plex"),
                       (r.not_anime, "not anime")):
        if shows:
            con.print(f"left out, {why}: " + ", ".join(f"{s} ({n})" for s, n in shows.most_common()), markup=False)
    if r.backup:
        con.print(f"your database as it was before: {r.backup}", markup=False)
    return 0


def cmd_plexignore(app: App, a) -> int:
    """Show or refresh the managed .plexignore blocks; --add/--remove change which
    folders AnimeHound maintains."""
    from ..config import save_settings
    from ..organize.plexignore import refresh
    org_s = app.settings.organization
    changed = False
    for d in a.add or []:
        d = os.path.normpath(os.path.abspath(os.path.expanduser(d)))
        if not os.path.isdir(d):
            err.print(f"not a folder: {d}")
            return 2
        if d not in org_s.plexignore_dirs:
            org_s.plexignore_dirs.append(d)
            changed = True
    for d in a.remove or []:
        d = os.path.normpath(os.path.abspath(os.path.expanduser(d)))
        if d in org_s.plexignore_dirs:
            org_s.plexignore_dirs.remove(d)
            changed = True
            con.print(f"no longer maintained: {d}/.plexignore (the file is left as it is; delete the "
                      "AnimeHound block yourself if you want it gone)")
    if changed:
        save_settings(app.settings, app.paths)
    if not org_s.plexignore_dirs:
        con.print("No folders configured. Add your Plex library folder: animehound plexignore --add /path")
        return 0
    for r in refresh(app.db, app.settings, dry_run=a.dry_run):
        if r.error:
            err.print(f"[red]{r.path}: {r.error}[/red]")
            continue
        state = "would change" if a.dry_run and (r.added or r.removed) else (
            "updated" if r.written else "unchanged")
        con.print(f"[bold]{r.path}[/bold]: {len(r.entries)} hidden; {state} (+{len(r.added)} −{len(r.removed)})")
        for e in r.added[:a.limit]:
            con.print(f"  [green]+ {e}[/green]")
        for e in r.removed[:a.limit]:
            con.print(f"  [red]− {e}[/red]")
    return 0


def cmd_duplicates(app: App, a) -> int:
    from ..library.collection import Duplicates
    d = Duplicates(app.db)
    groups = d.logical()
    con.print(f"[bold]Same anime in multiple releases ({len(groups)})[/bold]")
    for g in groups[: a.limit]:
        con.print(f"• {g.title}")
        for r in d.compare([x["id"] for x in g.releases]):
            con.print(f"    {r['name'][:70]}  {r['resolution'] or '?'} {r['video_codec'] or ''} {r['source'] or ''} "
                      f"{human(r['size'])} eps={r['episode_count']}")
    hl = d.hardlink_groups()
    con.print(f"[bold]Hardlinked paths (one physical copy each): {len(hl)}[/bold]")
    if a.physical:
        ident = d.identical_files(full_hash=a.full_hash)
        con.print(f"[bold]Physically duplicated files: {len(ident)} groups, "
                  f"{human(sum(g.reclaimable_bytes for g in ident))} reclaimable[/bold]")
        for g in ident[: a.limit]:
            con.print("  " + " | ".join(f["path"] for f in g.files))
    con.print("Nothing was deleted. Duplicate cleanup is a separate, explicitly approved workflow.")
    return 0


def cmd_rate(app: App, a) -> int:
    lib = app.library
    ids = a.anime
    if a.rating is not None:
        lib.set_rating(ids, a.rating)
    if a.status:
        lib.set_status(ids, a.status)
    if a.favorite:
        lib.set_favorite(ids, True)
    for t in a.tag or []:
        neg = t.startswith("-")
        tid = lib.create_tag(t.lstrip("-+"))
        lib.tag(ids, tid, -1 if neg else 1)
    for k in a.feedback or []:
        for i in ids:
            lib.feedback(i, k)
    con.print(f"updated {len(ids)} anime")
    return 0


def cmd_library(app: App, a) -> int:
    from ..library import EntryFilter
    rows = app.library.entries(EntryFilter(text=a.search, status=a.status, sort=a.sort, limit=a.limit,
                                           owned=True if a.owned else None))
    t = Table("id", "title", "year", "fmt", "eps", "status", "rating", "★", "releases")
    for r in rows:
        t.add_row(str(r["id"]), r["title"][:50], str(r["year"] or ""), r["format"] or "", str(r["episodes"] or ""),
                  r["status"] or "", f"{r['rating']:g}" if r["rating"] is not None else "", "★" if r["favorite"] else "",
                  str(r["n_releases"] or 0))
    con.print(t)
    return 0


def cmd_recommend(app: App, a) -> int:
    from ..recommend.engine import RecParams
    if a.preset:
        row = app.db.one("SELECT params FROM presets WHERE kind='discovery' AND name=?", (a.preset,))
        if not row:
            err.print(f"no preset named {a.preset!r}")
            return 1
        p = RecParams.model_validate_json(row["params"])
        if a.count != 25:
            p.count = a.count
        return _print_recs(app, a, p)
    weights = {}
    for w in a.weight or []:
        k, _, v = w.partition("=")
        weights[k.strip()] = float(v)
    asked = {}
    if a.query:
        from ..recommend.features import load_features
        from ..recommend.query import parse

        def title(name):
            hit = app.library.search_catalog(name, 1)
            return (hit[0]["id"], hit[0]["title"]) if hit and hit[0]["score"] >= 0.8 else None
        req = parse(" ".join(a.query), load_features(app.db).tag_norm_col, title, app.medium,
                    mood_words=app.settings.limits.mood_words)
        asked = dict(req.params)
        if req.seeds:
            asked.update(seed_anime=req.seeds, mode="more_like" if a.mode in ("general", "shelves") else a.mode)
        if req.understood or req.problems:
            con.print(" · ".join(req.understood + req.problems), style="dim", markup=False)
    p = RecParams(mode=a.mode, count=a.count, seed=a.seed, seed_anime=a.like or [], mood_tags=a.mood or [],
                  decades=a.decade or [], obscurity=a.obscurity, formats=a.format or [],
                  year_min=a.year_min, year_max=a.year_max, min_score=a.min_score,
                  include_owned_unwatched=a.include_owned, profiles=a.profile or [], diversity=a.diversity,
                  name=a.name, weights=weights, exclude_tags=a.exclude_tag or [], include_tags=a.include_tag or [], avoid_runs=a.fresh)
    if asked:
        p = p.model_copy(update=asked)
    if a.save_preset:
        app.db.execute("INSERT INTO presets(kind, name, params) VALUES ('discovery', ?, ?) ON CONFLICT(kind, name) "
                       "DO UPDATE SET params=excluded.params", (a.save_preset, p.model_dump_json()))
        con.print(f"saved preset {a.save_preset!r}")
    return _print_recs(app, a, p)


def _print_recs(app: App, a, p) -> int:
    res = app.recommender().run(p)
    if a.json:
        print(json.dumps({"run_id": res.run_id, "note": res.note, "items": res.items}, ensure_ascii=False, indent=1))
        return 0
    from rich.markup import escape
    shelf = None
    for it in res.items:
        ex = it["explanation"]
        if ex.get("shelf") and ex["shelf"] != shelf:
            shelf = ex["shelf"]
            con.print(f"\n[bold magenta]{escape(shelf)}[/bold magenta]")
        fit = f"fit {ex['match']}% · " if ex.get("match") else ""
        con.print(f"[bold]{it['rank']:>4}. {escape(it['title'])}[/bold] ({it['year'] or '?'}, {it['format']}) "
                  f"[dim]{fit}id {it['anime_id']}[/dim]")
        for r in ex["reasons"][:3]:
            con.print(f"        • {escape(r)}")
        if a.verbose and ex["mismatches"]:
            con.print(f"        [yellow]⚠ {escape('; '.join(ex['mismatches']))}[/yellow]")
    if res.note:
        con.print(f"[yellow]{escape(res.note)}[/yellow]")
    con.print(f"[dim]run #{res.run_id}. Fit is a heuristic score, not a probability. "
              f"Review quickly in the TUI: animehound-tui[/dim]")
    return 0


def cmd_collections(app: App, a) -> int:
    from ..library.collection import SmartCollections
    sc = SmartCollections(app.db)
    cols = sc.list()
    if not a.name:
        for c in cols:
            con.print(f"{c['id']:>3}  {c['name']}{'' if c['builtin'] else '  (custom)'}")
        return 0
    c = next((c for c in cols if c["name"].lower() == a.name.lower() or str(c["id"]) == a.name), None)
    if not c:
        err.print("no such collection")
        return 1
    for r in sc.evaluate(c["id"]):
        con.print(f"• {r.get('title')} ({r.get('year') or '?'})")
    return 0


def cmd_rules(app: App, a) -> int:
    lib = app.library
    if a.action == "add":
        if not a.level or not a.pattern:
            err.print("--level and --pattern required")
            return 2
        rid = lib.add_rule(a.level, a.pattern, a.rule_action)
        app.scanner().reclassify()
        con.print(f"rule {rid} added; releases reclassified")
    elif a.action == "remove":
        lib.delete_rule(a.id)
        app.scanner().reclassify()
        con.print("removed")
    else:
        t = Table("id", "level", "pattern", "action")
        for r in lib.rules():
            t.add_row(str(r["id"]), r["level"], r["pattern"], r["action"])
        con.print(t)
    return 0


def cmd_tags(app: App, a) -> int:
    lib = app.library
    x = a.args
    byname = {t["name"].lower(): t for t in lib.tags("personal")}

    def tid(name):
        t = byname.get(name.lower())
        if not t:
            raise ValueError(f"no personal tag {name!r}")
        return t["id"]
    if a.action == "starter":
        lib.ensure_starter_tags()
    elif a.action == "add":
        for n in x:
            lib.create_tag(n)
    elif a.action == "rename":
        lib.rename_tag(tid(x[0]), x[1])
    elif a.action == "merge":
        lib.merge_tags(tid(x[0]), tid(x[1]))
    elif a.action == "delete":
        lib.delete_tag(tid(x[0]))
    elif a.action == "weight":
        lib.set_tag_props(tid(x[0]), weight=float(x[1]))
    elif a.action == "group":
        lib.set_tag_props(tid(x[0]), group=x[1])
    t = Table("tag", "group", "weight", "uses")
    for r in lib.tags("personal"):
        t.add_row(r["name"], r["group_name"] or "", f"{r['weight']:g}", str(r["uses"]))
    con.print(t)
    return 0


def cmd_export(app: App, a) -> int:
    from ..exports.service import export
    out = export(app, a.what, a.format, a.output, run_id=a.run_id, plan_id=a.plan_id)
    con.print(f"wrote {out}")
    return 0


def cmd_import(app: App, a) -> int:
    from ..exports.service import import_list
    n = import_list(app, a.file, a.format)
    con.print(f"imported {n} entries")
    return 0


def cmd_enrich(app: App, a) -> int:
    from ..providers.manager import ProviderManager
    pm = ProviderManager(app.db, app.settings)
    if a.relevant:
        con.print("Enriching your library, rated titles and recent recommendations (rate limited)…")
        con.print(pm.enrich_relevant(limit=a.limit or 500, force=a.force))
        return 0
    ids = a.anime or [r[0] for r in app.db.query(
        "SELECT DISTINCT a FROM (SELECT eff_anime_id a FROM release_effective WHERE eff_anime_id IS NOT NULL "
        "UNION SELECT anime_id FROM user_anime)")]
    con.print(pm.enrich(ids[: a.limit] if a.limit else ids, force=a.force))
    return 0


def cmd_torrents(app: App, a) -> int:
    tm = app.torrents()
    if a.action == "sync":
        con.print(tm.sync())
    elif a.action == "list":
        t = Table("client", "name", "state", "progress", "content path")
        for r in app.db.query("SELECT * FROM torrents ORDER BY name LIMIT ?", (a.limit,)):
            t.add_row(r["client"], r["name"][:50], r["state"], f"{r['progress']:.0%}", r["content_path"][-50:])
        con.print(t)
    elif a.action == "add-client":
        from ..config import TorrentClientConfig, save_secrets
        app.settings.torrent_clients.append(TorrentClientConfig(name=a.name, kind=a.kind, url=a.url,
                                                                username=a.username))
        app.save_settings()
        if a.password_stdin:
            sec = app.secrets
            sec.setdefault("torrent_clients", {})[a.name] = {"password": sys.stdin.readline().rstrip("\n")}
            save_secrets(sec, app.paths)
        con.print(f"added client {a.name}; test with: animehound torrents sync")
    return 0


def cmd_profiles(app: App, a) -> int:
    from ..recommend.engine import refresh_clusters
    if a.refresh:
        for c in refresh_clusters(app.db):
            con.print(f"[bold]{c['name']}[/bold] ({c['size']}): {', '.join(c['members'])}")
    t = Table("id", "name", "kind")
    for r in app.db.query("SELECT id, name, kind FROM taste_profiles ORDER BY kind, name"):
        t.add_row(str(r["id"]), r["name"], r["kind"])
    con.print(t)
    return 0


def cmd_completeness(app: App, a) -> int:
    from ..library.collection import franchise_gaps, incomplete_series
    for c in incomplete_series(app.db)[: a.limit]:
        miss = c["missing"] or c["possibly_missing"]
        label = "missing" if c["confident"] else "possibly missing"
        con.print(f"• {c['title']}: {c['present']}/{c['expected']} — {label}: "
                  f"{', '.join(str(int(m)) for m in miss[:20])}{'…' if len(miss) > 20 else ''}"
                  + (f" [dim]({'; '.join(c['notes'])})[/dim]" if c["notes"] else ""))
    if a.franchises:
        for g in franchise_gaps(app.db)[: a.limit]:
            con.print(f"[bold]{g['have'][0]}[/bold] franchise — not owned: "
                      + ", ".join(f"{m['title']} ({m['year'] or '?'} {m['format']})" for m in g["missing"][:8]))
    return 0


def cmd_watch(app: App, a) -> int:
    from ..tasks.watcher import Watcher
    w = Watcher(app)
    con.print(f"watching {len(app.scanner().roots())} roots (mode: {app.settings.automation_mode}); Ctrl+C to stop")
    try:
        w.run_forever(interval=a.interval, once=a.once, log=lambda m: con.print(m))
    except KeyboardInterrupt:
        pass
    return 0


def cmd_backup(app: App, a) -> int:
    from ..db import backup_db, restore_db
    if a.restore:
        if not confirm(f"Restore database from {a.restore}? (current DB is kept as a backup)", a.yes):
            return 1
        restore_db(a.restore, app.paths)
        con.print("restored")
    else:
        con.print(f"backup written: {backup_db(app.db, app.paths)}")
    return 0


def cmd_probe(app: App, a) -> int:
    from ..library.media import ffprobe_available, probe_files
    if not ffprobe_available():
        err.print("ffprobe not found (sudo pacman -S ffmpeg)")
        return 1
    with Progress(console=con) as p:
        t = p.add_task("ffprobe", total=None)
        n = probe_files(app.db, progress=lambda i, n: p.update(t, completed=i, total=n))
    con.print(f"inspected {n} files")
    return 0


def cmd_play(app: App, a) -> int:
    from ..library.media import PlayerSession, episode_files, mark_watched_by_path, next_unwatched
    files = episode_files(app.db, a.anime, include_extras=a.extras)
    if a.list:
        for f in files:
            ep = "extra" if f["is_extra"] else (f"{f['episode']:g}" if f["episode"] is not None else "?")
            con.print(f"{ep:>6} {'✓' if f['watched'] else ' '} {f['path']}", markup=False, highlight=False)
        return 0
    if a.episode is not None:
        pick = [f for f in files if not f["is_extra"] and f["episode"] == a.episode]
        if a.to_end and pick:
            i = files.index(pick[0])
            pick = [f for f in files[i:] if not f["is_extra"]]
    else:
        nxt = next_unwatched(app.db, a.anime)
        pick = [nxt] if nxt else []
    if not pick:
        err.print("no matching playable file (see: animehound play ID --list)")
        return 1
    PlayerSession(app.settings, on_watched=lambda p: mark_watched_by_path(app.db, p)).play([f["path"] for f in pick])
    con.print(f"playing {len(pick)} file(s): {pick[0]['path']}")
    return 0


def cmd_setup(app: App, a) -> int:
    from .setup import run_setup
    return run_setup(app, con)


def cmd_nyaa(app: App, a) -> int:
    from ..downloads import Downloads
    d = Downloads(app)
    res = d.nyaa_search(" ".join(a.query))
    if a.send is not None:
        if not 1 <= a.send <= len(res):
            err.print("no such result number")
            return 1
        r = res[a.send - 1]
        if not confirm(f"Send to torrent client: {r.title} ({r.size_text})?", a.yes):
            return 1
        res = d.send_to_client(r)
        con.print(res.describe(r.title).replace(" (ctrl+d)", " (animehound downloads)"))
        return 0 if res.status != "failed" else 1
    t = Table("#", "site", "title", "size", "S", "L", "date")
    for i, r in enumerate(res[: a.limit], 1):
        t.add_row(str(i), r.site, r.title, r.size_text, str(r.seeders), str(r.leechers),
                  time.strftime("%Y-%m-%d", time.localtime(r.published)) if r.published else "",
                  style="green" if r.trusted else None)
    con.print(t)
    con.print("send one to your torrent client with: animehound nyaa QUERY --send N")
    return 0


def cmd_downloads(app: App, a) -> int:
    from rich.markup import escape

    from ..downloads import Downloads, human_size
    d = Downloads(app)
    if a.remove:
        for did in a.remove:
            con.print(f"#{did}: " + ("removed from the list" if d.remove(did) else "not a waiting or failed torrent"))
        return 0
    if a.retry is not None:
        results = d.retry(a.retry or None)
        if not results:
            con.print("nothing waiting")
        for r in results:
            con.print(f"#{r.id}: {r.status}" + (f" to {r.client}" if r.status == "sent" else f" ({r.message})"))
        return 0 if all(r.status == "sent" for r in results) else 1
    t = Table("#", "via", "status", "size", "title", "info")
    colors = {"sent": "green", "done": "green", "failed": "red", "waiting": "yellow", "cancelled": "dim"}
    for r in d.list(a.limit):
        t.add_row(str(r["id"]), r["source"], f"[{colors.get(r['status'], 'yellow')}]{r['status']}[/]",
                  human_size(r["total"]) if r["total"] else "", escape(r["title"]), escape((r["message"] or "")[:60]))
    con.print(t)
    if d.waiting():
        con.print("waiting torrents go out automatically while the TUI/GUI is open; or: animehound downloads --retry")
    return 0


def cmd_xdcc(app: App, a) -> int:
    from ..downloads import Downloads, human_size, xdcc
    d = Downloads(app)
    packs, errors = d.xdcc_search(" ".join(a.query))
    for k, v in errors.items():
        err.print(f"[yellow]{k}: {v}[/yellow]")
    if a.get is not None:
        if not 1 <= a.get <= len(packs):
            err.print("no such result number")
            return 1
        p = packs[a.get - 1]
        dest = d.xdcc_dir()
        if not confirm(f"Download {p.name} from {p.bot} #{p.pack} on {p.network} into {dest}?", a.yes):
            return 1
        with Progress(TextColumn("{task.description}"), BarColumn(), TextColumn("{task.percentage:>5.1f}%"),
                      console=con) as prog:
            task = prog.add_task("connecting", total=p.size or None)

            def upd(status, received, total, msg):
                prog.update(task, completed=received, total=total or None, description=f"{status}: {msg[:50]}")
            path = xdcc.XdccDownload(p, dest, nick=app.settings.downloads.irc_nick, progress=upd).run()
        con.print(f"saved {path}")
        return 0
    t = Table("#", "file", "size", "bot", "pack", "network", "via")
    for i, p in enumerate(packs[: a.limit], 1):
        t.add_row(str(i), p.name, p.size_text or human_size(p.size), p.bot, f"#{p.pack}", p.network, p.source)
    con.print(t)
    con.print("download one with: animehound xdcc QUERY --get N")
    return 0


def cmd_logs(app: App, a) -> int:
    """Show (and optionally follow) the activity log."""
    path = app.paths.log_dir / "animehound.log"
    if a.path:
        print(path)
        return 0
    levels = ["DEBUG", "INFO", "WARNING", "ERROR"]
    min_lvl = levels.index(a.level.upper())

    def show(line: str) -> None:
        parts = line.split(None, 3)
        lvl = parts[2] if len(parts) > 2 else "INFO"
        if lvl in levels and levels.index(lvl) < min_lvl:
            return
        if a.grep and a.grep.lower() not in line.lower():
            return
        style = {"WARNING": "yellow", "ERROR": "red"}.get(lvl)
        con.print(line.rstrip("\n"), style=style, markup=False, highlight=False)

    if not path.exists():
        con.print(f"no log yet at {path}")
        if not a.follow:
            return 0
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch()
    with path.open(encoding="utf-8", errors="replace") as fh:
        lines = fh.readlines()
        for line in lines[-a.lines:]:
            show(line)
        if not a.follow:
            return 0
        con.print(f"[dim]-- following {path} (Ctrl+C to stop) --[/dim]")
        ino = os.fstat(fh.fileno()).st_ino
        try:
            while True:
                line = fh.readline()
                if line:
                    show(line)
                    continue
                time.sleep(0.3)
                try:  # log rotation: reopen the new file
                    if os.stat(path).st_ino != ino:
                        fh.close()
                        fh = path.open(encoding="utf-8", errors="replace")
                        ino = os.fstat(fh.fileno()).st_ino
                except FileNotFoundError:
                    pass
        except KeyboardInterrupt:
            return 0


def cmd_embed(app: App, a) -> int:
    from ..ai import build_embeddings
    if not app.settings.ai.enabled:
        err.print("AI features are disabled. Enable them in settings (ai.enabled = true) and point ai.endpoint "
                  "at an OpenAI-compatible server, e.g. Ollama: http://127.0.0.1:11434/v1")
        return 1
    with Progress(console=con) as p:
        t = p.add_task("embedding", total=None)
        n = build_embeddings(app, progress=lambda i, n: p.update(t, completed=i, total=n))
    con.print(f"embedded {n} titles with {app.settings.ai.embedding_model}; the recommender now uses semantic "
              "similarity automatically")
    return 0


def cmd_ai(app: App, a) -> int:
    from ..ai import AIClient, nl_query
    q = " ".join(a.query)
    res = nl_query(app, q, use_llm=not a.no_llm)
    con.print(f"[dim]interpreted as: {res['params']}[/dim]")
    for it in res["items"][:a.limit]:
        con.print(f"• {it['title']} ({it.get('year') or '?'}, {it.get('format')})"
                  + (f" — {it['explanation']['reasons'][0]}" if it.get("explanation") else ""))
    if res.get("note"):
        con.print(f"[yellow]{res['note']}[/yellow]")
    return 0


# ---------------------------------------------------------------- parser

# LIMITS-RESULTS[list-length]: commands print the first 25 to 100 rows; --limit changes that
def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="animehound", description="Anime library manager and discovery engine")
    p.add_argument("-v", "--verbose", action="store_true")
    p.add_argument("--manga", action="store_true", help="work on the manga catalog and reading list (recommend, library, rate, ...)")
    sub = p.add_subparsers(dest="cmd")

    s = sub.add_parser("doctor", help="check environment and configuration")
    s.set_defaults(fn=cmd_doctor)
    s = sub.add_parser("setup", help="guided first-run setup")
    s.set_defaults(fn=cmd_setup)

    s = sub.add_parser("catalog", help="offline catalog management")
    s.add_argument("action", choices=["update", "details", "info", "search"])
    s.add_argument("query", nargs="*")
    s.add_argument("--file", help="import from a local anime-offline-database JSON (or, for details, a folder with the "
                                  "dataset's CSV files) instead of downloading")
    s.set_defaults(fn=cmd_catalog)

    s = sub.add_parser("limits", help="everything that can leave results out, and switches for it")
    s.add_argument("action", choices=["list", "off", "on"], nargs="?", default="list")
    s.add_argument("names", nargs="*", metavar="NAME", help="limit names, or: all")
    s.set_defaults(fn=cmd_limits)

    s = sub.add_parser("manga", help="manga catalog and reading list; other commands work on it with --manga")
    s.add_argument("action", choices=["update", "import", "info"], nargs="?", default="info")
    s.add_argument("file", nargs="?", help="import: a Mihon / Tachiyomi / Suwayomi backup (.tachibk); update: a MangaBaka series.sqlite")
    s.set_defaults(fn=cmd_manga)

    s = sub.add_parser("backtest", help="how well do the recommendations know you? (hides titles you love and looks for them)")
    s.add_argument("--limit", type=int, default=60)
    s.add_argument("--all", action="store_true", help="list every title with its place")
    s.set_defaults(fn=cmd_backtest)

    s = sub.add_parser("roots", help="manage library roots")
    s.add_argument("action", choices=["list", "add", "remove"], nargs="?", default="list")
    s.add_argument("paths", nargs="*")
    s.add_argument("--kind", default="torrent", choices=["torrent", "media", "incoming", "library"])
    s.add_argument("--id", type=int)
    s.set_defaults(fn=cmd_roots)

    s = sub.add_parser("scan", help="scan library roots (read-only)")
    s.add_argument("paths", nargs="*", help="optional roots to add and scan")
    s.add_argument("--kind", default="torrent", choices=["torrent", "media", "incoming", "library"])
    s.add_argument("--all", action="store_true", help="scan all roots (default)")
    s.add_argument("--force", action="store_true", help="re-classify unchanged releases too")
    s.add_argument("--quiet", action="store_true")
    s.set_defaults(fn=cmd_scan)

    s = sub.add_parser("review", help="classification review queue")
    s.add_argument("--release", type=int, nargs="*", default=[])
    s.add_argument("--set-anime", type=int)
    s.add_argument("--set-class", choices=["anime", "non_anime", "ignored", "uncertain"])
    s.add_argument("--confirm", action="store_true")
    s.add_argument("--confirm-all-probable", action="store_true")
    s.add_argument("--classes", nargs="*")
    s.add_argument("--all", action="store_true")
    s.add_argument("--limit", type=int, default=100)
    s.set_defaults(fn=cmd_review)

    s = sub.add_parser("organize", help="plan (dry run) or apply library organization")
    g = s.add_mutually_exclusive_group()
    g.add_argument("--dry-run", action="store_true", default=True)
    g.add_argument("--apply", action="store_true")
    s.add_argument("--plan-id", type=int)
    s.add_argument("--dest")
    s.add_argument("--template", help="preset (preserve/title/franchise/format/era/season) or template string")
    s.add_argument("--strategy", choices=["auto", "hardlink", "reflink", "copy", "symlink", "move", "catalog", "relocate"])
    s.add_argument("--rename", action="store_true")
    s.add_argument("--naming", choices=["plain", "jellyfin", "plex", "kodi"])
    s.add_argument("--include-probable", action="store_true")
    s.add_argument("--verify-hash", action="store_true")
    s.add_argument("--approve-safe", action="store_true")
    s.add_argument("--approve-all", action="store_true")
    s.add_argument("--manifest", help="write the plan manifest JSON here")
    s.add_argument("--limit", type=int, default=60)
    s.add_argument("-y", "--yes", action="store_true")
    s.set_defaults(fn=cmd_organize)

    s = sub.add_parser("operations", help="operation history")
    s.add_argument("--plan-id", type=int)
    s.add_argument("--limit", type=int, default=30)
    s.set_defaults(fn=cmd_operations)

    s = sub.add_parser("rollback", help="undo applied operations (verified)")
    s.add_argument("--plan-id", type=int)
    s.add_argument("--batch")
    s.add_argument("-y", "--yes", action="store_true")
    s.set_defaults(fn=cmd_rollback)

    s = sub.add_parser("plex", help="bring in what you watched and rated in Plex (Plex itself is never changed)")
    s.add_argument("action", choices=["connect", "sync"])
    s.add_argument("--url", help="address of the server (default http://127.0.0.1:32400)")
    s.add_argument("--token-stdin", action="store_true", help="connect: read the token from standard input")
    s.add_argument("--dry-run", action="store_true", help="sync: show what would be brought in without saving it")
    s.set_defaults(fn=cmd_plex)

    s = sub.add_parser("plexignore", help="hide organized anime's raw downloads from a media server library "
                                          "rooted at the torrent folder (managed .plexignore block)")
    s.add_argument("--add", action="append", metavar="DIR", help="maintain DIR/.plexignore (a Plex library folder)")
    s.add_argument("--remove", action="append", metavar="DIR", help="stop maintaining DIR/.plexignore")
    s.add_argument("--dry-run", action="store_true", help="show what would change without writing")
    s.add_argument("--limit", type=int, default=40, help="list at most this many added/removed entries")
    s.set_defaults(fn=cmd_plexignore)

    s = sub.add_parser("duplicates", help="duplicate releases and files (report only)")
    s.add_argument("--physical", action="store_true", help="also look for physically duplicated files")
    s.add_argument("--full-hash", action="store_true")
    s.add_argument("--limit", type=int, default=50)
    s.set_defaults(fn=cmd_duplicates)

    s = sub.add_parser("library", help="list library entries")
    s.add_argument("--search")
    s.add_argument("--status")
    s.add_argument("--owned", action="store_true")
    s.add_argument("--sort", default="title")
    s.add_argument("--limit", type=int, default=100)
    s.set_defaults(fn=cmd_library)

    s = sub.add_parser("rate", help="rate / tag / give feedback")
    s.add_argument("anime", type=int, nargs="+")
    s.add_argument("--rating", type=float)
    s.add_argument("--status", choices=["watching", "completed", "on_hold", "dropped", "plan_to_watch"])
    s.add_argument("--favorite", action="store_true")
    s.add_argument("--tag", action="append", help="personal tag; prefix with - for negative")
    s.add_argument("--feedback", action="append")
    s.set_defaults(fn=cmd_rate)

    s = sub.add_parser("recommend", help="generate recommendations")
    s.add_argument("query", nargs="*", help="filters in plain words: \"cozy, 90s, no mecha\", \"like Nichijou\", \"movie 8+\"")
    s.add_argument("--mode", default="general", choices=["general", "more_like", "combined", "hidden_gems", "retro",
                                                         "obscure_ova", "deep_cuts", "staff", "mood", "experimental",
                                                         "roulette", "contrasting", "rediscover", "complete",
                                                         "shelves", "time_machine", "taste_gaps", "seen_sweep"])
    s.add_argument("-n", "--count", type=int, default=25)
    s.add_argument("--seed", type=int)
    s.add_argument("--like", type=int, nargs="*", help="anime ids for more_like/combined")
    s.add_argument("--mood", nargs="*")
    s.add_argument("--decade", type=int, nargs="*")
    s.add_argument("--format", nargs="*")
    s.add_argument("--profile", type=int, nargs="*")
    s.add_argument("--obscurity", default="any", choices=["any", "mainstream", "less_mainstream", "hidden_gems",
                                                          "obscure", "deep_cuts", "extremely_obscure"])
    s.add_argument("--year-min", type=int)
    s.add_argument("--year-max", type=int)
    s.add_argument("--min-score", type=float)
    s.add_argument("--diversity", type=float, default=0.35)
    s.add_argument("--fresh", type=int, nargs="?", const=1, default=0, metavar="N",
                   help="don't repeat anything shown in the last N runs (default 1)")
    s.add_argument("--include-owned", action="store_true")
    s.add_argument("--name")
    s.add_argument("--weight", action="append", help="override a signal weight, e.g. --weight community=1.5 "
                                                     "(tag_affinity similar_liked community staff era format reception "
                                                     "obscurity_fit semantic cluster negative)")
    s.add_argument("--include-tag", action="append")
    s.add_argument("--exclude-tag", action="append")
    s.add_argument("--save-preset")
    s.add_argument("--preset")
    s.add_argument("--json", action="store_true")
    s.set_defaults(fn=cmd_recommend)

    s = sub.add_parser("collections", help="smart collections")
    s.add_argument("name", nargs="?")
    s.set_defaults(fn=cmd_collections)

    s = sub.add_parser("rules", help="permanent classification rules")
    s.add_argument("action", choices=["list", "add", "remove"], nargs="?", default="list")
    s.add_argument("--level", choices=["file", "directory", "title", "franchise", "glob", "regex", "category"])
    s.add_argument("--pattern")
    s.add_argument("--rule-action", default="exclude", choices=["exclude", "force_anime", "force_non_anime"])
    s.add_argument("--id", type=int)
    s.set_defaults(fn=cmd_rules)

    s = sub.add_parser("tags", help="personal tag management")
    s.add_argument("action", choices=["list", "add", "rename", "merge", "delete", "weight", "group", "starter"],
                   nargs="?", default="list")
    s.add_argument("args", nargs="*")
    s.set_defaults(fn=cmd_tags)

    s = sub.add_parser("profiles", help="taste profiles / clusters")
    s.add_argument("--refresh", action="store_true")
    s.set_defaults(fn=cmd_profiles)

    s = sub.add_parser("completeness", help="missing episodes and franchise gaps")
    s.add_argument("--franchises", action="store_true")
    s.add_argument("--limit", type=int, default=100)
    s.set_defaults(fn=cmd_completeness)

    s = sub.add_parser("export", help="export data")
    s.add_argument("what", choices=["library", "recommendations", "plan", "operations", "duplicates", "missing",
                                    "collections", "backup", "mal", "anilist"])
    s.add_argument("--format", default="csv", choices=["csv", "json", "md", "txt", "html", "xml"])
    s.add_argument("-o", "--output")
    s.add_argument("--run-id", type=int)
    s.add_argument("--plan-id", type=int)
    s.set_defaults(fn=cmd_export)

    s = sub.add_parser("import", help="import an anime list (MAL XML / AniList JSON)")
    s.add_argument("file")
    s.add_argument("--format", choices=["mal", "anilist"], required=True)
    s.set_defaults(fn=cmd_import)

    s = sub.add_parser("enrich", help="fetch metadata from online providers")
    s.add_argument("--anime", type=int, nargs="*")
    s.add_argument("--relevant", action="store_true",
                   help="library + rated + recent recommendation candidates (never the whole catalog)")
    s.add_argument("--limit", type=int)
    s.add_argument("--force", action="store_true")
    s.set_defaults(fn=cmd_enrich)

    s = sub.add_parser("torrents", help="torrent client integration")
    s.add_argument("action", choices=["sync", "list", "add-client"])
    s.add_argument("--name")
    s.add_argument("--kind", choices=["qbittorrent", "transmission", "deluge", "rtorrent"])
    s.add_argument("--url")
    s.add_argument("--username")
    s.add_argument("--password-stdin", action="store_true")
    s.add_argument("--limit", type=int, default=100)
    s.set_defaults(fn=cmd_torrents)

    s = sub.add_parser("watch", help="watch incoming directories (automation)")
    s.add_argument("--interval", type=int, default=120)
    s.add_argument("--once", action="store_true")
    s.set_defaults(fn=cmd_watch)

    s = sub.add_parser("backup", help="back up or restore the database")
    s.add_argument("--restore")
    s.add_argument("-y", "--yes", action="store_true")
    s.set_defaults(fn=cmd_backup)

    s = sub.add_parser("probe", help="inspect media files with ffprobe (read-only)")
    s.set_defaults(fn=cmd_probe)

    s = sub.add_parser("play", help="play episodes (default: next unwatched)")
    s.add_argument("anime", type=int)
    s.add_argument("--list", action="store_true", help="list playable episodes")
    s.add_argument("--extras", action="store_true", help="include bonus/NCOP files in --list")
    s.add_argument("-e", "--episode", type=float, help="play this episode number")
    s.add_argument("--to-end", action="store_true", help="with --episode: queue the rest as a playlist")
    s.set_defaults(fn=cmd_play)

    s = sub.add_parser("nyaa", help="search nyaa.si (and sukebei.nyaa.si); --send N hands a result to your torrent client")
    s.add_argument("query", nargs="+")
    s.add_argument("--send", type=int)
    s.add_argument("--limit", type=int, default=30)
    s.add_argument("-y", "--yes", action="store_true")
    s.set_defaults(fn=cmd_nyaa)

    s = sub.add_parser("downloads", help="list downloads; torrents picked while the client was closed wait here")
    s.add_argument("--retry", nargs="*", type=int, metavar="ID",
                   help="send waiting torrents now (all, or the given IDs; failed ones too when named)")
    s.add_argument("--remove", nargs="+", type=int, metavar="ID", help="take waiting/failed torrents off the list")
    s.add_argument("--limit", type=int, default=40)
    s.set_defaults(fn=cmd_downloads)
    s = sub.add_parser("xdcc", help="search XDCC packs; --get N downloads one over IRC")
    s.add_argument("query", nargs="+")
    s.add_argument("--get", type=int)
    s.add_argument("--limit", type=int, default=40)
    s.add_argument("-y", "--yes", action="store_true")
    s.set_defaults(fn=cmd_xdcc)

    s = sub.add_parser("logs", help="show / follow the activity log")
    s.add_argument("-f", "--follow", action="store_true", help="keep printing new lines (like tail -f)")
    s.add_argument("-n", "--lines", type=int, default=50)
    s.add_argument("--level", default="info", choices=["debug", "info", "warning", "error"])
    s.add_argument("--grep", help="only lines containing this text")
    s.add_argument("--path", action="store_true", help="just print the log file path")
    s.set_defaults(fn=cmd_logs)

    s = sub.add_parser("embed", help="build text embeddings for semantic similarity (optional local AI)")
    s.set_defaults(fn=cmd_embed)

    s = sub.add_parser("ask", help="natural-language discovery query (optional local AI)")
    s.add_argument("query", nargs="+")
    s.add_argument("--no-llm", action="store_true")
    s.add_argument("--limit", type=int, default=25)
    s.set_defaults(fn=cmd_ai)
    return p


MANGA_COMMANDS = {"recommend", "library", "rate", "tags", "profiles", "backtest", "manga"}


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    a = parser.parse_args(argv)
    app = App(medium="manga") if a.manga else App()
    setup_logging(app.paths, a.verbose)
    if a.manga and a.cmd not in MANGA_COMMANDS:
        err.print(f"--manga works with: {', '.join(sorted(MANGA_COMMANDS))}")
        return 2
    if not a.cmd:
        if env_display_available():
            from ..gui.app import main as gui_main
            return gui_main()
        parser.print_help()
        return 0
    if not app.settings.limits.list_length and getattr(a, "limit", None) and a.cmd not in ("enrich", "backtest") \
            and not any(x == "--limit" or x.startswith("--limit=") for x in (argv if argv is not None else sys.argv[1:])):
        a.limit = 1_000_000
    try:
        return a.fn(app, a) or 0
    except KeyboardInterrupt:
        return 130
    except (ValueError, FileNotFoundError, PermissionError) as e:
        err.print(f"[red]error:[/red] {e}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
