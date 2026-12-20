from collections import Counter

from sfcloc.font.charset import CodeRange, assign_codes
from sfcloc.font.tiles import (
    decode_1bpp_16x16,
    read_1bpp_16x16_cell,
    write_1bpp_16x16_cell,
)
from sfcloc.text.table import Table
from sfcloc.translate.agent import build_batches


def test_little_endian_word_code_range_and_space_table_roundtrip():
    codes = CodeRange(0x0400, 0x0401, 2, "little")
    assert codes.code(0) == bytes.fromhex("0004")
    assert codes.code(1) == bytes.fromhex("0104")
    table = Table.parse("0000=" + chr(92) + "s" + chr(10))
    assert table.decode(bytes.fromhex("0000")) == " "
    assert table.encode(" ") == bytes.fromhex("0000")
    assert Table.parse(table.dump()).decode(bytes.fromhex("0000")) == " "


def test_glyph_assignment_stays_in_numeric_code_order():
    assigned = assign_codes(
        Counter({"甲": 9, "乙": 5, "丙": 1}),
        [CodeRange(0x04FE, 0x0501, 2, "little")],
        set(),
    )
    assert assigned == {
        "甲": bytes.fromhex("FE04"),
        "乙": bytes.fromhex("FF04"),
        "丙": bytes.fromhex("0005"),
    }


def test_1bpp_16x16_cell_roundtrip_uses_four_snes_8x8_tiles():
    pixels = [[0] * 16 for _ in range(16)]
    pixels[0][0] = 1
    pixels[0][8] = 1
    pixels[8][0] = 1
    pixels[8][8] = 1
    atlas = bytes(0x8000)
    updated = write_1bpp_16x16_cell(atlas, 0, pixels)
    assert len(updated) == 0x8000
    decoded = decode_1bpp_16x16(
        b"".join(updated[offset:offset + 8] for offset in (0, 8, 0x80, 0x88))
    )
    assert decoded == pixels
    assert read_1bpp_16x16_cell(updated, 0) == pixels
    assert atlas == bytes(0x8000)


def test_fixed_translation_batches_keep_layout_constraints():
    entries = [{
        "id": "fixture_001",
        "text": "設定",
        "length": 4,
        "kind": "fixed",
        "region": "fixed_ui",
        "source_cells": 2,
        "max_cells": 2,
        "max_bytes": 4,
        "max_pixels": 32,
        "translation_notes": "short UI label",
    }]
    item = build_batches(entries, None)[0]["items"][0]
    assert item["kind"] == "fixed"
    assert item["region"] == "fixed_ui"
    assert item["max_cells"] == 2
    assert item["max_pixels"] == 32
    assert item["source_cells"] == 2
    assert item["translation_notes"] == "short UI label"


def test_dialogue_batches_carry_pixel_budget_without_fake_cell_limit():
    item = build_batches([{
        "id": "fixture_002",
        "text": "測試文字",
        "length": 8,
        "kind": "message",
        "max_cells": None,
        "max_pixels": 223,
        "max_bytes": None,
    }], None)[0]["items"][0]
    assert item["max_pixels"] == 223
    assert item["max_cells"] is None
    assert item["max_bytes"] is None
