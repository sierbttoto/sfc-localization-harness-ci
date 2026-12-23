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
    """Extract strings while skipping configured command parameters and DBCS trails.

    A terminator byte inside a configured command argument or a multi-byte prefix
    is data, not a string boundary. The table also decodes those tokens as one
    lossless placeholder so translation QA can preserve them.
    """
    if not terminator or not (0 <= start < end <= len(rom)):
        raise ConfigError(f"region {name}: bad range/terminator")
    if terminator[0] in table.command_args or terminator[0] in table.prefix_args:
        raise ConfigError("terminator first byte conflicts with a configured command or prefix lead byte")
    out, pos, string_start = [], start, start
    while pos < end:
        first = rom[pos]
        is_configured_token = first in table.command_args or first in table.prefix_args
        if not is_configured_token and rom.startswith(terminator, pos, end):
            stop = pos + len(terminator)
            raw = bytes(rom[string_start:stop])
            out.append(TextEntry(f"{name}:{string_start:06X}", name, string_start,
                                 len(raw), raw, table.decode(raw)))
            string_start = stop
            pos = stop
            continue
        pos += table.token_width(rom, pos, end)
    return out


def roundtrip_failures(entries: list[TextEntry], table: Table) -> list[str]:
    """Identity-build gate: every extracted string must re-encode to identical bytes."""
    bad = []
    for entry in entries:
        try:
            if table.encode(entry.text) != entry.raw:
                bad.append(entry.id)
        except ConfigError:
            bad.append(entry.id)
    return bad
