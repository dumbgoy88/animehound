"""Guided first-run setup (terminal). The GUI has an equivalent wizard.

Defaults preserve existing data: the first scan never moves, renames or
deletes anything, and organization is only *planned* for review.
"""

from __future__ import annotations

import os

from rich.console import Console
from rich.prompt import Confirm, Prompt

from ..config import TorrentClientConfig, save_secrets


def _ask_dir(con: Console, msg: str, default: str | None = None, must_exist: bool = True) -> str | None:
    while True:
        p = Prompt.ask(msg, default=default or "")
        if not p:
            return None
        p = os.path.abspath(os.path.expanduser(p))
        if not must_exist or os.path.isdir(p):
            return p
        con.print(f"[red]{p} is not a directory[/red]")


def run_setup(app, con: Console) -> int:
    s = app.settings
    con.rule("[bold magenta]AnimeHound setup[/bold magenta] 🐕")
    con.print("Nothing on disk is moved, renamed or deleted during setup. Scanning is read-only.\n")

    # 1. source directories
    roots = []
    con.print("[bold]Step 1 — directories to scan.[/bold] For each one, choose its kind:\n"
              "  [cyan]torrent[/cyan]  downloads a torrent client may still seed → never moved/renamed; "
              "organized with hardlinks (no extra space)\n"
              "  [cyan]media[/cyan]    a plain video collection not used by a torrent client → moving is allowed "
              "if you choose it\n"
              "  [cyan]incoming[/cyan] a download inbox → like torrent, and the optional watcher checks it for new "
              "downloads\n")
    while True:
        p = _ask_dir(con, "Directory to scan (press Enter on an empty line when done; saved roots are kept)")
        if not p:
            break
        kind = Prompt.ask("  kind of directory (Enter = torrent)", choices=["torrent", "media", "incoming"], default="torrent")
        roots.append((p, kind))
    # 2. destination
    dest = _ask_dir(con, "Dedicated anime library directory (destination; empty to skip)",
                    s.organization.destination, must_exist=False)
    if dest:
        if not os.path.isdir(dest) and Confirm.ask(f"Create {dest}?", default=True):
            os.makedirs(dest, exist_ok=True)
        s.organization.destination = dest
    # 3. torrent client
    if Confirm.ask("Connect a torrent client (read-only) now?" +
                   (f" (already configured: {", ".join(c.name for c in s.torrent_clients)})" if s.torrent_clients else ""),
                   default=False):
        kind = Prompt.ask("client", choices=["qbittorrent", "transmission", "deluge", "rtorrent"], default="qbittorrent")
        url = Prompt.ask("URL", default={"qbittorrent": "http://127.0.0.1:8080",
                                         "transmission": "http://127.0.0.1:9091/transmission/rpc",
                                         "deluge": "http://127.0.0.1:8112",
                                         "rtorrent": "http://127.0.0.1/RPC2"}[kind])
        user = Prompt.ask("username (empty for none)", default="") or None
        pw = Prompt.ask("password (stored in secrets.toml, 0600)", password=True, default="")
        name = kind
        s.torrent_clients = [c for c in s.torrent_clients if c.name != name] + [
            TorrentClientConfig(name=name, kind=kind, url=url, username=user)]
        if pw:
            sec = app.secrets
            sec.setdefault("torrent_clients", {})[name] = {"password": pw}
            save_secrets(sec, app.paths)
    # 4. organization method
    s.organization.template = Prompt.ask(
        "Organization layout", choices=["preserve", "title", "franchise", "format", "era", "season"],
        default=s.organization.template if s.organization.template in ("preserve", "title", "franchise", "format", "era", "season") else "title")
    s.organization.strategy = Prompt.ask(
        "File operation", choices=["auto", "hardlink", "reflink", "copy", "symlink", "catalog"],
        default=s.organization.strategy if s.organization.strategy != "move" else "auto")
    # 5. language
    s.title_language = Prompt.ask("Preferred title language", choices=["romaji", "english", "japanese"],
                                  default=s.title_language)
    # 6. classification rules
    s.classification.include_donghua = Confirm.ask("Treat Chinese animation (donghua) as anime?",
                                                       default=s.classification.include_donghua)
    s.classification.include_korean = Confirm.ask("Treat Korean animation as anime?",
                                                      default=s.classification.include_korean)
    s.classification.include_anime_inspired_western = Confirm.ask(
        "Treat anime-inspired Western animation as anime?", default=s.classification.include_anime_inspired_western)
    # 7. providers
    s.providers.offline_only = not Confirm.ask(
        "Allow online metadata lookups (AniList/Jikan; IDs and normalized titles only)?",
        default=not s.providers.offline_only)
    s.first_run_complete = True
    app.save_settings()

    # 8. catalog + scan
    con.print("\nImporting the offline anime catalog (manami-project, ODbL)…")
    app.ensure_catalog()
    sc = app.scanner()
    for p, kind in roots:
        sc.add_root(p, kind)
    if dest:
        sc.add_root(dest, "library")
    if roots:
        from rich.progress import BarColumn, Progress, TextColumn, TimeElapsedColumn
        con.print(f"Scanning (read-only). Watch details live in another terminal: [bold]animehound logs -f[/bold]")
        with Progress(TextColumn("{task.description}"), BarColumn(), TextColumn("{task.completed}/{task.total}"),
                      TimeElapsedColumn(), console=con) as prog:
            task = prog.add_task("Scanning", total=None)
            _, st = sc.scan(progress=lambda i, n, name: prog.update(task, completed=i, total=n,
                                                                     description=f"Scanning {name[:40]}"))
        con.print(f"Scan: {st.releases_seen} releases; {st.by_class}")
    # 9-11. review + preview
    n = app.db.scalar("SELECT count(*) FROM releases WHERE review_state='needs_review'")
    con.print(f"\n{n} releases need review → [bold]animehound review[/bold] or the TUI/GUI review screen.")
    if dest and roots:
        con.print("Preview the organization plan (dry run): [bold]animehound organize --dry-run[/bold]")
    con.print("Then rate/tag in [bold]animehound-tui[/bold] and run [bold]animehound recommend[/bold]. Have fun! 🐾")
    return 0
