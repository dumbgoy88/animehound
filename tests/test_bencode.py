"""Exercise bencode validation and byte-exact torrent hashing."""

from hashlib import sha1
from pathlib import Path

import pytest

from animehound.torrents.bencode import BencodeError, decode, decode_with_span, encode
from animehound.torrents.torrentfile import read_torrent_file


def test_decode_and_encode() -> None:
    raw = b"d1:ali-1e0:2:\xff\x00e1:zi0e1:\xff1:xe"
    decoded = {"a": [-1, b"", b"\xff\0"], "z": 0, b"\xff": b"x"}
    assert decode(raw) == decoded
    assert encode({b"\xff": b"x", "z": 0, "a": (-1, "", b"\xff\0")}) == raw
    assert decode_with_span(raw, b"a") == (decoded, (4, 16))
    assert decode_with_span(raw, "missing") == (decoded, None)
    with pytest.raises(BencodeError, match="Duplicate"):
        encode({b"a": 1, "a": 2})


@pytest.mark.parametrize(
    "raw",
    [
        b"", b"i", b"ie", b"i01e", b"i-0e", b"i-01e", b"i+1e", b"i 1e",
        b"2:x", b"03:abc", b"1a:x", b"9" * 100 + b":", b"i" + b"9" * 5000 + b"e",
        b"x", b"le0:", b"li1e", b"di1e1:xe", b"d1:ae", b"d1:ai1e1:ai2ee",
    ],
)
def test_decode_rejects_malformed_input(raw: bytes) -> None:
    with pytest.raises(BencodeError):
        decode(raw)


def test_limits() -> None:
    with pytest.raises(BencodeError, match="nesting"):
        decode(b"l" * 10_000 + b"e" * 10_000)
    with pytest.raises(BencodeError, match="nesting"):
        decode(b"l" * 65 + b"e" * 65)
    assert isinstance(decode(b"l" * 64 + b"e" * 64), list)
    assert isinstance(decode(b"l" * 2000 + b"e" * 2000, max_depth=2000), list)
    with pytest.raises(BencodeError, match="size"):
        decode(b"4:abcd", max_size=5)
    assert decode(b"4:abcd", max_size=6) == b"abcd"
    with pytest.raises(BencodeError, match="item"):
        decode(b"d1:ale1:blee", max_items=4)
    assert decode(b"d1:ale1:blee", max_items=5) == {"a": [], "b": []}


def test_single_file_torrent(tmp_path: Path) -> None:
    info = b"d4:name8:test.mkv6:lengthi42ee"
    assert info != encode({"name": b"test.mkv", "length": 42})
    raw = (
        b"d8:announce14:https://one.io13:announce-listll14:https://one.ioe"
        b"l14:https://two.ioee7:comment4:note10:created by4:tool"
        b"13:creation datei123e4:info" + info + b"e"
    )
    path = tmp_path / "example.torrent"
    path.write_bytes(raw)
    meta = read_torrent_file(path)
    assert meta.name == "test.mkv"
    assert meta.info_hash_v1 == sha1(info, usedforsecurity=False).hexdigest()
    assert meta.files == [("test.mkv", 42)]
    assert meta.total_size == 42
    assert not meta.is_multi_file
    assert meta.comment == "note"
    assert meta.created_by == "tool"
    assert meta.creation_date == 123
    assert meta.trackers == ["https://one.io", "https://two.io"]
    assert meta.unsafe_paths == []


def test_multi_file_torrent_reports_unsafe_paths(tmp_path: Path) -> None:
    info = (
        b"d4:name5:Batch5:filesl"
        b"d6:lengthi20e4:pathl8:Season 16:01.mkvee"
        b"d6:lengthi1e4:pathl2:..1:xee"
        b"d6:lengthi2e4:pathl4:/tmpee"
        b"d6:lengthi3e4:pathl3:C:\\ee"
        b"d6:lengthi4e4:pathl0:1:xee"
        b"d6:lengthi5e4:pathl3:x\0yee"
        b"d6:lengthi6e4:pathlee"
        b"ee"
    )
    path = tmp_path / "example.torrent"
    path.write_bytes(b"d4:info" + info + b"e")
    meta = read_torrent_file(path)
    assert meta.name == "Batch"
    assert meta.info_hash_v1 == sha1(info, usedforsecurity=False).hexdigest()
    assert meta.files == [("Season 1/01.mkv", 20)]
    assert meta.total_size == 41
    assert meta.is_multi_file
    assert meta.unsafe_paths == ["../x", "/tmp", "C:\\", "/x", "x\0y", ""]
    assert meta.trackers == []


def test_single_file_torrent_reports_unsafe_name(tmp_path: Path) -> None:
    path = tmp_path / "example.torrent"
    path.write_bytes(b"d4:infod4:name6:../out6:lengthi42eee")
    meta = read_torrent_file(path)
    assert meta.files == []
    assert meta.total_size == 42
    assert meta.unsafe_paths == ["../out"]


@pytest.mark.parametrize("raw", [b"de", b"d4:infolee", b"d4:infod4:name1:x6:lengthi-1eee"])
def test_invalid_torrent_layout(tmp_path: Path, raw: bytes) -> None:
    path = tmp_path / "example.torrent"
    path.write_bytes(raw)
    with pytest.raises(BencodeError):
        read_torrent_file(path)
