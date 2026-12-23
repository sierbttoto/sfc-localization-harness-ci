"""Thingy-style .tbl tables with lossless parameter-aware command tokens.

Optional command_args maps a one-byte command to its raw parameter byte count.
Optional prefix_args maps a lead byte to the number of following bytes in a
multi-byte glyph. Parameterized commands decode as <NAME:AABB>; unmapped
multi-byte prefixes decode as <$01AABB>. Both forms encode losslessly.
"""
from __future__ import annotations

import re
from collections.abc import Mapping

from ..core import ConfigError

_RAW = re.compile(r"<\$((?:[0-9A-Fa-f]{2})+)>")
_PARAM = re.compile(r"<([^<>:\n]+):([0-9A-Fa-f]*)>")
TAG = re.compile(r"<[^<>\n]+>")


def _normalise_arg_map(values, name: str, *, allow_zero: bool = True) -> dict[int, int]:
    if values is None:
        return {}
    if not isinstance(values, Mapping):
        raise ConfigError(f"{name} must be a mapping of byte values to parameter lengths")
    result: dict[int, int] = {}
    for raw_key, raw_count in values.items():
        if isinstance(raw_key, bool):
            raise ConfigError(f"{name} byte keys must be integers")
        try:
            if isinstance(raw_key, int):
                key = raw_key
            else:
                value = str(raw_key).strip()
                try:
                    key = int(value, 0)
                except ValueError:
                    key = int(value, 10)
            if isinstance(raw_count, bool):
                raise ValueError("boolean parameter length")
            count = int(raw_count)
        except (TypeError, ValueError) as exc:
            raise ConfigError(f"{name} keys and parameter lengths must be integers") from exc
        if not 0 <= key <= 0xFF or count < (0 if allow_zero else 1) or count > 0xFF:
            raise ConfigError(f"{name} requires byte keys 0..255 and valid parameter lengths")
        result[key] = count
    return result


