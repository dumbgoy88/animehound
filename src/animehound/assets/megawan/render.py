"""Regenerate the local stickers, terminal faces and desktop icon with uv run render.py (needs rsvg-convert)."""

import io
import subprocess
import xml.etree.ElementTree as ET
from pathlib import Path

from PIL import Image, ImageFilter

ROOT = Path(__file__).resolve().parent
POSES = {
    "default": "wave",
    "idle": "tucked",
    "blink": "wave closed",
    "sleep": "tucked closed zzz",
    "scanning": "tucked props",
    "searching": "wave smug",
    "match": "wave happy grin",
    "rare": "wave stars grin",
    "no_results": "tucked oh question",
    "duplicate": "tucked pair oh",
    "error": "tucked worry sweat",
    "recommend": "tucked props smug",
    "backlog": "tucked smug",
    "empty": "tucked box",
    "offline": "tucked plug worry",
    "organized": "tucked stack happy",
    "loading": "tucked motion oh",
    "night": "tucked cap smug",
    "favorite": "tucked props happy love",
}


def sticker(mood, layers):
    svg = ET.parse(ROOT / "megawan.svg")
    parts = {e.get("id"): e for e in svg.iter() if "id" in e.attrib}
    parts["wave"].set("display", "none")
    for layer in layers.split():
        parts[layer].attrib.pop("display", None)
        if layer in ("closed", "happy", "smug", "stars"):
            parts["open"].set("display", "none")
        if layer in ("grin", "oh", "worry"):
            parts["smile"].set("display", "none")
    if mood in ("no_results", "sleep", "scanning"):
        parts["head"].set("transform", "translate(0 5) rotate(-8 112 104)" if mood == "no_results" else "translate(0 5) rotate(7 112 104)")
    if mood in ("scanning", "favorite", "recommend", "duplicate"):
        parts["tucked"].set("transform", "translate(-9 2)")
        parts["right"].set("transform", "translate(9 2)")
    if mood == "loading":
        parts["head"].set("transform", "translate(0 9) rotate(8 112 104)")
        parts["tail"].set("transform", "rotate(-19 172 194)")
    if mood == "searching":
        parts["wave"].set("transform", "translate(11 -30) rotate(20 32 156)")
    if mood == "backlog":
        parts["glasses"].set("transform", "translate(0 12)")
        parts["smug"].set("transform", "translate(0 -10)")
    if mood == "error":
        parts["ears"].set("transform", "translate(-6 30) scale(1.05 .65)")
    if mood == "match":
        parts["tail"].set("transform", "rotate(-12 172 194)")
    if mood == "icon":
        for key in ("wave", "body"):
            parts[key].set("display", "none")
        for parent in list(svg.iter()):
            for child in list(parent):
                if child.get("display") == "none":
                    parent.remove(child)
        svg.getroot().attrib.update(viewBox="0 -24 225 225", width="256", height="256")
        svg.write(ROOT.parents[3] / "assets/icon.svg", encoding="utf-8")
        return
    png = subprocess.check_output(["rsvg-convert", "-w", "192"], input=ET.tostring(svg.getroot()))
    with Image.open(io.BytesIO(png)) as image:
        image.quantize(colors=192, dither=Image.Dither.NONE).save(ROOT / f"{mood}.png", optimize=True)


    # At half-cell resolution, spend the available pixels on his face. Thicken
    # the frames and smile before sampling so they survive at one pixel wide.
    parts["body"].set("display", "none")
    if mood != "searching":
        parts["wave"].set("display", "none")
    parts["lens"][0].set("stroke-width", "7")
    parts["smile"].set("stroke-width", "7")
    if mood == "empty":
        parts["oh"].attrib.pop("display")
        parts["smile"].set("display", "none")
        parts["head"].set("transform", "rotate(-5 112 104)")
    if mood == "idle":
        parts["open"].set("transform", "translate(0 4)")
    svg.getroot().attrib.update(viewBox="0 0 225 168", width="450", height="336")
    png = subprocess.check_output(["rsvg-convert"], input=ET.tostring(svg.getroot()))
    with Image.open(io.BytesIO(png)) as image:
        face = image.resize((29, 22), Image.Resampling.LANCZOS)
        face.filter(ImageFilter.UnsharpMask(1, 80, 4)).save(ROOT / f"face-{mood}.png")


if __name__ == "__main__":
    ET.register_namespace("", "http://www.w3.org/2000/svg")
    ET.register_namespace("xlink", "http://www.w3.org/1999/xlink")
    for name, layers in POSES.items():
        sticker(name, layers)
    sticker("icon", "")
