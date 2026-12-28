#!/usr/bin/env python3
"""Build a deterministic 2 MiB LoROM fixture for the MesenCE Lua trace probe.

No commercial game data is included. The program writes the same WRAM fields
watched by the Sugoro trace and executes its four absolute S-CPU watchpoints.
"""
from pathlib import Path

out = Path("artifacts/mesence-runtime/synthetic-sugoro-mesence-probe.sfc")
out.parent.mkdir(parents=True, exist_ok=True)
rom = bytearray([0xFF]) * 0x200000

program = bytes([
    0x78, 0x18, 0xFB,       # SEI; CLC; XCE
    0xC2, 0x30,             # REP #$30
    0xA2, 0xFF, 0x1F, 0x9A, # LDX #$1FFF; TXS
    0xE2, 0x20,             # SEP #$20
    0xA9, 0x00, 0x8D, 0xB3, 0x18, # message ID low = 00
    0xA9, 0x70, 0x8D, 0xB4, 0x18, # message ID high = 70 => $7000
    0xA9, 0x02, 0x8D, 0xB5, 0x18, # style = 02
    0xA9, 0x01, 0x8D, 0xB7, 0x18, # cell = 01
    0xA9, 0x42, 0x8D, 0xC3, 0x18, # special glyph selector
    0xA9, 0x17, 0x8D, 0xC5, 0x18, # normal glyph selector
    0x5C, 0x73, 0x80, 0x08,       # JML $08:8073
])
rom[:len(program)] = program

def lorom_offset(address: int) -> int:
    bank = (address >> 16) & 0x7F
    word = address & 0xFFFF
    if word < 0x8000:
        raise ValueError("Address is not in a LoROM ROM window: 0x%06X" % address)
    return (bank << 15) | (word & 0x7FFF)

stubs = {
    0x088073: bytes([0xEA, 0x5C, 0x81, 0x82, 0x08]), # NOP; JML $08:8281
    0x088281: bytes([0xEA, 0x5C, 0xEA, 0x83, 0x08]), # NOP; JML $08:83EA
    0x0883EA: bytes([0xEA, 0x5C, 0xE9, 0x89, 0x00]), # NOP; JML $00:89E9
    0x0089E9: bytes([0xEA, 0x80, 0xFE]),             # NOP; BRA -2
}
for address, code in stubs.items():
    offset = lorom_offset(address)
    rom[offset:offset + len(code)] = code

header = 0x7FC0
title = b"SUGORO CI MESEN PROBE"
rom[header:header + 21] = title[:21].ljust(21, b" ")
rom[header + 0x15] = 0x20
rom[header + 0x16] = 0x00
rom[header + 0x17] = 0x0B  # 2 MiB ROM
rom[header + 0x18] = 0x00
rom[header + 0x19] = 0x01
rom[header + 0x1A] = 0x00
rom[header + 0x1B] = 0x00
rom[header + 0x1C:header + 0x20] = bytes([0xFF, 0xFF, 0x00, 0x00])
for offset in range(0x7FE0, 0x8000, 2):
    rom[offset:offset + 2] = bytes([0x00, 0x80])

out.write_bytes(rom)
print("Created %s (%d bytes)" % (out, len(rom)))
for address in stubs:
    print("Stub 0x%06X -> file offset 0x%06X" % (address, lorom_offset(address)))
