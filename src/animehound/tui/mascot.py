"""Megawan's Home portrait. The half-cell sprite is drawn at native terminal resolution."""

from pathlib import Path
from time import monotonic

from rich.text import Text
from textual.app import ComposeResult
from textual.screen import ModalScreen
from textual.widget import Widget
from textual.widgets import Static

from .theme import LAV, MINT, PANEL, PINK

ART = Path(__file__).resolve().parents[1] / "assets" / "megawan"
SPRITE_ALIASES = {"night": "sleep", "offline": "error", "loading": "scanning", "empty": "idle", "organized": "match"}
LINES = {
    "default": "I saved your place. One more episode?",
    "empty": "An empty shelf! I call dibs on the OVA section.",
    "idle": "I've been guarding your collection.",
    "sleep": "Just resting my eyes…",
    "night": "Just one more episode…",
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

# Two pixel rows per cell. Keep the glasses and highlights crisp even without graphics.
FUR = "#fff7e7"
COLORS = {".": PANEL, "k": "#4b3051", "w": FUR, "p": "#ff98aa", "s": "#ffda78",
          "l": LAV, "m": MINT, "b": "#9ad9ff", "r": "#c87b92"}
SPRITE = (
    "...ww............ww....",
    "...wpww..ww.ww.wwpw....",
    "...wppwwwwwwwwswppw....",
    "...wppwwwwwwwssswww....",
    "...wwkkkkkwwwkkkkkw....",
    "..wwkwwwwwkwkwwwwwkw...",
    "..wkkwwkkwkkkwwkkwkk...",
    "..wwkwwrkwkwkwwrkwkw...",
    ".wwwkwwwwwkwkwwwwwkww..",
    "..wppkkkkkwkwkkkkkppw..",
    ".wwppwwwwwwwwwwwwwppww.",
    "...wwwwwwkwkwkwwwwww..w",
    ".....wwwwwkwkwwwww...ww",
    "....lllpwwwwwwwplll.www",
    "...llllmlppspplmllllwpw",
    "...llmmmlllslllmmmllwp.",
    "....mwwwmlllllmwwwmww..",
    ".....www..lll..www.....",
)
EYES = {
    "sleep": ("wwwww", "wkkkw"), "blink": ("wwwww", "wkkkw"),
    "match": ("wwkww", "wkwkw"), "favorite": ("wpwpw", "wwpww"),
    "rare": ("wsssw", "wwsww"), "error": ("wwkww", "wbkbw"),
    "recommend": ("wkkkw", "wwkww"), "backlog": ("wkkkw", "wwkww"),
    "no_results": ("wkkkw", "wkwkw"), "searching": ("wkkww", "wrkww"),
    "scanning": ("wwkkw", "wwrkw"), "duplicate": ("wkwww", "wrwww"),
}


def sprite(pose: str) -> Text:
    pixels = list(SPRITE)
    if pose in EYES:
        for row, eye in enumerate(EYES[pose], 6):
            line = pixels[row]
            pixels[row] = line[:5] + eye + line[10:13] + eye + line[18:]
    if pose in ("scanning", "recommend", "favorite", "duplicate"):
        pixels[15:18] = ["...llmmmmbbbbbmmmmllwp.", "....mwwwmbbkbbmwwwmww..", ".....www.bbbbb.www....."]
    result = Text(no_wrap=True)
    for i in range(0, len(pixels), 2):
        if i:
            result.append("\n")
        for top, bottom in zip(pixels[i], pixels[i + 1], strict=True):
            result.append("▀", f"{COLORS[top]} on {COLORS[bottom]}")
    return result


class Megawan(Widget, can_focus=False):
    mood = "default"
    _last_line = ""
    _spoke = float("-inf")
    _nap = None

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
        if not self.app.core.settings.reduced_motion:
            self.set_interval(9, self._blink)
            self.wake()

    def _resume(self, screen):
        # A modal may have saved a blink frame, or a scan may have finished behind it.
        if screen is self.screen:
            self._paint(self.mood)

    def wake(self):
        if self.app.core.settings.reduced_motion:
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
            self.set_timer(.18, lambda: self._paint(self.mood))

    def _paint(self, mood):
        if self.portrait is not None:
            image = ART / f"{mood}.png"
            if not isinstance(self.app.screen, ModalScreen) and self.portrait.image != image:
                self.portrait.image = image
            return
        pose = SPRITE_ALIASES.get(mood, mood)
        if self.text_only:
            eyes = {"sleep": "-ω-", "blink": "-ω-", "match": "^ω^", "error": "ó_ò",
                    "favorite": "♥ω♥", "no_results": "o_o"}.get(pose, "oωo")
            self.face.update(Text(f"U·{eyes}·U", style=PINK))
        else:
            self.face.update(sprite(pose))

    def on_click(self):
        if not self.app.core.settings.reduced_motion:
            self.wake()
            self._paint("favorite")
            self.set_timer(1, lambda: self._paint(self.mood))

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
        if line and line != self._last_line and monotonic() - self._spoke >= 12:
            self._last_line = line
            self._spoke = monotonic()
            bubble.update(Text.assemble((" Megawan  ", f"bold {PINK}"), line))
        else:
            bubble.update(Text(" Megawan  ✦  Archive club", style=LAV))
