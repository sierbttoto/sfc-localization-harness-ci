"""Conservative evidence-labelled SNES text candidate scanning.

Finds byte ranges that may be script messages. It does not infer CPU addresses,
claim runtime use, or modify ROM data. Hits remain candidate_only until verified.
"""
from __future__ import annotations

import hashlib
import re
from collections import Counter
from typing import Callable, Iterable, Mapping

from ..core import ConfigError
from .table import Table, TAG

_KANA = re.compile(r"[\u3040-\u30ff\uff66-\uff9f]")


def _arg_map(values: Mapping[int | str, int] | None, name: str) -> dict[int, int]:
    result = {}
    for raw_key, raw_count in (values or {}).items():
        if isinstance(raw_key, bool) or isinstance(raw_count, bool):
            raise ConfigError(f"{name}: keys and argument counts must be integers")
        try:
            key = int(raw_key, 0) if isinstance(raw_key, str) else int(raw_key)
            count = int(raw_count)
        except (TypeError, ValueError) as exc:
            raise ConfigError(f"{name}: keys and argument counts must be integers") from exc
        minimum = 1 if name == "prefix_args" else 0
        if not 0 <= key <= 0xFF or count < minimum or count > 0xFF:
            raise ConfigError(f"{name}: byte keys must be 0..255 and counts in {minimum}..255")
        result[key] = count
    return result


def _match(table: Table, data: bytes, pos: int) -> tuple[bytes, str] | None:
    for width in range(min(table.max_key, len(data) - pos), 0, -1):
        token = data[pos:pos + width]
        value = table.by_bytes.get(token)
        if value is not None:
            return token, value
    return None


def _is_control(value: str) -> bool:
    return value.startswith("<") and value.endswith(">")


def _parse_one(
    rom: bytes,
    start: int,
    table: Table,
    terminator: bytes,
    commands: dict[int, int],
    prefixes: dict[int, int],
    max_bytes: int,
    glyph_validator: Callable[[bytes, str], bool] | None,
    valid_codes: set[bytes] | None,
) -> tuple[dict | None, str | None]:
    pos = start
    glyphs = controls = 0

    while pos < len(rom) and pos - start < max_bytes:
        if rom.startswith(terminator, pos):
            content = rom[start:pos]
            decoded = table.decode(content)
            plain = TAG.sub("", decoded)
            kana_count = len(_KANA.findall(plain))
            return {
                "end_pc": pos + len(terminator),
                "content_end_pc": pos,
                "raw": rom[start:pos + len(terminator)],
                "decoded_text": decoded,
                "glyph_count": glyphs,
                "control_count": controls,
                "kana_count": kana_count,
                "kana_ratio": round(kana_count / max(len(plain), 1), 4),
            }, None

        first = rom[pos]
        if first in commands:
            width = 1 + commands[first]
            if pos + width > len(rom) or pos + width - start > max_bytes:
                return None, "truncated_command"
            pos += width
            controls += 1
            continue

        if first in prefixes:
            width = 1 + prefixes[first]
            if pos + width > len(rom) or pos + width - start > max_bytes:
                return None, "truncated_prefix"
            token = rom[pos:pos + width]
            value = table.by_bytes.get(token)
            if value is None:
                return None, "unknown_prefixed_glyph"
        else:
            matched = _match(table, rom, pos)
            if matched is None:
                return None, "unknown_byte"
            token, value = matched
            width = len(token)

        if _is_control(value):
            controls += 1
        else:
            if valid_codes is not None and token not in valid_codes:
                return None, "glyph_not_in_verified_set"
            if glyph_validator is not None and not glyph_validator(token, value):
                return None, "glyph_validator_rejected"
            glyphs += 1
        pos += width

    return None, "unterminated_at_eof" if pos >= len(rom) else "message_limit_exceeded"


def _ranges(ranges: Iterable[tuple[int, int]] | None, size: int) -> list[tuple[int, int]]:
    if ranges is None:
        return [(0, size)]
    result = []
    for start, end in ranges:
        start, end = int(start), int(end)
        if start < 0 or end <= start or end > size:
            raise ConfigError(f"invalid scan range [{start:#x}, {end:#x}) for ROM size {size:#x}")
        result.append((start, end))
    merged: list[list[int]] = []
    for start, end in sorted(result):
        if merged and start <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], end)
        else:
            merged.append([start, end])
    return [(start, end) for start, end in merged]


def _runs(messages: list[dict], minimum: int) -> list[dict]:
    grouped = []
    for item in messages:
        if grouped and item["start_pc"] == grouped[-1]["end_pc"]:
            run = grouped[-1]
            run["end_pc"] = item["end_pc"]
            run["message_ids"].append(item["id"])
            run["message_count"] += 1
            run["glyph_count"] += item["glyph_count"]
        else:
            grouped.append({
                "start_pc": item["start_pc"],
                "end_pc": item["end_pc"],
                "message_ids": [item["id"]],
                "message_count": 1,
                "glyph_count": item["glyph_count"],
                "verification_status": "candidate_only",
            })
    return [run for run in grouped if run["message_count"] >= minimum]


