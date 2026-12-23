# Ruin Arm World Map Runtime QA

This workflow is a separate, SHA-bound Snes9x runtime test for the combined name-entry + world-map candidate. It is intentionally separate from the opening-dialogue workflow.

## Workflow

- \`.github/workflows/ruin-arm-worldmap-runtime-qa.yml\`
- Manual trigger: Actions → Private Ruin Arm World Map Snes9x QA → Run workflow.
- Default candidate SHA-256: \`8e09cd827a19c7b8dccdbd41adeda3b8ef3213acf26c98a40e1fefa0694e3c92\`
- Default pristine Japanese ROM SHA-256: \`5539832423c97a2a1be2d3e47403ca73a1d34c477d2b169508ce92a239eaf364\`

## Required Actions secrets

Before dispatch, place the exact combined candidate ROM in Dropbox and create fresh, 900-second, single-use download links for both:
- \`DROPBOX_RUIN_ARM_WORLD_MAP_BASE_URL\`: pristine Japanese ROM.
- \`DROPBOX_RUIN_ARM_WORLD_MAP_CANDIDATE_URL\`: combined name-entry + world-map candidate.

Save each link as an Actions secret in \`sierbttoto/sfc-localization-harness-ci\`. These are bearer URLs: do not commit them, paste them into chat, or print them in logs. Each URL is consumed by its first HTTP request and must be regenerated before every new attempt.

Also required:
- \`PRIVATE_REPO_WRITE_TOKEN\` (or the already-used \`PRIVATE_REPO_READ_TOKEN\` if it has Contents: write access).

## What the workflow verifies

1. Combined candidate, base ROM, world-map build report and scenario SHA bindings.
2. The world-map build's Staff Roll/dictionary preservation attestations and zero unapproved writes.
3. Exact base/candidate ROM sizes and SHA-256 values.
4. BPS test round-trip byte identity. The temporary BPS is not a release patch.
5. Snes9x replay of the world-map scenario on the exact combined candidate.
6. PNG screenshots and savestate VRA blocks at every named checkpoint; each VRA block must match live VIDEO_RAM.

## Evidence and limits

Sanitized screenshots, VRA dumps, JSON manifests and the scenario are pushed only to a run-specific branch in the private Harness:
\`qa/ruin-arm-worldmap-<run_id>\`.

ROM files, BPS files and savestates are never committed. The workflow does not OCR or semantically assert the 13 Chinese labels or the Yes/No prompt; a human visual review of the private screenshots is still required. A successful run is a world-map runtime capture milestone, not full-game release approval.

## Mesen2-Diz disassembly evidence

The isolated Mesen2-Diz settings explicitly select
`Debug.Debugger.UnidentifiedBlockDisplay = 2` and
`Debug.Debugger.VerifiedDataDisplay = 2`. In this release, enum value 2 means
`Disassemble`; the default hides unidentified code/data blocks and can return
only adjacent boundary rows even when the IPC request itself succeeds.

The read-only probe therefore distinguishes IPC transport success from actual
disassembly evidence. A handler is marked verified only when the returned
`getDisassembly` rows contain the exact requested SNES CPU bus address and a
non-empty decoded instruction with opcode bytes. A successful IPC response
without that exact instruction is recorded as unverified, not treated as a
successful handler disassembly. Synthetic tests cover exact matches, mismatched
addresses, empty rows, and failed IPC responses.
