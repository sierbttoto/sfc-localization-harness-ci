"""65816 recursive-descent disassembler with M/X flag tracking (static evidence only).

Flag tracking follows REP/SEP along each path; at joins the first-seen state wins, so
results are *candidates* for reverse engineering, never proof of reachability or width.
"""
from __future__ import annotations

from dataclasses import dataclass

from ..rom.mapper import Mapper

_ROWS = """
BRK s|ORA (d,X)|COP s|ORA s,S|TSB d|ORA d|ASL d|ORA [d]|PHP|ORA #m|ASL A|PHD|TSB a|ORA a|ASL a|ORA l
BPL r|ORA (d),Y|ORA (d)|ORA (s,S),Y|TRB d|ORA d,X|ASL d,X|ORA [d],Y|CLC|ORA a,Y|INC A|TCS|TRB a|ORA a,X|ASL a,X|ORA l,X
JSR a|AND (d,X)|JSL l|AND s,S|BIT d|AND d|ROL d|AND [d]|PLP|AND #m|ROL A|PLD|BIT a|AND a|ROL a|AND l
BMI r|AND (d),Y|AND (d)|AND (s,S),Y|BIT d,X|AND d,X|ROL d,X|AND [d],Y|SEC|AND a,Y|DEC A|TSC|BIT a,X|AND a,X|ROL a,X|AND l,X
RTI|EOR (d,X)|WDM s|EOR s,S|MVP b|EOR d|LSR d|EOR [d]|PHA|EOR #m|LSR A|PHK|JMP a|EOR a|LSR a|EOR l
BVC r|EOR (d),Y|EOR (d)|EOR (s,S),Y|MVN b|EOR d,X|LSR d,X|EOR [d],Y|CLI|EOR a,Y|PHY|TCD|JML l|EOR a,X|LSR a,X|EOR l,X
RTS|ADC (d,X)|PER R|ADC s,S|STZ d|ADC d|ROR d|ADC [d]|PLA|ADC #m|ROR A|RTL|JMP (a)|ADC a|ROR a|ADC l
BVS r|ADC (d),Y|ADC (d)|ADC (s,S),Y|STZ d,X|ADC d,X|ROR d,X|ADC [d],Y|SEI|ADC a,Y|PLY|TDC|JMP (a,X)|ADC a,X|ROR a,X|ADC l,X
BRA r|STA (d,X)|BRL R|STA s,S|STY d|STA d|STX d|STA [d]|DEY|BIT #m|TXA|PHB|STY a|STA a|STX a|STA l
BCC r|STA (d),Y|STA (d)|STA (s,S),Y|STY d,X|STA d,X|STX d,Y|STA [d],Y|TYA|STA a,Y|TXS|TXY|STZ a|STA a,X|STZ a,X|STA l,X
LDY #x|LDA (d,X)|LDX #x|LDA s,S|LDY d|LDA d|LDX d|LDA [d]|TAY|LDA #m|TAX|PLB|LDY a|LDA a|LDX a|LDA l
BCS r|LDA (d),Y|LDA (d)|LDA (s,S),Y|LDY d,X|LDA d,X|LDX d,Y|LDA [d],Y|CLV|LDA a,Y|TSX|TYX|LDY a,X|LDA a,X|LDX a,Y|LDA l,X
CPY #x|CMP (d,X)|REP s|CMP s,S|CPY d|CMP d|DEC d|CMP [d]|INY|CMP #m|DEX|WAI|CPY a|CMP a|DEC a|CMP l
BNE r|CMP (d),Y|CMP (d)|CMP (s,S),Y|PEI d|CMP d,X|DEC d,X|CMP [d],Y|CLD|CMP a,Y|PHX|STP|JML [a]|CMP a,X|DEC a,X|CMP l,X
CPX #x|SBC (d,X)|SEP s|SBC s,S|CPX d|SBC d|INC d|SBC [d]|INX|SBC #m|NOP|XBA|CPX a|SBC a|INC a|SBC l
BEQ r|SBC (d),Y|SBC (d)|SBC (s,S),Y|PEA a|SBC d,X|INC d,X|SBC [d],Y|SED|SBC a,Y|PLX|XCE|JSR (a,X)|SBC a,X|INC a,X|SBC l,X
"""


def opcode_table() -> list[tuple[str, str]]:
    out = []
    for row in _ROWS.strip().splitlines():
        for cell in row.split("|"):
            parts = cell.split(" ", 1)
            out.append((parts[0], parts[1] if len(parts) > 1 else ""))
    assert len(out) == 256
    return out


_T = opcode_table()
_BRANCH = {"BPL", "BMI", "BVC", "BVS", "BRA", "BCC", "BCS", "BNE", "BEQ"}


@dataclass
class Instr:
    pc: int          # file offset
    snes: int
    op: int
    mnem: str
    mode: str
    operand: int | None
    size: int
    m: bool          # accumulator is 8-bit
    x: bool          # index regs are 8-bit
    target: int | None = None   # resolved branch/jump target (file offset) when known


