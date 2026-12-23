"""Generic monochrome glyph renderer and SNES planar 1/2/4bpp codec.

Font rendering is optional (Pillow + fontTools). Bitmap/tile encoding and decoding
use only the Python standard library and are deterministic.
"""
from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Iterable, Mapping, Sequence

from ..core import ConfigError

_TILE_POSITIONS = {"tl": (0, 0), "tr": (1, 0), "bl": (0, 1), "br": (1, 1)}
_SUPPORTED_BPP = (1, 2, 4)


class GlyphRenderError(ConfigError):
    """A font, glyph, bitmap, or planar encoding configuration is invalid."""


def _validate_bpp(bpp: int) -> int:
    try:
        value = int(bpp)
    except (TypeError, ValueError) as exc:
        raise GlyphRenderError("bpp must be one of 1, 2, or 4") from exc
    if value not in _SUPPORTED_BPP:
        raise GlyphRenderError("bpp must be one of 1, 2, or 4")
    return value


def _validate_bitmap(bitmap: Sequence[Sequence[int]], cell: int | None = None) -> int:
    if not isinstance(bitmap, Sequence) or not bitmap:
        raise GlyphRenderError("bitmap must be a non-empty square sequence")
    size = len(bitmap)
    if size not in (8, 16) or (cell is not None and size != cell):
        raise GlyphRenderError("bitmap dimensions must be 8x8 or 16x16 and match cell")
    for row in bitmap:
        if not isinstance(row, Sequence) or len(row) != size:
            raise GlyphRenderError("bitmap must be square")
        if any(not isinstance(pixel, (int, bool)) or pixel not in (0, 1) for pixel in row):
            raise GlyphRenderError("glyph bitmap pixels must be integer 0/1 values")
    return size


def _normalise_tile_order(tile_order: str | Iterable[str] | None, cell: int) -> list[str]:
    if cell == 8:
        return ["tl"]
    if tile_order is None:
        order = ["tl", "tr", "bl", "br"]
    elif isinstance(tile_order, str):
        order = [part.strip().lower() for part in tile_order.split(",") if part.strip()]
    else:
        order = [str(part).strip().lower() for part in tile_order]
    if len(order) != 4 or set(order) != set(_TILE_POSITIONS):
        raise GlyphRenderError("16x16 tile_order must contain tl,tr,bl,br exactly once")
    return order


def encode_tile(rows: Sequence[Sequence[int]], bpp: int) -> bytes:
    """Encode one 8x8 SNES planar tile (1, 2, or 4bpp)."""
    bpp = _validate_bpp(bpp)
    if len(rows) != 8 or any(len(row) != 8 for row in rows):
        raise GlyphRenderError("tile bitmap must be exactly 8x8")
    limit = 1 << bpp
    out = bytearray()
    # SNES planar order: row-interleaved bitplanes 0/1, then 2/3.
    for first_plane in range(0, bpp, 2):
        for y in range(8):
            for plane in (first_plane, first_plane + 1):
                if plane >= bpp:
                    break
                value = 0
                for x, pixel in enumerate(rows[y]):
                    if not isinstance(pixel, int) or not 0 <= pixel < limit:
                        raise GlyphRenderError(f"tile pixel must be an integer in 0..{limit - 1}")
                    value |= ((pixel >> plane) & 1) << (7 - x)
                out.append(value)
    return bytes(out)


def decode_tile(data: bytes, bpp: int) -> list[list[int]]:
    """Decode one 8x8 SNES planar tile (1, 2, or 4bpp)."""
    bpp = _validate_bpp(bpp)
    expected = 8 * bpp
    if len(data) != expected:
        raise GlyphRenderError(f"{bpp}bpp tile must be exactly {expected} bytes")
    rows = [[0] * 8 for _ in range(8)]
    pos = 0
    for first_plane in range(0, bpp, 2):
        for y in range(8):
            for plane in (first_plane, first_plane + 1):
                if plane >= bpp:
                    break
                value = data[pos]
                pos += 1
                for x in range(8):
                    rows[y][x] |= ((value >> (7 - x)) & 1) << plane
    return rows


