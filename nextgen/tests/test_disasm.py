import pytest
from sfcloc.analysis import disassemble_reachable, format_instr, opcode_table
from sfcloc.analysis.disasm import decode
from sfcloc.rom import Mapper


def _rom(code: bytes, at=0):
    r = bytearray(b"\xea" * 0x8000)
    r[at:at + len(code)] = code
    return bytes(r), Mapper("lorom", len(r))


def test_opcode_table_spot_checks():
    t = opcode_table()
    assert len(t) == 256 and t[0xA9] == ("LDA", "#m") and t[0xA2] == ("LDX", "#x") and t[0x22] == ("JSL", "l")
    assert t[0xBF] == ("LDA", "l,X") and t[0x7C] == ("JMP", "(a,X)") and t[0xC2] == ("REP", "s") and t[0xFB] == ("XCE", "")


def test_immediate_width_follows_flags():
    r, m = _rom(b"\xa9\x01\x02")
    assert decode(r, m, 0, True, True).size == 2
    i = decode(r, m, 0, False, True)
    assert i.size == 3 and i.operand == 0x0201


def test_rep_sep_tracking_and_branch_target():
    code = b"\xc2\x30\xa9\x34\x12\xa2\x78\x56\xe2\x20\xa9\x01\xd0\x02\xea\xea\x60"
    r, m = _rom(code)
    seen = disassemble_reachable(r, m, [0])
    assert seen[2].mnem == "LDA" and seen[2].operand == 0x1234 and not seen[2].m
    assert seen[5].mnem == "LDX" and seen[5].operand == 0x5678
    assert seen[10].mnem == "LDA" and seen[10].size == 2 and seen[10].m
    assert seen[12].target == 16 and 16 in seen and format_instr(seen[16]).endswith("RTS")


def test_jsl_follows_into_other_bank():
    r = bytearray(b"\xea" * 0x10000)
    r[0:4] = b"\x22\x00\x80\x81"          # JSL $818000 -> file offset 0x8000
    r[0x8000] = 0x6B                       # RTL
    seen = disassemble_reachable(bytes(r), Mapper("lorom", len(r)), [0])
    assert seen[0].target == 0x8000 and seen[0x8000].mnem == "RTL"
