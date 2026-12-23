"""Megawan's Home portrait. The half-cell sprite is drawn at native terminal resolution."""

from functools import lru_cache
from pathlib import Path
from time import monotonic

from PIL import Image
from rich.text import Text
from textual.app import ComposeResult
from textual.screen import ModalScreen
from textual.widget import Widget
from textual.widgets import Static

from .theme import BG, LAV, PANEL, PINK, style_table

ART = Path(__file__).resolve().parents[1] / "assets" / "megawan"
EMOTE_ALIASES = {"night": "sleep", "offline": "error", "loading": "scanning", "empty": "idle", "organized": "match"}
LINES = {
    "default": "I saved your place. One more episode?",
    "empty": "An empty shelf! I call dibs on the OVA section.",
    "idle": "I've been guarding your collection.",
    "sleep": "Just resting my eyes…",
    "night": "Just one more episode…",
    "offline": "I couldn't reach every folder on the last scan.",
    "scanning": "Sniffing through the stacks…",
    "searching": "Where did I put my glasses?",
    "match": "Look what I dug up!",
    "rare": "This one's going in the special cabinet.",
    "no_results": "Nothing under the couch, either.",
    "duplicate": "Wait. I'm seeing double.",
    "recommend": "Trust me. My taste in OVAs is impeccable.",
    "backlog": "We could actually watch some of these.",
    "organized": "All tucked away. Headpats, please.",
    "favorite": "Top shelf it is! ♥",
}


def _portrait(pose: str, background: str) -> Image.Image:
    # Half-cell renderers drop transparency. Composite against the pane first.
    with Image.open(ART / f"face-{pose}.png") as pixels:
        canvas = Image.new("RGB", pixels.size, background)
        canvas.paste(pixels, mask=pixels)
    return canvas


@lru_cache(maxsize=24)
def sprite(pose: str) -> Text:
    """Pack two rows of the rendered portrait into each terminal cell."""
    canvas = _portrait(pose, PANEL)
    face = Text(no_wrap=True)
    for y in range(0, canvas.height, 2):
        if y:
            face.append("\n")
        for x in range(canvas.width):
            top, bottom = (canvas.getpixel((x, row)) for row in (y, y + 1))
            face.append("▀", "#%02x%02x%02x" % top + " on #%02x%02x%02x" % bottom)
    return face


@lru_cache(maxsize=1)
def cover_placeholder():
    return _portrait("idle", BG)


class EmptyState(Static):
    """A single line above the table, leaving its focus and shortcuts intact."""

    def on_mount(self):
        # Discover has no initial reload until a recommendation run exists.
        self.call_after_refresh(self._setup)

    def _setup(self):
        style_table(self.parent.table)
        update_empty_state(self.parent)


def update_empty_state(pane):
    empty = not pane.table.row_count
    pane.set_class(empty, "no-rows")
    settings = pane.app.core.settings
    pane.query_one(EmptyState).display = empty and settings.show_mascot and settings.mascot_dialogue


class Megawan(Widget, can_focus=False):
    mood = "default"
    last_line = ""
    _spoke = float("-inf")
    _nap = None
    _blink_timer = None
    _restore = None

    def __init__(self, cover_class, **kwargs):
        super().__init__(**kwargs)
        self.text_only = cover_class is None
        self.portrait = None
        if not self.text_only:
            from textual_image import renderable
            from textual_image.widget import HalfcellImage, TGPImage
            if cover_class is not HalfcellImage and renderable.Image is renderable.TGPImage:
                self.portrait = TGPImage(ART / "default.png", classes="cover")
        self.face = self.portrait or Static()
        self.set_class(self.text_only, "emote")

    def compose(self) -> ComposeResult:
        yield self.face

    def on_mount(self):
        if self.portrait is not None:
            self.app.screen_change_signal.subscribe(self, self._resume)
        self.apply_settings()

    def apply_settings(self):
        settings = self.app.core.settings
        self.display = settings.show_mascot
        for remark in self.screen.query(EmptyState):
            remark.display = remark.parent.has_class("no-rows") and self.display and settings.mascot_dialogue
        for cover in self.screen.query(".mascot-cover"):
            cover.display = self.display
        bubble = self.screen.query_one("#speech", Static)
        bubble.display = self.display and settings.mascot_dialogue
        if not bubble.display:
            bubble.update("")
        elif not bubble.content:
            bubble.update(Text(" Megawan  ✦  Archive club", style=LAV))

        for timer in (self._blink_timer, self._nap, self._restore):
            if timer:
                timer.stop()
        self._blink_timer = self._nap = self._restore = None
        if not self.display:
            if self.portrait is not None:
                self.portrait.image = None
            return
        self._paint(self.mood)
        if not settings.reduced_motion:
            self._blink_timer = self.set_interval(9, self._blink)
            self.wake()

    def _resume(self, screen):
        # A modal may have saved a blink frame, or a scan may have finished behind it.
        if self.display and screen is self.screen:
            self._paint(self.mood)

    def wake(self):
        if not self.display or self.app.core.settings.reduced_motion:
            return
        if self.mood == "sleep":
            self.react("default")
            return
        if self._nap:
            self._nap.stop()
        self._nap = self.set_timer(600, lambda: self.react("sleep"))

    def _blink(self):
        if self.mood == "default" and self.is_on_screen and not isinstance(self.app.screen, ModalScreen):
            self._paint("blink")
            self._restore = self.set_timer(.18, lambda: self._paint(self.mood))

    def _paint(self, mood):
        if self.portrait is not None:
            image = ART / f"{mood}.png"
            if not isinstance(self.app.screen, ModalScreen) and self.portrait.image != image:
                self.portrait.image = image
            return
        pose = EMOTE_ALIASES.get(mood, mood)
        if self.text_only:
            eyes = {"sleep": "−ᴥ−", "blink": "−ᴥ−", "match": "^ᴥ^", "error": "ó_ò",
                    "favorite": "♥ᴥ♥", "no_results": "o_o"}.get(pose, "・ᴥ・")
            self.face.update(Text(f"U{eyes}U", style=PINK))
        else:
            self.face.update(sprite(mood))

    def on_click(self):
        if not self.app.core.settings.reduced_motion:
            self.wake()
            self._paint("favorite")
            if self._restore:
                self._restore.stop()
            self._restore = self.set_timer(1, lambda: self._paint(self.mood))

    def react(self, mood, line=None, **facts):
        self.mood = mood
        self._paint(mood)
        if mood != "sleep":
            self.wake()
        if not self.app.core.settings.mascot_dialogue:
            return
        if line is None and mood == "match" and facts.get("new"):
            line = f"New arrivals on my desk — {facts['new']}!"
        line = line or LINES.get(mood)
        bubble = self.screen.query_one("#speech", Static)
        if line and line != self.last_line and monotonic() - self._spoke >= 12:
            self.last_line = line
            self._spoke = monotonic()
            bubble.update(Text.assemble((" Megawan  ", f"bold {PINK}"), line))
        else:
            bubble.update(Text(" Megawan  ✦  Archive club", style=LAV))
