"""Verify fixture manifests, sparsity, and filesystem edge cases."""

from pathlib import Path

from fixtures.make_library import build_library, build_mixed_torrent


def test_library_manifest(tmp_path: Path) -> None:
    root = tmp_path / "library"
    manifest = build_library(root)
    members = {path for entry in manifest.values() for path in entry["files"]}
    assert members == {
        path.relative_to(root).as_posix()
        for path in root.rglob("*")
        if path.is_file() or path.is_symlink()
    }
    assert {entry["classification"] for entry in manifest.values()} == {
        "anime", "non_anime", "uncertain"
    }

    frieren = "[SubsPlease] Sousou no Frieren - 01 (1080p) [ABCD1234].mkv"
    original = root / frieren
    hardlink = root / frieren.replace(".mkv", " (copy).mkv")
    duplicate = root / "[OtherGroup] Sousou no Frieren - 01 [1080p].mkv"
    assert original.samefile(hardlink)
    assert not original.samefile(duplicate)
    assert manifest[frieren]["title"] == manifest[duplicate.name]["title"] == "Sousou no Frieren"
    assert len(manifest["Banana Fish (2018) Complete"]["files"]) == 24
    broken = root / "Broken Link.mkv"
    assert broken.is_symlink() and not broken.exists()

    videos = [root / member for member in members if (root / member).suffix in {".mkv", ".mp4"}]
    for video in videos:
        if not video.is_symlink():
            stats = video.stat()
            assert stats.st_size >= 64 * 1024 * 1024
            assert stats.st_blocks * 512 < stats.st_size // 100


def test_mixed_torrent_manifest(tmp_path: Path) -> None:
    manifest = build_mixed_torrent(tmp_path)
    folder, = [path for path in tmp_path.iterdir() if path.is_dir()]
    batch = manifest[folder.name]
    assert batch["classification"] == "uncertain"
    assert {manifest[path]["classification"] for path in batch["files"]} == {"anime", "non_anime"}
    for path in batch["files"]:
        assert (tmp_path / path).is_file()
