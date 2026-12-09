"""Read BitTorrent v1 metainfo from a local file."""

from dataclasses import dataclass, field
from hashlib import sha1
from pathlib import Path, PureWindowsPath

from .bencode import DEFAULT_MAX_SIZE, BencodeError, Value, decode_with_span


@dataclass(slots=True)
class TorrentMeta:
    """Torrent metadata with safe paths relative to the torrent's content root.

    Unsafe paths are omitted from files and recorded for diagnostics. Total
    size still includes their declared lengths.
    """

    name: str
    info_hash_v1: str
    files: list[tuple[str, int]]
    total_size: int
    is_multi_file: bool
    comment: str | None
    created_by: str | None
    creation_date: int | None
    trackers: list[str]
    unsafe_paths: list[str] = field(default_factory=list)


def _text(value: Value | None) -> str | None:
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="backslashreplace")
    return None


def _unsafe_component(component: str) -> bool:
    return (
        component in {"", ".", ".."}
        or "/" in component
        or "\\" in component
        or "\0" in component
        or bool(PureWindowsPath(component).drive)
        # Windows strips trailing spaces and dots from ordinary path components.
        or not component.rstrip(" .")
    )


def _length(value: Value | None) -> int:
    if not isinstance(value, int) or value < 0:
        raise BencodeError("A torrent file entry requires a nonnegative integer length")
    return value


def _trackers(metainfo: dict[bytes | str, Value]) -> list[str]:
    values = [metainfo.get("announce")]
    tiers = metainfo.get("announce-list")
    if isinstance(tiers, list):
        for tier in tiers:
            if isinstance(tier, list):
                values.extend(tier)
    return list(dict.fromkeys(url for value in values if (url := _text(value))))


def read_torrent_file(path: str | Path) -> TorrentMeta:
    """Read bounded metadata and compute the SHA-1 hash over the original info bytes."""
    with Path(path).open("rb") as handle:
        data = handle.read(DEFAULT_MAX_SIZE + 1)
    metainfo, span = decode_with_span(data, "info")
    if not isinstance(metainfo, dict) or span is None:
        raise BencodeError("Missing torrent info dictionary")
    info = metainfo["info"]
    if not isinstance(info, dict):
        raise BencodeError("Invalid torrent info dictionary")
    name = _text(info.get("name.utf-8"))
    if name is None:
        name = _text(info.get("name"))
    if name is None:
        raise BencodeError("Missing torrent name")

    files: list[tuple[str, int]] = []
    unsafe_paths: list[str] = []
    total_size = 0
    is_multi_file = "files" in info
    if _unsafe_component(name):
        unsafe_paths.append(name)
    if is_multi_file:
        entries = info["files"]
        if not isinstance(entries, list) or not entries or "length" in info:
            raise BencodeError("Invalid multi-file torrent layout")
        for entry in entries:
            if not isinstance(entry, dict):
                raise BencodeError("Invalid torrent file entry")
            length = _length(entry.get("length"))
            total_size += length
            components = entry.get("path.utf-8", entry.get("path"))
            if not isinstance(components, list) or not all(
                isinstance(component, bytes) for component in components
            ):
                raise BencodeError("Invalid torrent file path")
            decoded = [
                component.decode("utf-8", errors="backslashreplace")
                for component in components
            ]
            relative_path = "/".join(decoded)
            if not decoded or any(_unsafe_component(component) for component in decoded):
                unsafe_paths.append(relative_path)
            else:
                files.append((relative_path, length))
    else:
        total_size = _length(info.get("length"))
        if not unsafe_paths:
            files.append((name, total_size))

    start, end = span
    creation_date = metainfo.get("creation date")
    return TorrentMeta(
        name=name,
        info_hash_v1=sha1(memoryview(data)[start:end], usedforsecurity=False).hexdigest(),
        files=files,
        total_size=total_size,
        is_multi_file=is_multi_file,
        comment=_text(metainfo.get("comment.utf-8")) or _text(metainfo.get("comment")),
        created_by=_text(metainfo.get("created by")),
        creation_date=creation_date if isinstance(creation_date, int) else None,
        trackers=_trackers(metainfo),
        unsafe_paths=unsafe_paths,
    )
