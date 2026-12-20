import pytest
from sfcloc.core import ConfigError
from sfcloc.rom import Mapper
from sfcloc.text import PointerRef, Slot, Table, build_rom, extract_region, scan_pointer_tables
from sfcloc.text.extract import roundtrip_failures
from helpers import FREE, JA, PTR_BASE, TBL_JA, make_rom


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
