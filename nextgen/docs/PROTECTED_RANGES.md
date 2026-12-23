# Protected ROM ranges and Staff Roll preservation

NextGen can require selected ROM ranges to remain byte-identical between the
headerless original working copy and the translated candidate. Use this for Staff
Roll credits, copyright notices, licensed material, or other content that must not
be changed.

Offsets are file offsets in the headerless ROM, and the end offset is exclusive.

## game.toml

    [[protected_ranges]]
    name = "staff-roll-japanese"
    role = "staff_roll"
    start = 0x18D3E2
    end = 0x18D7D2
    verified = true

    [release]
    require_staff_roll_protection = true

The range must be established from the exact base ROM and supporting evidence
before setting verified = true. Do not copy an address from another game or
ROM revision. If release policy requires Staff Roll protection, at least one
verified record with role = "staff_roll" must exist.

## QA behavior

- Every declared protected range must have verified = true.
- Start/end must be valid, in-bounds, end-exclusive offsets.
- The candidate bytes must be exactly identical to the original bytes.
- A changed byte, invalid range, or missing required Staff Roll range is an error.
- Any error blocks the QA stage and therefore blocks BPS packaging.
- The check does not discover protected regions automatically. Evidence and range
  selection remain game-specific and must be reviewed.

Protected ranges are checked in addition to write allowlists, pointer checks,
text readback, and checksum validation. Keep the original ROM read-only.
