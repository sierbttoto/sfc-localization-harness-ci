import glob
from pathlib import Path

import pytest

from sfcloc.font.renderer import (
    GlyphRenderError,
    GlyphRenderer,
    decode_glyph,
    decode_tile,
    encode_glyph,
    encode_tile,
    glyph_byte_length,
)


@pytest.mark.parametrize("bpp", [1, 2, 4])
def test_planar_tile_codec_roundtrip_all_supported_depths(bpp):
    limit = 1 << bpp
    rows = [[(x * 3 + y * 5) % limit for x in range(8)] for y in range(8)]
    encoded = encode_tile(rows, bpp)
    assert len(encoded) == 8 * bpp
    assert decode_tile(encoded, bpp) == rows


@pytest.mark.parametrize("cell", [8, 16])
@pytest.mark.parametrize("bpp", [1, 2, 4])
def test_glyph_codec_roundtrip_default_order(cell, bpp):
    bitmap = [[1 if ((x * 7 + y * 11) % 5) < 2 else 0 for x in range(cell)] for y in range(cell)]
    ink = (1 << bpp) - 1
    encoded = encode_glyph(bitmap, bpp, ink=ink)
    assert len(encoded) == glyph_byte_length(cell, bpp)
    assert decode_glyph(encoded, cell, bpp) == bitmap


def test_16x16_custom_tile_order_roundtrip():
    bitmap = [[1 if x < 8 and y >= 8 else 0 for x in range(16)] for y in range(16)]
    order = "br,bl,tr,tl"
    encoded = encode_glyph(bitmap, 1, tile_order=order)
    assert decode_glyph(encoded, 16, 1, tile_order=order) == bitmap
    assert decode_glyph(encoded, 16, 1, tile_order="tl,tr,bl,br") != bitmap


def test_8x8_and_16x16_sizes_are_exact():
    assert glyph_byte_length(8, 1) == 8
    assert glyph_byte_length(8, 2) == 16
    assert glyph_byte_length(8, 4) == 32
    assert glyph_byte_length(16, 1) == 32
    assert glyph_byte_length(16, 2) == 64
    assert glyph_byte_length(16, 4) == 128


@pytest.mark.parametrize("kwargs", [
    {"bpp": 3},
    {"bpp": 2, "ink": 4},
    {"bpp": 1, "ink": 0},
    {"bpp": 2, "tile_order": "tl,tr,bl,bl"},
])
def test_encoder_rejects_invalid_bpp_ink_or_tile_order(kwargs):
    bitmap = [[0] * 16 for _ in range(16)]
    with pytest.raises(GlyphRenderError):
        encode_glyph(bitmap, kwargs.pop("bpp"), **kwargs)


def test_encoder_rejects_invalid_bitmap_and_decoder_rejects_bad_length():
    with pytest.raises(GlyphRenderError):
        encode_glyph([[0] * 8 for _ in range(7)], 1)
    with pytest.raises(GlyphRenderError):
        encode_glyph([[2] * 8 for _ in range(8)], 1)
    with pytest.raises(GlyphRenderError):
        decode_glyph(b"\x00" * 31, 16, 1)
    with pytest.raises(GlyphRenderError):
        decode_tile(b"\x00" * 15, 2)


def _font_path_with_latin_a():
    pytest.importorskip("fontTools")
    for path in glob.glob("/usr/share/fonts/**/*.ttf", recursive=True) + glob.glob("/usr/local/share/fonts/**/*.ttf", recursive=True):
        try:
            from fontTools.ttLib import TTFont
            font = TTFont(path, lazy=True)
            try:
                if 0x41 in (font.getBestCmap() or {}):
                    return path
            finally:
                font.close()
        except Exception:
            continue
    return None


def test_glyph_renderer_checks_cmap_and_render_encode_roundtrip():
    pytest.importorskip("PIL")
    pytest.importorskip("fontTools")
    path = _font_path_with_latin_a()
    if path is None:
        pytest.skip("no system TTF with Latin A is installed")
    renderer = GlyphRenderer({
        "path": path, "cell": 16, "bpp": 2, "ink": 2,
        "offset": [1, 0], "size": 12,
    })
    assert renderer.has("A")
    assert not renderer.has("\U0010FFFF")
    report = renderer.verify_roundtrip("A")
    assert report["ok"] is True
    assert report["glyph_bytes"] == 64
    assert len(renderer.bitmap("A")) == 16
    with pytest.raises(GlyphRenderError):
        renderer.encode([[0] * 8 for _ in range(8)])
    with pytest.raises(GlyphRenderError):
        renderer.bitmap("\U0010FFFF")


def test_glyph_renderer_resolves_fallback_font_path(tmp_path):
    pytest.importorskip("PIL")
    pytest.importorskip("fontTools")
    path = _font_path_with_latin_a()
    if path is None:
        pytest.skip("no system TTF with Latin A is installed")
    destination = tmp_path / "fallback.ttf"
    destination.write_bytes(Path(path).read_bytes())
    renderer = GlyphRenderer({"path": ["missing.ttf", "fallback.ttf"], "cell": 8, "bpp": 1}, root=tmp_path)
    assert renderer.has("A")
    assert renderer.glyph_bytes == 8
