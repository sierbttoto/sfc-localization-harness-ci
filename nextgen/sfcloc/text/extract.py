"""Terminator-delimited string extraction with a lossless round-trip gate."""
from __future__ import annotations

from dataclasses import dataclass

from ..core import ConfigError
from .table import Table


@dataclass
class TextEntry:
    id: str
    region: str
    pc: int
    length: int
    raw: bytes
    text: str

    def to_dict(self) -> dict:
        return {"id": self.id, "region": self.region, "pc": self.pc, "length": self.length,
                "raw": self.raw.hex(), "text": self.text}


def extract_region(rom: bytes, table: Table, name: str, start: int, end: int,
                   terminator: bytes) -> list[TextEntry]:
    if not terminator or not (0 <= start < end <= len(rom)):
        raise ConfigError(f"region {name}: bad range/terminator")
    out, i = [], start
    while i < end:
        j = rom.find(terminator, i, end)
        if j < 0:
            break
        j += len(terminator)
        raw = bytes(rom[i:j])
        out.append(TextEntry(f"{name}:{i:06X}", name, i, len(raw), raw, table.decode(raw)))
        i = j
    return out


def roundtrip_failures(entries: list[TextEntry], table: Table) -> list[str]:
    """Identity-build gate: every extracted string must re-encode to identical bytes."""
    bad = []
    for e in entries:
        try:
            if table.encode(e.text) != e.raw:
                bad.append(e.id)
        except ConfigError:
            bad.append(e.id)
    return bad
