"""AnimeHound TUI (Textual). Keyboard-first; works in any terminal.

Global keys: 1-8 switch screens, ? help, q quit. Lists use j/k, g/G (home/end),
space to select, and act on the selection (or the cursor row when nothing
is selected).
"""

from __future__ import annotations

import json
import logging
import os
import threading
import time
import webbrowser
from typing import Iterable

from rich.text import Text
from textual import on, work
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen, Screen
from textual.suggester import Suggester
from textual.widgets import (Button, DataTable, Footer, Header, Input, Label, Markdown, ProgressBar, RichLog,
                             Select, Static, TabbedContent, TabPane)

from ..core import App as Core
from ..termsafe import harden as _harden_terminal
from .mascot import EmptyState, Megawan, cover_placeholder, update_empty_state
from .theme import CSS, LAV, MINT, MUTED, PEACH, PINK, RATING_COLORS, SKY

_harden_terminal()   # untrusted names must not carry raw escape sequences to the terminal

CoverImage = None
_log = logging.getLogger("animehound.tui")
if os.environ.get("ANIMEHOUND_TUI_TEXT_ONLY") != "1":
    try:  # optional terminal graphics (Kitty TGP / Sixel / unicode half-cells fallback)
        from textual_image import renderable as _probe  # noqa: F401 - probe terminal before App starts
        if os.environ.get("ANIMEHOUND_TUI_COVERS") == "halfcell":  # plain-text covers (any terminal, screenshots)
            from textual_image.widget import HalfcellImage as CoverImage
        else:
            from textual_image.widget import Image as CoverImage
    except Exception:  # pragma: no cover - optional dependency
        CoverImage = None

# moods App.megawan() may send; the mascot widget maps each to an expression
MASCOT_MOODS = ("default", "idle", "sleep", "scanning", "searching", "match", "rare", "no_results", "duplicate",
                "error", "offline", "empty", "recommend", "backlog", "organized", "favorite", "loading", "night")

HELP = """
# AnimeHound keys

**Global**: `M` manga mode · `C` update the anime catalog · `1`/`F1` Dashboard · `2`/`F2` Library · `3`/`F3` Review · `4`/`F4` Organize · `5`/`F5` Discover · `6`/`F6` Duplicates · `7`/`F7` History · `8`/`F8` Search · `?` help · `ctrl+p` command palette (every action, Megawan toggles) · `q` quit


**Lists**: `j/k` move · `g/G` or `home/end` top/bottom · `space` select · `ctrl+a` select all visible · `/` search · `esc` clear selection
`tab` jump between list and right-hand pane · `→` / `←` go to the right pane / back to the list (scroll the pane with arrows/PgUp/PgDn)

**Library**: `r` then `1-9`/`0` rate (0 = 10; `r -` clears) · `f` favourite · `w` completed · `p` plan to watch · `d` dropped
`t` tag selection · `T` negative tag · `x` exclude from training · `enter`/`e` episodes (pick & play) · `o` open folder · `P` play next episode · `y`/`Y` copy title/path
The status and sort pickers (filters: favourites, unrated, not on disk; sort by size on disk…) are remembered

**Episodes window**: `enter` play · `a` play from here (playlist) · `w` toggle watched · `x` show extras/bonus · `esc` close

**Review**: `a` accept verdict · `n` not anime · `i` ignore · `c` change match · `e` exclusion rule for directory

**Organize**: `n` new plan · `A` approve safe (hardlink/reflink/symlink, whole plan) · `Y` approve ALL incl. copies (asks) · `a` approve selected · `r` reject selected
`ctrl+x` apply approved (asks to confirm) · `u` rollback this plan

**Discover**: `y` want to watch · `n` not interested · `v` know it already · `r` + digit know it and rate it (0 = 10) · `m` / `l` more / less like this
`R` new picks · `F` new picks without anything from the last list · `[` / `]` earlier / later lists · `u` undo · `s` skip · `h` hide the franchise · `x` not anime · `o` web page · `D` download
`/` filter in plain words: *cozy, 90s, no mecha, under 13 eps* · *movie 8+* · *hidden gems* · *2005+* · *like Hidamari Sketch* (→ finishes a word)
Titles you leave undecided three times rest for a few weeks, so `R` keeps bringing new ones

**Manga mode** (`M`, and `M` again to leave): the same Discover for manga, and `2` your reading list · `I` import a Mihon / Tachiyomi / Suwayomi backup · `C` get or update the manga catalog
`ctrl+d` downloads & progress

**Search**: type a name, `enter` searches nyaa and XDCC at once; results show as each answers · `ctrl+t` cycles both / nyaa only / XDCC only (remembered)
`enter` on a result gets it (asks first) · `ctrl+f` back to the search box · dimmed rows are ones you already have
Torrents picked while the client is closed wait in `ctrl+d` and go out once it's reachable · there: `a` send all waiting, `r` send selected again, `c` remove

**What can leave results out**: `ctrl+p` and type *limit* to see and switch each limit; `animehound limits` lists them all, LIMITS.md explains them

"Fit" is a heuristic score, not a probability.
"""


DECISION_TEXT = {
    "accepted": "✓ added to your watchlist; won't be recommended again",
    "watchlist": "🔖 saved to your watchlist",
    "rejected": "✗ not interested; won't be recommended again (counts as mild negative feedback)",
    "skipped": "↷ skipped; may show up in a future run",
    "watched": "👁 marked as already watched (completed); rate it in the Library to improve recommendations",
    "hide_franchise": "🚫 whole franchise hidden from future recommendations",
    "more_like": "➕ noted: titles like this get boosted next run (R to re-run)",
    "less_like": "➖ noted: titles like this get pushed down next run",
    "non_anime": "marked as not anime; excluded from recommendations",
}


def rating_meter(v, number: bool = True) -> Text:
    """10-step meter like ████████░░ 8, coloured from red (1) to pink (10)."""
    if v is None:
        return Text("")
    n = max(0, min(10, round(float(v))))
    t = Text("█" * n, style=RATING_COLORS.get(n, ""))
    t.append("░" * (10 - n), style="#665579")
    if number:
        t.append(f" {float(v):g}", style=f"bold {RATING_COLORS.get(n, '')}")
    return t


