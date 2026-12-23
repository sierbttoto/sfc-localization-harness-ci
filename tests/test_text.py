import pytest
from sfcloc.core import ConfigError
from sfcloc.rom import Mapper
from sfcloc.text import PointerRef, Slot, Table, build_rom, extract_region, scan_pointer_tables
from sfcloc.text.extract import roundtrip_failures
from helpers import FREE, JA, PTR_BASE, TBL_JA, make_rom


def test_parameterized_command_is_one_lossless_token_and_does_not_end_string():
    table = Table.parse(
        "00=<END>\n05=<NAME>\n41=あ\n42=い\n",
        command_args={0x05: 1},
    )
    rom = bytes([0x05, 0x00, 0x41, 0x00, 0x42, 0x00])
    entries = extract_region(rom, table, "param", 0, len(rom), b"\x00")

    assert [entry.raw for entry in entries] == [
        bytes([0x05, 0x00, 0x41, 0x00]),
        bytes([0x42, 0x00]),
    ]
    assert entries[0].text == "<NAME:00>あ<END>"
    assert table.encode(entries[0].text) == entries[0].raw
    assert roundtrip_failures(entries, table) == []
    with pytest.raises(ConfigError):
        table.encode("<NAME>")


def test_unknown_parameterized_command_roundtrips_without_named_entry():
    table = Table.parse("00=<END>\n41=あ\n", command_args={"0x05": 1})
    raw = bytes([0x05, 0x00, 0x41, 0x00])
    entries = extract_region(raw, table, "raw-param", 0, len(raw), b"\x00")

    assert entries[0].text == "<$05:00>あ<END>"
    assert table.encode(entries[0].text) == raw
    assert roundtrip_failures(entries, table) == []


def test_dbcs_prefix_trail_equal_to_terminator_is_not_a_boundary():
    table = Table.parse("00=<END>\n41=あ\n", prefix_args={0x01: 1})
    rom = bytes([0x01, 0x00, 0x41, 0x00, 0x41, 0x00])
    entries = extract_region(rom, table, "dbcs", 0, len(rom), b"\x00")

    assert [entry.raw for entry in entries] == [
        bytes([0x01, 0x00, 0x41, 0x00]),
        bytes([0x41, 0x00]),
    ]
    assert entries[0].text == "<$0100>あ<END>"
    assert roundtrip_failures(entries, table) == []


def test_configured_prefix_uses_matching_two_byte_glyph_entry():
    table = Table.parse("00=<END>\n4100=字\n", prefix_args={"0x41": 1})
    raw = bytes([0x41, 0x00, 0x00])
    entries = extract_region(raw, table, "known-dbcs", 0, len(raw), b"\x00")

    assert entries[0].text == "字<END>"
    assert table.encode(entries[0].text) == raw


def test_truncated_command_and_prefix_are_rejected():
    command_table = Table.parse("00=<END>\n", command_args={0x05: 2})
    with pytest.raises(ConfigError, match="truncated token"):
        extract_region(bytes([0x05, 0x00]), command_table, "short-command", 0, 2, b"\x00")
    with pytest.raises(ConfigError, match="truncated prefix"):
        Table.parse("00=<END>\n", prefix_args={0x01: 1}).decode(bytes([0x01]))


def test_terminator_lead_cannot_overlap_configured_command_or_prefix():
    command_table = Table.parse("00=<END>\n", command_args={0x00: 1})
    with pytest.raises(ConfigError, match="terminator first byte conflicts"):
        extract_region(bytes([0x00, 0x00]), command_table, "overlap", 0, 2, b"\x00")

    prefix_table = Table.parse("00=<END>\n", prefix_args={0x00: 1})
    with pytest.raises(ConfigError, match="terminator first byte conflicts"):
        extract_region(bytes([0x00, 0x00]), prefix_table, "overlap", 0, 2, b"\x00")


def test_terminator_overlapping_unconfigured_multibyte_table_token_is_rejected():
    table = Table.parse("00=<END>\n0001=字\n")
    with pytest.raises(ConfigError, match="overlaps a table token"):
        extract_region(bytes([0x00, 0x01, 0x00]), table, "ambiguous", 0, 3, b"\x00")


def test_raw_configured_tokens_must_have_exact_width():
    command_table = Table.parse("05=<NAME>\n", command_args={0x05: 1})
    with pytest.raises(ConfigError, match="raw command token"):
        command_table.encode("<$05>")
    with pytest.raises(ConfigError, match="raw command token"):
        command_table.encode("<$050001>")

    prefix_table = Table.parse("41=あ\n", prefix_args={0x01: 1})
    with pytest.raises(ConfigError, match="raw prefix token"):
        prefix_table.encode("<$01>")
    with pytest.raises(ConfigError, match="raw prefix token"):
        prefix_table.encode("<$010001>")


