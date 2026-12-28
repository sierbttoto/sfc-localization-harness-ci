#!/usr/bin/env python3
"""Create a deterministic 32 KiB LoROM used only to smoke-test MesenCE CI.

The cartridge writes known values to two mirrored WRAM addresses, allowing the
headless Lua probe to verify real MesenCE write and CPU-exec callbacks.
"""
from pathlib import Path

out = Path("artifacts/mesence-runtime/synthetic-sugoro-mesence-probe.sfc")
out.parent.mkdir(parents=True, exist_ok=True)
rom = bytearray([0xFF]) * 0x8000

# Native-mode reset stub:
# - initialize the stack
# - write $42 to WRAM $18B3
# - write $17 to WRAM $18B5
# - loop forever
program = bytes([
    0x78,             # SEI
    0x18,             # CLC
    0xFB,             # XCE
    0xC2, 0x30,       # REP #$30
    0xA2, 0xFF, 0x1F, # LDX #$1FFF
    0x9A,             # TXS
    0xE2, 0x20,       # SEP #$20 (8-bit accumulator)
    0xA9, 0x42,       # LDA #$42
    0x8D, 0xB3, 0x18, # STA $18B3 (WRAM mirror)
    0xA9, 0x17,       # LDA #$17
    0x8D, 0xB5, 0x18, # STA $18B5 (WRAM mirror)
    0x80, 0xFE,       # BRA -2
])
rom[:len(program)] = program

header = 0x7FC0
title = b"SUGORO CI MESEN PROBE"
rom[header:header + 21] = title[:21].ljust(21, b" ")
rom[header + 0x15] = 0x20  # LoROM
rom[header + 0x16] = 0x00  # ROM only
rom[header + 0x17] = 0x05  # 32 KiB ROM size code
rom[header + 0x18] = 0x00  # no SRAM
rom[header + 0x19] = 0x01  # NTSC
rom[header + 0x1A] = 0x00  # old licensee
rom[header + 0x1B] = 0x00  # version

# Valid complement/checksum pair. This is a test cartridge, not a game ROM.
rom[header + 0x1C:header + 0x20] = bytes([0xFF, 0xFF, 0x00, 0x00])

# Point native interrupt vectors to the safe loop at $8000.
for offset in range(0x7FE0, 0x8000, 2):
    rom[offset:offset + 2] = bytes([0x00, 0x80])

out.write_bytes(rom)
print(f"Created {out} ({len(rom)} bytes)")
