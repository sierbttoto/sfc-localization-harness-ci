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


def build_escape_rom(orig, mapper, slots, new_bytes, free_ranges, stub_builder, pad_byte=0x00):
    """Relocate oversized messages using adapter-supplied inline escape stubs.

    A game-specific adapter supplies stub_builder(slot, destination_pc), returning
    the exact bytes understood by that game's verified text interpreter. The
    generic engine does not assume an opcode, address encoding, or pointer format.

    All edits are planned before the output copy is changed. Free space must be
    in-bounds, uniform-fill, and disjoint from source slots. Relocated payloads
    must remain within one SNES bank. The existing pointer table is untouched.
    """
    result = BuildResult(rom=bytearray(orig))
    if getattr(mapper, "rom_size", None) != len(orig):
        result.errors.append("mapper-rom-size-mismatch")
        return result
    if not callable(stub_builder):
        result.errors.append("escape-stub-builder-missing")
        return result
    if not isinstance(pad_byte, int) or not 0 <= pad_byte <= 0xFF:
        result.errors.append("invalid-pad-byte")
        return result

    ids = [slot.id for slot in slots]
    if len(ids) != len(set(ids)):
        result.errors.append("duplicate-slot-id")
        return result
    unknown = sorted(set(new_bytes) - set(ids))
    if unknown:
        result.errors.append("unknown-slot-id: " + ", ".join(unknown))
        return result

    ordered = sorted(slots, key=lambda slot: slot.pc)
    for slot in ordered:
        if slot.pc < 0 or slot.capacity <= 0 or slot.pc + slot.capacity > len(orig):
            result.errors.append(f"slot-out-of-bounds: {slot.id}")
            return result
    for left, right in zip(ordered, ordered[1:]):
        if left.pc + left.capacity > right.pc:
            result.errors.append(f"overlapping-source-slots: {left.id}/{right.id}")
            return result

    ranges = []
    for start, end in sorted(free_ranges):
        if start < 0 or end <= start or end > len(orig):
            result.errors.append(f"invalid-free-range: {start:#x}-{end:#x}")
            return result
        if ranges and start < ranges[-1][1]:
            ranges[-1][1] = max(ranges[-1][1], end)
        else:
            ranges.append([start, end])

    for slot in ordered:
        for start, end in ranges:
            if slot.pc < end and start < slot.pc + slot.capacity:
                result.errors.append(f"free-space-overlaps-source-slot: {slot.id}")
                return result
    for start, end in ranges:
        if not _uniform(orig, start, end):
            result.errors.append(f"free-space-not-blank: {start:#x}-{end:#x}")
            return result

    free = [[start, end] for start, end in ranges]

    def allocate(length):
        if length <= 0 or length > mapper.bank_size:
            return None
        for index, (start, end) in enumerate(free):
            candidate = start
            while candidate + length <= end:
                if mapper.same_bank(candidate, length):
                    leftovers = []
                    if start < candidate:
                        leftovers.append([start, candidate])
                    if candidate + length < end:
                        leftovers.append([candidate + length, end])
                    free[index:index + 1] = leftovers
                    return candidate
                candidate = ((candidate // mapper.bank_size) + 1) * mapper.bank_size
        return None

    plans = []
    for slot in slots:
        if slot.id not in new_bytes:
            continue
        raw = new_bytes[slot.id]
        if not isinstance(raw, (bytes, bytearray, memoryview)):
            result.errors.append(f"invalid-payload: {slot.id}")
            return result
        data = bytes(raw)
        if len(data) <= slot.capacity:
            plans.append((slot, data, slot.pc, None))
            continue

        destination = allocate(len(data))
        if destination is None:
            result.errors.append(f"no-bank-safe-free-space: {slot.id} needs {len(data)}B")
            return result
        try:
            raw_stub = stub_builder(slot, destination)
            if not isinstance(raw_stub, (bytes, bytearray, memoryview)):
                raise TypeError("stub_builder must return bytes-like data")
            stub = bytes(raw_stub)
        except Exception as exc:
            result.errors.append(f"escape-stub-build-failed: {slot.id}: {exc}")
            return result
        if not stub:
            result.errors.append(f"empty-escape-stub: {slot.id}")
            return result
        if len(stub) > slot.capacity:
            result.errors.append(
                f"escape-stub-too-large: {slot.id} stub={len(stub)} slot={slot.capacity}"
            )
            return result
        plans.append((slot, data, destination, stub))

    # Commit only after every payload and game-specific stub has passed preflight.
    for slot, data, destination, stub in plans:
        if stub is None:
            result.rom[slot.pc:slot.pc + slot.capacity] = data + bytes([pad_byte]) * (slot.capacity - len(data))
            result.placements[slot.id] = slot.pc
            result.changed.append((slot.pc, slot.pc + slot.capacity))
        else:
            result.rom[destination:destination + len(data)] = data
            result.rom[slot.pc:slot.pc + slot.capacity] = stub + bytes([pad_byte]) * (slot.capacity - len(stub))
            result.placements[slot.id] = destination
            result.relocated.append(slot.id)
            result.changed.extend([(destination, destination + len(data)), (slot.pc, slot.pc + slot.capacity)])

    return result
