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
    vram: bytes, layer: dict[str, Any], tilemap: dict[str, Any], output_dir: Path, scene_slug: str
) -> dict[str, Any]:
    layer_id = int(layer.get("layer", 0) or 0)
    bpp = int(layer.get("bpp", 0) or 0)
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
        tile_summary.append({
            "tile_index": tile_index,
            "vram_byte_offset": char_base_word * 2 + tile_index * tile_bytes,
            "raw_tile_sha256": digest,
            "nonzero_pixels": ink_pixels,
        })

    image_path = output_dir / f"{scene_slug}-bg{layer_id}-bpp{bpp}-tiles.png"
    write_png(image_path, width, height, canvas)
    return {
        "layer": layer_id,
        "bpp": bpp,
        "tile_size": layer.get("tileSize"),
        "char_base_word": char_base_word,
        "map_base_word": parse_hex(layer.get("mapBaseAddress", "0")),
        "entry_count": len(entries),
        "unique_tile_count": len(decoded),
        "skipped_out_of_vram_tile_ids": skipped,
        "atlas_png": image_path.name,
        "tiles": tile_summary,
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--report", required=True, type=Path)
    parser.add_argument("--out-dir", required=True, type=Path)
    args = parser.parse_args()

    report = json.loads(args.report.read_text(encoding="utf-8"))
    args.out_dir.mkdir(parents=True, exist_ok=True)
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
            layer_results.append(build_layer_atlas(vram, layer, tilemap.get("data", {}), args.out_dir, scene_slug))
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
        "captures": results,
        "note": "Tile atlases are grayscale diagnostic renderings of live VRAM tiles. Tile IDs and layer bases come from Mesen2-Diz getBgState/getTilemap; they do not by themselves identify semantic strings.",
    }
    path = args.out_dir / "worldmap-overview-tile-atlas-report.json"
    path.write_text(json.dumps(output, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({
        "status": output["status"],
        "captures": len(results),
        "layers": sum(len(item.get("layers", [])) for item in results),
        "report": str(path),
    }, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
