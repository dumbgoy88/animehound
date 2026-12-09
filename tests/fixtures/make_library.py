"""Create synthetic torrent-style libraries with sparse placeholder files."""

import os
from pathlib import Path
from typing import Literal, TypedDict

type Classification = Literal["anime", "non_anime", "uncertain"]


class Entry(TypedDict):
    """Expected classification and title for a release, plus its member paths."""

    classification: Classification
    title: str | None
    files: list[str]


type Manifest = dict[str, Entry]

_VIDEO_SIZE = 64 * 1024 * 1024
_AUDIO_SIZE = 8 * 1024 * 1024
_OTHER_SIZE = 4096


def _sparse(path: Path, size: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("xb") as handle:
        handle.truncate(size)


def _release(
    root: Path,
    manifest: Manifest,
    path: str,
    classification: Classification,
    title: str | None,
    files: list[tuple[str, int]],
) -> None:
    members = []
    for relative_path, size in files:
        member = (Path(path) / relative_path).as_posix()
        _sparse(root / member, size)
        members.append(member)
    manifest[path] = {"classification": classification, "title": title, "files": members}


def _episodes(prefix: str, count: int, suffix: str = "") -> list[tuple[str, int]]:
    return [(f"{prefix}{episode:02d}{suffix}.mkv", _VIDEO_SIZE) for episode in range(1, count + 1)]


def build_library(root: Path) -> Manifest:
    """Build a fresh synthetic library and return expectations keyed by release path.

    A loose file is a release of its own. Member paths, including extras, are
    relative to root. Titles are absent for incidental and unidentifiable files.
    """
    manifest: Manifest = {}
    frieren = "[SubsPlease] Sousou no Frieren - 01 (1080p) [ABCD1234].mkv"
    loose: list[tuple[str, Classification, str | None, int]] = [
        (frieren, "anime", "Sousou no Frieren", _VIDEO_SIZE),
        ("[OtherGroup] Sousou no Frieren - 01 [1080p].mkv", "anime", "Sousou no Frieren", _VIDEO_SIZE),
        ("Breaking.Bad.S01E01.720p.BluRay.x264-DEMAND.mkv", "non_anime", "Breaking Bad", _VIDEO_SIZE),
        ("Avatar.The.Last.Airbender.S01E01.1080p.WEB.mkv", "non_anime", "Avatar: The Last Airbender", _VIDEO_SIZE),
        ("Shoplifters.2018.JAPANESE.1080p.BluRay.x264.mkv", "non_anime", "Shoplifters", _VIDEO_SIZE),
        ("SomeApp-2.3.1-linux-x86_64.tar.gz", "non_anime", "SomeApp", _OTHER_SIZE),
        ("Setup.exe", "non_anime", None, _OTHER_SIZE),
        ("Book.pdf", "non_anime", "Book", _OTHER_SIZE),
        ("[Group] Show - 03.mkv.part", "uncertain", "Show", _OTHER_SIZE),
        ("[Group] Show - 04.mkv.!qB", "uncertain", "Show", _OTHER_SIZE),
        ("[Group] Hellsing Ultimate OVA 01 [BD].mkv", "anime", "Hellsing Ultimate", _VIDEO_SIZE),
        ("[Group] Perfect Blue (1997) [BD 1080p].mkv", "anime", "Perfect Blue", _VIDEO_SIZE),
        ("My Cool AMV (Naruto).mp4", "uncertain", "Naruto", _VIDEO_SIZE),
    ]
    for path, classification, title, size in loose:
        _release(root, manifest, path, classification, title, [("", size)])

    releases: list[tuple[str, Classification, str, list[tuple[str, int]]]] = [
        ("[Group] Gakuen Alice [1080p]", "anime", "Gakuen Alice", _episodes("[Group] Gakuen Alice - ", 5, " [1080p]")),
        ("Banana Fish (2018) Complete", "anime", "Banana Fish", _episodes("Banana Fish - ", 24)),
        (
            "NHK ni Youkoso! [BD 720p]",
            "anime",
            "NHK ni Youkoso!",
            _episodes("NHK ni Youkoso! - ", 3)
            + [("Extras/Clean Opening.mkv", _VIDEO_SIZE), ("NHK ni Youkoso! - 01.ass", _OTHER_SIZE)],
        ),
        ("Hidamari Sketch x 365", "anime", "Hidamari Sketch x 365", _episodes("Hidamari Sketch x 365 - ", 3)),
        (
            "[Judas] Mob Psycho 100 (Season 2) [BD 1080p][HEVC x265 10bit][Dual-Audio][Eng-Subs]",
            "anime",
            "Mob Psycho 100",
            [("[Judas] Mob Psycho 100 - S02E01.mkv", _VIDEO_SIZE)],
        ),
        ("Some Show", "uncertain", "Some Show", [("Season 1/Some Show S01E01.mkv", _VIDEO_SIZE)]),
        ("ようこそ実力至上主義の教室へ", "anime", "ようこそ実力至上主義の教室へ", [("01.mkv", _VIDEO_SIZE)]),
        ("Artist - Album (2019) [FLAC]", "non_anime", "Album", [("01 - Track.flac", _AUDIO_SIZE)]),
        (
            "[Batch] Cowboy Bebop (BD 1080p)",
            "anime",
            "Cowboy Bebop",
            _episodes("Cowboy Bebop/Season 1/Cowboy Bebop - ", 3),
        ),
    ]
    for path, classification, title, files in releases:
        _release(root, manifest, path, classification, title, files)

    broken = "Broken Link.mkv"
    (root / broken).symlink_to("missing-episode.mkv")
    manifest[broken] = {"classification": "uncertain", "title": None, "files": [broken]}

    hardlink = "[SubsPlease] Sousou no Frieren - 01 (1080p) [ABCD1234] (copy).mkv"
    os.link(root / frieren, root / hardlink)
    manifest[hardlink] = {"classification": "anime", "title": "Sousou no Frieren", "files": [hardlink]}
    return manifest


def build_mixed_torrent(root: Path) -> Manifest:
    """Build one mixed torrent and return a manifest with per-member expectations."""
    folder = Path("[Batch] Mixed Download")
    manifest: Manifest = {}
    _release(
        root, manifest, folder.as_posix(), "uncertain", None,
        _episodes("[Group] Cowboy Bebop - ", 2)
        + [("Setup.exe", _OTHER_SIZE), ("Extras/Book.pdf", _OTHER_SIZE)],
    )
    for path in manifest[folder.as_posix()]["files"]:
        name = Path(path).name
        classification: Classification = "anime" if name.endswith(".mkv") else "non_anime"
        title = {"Setup.exe": None, "Book.pdf": "Book"}.get(name, "Cowboy Bebop")
        manifest[path] = {"classification": classification, "title": title, "files": [path]}
    return manifest
