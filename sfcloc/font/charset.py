"""Chinese charset collection, glyph-slot budgeting and target .tbl generation."""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass

from ..core import ConfigError
from ..text.table import TAG, Table


@dataclass(frozen=True)
class CodeRange:
    start: int
    end: int      # inclusive
    width: int    # bytes per code (1 or 2)
    byteorder: str = "big"

    @property
    def size(self) -> int:
        return self.end - self.start + 1

    def code(self, n: int) -> bytes:
        if self.byteorder not in ("big", "little"):
            raise ConfigError(f"invalid code byteorder: {self.byteorder}")
        return (self.start + n).to_bytes(self.width, self.byteorder)


def collect_chars(texts: list[str]) -> Counter:
    """Glyph usage frequency, ignoring <TAG> control codes and newlines."""
    c: Counter = Counter()
    for t in texts:
        for ch in TAG.sub("", t):
            if ch not in "\n\r":
                c[ch] += 1
    return c


def assign_codes(chars: Counter, ranges: list[CodeRange], used: set[bytes]) -> dict[str, bytes]:
    """Give the most frequent characters the shortest/lowest free codes. Raises on overflow."""
    free: list[bytes] = []
    for r in ranges:
        free += [c for c in (r.code(i) for i in range(r.size)) if c not in used]
    need = [ch for ch, _ in sorted(chars.items(), key=lambda kv: (-kv[1], kv[0]))]
    if len(need) > len(free):
        raise ConfigError(f"glyph budget exceeded: {len(need)} characters need slots, only {len(free)} free")
    # Stable length-only sort: CodeRange generates numeric code order. Sorting raw
    # bytes would scramble little-endian word codes at every 0xXXFF boundary.
    free.sort(key=len)
    return dict(zip(need, free))


def build_target_table(source: Table, chars: Counter, ranges: list[CodeRange],
                       keep_ascii: bool = True) -> tuple[Table, dict]:
    """Target table = source control codes (+ reusable ASCII) + newly assigned glyph codes."""
    entries: dict[bytes, str] = {}
    for k, v in source.by_bytes.items():
        if len(v) > 1 and v.startswith("<"):
            entries[k] = v                          # control codes always survive
        elif keep_ascii and len(v) == 1 and v.isascii():
            entries[k] = v
    kept_chars = {v for v in entries.values()}
    todo = Counter({c: n for c, n in chars.items() if c not in kept_chars})
    assigned = assign_codes(todo, ranges, set(entries))
    for ch, code in assigned.items():
        entries[code] = ch
    report = {"distinct_chars": len(chars), "reused_ascii": len(chars) - len(todo),
              "new_glyphs": len(assigned),
              "free_after": sum(r.size for r in ranges) - len(assigned)}
    return Table(entries), report
