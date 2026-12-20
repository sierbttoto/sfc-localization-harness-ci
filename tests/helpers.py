"""Synthetic LoROM used by tests. Contains no commercial data."""
from __future__ import annotations

import json
from pathlib import Path

from sfcloc.rom.header import fix_checksum

TBL_JA = "00=<END>\n0A=<LF>\n41=あ\n42=い\n43=う\n44=え\n45=お\n46=か\n47=き\n48=く\n30=0\n31=1\n"
# strings: (text bytes incl. terminator)
JA = [b"\x41\x42\x43\x00", b"\x44\x45\x0a\x46\x47\x00", b"\x48\x49\x00"[:2] + b"\x00", b"\x41\x41\x41\x41\x00", b"\x30\x31\x00"]
STR_BASE = 0x100          # file offset of first string (SNES 00:8100)
PTR_BASE = 0x40           # pointer table file offset
FREE = (0x4000, 0x4400)   # blank free space


def make_rom() -> tuple[bytes, list[int]]:
    rom = bytearray(b"\xff" * 0x10000)
    pcs, pos = [], STR_BASE
    for s in JA:
        rom[pos:pos + len(s)] = s
        pcs.append(pos)
        pos += len(s)
    for i, pc in enumerate(pcs):
        rom[PTR_BASE + 2 * i:PTR_BASE + 2 * i + 2] = (0x8000 + pc).to_bytes(2, "little")
    rom[0x180:0x200] = b"\x00" * 0x80  # padding after text so the region ends cleanly
    h = 0x7FC0
    rom[h:h + 21] = b"SYNTH TEST ROM       "
    rom[h + 0x15] = 0x20
    rom[h + 0x16] = 0x00
    rom[h + 0x17] = 0x06
    rom[h + 0x18] = 0x00
    rom[h + 0x3C:h + 0x3E] = (0x8000).to_bytes(2, "little")
    rom[h + 0x3A:h + 0x3C] = (0x8010).to_bytes(2, "little")
    fix_checksum(rom, h)
    return bytes(rom), pcs


def write_game(game_dir: Path, rom: bytes, sha256: str, translations: dict | None) -> None:
    (game_dir / "encoding").mkdir(parents=True)
    (game_dir / "glossary").mkdir()
    (game_dir / "text").mkdir()
    (game_dir / "encoding" / "ja.tbl").write_text(TBL_JA, encoding="utf-8")
    (game_dir / "glossary" / "terms.json").write_text(json.dumps(
        {"terms": [{"ja": "あい", "zh": "愛", "category": "term"}]}, ensure_ascii=False), encoding="utf-8")
    (game_dir / "game.toml").write_text(f'''
[game]
id = "synth"
title = "Synthetic Test ROM"

[rom]
sha256 = "{sha256}"

[encoding]
table = "encoding/ja.tbl"

[[text_regions]]
name = "dlg"
start = 0x100
end = 0x180
terminator = "00"

[[pointer_scan]]
bank = 0x00
width = 2
min_run = 3

[free_space]
ranges = [[0x4000, 0x4400]]

[[font.code_ranges]]
start = 0x80
end = 0xFF
width = 1

[qa]
max_cells_per_line = 10
''', encoding="utf-8")
    if translations is not None:
        (game_dir / "text" / "translations.json").write_text(json.dumps(translations, ensure_ascii=False), encoding="utf-8")
