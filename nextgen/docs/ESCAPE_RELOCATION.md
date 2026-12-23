# Inline-escape text relocation

The text relocator already supports moving long strings by rewriting discovered
pointer references. Some game interpreters instead support an inline escape command:
the original message slot can hold a short jump stub while the expanded text is
stored in a verified free area. This is useful when no reliable pointer table exists.

NextGen now provides build_escape_rom as a generic safe primitive. It does not
know any game's jump opcode or address encoding. Each game adapter must provide
stub_builder(slot, destination_pc) and return the exact bytes proven for that game.

## Example adapter pattern

    from sfcloc.rom import Mapper
    from sfcloc.text import Slot
    from sfcloc.text.relocate import build_escape_rom

    mapper = Mapper("lorom", len(original_rom))

    def make_game_stub(slot, destination_pc):
        # Convert the file offset and encode the game's documented command.
        # This body must be derived from verified interpreter evidence.
        snes_address = mapper.pc_to_snes(destination_pc)
        return encode_verified_game_escape(slot, snes_address)

    result = build_escape_rom(
        original_rom,
        mapper,
        [Slot("dialogue_001", source_pc, 5, [])],
        {"dialogue_001": encoded_translation},
        verified_free_ranges,
        make_game_stub,
    )
    if result.errors:
        raise RuntimeError(result.errors)

## Enforced safety rules

- The callback must supply a non-empty bytes-like stub that fits the original slot.
- Free ranges must be in bounds, uniform-fill, and disjoint from all source slots.
- The destination payload must fit wholly inside one mapped SNES bank.
- Source slots may not overlap; unknown and duplicate IDs are rejected.
- All entries are planned before any output mutation. Any failure returns the original
  bytes unchanged with an error and no changed ranges.
- The existing pointer table is never written by this operation.
- Short payloads are written in place and padded to the original slot capacity.

This helper does not prove that the game recognizes an escape command. Before using
it, independently verify the opcode, parameter lengths, target address convention,
bank mapping, and return/termination behavior in the game's interpreter. Then test
the exact command with a Mesen/Snes9x read breakpoint and in-game scene replay.
