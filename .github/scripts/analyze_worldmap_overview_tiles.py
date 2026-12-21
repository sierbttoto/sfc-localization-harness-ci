#!/usr/bin/env python3
"""Build grayscale atlases for world-map BG tiles captured by Mesen2-Diz."""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import struct
import zlib
from pathlib import Path
from typing import Any

WORLD_MAP_RESOURCE_PC = 0x1A062A
WORLD_MAP_RESOURCE_EXPECTED_SIZE = 13736
WORLD_MAP_RESOURCE_EXPECTED_SHA256 = "15478d444d9690e77f024120e07c1d27608e9edf9de33ea3dd716ce8143e9003"
WORLD_MAP_4BPP_TILE_REGION_BYTES = 0x2400
# Heuristic 4bpp static-map tile-index window seen in the label atlas.
# These IDs are NOT the translated 2bpp CJK font allocation.
OVERVIEW_MAP_ATLAS_PROBE_TILE_FIRST = 0x0EB
OVERVIEW_MAP_ATLAS_PROBE_TILE_END = 0x120  # exclusive
TRANSLATED_CJK_FONT_TILE_FIRST = 0x100
TRANSLATED_CJK_FONT_TILE_END = 0x17B  # exclusive; separate 2bpp font resource

# SNES BG bit depth per mode. These values match SnesPpu::RenderModeX().
# In Mode 1 the actual depths are BG1=4bpp, BG2=4bpp, BG3=2bpp, BG4=disabled.
# Mesen2-Diz's IPC getBgState helper currently reports [4,2,0,0], which
# conflicts with its SnesPpu::RenderMode1() renderer implementation.
SNES_BG_MODE_BPP = (
    (2, 2, 2, 2),
    (4, 4, 2, 0),
    (4, 4, 0, 0),
    (8, 4, 0, 0),
    (8, 2, 0, 0),
    (4, 2, 0, 0),
    (4, 0, 0, 0),
    (8, 0, 0, 0),
)


def resolve_snes_bg_bpp(bg_mode: int, layer_id: int, reported_bpp: int) -> int:
    """Resolve SNES BG bpp from the render mode rather than IPC metadata."""
    if 0 <= bg_mode < len(SNES_BG_MODE_BPP) and 1 <= layer_id <= 4:
        return SNES_BG_MODE_BPP[bg_mode][layer_id - 1]
    return reported_bpp

HEX_FONT = {
    "0": ("111", "101", "101", "101", "111"),
    "1": ("010", "110", "010", "010", "111"),
    "2": ("111", "001", "111", "100", "111"),
    "3": ("111", "001", "111", "001", "111"),
    "4": ("101", "101", "111", "001", "001"),
    "5": ("111", "100", "111", "001", "111"),
    "6": ("111", "100", "111", "101", "111"),
    "7": ("111", "001", "010", "010", "010"),
    "8": ("111", "101", "111", "101", "111"),
    "9": ("111", "101", "111", "001", "111"),
    "A": ("111", "101", "111", "101", "101"),
    "B": ("110", "101", "110", "101", "110"),
    "C": ("111", "100", "100", "100", "111"),
    "D": ("110", "101", "101", "101", "110"),
    "E": ("111", "100", "110", "100", "111"),
    "F": ("111", "100", "110", "100", "100"),
}


def parse_hex(value: Any) -> int:
    if isinstance(value, int):
        return value
    text = str(value).strip().replace("$", "")
    if text.lower().startswith("0x"):
        text = text[2:]
    return int(text, 16)


def decompress_worldmap_lz(data: bytes, pos: int = WORLD_MAP_RESOURCE_PC) -> tuple[bytes, int]:
    """Decode the game's world-map LZSS resource from a ROM byte offset."""
    start = pos
    if pos < 0 or pos + 2 > len(data):
        raise ValueError("truncated world-map LZSS size word")
    size = data[pos] | (data[pos + 1] << 8)
    pos += 2
    out = bytearray()
    flags = bits = 0
    while len(out) < size:
        if not bits:
            if pos >= len(data):
                raise ValueError("truncated world-map LZSS flag byte")
            flags, bits = data[pos], 8
            pos += 1
        bits -= 1
        literal = flags & 1
        flags >>= 1
        if literal:
            if pos >= len(data):
                raise ValueError("truncated world-map LZSS literal")
            out.append(data[pos])
            pos += 1
        else:
            if pos + 2 > len(data):
                raise ValueError("truncated world-map LZSS back-reference")
            word = data[pos] | (data[pos + 1] << 8)
            pos += 2
            src = ((len(out) - (word >> 4) + 0x8000) & 0xFFFF) - 0x8000
            if src < 0:
                counter = (~src) & 0xFF
                src = -(counter + 1 if counter <= 0x80 else 1)
            count = min((word & 0x0F) + 3, size - len(out))
            for _ in range(count):
                out.append(out[src] if src >= 0 else 0)
                src += 1
    return bytes(out), pos - start


