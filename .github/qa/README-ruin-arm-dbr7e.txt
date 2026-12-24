Ruin Arm — DBR7E candidate runtime probe

Candidate: Ruin_Arm_BG3_CJK_Map_Overlay_palette_buffer_DBR7E_test_not_emulator_verified.sfc
Size: 4,194,304 bytes
CRC32: 2A974DB1
SHA-256: 4d2aa5c56882e08528ee8a85be9a4dc1ecdae517fc13e74bebdc3e76629c1f93

This package contains a read-only Snes9x Stable-Retro scenario. It captures the world map immediately after open, at 30/300/600 frames, after A selection, and after B return. Each checkpoint stores a screenshot and Snes9x VRA snapshot; the scenario also captures WRAM $7E:0100 and $7E:D02A and the full 512-byte CGRAM shadow buffer at the probe checkpoints.

No WRAM writes are used. No SRAM, persistent saves, original ROM, candidate ROM, checksum or BPS patch is modified or created.

Status: prepared, NOT run. The DBR7E ROM must first be present in the Google Drive folder configured for the existing GitHub Actions workflow. The current workflow is still bound to the older candidate SHA-256; this PR adds a separate Google Drive-based runtime job that accepts this candidate by exact filename and SHA-256. Do not interpret this package as emulator verification or release acceptance.
