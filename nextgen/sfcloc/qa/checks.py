"""QA engine: every check returns Findings; any 'error' blocks completion."""
from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass

from ..rom.header import snes_checksum
from ..rom.mapper import Mapper
from ..text.table import TAG

KANA = re.compile(r"[\u3040-\u30ff\uff66-\uff9f]")


@dataclass
class Finding:
    severity: str   # 'error' | 'warn'
    code: str
    where: str
    message: str

    def to_dict(self) -> dict:
        return self.__dict__.copy()


def check_jp_residue(where: str, text: str) -> list[Finding]:
    plain = TAG.sub("", text)
    m = KANA.findall(plain)
    return [Finding("error", "jp-residue", where, f"殘留日文假名：{''.join(sorted(set(m)))}")] if m else []


def check_glyph_coverage(where: str, text: str, charset: set[str]) -> list[Finding]:
    missing = sorted({c for c in TAG.sub("", text) if c not in "\n\r" and c not in charset})
    return [Finding("error", "glyph-missing", where, f"字庫缺字：{''.join(missing)}")] if missing else []


def check_control_codes(where: str, src: str, tgt: str) -> list[Finding]:
    a, b = Counter(TAG.findall(src)), Counter(TAG.findall(tgt))
    if a != b:
        return [Finding("error", "control-code-mismatch", where, f"控制碼不一致：原文 {dict(a)}，譯文 {dict(b)}")]
    return []


def text_cells(ch: str) -> float:
    return 0.5 if ch.isascii() and ch.isprintable() else 1.0


def check_cells(where: str, text: str, max_cells: float | None, line_break_tags=("<LF>",)) -> list[Finding]:
    if not max_cells:
        return []
    t = text
    for tag in line_break_tags:
        t = t.replace(tag, "\n")
    out = []
    for n, line in enumerate(TAG.sub("", t).split("\n"), 1):
        w = sum(text_cells(c) for c in line)
        if w > max_cells:
            out.append(Finding("error", "line-overflow", where, f"第 {n} 行寬度 {w} > {max_cells}"))
    return out


def check_write_ranges(orig: bytes, new: bytes, allowed: list[tuple[int, int]]) -> list[Finding]:
    """Every changed byte must fall inside an explicitly allowed [start, end) range."""
    if len(orig) != len(new):
        return [Finding("error", "size-changed", "rom", f"ROM 大小改變 {len(orig)} → {len(new)}（需明確擴充流程）")]
    merged: list[list[int]] = []
    for s, e in sorted(allowed):            # merge overlapping/adjacent ranges: a contiguous
        if merged and s <= merged[-1][1]:   # edit may legitimately span two declared ranges
            merged[-1][1] = max(merged[-1][1], e)
        else:
            merged.append([s, e])
    allowed = [(s, e) for s, e in merged]
    out, i, n = [], 0, len(orig)
    while i < n:
        if orig[i] == new[i]:
            i += 1
            continue
        j = i
        while j < n and orig[j] != new[j]:
            j += 1
        if not any(s <= i and j <= e for s, e in allowed):
            out.append(Finding("error", "write-out-of-range", f"{i:#x}-{j:#x}", "修改落在允許範圍之外"))
        i = j
    return out


def check_pointer_targets(rom: bytes, mapper: Mapper, refs: list[tuple],
                          string_starts: set[int]) -> list[Finding]:
    """refs: (pointer_offset, width, bank[, base]). Each pointer must land on a known string start."""
    out = []
    for ref in refs:
        off, width, bank = ref[:3]
        base = ref[3] if len(ref) > 3 else None
        v = int.from_bytes(rom[off:off + width], "little")
        try:
            if base is not None:
                pc = base + v
                if pc >= len(rom):
                    raise ValueError("past end")
            else:
                pc = mapper.snes_to_pc(v if width == 3 else (bank << 16) | v)
        except ValueError:
            out.append(Finding("error", "pointer-unmapped", f"{off:#x}", f"指標值 {v:#x} 無法對應到 ROM"))
            continue
        if pc not in string_starts:
            out.append(Finding("error", "pointer-bad-target", f"{off:#x}", f"指標指向 {pc:#x}，不是任何字串起點"))
    return out


def check_rom_checksum(rom: bytes, header_off: int) -> list[Finding]:
    stored = rom[header_off + 0x1E] | (rom[header_off + 0x1F] << 8)
    comp = rom[header_off + 0x1C] | (rom[header_off + 0x1D] << 8)
    ok = stored == snes_checksum(rom) and (stored ^ comp) == 0xFFFF
    return [] if ok else [Finding("error", "checksum", "header", "內部檢查碼與 ROM 內容不符")]
