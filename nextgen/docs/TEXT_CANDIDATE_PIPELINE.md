# Text candidate scanning through the pipeline

The optional third pipeline stage, locate_text, can now execute the read-only
candidate scanner when a game project supplies an evidence-backed table and
message grammar in game.toml.

## Example configuration

    [text_scan]
    terminator_hex = "00"
    min_glyphs = 4
    min_run = 2
    max_message_bytes = 600
    min_kana_ratio = 0.25
    anchor_mode = "terminator"
    include_rom_start = false
    ranges = [[0x100000, 0x180000]]
    candidate_starts = [0x100120]
    command_args = { "0x05" = 1 }
    prefix_args = { "0x01" = 1, "0x02" = 1 }
    valid_glyph_codes = ["0101", "0102"]

The stage reads the exact identified working copy and the project's configured
encoding.table. It writes analysis/text_candidates.json, which records the source
ROM SHA-256, file offsets, raw bytes, decoded candidates, contiguous runs and
rejection reasons.

A successful scan always returns status waiting, never done. Every result remains
candidate_only until a human or game-specific QA process confirms the exact ROM
reads with Mesen/Snes9x breakpoints or trace evidence. The scan does not create
text_regions, change game.toml, or write any ROM bytes. Only after confirmation
should verified ranges be added to text_regions and the regular extraction stage
be run.

Ranges and candidate starts are file offsets in the headerless working ROM.
Unknown bytes are rejected; command argument lengths and prefix widths must come
from evidence for the exact game and revision. Without [text_scan], locate_text
continues to report not_implemented rather than guessing.
