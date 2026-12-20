"""SNES address <-> ROM file offset mapping for the plain cartridge layouts.

Supported: LoROM, HiROM, ExHiROM (ROM region only). Coprocessor carts (SA-1,
Super FX, S-DD1, SPC7110) remap ROM and are *not* handled here; callers must treat
them as unsupported rather than guess.
"""
from __future__ import annotations

from ..core import RomError

SUPPORTED = ("lorom", "hirom", "exhirom")


class Mapper:
    def __init__(self, mapping: str, rom_size: int):
        if mapping not in SUPPORTED:
            raise RomError(f"unsupported mapping: {mapping!r}")
        self.mapping = mapping
        self.rom_size = rom_size

    @property
    def bank_size(self) -> int:
        return 0x8000 if self.mapping == "lorom" else 0x10000

    def snes_to_pc(self, addr: int) -> int:
        bank, off = (addr >> 16) & 0xFF, addr & 0xFFFF
        if self.mapping == "lorom":
            if off < 0x8000 or (bank & 0x7F) >= 0x7E:
                raise ValueError(f"unmapped LoROM address {addr:06X}")
            pc = ((bank & 0x7F) << 15) | (off & 0x7FFF)
        elif self.mapping == "hirom":
            if (bank & 0x7F) in (0x7E, 0x7F):
                raise ValueError(f"WRAM address {addr:06X}")
            if not (bank & 0x40) and off < 0x8000:
                raise ValueError(f"unmapped HiROM address {addr:06X}")
            pc = ((bank & 0x3F) << 16) | off
        else:  # exhirom, ROM-bearing banks only
            if bank >= 0xC0:
                pc = ((bank - 0xC0) << 16) | off
            elif 0x40 <= bank <= 0x7D:
                pc = 0x400000 + (((bank - 0x40) << 16) | off)
            else:
                raise ValueError(f"unsupported ExHiROM address {addr:06X}")
        if pc >= self.rom_size:
            raise ValueError(f"address {addr:06X} maps past end of ROM ({pc:#x})")
        return pc

    def pc_to_snes(self, pc: int) -> int:
        if not 0 <= pc < self.rom_size:
            raise ValueError(f"offset {pc:#x} outside ROM")
        if self.mapping == "lorom":
            return (((pc >> 15) | 0x80) << 16) | (pc & 0x7FFF) | 0x8000
        if self.mapping == "hirom":
            return (((pc >> 16) & 0x3F) | 0xC0) << 16 | (pc & 0xFFFF)
        if pc >= 0x400000:
            return (((pc - 0x400000) >> 16) + 0x40) << 16 | (pc & 0xFFFF)
        return ((pc >> 16) + 0xC0) << 16 | (pc & 0xFFFF)

    def same_bank(self, pc: int, length: int) -> bool:
        """True if [pc, pc+length) stays inside one CPU bank (strings must not straddle)."""
        if length <= 0:
            return True
        return pc // self.bank_size == (pc + length - 1) // self.bank_size
