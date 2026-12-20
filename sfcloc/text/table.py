"""Thingy-style .tbl character tables: ``HH=text`` (hex bytes -> text), longest match.

Control codes are ordinary entries whose text looks like ``<END>``; bytes with no
entry decode to ``<$XX>`` and ``<$XX>`` always encodes back to that byte, so
decode->encode is lossless for any input.
"""
from __future__ import annotations

import re

from ..core import ConfigError

_RAW = re.compile(r"<\$([0-9A-Fa-f]{2})>")
TAG = re.compile(r"<[^<>\n]+>")


class Table:
    def __init__(self, entries: dict[bytes, str]):
        self.by_bytes: dict[bytes, str] = dict(entries)
        self.by_text: dict[str, bytes] = {}
        for k, v in entries.items():
            if v in self.by_text and self.by_text[v] != k:
                raise ConfigError(f"table maps {v!r} to two different byte sequences")
            self.by_text[v] = k
        self.max_key = max((len(k) for k in entries), default=1)
        self.max_text = max((len(v) for v in self.by_text), default=1)

    @classmethod
    def parse(cls, text: str) -> "Table":
        entries: dict[bytes, str] = {}
        for n, line in enumerate(text.splitlines(), 1):
            if not line.strip() or line.lstrip().startswith((";", "#")):
                continue
            key, sep, val = line.partition("=")
            if not sep or val == "":
                raise ConfigError(f"table line {n}: expected HH=text")
            if val == r"\s":
                val = " "
            try:
                kb = bytes.fromhex(key.strip())
            except ValueError as exc:
                raise ConfigError(f"table line {n}: bad hex {key!r}") from exc
            if not kb or kb in entries:
                raise ConfigError(f"table line {n}: empty or duplicate key {key!r}")
            entries[kb] = val
        return cls(entries)

    @classmethod
    def load(cls, path) -> "Table":
        from pathlib import Path
        return cls.parse(Path(path).read_text(encoding="utf-8"))

    def dump(self) -> str:
        lines = []
        for key, value in sorted(self.by_bytes.items()):
            encoded_value = r"\s" if value == " " else value
            lines.append(f"{key.hex().upper()}={encoded_value}\n")
        return "".join(lines)

    def decode(self, data: bytes) -> str:
        out, i = [], 0
        while i < len(data):
            for ln in range(min(self.max_key, len(data) - i), 0, -1):
                v = self.by_bytes.get(data[i:i + ln])
                if v is not None:
                    out.append(v)
                    i += ln
                    break
            else:
                out.append(f"<${data[i]:02X}>")
                i += 1
        return "".join(out)

    def encode(self, text: str) -> bytes:
        out, i = bytearray(), 0
        while i < len(text):
            m = _RAW.match(text, i)
            if m:
                out.append(int(m.group(1), 16))
                i = m.end()
                continue
            for ln in range(min(self.max_text, len(text) - i), 0, -1):
                k = self.by_text.get(text[i:i + ln])
                if k is not None:
                    out += k
                    i += ln
                    break
            else:
                raise ConfigError(f"character {text[i]!r} (U+{ord(text[i]):04X}) has no table entry")
        return bytes(out)

    def glyph_chars(self) -> set[str]:
        """Single-character entries (i.e. real glyphs, not <TAG> control codes)."""
        return {v for v in self.by_text if len(v) == 1}