def test_dbcs_prefix_must_have_at_least_one_trailing_byte():
    with pytest.raises(ConfigError, match="parameter lengths 1..255"):
        Table.parse("41=あ\n", prefix_args={0x01: 0})


def test_space_marker_survives_parameter_aware_table_roundtrip():
    table = Table.parse("20=\\s\n05=<NAME>\n", command_args={0x05: 1})
    assert table.encode(" <NAME:00>") == bytes([0x20, 0x05, 0x00])
    assert Table.parse(table.dump(), command_args={0x05: 1}).decode(bytes([0x20, 0x05, 0x00])) == " <NAME:00>"


def test_table_roundtrip_including_unknown_bytes():
    t = Table.parse(TBL_JA)
    raw = bytes([0x41, 0x0A, 0x49, 0xFE, 0x00])
    txt = t.decode(raw)
    assert txt == "あ<LF><$49><$FE><END>" and t.encode(txt) == raw


def test_table_longest_match_and_errors():
    t = Table.parse("41=a\n4142=AB\n")
    assert t.decode(b"\x41\x42\x41") == "ABa" and t.encode("ABa") == b"\x41\x42\x41"
    with pytest.raises(ConfigError):
        t.encode("z")
    with pytest.raises(ConfigError):
        Table.parse("41=a\n42=a\n")
    with pytest.raises(ConfigError):
        Table.parse("41=a\n41=b\n")
    with pytest.raises(ConfigError):
        Table.parse("zz=a\n")


def test_extract_and_identity_gate():
    rom, pcs = make_rom()
    t = Table.parse(TBL_JA)
    es = extract_region(rom, t, "dlg", 0x100, 0x180, b"\x00")
    assert [e.pc for e in es] == pcs and roundtrip_failures(es, t) == []
    assert roundtrip_failures(es, Table.parse("41=あ\n")) != []   # table too small -> gate trips


def test_pointer_scan_finds_table():
    rom, pcs = make_rom()
    tabs = scan_pointer_tables(rom, Mapper("lorom", len(rom)), set(pcs), bank=0, width=2, min_run=3)
    assert len(tabs) == 1 and tabs[0].offset == PTR_BASE and tabs[0].targets == pcs
    assert scan_pointer_tables(rom, Mapper("lorom", len(rom)), set(pcs[:2]), 0, 2, 3) == []


def _slots(pcs):
    caps = [len(s) for s in JA]
    return [Slot(f"s{i}", pc, caps[i], [PointerRef(PTR_BASE + 2 * i, 2, 0)]) for i, pc in enumerate(pcs)]


def test_build_in_place_and_relocate():
    rom, pcs = make_rom()
    m = Mapper("lorom", len(rom))
    res = build_rom(rom, m, _slots(pcs), {"s0": b"\xaa\x00", "s3": b"\x01" * 9 + b"\x00"}, [FREE])
    assert not res.errors and res.relocated == ["s3"]
    assert res.rom[pcs[0]:pcs[0] + 4] == b"\xaa\x00\x00\x00"          # padded in place
    assert res.placements["s3"] == FREE[0]
    assert int.from_bytes(res.rom[PTR_BASE + 6:PTR_BASE + 8], "little") == 0xC000   # 00:C000 == pc 0x4000
    assert res.rom[FREE[0]:FREE[0] + 10] == b"\x01" * 9 + b"\x00"


def test_build_refuses_unsafe_cases():
    rom, pcs = make_rom()
    m = Mapper("lorom", len(rom))
    s = _slots(pcs)
    assert "no-free-space" in build_rom(rom, m, s, {"s3": b"\x01" * 9}, [(0x4000, 0x4004)]).errors[0]
    s[3] = Slot("s3", pcs[3], 5, [])
    assert "overflow-no-pointer" in build_rom(rom, m, s, {"s3": b"\x01" * 9}, [FREE]).errors[0]
    dirty = bytearray(rom)
    dirty[0x4100] = 0x12
    assert "free-space-not-blank" in build_rom(bytes(dirty), m, _slots(pcs), {}, [FREE]).errors[0]
    far = Slot("s3", pcs[3], 5, [PointerRef(PTR_BASE + 6, 2, 0)])
    # free space in bank 1 cannot be reached by a bank-0 2-byte pointer
    assert "bank-mismatch" in build_rom(rom, m, [far], {"s3": b"\x01" * 9}, [(0x8000, 0x8100)]).errors[0]
