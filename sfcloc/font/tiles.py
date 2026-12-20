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



def encode_1bpp_tile(pixels: list[list[int]]) -> bytes:
    """Encode one 8x8 monochrome tile as eight MSB-left row bytes."""
    if len(pixels) != 8 or any(len(row) != 8 for row in pixels):
        raise ValueError("expected an 8x8 pixel grid")
    out = bytearray()
    for row in pixels:
        value = 0
        for x, pixel in enumerate(row):
            if pixel not in (0, 1):
                raise ValueError("1bpp pixels must be 0 or 1")
            value |= pixel << (7 - x)
        out.append(value)
    return bytes(out)


def decode_1bpp_tile(tile: bytes) -> list[list[int]]:
    """Decode one eight-byte 8x8 monochrome tile."""
    if len(tile) != 8:
        raise ValueError("1bpp tile is 8 bytes")
    return [[(tile[y] >> (7 - x)) & 1 for x in range(8)] for y in range(8)]


def encode_1bpp_16x16(pixels: list[list[int]]) -> bytes:
    """Encode a 16x16 glyph into 32 bytes ordered TL, TR, BL, BR."""
    if len(pixels) != 16 or any(len(row) != 16 for row in pixels):
        raise ValueError("expected a 16x16 pixel grid")
    tiles = []
    for y0, x0 in ((0, 0), (0, 8), (8, 0), (8, 8)):
        part = [[pixels[y0 + y][x0 + x] for x in range(8)] for y in range(8)]
        tiles.append(encode_1bpp_tile(part))
    return b"".join(tiles)


def decode_1bpp_16x16(data: bytes) -> list[list[int]]:
    """Decode a 32-byte TL, TR, BL, BR 16x16 glyph representation."""
    if len(data) != 32:
        raise ValueError("16x16 1bpp glyph is 32 bytes")
    out = [[0] * 16 for _ in range(16)]
    for tile_index, (y0, x0) in enumerate(((0, 0), (0, 8), (8, 0), (8, 8))):
        tile = decode_1bpp_tile(data[tile_index * 8:(tile_index + 1) * 8])
        for y in range(8):
            out[y0 + y][x0:x0 + 8] = tile[y]
    return out


def _font_cell_offsets(cell: int) -> tuple[int, int, int, int]:
    if not 0 <= cell < 1024:
        raise ValueError("16x16 font cell index must be in 0..1023")
    base = (cell >> 3) * 0x100 + (cell & 7) * 0x10
    return base, base + 8, base + 0x80, base + 0x88


def read_1bpp_16x16_cell(atlas: bytes, cell: int) -> list[list[int]]:
    """Read a glyph from the game's 8-cells-wide 1bpp font atlas (32 KiB)."""
    if len(atlas) != 0x8000:
        raise ValueError("font atlas must be exactly 0x8000 bytes (1024 cells)")
    offsets = _font_cell_offsets(cell)
    packed = b"".join(atlas[o:o + 8] for o in offsets)
    return decode_1bpp_16x16(packed)


def write_1bpp_16x16_cell(atlas: bytes, cell: int, pixels: list[list[int]]) -> bytes:
    """Return a copied atlas with one 16x16 glyph written in TL/TR/BL/BR tile layout."""
    if len(atlas) != 0x8000:
        raise ValueError("font atlas must be exactly 0x8000 bytes (1024 cells)")
    packed = encode_1bpp_16x16(pixels)
    out = bytearray(atlas)
    for i, offset in enumerate(_font_cell_offsets(cell)):
        out[offset:offset + 8] = packed[i * 8:(i + 1) * 8]
    return bytes(out)
