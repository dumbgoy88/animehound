"""Cover cache hardening (ported from manga_maintainer)."""

import io

import pytest
from PIL import Image

from animehound.library import artwork


def test_rejects_non_public_urls():
    assert not artwork._public_url("http://example.com/a.jpg")
    assert not artwork._public_url("https://127.0.0.1/a.jpg")
    assert not artwork._public_url("https://user:pw@example.com/a.jpg")
    assert not artwork._public_url("file:///etc/passwd")


def test_decode_normalizes_and_limits():
    buf = io.BytesIO()
    Image.new("RGB", (1000, 1500), "pink").save(buf, format="JPEG")
    png = artwork._decode_thumbnail(buf.getvalue())
    with Image.open(io.BytesIO(png)) as im:
        assert im.format == "PNG" and im.width <= artwork.THUMBNAIL_SIZE[0]
    with pytest.raises(Exception):
        artwork._decode_thumbnail(b"not an image")


def test_failed_fetch_is_cooled_down(tmp_path):
    cc = artwork.CoverCache(tmp_path)
    assert cc.fetch("https://127.0.0.1/x.jpg") is None
    status, path, _ = cc.lookup("https://127.0.0.1/x.jpg")
    assert status == "unavailable" and path is None