def rating_compact(v) -> Text:
    """5-cell meter (half blocks for odd values) + number, for table columns."""
    if v is None:
        return Text("")
    n = max(0, min(10, round(float(v))))
    col = RATING_COLORS.get(n, "")
    t = Text("█" * (n // 2) + ("▌" if n % 2 else ""), style=col)
    t.append("░" * (5 - n // 2 - n % 2), style="#665579")
    t.append(f"{float(v):>3g}", style=f"bold {col}")
    return t


def _e(value) -> str:
    """Escape untrusted text (file names, titles, tags, bot messages) for Textual
    markup: "[SubsPlease]" must display literally and "[/]" must not crash."""
    return str(value).replace("[", "\\[")


def _safe_markup(text: str):
    """Markup if it parses, otherwise the plain text (never raise at render time)."""
    from textual.content import Content
    try:
        Content.from_markup(text)
        return text
    except Exception:
        return Text(text)


def _open_url(url: str) -> None:
    """Open in the browser without the browser's output scribbling over the TUI.
    Only web links: never hand xdg-open a file:// or custom-scheme URL."""
    import shutil
    if not url.lower().startswith(("https://", "http://")):
        return
    import subprocess
    exe = shutil.which("xdg-open")
    if exe:
        subprocess.Popen([exe, url], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, start_new_session=True)
    else:
        webbrowser.open(url)


def _pop_label(pct) -> str:
    if pct is None:
        return "?"
    rest = round((1 - pct) * 100)
    return f"top {max(1, rest)}% most popular" if pct >= 0.5 else f"more obscure than {rest}% of the catalog"


def human(n) -> str:
    n = float(n or 0)
    for u in ("B", "K", "M", "G", "T"):
        if n < 1024:
            return f"{n:.0f}{u}" if u == "B" else f"{n:.1f}{u}"
        n /= 1024
    return f"{n:.1f}P"


# ---------------------------------------------------------------- modals

class Confirm(ModalScreen[bool]):
    BINDINGS = [("y", "yes", "Yes"), ("n,escape", "no", "No")]

    def __init__(self, msg: str):
        super().__init__()
        self.msg = msg

    def compose(self) -> ComposeResult:
        with Vertical(classes="modal"):
            yield Static(self.msg)
            with Horizontal():
                yield Button("Yes (y)", id="yes", variant="error")
                yield Button("No (n)", id="no", variant="primary")

    def action_yes(self) -> None:
        self.dismiss(True)

    def action_no(self) -> None:
        self.dismiss(False)

    @on(Button.Pressed)
    def pressed(self, e: Button.Pressed) -> None:
        self.dismiss(e.button.id == "yes")


class Prompt(ModalScreen[str | None]):
    BINDINGS = [("escape", "cancel", "Cancel")]

    def __init__(self, label: str, value: str = "", suggestions: Iterable[str] = ()):
        super().__init__()
        self.label, self.value, self.sugg = label, value, list(suggestions)

    def compose(self) -> ComposeResult:
        with Vertical(classes="modal"):
            yield Label(self.label)
            yield Input(value=self.value, id="inp")
            if self.sugg:
                yield Static("[dim]" + " · ".join(self.sugg[:40]) + "[/dim]")

    def on_mount(self) -> None:
        self.query_one(Input).focus()

    @on(Input.Submitted)
    def done(self, e: Input.Submitted) -> None:
        self.dismiss(e.value.strip() or None)

    def action_cancel(self) -> None:
        self.dismiss(None)


class CatalogPicker(ModalScreen[int | None]):
    """Search the catalog to correct a match."""
    BINDINGS = [("escape", "cancel", "Cancel")]

    def __init__(self, core: Core, query: str):
        super().__init__()
        self.core, self.q = core, query

    def compose(self) -> ComposeResult:
        with Vertical(classes="modal"):
            yield Label("Search catalog (enter to search, select a row with enter)")
            yield Input(value=self.q, id="q")
            yield RowTable(id="res", cursor_type="row")

    def on_mount(self) -> None:
        t = self.query_one(DataTable)
        t.add_columns("id", "title", "year", "format", "score")
        self.search(self.q)
        self.query_one(Input).focus()

    def search(self, q: str) -> None:
        t = self.query_one(DataTable)
        t.clear()
        for r in self.core.library.search_catalog(q, limit=25):
            t.add_row(str(r["id"]), r["title"], str(r["year"] or ""), r["format"] or "", f"{r['score']:.2f}",
                      key=str(r["id"]))

    @on(Input.Submitted)
    def submitted(self, e: Input.Submitted) -> None:
        self.search(e.value)
        self.query_one(DataTable).focus()

    @on(DataTable.RowSelected)
    def chosen(self, e: DataTable.RowSelected) -> None:
        self.dismiss(int(e.row_key.value))

    def action_cancel(self) -> None:
        self.dismiss(None)


class EpisodePicker(ModalScreen):
    """Choose what to play. enter = play this · a = play from here to the end ·
    w = toggle watched · x = show/hide extras · esc = close."""
    BINDINGS = [Binding("escape,q", "close", "Close"), Binding("a", "play_from", "Play from here"),
                Binding("w", "toggle_watched", "Watched"), Binding("x", "toggle_extras", "Extras"),
                Binding("j", "down", show=False), Binding("k", "up", show=False)]

    def __init__(self, core: Core, anime_id: int, title: str):
        super().__init__()
        self.core, self.anime_id, self.title_ = core, anime_id, title
        self.show_extras = False

    def compose(self) -> ComposeResult:
        with Vertical(classes="modal", id="ep-modal"):
            yield Static(f"[b {PINK}]{self.title_}[/]  [dim]enter play · a play from here (playlist) · "
                         f"w watched · x extras · esc close[/dim]")
            yield RowTable(cursor_type="row", zebra_stripes=True, id="ep-table")

    def on_mount(self) -> None:
        self.query_one("#ep-modal").styles.width = "90%"
        t = self.query_one(DataTable)
        t.add_columns("ep", "✓", "file", "release")
        self.reload()
        t.focus()

    def reload(self) -> None:
        from ..library.media import episode_files, next_unwatched
        self.files = episode_files(self.core.db, self.anime_id, include_extras=self.show_extras)
        t = self.query_one(DataTable)
        cur = t.cursor_row
        t.clear()
        for i, f in enumerate(self.files):
            ep = "extra" if f["is_extra"] else (f"{f['episode']:g}" if f["episode"] is not None else "?")
            if f.get("season") == 0 and not f["is_extra"]:
                ep = f"SP{ep}"
            elif f.get("season") and f["season"] > 1 and not f["is_extra"]:
                ep = f"S{f['season']}E{ep}"
            t.add_row(Text(ep, style=LAV if f["is_extra"] else ""), "✓" if f["watched"] else "",
                      os.path.basename(f["path"])[:80], f["release"][:40], key=str(i))
        if self.files:
            nxt = next_unwatched(self.core.db, self.anime_id)
            idx = next((i for i, f in enumerate(self.files) if nxt and f["id"] == nxt["id"]), 0)
            t.move_cursor(row=cur if cur and cur < len(self.files) else idx)

    def _current(self) -> int | None:
        t = self.query_one(DataTable)
        return t.cursor_row if self.files and 0 <= t.cursor_row < len(self.files) else None

    def _play(self, files: list[dict]) -> None:
        from ..library.media import PlayerSession, mark_watched_by_path
        core = self.core
        paths = core.paths

        def watched(path):
            c = Core(paths=paths, recover=False)
            mark_watched_by_path(c.db, path)
            c.db.close()
        try:
            PlayerSession(core.settings, on_watched=watched).play([f["path"] for f in files])
            self.app.notify(f"playing {len(files)} file(s); episodes are marked watched after 90%")
        except (OSError, ValueError) as e:
            self.app.notify(str(e), severity="error")

    @on(DataTable.RowSelected)
    def _selected(self, e: DataTable.RowSelected) -> None:
        i = self._current()
        if i is not None:
            self._play([self.files[i]])

    def action_play_from(self) -> None:
        i = self._current()
        if i is not None:
            self._play([f for f in self.files[i:] if f["is_extra"] == self.files[i]["is_extra"]])

    def action_toggle_watched(self) -> None:
        i = self._current()
        if i is None or self.files[i]["is_extra"] or self.files[i]["episode"] is None or self.files[i]["season"] == 0:
            return
        from ..library.media import mark_file
        f = self.files[i]
        if not mark_file(f, self.core.db, not f["watched"]):
            self.app.notify("can't tell which catalog entry this episode belongs to, so it was not marked", severity="warning")
            return
        self.reload()
        self.query_one(DataTable).action_cursor_down()

    def action_toggle_extras(self) -> None:
        self.show_extras = not self.show_extras
        self.reload()

    def action_down(self) -> None:
        self.query_one(DataTable).action_cursor_down()

    def action_up(self) -> None:
        self.query_one(DataTable).action_cursor_up()

    def action_close(self) -> None:
        self.dismiss(None)


class SearchView(Vertical):
    """Search nyaa and XDCC together (or one of them; ctrl+t cycles) and get a
    result with Enter. nyaa results go to the torrent client; XDCC downloads here.
    Used by the Search tab and by the per-show Get dialog."""
    BINDINGS = [Binding("ctrl+t", "cycle_source", "nyaa/XDCC/both"),
                Binding("ctrl+f", "focus_query", "Edit search", show=False)]

    def __init__(self, core: Core, *, query: str = "", anime_id: int | None = None, title: str = "",
                 on_sent=None, autosearch: bool = False, id: str | None = None):
        super().__init__(id=id)
        self.core, self.anime_id, self.title_, self.on_sent = core, anime_id, title, on_sent
        self.initial, self.autosearch = query, autosearch
        self.mode = core.settings.downloads.search_mode
        self.hits: list = []
        self.state: dict[str, str] = {}
        self._gen = 0

    def compose(self) -> ComposeResult:
        yield Static("", classes="search-head")
        yield Input(value=self.initial, placeholder="anime name (Enter to search)", classes="search-q")
        yield PaneTable(cursor_type="row", zebra_stripes=True, classes="search-table")
        yield Static("", classes="search-status")

    def on_mount(self) -> None:
        t = self.query_one(".search-table", DataTable)
        t.add_columns("via", "title", "size", "seeds / bot", "date", "")
        self._head()
        if self.autosearch and self.initial.strip():
            self.action_search()
        else:
            self._status()

    # -- header / status --------------------------------------------------------
    def _head(self) -> None:
        dl = self.core.settings.downloads
        mode = {"both": "nyaa + XDCC", "nyaa": "nyaa only", "xdcc": "XDCC only"}[self.mode]
        client = self.core.settings.torrent_clients[0].name if self.core.settings.torrent_clients else "none configured!"
        from ..downloads import Downloads
        lines = [f"{'[b ' + PINK + ']' + _e(self.title_) + '[/]   ' if self.title_ else ''}"
                 f"searching: [b]{mode}[/b] [dim](ctrl+t switches)[/dim]"]
        if self.mode != "xdcc":
            sites = " + sukebei" if dl.sukebei else ""
            lines.append(f"[dim]nyaa{sites} → your torrent client ({_e(client)}), category '{_e(dl.category or '-')}'[/dim]")
        if self.mode != "nyaa":
            lines.append(f"[dim]XDCC → downloaded over IRC into {_e(Downloads(self.core).xdcc_dir() or '(no folder set)')}[/dim]")
        lines.append("[dim]Enter searches · Enter on a result gets it (asks first) · ctrl+f back to the search box[/dim]")
        self.query_one(".search-head", Static).update("\n".join(lines))

    def _status(self) -> None:
        if not self.state:
            self.query_one(".search-status", Static).update("[dim]type a name and press Enter[/dim]")
            return
        parts = []
        for src in ("nyaa", "xdcc"):
            if src in self.state:
                parts.append(f"{'nyaa' if src == 'nyaa' else 'XDCC'}: {self.state[src]}")
        have = sum(1 for h in self.hits if h.have)
        if have:
            parts.append(f"[dim]{have} you already have (dimmed)[/dim]")
        self.query_one(".search-status", Static).update("   ".join(parts))

    # -- actions ------------------------------------------------------------------
    def action_cycle_source(self) -> None:
        from ..downloads.search import next_mode
        self.mode = next_mode(self.mode)
        self.core.settings.downloads.search_mode = self.mode
        try:
            self.core.save_settings()
        except Exception as e:  # noqa: BLE001 - the toggle still works for this session
            _log.warning("could not save search mode: %s", e)
        self._head()
        if self.query_one(".search-q", Input).value.strip():
            self.action_search()

    def action_focus_query(self) -> None:
        self.query_one(".search-q", Input).focus()

    def focus_default(self) -> None:
        t = self.query_one(".search-table", DataTable)
        (t if t.row_count else self.query_one(".search-q", Input)).focus()

    @on(Input.Submitted, ".search-q")
    def _submitted(self, e: Input.Submitted) -> None:
        e.stop()
        self.action_search()

    def action_search(self) -> None:
        from ..downloads.search import sources_for
        q = self.query_one(".search-q", Input).value.strip()
        if not q:
            return
        self._gen += 1
        self.hits = []
        self.state = {s: "searching…" for s in sources_for(self.mode)}
        self.query_one(".search-table", DataTable).clear()
        self._status()
        res = self.core.settings.downloads.search_resolution
        for src in sources_for(self.mode):
            sq = q
            if src == "xdcc" and res:   # pack names rarely carry the resolution the way torrents do
                sq = " ".join(w for w in q.split() if w.lower() != res.lower()) or q
            self._run(self._gen, src, sq)

    def _run(self, gen: int, src: str, query: str) -> None:
        self.run_worker(lambda: self._one(gen, src, query), thread=True, group=f"search-{src}",
                        exclusive=True, exit_on_error=False)

    def _one(self, gen: int, src: str, query: str) -> None:
        from ..downloads import Downloads
        from ..downloads.search import HaveIndex, run_one, to_hits
        d = Downloads(self.core)
        res, errs = run_one(d, src, query)
        try:
            have = HaveIndex(self.core.db)
        except Exception:  # noqa: BLE001 - marking is a nicety
            have = None
        hits = to_hits(src, res, have)
        self.app.call_from_thread(self._arrived, gen, src, hits, errs)

    def _arrived(self, gen: int, src: str, hits: list, errs: dict) -> None:
        if gen != self._gen:
            return      # an older search finished late
        err = "  ".join(f"[yellow]{_e(k)}: {_e(v[:80])}[/]" for k, v in errs.items())
        self.state[src] = f"{len(hits)} results" + (f" {err}" if err else "")
        order = {"nyaa": 0, "xdcc": 1}
        self.hits = sorted(self.hits + hits, key=lambda h: order[h.source])
        t = self.query_one(".search-table", DataTable)
        cur = t.cursor_row if t.row_count else 0
        had_focus = t.has_focus
        t.clear()
        for i, h in enumerate(self.hits):
            date = time.strftime("%Y-%m-%d", time.localtime(h.published)) if h.published else ""
            style = "#666666" if h.have else (MINT if h.good else ("#888888" if h.weak else ""))
            tag = "have" if h.have else ("trusted" if h.good else ("remake" if getattr(h.item, "remake", False) else ""))
            label = getattr(h.item, "site", "nyaa") if h.source == "nyaa" else "XDCC"
            t.add_row(Text(label, style=PINK if h.source == "nyaa" else LAV),
                      Text(h.title[:110], style=style), h.size_text, h.info, date, tag, key=str(i))
        if t.row_count:
            t.move_cursor(row=min(cur, t.row_count - 1))
            if not had_focus and not self.query_one(".search-q", Input).has_focus:
                t.focus()
            elif self.query_one(".search-q", Input).has_focus and not any(
                    v == "searching…" for v in self.state.values()):
                t.focus()
        if not any(v == "searching…" for v in self.state.values()):
            if self.hits:
                self.app.megawan("match", count=len(self.hits), have=sum(1 for h in self.hits if h.have))
            else:
                self.app.megawan("no_results")
        self._status()

    @on(DataTable.RowSelected, ".search-table")
    def _pick(self, e: DataTable.RowSelected) -> None:
        e.stop()
        i = int(e.row_key.value)
        if i >= len(self.hits):
            return
        h = self.hits[i]
        from ..downloads import Downloads, human_size
        d = Downloads(self.core)
        r = h.item
        have = "\n\n[You seem to have this already.]" if h.have else ""
        if h.source == "nyaa":
            msg = (f"Send to your torrent client?\n\n{r.title}\n{r.size_text} · {r.seeders} seeders"
                   f"\n\nsave to: {d.default_save_path() or '(client default)'}{have}")
        else:
            msg = (f"Download over XDCC?\n\n{r.name}\n{r.size_text or human_size(r.size)} from bot {r.bot} "
                   f"(pack #{r.pack}) on {r.network} {' '.join(r.channels)}\n\nsave to: {d.xdcc_dir()}\n"
                   f"Keep AnimeHound open until it finishes (progress: ctrl+d).{have}")

        def go(ok: bool | None) -> None:
            if ok:
                self._get(h)
        self.app.push_screen(Confirm(msg), go)

    def _get(self, h) -> None:
        from ..downloads import Downloads
        d = Downloads(self.core)
        r = h.item
        try:
            if h.source == "nyaa":
                res = d.send_to_client(r, self.anime_id)
                if res.status == "sent":
                    self.app.notify(res.describe(r.title[:80]), title="Torrent added", timeout=6)
                else:
                    self.app.notify(res.describe(r.title[:80]), title="Not sent yet",
                                    severity="warning", timeout=10)
            else:
                app = self.app

                def upd(did, status, received, total, message):
                    if status in ("done", "failed", "cancelled", "queued"):
                        sev = "error" if status == "failed" else "information"
                        app.call_from_thread(app.notify, f"{status}: {message[:120]}", title=f"XDCC #{did}",
                                             severity=sev, timeout=8)
                did = d.start_xdcc(r, self.anime_id, on_update=upd)
                self.app.notify(f"XDCC #{did} started: {r.name[:80]} (ctrl+d shows progress)", timeout=6)
        except Exception as e:
            self.app.notify(str(e), severity="error", timeout=10)
            return
        if self.on_sent:
            self.on_sent()


class GetScreen(ModalScreen):
    """Find a release for one show (nyaa → torrent client, XDCC → downloaded here)."""
    BINDINGS = [Binding("escape", "close", "Close")]

    def __init__(self, core: Core, anime_id: int | None, title: str, on_sent=None):
        super().__init__()
        self.core, self.anime_id, self.title_, self.on_sent = core, anime_id, title, on_sent

    def compose(self) -> ComposeResult:
        from ..downloads import nyaa
        with Vertical(classes="modal", id="get-modal"):
            yield SearchView(self.core, query=nyaa.default_query(self.title_, self.core.settings.downloads.search_resolution),
                             anime_id=self.anime_id, title=self.title_, on_sent=self.on_sent, autosearch=True)

    def on_mount(self) -> None:
        m = self.query_one("#get-modal")
        m.styles.width = "95%"
        m.styles.height = "90%"
        self.query_one(SearchView).focus_default()

    def action_close(self) -> None:
        self.dismiss(None)


class SearchPane(Vertical):
    """Search tab: find anime you already know by name."""

    def compose(self) -> ComposeResult:
        yield SearchView(self.app.core, id="search-view")

    def focus_default(self) -> None:
        self.query_one(SearchView).action_focus_query()


class DownloadsScreen(ModalScreen):
    BINDINGS = [Binding("escape,q", "close", "Close"), Binding("c", "cancel_dl", "Cancel / remove"),
                Binding("r", "retry", "Send again"), Binding("a", "retry_all", "Send all waiting")]

    def compose(self) -> ComposeResult:
        with Vertical(classes="modal", id="dl-modal"):
            yield Static("[b]Downloads[/b]  [dim]r send selected torrent again · a send all waiting · "
                         "c cancel XDCC / remove a waiting torrent · esc close[/dim]")
            yield Static("", id="dl-waiting")
            yield RowTable(cursor_type="row", zebra_stripes=True, id="dl-table")

    def on_mount(self) -> None:
        m = self.query_one("#dl-modal")
        m.styles.width = "95%"
        t = self.query_one(DataTable)
        t.add_columns("#", "via", "status", "progress", "title", "info")
        self.refresh_rows()
        self.set_interval(1.0, self.refresh_rows)
        t.focus()

    def refresh_rows(self) -> None:
        from ..downloads import Downloads, human_size
        t = self.query_one(DataTable)
        cur = t.cursor_row
        t.clear()
        for r in Downloads(self.app.core).list(200):
            pct = ""
            if r["total"] and r["source"] == "xdcc":
                frac = min(1.0, (r["received"] or 0) / r["total"])
                bar = "█" * int(frac * 20) + "░" * (20 - int(frac * 20))
                pct = f"{bar} {frac:5.1%} {human_size(r['received'])}/{human_size(r['total'])}"
            elif r["source"] == "nyaa":
                pct = {"sent": "in torrent client", "waiting": "not sent yet",
                       "failed": "not sent"}.get(r["status"], "")
            color = {"done": MINT, "sent": MINT, "failed": "red", "cancelled": "#888888"}.get(r["status"], PEACH)
            t.add_row(str(r["id"]), r["source"], Text(r["status"], style=color), pct, r["title"][:70],
                      (r["message"] or r["path"] or "")[-60:], key=str(r["id"]))
        if t.row_count:
            t.move_cursor(row=min(cur, t.row_count - 1))
        n = len(Downloads(self.app.core).waiting())
        self.query_one("#dl-waiting", Static).update(
            f"[{PEACH}]{n} torrent(s) waiting for your torrent client: sent automatically once it's reachable "
            f"(or press a)[/]" if n else "")

    def _selected(self) -> int | None:
        t = self.query_one(DataTable)
        if not t.row_count:
            return None
        return int(t.coordinate_to_cell_key(t.cursor_coordinate).row_key.value)

    def action_cancel_dl(self) -> None:
        from ..downloads import Downloads
        did = self._selected()
        if did is None:
            return
        d = Downloads(self.app.core)
        if d.remove(did):
            self.app.notify("removed from the list")
        else:
            self.app.notify("cancelling…" if d.cancel(did) else "not running in this session")
        self.refresh_rows()

    def action_retry(self) -> None:
        did = self._selected()
        if did is not None:
            self.app.send_waiting([did])

    def action_retry_all(self) -> None:
        self.app.send_waiting(None)

    def action_close(self) -> None:
        self.dismiss(None)


class HelpScreen(ModalScreen):
    BINDINGS = [("escape,question_mark,q", "close", "Close")]

    def action_close(self):
        # Dismiss so the cover restoration callback also runs for Help.
        self.dismiss(None)

    def compose(self) -> ComposeResult:
        with VerticalScroll(classes="modal"):
            yield Markdown(HELP)


# ---------------------------------------------------------------- base list

class RowTable(DataTable):
    """DataTable where Home/End jump to the first/last row (Textual's default
    scrolls sideways to the first/last column, which is never what you want here)."""

    BINDINGS = [Binding("home,ctrl+home", "first_row", "Top", show=False),
                Binding("end,ctrl+end", "last_row", "Bottom", show=False)]

    def action_first_row(self) -> None:
        if self.row_count:
            self.move_cursor(row=0)

    def action_last_row(self) -> None:
        if self.row_count:
            self.move_cursor(row=self.row_count - 1)


class PaneTable(RowTable):
    """Row table whose → key jumps to the pane on the right (rows have no columns to move through)."""

    def action_cursor_right(self) -> None:
        for anc in self.ancestors:
            if isinstance(anc, ListPane):
                anc.action_focus_side()
                return
        super().action_cursor_right()


class ListPane(Vertical):
    """DataTable with multi-selection helpers."""
    BINDINGS = [
        Binding("j", "down", show=False), Binding("k", "up", show=False),
        Binding("g", "top", show=False), Binding("G", "bottom", show=False),
        Binding("space", "toggle", "Select"), Binding("ctrl+a", "select_all", "Select all", show=False),
        Binding("escape", "clear_sel", show=False),
        Binding("tab", "toggle_pane", "Pane", show=False), Binding("right", "focus_side", show=False),
        Binding("left", "focus_table", show=False),
    ]

    @property
    def core(self) -> Core:
        """The library this pane shows: the manga one inside manga mode, otherwise the app's."""
        return getattr(self.screen, "medium_core", None) or self.app.core

    def _side(self):
        q = self.query("#detail, #side")
        return q.first() if q else None

    def action_toggle_pane(self) -> None:
        """Tab: jump between the list and the detail pane (from a text box: back to the list)."""
        side = self._side()
        if side is not None and self.table.has_focus:
            side.focus()
        else:
            self.table.focus()

    def action_focus_side(self) -> None:
        side = self._side()
        if side is not None:
            side.focus()

    def action_focus_table(self) -> None:
        self.table.focus()

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.selected: set[str] = set()

    @property
    def table(self) -> DataTable:
        return self.query_one(DataTable)

    def action_down(self) -> None:
        self.table.action_cursor_down()

    def action_up(self) -> None:
        self.table.action_cursor_up()

    def action_top(self) -> None:
        self.table.move_cursor(row=0)

    def action_bottom(self) -> None:
        self.table.move_cursor(row=max(0, self.table.row_count - 1))

    def cursor_key(self) -> str | None:
        t = self.table
        if t.row_count == 0:
            return None
        try:
            return t.coordinate_to_cell_key(t.cursor_coordinate).row_key.value
        except Exception:
            return None

    def targets(self) -> list[str]:
        if self.selected:
            return list(self.selected)
        k = self.cursor_key()
        return [k] if k else []

    def _mark(self, key: str) -> None:
        t = self.table
        try:
            idx = t.get_row_index(key)
        except Exception:
            return
        first = t.get_cell_at((idx, 0))
        plain = str(first).lstrip("● ")
        t.update_cell_at((idx, 0), Text(("● " if key in self.selected else "") + plain,
                                        style=PINK if key in self.selected else ""))

    def action_toggle(self) -> None:
        k = self.cursor_key()
        if k is None:
            return
        self.selected.symmetric_difference_update({k})
        self._mark(k)
        self.table.action_cursor_down()

    def action_select_all(self) -> None:
        for rk in list(self.table.rows):
            self.selected.add(rk.value)
            self._mark(rk.value)

    def action_clear_sel(self) -> None:
        old = list(self.selected)
        self.selected.clear()
        for k in old:
            self._mark(k)

    def after_bulk(self) -> None:
        self.action_clear_sel()

    def remember_cursor(self) -> tuple[str | None, int]:
        return self.cursor_key(), self.table.cursor_row

    def restore_cursor(self, saved: tuple[str | None, int]) -> None:
        """Back to the same row if it still exists, otherwise stay at the same position
        (i.e. the next item after one that left the list) instead of jumping to the top."""
        key, row = saved
        t = self.table
        if not t.row_count:
            return
        try:
            if key is not None:
                t.move_cursor(row=t.get_row_index(key), animate=False)
                return
        except Exception:
            pass
        t.move_cursor(row=min(max(row, 0), t.row_count - 1), animate=False)


# ---------------------------------------------------------------- covers

def cover_widget(id_: str):
    if CoverImage is None:
        return Static("", id=id_)
    w = CoverImage(id=id_, classes="cover")
    w.display = False
    return w


def show_cover(pane, widget_id: str, anime_id: int) -> None:
    """Load cover art in a worker thread, then display it (Kitty graphics when available)."""
    core = getattr(pane, "core", None) or pane.app.core
    if CoverImage is None or core.settings.tui_covers == "off":
        return
    url = core.db.scalar("SELECT coalesce(picture_url, thumbnail_url) FROM anime WHERE id=?", (anime_id,))
    pane._cover_target = anime_id

    def job():
        from ..library.artwork import cached_cover
        path = cached_cover(core.paths.artwork_cache, url, fetch=core.settings.fetch_artwork)

        def apply():
            if getattr(pane, "_cover_target", None) != anime_id:
                return
            try:
                w = pane.query_one(f"#{widget_id}")
                placeholder = not path and widget_id == "lib-cover"
                w.set_class(placeholder, "mascot-cover")
                w.image = cover_placeholder() if placeholder else path
                w.display = bool(path) or (placeholder and core.settings.show_mascot)
            except Exception:
                pass
        pane.app.call_from_thread(apply)
    pane.app.run_worker(job, thread=True, group=f"cover-{widget_id}", exclusive=True)


# ---------------------------------------------------------------- panes

def _ago(ts: float) -> str:
    d = max(0, time.time() - ts)
    for unit, n in (("day", 86400), ("hour", 3600), ("minute", 60)):
        if d >= n:
            return f"{int(d // n)} {unit}{'s' if d >= 2 * n else ''} ago"
    return "just now"


def last_scan_time(core: Core) -> float | None:
    return core.db.scalar("SELECT max(finished_at) FROM scans WHERE status='completed'")


def _last_scan_line(core: Core) -> str:
    ts = last_scan_time(core)
    if ts is None:
        return "[yellow]never scanned — press S to scan[/]"
    stale = time.time() - ts > (core.settings.auto_scan_hours or 24) * 3600
    return (f"last scan: {'[yellow]' if stale else ''}{_ago(ts)}{'[/]' if stale else ''}"
            f" · [b]S[/b] scans again (read-only)")


class Dashboard(VerticalScroll):
    _welcomed = False

    def compose(self) -> ComposeResult:
        with Horizontal(id="desk"):
            yield Megawan(CoverImage)
            with Vertical(id="summary"):
                yield Static(id="speech")
                with Horizontal(id="stickers"):
                    for name in ("library", "review", "plans", "offline"):
                        yield Static(id=f"count-{name}", classes="sticker")
                yield Static(id="stats", classes="muted")
        yield Static(id="roots", classes="muted")
        yield Static("[b]Quick start[/b]   [b]S[/b] scan roots   [b]C[/b] update catalog   "
                     "[b]2[/b] library   [b]3[/b] review   [b]4[/b] organize   [b]5[/b] discover\n"
                     "Add roots and settings with [i]animehound setup[/i]", id="quick")
        yield Static(id="watch")
        yield Static(id="last-scan", classes="muted")
        yield RichLog(id="log", markup=True, wrap=True, max_lines=500)

    def on_mount(self):
        self.query_one("#log").border_title = " Activity log "

    def on_resize(self, event):
        self.set_class(event.size.width < 98, "narrow")
        self.set_class(event.size.width < 70, "compact")

    def _wake(self):
        for dog in self.query(Megawan):
            dog.wake()

    def on_key(self):
        self._wake()

    def on_mouse_down(self):
        self._wake()

    def on_show(self):
        # Background pane reloads set the application subtitle even on Home.
        self.screen.sub_title = ""
        self._wake()

    def on_hide(self):
        self.screen.sub_title = None

    @staticmethod
    def _storage_mood(paths):
        import shutil

        low = []
        for path in paths:
            try:
                usage = shutil.disk_usage(path)
            except OSError:
                return "offline", "I can't reach one of your folders."
            if usage.free * 20 < usage.total:
                low.append(usage.free)
        if low:
            return "error", f"Only {min(low) / 2**30:.2f} GiB free on a library drive…"
        return None

    @work(exclusive=True, group="home-mood")
    async def _home_mood(self, paths, offline, planned, empty):
        import asyncio

        dog = self.query_one(Megawan)
        previous = dog.mood
        if offline:
            reaction = ("offline", None)
        else:
            # A sleeping or disconnected drive can take time to answer.
            reaction = await asyncio.to_thread(self._storage_mood, paths) if paths else None
        if previous != dog.mood:
            return  # An action finished while the drives were waking up.
        if reaction:
            mood, line = reaction
        elif time.localtime().tm_hour in (23, 0, 1, 2, 3, 4):
            mood, line = "night", None
        elif planned >= 25:
            mood, line = "backlog", f"{planned:,} titles on your plan-to-watch shelf… Pick one?"
        elif previous in ("default", "night", "backlog", "error", "offline", "empty"):
            mood, line = ("empty" if empty else "default"), None
        else:
            return  # Keep the scan result or other explicit reaction.
        if mood != previous or not dog.last_line or (line and line != dog.last_line):
            self.app.megawan(mood, line)

    def refresh_stats(self, core: Core) -> None:
        from rich.table import Table
        from ..library.media import continue_watching

        s = core.library.stats()
        roots = core.scanner().roots()
        scan = core.db.scalar("SELECT stats FROM scans WHERE status='completed' ORDER BY finished_at DESC LIMIT 1")
        recent = json.loads(scan or "{}") or {}
        offline = len(recent.get("roots_unavailable", []))
        if not self._welcomed:
            self._welcomed = True
            if recent:
                self.app.log_line(
                    f"[b {SKY}]Last scan[/] · {recent.get('files_seen', 0):,} files · "
                    f"{recent.get('releases_seen', 0):,} releases · "
                    f"[{MINT}]{recent.get('releases_new', 0):,} new[/] · "
                    f"{recent.get('releases_changed', 0):,} changed · {recent.get('releases_missing', 0):,} gone")
        if core.settings.show_mascot:
            planned = core.db.scalar("SELECT count(*) FROM user_anime WHERE status='plan_to_watch'")
            self._home_mood([r["path"] for r in roots if r["enabled"]], offline, planned, not s["library_anime"])
        for name, label, count, color in (
            ("library", "Library", s["library_anime"], MINT),
            ("review", "Needs review", s["review_pending"], PEACH),
            ("plans", "Pending plans", s["plans_pending"], LAV),
            ("offline", "Offline roots", offline, PINK),
        ):
            tile = self.query_one(f"#count-{name}", Static)
            accent = color if count or name == "library" else MUTED
            tile.border_title = label
            tile.styles.border_title_color = accent
            tile.update(Text(f"{count:,}", style=f"bold {accent}"))
        detail = "  ·  ".join(f"{v:,} {k.replace('_', ' ')}" for k, v in sorted(s["by_class"].items()))
        self.query_one("#stats", Static).update(
            f"[{SKY}]{s['catalog']:,} catalog titles[/]  ·  {s['rated']:,} rated  ·  "
            f"{s['releases']:,} releases  ·  {s['unavailable']:,} unavailable" + (f"\n{detail}" if detail else ""))
        paths = "  ·  ".join(f"{_e(r['path'])} ({r['kind']})" for r in roots)
        self.query_one("#roots", Static).update(f"[b {LAV}]Roots[/]  ·  " + (paths or "[yellow]none — run animehound setup[/]"))
        self.query_one("#quick").display = not s["library_anime"] or not scan
        # Keep the space with the key so SVG exports retain it across style runs.
        scan_line = _last_scan_line(core).replace("[/b] ", " [/b]")
        self.query_one("#last-scan", Static).update(scan_line)
        watch = self.query_one("#watch", Static)
        watch.border_title = f" Continue watching   [{MUTED}]Library · P to play next[/] "
        cw = continue_watching(core.db, 6)
        watch.display = bool(cw)
        if cw:
            table = Table.grid(expand=True, padding=(0, 1))
            table.add_column(ratio=1, no_wrap=True, overflow="ellipsis")
            table.add_column()
            table.add_column(width=12)
            table.add_column(justify="right", style=MUTED)
            for c in cw:
                ep = c["next_episode"]
                episode = f"Episode {ep:g}" if isinstance(ep, (int, float)) else "Next file"
                progress = Text()
                if c["episodes"]:
                    done = min(12, max(1, round(12 * c["seen"] / c["episodes"])))
                    progress = Text.assemble(("━" * done, MINT), ("─" * (12 - done), "#746793"))
                table.add_row(Text.assemble(("▶  ", MINT), c["title"]), Text(episode, style=PEACH), progress,
                              f"{c['seen']} / {c['episodes'] or '?'} watched")
            watch.update(table)


READING = {"watching": "reading", "completed": "finished", "on_hold": "paused", "plan_to_watch": "plan to read",
           "dropped": "dropped"}


class LibraryPane(ListPane):
    BINDINGS = ListPane.BINDINGS + [
        Binding("r", "start_rating", "Rate"), Binding("f", "fav", "Fav"), Binding("w", "status('completed')", "Done"),
        Binding("p", "status('plan_to_watch')", "Plan"), Binding("d", "status('dropped')", "Drop"),
        Binding("t", "tag(1)", "Tag"), Binding("T", "tag(-1)", show=False), Binding("x", "exclude", show=False),
        Binding("slash", "search", "Search"), Binding("o", "open", "Open"), Binding("P", "play", "Play next"),
        Binding("e", "episodes", "Episodes"), Binding("D", "get", "Download"),
        Binding("y", "copy('title')", "Copy title", show=False), Binding("Y", "copy('path')", "Copy path", show=False),
        Binding("ctrl+r", "reload", show=False),
    ]

    def compose(self) -> ComposeResult:
        yield Static("", id="rate-banner")
        with Horizontal(classes="bar"):
            yield Input(placeholder="fuzzy search (/)", id="lib-search")
            saved = self.core.db.kv_get("tui.library_view") or {}
            if self.core.medium == "manga":
                statuses = [("all", "all"), ("reading", "watching"), ("paused", "on_hold"), ("finished", "completed"),
                            ("plan to read", "plan_to_watch"), ("dropped", "dropped"), ("favourites", "favorites"),
                            ("unrated", "unrated")]
                sorts = [("title", "title"), ("recently read", "recent"), ("most read", "progress"),
                         ("most left to read", "left"), ("year", "year"), ("rating", "rating"), ("score", "score")]
            else:
                statuses = [("all", "all"), ("unwatched", "unwatched"), ("completed", "completed"),
                            ("watching", "watching"), ("plan", "plan_to_watch"), ("dropped", "dropped"),
                            ("favourites", "favorites"), ("unrated", "unrated"), ("not on disk", "not_owned")]
                sorts = [("title", "title"), ("year", "year"), ("rating", "rating"), ("recently added", "added"),
                         ("size on disk", "size"), ("score", "score")]
            st, so = saved.get("status", "all"), saved.get("sort", "title")
            yield Select(statuses, value=st if st in dict(statuses).values() else "all", id="lib-status",
                         allow_blank=False)
            yield Select(sorts, value=so if so in dict(sorts).values() else "title", id="lib-sort",
                         allow_blank=False)
        yield EmptyState("U・ᴥ・U  No titles here. Try another filter or scan with S.")
        with Horizontal():
            yield PaneTable(cursor_type="row", zebra_stripes=True)
            yield VerticalScroll(cover_widget("lib-cover"), Static("", id="lib-detail"), id="detail")

    def on_mount(self) -> None:
        if self.core.medium == "manga":
            self.table.add_columns("title", "year", "type", "read", "status", "★", "rating", "tags")
        else:
            self.table.add_columns("title", "year", "fmt", "eps", "status", "★", "rating", "size", "tags")
        self.query_one("#rate-banner").display = False
        self.reload()

    def reload(self) -> None:
        from ..library import EntryFilter
        core: Core = self.core
        text = self.query_one("#lib-search", Input).value or None
        st = self.query_one("#lib-status", Select).value
        sort = self.query_one("#lib-sort", Select).value
        flt = EntryFilter(text=text, sort=sort)
        if st == "favorites":
            flt.favorite = True
        elif st == "unrated":
            flt.unrated = True
        elif st == "not_owned":
            flt.owned = False
        elif st != "all":
            flt.status = st
        rows = core.library.entries(flt)
        if text and not rows:
            # fuzzy fallback via catalog matcher, limited to library entries
            ids = {r["id"] for r in core.library.search_catalog(text, 40)}
            rows = [r for r in core.library.entries(EntryFilter(sort=sort)) if r["id"] in ids]
        tags = {}
        for r in core.db.query("SELECT u.anime_id, group_concat(CASE WHEN u.polarity<0 THEN '-' ELSE '' END || t.name, ', ') "
                               "FROM user_tags u JOIN tags t ON t.id=u.tag_id GROUP BY 1"):
            tags[r[0]] = r[1]
        t = self.table
        cur = self.cursor_key()
        t.clear()
        for r in rows:
            k = str(r["id"])
            title = r["title"] if len(r["title"]) <= 40 else r["title"][:39] + "…"
            if core.medium == "manga":
                t.add_row(Text(("● " if k in self.selected else "") + title, style=PINK if k in self.selected else ""),
                          str(r["year"] or ""), (r["format"] or "").replace("_", "-").lower(),
                          f"{r['episodes_watched'] or 0}/{r['episodes'] or '?'}", READING.get(r["status"], ""),
                          Text("★", style=PEACH) if r["favorite"] else "", rating_compact(r["rating"]), tags.get(r["id"], ""), key=k)
                continue
            t.add_row(Text(("● " if k in self.selected else "") + title, style=PINK if k in self.selected else ""),
                      str(r["year"] or ""), r["format"] or "", str(r["episodes"] or ""), r["status"] or "",
                      Text("★", style=PEACH) if r["favorite"] else "", rating_compact(r["rating"]),
                      Text(human(r["bytes"]) if r["bytes"] else "—", style="" if r["n_present"] else "dim"),
                      tags.get(r["id"], ""), key=k)
        if cur:
            try:
                t.move_cursor(row=t.get_row_index(cur))
            except Exception:
                pass
        self.app.sub_title = f"{len(rows)} manga" if core.medium == "manga" else f"{len(rows)} library entries"
        update_empty_state(self)

    action_reload = reload

    def check_action(self, action: str, parameters: tuple) -> bool | None:
        # no files behind a reading list: nothing to play, download or copy a path of
        if self.core.medium == "manga" and (action in ("play", "episodes", "get") or (action == "copy" and parameters == ("path",))):
            return False
        return True

    _search_timer = None

    @on(Input.Changed, "#lib-search")
    def _search(self) -> None:
        # a listing takes a noticeable fraction of a second on big libraries: wait for a pause in typing
        if self._search_timer is not None:
            self._search_timer.stop()
        self._search_timer = self.set_timer(0.25, self.reload)

    @on(Select.Changed)
    def _sel(self) -> None:
        try:   # remember the view for next time
            self.core.db.kv_set("tui.library_view", {"status": self.query_one("#lib-status", Select).value,
                                                          "sort": self.query_one("#lib-sort", Select).value})
        except Exception:  # noqa: BLE001
            pass
        self.reload()

    def action_copy(self, what: str) -> None:
        """y copies the title(s), Y the folder/file path(s) of the selection (terminal clipboard, OSC 52)."""
        ids = self._ids()
        if not ids:
            return
        db = self.core.db
        if what == "title":
            vals = [db.scalar("SELECT title FROM anime WHERE id=?", (i,)) for i in ids]
        else:
            vals = [r["path"] for i in ids for r in db.query(
                "SELECT path FROM release_effective WHERE eff_anime_id=? AND status='present' ORDER BY path", (i,))]
        vals = [v for v in vals if v]
        if not vals:
            self.app.notify("nothing to copy (no file on disk)" if what == "path" else "nothing to copy",
                            severity="warning")
            return
        self.app.copy_to_clipboard("\n".join(vals))
        self.app.notify(f"copied {len(vals)} {what}{'s' if len(vals) > 1 else ''}" if len(vals) > 1
                        else f"copied: {_e(vals[0][:120])}", timeout=3)

    def action_search(self) -> None:
        self.query_one("#lib-search", Input).focus()

    @on(DataTable.RowHighlighted)
    def show_detail(self, e: DataTable.RowHighlighted) -> None:
        if e.row_key is None or e.row_key.value is None:
            return
        d = self.core.library.details(int(e.row_key.value))
        if not d:
            return
        show_cover(self, "lib-cover", d["id"])
        if self.core.medium == "manga":
            self.query_one("#lib-detail", Static).update(self._manga_card(d))
            return
        u = d["user"]
        md = [f"[b {PINK}]{_e(d['title'])}[/]", _e(f"{d.get('title_english') or ''}  {d.get('title_japanese') or ''}"),
              f"{d['format']} · {d['year'] or '?'} · {d['episodes'] or '?'} eps · score "
              f"{format(d['score'], '.1f') if d['score'] else '-'}",
              f"studios: {_e(', '.join(d['studios'])) or '-'}",
              Text.assemble("your rating: ", rating_meter(u.get("rating")) if u.get("rating") is not None
                            else Text("not rated — press r then 1-9/0", style="dim")).markup,
              f"status: {u.get('status') or '-'} · favourite: {'★ yes' if u.get('favorite') else 'no'}",
              "", "[b]personal tags[/b]: " + _e(", ".join(("-" if t['polarity'] < 0 else "") + t["name"] +
                                                        ("?" if not t["confirmed"] else "") for t in d["personal_tags"]) or "-"),
              "[b]provider tags[/b]: " + _e(", ".join(d["provider_tags"][:20])), ""]
        if d.get("synopsis"):
            md += [_e(d["synopsis"][:800]), ""]
        md.append("[b]releases[/b]")
        for r in d["releases"]:
            md.append(f"  {r['status']:<11} {human(r['total_size']):>7}  {_e(r['path'])}")
        if d["related"]:
            md.append("[b]related[/b]: " + ", ".join(f"{_e(x['title'])} ({x['year'] or '?'})" + (" ✓" if x['owned'] else "")
                                                     for x in d["related"][:12]))
        from ..library.collection import completeness
        c = completeness(self.core.db, d["id"])
        if c and c.get("expected"):
            miss = c["missing"] or c["possibly_missing"]
            md.append(f"[b]episodes[/b]: {c['present']}/{c['expected']}" +
                      (f" — {'missing' if c['confident'] else 'possibly missing'}: {', '.join(str(int(m)) for m in miss[:15])}" if miss else " ✓"))
        self.query_one("#lib-detail", Static).update("\n".join(md))

    def _manga_card(self, d: dict) -> str:
        u, read, total = d["user"], d["user"].get("episodes_watched") or 0, d.get("episodes")
        by = list(dict.fromkeys(s["name"] for s in d["staff"]))
        x = self.core.db.one("SELECT anime_end, has_anime FROM manga_extra WHERE series_id=?", (d["id"],))
        lines = [f"[b {PINK}]{_e(d['title'])}[/]", *(f"[{LAV}]{_e(n)}[/]" for n in _other_names(d)[:2]),
                 " · ".join(p for p in ((d["format"] or "").replace("_", "-").capitalize(), str(d["year"] or ""),
                                        f"{total} chapters" if total else "",
                                        {"ONGOING": "still running", "FINISHED": "finished"}.get(d["status"] or "", ""),
                                        f"★ {d['score']:.1f}" if d["score"] else "") if p),
                 f"[dim]by {_e(', '.join(by[:4]))}[/dim]" if by else "", "",
                 f"{READING.get(u.get('status'), 'not on your list')}" + (f": {read} chapters read" if read else "") +
                 (f", [{PEACH}]{total - read} to go[/]" if read and total and total > read else ""),
                 Text.assemble("your rating: ", rating_meter(u.get("rating")) if u.get("rating") is not None
                               else Text("not rated — press r then 1-9/0", style="dim")).markup]
        if x and x["has_anime"]:
            lines += ["", f"[{SKY}]Has an anime[/]" + (f": covers up to {_e(x['anime_end'])}" if x["anime_end"] else "")]
        if d.get("synopsis"):
            lines += ["", _e(d["synopsis"][:1400])]
        if d["related"]:
            lines += ["", "[b]related[/b]: " + ", ".join(f"{_e(r['title'])} ({r['year'] or '?'})" for r in d["related"][:10])]
        return "\n".join(lines + ["", f"[dim]{_e(' · '.join(d['provider_tags'][:16]))}[/dim]", "[dim]o opens its web page[/dim]"])

    def _ids(self) -> list[int]:
        return [int(k) for k in self.targets()]

    _rating_pending = False

    def action_start_rating(self) -> None:
        """`r` then a digit: 1-9, 0 = 10, - clears, esc cancels. Keeps the digit keys free for tabs."""
        n = len(self._ids())
        if not n:
            return
        self._rating_pending = True
        banner = self.query_one("#rate-banner", Static)
        banner.update(Text.assemble((" ★ RATING ", "bold reverse #f4a7c3"),
                                    f"  {n} anime — press 1-9 (0 = 10) · - clears · esc cancels   ",
                                    *[rating_meter(i, number=False) + Text(f" {i}  ") for i in (3, 6, 8, 10)]))
        banner.display = True

    def on_key(self, event) -> None:
        if not self._rating_pending:
            return
        self._rating_pending = False
        self.query_one("#rate-banner").display = False
        event.prevent_default()
        event.stop()
        if event.character and event.character.isdigit():
            d = int(event.character)
            self.action_rate(10 if d == 0 else d)
        elif event.key in ("minus", "-"):
            self.action_rate(-1)
        else:
            self.app.notify("rating cancelled")

    def action_rate(self, v: int) -> None:
        ids = self._ids()
        self.core.library.set_rating(ids, None if v < 0 else float(v))
        names = [self.core.db.scalar("SELECT title FROM anime WHERE id=?", (i,)) for i in ids[:3]]
        label = ", ".join(n for n in names if n) + (f" +{len(ids) - 3} more" if len(ids) > 3 else "")
        msg = Text.assemble(rating_meter(v) if v >= 0 else Text("rating cleared", style="dim"), "  ", label)
        self.app.notify(msg.markup, title="Rated" if v >= 0 else "Cleared", timeout=3)
        self.after_bulk()
        self.reload()

    def action_fav(self) -> None:
        ids = self._ids()
        cur = self.core.db.scalar("SELECT favorite FROM user_anime WHERE anime_id=?", (ids[0],)) if ids else 0
        self.core.library.set_favorite(ids, not cur)
        if not cur:
            self.app.megawan("favorite", count=len(ids))
        self.after_bulk()
        self.reload()

    def action_status(self, st: str) -> None:
        ids = self._ids()
        self.core.library.set_status(ids, st)
        self.app.notify(f"{len(ids)} → {READING.get(st, st) if self.core.medium == 'manga' else st}")
        self.after_bulk()
        self.reload()

    def action_exclude(self) -> None:
        ids = self._ids()
        self.core.library.set_exclude_training(ids, True)
        self.app.notify(f"{len(ids)} excluded from recommendation training")

    def action_tag(self, polarity: int) -> None:
        ids = self._ids()
        lib = self.core.library
        lib.ensure_starter_tags()
        names = [t["name"] for t in lib.tags("personal")]

        def done(v: str | None) -> None:
            if not v:
                return
            for name in [x.strip() for x in v.split(",") if x.strip()]:
                tid = lib.create_tag(name)
                lib.tag(ids, tid, polarity)
            self.app.notify(f"tagged {len(ids)}")
            self.after_bulk()
            self.reload()
        self.app.push_screen(Prompt(("Negative tag" if polarity < 0 else "Tag") + f" for {len(ids)} anime "
                                    "(comma-separated; new tags are created)", suggestions=names), done)

    def action_open(self) -> None:
        k = self.cursor_key()
        if not k:
            return
        if self.core.medium == "manga":
            url = self.core.library.best_url(int(k))
            if url:
                _open_url(url)
                self.app.notify(f"opened {url}")
            return
        r = self.core.db.one("SELECT path, is_dir FROM release_effective WHERE eff_anime_id=? AND status='present' "
                                 "LIMIT 1", (int(k),))
        if r:
            from ..library.media import open_folder
            open_folder(r["path"] if r["is_dir"] else os.path.dirname(r["path"]))

    def action_get(self) -> None:
        k = self.cursor_key()
        if not k:
            return
        title = self.core.db.scalar("SELECT title FROM anime WHERE id=?", (int(k),)) or ""
        self.app.push_screen(GetScreen(self.core, int(k), title))

    def action_episodes(self) -> None:
        k = self.cursor_key()
        if not k:
            return
        title = self.core.db.scalar("SELECT title FROM anime WHERE id=?", (int(k),)) or ""
        self.app.push_screen(EpisodePicker(self.core, int(k), title), lambda _: self.reload())

    @on(DataTable.RowSelected)
    def _row_selected(self, e: DataTable.RowSelected) -> None:
        if self.core.medium == "manga":
            self.action_open()
        else:
            self.action_episodes()

    def action_play(self) -> None:
        k = self.cursor_key()
        if not k:
            return
        from ..library.media import PlayerSession, mark_watched_by_path, next_unwatched
        core = self.core
        f = next_unwatched(core.db, int(k))
        if not f:
            self.app.notify("no playable unwatched episode", severity="warning")
            return
        try:
            PlayerSession(core.settings, on_watched=lambda p: mark_watched_by_path(core.db, p)).play([f["path"]])
            self.app.notify(f"playing episode {f['episode'] or '?'}")
        except (OSError, ValueError) as e:
            self.app.notify(str(e), severity="error")


class ReviewPane(ListPane):
    BINDINGS = ListPane.BINDINGS + [
        Binding("a", "accept", "Accept"), Binding("A", "accept_show", "Accept show"),
        Binding("n", "non_anime", "Not anime"), Binding("i", "ignore", "Ignore"),
        Binding("c", "change", "Change match"), Binding("e", "rule", "Exclude dir"), Binding("v", "toggle_all", "All/queue"),
    ]
    show_all = False

    def compose(self) -> ComposeResult:
        yield EmptyState("U・ᴥ・U  Nothing to review. My desk is clear!")
        with Horizontal():
            yield PaneTable(cursor_type="row", zebra_stripes=True)
            yield VerticalScroll(Static("", id="rv-detail"), id="detail")

    def on_mount(self) -> None:
        self.table.add_columns("release", "class", "conf", "match", "year")
        self.reload()

    def reload(self) -> None:
        lib = self.app.core.library
        rows = lib.review_queue(states=() if self.show_all else ("needs_review", "pending"),
                                classes=None if self.show_all else ["probable", "uncertain"], group_by_show=True)
        self.rows = {str(r["id"]): r for r in rows}
        per_show: dict = {}
        for r in rows:
            if r["eff_anime_id"]:
                per_show[r["eff_anime_id"]] = per_show.get(r["eff_anime_id"], 0) + 1
        t = self.table
        saved = self.remember_cursor()
        t.clear()
        colors = {"anime": MINT, "probable": PEACH, "uncertain": "yellow", "non_anime": "#888888", "ignored": "#666666"}
        for r in rows:
            k = per_show.get(r["eff_anime_id"], 0)
            match = (r["anime_title"] or "-")[:40] + (f" ×{k}" if k > 1 else "")
            t.add_row(r["name"][:70], Text(r["eff_class"], style=colors.get(r["eff_class"], "")),
                      f"{r['auto_confidence']:.2f}", match, str(r["anime_year"] or ""),
                      key=str(r["id"]))
        self.restore_cursor(saved)
        self.app.sub_title = f"{len(rows)} releases {'(all)' if self.show_all else 'to review'}"
        update_empty_state(self)

    def action_toggle_all(self) -> None:
        self.show_all = not self.show_all
        self.reload()

    @on(DataTable.RowHighlighted)
    def detail(self, e: DataTable.RowHighlighted) -> None:
        r = self.rows.get(e.row_key.value) if e.row_key else None
        if not r:
            return
        cands = "\n".join(f"  {c['score']:.2f} {_e(c['title'])} ({c.get('year') or '?'}, {c.get('format')}) id {c['anime_id']}"
                          for c in r["candidates"][:5])
        self.query_one("#rv-detail", Static).update(
            f"[b {PINK}]{_e(r['name'])}[/]\n{_e(r['path'])}\n\nclass: {r['eff_class']} ({r['auto_confidence']:.2f})"
            f"  category: {r.get('auto_category') or '-'}\n\n[b]reasons[/b]\n" +
            "\n".join(f"  • {_e(x)}" for x in r["reasons"]) + f"\n\n[b]candidates[/b]\n{cands or '  none'}")

    def _ids(self) -> list[int]:
        return [int(k) for k in self.targets()]

    def action_accept(self) -> None:
        n = self.app.core.library.confirm_releases(self._ids())
        self.app.notify(f"confirmed {n}")
        self.after_bulk()
        self.reload()

    def action_accept_show(self) -> None:
        """A: accept this release and every other queued release matched to the same title."""
        lib = self.app.core.library
        ids = lib.same_show_queued(self._ids())
        n = lib.confirm_releases(ids)
        titles = {self.rows[str(i)]["anime_title"] for i in self._ids() if str(i) in self.rows}
        self.app.notify(f"confirmed {n} release(s) of {', '.join(sorted(t for t in titles if t)) or 'this show'}")
        self.after_bulk()
        self.reload()

    def action_non_anime(self) -> None:
        lib = self.app.core.library
        n = lib.correct_release(self._ids(), cls="non_anime")
        extra = lib.last_propagated
        self.app.notify(f"{n} marked not anime" + (f"; also applied to {extra} other release(s) matched to the "
                                                   f"same title" if extra else ""))
        self.after_bulk()
        self.reload()

    def action_ignore(self) -> None:
        self.app.core.library.correct_release(self._ids(), cls="ignored")
        self.after_bulk()
        self.reload()

    def action_change(self) -> None:
        ids = self._ids()
        if not ids:
            return
        r = self.rows.get(str(ids[0]))
        q = (json.loads(r["parsed"]).get("title") if r and r.get("parsed") else None) or (r["name"] if r else "")

        def done(aid: int | None) -> None:
            if aid:
                self.app.core.library.correct_release(ids, anime_id=aid)
                self.app.notify(f"matched {len(ids)} release(s) to #{aid}")
                self.after_bulk()
                self.reload()
        self.app.push_screen(CatalogPicker(self.app.core, q), done)

    def action_rule(self) -> None:
        for i in self._ids():
            r = self.rows.get(str(i))
            if r:
                self.app.core.library.add_rule("directory" if r["is_dir"] else "file", r["path"], "exclude")
        self.app.core.scanner().reclassify(self._ids())
        self.app.notify("permanent exclusion rule added")
        self.after_bulk()
        self.reload()


class OrganizePane(ListPane):
    BINDINGS = ListPane.BINDINGS + [
        Binding("n", "new_plan", "New plan"), Binding("A", "approve_safe", "Approve safe"),
        Binding("Y", "approve_all", "Approve ALL"),
        Binding("a", "approve_sel", "Approve sel"), Binding("r", "reject_sel", "Reject"),
        Binding("ctrl+x", "apply", "Apply"), Binding("u", "rollback", "Rollback"),
        Binding("v", "toggle_all", "To-do/all"),
    ]
    plan_id: int | None = None
    show_all = False   # default: only what still needs a decision or an apply
    TODO = ("pending", "approved", "failed", "stale")

    def action_toggle_all(self) -> None:
        self.show_all = not self.show_all
        self.reload()

    def compose(self) -> ComposeResult:
        with Horizontal(classes="bar"):
            yield Input(placeholder="destination directory", id="org-dest")
            yield Select([(x, x) for x in ("title", "preserve", "franchise", "format", "era", "season")],
                         value="title", id="org-tpl", allow_blank=False)
            yield Select([(x, x) for x in ("auto", "hardlink", "reflink", "copy", "symlink", "catalog", "move")],
                         value="auto", id="org-strategy", allow_blank=False)
        yield Static("", id="org-summary")
        with Horizontal(id="org-progress-row"):
            yield ProgressBar(id="org-progress", show_eta=False)
            yield Static("", id="org-progress-text")
        with Horizontal():
            yield PaneTable(cursor_type="row", zebra_stripes=True)
            yield VerticalScroll(Static("", id="org-item"), Static("", id="org-tree"), id="side")

    def on_mount(self) -> None:
        core = self.app.core
        self.query_one("#org-dest", Input).value = core.settings.organization.destination or ""
        self.table.add_columns("op", "status", "source", "destination", "notes")
        # newest open plan that no later plan has superseded (a leftover from a
        # crashed session must not hide the plan you actually made last)
        last = core.db.scalar(
            "SELECT max(p.id) FROM plans p WHERE p.status IN ('draft','approved','partial') AND NOT EXISTS "
            "(SELECT 1 FROM plans q WHERE q.id > p.id AND q.destination = p.destination "
            "AND q.status NOT IN ('cancelled','rolled_back'))") or core.db.scalar(
            "SELECT max(id) FROM plans WHERE status NOT IN ('cancelled')")
        if last:
            self.plan_id = last
            self.reload()

    def action_new_plan(self) -> None:
        from ..organize.planner import PlanOptions
        core = self.app.core
        dest = self.query_one("#org-dest", Input).value.strip()
        if not dest:
            self.app.notify("set a destination directory first", severity="warning")
            return
        try:
            self.plan_id = core.organizer().create_plan(PlanOptions(
                destination=dest, template=self.query_one("#org-tpl", Select).value,
                strategy=self.query_one("#org-strategy", Select).value,
                probable_min_confidence=core.settings.organization.probable_min_confidence))
        except ValueError as e:
            self.app.notify(str(e), severity="error")
            return
        core.settings.organization.destination = dest
        core.save_settings()
        kept = core.db.scalar("SELECT count(*) FROM plan_items WHERE plan_id=? AND status IN ('approved','rejected')",
                              (self.plan_id,))
        if kept:
            self.app.notify(f"new plan {self.plan_id}: kept {kept} approve/reject decisions from the plan it replaces")
        self.reload()

    def reload(self) -> None:
        if not self.plan_id:
            return
        core = self.app.core
        org = core.organizer()
        items = sorted(org.items(self.plan_id), key=lambda i: i["status"] != "failed")  # failures on top
        s = org.summary(self.plan_id)
        opts = json.loads(core.db.scalar("SELECT options FROM plans WHERE id=?", (self.plan_id,)) or "{}")
        from ..organize.planner import PlanOptions as _PO
        po = _PO.model_validate(opts) if opts else None
        cls_now = {r[0]: (r[1], r[2]) for r in core.db.query(
            "SELECT i.release_id, coalesce(r.user_class, r.auto_class), r.auto_confidence FROM plan_items i "
            "JOIN releases r ON r.id=i.release_id WHERE i.plan_id=? GROUP BY i.release_id", (self.plan_id,))}
        stale = {rid for rid, (c, conf) in cls_now.items() if po and not po.allows(c, conf)}
        for i in items:
            if i["release_id"] in stale and i["status"] in ("pending", "approved"):
                i["status"] = "stale"
        dest = core.db.scalar("SELECT destination FROM plans WHERE id=?", (self.plan_id,))
        hidden = 0 if self.show_all else sum(1 for i in items if i["status"] not in self.TODO)
        newer = org.newer_releases(self.plan_id)
        st = {}
        for i in items:
            st[i["status"]] = st.get(i["status"], 0) + 1
        warn = "  ".join(f"[yellow]{w}[/]" for w in s.get("warnings", []))
        self.query_one("#org-summary", Static).update(
            f"[b]Plan {self.plan_id}[/b] → {dest}  · {s.get('files', 0)} files · {human(s.get('bytes'))} · ops {s.get('by_op')}"
            f" · extra storage [b]{human(s.get('extra_bytes'))}[/b] · conflicts {s.get('conflicts')} · seeding affected "
            f"{s.get('seeding_affected')} · status {st} {warn}"
            + (f"\n[b {MINT}]{st['approved']} approved — not done yet: press ctrl+x to apply[/]" if st.get("approved") else "")
            + (f"\n[b yellow]{newer} release(s) scanned since this plan was made aren't in it — press n for "
               f"a fresh plan that includes them (your approve/reject decisions carry over)[/]" if newer else "")
            + (f"\n[b red]{len(stale)} release(s) in this plan were reclassified since it was made (shown as "
               f"'stale'; they will be skipped). Press n for a fresh plan.[/]" if stale else "")
            + (f"\n[dim]showing everything · v: only what's left to do[/dim]" if self.show_all else
               f"\n[dim]showing the {len(items) - hidden} item(s) still to do · {hidden} done/skipped/blocked/"
               f"rejected hidden · v shows everything[/dim]" if hidden else ""))
        t = self.table
        saved = self.remember_cursor()
        t.clear()
        colors = {"approved": MINT, "done": MINT, "blocked": "red", "failed": "red", "rejected": "#777777", "stale": "red",
                  "skipped": "#777777"}
        tree: dict = {}
        for i in items:
            notes = "; ".join(([i["error"]] if i["error"] else []) + json.loads(i["warnings"] or "[]")
                              + ([i["conflict"]] if i["conflict"] else []))
            rel = os.path.relpath(i["dest_path"], dest) if i["dest_path"] else "-"
            if self.show_all or i["status"] in self.TODO:
                t.add_row(i["operation"], Text(i["status"], style=colors.get(i["status"], "")),
                          os.path.basename(i["source_path"])[:50], rel[:60], notes[:60], key=str(i["id"]))
            if i["dest_path"] and i["status"] not in ("rejected", "blocked", "skipped", "rolled_back", "stale"):
                node = tree
                for part in rel.split("/")[:-1]:
                    node = node.setdefault(part, {"__files__": 0, "__approved__": 0})
                    node["__files__"] += 1
                    node["__approved__"] += i["status"] in ("approved", "done")

        self.restore_cursor(saved)

        def render(node, depth=0, out=None):
            # one line per folder with file counts, so the whole plan fits
            out = out if out is not None else []
            for k in sorted(x for x in node if not x.startswith("__")):
                sub = node[k]
                ok = sub["__approved__"]
                tag = f"[{MINT}]{ok}✓[/]" if ok == sub["__files__"] else (f"{ok}✓ " if ok else "")
                out.append(f"{'  ' * depth}{_e(k)}/  [dim]{sub['__files__']} files[/dim] {tag}")
                render(sub, depth + 1, out)
            return out
        lines = render(tree)
        self.query_one("#org-tree", Static).update(
            f"[b {LAV}]After:[/] {_e(dest)}/  [dim]({len(lines)} folders; ✓ = approved)[/dim]\n" + "\n".join(lines))

    @on(DataTable.RowHighlighted)
    def _item_detail(self, e: DataTable.RowHighlighted) -> None:
        if not e.row_key or not self.plan_id:
            return
        it = self.app.core.db.one("SELECT i.*, a.title FROM plan_items i LEFT JOIN anime a ON a.id=i.anime_id "
                                  "WHERE i.id=?", (int(e.row_key.value),))
        if not it:
            return
        notes = json.loads(it["warnings"] or "[]") + ([it["conflict"]] if it["conflict"] else [])
        err = it["error"]
        self.query_one("#org-item", Static).update(
            f"[b {PINK}]{_e(it['title'] or '?')}[/]  {it['operation']} · {it['status']} · {human(it['size'])}\n"
            f"[dim]from[/dim] {_e(it['source_path'])}\n[dim]to  [/dim] {_e(it['dest_path'] or '-')}"
            + (f"\n[{'red' if it['status'] == 'failed' else 'dim'}]{'why: ' if it['status'] == 'failed' else ''}"
               f"{_e(err)}[/]" if err else "")
            + (f"\n[yellow]{_e('; '.join(notes))}[/]" if notes else "") + "\n")

    def _pending_unsafe(self) -> tuple[int, int, dict]:
        db = self.app.core.db
        rows = db.query("SELECT operation, count(*) n, sum(extra_bytes) b FROM plan_items WHERE plan_id=? AND "
                        "status='pending' AND conflict IS NULL GROUP BY 1", (self.plan_id,))
        ops = {r["operation"]: r["n"] for r in rows}
        return sum(ops.values()), sum(r["b"] or 0 for r in rows), ops

    def action_approve_safe(self) -> None:
        if self.plan_id:
            n = self.app.core.organizer().approve(self.plan_id, safe_only=True)
            left, extra, ops = self._pending_unsafe()
            msg = f"approved {n} safe operations (hardlink/reflink/symlink) across the whole plan"
            if left:
                msg += (f"\n{left} still pending ({', '.join(f'{k} ×{v}' for k, v in ops.items())}, "
                        f"+{human(extra)}): select them + a, or Y to approve everything")
            self.app.notify(msg + "\nNothing is placed until you press ctrl+x (apply).", timeout=8)
            self.reload()

    def action_approve_all(self) -> None:
        """Approve every pending, conflict-free item in the plan -- copies and moves included."""
        if not self.plan_id:
            return
        left, extra, ops = self._pending_unsafe()
        if not left:
            self.app.notify("nothing left to approve")
            return

        def go(ok: bool | None) -> None:
            if ok:
                n = self.app.core.organizer().approve(self.plan_id)
                self.app.notify(f"approved {n} operations — press ctrl+x to apply them")
                self.reload()
        self.app.push_screen(Confirm(
            f"Approve ALL {left} pending operations in plan {self.plan_id}?\n\n"
            + "\n".join(f"  {k}: {v}" for k, v in ops.items())
            + f"\n\nAdditional disk space: {human(extra)}\n(Blocked items and conflicts stay excluded. "
              "Nothing happens until you apply with ctrl+x.)"), go)

    def action_approve_sel(self) -> None:
        if self.plan_id:
            n = self.app.core.organizer().approve(self.plan_id, [int(k) for k in self.targets()])
            self.app.notify(f"approved {n} (ctrl+x applies)")
            self.after_bulk()
            self.reload()

    def action_reject_sel(self) -> None:
        if self.plan_id:
            self.app.core.organizer().reject(self.plan_id, [int(k) for k in self.targets()])
            self.after_bulk()
            self.reload()

    _applying = False
    _stop_apply = False

    def action_apply(self) -> None:
        if not self.plan_id:
            return
        if self._applying:
            def stop(ok: bool | None) -> None:
                if ok:
                    self._stop_apply = True
                    self.app.notify("stopping…")
            self.app.push_screen(Confirm("An apply is running. Stop it now?\n\nEverything done so far stays done "
                                         "(and can be rolled back). A file in the middle of copying is discarded "
                                         "and stays approved, so the next ctrl+x continues where this stopped."), stop)
            return
        core = self.app.core
        n = core.db.scalar("SELECT count(*) FROM plan_items WHERE plan_id=? AND status='approved'", (self.plan_id,))
        extra = core.db.scalar("SELECT sum(extra_bytes) FROM plan_items WHERE plan_id=? AND status='approved'",
                               (self.plan_id,))
        ops = core.db.query("SELECT operation, count(*) FROM plan_items WHERE plan_id=? AND status='approved' GROUP BY 1",
                            (self.plan_id,))
        if not n:
            self.app.notify("nothing approved", severity="warning")
            return

        def go(ok: bool | None) -> None:
            if ok:
                self.run_apply()
        self.app.push_screen(Confirm(f"Apply {n} approved operations "
                                     f"({', '.join(f'{r[0]} ×{r[1]}' for r in ops)})?\n"
                                     f"Additional storage: {human(extra)}\nEvery operation is journaled and can be "
                                     f"rolled back."), go)

    def _progress_show(self, total: int, show: bool = True) -> None:
        self.query_one("#org-progress-row").display = show
        if not show:
            self.app.title = "AnimeHound"
        if show:
            self.query_one("#org-progress", ProgressBar).update(total=total, progress=0)

    def _progress_update(self, i: int, total: int, done_b: int, total_b: int, speed: float, path: str) -> None:
        self.query_one("#org-progress", ProgressBar).update(total=total, progress=i)
        eta = (total_b - done_b) / speed if speed > 0 else None
        eta_s = (f"{int(eta // 3600)}h{int(eta % 3600 // 60):02d}m" if eta and eta >= 3600 else
                 f"{int(eta // 60)}m{int(eta % 60):02d}s" if eta is not None else "…")
        self.app.title = f"AnimeHound · organizing {i}/{total} ({100 * done_b // max(total_b, 1)}%) · ETA {eta_s}"
        self.query_one("#org-progress-text", Static).update(
            f" [b]{i}/{total}[/b] files · {human(done_b)} / {human(total_b)} · {human(int(speed))}/s · ETA {eta_s}"
            f"  [dim]{os.path.basename(path)[:70]}[/dim]  [dim](ctrl+x to stop)[/dim]")

    @work(thread=True)
    def run_apply(self) -> None:
        core, pid = Core(paths=self.app.core.paths, recover=False), self.plan_id   # own connection: UI writes stay separate
        try:
            self._apply_with(core, pid)
        finally:
            core.db.close()

    def _apply_with(self, core: Core, pid: int) -> None:
        import time as _t
        sizes = [r[0] or 0 for r in core.db.query(
            "SELECT size FROM plan_items WHERE plan_id=? AND status='approved' ORDER BY id", (pid,))]
        cum = [0]
        for x in sizes:
            cum.append(cum[-1] + x)
        total_b, start, last = cum[-1], _t.monotonic(), [0.0]

        def progress(i: int, total: int, path: str) -> None:
            now = _t.monotonic()
            if now - last[0] < 0.25 and i:
                return
            last[0] = now
            done_b = cum[min(i, len(cum) - 1)]
            self.app.call_from_thread(self._progress_update, i, total, done_b, total_b,
                                      done_b / max(now - start, 1e-6), path)
        self._applying, self._stop_apply = True, False
        self.app.call_from_thread(self._progress_show, len(sizes))
        try:
            res = core.organizer().apply(pid, progress=progress, cancel=lambda: self._stop_apply)
        except ValueError as e:
            self.app.call_from_thread(self.app.notify, str(e), severity="error", timeout=8)
            return
        finally:
            self._applying = False
            self.app.call_from_thread(self._progress_show, 0, False)
        why = ""
        if res["failed"]:
            rows = core.db.query(
                "SELECT error, count(*) n FROM plan_items WHERE plan_id=? AND status='failed' GROUP BY "
                "substr(error, 1, instr(error || ':', ':')) ORDER BY n DESC LIMIT 3", (pid,))
            why = "\n" + "\n".join(f"×{r['n']} {(r['error'] or '?')[:140]}" for r in rows) + (
                "\nFailed rows are listed first in the table; the reason is in the notes column and the "
                "detail pane.")
        self.app.call_from_thread(
            self.app.notify, f"plan {pid} {res['status']}: {res['done']} done, {res['failed']} failed" + why,
            severity="warning" if res["failed"] else "information", timeout=20 if res["failed"] else 10)
        self.app.call_from_thread(self.app.megawan, "error" if res["failed"] else "organized",
                                  done=res["done"], failed=res["failed"])
        self.app.call_from_thread(self.reload)

    def action_rollback(self) -> None:
        if not self.plan_id:
            return
        from ..fsops import rollback
        pre = rollback(self.app.core.db, plan_id=self.plan_id, dry_run=True)

        def go(ok: bool | None) -> None:
            if ok:
                res = rollback(self.app.core.db, plan_id=self.plan_id)
                self.app.core.db.execute("UPDATE plan_items SET status='rolled_back' WHERE plan_id=? AND status='done'",
                                         (self.plan_id,))
                self.app.core.organizer().refresh_media_ignores()
                self.app.notify(f"rolled back {res.rolled_back}, failed {res.failed}")
                self.reload()
        self.app.push_screen(Confirm(f"Undo {pre.rolled_back} operations? ({pre.failed} cannot be undone safely "
                                     "and will be left untouched)"), go)


# Discover menu: shortcut presets first, then the engine's modes with a plain-words description
DISCOVER_MODES = {
    "shelves": "For you: rows by theme",
    "general": "Best matches, one list",
    "tonight": "Tonight: short, already on disk",
    "short_binge": "Short binge: 13 episodes or fewer",
    "movie_night": "Movie night: films only",
    "surprise": "Surprise me",
    "hidden_gems": "Hidden gems: liked, little known",
    "classics": "80s & 90s",
    "seen_sweep": "Seen-it sweep: mark famous ones",
    "time_machine": "Time machine: best of a year",
    "taste_gaps": "Taste gaps: what you've skipped",
    "more_like": "More like the Library selection",
    "combined": "Blend of several titles",
    "rediscover": "On disk, never watched",
    "complete": "Sequels & OVAs of shows you have",
    "deep_cuts": "Deep cuts: obscure neighbours",
    "obscure_ova": "Obscure OVAs",
    "retro": "Retro: before 2005",
    "staff": "Same directors and studios",
    "mood": "By theme (type it on the right)",
    "contrasting": "Between two of your tastes",
    "experimental": "Outside your usual",
}
MANGA_MODES = {
    "shelves": "For you: rows by theme",
    "general": "Best matches, one list",
    "short_binge": "Short and finished",
    "one_shots": "One-shots",
    "surprise": "Surprise me",
    "hidden_gems": "Hidden gems: liked, little known",
    "classics": "80s & 90s",
    "seen_sweep": "Read-it sweep: mark famous ones",
    "time_machine": "Time machine: best of a year",
    "taste_gaps": "Taste gaps: what you've skipped",
    "more_like": "More like the reading-list selection",
    "combined": "Blend of several titles",
    "complete": "Sequels & spin-offs of what you read",
    "staff": "By authors you like",
    "mood": "By theme (type it on the right)",
    "contrasting": "Between two of your tastes",
    "experimental": "Outside your usual",
}
DISCOVER_PRESETS = {
    "tonight": {"mode": "rediscover", "max_episodes": 13, "require_evidence": False},
    "short_binge": {"mode": "general", "max_episodes": 13},
    "movie_night": {"mode": "general", "formats": ["MOVIE"]},
    "one_shots": {"mode": "general", "formats": ["ONE_SHOT"]},
    "surprise": {"mode": "roulette"},
    "classics": {"mode": "general", "decades": [1980, 1990]},
}
FAME_LEVELS = {"any": "known or not", "mainstream": "famous", "less_mainstream": "well known", "hidden_gems": "lesser known",
               "obscure": "obscure", "deep_cuts": "very obscure", "extremely_obscure": "next to unknown"}
# decision -> (mark in the first column, words, colour)
DECISION_MARKS = {"accepted": ("✓", "want to watch", MINT), "watchlist": ("✓", "want to watch", MINT),
                  "rejected": ("✗", "not interested", "#9a90a8"), "skipped": ("↷", "skipped", "#9a90a8"),
                  "watched": ("👁", "seen", LAV), "hide_franchise": ("⊘", "franchise hidden", "#9a90a8"),
                  "more_like": ("＋", "more like this", PEACH), "less_like": ("－", "less like this", "#9a90a8"),
                  "non_anime": ("⊘", "not anime", "#9a90a8")}


def fit_label(match: int | None, bar: bool = False) -> Text:
    """How well a pick fits: a number for the list, with a bar for the card."""
    if not match:
        return Text("")
    color = MINT if match >= 75 else SKY if match >= 60 else MUTED
    full = max(1, round(match / 10))
    return Text.assemble((f"{match}%", color), *([("  " + "█" * full, color), ("░" * (10 - full), "dim")] if bar else []))


class RequestSuggester(Suggester):
    """Finishes the theme being typed in the Discover box (→ accepts)."""

    def __init__(self, pane: "DiscoverPane"):
        super().__init__(use_cache=False, case_sensitive=True)
        self.pane = pane

    async def get_suggestion(self, value: str) -> str | None:
        from ..recommend.query import complete
        return complete(value, self.pane.vocabulary)


class DiscoverPane(ListPane):
    BINDINGS = [b for b in ListPane.BINDINGS if b.key != "space"] + [
        Binding("R", "run", "New picks"), Binding("F", "run(1)", show=False),
        Binding("y", "decide('accepted')", "Want"), Binding("n", "decide('rejected')", "No"),
        Binding("v", "decide('watched')", "Know it"), Binding("r", "start_rating", "Rate"),
        Binding("m", "decide('more_like')", "More like it"), Binding("l", "decide('less_like')", show=False),
        Binding("w", "decide('watchlist')", show=False), Binding("s", "decide('skipped')", show=False),
        Binding("h", "decide('hide_franchise')", show=False), Binding("x", "decide('non_anime')", show=False),
        Binding("D", "get", "Download"), Binding("slash", "filter", "Filter"),
        Binding("u", "undo", show=False), Binding("o", "open", show=False), Binding("space", "toggle", show=False),
        Binding("left_square_bracket", "history(-1)", show=False), Binding("right_square_bracket", "history(1)", show=False),
    ]
    HINT = ("[dim]r then a digit: seen it and rated · u undo · s skip · l less like this · h hide the franchise · "
            "o web page · space select several · \\[ earlier picks[/dim]")
    run_id: int | None = None
    vocabulary: list[str] = []
    _rating_pending = False
    _row = 0

    @property
    def modes(self) -> dict[str, str]:
        return MANGA_MODES if self.core.medium == "manga" else DISCOVER_MODES

    def compose(self) -> ComposeResult:
        last_mode = self.core.db.kv_get("tui.discover_mode")
        with Horizontal(classes="bar"):
            yield Select([(label, key) for key, label in self.modes.items()],
                         value=last_mode if last_mode in self.modes else "shelves", id="rc-mode", allow_blank=False)
            yield Select([(f"{n} picks", n) for n in (25, 50, 100, 250, 500)], value=50, id="rc-count", allow_blank=False)
            yield Select([(label, key) for key, label in FAME_LEVELS.items()], value="any", id="rc-obs", allow_blank=False)
            yield Input(placeholder="/ filter in plain words: " + (
                "horror, 90s, no romance, under 50 chapters · like Berserk · one-shot 8+" if self.core.medium == "manga" else
                "cozy, 90s, no mecha, under 13 eps · like Nichijou · movie 8+"), id="rc-extra", suggester=RequestSuggester(self))
        yield Static(self.hint, id="rc-hint")
        yield Static("", id="rc-rate-banner")
        yield EmptyState("U・ᴥ・U  Ready to dig up a recommendation? Press R.")
        with Horizontal():
            yield PaneTable(cursor_type="row", zebra_stripes=True)
            with VerticalScroll(id="detail"):
                with Horizontal(id="rc-top"):
                    yield cover_widget("rc-cover")
                    yield Static("", id="rc-facts")
                yield Static("", id="rc-detail")

    @property
    def hint(self) -> str:
        if self.core.medium == "manga":
            return self.HINT.replace("seen it", "read it")
        return self.HINT

    def on_mount(self) -> None:
        t = self.table
        t.add_column("", key="mark", width=2)
        t.add_column("title", key="title")
        for name in ("year", "type", "ch" if self.core.medium == "manga" else "eps", "fit"):
            t.add_column(name, key=name)
        self.query_one("#rc-rate-banner").display = False
        last = self.core.db.scalar("SELECT max(id) FROM rec_runs")
        if last:
            self.run_id = last
            self.reload()
        self._load_vocabulary()

    _title_width = 46

    def on_resize(self, event) -> None:
        w = event.size.width
        self.set_class(w < 130, "tight")        # drop the two small pickers, their words work in the box
        self.set_class(w < 110, "stacked")      # facts under the cover instead of beside it
        # year, type, episodes and fit always stay in view: the title takes what is left
        title = max(18, min(60, int(w * 0.54) - 2 - 34))
        if title != self._title_width:
            self._title_width = title
            if self.run_id:
                self.reload()

    def check_action(self, action: str, parameters: tuple) -> bool | None:
        return not (action == "get" and self.core.medium == "manga")

    @work(thread=True, group="vocabulary")
    def _load_vocabulary(self) -> None:
        core = Core(paths=self.app.core.paths, recover=False, medium=self.core.medium)
        try:
            from ..recommend.features import load_features
            from ..recommend.query import vocabulary
            if core.catalog_ready():
                self.vocabulary = vocabulary(load_features(core.db))
        except Exception:  # noqa: BLE001 - only suggestions are lost
            _log.debug("no suggestions", exc_info=True)
        finally:
            core.db.close()

    def on_show(self) -> None:
        if self.run_id is None and self.core.catalog_ready() and self.core.db.scalar("SELECT count(*) FROM user_anime"):
            self.action_run()           # first visit: show something instead of an empty table

    @on(Input.Submitted, "#rc-extra")
    def _go(self) -> None:
        self.action_run()
        self.table.focus()

    def action_filter(self) -> None:
        self.query_one("#rc-extra", Input).focus()

    def action_run(self, avoid_runs: int = 0) -> None:
        """R: new picks · F: the same, but nothing shown in the previous run."""
        mode = self.query_one("#rc-mode", Select).value
        try:
            self.core.db.kv_set("tui.discover_mode", mode)
        except Exception:  # noqa: BLE001
            pass
        seeds: list[int] = []
        if mode in ("more_like", "combined"):
            lib = self.screen.query(LibraryPane)
            seeds = [int(k) for k in (lib.first().targets() if lib else [])]
        self.query_one("#rc-hint", Static).update("[dim]looking…[/dim]")
        self._compute(mode, self.query_one("#rc-extra", Input).value, self.query_one("#rc-count", Select).value,
                      self.query_one("#rc-obs", Select).value, seeds, avoid_runs)

    @work(thread=True, exclusive=True, group="recommend")
    def _compute(self, choice: str, text: str, count: int, fame: str, seeds: list[int], avoid_runs: int) -> None:
        from ..recommend.engine import RecParams
        from ..recommend.features import load_features
        from ..recommend.query import parse
        core = Core(paths=self.app.core.paths, recover=False, medium=self.core.medium)   # the UI keeps its own connection
        said = ""
        try:
            def title(name: str) -> tuple[int, str] | None:
                hit = core.library.search_catalog(name, 1)
                return (hit[0]["id"], hit[0]["title"]) if hit and hit[0]["score"] >= 0.8 else None
            req = parse(text, load_features(core.db).tag_norm_col, title, core.medium,
                        mood_words=core.settings.limits.mood_words)
            preset = dict(DISCOVER_PRESETS.get(choice, {}))
            if choice == "short_binge" and core.medium == "manga":
                preset["max_episodes"] = 40
            mode = preset.pop("mode", choice)
            if req.seeds:                                  # "like X": that is the question, whatever the mode
                seeds, mode = req.seeds, "combined" if mode == "combined" and len(req.seeds) > 1 else "more_like"
            if mode in ("more_like", "combined") and not seeds:
                self.app.call_from_thread(self._say, "Pick titles first: select some in the Library (space), or type "
                                          "“like” and a title here.")
                return
            kw = {**preset, **req.params, "mode": mode, "count": count, "seed_anime": seeds, "avoid_runs": avoid_runs}
            if fame != "any":
                kw.setdefault("obscurity", fame)
            res = core.recommender().run(RecParams(**kw))
            read = " · ".join(req.understood)
            wrong = "  ".join(req.problems)
            said = (f"[{MINT}]{_e(read)}[/]  " if read else "") + (f"[{PEACH}]{_e(wrong)}[/]" if wrong else "")
        except Exception as e:  # noqa: BLE001 - a failed run must not take the app down
            _log.exception("recommendation run failed")
            self.app.call_from_thread(self._say, "")
            self.app.call_from_thread(self.app.notify, f"recommendations failed: {e}", severity="error", timeout=10)
            self.app.call_from_thread(self.app.megawan, "error")
            return
        finally:
            core.db.close()
        self.run_id = res.run_id
        self.app.call_from_thread(self._arrived, res, said)

    def _say(self, text: str) -> None:
        self.query_one("#rc-hint", Static).update(text or self.hint)

    def _arrived(self, res, said: str) -> None:
        self._say(said)
        self._row = 0
        self.table.clear()
        self.reload()
        self.app.megawan("recommend" if res.items else "no_results", count=len(res.items))
        if res.note:
            self.app.notify(res.note, timeout=12)
        elif self.core.medium == "anime" and not self._hinted and not self.core.db.kv_get("catalog.details"):
            self._hinted = True
            self.app.notify("Press C to add synopses, real popularity and fan recommendations to the catalog (60 MB, the "
                            "same files for everybody). Picks get much better with them.", title="Better picks", timeout=15)

    _hinted = False

    def action_history(self, step: int) -> None:
        """[ and ] walk through earlier lists: a new run never makes the old one unreachable."""
        db = self.core.db
        if self.run_id is None:
            return
        go = db.scalar(f"SELECT {'max' if step < 0 else 'min'}(id) FROM rec_runs WHERE id {'<' if step < 0 else '>'} ?",
                       (self.run_id,))
        if go is None:
            self.app.notify("no earlier picks" if step < 0 else "these are the latest picks", timeout=2)
            return
        self.run_id = go
        self._row = 0
        self.table.clear()
        self.reload()
        r = db.one("SELECT mode, created_at FROM rec_runs WHERE id=?", (go,))
        self._say(f"[dim]picks from {time.strftime('%a %d %b, %H:%M', time.localtime(r['created_at']))} · "
                  f"{_e(self.modes.get(r['mode'], r['mode']))} · \\[ earlier · ] later[/dim]")

    def reload(self) -> None:
        from ..recommend.engine import run_items
        if not self.run_id:
            return
        items = run_items(self.core.db, self.run_id)
        self.items = {str(i["anime_id"]): i for i in items}
        t = self.table
        cur = self.cursor_key()
        t.clear()
        shelf = None
        for i in items:
            name = i["explanation"].get("shelf") or ""
            if name and name != shelf:
                shelf = name
                t.add_row("", Text(_short(name, self._title_width), style=f"bold {PEACH}"), "", "", "", "", key=f"shelf:{i['rank']}")
            k = str(i["anime_id"])
            decided = i["status"] != "pending"
            t.add_row(self._mark_cell(k), Text(("  " if shelf else "") + _short(i["title"], self._title_width - 2), style="dim" if decided else ""),
                      str(i["year"] or ""), (i["format"] or "").replace("_", "-").lower(), str(i["episodes"] or ""),
                      fit_label(i["explanation"].get("match")), key=k)
        if cur and cur in self.items:
            t.move_cursor(row=t.get_row_index(cur))
        elif items:
            t.move_cursor(row=1 if shelf else 0)
        pend = sum(1 for i in items if i["status"] == "pending")
        self.app.sub_title = f"{len(items)} picks · {len(items) - pend} decided · {pend} to go"
        update_empty_state(self)

    # --- shelf names are rows of their own that the cursor steps over
    def cursor_key(self) -> str | None:
        k = super().cursor_key()
        return None if k and k.startswith("shelf:") else k

    def action_select_all(self) -> None:
        for k in self.items if hasattr(self, "items") else ():
            self.selected.add(k)
            self._mark(k)

    def _mark_cell(self, key: str) -> Text:
        if key in self.selected:
            return Text("●", style=PINK)
        mark, _words, color = DECISION_MARKS.get(self.items[key]["status"], ("", "", ""))
        return Text(mark, style=color)

    def _mark(self, key: str) -> None:
        if key in self.items:
            self.table.update_cell(key, "mark", self._mark_cell(key))

    @on(DataTable.RowHighlighted)
    def detail(self, e: DataTable.RowHighlighted) -> None:
        key = e.row_key.value if e.row_key else None
        if not key or not hasattr(self, "items"):
            return
        if key.startswith("shelf:"):
            step = -1 if e.cursor_row < self._row and e.cursor_row > 0 else 1
            self.table.move_cursor(row=e.cursor_row + step)
            return
        self._row = e.cursor_row
        i = self.items.get(key)
        if i:
            show_cover(self, "rc-cover", i["anime_id"])
            facts, body = self._card(i)
            self.query_one("#rc-facts", Static).update(facts)
            self.query_one("#rc-detail", Static).update(body)

    def _card(self, i: dict) -> tuple[str, str]:
        ex, d = i["explanation"], self.core.library.details(i["anime_id"])
        manga = self.core.medium == "manga"
        n = d.get("episodes")
        length = f"{n} {'chapters' if manga else 'episodes'}" if n and n > 1 else ""
        if n and d.get("duration_s") and not manga:
            mins = round(d["duration_s"] / 60)
            total = n * mins
            length = (f"{n} × {mins} min" if n > 1 else f"{mins} min") + (f" ({total / 60:.0f} h)" if total >= 90 else "")
        state = {"ONGOING": "still running", "UPCOMING": "not out yet"}.get(d.get("status") or "", "")
        people = d.get("popularity")
        known = "" if not people else f"{people:,} people {'rated it' if manga else 'list it'}"
        makers = list(dict.fromkeys(s["name"] for s in d["staff"] if s["role"] in ("original_creator", "character_design"))) \
            if manga else [s.title() if s == s.lower() else s for s in d["studios"]]
        names = _other_names(d)
        mark = DECISION_MARKS.get(i["status"])
        facts = [f"[b {PINK}]{_e(i['title'])}[/]", *(f"[{LAV}]{_e(x)}[/]" for x in names[:2]), "",
                 " · ".join(x for x in ((i["format"] or "").replace("_", "-").capitalize() if manga else i["format"],
                                        str(i["year"] or ""), length, state) if x),
                 " · ".join(x for x in (f"★ {d['score']:.1f}" if d.get("score") else "", known) if x),
                 f"[dim]{'by' if manga else 'made by'} {_e(', '.join(makers[:3]))}[/dim]" if makers else ""]
        if ex.get("match"):
            facts.append(Text.assemble("fit ", fit_label(ex["match"], bar=True)).markup)
        if mark:
            facts.append(f"[{mark[2]}]{mark[0]} {mark[1]}[/]")
        body = [f"[{PEACH}]{_e(ex['shelf'])}[/]"] if ex.get("shelf") else []
        body += [f"[{MINT}]•[/] {_e(r)}" for r in ex.get("reasons", []) if not r.startswith("Well received")][:5]
        body += [f"[{PEACH}]▲ {_e(m)}[/]" for m in ex.get("mismatches", []) if m.startswith("Has tags")]
        body += ["", _e(d["synopsis"][:1400]) if d.get("synopsis") else "[dim]No synopsis for this one.[/dim]"]
        if manga:
            x = self.core.db.one("SELECT anime_end, has_anime FROM manga_extra WHERE series_id=?", (i["anime_id"],))
            if x and x["has_anime"]:
                body += ["", f"[{SKY}]Has an anime[/]" + (f": covers up to {_e(x['anime_end'])}" if x["anime_end"] else "")]
        tags = d.get("provider_tags", [])[:16]
        if tags:
            body += ["", f"[dim]{_e(' · '.join(tags))}[/dim]"]
        pages = ", ".join(name for name, _ in self.core.library.external_links(i["anime_id"])[:5])
        body.append(f"[dim]o opens {_e(pages) or 'a title search'}[/dim]")
        return "\n".join(f for f in facts if f is not None), "\n".join(body)

    def action_decide(self, status: str) -> None:
        from ..recommend.engine import decide
        core = self.core
        keys = self.targets()
        for k in keys:
            if status == "less_like":
                core.library.feedback(int(k), "less_like")
                decide(core.db, self.run_id, int(k), "rejected")
            else:
                decide(core.db, self.run_id, int(k), status)
        self.after_bulk()
        self.reload()
        if keys:
            title = self.items.get(keys[0], {}).get("title", "") if len(keys) == 1 else f"{len(keys)} titles"
            words = DECISION_TEXT.get(status, status)
            if core.medium == "manga":
                words = words.replace("watchlist", "reading list").replace("already watched (completed)", "already read").replace("in the Library", "in the reading list")
            self.app.notify(f"{title}: {words}", timeout=3)
        if len(keys) == 1:
            self.table.action_cursor_down()

    def action_start_rating(self) -> None:
        """`r` then a digit: marks the title seen and rates it (1-9, 0 = 10); esc cancels."""
        n = len(self.targets())
        if not n or not self.run_id:
            return
        self._rating_pending = True
        banner = self.query_one("#rc-rate-banner", Static)
        manga = self.core.medium == "manga"
        banner.update(Text.assemble((f" ★ {'READ' if manga else 'SEEN'} IT, RATING ", "bold reverse #f4a7c3"),
                                    f"  {n} {'manga' if manga else 'anime'} — press 1-9 (0 = 10) · esc cancels   ",
                                    *[rating_meter(i, number=False) + Text(f" {i}  ") for i in (3, 6, 8, 10)]))
        banner.display = True

    def on_key(self, event) -> None:
        if not self._rating_pending:
            return
        self._rating_pending = False
        self.query_one("#rc-rate-banner").display = False
        event.prevent_default()
        event.stop()
        if event.character and event.character.isdigit():
            d = int(event.character)
            self.action_rate(10 if d == 0 else d)
        else:
            self.app.notify("rating cancelled")

    def action_rate(self, v: int) -> None:
        from ..recommend.engine import decide
        core = self.core
        keys = self.targets()
        for k in keys:
            decide(core.db, self.run_id, int(k), "watched")
        core.library.set_rating([int(k) for k in keys], float(v))
        self.after_bulk()
        self.reload()
        if keys:
            title = self.items.get(keys[0], {}).get("title", "") if len(keys) == 1 else f"{len(keys)} titles"
            self.app.notify(Text.assemble(rating_meter(v), "  ", title).markup,
                            title="Read and rated" if core.medium == "manga" else "Seen and rated", timeout=3)
        if len(keys) == 1:
            self.table.action_cursor_down()

    def action_get(self) -> None:
        k = self.cursor_key()
        if not k:
            return
        aid = int(k)
        title = self.items.get(k, {}).get("title") or ""

        def sent():
            from ..recommend.engine import decide
            if self.items.get(k, {}).get("status") == "pending":
                decide(self.core.db, self.run_id, aid, "accepted")
            self.reload()
        self.app.push_screen(GetScreen(self.app.core, aid, title, on_sent=sent))

    def action_undo(self) -> None:
        from ..recommend.engine import undo_decision
        r = undo_decision(self.core.db, self.run_id) if self.run_id else None
        self.app.notify("undone" if r else "nothing to undo")
        self.reload()

    def action_open(self) -> None:
        k = self.cursor_key()
        if not k:
            return
        links = self.core.library.external_links(int(k))
        url = self.core.library.best_url(int(k))
        if url:
            _open_url(url)
            self.app.notify(f"opened {links[0][0] if links else 'search'}: {url}")


def _short(text: str, width: int) -> str:
    return text if len(text) <= width else text[:width - 1] + "…"


_ENGLISH = {"the", "of", "and", "a", "my", "is", "in", "to", "for", "with", "girl", "girls", "boy", "love", "world", "school", "club",
            "from", "you", "i", "that", "on", "life", "little", "magical", "story", "days", "house", "dragon", "ghost", "king",
            "princess", "this", "not", "are", "at", "want", "who", "she", "he", "her", "his", "what", "movie", "season"}


def _other_names(d: dict) -> list[str]:
    """The English title and the original one, when they differ from the one shown."""
    from ..catalog.normalize import norm_title
    shown = {norm_title(d.get("title") or "")}
    out = []
    english = d.get("title_english")
    if not english:       # the offline catalog doesn't say which synonym is the English one: take the likeliest
        def score(t: str) -> float:
            words = [w for w in norm_title(t).split() if w]
            return sum(w in _ENGLISH for w in words) / len(words) if words else 0
        cands = [t["title"] for t in d["titles"] if t["title"].isascii() and len(t["title"]) < 90]
        best = max(cands, key=score, default=None)
        english = best if best and score(best) >= 0.2 else None
    for t in (english, d.get("title_japanese")):
        if t and norm_title(t) not in shown:
            shown.add(norm_title(t))
            out.append(t)
    return out


class MangaScreen(Screen):
    """Manga mode: Discover and the reading list on the manga catalog. `M` goes back to anime."""

    BINDINGS = [
        Binding("M", "leave", "Back to anime"), Binding("I", "import_backup", "Import backup"),
        Binding("1,f1", "show('manga-disc')", show=False), Binding("2,f2", "show('manga-lib')", show=False),
        *[Binding(k, "stay", show=False) for k in "345678S"],       # the anime tabs behind this screen stay as they are
        Binding("C", "catalog", "Update catalog", show=False),
    ]
    TITLE = "AnimeHound · manga"

    def __init__(self, core: Core):
        super().__init__(id="manga")
        self.medium_core = core

    def compose(self) -> ComposeResult:
        yield Header(show_clock=True, icon="✦")
        yield Static("", id="manga-setup")
        with TabbedContent(initial="manga-disc"):
            with TabPane("1 Discover", id="manga-disc"):
                yield DiscoverPane()
            with TabPane("2 Reading list", id="manga-lib"):
                yield LibraryPane()
        yield Footer()

    def on_mount(self) -> None:
        self.refresh_setup()

    def refresh_setup(self) -> None:
        """What is still missing, in the order it is needed."""
        db = self.medium_core.db
        box, tabs = self.query_one("#manga-setup", Static), self.query_one(TabbedContent)
        ready = self.medium_core.catalog_ready()
        tabs.display = ready
        n = db.scalar("SELECT count(*) FROM user_anime") or 0
        if not ready:
            box.update(f"[b {PINK}]Manga mode needs its catalog.[/]\n\n"
                       f"Press [b {PINK}]C[/] to download it from MangaBaka (about 200 MB, once). It is the same public file for "
                       "everybody:\nnothing about you or your collection is sent.\n\n"
                       "[dim]Afterwards I imports your reading history from a Mihon, Tachiyomi or Suwayomi backup.\n"
                       "Data: mangabaka.org, CC BY-NC-SA 4.0[/dim]")
        elif not n:
            box.update(f"[{PEACH}]Your reading list is empty.[/] Press [b {PINK}]I[/] to import a Mihon / Tachiyomi / Suwayomi "
                       "backup, or mark what you've read (v) in the picks below. Until then they follow your anime taste.")
        box.display = not ready or not n
        if ready:
            self.query("#manga-disc DataTable" if tabs.active == "manga-disc" else "#manga-lib DataTable").first().focus()

    @on(TabbedContent.TabActivated)
    def _tab(self, e: TabbedContent.TabActivated) -> None:
        e.stop()          # the app's own handler is about the anime tabs
        if e.pane.id == "manga-lib":
            self.query_one(LibraryPane).reload()
        self.query(f"#{e.pane.id} DataTable").first().focus()

    def action_leave(self) -> None:
        self.app.pop_screen()

    def action_stay(self) -> None:
        self.app.notify("that belongs to anime mode: press M to go back", timeout=3)

    def action_show(self, tab: str) -> None:
        self.query_one(TabbedContent).active = tab

    _busy = ""          # what is running in the background; a second one would only get in its way

    def _start(self, what: str) -> bool:
        if self._busy:
            self.app.notify(f"still {self._busy}…", timeout=4)
            return False
        self._busy = what
        return True

    def action_import_backup(self) -> None:
        if not self.medium_core.catalog_ready():
            self.app.notify("the catalog comes first: press C", severity="warning")
            return

        def go(path: str | None) -> None:
            if path and path.strip() and self._start("importing a backup"):
                self.app.notify("reading the backup…", timeout=3)
                self._import(path.strip().strip("'\""))
        self.app.push_screen(Prompt("Path of a Mihon / Tachiyomi / Suwayomi backup (.tachibk). It is only read.",
                                    self.medium_core.db.kv_get("manga.backup_path") or "~/"), go)

    @work(thread=True, group="manga")
    def _import(self, path: str) -> None:
        from ..manga.backup import import_reading, read_backup
        core = Core(paths=self.app.core.paths, recover=False, medium="manga")
        try:
            r = import_reading(core.db, read_backup(path))
            core.db.kv_set("manga.backup_path", path)
        except (OSError, ValueError) as e:
            self.app.call_from_thread(self.app.notify, f"could not import it: {e}", severity="error", timeout=10)
            return
        finally:
            core.db.close()
            self._busy = ""
        missed = r["unmatched"]
        msg = f"{r['series']} series on your reading list"
        if missed:
            msg += f"; {len(missed)} not recognised: {', '.join(missed[:4])}{'…' if len(missed) > 4 else ''}"
        self.app.call_from_thread(self._imported, msg)

    def _imported(self, msg: str) -> None:
        self.app.notify(msg, title="Backup imported", timeout=12)
        self.refresh_setup()
        self.query_one(LibraryPane).reload()
        self.query_one(DiscoverPane).action_run()

    def action_catalog(self) -> None:
        if self._start("updating the manga catalog"):
            self.app.notify("updating the manga catalog; this takes a minute or two, and you can keep using the app", timeout=8)
            self._run_catalog()

    @work(thread=True, group="manga")
    def _run_catalog(self) -> None:
        from ..manga.catalog import download_dump, import_dump
        say = lambda m: self.app.call_from_thread(self._progress, m)  # noqa: E731
        core = Core(paths=self.app.core.paths, recover=False, medium="manga")
        shown = [-1]
        try:
            def got(done: int, total: int) -> None:
                pct = done * 100 // max(total, 1)
                if pct != shown[0]:
                    shown[0] = pct
                    say(f"downloading the manga catalog… {pct}% of {human(total)}")
            say("asking MangaBaka for today's catalog…")
            path, date = download_dump(core.paths.cache_dir / "mangabaka", got)
            st = import_dump(core.db, path, date=date, limits=core.settings.limits,
                             progress=lambda m: say(f"importing: {m}…"))
            path.unlink(missing_ok=True)      # 600 MB that is not needed again
        except Exception as e:  # noqa: BLE001 - reported, never fatal
            _log.exception("manga catalog update failed")
            self.app.call_from_thread(self.app.notify, f"{e}\n\nPress C to try again.",
                                      title="The manga catalog could not be updated", severity="error", timeout=15)
            self.app.call_from_thread(self.refresh_setup)
            return
        finally:
            core.db.close()
            self._busy = ""
        self.app.call_from_thread(self._catalog_done, st["series"], date)

    def _progress(self, text: str) -> None:
        self.app.sub_title = text
        if not self.query_one(TabbedContent).display:
            self.query_one("#manga-setup", Static).update(f"[{MINT}]{_e(text)}[/]")

    def _catalog_done(self, series: int, date: str) -> None:
        self.app.notify(f"{series:,} manga, as of {date}", title="Manga catalog ready", timeout=8)
        self.app.sub_title = ""
        self.refresh_setup()
        self.query_one(DiscoverPane)._load_vocabulary()
        self.query_one(LibraryPane).reload()


class DuplicatesPane(Vertical):
    def compose(self) -> ComposeResult:
        yield Static("[b]Duplicate releases[/b] (report only — nothing is deleted)  [dim]press r to refresh[/dim]")
        yield RowTable(cursor_type="row", zebra_stripes=True)

    BINDINGS = [Binding("r", "reload", "Refresh")]

    def on_mount(self) -> None:
        self.query_one(DataTable).add_columns("anime", "release", "res", "codec", "src", "size", "eps", "group")
        self.action_reload()

    def action_reload(self) -> None:
        from ..library.collection import Duplicates
        d = Duplicates(self.app.core.db)
        t = self.query_one(DataTable)
        t.clear()
        for g in d.logical():
            for i, r in enumerate(d.compare([x["id"] for x in g.releases], {"prefer_bluray": True})):
                t.add_row(g.title if i == 0 else "", r["name"][:60], r["resolution"] or "", r["video_codec"] or "",
                          r["source"] or "", human(r["size"]), str(r["episode_count"]), r["group"] or "")


class HistoryPane(Vertical):
    BINDINGS = [Binding("r", "reload", "Refresh")]

    def compose(self) -> ComposeResult:
        yield Static("[b]Organization plans & operation journal[/b]  (rollback: open the plan in Organize, press u)")
        yield RowTable(cursor_type="row", zebra_stripes=True)

    def on_mount(self) -> None:
        self.query_one(DataTable).add_columns("plan", "status", "destination", "strategy", "items", "done", "failed",
                                              "journal ops")
        self.action_reload()

    def action_reload(self) -> None:
        t = self.query_one(DataTable)
        t.clear()
        for r in self.app.core.db.query(
                "SELECT p.*, (SELECT count(*) FROM plan_items i WHERE i.plan_id=p.id) n, "
                "(SELECT count(*) FROM plan_items i WHERE i.plan_id=p.id AND status='done') d, "
                "(SELECT count(*) FROM plan_items i WHERE i.plan_id=p.id AND status='failed') f, "
                "(SELECT count(*) FROM op_journal j WHERE j.plan_id=p.id) j FROM plans p ORDER BY id DESC LIMIT 200"):
            t.add_row(str(r["id"]), r["status"], r["destination"], r["strategy"], str(r["n"]), str(r["d"]),
                      str(r["f"]), str(r["j"]), key=str(r["id"]))


# ---------------------------------------------------------------- app

class AnimeHoundTUI(App):
    CSS = CSS
    TITLE = "AnimeHound"
    BINDINGS = [
        Binding("1", "tab('dash')", "Home", show=False), Binding("2", "tab('lib')", "Library", show=False),
        Binding("3", "tab('review')", "Review", show=False), Binding("4", "tab('org')", "Organize", show=False),
        Binding("5", "tab('disc')", "Discover", show=False), Binding("6", "tab('dup')", show=False),
        Binding("7", "tab('hist')", show=False), Binding("8", "tab('search')", "Search", show=False),
        Binding("question_mark", "help", "Help"),
        *[Binding(f"f{i}", f"tab('{t}')", show=False) for i, t in
          enumerate(("dash", "lib", "review", "org", "disc", "dup", "hist", "search"), 1)],
        Binding("M", "manga", "Manga mode"),
        Binding("S", "scan", "Scan"), Binding("ctrl+d", "downloads", "Downloads"), Binding("C", "catalog", show=False), Binding("q", "quit", "Quit"),
    ]

    def __init__(self, core: Core | None = None):
        super().__init__()
        self.core = core or Core()

    def compose(self) -> ComposeResult:
        yield Header(show_clock=True, icon="✦")
        with TabbedContent(initial="dash"):
            with TabPane("1 Home", id="dash"):
                yield Dashboard()
            with TabPane("2 Library", id="lib"):
                yield LibraryPane()
            with TabPane("3 Review", id="review"):
                yield ReviewPane()
            with TabPane("4 Organize", id="org"):
                yield OrganizePane()
            with TabPane("5 Discover", id="disc"):
                yield DiscoverPane()
            with TabPane("6 Duplicates", id="dup"):
                yield DuplicatesPane()
            with TabPane("7 History", id="hist"):
                yield HistoryPane()
            with TabPane("8 Search", id="search"):
                yield SearchPane()
        yield Footer()

    def on_mount(self) -> None:
        try:
            from ..downloads import Downloads
            Downloads(self.core).mark_stale()  # XDCC transfers from a previous session can't still be running
        except Exception:
            pass
        self.query_one(Dashboard).refresh_stats(self.core)
        if not self.core.catalog_ready():
            self.log_line("[yellow]Catalog is empty — press C to download & import the offline anime database.[/]")
        hours = self.core.settings.auto_scan_hours
        last = last_scan_time(self.core)
        if (hours and self.core.catalog_ready() and self.core.scanner().roots()
                and (last is None or time.time() - last > hours * 3600)):
            self.action_scan(auto=True)
        if self.core.settings.plex.sync_on_start:
            self.action_plex(auto=True)
        if self.core.settings.quick_scan_seconds > 0:
            self.set_interval(max(10, self.core.settings.quick_scan_seconds), self._quick_tick)
        self._sending_waiting = False
        self.set_interval(60, self._waiting_tick)
        self.set_timer(3, self._waiting_tick)

    def push_screen(self, screen, callback=None, wait_for_dismiss=False):
        """Kitty image placements draw above modals: clear covers first and
        restore them when the dialog closes (pattern from manga_maintainer)."""
        if CoverImage is not None and isinstance(screen, ModalScreen):
            saved = []
            for w in self.query(".cover"):
                saved.append((w, getattr(w, "image", None)))
                try:
                    w.image = None
                except Exception:
                    pass

            def restore(result, _cb=callback):
                for w, img in saved:
                    try:
                        if w.is_mounted:
                            w.image = img
                    except Exception:
                        pass
                if _cb:
                    _cb(result)
            return super().push_screen(screen, restore, wait_for_dismiss=wait_for_dismiss)
        return super().push_screen(screen, callback, wait_for_dismiss=wait_for_dismiss)

    def log_line(self, msg: str) -> None:
        self.query_one("#log", RichLog).write(_safe_markup(msg))

    def megawan(self, mood: str, line: str | None = None, **facts) -> None:
        """Tell the mascot what just happened. Mood is one of MASCOT_MOODS; `line` is an
        optional remark (shown only when dialogue is on); `facts` carry real numbers a remark
        may quote (new=, gone=, count=...). Never raises: the mascot is decoration."""
        if not self.core.settings.show_mascot:
            return
        try:
            for w in self.query("Megawan"):
                w.react(mood, line, **facts)
        except Exception:  # noqa: BLE001
            _log.debug("mascot reaction failed", exc_info=True)

    def notify(self, message, *, title: str = "", severity="information", timeout=None, markup: bool = True):
        if markup and isinstance(message, str):
            from textual.content import Content
            try:
                Content.from_markup(message)
            except Exception:
                markup = False      # untrusted text (file names, bot replies): show it literally
        return super().notify(message, title=title, severity=severity, timeout=timeout, markup=markup)

    def _focus_tab(self, tab: str) -> None:
        pane = self.query_one(f"#{tab}", TabPane)
        if tab == "search":
            self.query_one(SearchPane).focus_default()
            return
        tables = pane.query(DataTable)
        if tables:
            tables.first().focus()
        else:
            # Don't leave focus on a widget in the tab we just left: TabbedContent
            # follows focus and would switch straight back to it.
            dash = pane.query(Dashboard)
            if dash:
                dash.first().focus()
            else:
                self.set_focus(None)

    def action_tab(self, tab: str) -> None:
        if isinstance(self.screen, ModalScreen):
            return
        if isinstance(self.focused, Input):
            return
        self.query_one(TabbedContent).active = tab
        self._focus_tab(tab)
        if tab == "dash":
            self.query_one(Dashboard).refresh_stats(self.core)

    @on(TabbedContent.TabActivated)
    def _activated(self, e: TabbedContent.TabActivated) -> None:
        pid = e.pane.id
        for cls in (LibraryPane, ReviewPane, OrganizePane, DiscoverPane):
            for p in e.pane.query(cls):
                if hasattr(p, "reload") and cls in (LibraryPane, ReviewPane):
                    p.reload()
        self._focus_tab(pid)

    def action_downloads(self) -> None:
        self.push_screen(DownloadsScreen())

    async def action_quit(self) -> None:
        if self._scan_cancel is not None:
            self._scan_cancel.set()   # scans are read-only: just stop; the next one picks up from scratch
        org = self.query_one(OrganizePane)
        if not org._applying:
            self.exit()
            return

        def go(ok: bool | None) -> None:
            if not ok:
                return
            org._stop_apply = True
            self.notify("stopping the apply, then quitting…")

            def check() -> None:
                if not org._applying:
                    self.exit()
            self.set_interval(0.2, check)
        self.push_screen(Confirm("Files are still being organized.\n\nStop after the current file and quit? "
                                 "Everything done so far stays done; the rest stays approved for the next ctrl+x."), go)

    def action_help(self) -> None:
        self.push_screen(HelpScreen())

    _manga_core: Core | None = None

    def action_manga(self) -> None:
        """Switch to manga mode: the same Discover and library, on the manga catalog."""
        if isinstance(self.screen, (ModalScreen, MangaScreen)) or isinstance(self.focused, Input):
            return
        if self._manga_core is None:
            self._manga_core = Core(paths=self.core.paths, _settings=self.core.settings, recover=False, medium="manga")
        self.push_screen(MangaScreen(self._manga_core))

    def get_system_commands(self, screen):
        """ctrl+p palette: every screen and global action, searchable by name."""
        from textual.app import SystemCommand
        yield from super().get_system_commands(screen)
        for key, tab, name, what in (("1", "dash", "Home", "stats, continue watching, activity log"),
                                     ("2", "lib", "Library", "your anime: rate, tag, play, episodes"),
                                     ("3", "review", "Review", "check uncertain matches"),
                                     ("4", "org", "Organize", "plan, approve and apply file organization"),
                                     ("5", "disc", "Discover", "recommendations and rapid review"),
                                     ("6", "dup", "Duplicates", "duplicate and alternate releases"),
                                     ("7", "hist", "History", "applied plans and rollback"),
                                     ("8", "search", "Search", "nyaa and XDCC")):
            yield SystemCommand(f"Go to {name}  ({key})", what, lambda t=tab: self.action_tab(t))
        yield SystemCommand("Manga mode  (M)", "manga picks, reading list, Mihon backup import", self.action_manga)
        yield SystemCommand("Scan all folders  (S)", "read-only rescan in the background", self.action_scan)
        yield SystemCommand("Downloads  (ctrl+d)", "torrents waiting for the client, XDCC progress",
                            self.action_downloads)
        yield SystemCommand("Update the offline catalog  (C)", "download and import the anime database",
                            self.action_catalog)
        yield SystemCommand("Sync watch history from Plex", "brings in what you watched there; Plex is not changed",
                            self.action_plex)
        yield SystemCommand("Keys  (?)", "every key binding", self.action_help)
        st = self.core.settings
        state = "on" if st.plex.sync_on_start else "off"
        yield SystemCommand(f"Plex sync at startup: {state} → turn {'off' if state == 'on' else 'on'}",
                            "bring in new Plex history each time AnimeHound opens", self.toggle_plex_start)
        for attr, label, help_ in (("show_mascot", "Megawan", "the mascot on the Home tab"),
                                   ("mascot_dialogue", "Megawan's remarks", "his occasional one-liners"),
                                   ("reduced_motion", "Reduced motion", "no mascot animation")):
            state = "on" if getattr(st, attr) else "off"
            yield SystemCommand(f"{label}: {state} → turn {'off' if state == 'on' else 'on'}", help_,
                                lambda a=attr: self.toggle_setting(a))
        from ..limits import LIMITS, state
        for x in LIMITS:
            if x.off:
                off = state(st, x) == "off"
                yield SystemCommand(f"Limit {x.name}: {'off → turn on' if off else 'on → turn off'}", f"leaves out {x.what}",
                                    lambda n=x.name: self.toggle_limit(n))

    def toggle_limit(self, name: str) -> None:
        """Command palette: switch one of the limits in LIMITS.md."""
        from ..limits import BY_NAME, state, switch
        on = state(self.core.settings, BY_NAME[name]) == "off"
        switch(self.core.settings, name, on)
        self.core.save_settings()
        note = f". It {BY_NAME[name].note}" if BY_NAME[name].note else ""
        self.notify((f"left out again: {BY_NAME[name].what}" if on else f"no longer left out: {BY_NAME[name].what}") + note,
                    title=f"Limit {name}: {'on' if on else 'off'}", timeout=6)

    def toggle_setting(self, attr: str) -> None:
        st = self.core.settings
        setattr(st, attr, not getattr(st, attr))
        self.core.save_settings()
        for w in self.query("Megawan"):          # the mascot widget re-reads its settings
            if hasattr(w, "apply_settings"):
                w.apply_settings()
            elif attr == "show_mascot":
                w.display = st.show_mascot
        self.notify(f"{attr.replace('_', ' ')}: {'on' if getattr(st, attr) else 'off'}", timeout=3)

    _scan_cancel: threading.Event | None = None
    _quick_running = False
    _quick_since: float | None = None   # start of the previous check; entries modified after it are rescanned

    def _waiting_tick(self) -> None:
        """Torrents picked while the client was closed go out once it's reachable."""
        try:
            n = self.core.db.scalar("SELECT count(*) FROM downloads WHERE source='nyaa' AND status='waiting'")
        except Exception:
            return
        if n:
            self.send_waiting(None, quiet=True)

    def send_waiting(self, ids: list[int] | None, quiet: bool = False) -> None:
        if self._sending_waiting:
            return
        self._sending_waiting = True
        self._send_waiting(ids, quiet)

    @work(thread=True, group="send-waiting")
    def _send_waiting(self, ids: list[int] | None, quiet: bool) -> None:
        from ..downloads import Downloads
        core = None
        try:
            core = Core(paths=self.core.paths, recover=False)
            results = Downloads(core).retry(ids)
        except Exception as e:  # noqa: BLE001
            results, err = [], str(e)
        else:
            err = ""
        finally:
            if core is not None:
                core.db.close()
            self._sending_waiting = False
        sent = [r for r in results if r.status == "sent"]
        failed = [r for r in results if r.status == "failed"]
        if sent:
            self.call_from_thread(self.notify, f"sent {len(sent)} waiting torrent(s) to {sent[0].client}",
                                  title="Torrent added", timeout=8)
        if failed:
            self.call_from_thread(self.notify, f"{len(failed)} torrent(s) refused: {failed[0].message}",
                                  severity="error", timeout=10)
        if not quiet and not sent and not failed:
            msg = err or (results[0].message if results else "nothing to send")
            self.call_from_thread(self.notify, msg, severity="warning", timeout=8)

    def _quick_tick(self) -> None:
        if self._scan_cancel is not None or self._quick_running:
            return
        self._quick_running = True
        self._run_quick_scan()

    @work(thread=True, group="quick-scan")
    def _run_quick_scan(self) -> None:
        start = time.time()
        core = None
        try:
            core = Core(paths=self.core.paths, recover=False)
            st = core.scanner().quick_scan(self._quick_since)
        except Exception as e:  # noqa: BLE001 - a failed check just waits for the next one
            _log.warning("quick scan failed: %s", e)
            return
        finally:
            self._quick_running = False
            if core is not None:
                core.db.close()   # runs every minute: don't leak a connection each time
        self._quick_since = start
        if not (st.releases_new or st.releases_changed):
            return
        names = ", ".join(st.new_names[:3]) + (f" (+{len(st.new_names) - 3} more)" if len(st.new_names) > 3 else "")
        msg = (f"added {st.releases_new} new download(s): {names}" if st.releases_new else
               f"{st.releases_changed} download(s) changed or finished")
        self.call_from_thread(self.log_line, f"[green]{_e(msg)}[/]")
        self.call_from_thread(self.notify, msg, timeout=8)
        self.call_from_thread(self.megawan, "match", new=st.releases_new, changed=st.releases_changed)
        self.call_from_thread(self._after_scan)

    def action_scan(self, auto: bool = False) -> None:
        if self._scan_cancel is not None:
            self.notify("a scan is already running — progress is shown in the title bar")
            return
        if not self.core.scanner().roots():
            self.notify("no folders to scan yet — add them with: animehound setup", severity="warning")
            return
        self._scan_cancel = threading.Event()
        self._quick_since = time.time()
        self.notify(("last scan was a while ago — " if auto else "")
                    + "scanning your folders in the background (read-only; keep using the app)")
        self._run_scan(self._scan_cancel)

    @work(thread=True, group="scan")
    def _run_scan(self, cancel: threading.Event) -> None:
        core = Core(paths=self.core.paths, recover=False)  # own DB connection in this thread
        last = [0.0]

        def progress(i: int, n: int, name: str) -> None:
            now = time.monotonic()
            if now - last[0] >= 0.5 or i == n:
                last[0] = now
                self.call_from_thread(setattr, self, "title", f"AnimeHound · scanning {i}/{n}")
        self.call_from_thread(self.log_line, "scanning…")
        self.call_from_thread(self.megawan, "scanning")
        try:
            _, st = core.scanner().scan(progress=progress, cancel=cancel)
        except Exception as e:  # noqa: BLE001 - reported, never fatal
            _log.exception("scan failed")
            self.call_from_thread(self.notify, f"scan failed: {e}", severity="error", timeout=10)
            self.call_from_thread(self.megawan, "error")
            return
        finally:
            core.db.close()
            self._scan_cancel = None
            self.call_from_thread(setattr, self, "title", self.TITLE)
        if cancel.is_set():
            return
        msg = (f"scan done: {st.releases_new} new, {st.releases_changed} changed, {st.releases_missing} gone "
               f"({st.releases_seen} releases)")
        self.call_from_thread(self.log_line, f"[green]{msg}[/] {st.by_class}")
        for u in st.roots_unavailable:
            self.call_from_thread(self.log_line, f"[yellow]unavailable: {_e(u)}[/]")
        if st.errors:   # unreadable folders, undecodable names... (full list in the log file)
            self.call_from_thread(self.log_line, f"[yellow]{len(st.errors)} item(s) could not be read:[/] "
                              + "; ".join(_e(x) for x in st.errors[:5]) + (" …" if len(st.errors) > 5 else ""))
        self.call_from_thread(self.notify, msg + ("" if not st.roots_unavailable else
                                                  f"\n{len(st.roots_unavailable)} folder(s) unavailable"),
                              timeout=10)
        self.call_from_thread(self.megawan, "offline" if st.roots_unavailable else "match" if st.releases_new else "idle",
                              new=st.releases_new, changed=st.releases_changed, gone=st.releases_missing,
                              unavailable=len(st.roots_unavailable))
        self.call_from_thread(self._after_scan)

    def _after_scan(self) -> None:
        self.query_one(Dashboard).refresh_stats(self.core)
        for pane in (LibraryPane, ReviewPane, OrganizePane):
            try:
                self.query_one(pane).reload()
            except Exception:  # noqa: BLE001 - a pane that can't refresh just shows old data
                pass

    _plex_running = False

    def toggle_plex_start(self) -> None:
        p = self.core.settings.plex
        p.sync_on_start = not p.sync_on_start
        self.core.save_settings()
        self.notify(f"Plex sync at startup: {'on' if p.sync_on_start else 'off'}", timeout=3)

    def action_plex(self, auto: bool = False) -> None:
        if not self._plex_running:
            self._plex_running = True
            if not auto:
                self.notify("reading your watch history from Plex…", timeout=4)
            self._run_plex(auto)

    @work(thread=True, group="plex")
    def _run_plex(self, auto: bool) -> None:
        core = Core(paths=self.core.paths, recover=False)
        try:
            r = core.sync_plex()
        except Exception as e:  # noqa: BLE001 - reported, never fatal
            _log.warning("Plex sync failed: %s", e)
            self.call_from_thread(self.log_line, f"[yellow]Plex: {_e(e)}[/]")
            if not auto:
                self.call_from_thread(self.notify, str(e), title="Plex", severity="error", timeout=12)
            return
        finally:
            core.db.close()
            self._plex_running = False
        msg = r.summary()
        if r.unsure:
            msg += f". Not confirmed as anime yet, see Review: {', '.join(list(r.unsure)[:4])}"
        self.call_from_thread(self.log_line, f"Plex: {_e(msg)}")
        if r.new or r.ratings or not auto:
            self.call_from_thread(self.notify, msg, title="From Plex", timeout=10)
        if r.new or r.ratings:
            self.call_from_thread(self._after_scan)

    _catalog_running = False

    def action_catalog(self) -> None:
        """C: update the anime catalog in the background. A second press only says that it is running."""
        if self._catalog_running:
            self.notify("the catalog is already being updated — progress is shown in the title bar", timeout=4)
            return
        self._catalog_running = True
        self.notify("updating the anime catalog; this takes about a minute, and you can keep using the app", timeout=8)
        self.log_line("updating the anime catalog…")
        self._run_catalog()

    @work(thread=True, group="catalog")
    def _run_catalog(self) -> None:
        core = Core(paths=self.core.paths, recover=False)
        try:
            st = core.update_catalog(say=lambda text: self.call_from_thread(setattr, self, "title", f"AnimeHound · {text}"))
            date = core.db.kv_get("catalog.offline_db.last_update") or "?"
        except Exception as e:  # noqa: BLE001 - reported, never fatal
            _log.exception("catalog update failed")
            self.call_from_thread(self.log_line, f"[red]the catalog could not be updated: {_e(e)}[/]")
            self.call_from_thread(self.notify, f"{e}\n\nPress C to try again.", title="The catalog could not be updated",
                                  severity="error", timeout=15)
            return
        finally:
            core.db.close()
            self._catalog_running = False
            self.call_from_thread(setattr, self, "title", self.TITLE)
        msg = f"{st['inserted']:,} new anime; the catalog is from {date}"
        if st.get("details_error"):
            msg += f". Synopses and fan recommendations could not be added: {st['details_error']}"
        self.call_from_thread(self.log_line, f"[green]catalog updated:[/] {_e(msg)}")
        self.call_from_thread(self.notify, msg, title="Catalog updated", timeout=12)
        self.call_from_thread(self._after_scan)


def main() -> int:
    from ..core import setup_logging
    core = Core()
    setup_logging(core.paths)
    AnimeHoundTUI(core).run()
    return 0


if __name__ == "__main__":
    main()
