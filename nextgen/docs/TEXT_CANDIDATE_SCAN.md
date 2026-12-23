# Evidence-aware text candidate scanning

Example:

    from sfcloc.text.candidate_scan import scan_message_candidates
    from sfcloc.text.table import Table

    table = Table.load("games/my-game/encoding/ja.tbl")
    rom = open("work/original-headerless.sfc", "rb").read()

    report = scan_message_candidates(
        rom,
        table,
        terminator=b"\x00",
        command_args={0x05: 1},
        prefix_args={0x01: 1, 0x02: 1},
        min_glyphs=4,
        min_run=2,
        anchor_mode="terminator",
        start_ranges=[(0x100000, 0x180000)],
    )

The JSON-compatible report includes the source ROM SHA-256, file offsets, raw
candidate bytes, decoded text, grammar statistics, contiguous runs, and rejection
summary. It does not infer LoROM/HiROM CPU addresses.

## Evidence rules

- Default scanning considers file offset zero (when enabled), explicit candidate
  starts, and offsets immediately after the configured terminator.
- The any anchor mode is exploratory and expected to produce more false positives.
- Unknown bytes invalidate a candidate. Prefix-coded glyphs need a complete table
  entry; command arguments are skipped only when exact lengths are supplied.
- Optional verified-glyph and glyph-validator checks can add game-specific evidence.
- Every hit is labelled candidate_only. Do not promote it to a text region until a
  Mesen/Snes9x read breakpoint or trace confirms that the game reads the range.
- The module accepts immutable ROM bytes and has no ROM-writing or patching path.

Synthetic tests cover terminator anchoring, contiguous runs, explicit pointer-target
anchors, unknown-byte rejection, command arguments containing a terminator value,
prefix-coded glyphs, verified-glyph and kana gates, unterminated input, and invalid
configurations. Fixtures contain no commercial game data.