def scan_message_candidates(
    rom: bytes,
    table: Table,
    *,
    terminator: bytes = b"\x00",
    command_args: Mapping[int | str, int] | None = None,
    prefix_args: Mapping[int | str, int] | None = None,
    min_glyphs: int = 4,
    min_run: int = 2,
    max_message_bytes: int = 600,
    min_kana_ratio: float = 0.0,
    anchor_mode: str = "terminator",
    include_rom_start: bool = True,
    start_ranges: Iterable[tuple[int, int]] | None = None,
    candidate_starts: Iterable[int] | None = None,
    valid_glyph_codes: Iterable[bytes] | None = None,
    glyph_validator: Callable[[bytes, str], bool] | None = None,
    max_candidates: int | None = None,
) -> dict:
    """Return a JSON-compatible candidate report. Input bytes are never modified.

    Terminator anchoring scans file offset zero (optional), explicit starts, and
    offsets immediately after the terminator. The any mode scans every offset.
    """
    if not isinstance(rom, bytes):
        rom = bytes(rom)
    if not terminator:
        raise ConfigError("terminator must not be empty")
    if min_glyphs < 1 or min_run < 1 or max_message_bytes < len(terminator):
        raise ConfigError("min_glyphs/min_run must be positive and max_message_bytes must fit the terminator")
    if not 0.0 <= min_kana_ratio <= 1.0:
        raise ConfigError("min_kana_ratio must be between 0 and 1")
    if anchor_mode not in {"terminator", "any"}:
        raise ConfigError("anchor_mode must be 'terminator' or 'any'")
    if max_candidates is not None and max_candidates < 1:
        raise ConfigError("max_candidates must be positive when supplied")

    commands = _arg_map(table.command_args if command_args is None else command_args, "command_args")
    prefixes = _arg_map(table.prefix_args if prefix_args is None else prefix_args, "prefix_args")
    if terminator[0] in commands or terminator[0] in prefixes:
        raise ConfigError("terminator first byte conflicts with a configured command or prefix lead byte")
    # Keep the byte parser and the display decoder on exactly the same token grammar,
    # including callers that pass scan widths separately from the Table instance.
    scan_table = Table(table.by_bytes, command_args=commands, prefix_args=prefixes)
    scan_ranges = _ranges(start_ranges, len(rom))
    explicit = {int(offset) for offset in (candidate_starts or [])}
    if any(offset < 0 or offset >= len(rom) for offset in explicit):
        raise ConfigError("candidate_starts contains an offset outside the ROM")
    if any(not any(start <= offset < end for start, end in scan_ranges) for offset in explicit):
        raise ConfigError("candidate_starts contains an offset outside the configured scan ranges")
    valid_codes = set(valid_glyph_codes) if valid_glyph_codes is not None else None
    source_sha256 = hashlib.sha256(rom).hexdigest()

    candidates: list[dict] = []
    rejected: Counter[str] = Counter()
    examined = 0

    for range_start, range_end in scan_ranges:
        pos = range_start
        while pos < range_end:
            if pos in explicit:
                anchor = "explicit_start"
            elif pos == 0 and include_rom_start:
                anchor = "rom_start"
            elif anchor_mode == "any":
                anchor = "unanchored"
            elif pos >= len(terminator) and rom[pos - len(terminator):pos] == terminator:
                anchor = "after_terminator"
            else:
                pos += 1
                continue

            examined += 1
            parsed, reason = _parse_one(
                rom, pos, scan_table, terminator, commands, prefixes, max_message_bytes,
                glyph_validator, valid_codes,
            )
            if parsed is None:
                rejected[reason or "invalid"] += 1
                pos += 1
                continue
            if parsed["glyph_count"] < min_glyphs:
                rejected["too_few_glyphs"] += 1
                pos += 1
                continue
            if parsed["kana_ratio"] < min_kana_ratio:
                rejected["kana_ratio_below_threshold"] += 1
                pos += 1
                continue
            if parsed["end_pc"] > range_end:
                rejected["candidate_crosses_scan_range"] += 1
                pos += 1
                continue

            candidates.append({
                "id": f"msg_{len(candidates) + 1:06d}",
                "start_pc": pos,
                "content_end_pc": parsed["content_end_pc"],
                "end_pc": parsed["end_pc"],
                "length": parsed["end_pc"] - pos,
                "terminator_hex": terminator.hex().upper(),
                "raw_hex": parsed["raw"].hex().upper(),
                "decoded_text": parsed["decoded_text"],
                "glyph_count": parsed["glyph_count"],
                "control_count": parsed["control_count"],
                "kana_count": parsed["kana_count"],
                "kana_ratio": parsed["kana_ratio"],
                "anchor": anchor,
                "verification_status": "candidate_only",
                "runtime_confirmation_required": True,
                "source_rom_sha256": source_sha256,
                "confirmation_hint": "Confirm this exact ROM read with a Mesen/Snes9x read breakpoint or trace before using it as a text region.",
            })
            pos = parsed["end_pc"]
            if max_candidates is not None and len(candidates) >= max_candidates:
                break
        if max_candidates is not None and len(candidates) >= max_candidates:
            break

    runs = _runs(candidates, min_run)
    return {
        "format": "sfcloc-text-candidates-v1",
        "source_rom": {"size_bytes": len(rom), "sha256": source_sha256},
        "scan": {
            "terminator_hex": terminator.hex().upper(),
            "anchor_mode": anchor_mode,
            "start_ranges": [[start, end] for start, end in scan_ranges],
            "explicit_start_count": len(explicit),
            "min_glyphs": min_glyphs,
            "min_run": min_run,
            "max_message_bytes": max_message_bytes,
            "min_kana_ratio": min_kana_ratio,
            "examined_start_positions": examined,
        },
        "summary": {
            "candidate_messages": len(candidates),
            "candidate_runs": len(runs),
            "rejected_start_positions": sum(rejected.values()),
            "rejections_by_reason": dict(sorted(rejected.items())),
            "verification_status": "candidate_only",
        },
        "candidates": candidates,
        "runs": runs,
        "limitations": [
            "File offsets are reported; CPU/PC address mapping is not inferred.",
            "A grammar-valid byte sequence is not proof that the game reads it at runtime.",
            "Candidate ranges require game-specific review and runtime read-breakpoint confirmation.",
            "The input ROM is treated as immutable; this scanner does not write or patch ROM data.",
        ],
    }
