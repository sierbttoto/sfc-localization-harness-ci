"""Pointer-table discovery for text: find runs of 2/3-byte pointers hitting known string starts."""
from __future__ import annotations

from dataclasses import dataclass, field

from ..rom.mapper import Mapper


@dataclass(frozen=True)
class PointerRef:
    offset: int   # file offset of the pointer bytes
    width: int    # 2 (bank-local) or 3 (full 24-bit)
    bank: int     # CPU bank used to resolve a 2-byte pointer (ignored for width 3 / linear base)
    base: int | None = None  # if set: 2-byte pointer is a plain offset, target file offset = base + value


@dataclass
class PointerTable:
    offset: int
    width: int
    bank: int
    targets: list[int] = field(default_factory=list)  # file offsets pointed to, in table order
    base: int | None = None

    @property
    def count(self) -> int:
        return len(self.targets)

    def refs(self) -> dict[int, list[PointerRef]]:
        out: dict[int, list[PointerRef]] = {}
        for i, t in enumerate(self.targets):
            out.setdefault(t, []).append(PointerRef(self.offset + i * self.width, self.width, self.bank, self.base))
        return out

    def to_dict(self) -> dict:
        return {"offset": self.offset, "width": self.width, "bank": self.bank, "count": self.count,
                "targets": self.targets, "base": self.base}


def scan_pointer_tables(rom: bytes, mapper: Mapper, targets: set[int], bank: int, width: int = 2,
                        min_run: int = 3, base: int | None = None, min_distinct: int = 1) -> list[PointerTable]:
    """Find runs of >= min_run consecutive pointers that all resolve to a known string start.

    ``base`` switches to linear mode (target = base + value, 2-byte only); a run must also
    contain >= ``min_distinct`` different targets and zero-valued pointers are never accepted
    in linear mode (zero padding would otherwise match a string at ``base``).

    This is evidence, not proof: a table found here still has to be confirmed at runtime
    (see the emulator stage) before relocation relies on it.
    """
    if width not in (2, 3) or (base is not None and width != 2):
        raise ValueError("width must be 2 or 3 (linear base mode: 2 only)")
    found: list[PointerTable] = []
    i, n = 0, len(rom)
    while i + width <= n:
        run: list[int] = []
        j = i
        while j + width <= n:
            v = int.from_bytes(rom[j:j + width], "little")
            if base is not None:
                if v == 0:
                    break
                pc = base + v
            else:
                try:
                    pc = mapper.snes_to_pc(v if width == 3 else (bank << 16) | v)
                except ValueError:
                    break
            if pc not in targets:
                break
            run.append(pc)
            j += width
        if len(run) >= min_run and len(set(run)) >= min_distinct:
            found.append(PointerTable(i, width, bank, run, base))
            i = j
        else:
            i += 1
    return found


def merge_refs(tables: list[PointerTable]) -> dict[int, list[PointerRef]]:
    out: dict[int, list[PointerRef]] = {}
    for t in tables:
        for k, v in t.refs().items():
            out.setdefault(k, []).extend(v)
    return out