def decode_planar_tile(raw: bytes, bpp: int) -> list[list[int]]:
    if bpp not in {2, 4, 8}:
        raise ValueError(f"Unsupported SNES tile depth: {bpp}")
    expected = bpp * 8
    if len(raw) != expected:
        raise ValueError(f"Expected {expected} tile bytes, got {len(raw)}")
    rows = [[0] * 8 for _ in range(8)]
    for y in range(8):
        for plane in range(bpp):
            byte_index = (plane // 2) * 16 + y * 2 + (plane & 1)
            value = raw[byte_index]
            for x in range(8):
                rows[y][x] |= ((value >> (7 - x)) & 1) << plane
    return rows


def encode_planar_tile(rows: list[list[int]], bpp: int) -> bytes:
    """Encode an 8x8 pixel matrix into SNES planar tile bytes."""
    if bpp not in {2, 4, 8}:
        raise ValueError(f"Unsupported SNES tile depth: {bpp}")
    if len(rows) != 8 or any(len(row) != 8 for row in rows):
        raise ValueError("Expected an 8x8 pixel matrix")
    limit = 1 << bpp
    if any(pixel < 0 or pixel >= limit for row in rows for pixel in row):
        raise ValueError(f"Pixel values must be in the range 0..{limit - 1}")
    raw = bytearray(bpp * 8)
    for y in range(8):
        for plane in range(bpp):
            byte_index = (plane // 2) * 16 + y * 2 + (plane & 1)
            value = 0
            for x in range(8):
                value |= ((rows[y][x] >> plane) & 1) << (7 - x)
            raw[byte_index] = value
    return bytes(raw)


def flip_tile_pixels(rows: list[list[int]], *, horizontal: bool = False,
                     vertical: bool = False) -> list[list[int]]:
    """Return a copied SNES tile pixel matrix with optional axis flips."""
    result = [list(row) for row in rows]
    if horizontal:
        result = [list(reversed(row)) for row in result]
    if vertical:
        result.reverse()
    return result


def build_static_4bpp_tile_lookup(static_worldmap_resource: bytes) -> dict[str, Any]:
    """Index all 288 overview 4bpp tiles, including their H/V-flipped forms."""
    tile_bytes = 32
    region = static_worldmap_resource[:WORLD_MAP_4BPP_TILE_REGION_BYTES]
    if len(region) != WORLD_MAP_4BPP_TILE_REGION_BYTES:
        raise ValueError(
            "Static world-map 4bpp tile region must contain exactly 0x2400 bytes"
        )
    exact: dict[str, list[int]] = {}
    flipped: dict[str, list[dict[str, Any]]] = {}
    for tile_index in range(WORLD_MAP_4BPP_TILE_REGION_BYTES // tile_bytes):
        raw = region[tile_index * tile_bytes:(tile_index + 1) * tile_bytes]
        digest = hashlib.sha256(raw).hexdigest()
        exact.setdefault(digest, []).append(tile_index)
        pixels = decode_planar_tile(raw, 4)
        for horizontal, vertical, name in (
            (True, False, "horizontal"),
            (False, True, "vertical"),
            (True, True, "horizontal+vertical"),
        ):
            transformed = encode_planar_tile(
                flip_tile_pixels(pixels, horizontal=horizontal, vertical=vertical), 4
            )
            transformed_hash = hashlib.sha256(transformed).hexdigest()
            flipped.setdefault(transformed_hash, []).append({
                "tile_index": tile_index,
                "transform": name,
            })
    return {
        "tile_count": WORLD_MAP_4BPP_TILE_REGION_BYTES // tile_bytes,
        "exact": exact,
        "flipped": flipped,
    }


def compare_4bpp_tile_to_static_resource(
    raw: bytes, tile_index: int, lookup: dict[str, Any]
) -> dict[str, Any]:
    """Compare a live 4bpp tile by same index and across the full static tile bank."""
    if len(raw) != 32:
        raise ValueError("A 4bpp SNES tile must contain 32 bytes")
    digest = hashlib.sha256(raw).hexdigest()
    exact_indices = list(lookup["exact"].get(digest, []))
    flip_matches = list(lookup["flipped"].get(digest, []))
    return {
        "same_index_match": tile_index in exact_indices,
        "same_index_tile_index": tile_index,
        "exact_source_tile_indices": exact_indices,
        "flip_source_tile_matches": flip_matches,
        "any_exact_match": bool(exact_indices),
        "any_flip_match": bool(flip_matches),
        "any_match": bool(exact_indices or flip_matches),
    }


def png_chunk(kind: bytes, data: bytes) -> bytes:
    return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)


def write_png(path: Path, width: int, height: int, pixels: list[list[tuple[int, int, int]]]) -> None:
    raw = bytearray()
    for row in pixels:
        raw.append(0)
        for red, green, blue in row:
            raw.extend((red, green, blue))
    header = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    data = b"\x89PNG\r\n\x1a\n" + png_chunk(b"IHDR", header) + png_chunk(b"IDAT", zlib.compress(bytes(raw), 9)) + png_chunk(b"IEND", b"")
    path.write_bytes(data)


def draw_hex_label(pixels: list[list[tuple[int, int, int]]], x0: int, y0: int, value: int) -> None:
    label = f"{value:03X}"
    for char_index, char in enumerate(label):
        for y, line in enumerate(HEX_FONT[char]):
            for x, bit in enumerate(line):
                if bit == "1":
                    px = x0 + char_index * 4 + x
                    py = y0 + y
                    if 0 <= py < len(pixels) and 0 <= px < len(pixels[0]):
                        pixels[py][px] = (30, 30, 30)


def build_layer_atlas(
    vram: bytes, layer: dict[str, Any], tilemap: dict[str, Any], output_dir: Path,
    scene_slug: str, static_worldmap_resource: bytes,
    static_4bpp_lookup: dict[str, Any] | None = None,
) -> dict[str, Any]:
    layer_id = int(layer.get("layer", 0) or 0)
    reported_bpp = int(layer.get("bpp", 0) or 0)
    bg_mode = int(tilemap.get("bgMode", 0) or 0)
    bpp = resolve_snes_bg_bpp(bg_mode, layer_id, reported_bpp)
    if bpp not in {2, 4, 8}:
        return {"layer": layer_id, "status": "skipped_unsupported_bpp", "bpp": bpp}
    char_base_word = parse_hex(layer.get("charBaseAddress", "0"))
    tile_bytes = bpp * 8
    entries = tilemap.get("entries", []) or []
    tile_ids: set[int] = set()
    for entry in entries:
        try:
            tile_index = int(entry.get("tileIndex", 0))
        except (TypeError, ValueError):
            continue
        tile_ids.add(tile_index)
        if str(layer.get("tileSize", "8x8")) == "16x16":
            tile_ids.update((tile_index + 1, tile_index + 16, tile_index + 17))
    tile_ids = {tile for tile in tile_ids if tile >= 0}
    ordered = sorted(tile_ids)
    decoded: list[tuple[int, list[list[int]], int, str]] = []
    skipped: list[int] = []
    for tile_index in ordered:
        byte_offset = char_base_word * 2 + tile_index * tile_bytes
        raw = vram[byte_offset:byte_offset + tile_bytes]
        if len(raw) != tile_bytes:
            skipped.append(tile_index)
            continue
        rows = decode_planar_tile(raw, bpp)
        digest = hashlib.sha256(raw).hexdigest()
        ink_pixels = sum(1 for row in rows for pixel in row if pixel)
        decoded.append((tile_index, rows, ink_pixels, digest))

    entry_occurrences: dict[int, list[dict[str, Any]]] = {}
    for entry in entries:
        try:
            tile_index = int(entry.get("tileIndex", 0))
        except (TypeError, ValueError):
            continue
        if OVERVIEW_MAP_ATLAS_PROBE_TILE_FIRST <= tile_index < OVERVIEW_MAP_ATLAS_PROBE_TILE_END:
            entry_occurrences.setdefault(tile_index, []).append({
                "x": entry.get("x"), "y": entry.get("y"),
                "palette": entry.get("palette"), "hFlip": entry.get("hFlip"),
                "vFlip": entry.get("vFlip"), "vramWord": entry.get("vramWord"),
            })

    columns = 16
    cell_width, cell_height = 16, 24
    rows_count = max(1, math.ceil(len(decoded) / columns))
    width, height = columns * cell_width, rows_count * cell_height
    canvas = [[(245, 245, 245) for _ in range(width)] for _ in range(height)]
    tile_summary = []
    shades = (1 << bpp) - 1
    for index, (tile_index, rows, ink_pixels, digest) in enumerate(decoded):
        cell_x = (index % columns) * cell_width
        cell_y = (index // columns) * cell_height
        for y in range(8):
            for x in range(8):
                shade = int(rows[y][x] * 255 / shades)
                rgb = (shade, shade, shade)
                for dy in range(2):
                    for dx in range(2):
                        canvas[cell_y + 1 + y * 2 + dy][cell_x + x * 2 + dx] = rgb
        draw_hex_label(canvas, cell_x + 1, cell_y + 18, tile_index)
        runtime_offset = char_base_word * 2 + tile_index * tile_bytes
        static_match = None
        static_comparison = None
        if bpp == 4 and static_4bpp_lookup is not None:
            static_comparison = compare_4bpp_tile_to_static_resource(
                raw, tile_index, static_4bpp_lookup
            )
            static_match = static_comparison["same_index_match"]
        tile_summary.append({
            "tile_index": tile_index,
            "vram_byte_offset": runtime_offset,
            "raw_tile_sha256": digest,
            "nonzero_pixels": ink_pixels,
            # Backward-compatible name: this is specifically a same-index check.
            "matches_decompressed_worldmap_4bpp_tile": static_match,
            "static_resource_comparison": static_comparison,
        })

    image_path = output_dir / f"{scene_slug}-bg{layer_id}-bpp{bpp}-tiles.png"
    write_png(image_path, width, height, canvas)
    same_index_matches = sum(
        1 for item in tile_summary
        if item["static_resource_comparison"] is not None
        and item["static_resource_comparison"]["same_index_match"]
    )
    global_exact_matches = sum(
        1 for item in tile_summary
        if item["static_resource_comparison"] is not None
        and item["static_resource_comparison"]["any_exact_match"]
    )
    global_flip_matches = sum(
        1 for item in tile_summary
        if item["static_resource_comparison"] is not None
        and item["static_resource_comparison"]["any_flip_match"]
    )
    global_any_matches = sum(
        1 for item in tile_summary
        if item["static_resource_comparison"] is not None
        and item["static_resource_comparison"]["any_match"]
    )
    return {
        "layer": layer_id,
        "bpp": bpp,
        "reported_ipc_bpp": reported_bpp,
        "bpp_source": "snes_ppu_mode_renderer_table" if bpp != reported_bpp else "ipc_and_renderer_agree",
        "bg_mode": bg_mode,
        "tile_size": layer.get("tileSize"),
        "char_base_word": char_base_word,
        "map_base_word": parse_hex(layer.get("mapBaseAddress", "0")),
        "entry_count": len(entries),
        "unique_tile_count": len(decoded),
        "skipped_out_of_vram_tile_ids": skipped,
        "atlas_png": image_path.name,
        "static_4bpp_same_index_match_count": same_index_matches if bpp == 4 else None,
        "static_4bpp_same_index_mismatch_count": len(decoded) - same_index_matches if bpp == 4 else None,
        "static_4bpp_global_exact_match_count": global_exact_matches if bpp == 4 else None,
        "static_4bpp_global_flip_match_count": global_flip_matches if bpp == 4 else None,
        "static_4bpp_global_any_match_count": global_any_matches if bpp == 4 else None,
        "static_4bpp_global_unmatched_count": len(decoded) - global_any_matches if bpp == 4 else None,
        "static_4bpp_tile_bank_count": static_4bpp_lookup["tile_count"] if bpp == 4 and static_4bpp_lookup else None,
        "overview_map_atlas_probe_tile_occurrences": {
            f"{tile:03X}": positions for tile, positions in sorted(entry_occurrences.items())
        },
        "tiles": tile_summary,
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--report", required=True, type=Path)
    parser.add_argument("--candidate-rom", required=True, type=Path)
    parser.add_argument("--out-dir", required=True, type=Path)
    args = parser.parse_args()

    report = json.loads(args.report.read_text(encoding="utf-8"))
    rom = args.candidate_rom.read_bytes()
    static_resource, compressed_bytes = decompress_worldmap_lz(rom)
    static_sha = hashlib.sha256(static_resource).hexdigest()
    if len(static_resource) != WORLD_MAP_RESOURCE_EXPECTED_SIZE:
        raise SystemExit(f"Unexpected world-map resource size: {len(static_resource)}")
    if static_sha != WORLD_MAP_RESOURCE_EXPECTED_SHA256:
        raise SystemExit(f"World-map resource SHA-256 mismatch: {static_sha}")
    args.out_dir.mkdir(parents=True, exist_ok=True)
    static_4bpp_lookup = build_static_4bpp_tile_lookup(static_resource)
    results = []
    for capture in report.get("ppu_layout_captures", []) or []:
        vram_name = capture.get("vram_file")
        if not vram_name:
            results.append({"scene": capture.get("scene"), "status": "missing_vram_capture", "error": capture.get("capture_error")})
            continue
        vram_path = args.report.parent / vram_name
        vram = vram_path.read_bytes()
        if len(vram) != 65536:
            raise SystemExit(f"Invalid VRAM size for {vram_path}: {len(vram)}")
        scene_slug = "".join(ch if ch.isalnum() else "-" for ch in str(capture.get("scene", "scene"))).strip("-")
        layers = capture.get("bg_state", {}).get("layers", []) or []
        by_id = {int(layer.get("layer", 0)): layer for layer in layers}
        layer_results = []
        for tilemap in capture.get("tilemaps", []) or []:
            layer_id = int(tilemap.get("layer", 0))
            layer = by_id.get(layer_id)
            if layer is None:
                continue
            layer_results.append(build_layer_atlas(
                vram, layer, tilemap.get("data", {}), args.out_dir,
                scene_slug, static_resource, static_4bpp_lookup,
            ))
        results.append({
            "scene": capture.get("scene"),
            "vram_file": vram_name,
            "vram_sha256": hashlib.sha256(vram).hexdigest(),
            "bg_state": capture.get("bg_state"),
            "layers": layer_results,
        })

    output = {
        "schema_version": 1,
        "status": "worldmap_overview_tile_atlases_built",
        "source_report": args.report.name,
        "source_candidate_rom": args.candidate_rom.name,
        "static_worldmap_resource": {
            "pc_offset": f"0x{WORLD_MAP_RESOURCE_PC:06X}",
            "compressed_bytes_consumed": compressed_bytes,
            "decompressed_bytes": len(static_resource),
            "decompressed_sha256": static_sha,
            "overview_4bpp_tile_region_bytes": WORLD_MAP_4BPP_TILE_REGION_BYTES,
            "overview_4bpp_tile_count": WORLD_MAP_4BPP_TILE_REGION_BYTES // 32,
            "overview_map_atlas_probe_tile_range": [
                f"0x{OVERVIEW_MAP_ATLAS_PROBE_TILE_FIRST:03X}",
                f"0x{OVERVIEW_MAP_ATLAS_PROBE_TILE_END - 1:03X}",
            ],
            "translated_cjk_font_resource_tile_range": [
                f"0x{TRANSLATED_CJK_FONT_TILE_FIRST:03X}",
                f"0x{TRANSLATED_CJK_FONT_TILE_END - 1:03X}",
            ],
            "translated_cjk_font_bpp": 2,
            "range_relationship_note": (
                "The overview-map atlas probe is a heuristic 4bpp BG tile-index window. "
                "The translated CJK font allocation is a separate 2bpp resource range; "
                "numeric tile IDs must not be treated as evidence that the same graphics "
                "are shared between BG and OBJ/font memory."
            ),
        },
        "captures": results,
        "note": "Tile atlases are grayscale diagnostic renderings of live VRAM tiles. BG bit depth is normalized from the SNES PPU render-mode table when Mesen2-Diz IPC metadata disagrees. Each live 4bpp tile is compared both at the same index and against all 288 decompressed static resource tiles, including horizontal/vertical flips. A same-index mismatch alone is not evidence of a resource mismatch. overview_map_atlas_probe_tile_occurrences records only heuristic numeric BG tile-index occurrences; it does not identify the 13 Latin location labels or prove glyph semantics. The translated CJK font uses a separate 2bpp tile allocation.",
    }
    path = args.out_dir / "worldmap-overview-tile-atlas-report.json"
    path.write_text(json.dumps(output, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({
        "status": output["status"],
        "captures": len(results),
        "layers": sum(len(item.get("layers", [])) for item in results),
        "static_resource_sha256": static_sha,
        "report": str(path),
    }, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
