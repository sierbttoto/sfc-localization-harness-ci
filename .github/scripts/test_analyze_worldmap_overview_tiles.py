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

    def test_rejects_wrong_tile_size(self) -> None:
        with self.assertRaises(ValueError):
            MODULE.decode_planar_tile(bytes(15), 2)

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
