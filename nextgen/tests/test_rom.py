import pytest
from sfcloc.core import RomError
from sfcloc.rom import Mapper, analyze, fix_checksum, snes_checksum, strip_copier_header
from helpers import make_rom


def test_analyze_synthetic_lorom():
    rom, _ = make_rom()
    info = analyze(rom)
    assert info.mapping == "lorom" and info.header_offset == 0x7FC0
    assert info.checksum_ok and info.title.startswith("SYNTH TEST ROM")
    assert info.reset_vector == 0x8000 and not info.warnings


def test_copier_header_detected_and_stripped():
    rom, _ = make_rom()
    data, n = strip_copier_header(b"\x00" * 512 + rom)
    assert n == 512 and data == rom
    assert analyze(b"\x00" * 512 + rom).copier_header == 512


def test_garbage_rejected():
    with pytest.raises(RomError):
        analyze(b"\x12\x34" * 0x8000)


def test_checksum_roundtrip_and_detects_change():
    rom, _ = make_rom()
    ba = bytearray(rom)
    ba[0x200] ^= 0xFF
    assert not analyze(bytes(ba)).checksum_ok
    fix_checksum(ba, 0x7FC0)
    assert analyze(bytes(ba)).checksum_ok


def test_non_power_of_two_checksum_mirrors_tail():
    d = bytes(range(256)) * 12  # 3 KiB = 2 KiB + 1 KiB mirrored twice
    assert snes_checksum(d) == (sum(d[:2048]) + 2 * sum(d[2048:])) & 0xFFFF


@pytest.mark.parametrize("mapping,pc", [("lorom", 0), ("lorom", 0x7FFF), ("lorom", 0x8000), ("lorom", 0x1ABCD),
                                         ("hirom", 0), ("hirom", 0x12345), ("exhirom", 0x412345)])
def test_mapper_roundtrip(mapping, pc):
    m = Mapper(mapping, 0x800000)
    assert m.snes_to_pc(m.pc_to_snes(pc)) == pc


def test_mapper_known_values_and_errors():
    lo = Mapper("lorom", 0x100000)
    assert lo.snes_to_pc(0x008000) == 0 and lo.snes_to_pc(0x018000) == 0x8000 and lo.snes_to_pc(0x80FFFF) == 0x7FFF
    hi = Mapper("hirom", 0x400000)
    assert hi.snes_to_pc(0xC00000) == 0 and hi.snes_to_pc(0x008000) == 0x8000
    with pytest.raises(ValueError):
        lo.snes_to_pc(0x007FFF)          # I/O area, not ROM
    with pytest.raises(ValueError):
        Mapper("lorom", 0x8000).snes_to_pc(0x018000)  # beyond ROM end
    with pytest.raises(RomError):
        Mapper("sa1", 10)


def test_same_bank():
    m = Mapper("lorom", 0x100000)
    assert m.same_bank(0x7F00, 0x100) and not m.same_bank(0x7F00, 0x101)