def _size(mode: str, m: bool, x: bool) -> int:
    if mode == "#m":
        return 1 if m else 2
    if mode == "#x":
        return 1 if x else 2
    return {"": 0, "A": 0, "s": 1, "d": 1, "d,X": 1, "d,Y": 1, "(d,X)": 1, "(d),Y": 1, "(d)": 1, "[d]": 1,
            "[d],Y": 1, "s,S": 1, "(s,S),Y": 1, "r": 1, "R": 2, "a": 2, "a,X": 2, "a,Y": 2, "(a)": 2,
            "(a,X)": 2, "[a]": 2, "b": 2, "l": 3, "l,X": 3}[mode]


def decode(rom: bytes, mapper: Mapper, pc: int, m: bool, x: bool) -> Instr | None:
    if pc >= len(rom):
        return None
    op = rom[pc]
    mnem, mode = _T[op]
    sz = _size(mode, m, x)
    if pc + 1 + sz > len(rom):
        return None
    operand = int.from_bytes(rom[pc + 1:pc + 1 + sz], "little") if sz else None
    try:
        snes = mapper.pc_to_snes(pc)
    except ValueError:
        return None
    ins = Instr(pc, snes, op, mnem, mode, operand, 1 + sz, m, x)
    bank = snes >> 16
    try:
        if mode == "r":
            off = operand - 256 if operand >= 128 else operand
            ins.target = mapper.snes_to_pc((bank << 16) | ((snes + 2 + off) & 0xFFFF))
        elif mode == "R":
            off = operand - 65536 if operand >= 32768 else operand
            ins.target = mapper.snes_to_pc((bank << 16) | ((snes + 3 + off) & 0xFFFF))
        elif mnem in ("JSR", "JMP") and mode == "a":
            ins.target = mapper.snes_to_pc((bank << 16) | operand)
        elif mnem in ("JSL", "JML") and mode == "l":
            ins.target = mapper.snes_to_pc(operand)
    except ValueError:
        ins.target = None
    return ins


def disassemble_reachable(rom: bytes, mapper: Mapper, entries: list[int], max_instr: int = 400000,
                          start_flags: tuple[bool, bool] = (True, True)) -> dict[int, Instr]:
    """Recursive descent from file offsets ``entries``. Returns {file offset: Instr}."""
    seen: dict[int, Instr] = {}
    work = [(e, *start_flags) for e in entries]
    while work and len(seen) < max_instr:
        pc, m, x = work.pop()
        while True:
            if pc in seen:
                break
            ins = decode(rom, mapper, pc, m, x)
            if ins is None:
                break
            seen[pc] = ins
            if ins.mnem == "REP":
                m, x = (m and not ins.operand & 0x20), (x and not ins.operand & 0x10)
            elif ins.mnem == "SEP":
                m, x = (m or bool(ins.operand & 0x20)), (x or bool(ins.operand & 0x10))
            nxt = pc + ins.size
            if ins.mnem in _BRANCH or ins.mnem == "BRL":
                if ins.target is not None:
                    work.append((ins.target, m, x))
                if ins.mnem in ("BRA", "BRL"):
                    break
            elif ins.mnem in ("JSR", "JSL"):
                if ins.target is not None:
                    work.append((ins.target, m, x))
            elif ins.mnem in ("JMP", "JML"):
                if ins.target is not None:
                    work.append((ins.target, m, x))
                break
            elif ins.mnem in ("RTS", "RTL", "RTI", "STP", "BRK") or (ins.mnem == "JMP"):
                break
            pc = nxt
    return seen


def format_instr(i: Instr) -> str:
    op = "" if i.operand is None else {
        1: f"${i.operand:02X}", 2: f"${i.operand:04X}", 3: f"${i.operand:06X}"}[i.size - 1]
    mode = i.mode
    txt = {"": "", "A": "A", "s": "#" + op, "#m": "#" + op, "#x": "#" + op, "d": op, "d,X": op + ",X",
           "d,Y": op + ",Y", "(d,X)": f"({op},X)", "(d),Y": f"({op}),Y", "(d)": f"({op})", "[d]": f"[{op}]",
           "[d],Y": f"[{op}],Y", "s,S": op + ",S", "(s,S),Y": f"({op},S),Y", "r": op, "R": op, "a": op,
           "a,X": op + ",X", "a,Y": op + ",Y", "(a)": f"({op})", "(a,X)": f"({op},X)", "[a]": f"[{op}]",
           "b": op, "l": op, "l,X": op + ",X"}[mode]
    if i.target is not None:
        txt += f"  ; -> {i.target:06X}"
    return f"{i.snes:06X} [{i.pc:06X}] {'M8' if i.m else 'M16'}{'X8' if i.x else 'X16'} {i.mnem} {txt}".rstrip()
