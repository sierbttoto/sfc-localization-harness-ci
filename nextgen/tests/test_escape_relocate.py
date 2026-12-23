from sfcloc.rom import Mapper
from sfcloc.text import Slot
from sfcloc.text.relocate import build_escape_rom


def _rom():
    return bytes([0xFF]) * 0x10000


def _stub_builder(mapper):
    # Synthetic test encoding only; real opcode/address bytes belong to a game adapter.
    def build(_slot, destination_pc):
        address = mapper.pc_to_snes(destination_pc)
        return b"\xEA" + address.to_bytes(3, "little") + b"\xFD"
    return build


def test_escape_relocator_moves_long_text_without_pointer_refs_and_preserves_other_bytes():
    rom = bytearray(_rom())
    rom[0x0200:0x0208] = b"\x10\x20\x30\x40\x50\x60\x70\x80"
    original = bytes(rom)
    mapper = Mapper("lorom", len(rom))
    slots = [
        Slot("long", 0x1000, 5, []),
        Slot("short", 0x1020, 4, []),
    ]
    payloads = {
        "long": b"translated dialogue longer than its original slot\x00",
        "short": b"\x41\x42\x00",
    }

    result = build_escape_rom(
        original,
        mapper,
        slots,
        payloads,
        [(0x7FF0, 0x8100)],  # first bytes cross a bank; allocator advances to 0x8000
        _stub_builder(mapper),
    )

    assert result.errors == []
    assert result.relocated == ["long"]
    assert result.placements["long"] == 0x8000
    assert result.placements["short"] == 0x1020
    assert result.rom[0x8000:0x8000 + len(payloads["long"])] == payloads["long"]
    stub = result.rom[0x1000:0x1005]
    assert stub[0] == 0xEA and stub[4] == 0xFD
    assert int.from_bytes(stub[1:4], "little") == mapper.pc_to_snes(0x8000)
    assert result.rom[0x1020:0x1024] == b"\x41\x42\x00\x00"
    assert result.rom[0x0200:0x0208] == original[0x0200:0x0208]  # pointer-table-like bytes untouched


def test_escape_relocator_is_transactional_when_stub_is_too_large():
    original = _rom()
    mapper = Mapper("lorom", len(original))
    slots = [Slot("short", 0x1000, 4, []), Slot("long", 0x1020, 5, [])]
    result = build_escape_rom(
        original,
        mapper,
        slots,
        {"short": b"\x11\x00", "long": b"\x22" * 10},
        [(0x4000, 0x4100)],
        lambda _slot, _dest: b"\xAA" * 6,
    )
    assert result.errors and "escape-stub-too-large" in result.errors[0]
    assert bytes(result.rom) == original
    assert result.changed == []
    assert result.placements == {}


def test_escape_relocator_rejects_dirty_or_overlapping_free_ranges():
    original = bytearray(_rom())
    original[0x4001] = 0x00
    mapper = Mapper("lorom", len(original))
    dirty = build_escape_rom(
        bytes(original), mapper, [Slot("m", 0x1000, 5, [])],
        {"m": b"\x01" * 12}, [(0x4000, 0x4010)],
        lambda _slot, _dest: b"\xFE",
    )
    assert "free-space-not-blank" in dirty.errors[0]
    assert bytes(dirty.rom) == bytes(original)

    overlap = build_escape_rom(
        _rom(), mapper, [Slot("m", 0x1000, 5, [])],
        {"m": b"\x01" * 12}, [(0x1000, 0x1100)],
        lambda _slot, _dest: b"\xFE",
    )
    assert "free-space-overlaps-source-slot" in overlap.errors[0]
    assert bytes(overlap.rom) == _rom()


def test_escape_relocator_rejects_free_space_that_cannot_fit_within_one_bank():
    original = _rom()
    mapper = Mapper("lorom", len(original))
    result = build_escape_rom(
        original, mapper, [Slot("m", 0x1000, 5, [])],
        {"m": b"\x01\x02\x03\x04\x05\x06"}, [(0x7FFF, 0x8001)],
        lambda _slot, _dest: b"\xFE",
    )
    assert "no-bank-safe-free-space" in result.errors[0]
    assert bytes(result.rom) == original


def test_escape_relocator_rejects_unknown_ids_duplicate_ids_and_missing_stub_builder():
    original = _rom()
    mapper = Mapper("lorom", len(original))
    slot = Slot("m", 0x1000, 5, [])
    unknown = build_escape_rom(
        original, mapper, [slot], {"other": b"x"}, [(0x4000, 0x4100)],
        lambda _slot, _dest: b"\xFE",
    )
    assert "unknown-slot-id" in unknown.errors[0]

    duplicate = build_escape_rom(
        original, mapper, [slot, Slot("m", 0x2000, 5, [])], {"m": b"x"},
        [(0x4000, 0x4100)], lambda _slot, _dest: b"\xFE",
    )
    assert "duplicate-slot-id" in duplicate.errors[0]

    no_builder = build_escape_rom(
        original, mapper, [slot], {"m": b"\x01" * 10}, [(0x4000, 0x4100)], None
    )
    assert "escape-stub-builder-missing" in no_builder.errors[0]