class Table:
    def __init__(self, entries: dict[bytes, str], command_args=None, prefix_args=None):
        self.by_bytes: dict[bytes, str] = dict(entries)
        self.by_text: dict[str, bytes] = {}
        for key, value in entries.items():
            if not isinstance(key, bytes) or not key:
                raise ConfigError("table keys must be non-empty byte strings")
            if not isinstance(value, str) or not value:
                raise ConfigError("table values must be non-empty strings")
            if value in self.by_text and self.by_text[value] != key:
                raise ConfigError(f"table maps {value!r} to two different byte sequences")
            self.by_text[value] = key
        self.command_args = _normalise_arg_map(command_args, "command_args")
        self.prefix_args = _normalise_arg_map(prefix_args, "prefix_args", allow_zero=False)
        overlap = set(self.command_args) & set(self.prefix_args)
        if overlap:
            raise ConfigError("a byte cannot be both a command and a DBCS prefix: " +
                              ", ".join(f"{x:02X}" for x in sorted(overlap)))
        self.max_key = max((len(key) for key in entries), default=1)
        self.max_text = max((len(value) for value in self.by_text), default=1)

    @classmethod
    def parse(cls, text: str, command_args=None, prefix_args=None) -> "Table":
        entries: dict[bytes, str] = {}
        for n, line in enumerate(text.splitlines(), 1):
            if not line.strip() or line.lstrip().startswith((";", "#")):
                continue
            key, sep, value = line.partition("=")
            if not sep or value == "":
                raise ConfigError(f"table line {n}: expected HH=text")
            try:
                raw_key = bytes.fromhex(key.strip())
            except ValueError as exc:
                raise ConfigError(f"table line {n}: bad hex {key!r}") from exc
            if not raw_key or raw_key in entries:
                raise ConfigError(f"table line {n}: empty or duplicate key {key!r}")
            entries[raw_key] = value
        return cls(entries, command_args=command_args, prefix_args=prefix_args)

    @classmethod
    def load(cls, path, command_args=None, prefix_args=None) -> "Table":
        from pathlib import Path
        return cls.parse(Path(path).read_text(encoding="utf-8"),
                         command_args=command_args, prefix_args=prefix_args)

    def dump(self) -> str:
        return "".join(f"{key.hex().upper()}={value}\n"
                       for key, value in sorted(self.by_bytes.items()))

    def _match(self, data: bytes, pos: int, end: int | None = None):
        stop = len(data) if end is None else min(end, len(data))
        for width in range(min(self.max_key, stop - pos), 0, -1):
            token = data[pos:pos + width]
            value = self.by_bytes.get(token)
            if value is not None:
                return token, value
        return None

    def token_width(self, data: bytes, pos: int, end: int | None = None) -> int:
        """Return the encoded width at pos, respecting command args and DBCS prefixes."""
        stop = len(data) if end is None else min(end, len(data))
        if pos < 0 or pos >= stop:
            raise ConfigError("token position is outside the data range")
        first = data[pos]
        if first in self.command_args:
            width = 1 + self.command_args[first]
        elif first in self.prefix_args:
            width = 1 + self.prefix_args[first]
        else:
            match = self._match(data, pos, stop)
            width = len(match[0]) if match else 1
        if pos + width > stop:
            raise ConfigError(f"truncated token at {pos:#x}: needs {width} bytes, only {stop - pos} remain")
        return width

    def validate_terminator(self, terminator: bytes) -> None:
        """Reject terminators that overlap configured leads or table tokens."""
        if not terminator:
            raise ConfigError("terminator must not be empty")
        if terminator[0] in self.command_args or terminator[0] in self.prefix_args:
            raise ConfigError("terminator first byte conflicts with a configured command or prefix lead byte")
        for token in self.by_bytes:
            if token != terminator and (token.startswith(terminator) or terminator.startswith(token)):
                raise ConfigError(
                    "terminator overlaps a table token; reserve a distinct terminator or revise the token grammar"
                )

    def decode(self, data: bytes) -> str:
        out, pos = [], 0
        while pos < len(data):
            first = data[pos]
            if first in self.command_args:
                arg_count = self.command_args[first]
                width = 1 + arg_count
                if pos + width > len(data):
                    raise ConfigError(f"truncated command {first:02X} at {pos:#x}")
                args = data[pos + 1:pos + width]
                command = self.by_bytes.get(bytes([first]))
                if arg_count:
                    if command and command.startswith("<") and command.endswith(">"):
                        name = command[1:-1]
                    else:
                        name = "$%02X" % first
                    out.append("<" + name + ":" + args.hex().upper() + ">")
                else:
                    out.append(command if command is not None else ("<$%02X>" % first))
                pos += width
                continue

            if first in self.prefix_args:
                width = 1 + self.prefix_args[first]
                if pos + width > len(data):
                    raise ConfigError(f"truncated prefix {first:02X} at {pos:#x}")
                token = data[pos:pos + width]
                value = self.by_bytes.get(token)
                out.append(value if value is not None else ("<$" + token.hex().upper() + ">"))
                pos += width
                continue

            match = self._match(data, pos)
            if match is None:
                out.append("<$%02X>" % first)
                pos += 1
            else:
                token, value = match
                out.append(value)
                pos += len(token)
        return "".join(out)

    def encode(self, text: str) -> bytes:
        out, pos = bytearray(), 0
        while pos < len(text):
            parameter = _PARAM.match(text, pos)
            if parameter:
                name, raw_args = parameter.groups()
                try:
                    args = bytes.fromhex(raw_args)
                except ValueError as exc:
                    raise ConfigError(f"invalid command arguments in {parameter.group(0)!r}") from exc
                if name.startswith("$"):
                    try:
                        command = bytes.fromhex(name[1:])
                    except ValueError as exc:
                        raise ConfigError(f"invalid raw command in {parameter.group(0)!r}") from exc
                    if len(command) != 1:
                        raise ConfigError("parameterized raw command must contain exactly one command byte")
                    key = command[0]
                else:
                    key_bytes = self.by_text.get("<" + name + ">")
                    if key_bytes is None or len(key_bytes) != 1:
                        raise ConfigError(f"unknown parameterized command <{name}>")
                    key = key_bytes[0]
                expected = self.command_args.get(key)
                if expected is None:
                    raise ConfigError(f"byte {key:02X} is not configured as a parameterized command")
                if len(args) != expected:
                    raise ConfigError(f"command {key:02X} requires {expected} parameter bytes, got {len(args)}")
                out.append(key)
                out.extend(args)
                pos = parameter.end()
                continue

            raw = _RAW.match(text, pos)
            if raw:
                raw_bytes = bytes.fromhex(raw.group(1))
                first_byte = raw_bytes[0]
                if first_byte in self.command_args:
                    expected = 1 + self.command_args[first_byte]
                    if len(raw_bytes) != expected:
                        raise ConfigError(
                            f"raw command token {raw.group(0)} must be exactly {expected} bytes"
                        )
                if first_byte in self.prefix_args:
                    expected = 1 + self.prefix_args[first_byte]
                    if len(raw_bytes) != expected:
                        raise ConfigError(
                            f"raw prefix token {raw.group(0)} must be exactly {expected} bytes"
                        )
                out.extend(raw_bytes)
                pos = raw.end()
                continue

            matched = False
            for width in range(min(self.max_text, len(text) - pos), 0, -1):
                token = text[pos:pos + width]
                key = self.by_text.get(token)
                if key is not None:
                    if len(key) == 1 and self.command_args.get(key[0], 0) > 0:
                        raise ConfigError(f"command {token} requires a parameterized token")
                    out.extend(key)
                    pos += width
                    matched = True
                    break
            if not matched:
                char = text[pos]
                raise ConfigError(f"character/token {char!r} (U+{ord(char):04X}) has no table entry")
        return bytes(out)

    def glyph_chars(self) -> set[str]:
        """Single-character entries (i.e. real glyphs, not <TAG> control codes)."""
        return {value for value in self.by_text if len(value) == 1}
