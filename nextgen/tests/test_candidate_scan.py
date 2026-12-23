import pytest

from sfcloc.core import ConfigError
from sfcloc.text.candidate_scan import scan_message_candidates
from sfcloc.text.table import Table

TABLE = Table.parse(
    "00=<END>\n10=あ\n11=い\n12=う\n13=え\n14=お\n20=A\n21=B\n"
)


def test_finds_anchored_messages_and_groups_contiguous_run():
    report = scan_message_candidates(
        b"\x10\x11\x12\x00\x13\x14\x10\x00",
        TABLE,
        min_glyphs=3,
        min_run=2,
    )
    assert [item["start_pc"] for item in report["candidates"]] == [0, 4]
    assert report["candidates"][0]["decoded_text"] == "あいう"
    assert report["candidates"][0]["end_pc"] == 4
    assert report["runs"] == [{
        "start_pc": 0,
        "end_pc": 8,
        "message_ids": ["msg_000001", "msg_000002"],
        "message_count": 2,
        "glyph_count": 6,
        "verification_status": "candidate_only",
    }]
    assert report["summary"]["verification_status"] == "candidate_only"


def test_default_anchor_rejects_unanchored_interstitial_text():
    rom = b"\xff\x10\x11\x12\x00"
    anchored = scan_message_candidates(rom, TABLE, min_glyphs=3, include_rom_start=False)
    exploratory = scan_message_candidates(
        rom, TABLE, min_glyphs=3, include_rom_start=False, anchor_mode="any"
    )
    assert anchored["candidates"] == []
    assert exploratory["candidates"][0]["start_pc"] == 1
    assert exploratory["candidates"][0]["anchor"] == "unanchored"


def test_unknown_bytes_are_rejected_without_skipping_over_them():
    rom = b"\x10\xff\x11\x12\x00\x10\x11\x12\x00"
    report = scan_message_candidates(rom, TABLE, min_glyphs=3)
    assert [item["start_pc"] for item in report["candidates"]] == [5]
    assert report["summary"]["rejections_by_reason"]["unknown_byte"] >= 1


def test_command_arguments_can_contain_terminator_byte():
    report = scan_message_candidates(
        b"\x10\xf0\x00\x11\x12\x00",
        TABLE,
        command_args={0xF0: 1},
        min_glyphs=3,
    )
    assert len(report["candidates"]) == 1
    assert report["candidates"][0]["glyph_count"] == 3
    assert report["candidates"][0]["control_count"] == 1


def test_prefix_glyphs_require_complete_table_entry():
    table = Table.parse("00=<END>\n8010=あ\n11=い\n12=う\n")
    report = scan_message_candidates(
        b"\x80\x10\x11\x12\x00", table, prefix_args={0x80: 1}, min_glyphs=3
    )
    assert len(report["candidates"]) == 1
    assert report["candidates"][0]["decoded_text"] == "あいう"
    bad = scan_message_candidates(
        b"\x80\x99\x11\x12\x00", table, prefix_args={0x80: 1}, min_glyphs=3
    )
    assert bad["candidates"] == []
    assert bad["summary"]["rejections_by_reason"]["unknown_prefixed_glyph"] >= 1


def test_explicit_pointer_target_can_anchor_region_start():
    rom = b"\xff\x10\x11\x12\x00"
    report = scan_message_candidates(
        rom, TABLE, min_glyphs=3, include_rom_start=False,
        candidate_starts=[1], start_ranges=[(1, len(rom))],
    )
    assert report["candidates"][0]["start_pc"] == 1
    assert report["candidates"][0]["anchor"] == "explicit_start"


def test_verified_glyph_set_and_kana_filter_are_optional_gates():
    rom = b"\x10\x11\x12\x00"
    rejected = scan_message_candidates(
        rom, TABLE, min_glyphs=3, valid_glyph_codes={b"\x10", b"\x11"}
    )
    assert rejected["candidates"] == []
    assert rejected["summary"]["rejections_by_reason"]["glyph_not_in_verified_set"] == 1
    ascii_table = Table.parse("00=<END>\n20=A\n21=B\n")
    filtered = scan_message_candidates(
        b"\x20\x21\x20\x21\x00", ascii_table, min_glyphs=4, min_kana_ratio=0.25
    )
    assert filtered["candidates"] == []
    assert filtered["summary"]["rejections_by_reason"]["kana_ratio_below_threshold"] == 1


