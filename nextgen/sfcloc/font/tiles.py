"""SNES planar tile helpers (2bpp) and optional glyph rendering via Pillow."""
from __future__ import annotations

from ..core import ConfigError


def encode_2bpp(pixels: list[list[int]]) -> bytes:
    """8x8 grid of values 0..3 -> 16 bytes (row-interleaved bitplanes 0/1)."""
    if len(pixels) != 8 or any(len(r) != 8 for r in pixels):
        raise ValueError("expected an 8x8 pixel grid")
    out = bytearray()
    for row in pixels:
        p0 = p1 = 0
        for x, v in enumerate(row):
            if not 0 <= v <= 3:
                raise ValueError("pixel value out of range 0..3")
            p0 |= (v & 1) << (7 - x)
            p1 |= ((v >> 1) & 1) << (7 - x)
        out += bytes((p0, p1))
    return bytes(out)


def decode_2bpp(tile: bytes) -> list[list[int]]:
    if len(tile) != 16:
        raise ValueError("2bpp tile is 16 bytes")
    return [[((tile[2 * y] >> (7 - x)) & 1) | (((tile[2 * y + 1] >> (7 - x)) & 1) << 1) for x in range(8)]
            for y in range(8)]


def encode_1bpp_to_2bpp(rows: list[int], color: int = 1) -> bytes:
    """8 bytes of 1bpp rows -> 2bpp tile using palette index ``color`` (1..3)."""
    grid = [[color if (r >> (7 - x)) & 1 else 0 for x in range(8)] for r in rows]
    return encode_2bpp(grid)


def render_char(ch: str, font_path: str, size: int = 16, threshold: int = 128) -> list[list[int]]:
    """Render one character to a size x size 0/1 bitmap (needs Pillow + a TTF/OTF/BDF font)."""
    try:
        from PIL import Image, ImageDraw, ImageFont
    except ImportError as exc:  # pragma: no cover - exercised only without Pillow
        raise ConfigError("Pillow is required for glyph rendering: pip install pillow") from exc
    font = ImageFont.truetype(font_path, size)
    img = Image.new("L", (size, size), 0)
    ImageDraw.Draw(img).text((0, 0), ch, fill=255, font=font)
    px = img.load()
    return [[1 if px[x, y] >= threshold else 0 for x in range(size)] for y in range(size)]
