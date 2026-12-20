"""Dictionary (DTE-style) expansion: ``<call> <index>`` -> dictionary entry bytes.

Generic and ROM-free: callers pass the entries. ``expand`` is lossless-checked by
``compress_exact``-style callers only when they keep the original bytes; translations
normally do not re-use dictionary calls.
"""
from __future__ import annotations

from ..core import ConfigError


def expand(data: bytes, entries: dict[int, bytes], call: int = 0x03, terminator: int | None = None,
           max_depth: int = 4) -> bytes:
    """Expand dictionary calls. A trailing lone call byte is kept as-is."""
    out = bytearray()
    i = 0
    while i < len(data):
        b = data[i]
        if b == call and i + 1 < len(data):
            idx = data[i + 1]
            if idx not in entries:
                raise ConfigError(f"dictionary index 0x{idx:02X} has no entry")
            if max_depth <= 0:
                raise ConfigError("dictionary expansion too deep (cycle?)")
            out += expand(entries[idx], entries, call, terminator, max_depth - 1)
            i += 2
        else:
            out.append(b)
            i += 1
    return bytes(out)


def read_entries(rom: bytes, table_off: int, count: int, end: int) -> dict[int, bytes]:
    """Read ``count`` entries whose 16-bit little-endian offsets (relative to ``table_off``) point at data ending with byte ``end``."""
    res: dict[int, bytes] = {}
    for i in range(count):
        o = table_off + int.from_bytes(rom[table_off + 2 * i: table_off + 2 * i + 2], "little")
        j = o
        while j < len(rom) and rom[j] != end:
            j += 1
        if j >= len(rom):
            raise ConfigError(f"dictionary entry {i} is not terminated")
        res[i] = bytes(rom[o:j])
    return res