def glyph_byte_length(cell: int, bpp: int) -> int:
    """Return encoded byte length for one 8x8 or 16x16 glyph."""
    if cell not in (8, 16):
        raise GlyphRenderError("cell must be 8 or 16")
    return (cell // 8) ** 2 * 8 * _validate_bpp(bpp)


def encode_glyph(
    bitmap: Sequence[Sequence[int]],
    bpp: int,
    *,
    ink: int = 1,
    tile_order: str | Iterable[str] | None = None,
) -> bytes:
    """Encode a monochrome 8x8/16x16 bitmap into SNES planar glyph bytes."""
    cell = _validate_bitmap(bitmap)
    bpp = _validate_bpp(bpp)
    if not isinstance(ink, int) or not 1 <= ink < (1 << bpp):
        raise GlyphRenderError(f"ink must be between 1 and {(1 << bpp) - 1} for {bpp}bpp")
    order = _normalise_tile_order(tile_order, cell)
    out = bytearray()
    for name in order:
        tx, ty = _TILE_POSITIONS[name]
        rows = [
            [int(bitmap[ty * 8 + y][tx * 8 + x]) * ink for x in range(8)]
            for y in range(8)
        ]
        out.extend(encode_tile(rows, bpp))
    result = bytes(out)
    expected = glyph_byte_length(cell, bpp)
    if len(result) != expected:
        raise GlyphRenderError(f"encoded glyph length {len(result)} != expected {expected}")
    return result


def decode_glyph(
    data: bytes,
    cell: int,
    bpp: int,
    *,
    tile_order: str | Iterable[str] | None = None,
) -> list[list[int]]:
    """Decode SNES planar glyph bytes to a monochrome 8x8/16x16 bitmap."""
    if cell not in (8, 16):
        raise GlyphRenderError("cell must be 8 or 16")
    bpp = _validate_bpp(bpp)
    expected = glyph_byte_length(cell, bpp)
    if len(data) != expected:
        raise GlyphRenderError(f"glyph must be exactly {expected} bytes for {cell}x{cell} {bpp}bpp")
    order = _normalise_tile_order(tile_order, cell)
    bitmap = [[0] * cell for _ in range(cell)]
    tile_bytes = 8 * bpp
    for index, name in enumerate(order):
        tx, ty = _TILE_POSITIONS[name]
        tile = decode_tile(data[index * tile_bytes:(index + 1) * tile_bytes], bpp)
        for y in range(8):
            for x in range(8):
                bitmap[ty * 8 + y][tx * 8 + x] = 1 if tile[y][x] else 0
    return bitmap


class GlyphRenderer:
    """Render Unicode characters from a TTF/OTF/TTC font to SNES planar glyphs.

    Required config: path (one path or a list of fallback paths).
    Optional config: cell (8/16), bpp (1/2/4), ink (palette index),
    tile_order (16x16 quadrant order), offset ([x,y]), size, and ttc_index.
    Font coverage is checked against the font's best Unicode cmap.
    """

    def __init__(self, cfg: Mapping, root: str | Path = "."):
        if not isinstance(cfg, Mapping) or not cfg.get("path"):
            raise GlyphRenderError("font config requires a path")
        self.cell = int(cfg.get("cell", 16))
        if self.cell not in (8, 16):
            raise GlyphRenderError("cell must be 8 or 16")
        self.bpp = _validate_bpp(cfg.get("bpp", 2))
        self.ink = int(cfg.get("ink", 1))
        if not 1 <= self.ink < (1 << self.bpp):
            raise GlyphRenderError(f"ink must be between 1 and {(1 << self.bpp) - 1} for {self.bpp}bpp")
        self.tile_order = _normalise_tile_order(cfg.get("tile_order"), self.cell)
        offset = cfg.get("offset", [0, 0])
        if not isinstance(offset, (list, tuple)) or len(offset) != 2:
            raise GlyphRenderError("offset must be a two-item [x, y] sequence")
        self.offset = (int(offset[0]), int(offset[1]))
        self.size = int(cfg.get("size", 16))
        self.ttc_index = int(cfg.get("ttc_index", 0))
        if self.size < 1 or self.ttc_index < 0:
            raise GlyphRenderError("font size must be positive and ttc_index non-negative")

        root_path = Path(root)
        paths = cfg["path"] if isinstance(cfg["path"], (list, tuple)) else [cfg["path"]]
        self.path = next(
            (
                candidate if candidate.is_absolute() else root_path / candidate
                for raw in paths
                for candidate in [Path(raw).expanduser()]
                if (candidate if candidate.is_absolute() else root_path / candidate).is_file()
            ),
            None,
        )
        if self.path is None:
            raise GlyphRenderError("font file not found: " + ", ".join(str(p) for p in paths))
        self.path = self.path.resolve()

        try:
            from PIL import Image, ImageDraw, ImageFont
        except ImportError as exc:  # pragma: no cover - depends on optional install
            raise GlyphRenderError("Pillow is required; install sfcloc[font]") from exc
        try:
            from fontTools.ttLib import TTFont
        except ImportError as exc:  # pragma: no cover - depends on optional install
            raise GlyphRenderError("fontTools is required for Unicode cmap checks; install sfcloc[font]") from exc

        try:
            suffix = self.path.suffix.lower()
            if suffix in {".ttc", ".otc"}:
                tt = TTFont(str(self.path), fontNumber=self.ttc_index, lazy=True)
            else:
                if self.ttc_index != 0:
                    raise GlyphRenderError("ttc_index must be 0 for a non-collection font")
                tt = TTFont(str(self.path), lazy=True)
            try:
                cmap = tt.getBestCmap() or {}
                self._cmap = frozenset(cmap)
            finally:
                tt.close()
            self.font = ImageFont.truetype(str(self.path), self.size, index=self.ttc_index)
        except GlyphRenderError:
            raise
        except Exception as exc:
            raise GlyphRenderError(f"cannot load font {self.path}: {exc}") from exc

        self.glyph_bytes = glyph_byte_length(self.cell, self.bpp)

    def has(self, ch: str) -> bool:
        """Return whether the font cmap contains exactly one Unicode code point."""
        return isinstance(ch, str) and len(ch) == 1 and ord(ch) in self._cmap

    def bitmap(self, ch: str) -> list[list[int]]:
        """Render one supported character to a monochrome cell-sized bitmap."""
        if not isinstance(ch, str) or len(ch) != 1:
            raise GlyphRenderError("bitmap() requires exactly one Unicode code point")
        if not self.has(ch):
            raise GlyphRenderError(f"font does not contain U+{ord(ch):04X}")
        try:
            from PIL import Image, ImageDraw
            image = Image.new("1", (self.cell, self.cell), 0)
            draw = ImageDraw.Draw(image)
            draw.fontmode = "1"
            draw.text(self.offset, ch, font=self.font, fill=1)
            pixels = image.load()
            return [[1 if pixels[x, y] else 0 for x in range(self.cell)] for y in range(self.cell)]
        except Exception as exc:
            raise GlyphRenderError(f"failed to render U+{ord(ch):04X}: {exc}") from exc

    def encode(self, bitmap: Sequence[Sequence[int]]) -> bytes:
        _validate_bitmap(bitmap, self.cell)
        return encode_glyph(bitmap, self.bpp, ink=self.ink, tile_order=self.tile_order)

    def decode(self, data: bytes) -> list[list[int]]:
        return decode_glyph(data, self.cell, self.bpp, tile_order=self.tile_order)

    def render_encode(self, ch: str) -> bytes:
        """Render and encode a character; useful when building a glyph bank."""
        return self.encode(self.bitmap(ch))

    def verify_roundtrip(self, ch: str) -> dict:
        """Report whether rendered bitmap survives encode/decode exactly."""
        bitmap = self.bitmap(ch)
        encoded = self.encode(bitmap)
        decoded = self.decode(encoded)
        return {
            "character": ch,
            "codepoint": f"U+{ord(ch):04X}",
            "ok": decoded == bitmap,
            "cell": self.cell,
            "bpp": self.bpp,
            "ink": self.ink,
            "tile_order": list(self.tile_order),
            "glyph_bytes": len(encoded),
            "bitmap_sha256": hashlib.sha256(bytes(v for row in bitmap for v in row)).hexdigest(),
            "encoded_sha256": hashlib.sha256(encoded).hexdigest(),
        }