def test_scanner_limits_unterminated_messages_and_does_not_mutate_rom():
    rom = b"\x10\x11\x12\x13\x14"
    before = bytes(rom)
    report = scan_message_candidates(rom, TABLE, min_glyphs=3, max_message_bytes=4)
    assert report["candidates"] == []
    assert report["summary"]["rejections_by_reason"]["message_limit_exceeded"] == 1
    assert rom == before


@pytest.mark.parametrize("kwargs", [
    {"terminator": b""},
    {"min_glyphs": 0},
    {"min_run": 0},
    {"max_message_bytes": 0},
    {"min_kana_ratio": 1.5},
    {"anchor_mode": "guess"},
    {"candidate_starts": [-1]},
])
def test_invalid_scanner_options_fail_closed(kwargs):
    with pytest.raises(ConfigError):
        scan_message_candidates(b"\x10\x11\x12\x00", TABLE, **kwargs)


def test_overlapping_scan_ranges_are_merged_without_duplicate_candidates():
    rom = b"\x10\x11\x12\x00\x13\x14\x10\x00"
    report = scan_message_candidates(
        rom, TABLE, min_glyphs=3, min_run=2,
        start_ranges=[(0, 5), (4, len(rom))],
    )
    assert [item["start_pc"] for item in report["candidates"]] == [0, 4]
    assert report["scan"]["start_ranges"] == [[0, len(rom)]]


def test_explicit_start_outside_configured_range_is_rejected():
    with pytest.raises(ConfigError, match="outside the configured scan ranges"):
        scan_message_candidates(
            b"\xff\x10\x11\x12\x00", TABLE, min_glyphs=3,
            candidate_starts=[1], start_ranges=[(2, 5)],
        )


def test_kana_ratio_is_bounded_for_multi_character_table_entries():
    table = Table.parse("00=<END>\n3010=あい\n")
    report = scan_message_candidates(
        b"\x30\x10\x00", table, min_glyphs=1, min_kana_ratio=1.0
    )
    assert report["candidates"][0]["kana_ratio"] == 1.0

def test_scanner_inherits_table_token_widths_and_decodes_named_command_arguments():
    table = Table.parse(
        "00=<END>\n10=あ\n11=い\n12=う\nF0=<NAME>\n",
        command_args={0xF0: 1},
    )
    report = scan_message_candidates(
        bytes([0x10, 0xF0, 0x00, 0x11, 0x12, 0x00]),
        table,
        min_glyphs=3,
    )
    assert len(report["candidates"]) == 1
    assert report["candidates"][0]["decoded_text"] == "あ<NAME:00>いう"
    assert report["candidates"][0]["control_count"] == 1


def test_scanner_rejects_ambiguous_terminator_lead_and_zero_width_prefix():
    table = Table.parse("00=<END>\n10=あ\n", command_args={0x00: 1})
    with pytest.raises(ConfigError, match="terminator first byte conflicts"):
        scan_message_candidates(b"\x00\x00", table)

    with pytest.raises(ConfigError, match="prefix_args"):
        scan_message_candidates(
            b"\x80\x00",
            Table.parse("00=<END>\n"),
            prefix_args={0x80: 0},
        )

def test_scanner_inherits_table_token_widths_and_decodes_named_command_arguments():
    table = Table.parse(
        "00=<END>\n10=あ\n11=い\n12=う\nF0=<NAME>\n",
        command_args={0xF0: 1},
    )
    report = scan_message_candidates(
        bytes([0x10, 0xF0, 0x00, 0x11, 0x12, 0x00]),
        table,
        min_glyphs=3,
    )
    assert len(report["candidates"]) == 1
    assert report["candidates"][0]["decoded_text"] == "あ<NAME:00>いう"
    assert report["candidates"][0]["control_count"] == 1


def test_scanner_rejects_ambiguous_terminator_lead_and_zero_width_prefix():
    table = Table.parse("00=<END>\n10=あ\n", command_args={0x00: 1})
    with pytest.raises(ConfigError, match="terminator first byte conflicts"):
        scan_message_candidates(b"\x00\x00", table)

    with pytest.raises(ConfigError, match="prefix_args"):
        scan_message_candidates(
            b"\x80\x00",
            Table.parse("00=<END>\n"),
            prefix_args={0x80: 0},
        )


def test_scanner_rejects_terminator_overlapping_unconfigured_multibyte_table_token():
    table = Table.parse("00=<END>\n0001=あ\n10=い\n11=う\n")
    with pytest.raises(ConfigError, match="overlaps a table token"):
        scan_message_candidates(b"\x00\x01\x10\x11\x00", table, min_glyphs=2)

