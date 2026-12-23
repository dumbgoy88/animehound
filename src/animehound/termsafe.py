"""Keep untrusted text (file and torrent names, bot replies, provider synopses)
from sending raw terminal control sequences.

Rich and Textual strip only a handful of control characters (BEL, BS, VT, FF,
CR) from text they render; ESC, the C1 range (including the 8-bit CSI/OSC
introducers) and DEL pass straight through. A file named
``"\\x1b]52;c;...\\x07.mkv"`` could then rewrite the clipboard, retitle the
window or inject Kitty graphics commands when its name is shown. Both
libraries keep their strip table in a module-level dict that every call shares,
so widening that table once covers every Text/Content built afterwards.
Escape sequences the libraries emit themselves (styles, cursor moves, images)
are produced as control Segments, never through these tables, so they are
unaffected.
"""

from __future__ import annotations

_UNSAFE = [c for c in range(0x20) if c not in (0x09, 0x0A)] + [0x7F] + list(range(0x80, 0xA0))


def harden() -> None:
    """Idempotently extend Rich's and Textual's control-code strip tables."""
    import rich.control
    tables = [rich.control._CONTROL_STRIP_TRANSLATE]
    try:
        import textual.content
        tables.append(textual.content._CONTROL_STRIP_TRANSLATE)
    except (ImportError, AttributeError):  # pragma: no cover - textual is optional for the CLI
        pass
    for table in tables:
        for c in _UNSAFE:
            table.setdefault(c, None)


def clean(text: str) -> str:
    """Drop terminal control characters from one string (for plain print paths)."""
    return text.translate({c: None for c in _UNSAFE})
