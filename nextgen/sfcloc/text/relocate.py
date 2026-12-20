"""Text relocator / ROM builder.

Policy: write in place when the new bytes fit the original slot; otherwise move the
string into verified-blank free space and rewrite every pointer that references it.
Anything that cannot be done safely becomes an error instead of a silent corruption.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from ..rom.mapper import Mapper
from .pointers import PointerRef


@dataclass
class Slot:
    id: str
    pc: int
    capacity: int
    refs: list[PointerRef] = field(default_factory=list)


@dataclass
class BuildResult:
    rom: bytearray
    placements: dict[str, int] = field(default_factory=dict)  # id -> final file offset
    relocated: list[str] = field(default_factory=list)
    changed: list[tuple[int, int]] = field(default_factory=list)  # [start, end)
    errors: list[str] = field(default_factory=list)


def _uniform(rom: bytes, start: int, end: int) -> bool:
    return end > start and len(set(rom[start:end])) == 1


def build_rom(orig: bytes, mapper: Mapper, slots: list[Slot], new_bytes: dict[str, bytes],
              free_ranges: list[tuple[int, int]], pad_byte: int = 0x00,
              allow_dirty_free: bool = False) -> BuildResult:
    res = BuildResult(rom=bytearray(orig))
    free = [[s, e] for s, e in free_ranges]
    if not allow_dirty_free:
        for s, e in free:
            if not _uniform(orig, s, e):
                res.errors.append(f"free-space-not-blank: {s:#x}-{e:#x} contains varied data")
                return res
    for slot in slots:
        data = new_bytes.get(slot.id)
        if data is None:
            continue
        if len(data) <= slot.capacity:
            res.rom[slot.pc:slot.pc + slot.capacity] = data + bytes([pad_byte]) * (slot.capacity - len(data))
            res.placements[slot.id] = slot.pc
            res.changed.append((slot.pc, slot.pc + slot.capacity))
            continue
        if not slot.refs:
            res.errors.append(f"overflow-no-pointer: {slot.id} needs {len(data)}B, slot has {slot.capacity}B")
            continue
        dest, idx = None, -1
        for idx, r in enumerate(free):
            if r[0] + len(data) <= r[1] and mapper.same_bank(r[0], len(data)):
                dest, r[0] = r[0], r[0] + len(data)
                break
        if dest is None:
            res.errors.append(f"no-free-space: {slot.id} needs {len(data)}B")
            continue
        snes = mapper.pc_to_snes(dest)
        bad_ref = None
        for ref in slot.refs:
            if ref.width == 2 and ref.base is not None:
                if not 0 < dest - ref.base <= 0xFFFF:
                    bad_ref = ref
                    break
            elif ref.width == 2:
                try:  # a 2-byte pointer keeps its own bank, so it must still resolve to dest
                    same = mapper.snes_to_pc((ref.bank << 16) | (snes & 0xFFFF)) == dest
                except ValueError:
                    same = False
                if not same:
                    bad_ref = ref
                    break
        if bad_ref is not None:
            res.errors.append(f"bank-mismatch: {slot.id} moved to {snes:06X}, 2-byte pointer at "
                              f"{bad_ref.offset:#x} (bank {bad_ref.bank:02X}) cannot reach it")
            free[idx][0] = dest  # give the space back
            continue
        res.rom[dest:dest + len(data)] = data
        res.changed.append((dest, dest + len(data)))
        for ref in slot.refs:
            if ref.base is not None:
                val = dest - ref.base
            else:
                val = snes & 0xFFFF if ref.width == 2 else snes
            res.rom[ref.offset:ref.offset + ref.width] = val.to_bytes(ref.width, "little")
            res.changed.append((ref.offset, ref.offset + ref.width))
        res.placements[slot.id] = dest
        res.relocated.append(slot.id)
    return res
