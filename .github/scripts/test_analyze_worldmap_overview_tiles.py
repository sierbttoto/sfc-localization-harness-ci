#!/usr/bin/env python3
"""Regression tests for SNES world-map overview tile atlas decoding."""
from __future__ import annotations

import importlib.util
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).with_name("analyze_worldmap_overview_tiles.py")
SPEC = importlib.util.spec_from_file_location("analyze_worldmap_overview_tiles", SCRIPT)
if SPEC is None or SPEC.loader is None:
    raise RuntimeError(f"Unable to import {SCRIPT}")
MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)


class WorldMapOverviewTileAtlasTests(unittest.TestCase):
    def test_decompresses_world_map_lz_literal_sequence(self) -> None:
        offset = MODULE.WORLD_MAP_RESOURCE_PC
        payload = bytearray(offset + 6)
        payload[offset:offset + 6] = bytes((3, 0, 0x07, ord("A"), ord("B"), ord("C")))
        decoded, consumed = MODULE.decompress_worldmap_lz(bytes(payload))
        self.assertEqual(decoded, b"ABC")
        self.assertEqual(consumed, 6)

    def test_decodes_2bpp_plane_bits_into_pixels(self) -> None:
        raw = bytearray(16)
        raw[0] = 0x80  # plane 0, row 0, x=0
        raw[1] = 0x40  # plane 1, row 0, x=1
        decoded = MODULE.decode_planar_tile(bytes(raw), 2)
        self.assertEqual(decoded[0][0], 1)
        self.assertEqual(decoded[0][1], 2)
        self.assertEqual(decoded[0][2:], [0] * 6)
        self.assertEqual(decoded[1], [0] * 8)

    def test_decodes_4bpp_high_plane_bits(self) -> None:
        raw = bytearray(32)
        raw[16] = 0x80  # plane 2, row 0, x=0
        raw[31] = 0x01  # plane 3, row 7, x=7
        decoded = MODULE.decode_planar_tile(bytes(raw), 4)
        self.assertEqual(decoded[0][0], 4)
        self.assertEqual(decoded[7][7], 8)

    def test_resolves_mode1_bg2_and_bg3_renderer_depths(self) -> None:
        # Mesen2-Diz's getBgState helper currently reports Mode 1 as [4,2,0,0],
        # while the renderer uses BG1=4bpp, BG2=4bpp and BG3=2bpp.
        self.assertEqual(MODULE.resolve_snes_bg_bpp(1, 1, 4), 4)
        self.assertEqual(MODULE.resolve_snes_bg_bpp(1, 2, 2), 4)
        self.assertEqual(MODULE.resolve_snes_bg_bpp(1, 3, 0), 2)
        self.assertEqual(MODULE.resolve_snes_bg_bpp(1, 4, 0), 0)
        self.assertEqual(MODULE.resolve_snes_bg_bpp(9, 2, 3), 3)

    def test_overview_map_atlas_probe_window_is_separate_from_cjk_font_range(self) -> None:
        self.assertEqual(MODULE.OVERVIEW_MAP_ATLAS_PROBE_TILE_FIRST, 0x0EB)
        self.assertEqual(MODULE.OVERVIEW_MAP_ATLAS_PROBE_TILE_END, 0x120)
        self.assertEqual(MODULE.TRANSLATED_CJK_FONT_TILE_FIRST, 0x100)
        self.assertEqual(MODULE.TRANSLATED_CJK_FONT_TILE_END, 0x17B)
        self.assertTrue(
            MODULE.OVERVIEW_MAP_ATLAS_PROBE_TILE_FIRST
            <= 0x0F7
            < MODULE.OVERVIEW_MAP_ATLAS_PROBE_TILE_END
        )
        self.assertTrue(
            MODULE.TRANSLATED_CJK_FONT_TILE_FIRST
            <= 0x176
            < MODULE.TRANSLATED_CJK_FONT_TILE_END
        )
        # The ranges numerically overlap from 0x100 through 0x11F,
        # but represent separate BG 4bpp probing and 2bpp font allocation.
        self.assertEqual(
            set(range(MODULE.OVERVIEW_MAP_ATLAS_PROBE_TILE_FIRST,
                      MODULE.OVERVIEW_MAP_ATLAS_PROBE_TILE_END))
            & set(range(MODULE.TRANSLATED_CJK_FONT_TILE_FIRST,
                        MODULE.TRANSLATED_CJK_FONT_TILE_END)),
            set(range(0x100, 0x120)),
        )

    def test_rejects_wrong_tile_size(self) -> None:
        with self.assertRaises(ValueError):
            MODULE.decode_planar_tile(bytes(15), 2)

    def test_encodes_4bpp_tile_round_trip(self) -> None:
        rows = [[((x * 3) + (y * 5)) & 0x0F for x in range(8)] for y in range(8)]
        raw = MODULE.encode_planar_tile(rows, 4)
        self.assertEqual(len(raw), 32)
        self.assertEqual(MODULE.decode_planar_tile(raw, 4), rows)

    def test_finds_exact_tile_at_a_different_static_index(self) -> None:
        rows = [[((x * 7) + (y * 3) + 1) & 0x0F for x in range(8)] for y in range(8)]
        raw = MODULE.encode_planar_tile(rows, 4)
        static_region = bytearray(MODULE.WORLD_MAP_4BPP_TILE_REGION_BYTES)
        source_index = 177
        start = source_index * 32
        static_region[start:start + 32] = raw
        lookup = MODULE.build_static_4bpp_tile_lookup(bytes(static_region))
        result = MODULE.compare_4bpp_tile_to_static_resource(raw, 12, lookup)
        self.assertFalse(result["same_index_match"])
        self.assertEqual(result["exact_source_tile_indices"], [source_index])
        self.assertTrue(result["any_exact_match"])
        self.assertTrue(result["any_match"])

    def test_finds_horizontal_vertical_and_combined_flips(self) -> None:
        rows = [[((x * 5) + (y * 9) + x * y + 1) & 0x0F for x in range(8)] for y in range(8)]
        static_region = bytearray(MODULE.WORLD_MAP_4BPP_TILE_REGION_BYTES)
        source_indices = {
            "exact": 31,
            "horizontal": 47,
            "vertical": 63,
            "horizontal+vertical": 79,
        }
        base_raw = MODULE.encode_planar_tile(rows, 4)
        for source_index in source_indices.values():
            start = source_index * 32
            static_region[start:start + 32] = base_raw
        lookup = MODULE.build_static_4bpp_tile_lookup(bytes(static_region))

        for transform, source_index in source_indices.items():
            horizontal = transform in {"horizontal", "horizontal+vertical"}
            vertical = transform in {"vertical", "horizontal+vertical"}
            live_rows = MODULE.flip_tile_pixels(rows, horizontal=horizontal, vertical=vertical)
            live = MODULE.encode_planar_tile(live_rows, 4)
            if transform == "exact":
                result = MODULE.compare_4bpp_tile_to_static_resource(live, source_index, lookup)
                self.assertIn(source_index, result["exact_source_tile_indices"])
            else:
                result = MODULE.compare_4bpp_tile_to_static_resource(live, 200, lookup)
                self.assertTrue(
                    any(
                        item["tile_index"] == source_index
                        and item["transform"] == transform
                        for item in result["flip_source_tile_matches"]
                    )
                )

    def test_write_png_emits_valid_png_signature(self) -> None:
        pixels = [[(0, 0, 0), (255, 255, 255)]]
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "atlas.png"
            MODULE.write_png(path, 2, 1, pixels)
            payload = path.read_bytes()
            self.assertTrue(payload.startswith(b"\x89PNG\r\n\x1a\n"))
            self.assertTrue(payload.endswith(b"IEND\xaeB\x60\x82"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
