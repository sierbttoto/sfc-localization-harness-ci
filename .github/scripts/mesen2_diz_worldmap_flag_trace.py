#!/usr/bin/env python3
"""Replay the approved natural Ruin Arm route in Mesen2-Diz and trace map-flag/DMA writes.

The probe may send temporary controller input overrides, but it never writes ROM,
WRAM, CPU registers, SRAM, cheats, or save states. Every input override is cleared.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import socket
import time
from pathlib import Path
from typing import Any

APPROVED_CANDIDATE = "8e09cd827a19c7b8dccdbd41adeda3b8ef3213acf26c98a40e1fefa0694e3c92"
DBR7E_CANDIDATE = "4d2aa5c56882e08528ee8a85be9a4dc1ecdae517fc13e74bebdc3e76629c1f93"
APPROVED_BASE = "5539832423c97a2a1be2d3e47403ca73a1d34c477d2b169508ce92a239eaf364"
APPROVED_CANDIDATES = {APPROVED_CANDIDATE, DBR7E_CANDIDATE, APPROVED_BASE}

ALLOWED_COMMANDS = {
    "getIpcInfo", "getStatus", "getRomInfo", "pause", "resume", "isPaused",
    "waitForEvent", "powerCycle", "step", "setControllerInput", "clearControllerInput",
    "watchCpuMemory", "pollMemoryEvents", "clearCpuMemoryWatches", "setMemoryWatchRingSize",
    "readMemory", "getCpuState", "getPpuState", "getTimingInfo",
    "getBgState", "getDmaState", "getTilemap", "getVram", "getOam", "getBreakpoints",
}

BUTTON_KEYS = {
    "A": "a", "B": "b", "X": "x", "Y": "y",
    "L": "l", "R": "r", "UP": "up", "DOWN": "down",
    "LEFT": "left", "RIGHT": "right", "SELECT": "select", "START": "start",
}
ALLOWED_WRAM_ADDRESSES = {
    "$7E0380", "$7E8000", "$7E800C", "$7E008A", "$7E03E8",
    "$7E1CB1", "$7E1CB2", "$7E1CB3", "$7E1CB4", "$7F1E00",
    "$7F2BB0", "$7F35A8",
}
FLAG_START = 0x1CB1
FLAG_END = 0x1CB4

# Read-only CPU bus watches: map flags plus DMA launch/channel and complete VRAM-port registers.
# Watch VMAIN/VMADD and VMDATAL/VMDATAH so both DMA and direct CPU VRAM writes are visible.
# The low-16-bit register window also recognizes SNES bank mirrors in emitted events.
FLAG_WATCH_RANGES = [{
    "start": "$7E1CB0",
    "end": "$7E1CB5",
    "ops": ["write"],
    "sampleRate": 1,
}]
# The ROM's DMA descriptor enqueue helper writes zero-terminated 8-byte
# descriptors into the bank-$80 WRAM mirror at $80:0120 (bank $7E mirror).
# Watch both CPU-visible aliases so we can prove whether the 28-row DBR7E
# table reached the queue before the DMA consumer runs.
DMA_QUEUE_BUFFER_WATCH_RANGES = [
    {"start": "$7E0120", "end": "$7E021F", "ops": ["write"], "sampleRate": 1},
    {"start": "$800120", "end": "$80021F", "ops": ["write"], "sampleRate": 1},
]
DMA_QUEUE_BUFFER_READ_WATCH_RANGES = [
    {"start": "$7E0120", "end": "$7E021F", "ops": ["read"], "sampleRate": 1},
    {"start": "$800120", "end": "$80021F", "ops": ["read"], "sampleRate": 1},
]
# The four descriptor lists around $80:C4E0 contain the original $C501 and
# alternate $C50B records. Read watches prove which table bytes are fetched.
MAP_RESOURCE_DATA_READ_WATCH_RANGES = [
    {"start": "$00C4E0", "end": "$00C520", "ops": ["read"], "sampleRate": 1},
]
# Track accesses to both the proposed appended payload and original resource tail.
# Full 24-bit bank-$7F matching avoids accidental low-16-bit aliases.
RESOURCE_APPEND_ACCESS_WATCH_RANGES = [
    {"start": "$7F35A8", "end": "$7F4647", "ops": ["read", "write", "dmaread", "dmawrite"], "sampleRate": 1},
]
RESOURCE_TAIL_ACCESS_WATCH_RANGES = [
    {"start": "$7F2BB0", "end": "$7F35A7", "ops": ["read", "write", "dmaread", "dmawrite"], "sampleRate": 1},
]
# Capture instruction fetches from both the original BG1 resource-loader path,
# the DMA queue enqueuer, and the experimental DBR7E loader/wrapper.
# 16-bit offsets deliberately match across LoROM bank mirrors; event addresses
# retain the actual CPU bank for the final PC histogram.
MAP_RESOURCE_EXEC_WATCH_RANGES = [
    {"start": "$00C4E0", "end": "$00C643", "ops": ["exec", "execoperand"], "sampleRate": 1},
    {"start": "$00C860", "end": "$00C87F", "ops": ["exec", "execoperand"], "sampleRate": 1},
    {"start": "$00EB00", "end": "$00EB26", "ops": ["exec", "execoperand"], "sampleRate": 1},
    {"start": "$008F01", "end": "$00900D", "ops": ["exec", "execoperand"], "sampleRate": 1},
]
PPU_LAYOUT_REGISTER_WINDOWS = (
    (0x2101, 0x2101),  # OBSEL: OBJ character base and sprite sizes
    (0x2107, 0x210C),  # BG1-4 tilemap base/size and BG1-4 character bases
    (0x212C, 0x212D),  # TM/TS: main/sub screen layer enables
    (0x2130, 0x2131),  # CGWSEL/CGADSUB: color math composition
)
PPU_LAYOUT_REGISTER_WATCH_RANGES = [
    {"start": "$002101", "end": "$002101", "ops": ["write"], "sampleRate": 1},
    {"start": "$002107", "end": "$00210C", "ops": ["write"], "sampleRate": 1},
    {"start": "$00212C", "end": "$00212D", "ops": ["write"], "sampleRate": 1},
    {"start": "$002130", "end": "$002131", "ops": ["write"], "sampleRate": 1},
]
DMA_REGISTER_WINDOWS = (
    (0x420B, 0x420B),  # MDMAEN: DMA channel launch mask
    (0x4300, 0x437A),  # DMAP/BBAD/A1T/A1B/DAS/DASB/A2A/NTRL per channel
    (0x2115, 0x2119),  # VMAIN, VMADD, VMDATAL and VMDATAH: VRAM ports
)
DMA_REGISTER_WATCH_RANGES = [
    {"start": "$00420B", "end": "$00420B", "ops": ["write"], "sampleRate": 1},
    {"start": "$004300", "end": "$00437A", "ops": ["write"], "sampleRate": 1},
    {"start": "$002115", "end": "$002119", "ops": ["write"], "sampleRate": 1},
]
# CPU writes to VRAM data ports are covered by DMA_REGISTER_WATCH_RANGES.
# This additional watch captures the actual bus writes produced by DMA engines.
DMA_VRAM_DATA_WATCH_RANGES = [
    {"start": "$002118", "end": "$002119", "ops": ["dmawrite"], "sampleRate": 1},
]
ALL_WATCH_RANGES = (
    FLAG_WATCH_RANGES + DMA_QUEUE_BUFFER_WATCH_RANGES + DMA_QUEUE_BUFFER_READ_WATCH_RANGES
    + MAP_RESOURCE_DATA_READ_WATCH_RANGES + MAP_RESOURCE_EXEC_WATCH_RANGES
    + RESOURCE_APPEND_ACCESS_WATCH_RANGES + RESOURCE_TAIL_ACCESS_WATCH_RANGES
    + DMA_REGISTER_WATCH_RANGES + DMA_VRAM_DATA_WATCH_RANGES
    + PPU_LAYOUT_REGISTER_WATCH_RANGES
)
MEMORY_WATCH_RING_SIZE = 1 << 20
MEMORY_WATCH_POLL_BATCH_SIZE = 4096

# SNES hardware background depth by BGMODE. Mesen2-Diz v2.1.1g's
# getBgState/getTilemap helper table misreports Mode 1 as BG1=4bpp,
# BG2=2bpp, BG3=disabled. Hardware Mode 1 is BG1=4bpp, BG2=4bpp,
# BG3=2bpp; preserve the raw IPC fields and add this normalized view.
SNES_BG_BPP_BY_MODE = (
    (2, 2, 2, 2),  # Mode 0
    (4, 4, 2, 0),  # Mode 1
    (4, 4, 0, 0),  # Mode 2
    (8, 4, 0, 0),  # Mode 3
    (8, 2, 0, 0),  # Mode 4
    (4, 2, 0, 0),  # Mode 5
    (4, 0, 0, 0),  # Mode 6
    (8, 0, 0, 0),  # Mode 7 (EXTBG not represented here)
)


def normalize_snes_bg_state(bg_state: dict[str, Any]) -> dict[str, Any]:
    """Add hardware-correct BG depths and TM/TS enable masks without altering raw IPC data."""
    mode = int(bg_state.get("bgMode", 0) or 0) & 0x07
    main_mask = int(bg_state.get("mainScreenLayers", 0) or 0)
    sub_mask = int(bg_state.get("subScreenLayers", 0) or 0)
    depths = SNES_BG_BPP_BY_MODE[mode]
    normalized_layers: list[dict[str, Any]] = []
    mismatches: list[dict[str, Any]] = []

    for raw_layer in bg_state.get("layers", []) or []:
        layer_id = int(raw_layer.get("layer", 0) or 0)
        if not 1 <= layer_id <= 4:
            continue
        bit = 1 << (layer_id - 1)
        hardware_bpp = depths[layer_id - 1]
        main_enabled = bool(main_mask & bit)
        sub_enabled = bool(sub_mask & bit)
        raw_bpp = int(raw_layer.get("bpp", 0) or 0)
        raw_enabled = bool(raw_layer.get("enabled", False))
        raw_main = bool(raw_layer.get("mainScreen", False))
        raw_sub = bool(raw_layer.get("subScreen", False))
        normalized_layers.append({
            "layer": layer_id,
            "hardware_bpp": hardware_bpp,
            "char_base_address": raw_layer.get("charBaseAddress"),
            "map_base_address": raw_layer.get("mapBaseAddress"),
            "map_size": raw_layer.get("mapSize"),
            "tile_size": raw_layer.get("tileSize"),
            "main_screen_enabled_from_tm_mask": main_enabled,
            "sub_screen_enabled_from_ts_mask": sub_enabled,
            "raw_ipc_bpp": raw_bpp,
            "raw_ipc_enabled": raw_enabled,
            "raw_ipc_main_screen": raw_main,
            "raw_ipc_sub_screen": raw_sub,
        })
        if raw_bpp != hardware_bpp or raw_enabled != (hardware_bpp > 0) or raw_main != main_enabled or raw_sub != sub_enabled:
            mismatches.append({
                "layer": layer_id,
                "raw_ipc_bpp": raw_bpp,
                "hardware_bpp": hardware_bpp,
                "raw_ipc_enabled": raw_enabled,
                "hardware_layer_exists": hardware_bpp > 0,
                "raw_ipc_main_screen": raw_main,
                "tm_mask_main_screen": main_enabled,
                "raw_ipc_sub_screen": raw_sub,
                "ts_mask_sub_screen": sub_enabled,
            })

    return {
        "bg_mode": mode,
        "main_screen_layers_mask": main_mask,
        "sub_screen_layers_mask": sub_mask,
        "hardware_bpp_by_layer": list(depths),
        "layers": normalized_layers,
        "raw_ipc_metadata_mismatches": mismatches,
        "note": "Hardware BPP comes from the SNES BGMODE table; screen membership comes from the TM/TS bit masks. Raw Mesen2-Diz layer fields are preserved separately.",
    }


def validate_memory_watch_ring_size(response: dict[str, Any], expected_size: int) -> dict[str, int]:
    """Validate the actual ring size returned by Mesen2-Diz setMemoryWatchRingSize."""
    data = response.get("data", {}) or {}
    try:
        actual_size = int(data.get("size", 0) or 0)
    except (TypeError, ValueError) as exc:
        raise RuntimeError(f"Mesen2-Diz returned an invalid memory-watch ring size: {data}") from exc
    if actual_size < int(expected_size):
        raise RuntimeError(
            "Mesen2-Diz memory-watch ring is smaller than requested: "
            f"requested={expected_size}, actual={actual_size}, response={data}"
        )
    return {"requested_size": int(expected_size), "actual_size": actual_size}

# Heuristic BG/static-map tile-index probe window from the overview atlas analyzer.
# This is not the translated 2bpp CJK font allocation.
OVERVIEW_MAP_ATLAS_PROBE_TILE_FIRST = 0x0EB
OVERVIEW_MAP_ATLAS_PROBE_TILE_END = 0x120  # exclusive
TRANSLATED_CJK_FONT_TILE_FIRST = 0x100
TRANSLATED_CJK_FONT_TILE_END = 0x17B  # exclusive


def select_oam_sprites_in_tile_range(
    sprites: list[dict[str, Any]], first_tile: int, end_tile_exclusive: int
) -> list[dict[str, Any]]:
    """Select OAM entries by numeric tile ID; this does not identify shared BG/font graphics."""
    selected: list[dict[str, Any]] = []
    for sprite in sprites or []:
        try:
            tile_value = str(sprite.get("tile", "0")).replace("$", "")
            if tile_value.lower().startswith("0x"):
                tile_value = tile_value[2:]
            sprite_tile = int(tile_value, 16)
        except (TypeError, ValueError):
            continue
        if first_tile <= sprite_tile < end_tile_exclusive:
            selected.append({**sprite, "tile_index": sprite_tile})
    return selected


def select_overview_map_atlas_probe_oam_sprites(
    sprites: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """Select OAM tile IDs in the heuristic overview-map atlas probe window."""
    return select_oam_sprites_in_tile_range(
        sprites, OVERVIEW_MAP_ATLAS_PROBE_TILE_FIRST, OVERVIEW_MAP_ATLAS_PROBE_TILE_END
    )


def select_translated_cjk_font_numeric_oam_matches(
    sprites: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """Select OAM entries with numeric IDs overlapping the CJK font allocation.

    OAM/OBJ character memory is a separate graphics address space from BG tiles
    and the ROM's 2bpp font resource. Numeric overlap alone is not a glyph match.
    """
    return select_oam_sprites_in_tile_range(
        sprites, TRANSLATED_CJK_FONT_TILE_FIRST, TRANSLATED_CJK_FONT_TILE_END
    )


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        while chunk := stream.read(1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest()


def parse_number(value: Any) -> int:
    if isinstance(value, int):
        return value
    text = str(value).strip().replace("$", "")
    if ":" in text:
        bank, offset = text.rsplit(":", 1)
        bank = bank.removeprefix("0x").removeprefix("0X")
        offset = offset.removeprefix("0x").removeprefix("0X")
        return (int(bank, 16) << 16) | int(offset, 16)
    if text.lower().startswith("0x"):
        text = text[2:]
    return int(text, 16)


def select_dma_queue_buffer_write_events(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Keep writes to the WRAM aliases used by the ROM DMA descriptor queue."""
    selected: list[dict[str, Any]] = []
    for event in events or []:
        try:
            address = parse_number(event.get("address", 0))
        except (TypeError, ValueError):
            continue
        op_type = _normalize_op_type(event.get("opType"))
        bank = (address >> 16) & 0xFF if address > 0xFFFF else None
        offset = address & 0xFFFF
        if (
            op_type == "write"
            and 0x0120 <= offset <= 0x021F
            and bank in {None, 0x00, 0x7E, 0x80, 0x7F}
        ):
            selected.append(event)
    return selected


def select_dma_queue_buffer_read_events(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Keep CPU reads from either mirror of the 8-byte DMA descriptor queue."""
    selected: list[dict[str, Any]] = []
    for event in events or []:
        try:
            address = parse_number(event.get("address", 0))
        except (TypeError, ValueError):
            continue
        op_type = _normalize_op_type(event.get("opType"))
        bank = (address >> 16) & 0xFF if address > 0xFFFF else None
        offset = address & 0xFFFF
        if (
            op_type == "read"
            and 0x0120 <= offset <= 0x021F
            and bank in {None, 0x00, 0x7E, 0x80, 0x7F}
        ):
            selected.append(event)
    return selected


def select_map_resource_data_read_events(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Keep data reads from the original and alternate map descriptor table region."""
    selected: list[dict[str, Any]] = []
    for event in events or []:
        try:
            full_address = parse_number(event.get("address", 0))
            address = full_address & 0xFFFF
        except (TypeError, ValueError):
            continue
        bank = (full_address >> 16) & 0xFF if full_address > 0xFFFF else None
        if (
            bank not in {0x7E, 0x7F}
            and 0xC4E0 <= address <= 0xC520
            and _normalize_op_type(event.get("opType")) == "read"
        ):
            selected.append(event)
    return selected


def select_resource_interval_access_events(
    events: list[dict[str, Any]], start: int, end: int
) -> list[dict[str, Any]]:
    """Keep CPU and DMA accesses to an exact bank-$7F resource interval."""
    selected: list[dict[str, Any]] = []
    for event in events or []:
        try:
            address = parse_number(event.get("address", 0))
        except (TypeError, ValueError):
            continue
        op_type = _normalize_op_type(event.get("opType"))
        if (address >> 16) == 0x7F and start <= (address & 0xFFFF) <= end and op_type in {
            "read", "write", "dmaread", "dmawrite"
        }:
            selected.append(event)
    return selected


def select_dma_register_write_events(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Keep writes to DMA launch/channel and VRAM-address registers, preserving raw event fields."""
    selected: list[dict[str, Any]] = []
    for event in events or []:
        try:
            address = parse_number(event.get("address", 0)) & 0xFFFF
        except (TypeError, ValueError):
            continue
        if any(first <= address <= last for first, last in DMA_REGISTER_WINDOWS):
            selected.append(event)
    return selected


def _normalize_op_type(value: Any) -> str:
    return str(value or "").strip().lower().replace("_", "")


def select_map_resource_exec_events(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Keep instruction opcode/operand fetches inside the DBR7E loader and wrapper."""
    selected: list[dict[str, Any]] = []
    for event in events or []:
        try:
            address = parse_number(event.get("address", 0))
        except (TypeError, ValueError):
            continue
        offset = address & 0xFFFF
        op_type = _normalize_op_type(event.get("opType"))
        if op_type in {"execopcode", "execoperand"} and (
            0xC4E0 <= offset <= 0xC643
            or 0xC860 <= offset <= 0xC87F
            or 0xEB00 <= offset <= 0xEB26
            or 0x8F01 <= offset <= 0x900D
        ):
            selected.append(event)
    return selected


def summarize_map_resource_exec_events(events: list[dict[str, Any]]) -> dict[str, Any]:
    """Summarize exact executed loader/wrapper CPU addresses without inferring call semantics."""
    counts: dict[str, int] = {}
    for event in events or []:
        try:
            address = parse_number(event.get("address", 0))
        except (TypeError, ValueError):
            continue
        bank = (address >> 16) & 0xFF
        offset = address & 0xFFFF
        pc = "$%02X:%04X" % (bank, offset)
        counts[pc] = counts.get(pc, 0) + 1
    return {
        "event_count": len(events or []),
        "unique_pc_count": len(counts),
        "pc_counts": dict(sorted(counts.items())),
        "sample": (events or [])[:120],
    }


def select_vram_data_port_write_events(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Keep CPU and DMA writes to $2118/$2119, excluding reads and other DMA destinations."""
    selected: list[dict[str, Any]] = []
    for event in events or []:
        try:
            address = parse_number(event.get("address", 0)) & 0xFFFF
        except (TypeError, ValueError):
            continue
        op_type = _normalize_op_type(event.get("opType"))
        if address in {0x2118, 0x2119} and op_type in {"write", "dmawrite"}:
            selected.append(event)
    return selected


def remap_snes_vram_word_address(vmadd: int, vmain: int) -> int:
    """Apply SNES VMAIN VRAM word-address remapping.

    Mode 0 is linear. Modes 1, 2 and 3 rotate the low 8, 9 and 10
    word-address bits respectively, moving the 3-bit tile-row field to
    the least-significant end:
      mode 1: rrrrrrrr YYYccccc   -> rrrrrrrr cccccYYY
      mode 2: rrrrrrr YYYcccccc   -> rrrrrrr ccccccYYY
      mode 3: rrrrrr YYYccccccc   -> rrrrrr cccccccYYY
    The high address bits are preserved; only the low 8/9/10-bit window is
    permuted. This follows the SNES PPU VMAIN register definition.
    """
    word = int(vmadd) & 0x7FFF
    mode = (int(vmain) >> 2) & 0x03
    if mode == 0:
        return word
    if mode == 1:
        high_mask, row_mask, column_mask, row_shift = 0x7F00, 0x00E0, 0x001F, 5
    elif mode == 2:
        high_mask, row_mask, column_mask, row_shift = 0x7E00, 0x01C0, 0x003F, 6
    else:
        high_mask, row_mask, column_mask, row_shift = 0x7C00, 0x0380, 0x007F, 7
    return (
        (word & high_mask)
        | ((word & column_mask) << 3)
        | ((word & row_mask) >> row_shift)
    )


def reconstruct_channel0_dma_launches(events: list[dict[str, Any]]) -> dict[str, Any]:
    """Reconstruct channel-0 DMA source, B-bus destination, length and VRAM start at each $420B launch."""
    registers: dict[int, int] = {}
    vmain: int | None = None
    vmadd_low: int | None = None
    vmadd_high: int | None = None
    launches: list[dict[str, Any]] = []

    for event in events or []:
        try:
            address = parse_number(event.get("address", 0)) & 0xFFFF
            value = parse_number(event.get("value", 0))
            width = max(1, min(int(event.get("accessWidth", 1) or 1), 2))
        except (TypeError, ValueError):
            continue

        for byte_index in range(width):
            register = address + byte_index
            byte_value = (value >> (8 * byte_index)) & 0xFF
            if register == 0x2115:
                vmain = byte_value
            elif register == 0x2116:
                vmadd_low = byte_value
            elif register == 0x2117:
                vmadd_high = byte_value
            elif 0x4300 <= register <= 0x4307:
                registers[register] = byte_value
            elif register == 0x420B and (byte_value & 0x01):
                dmap = registers.get(0x4300)
                bbad = registers.get(0x4301)
                a1t_low = registers.get(0x4302)
                a1t_high = registers.get(0x4303)
                a1b = registers.get(0x4304)
                das_low = registers.get(0x4305)
                das_high = registers.get(0x4306)
                a1t = None if a1t_low is None or a1t_high is None else a1t_low | (a1t_high << 8)
                source = None if a1t is None or a1b is None else (a1b << 16) | a1t
                das = None if das_low is None or das_high is None else das_low | (das_high << 8)
                length = None if das is None else (das if das else 0x10000)
                vmadd = None if vmadd_low is None or vmadd_high is None else vmadd_low | (vmadd_high << 8)
                remapped_vmadd = (
                    None if vmadd is None or vmain is None
                    else remap_snes_vram_word_address(vmadd, vmain)
                )
                bbus_port = None if bbad is None else 0x2100 + bbad
                launches.append({
                    "masterClock": event.get("masterClock"),
                    "frame": event.get("frame_after_step_chunk"),
                    "scene": event.get("scene"),
                    "scenario_step_index": event.get("scenario_step_index"),
                    "launch_mask": byte_value,
                    "channel": 0,
                    "dmap": dmap,
                    "bbad": bbad,
                    "bbus_port": None if bbus_port is None else f"${ bbus_port:04X }".replace(" ", ""),
                    "a1t": a1t,
                    "a1b": a1b,
                    "source_address": None if source is None else f"${ source:06X }".replace(" ", ""),
                    "source_bank": a1b,
                    "das_register": das,
                    "length_bytes": length,
                    "vmain": vmain,
                    "vmadd_word": vmadd,
                    "remapped_vmadd_word": remapped_vmadd,
                    "vram_start_byte": None if remapped_vmadd is None else f"0x{ (remapped_vmadd * 2):04X }".replace(" ", ""),
                    "destination_kind": (
                        "VRAM data port" if bbad in {0x18, 0x19}
                        else "non-VRAM or other B-bus destination"
                    ) if bbad is not None else "unknown",
                })

    source_bank_counts: dict[str, int] = {}
    destination_port_counts: dict[str, int] = {}
    for item in launches:
        if item.get("source_bank") is not None:
            bank = f"${ int(item['source_bank']):02X }".replace(" ", "")
            source_bank_counts[bank] = source_bank_counts.get(bank, 0) + 1
        if item.get("bbus_port") is not None:
            port = str(item["bbus_port"])
            destination_port_counts[port] = destination_port_counts.get(port, 0) + 1
    graphics = [
        item for item in launches
        if item.get("bbad") in {0x18, 0x19} and item.get("source_address") is not None
    ]
    return {
        "status": "reconstructed_from_live_register_writes",
        "channel0_launch_count": len(launches),
        "channel0_vram_data_launch_count": len(graphics),
        "source_bank_counts": dict(sorted(source_bank_counts.items())),
        "destination_port_counts": dict(sorted(destination_port_counts.items())),
        "launches": launches,
        "vram_data_launches": graphics,
    }


def reconstruct_vram_data_write_analysis(
    events: list[dict[str, Any]],
    initial_registers: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Reconstruct actual VRAM byte destinations from VMAIN/VMADD and $2118/$2119 writes.

    This follows SNES VMAIN auto-increment semantics. Writes with unknown initial
    register state or unsupported VMAIN address-remapping bits are retained as
    unlocated events instead of being guessed.
    """
    initial = initial_registers or {}
    try:
        vmain: int | None = int(initial["vmain"]) & 0xFF
        vmadd_low: int | None = int(initial["vmadd_low"]) & 0xFF
        vmadd_high: int | None = int(initial["vmadd_high"]) & 0x7F
        vmadd = (vmadd_high << 8) | vmadd_low
    except (KeyError, TypeError, ValueError):
        vmain = None
        vmadd = None

    indexed: list[tuple[int, int, dict[str, Any]]] = []
    for index, event in enumerate(events or []):
        try:
            clock = parse_number(event.get("masterClock", index))
        except (TypeError, ValueError):
            clock = index
        indexed.append((clock, index, event))
    indexed.sort(key=lambda item: (item[0], item[1]))

    located: list[dict[str, Any]] = []
    unlocated: list[dict[str, Any]] = []
    remapped: list[dict[str, Any]] = []
    for clock, _index, event in indexed:
        try:
            address = parse_number(event.get("address", 0)) & 0xFFFF
            value = parse_number(event.get("value", 0)) & 0xFFFF
        except (TypeError, ValueError):
            continue
        op_type = _normalize_op_type(event.get("opType"))

        # Only CPU writes update these registers; DMA writes to the control block
        # are ignored by the SNES hardware.
        if op_type == "write":
            if address == 0x2115:
                vmain = value & 0xFF
            elif address == 0x2116:
                if vmadd is None:
                    vmadd = 0
                vmadd = (vmadd & 0x7F00) | (value & 0xFF)
            elif address == 0x2117:
                if vmadd is None:
                    vmadd = 0
                vmadd = (vmadd & 0x00FF) | ((value & 0x7F) << 8)
            if address not in {0x2118, 0x2119}:
                continue

        if address not in {0x2118, 0x2119} or op_type not in {"write", "dmawrite"}:
            continue
        base_record = {
            "masterClock": clock,
            "scene": event.get("scene"),
            "scenario_step_index": event.get("scenario_step_index"),
            "frame_after_step_chunk": event.get("frame_after_step_chunk"),
            "port": f"$21{address & 0xFF:02X}",
            "value": value & 0xFF,
            "opType": "DmaWrite" if op_type == "dmawrite" else "Write",
            "accessWidth": event.get("accessWidth"),
            "vmain": vmain,
            "vmadd_before": vmadd,
        }
        if vmain is None or vmadd is None:
            base_record["location_status"] = "unknown_vmain_or_vmadd"
            unlocated.append(base_record)
            continue
        try:
            mapped_vmadd = remap_snes_vram_word_address(vmadd, vmain)
        except ValueError:
            base_record["location_status"] = "unsupported_vram_address_remapping"
            remapped.append(base_record)
            continue

        base_record["vmadd_after_remap"] = mapped_vmadd
        destination = ((mapped_vmadd << 1) + (address - 0x2118)) & 0xFFFF
        access_width = max(1, min(2, int(event.get("accessWidth", 1) or 1)))
        base_record["vram_byte_address"] = destination
        base_record["vram_byte_address_hex"] = f"0x{destination:04X}"
        base_record["location_status"] = "located_from_live_vmain_vmadd_and_data_port"
        base_record["access_width_bytes"] = access_width
        located.append(base_record)

        increment_port = 0x2119 if (vmain & 0x80) else 0x2118
        if address == increment_port:
            increment_words = (1, 32, 128, 128)[vmain & 0x03]
            vmadd = (vmadd + increment_words) & 0x7FFF

    by_scene: dict[str, list[int]] = {}
    by_scene_kind: dict[str, dict[str, list[int]]] = {}
    for item in located:
        scene = str(item.get("scene") or "unknown")
        kind = item["opType"]
        byte_addresses = [
            (int(item["vram_byte_address"]) + offset) & 0xFFFF
            for offset in range(int(item["access_width_bytes"]))
        ]
        by_scene.setdefault(scene, []).extend(byte_addresses)
        by_scene_kind.setdefault(scene, {}).setdefault(kind, []).extend(byte_addresses)

    def merge_addresses(values: list[int]) -> list[dict[str, Any]]:
        ordered = sorted(set(values))
        ranges: list[dict[str, Any]] = []
        for address in ordered:
            if not ranges or address != ranges[-1]["end_exclusive"]:
                ranges.append({
                    "start": address,
                    "end_exclusive": address + 1,
                    "length_bytes": 1,
                })
            else:
                ranges[-1]["end_exclusive"] += 1
                ranges[-1]["length_bytes"] += 1
        return [
            {
                "start": f"0x{item['start']:04X}",
                "end_exclusive": f"0x{item['end_exclusive']:04X}",
                "length_bytes": item["length_bytes"],
            }
            for item in ranges
        ]

    scene_summaries = {}
    for scene, addresses in sorted(by_scene.items()):
        kinds = by_scene_kind.get(scene, {})
        scene_summaries[scene] = {
            "unique_vram_bytes_written": len(set(addresses)),
            "all_write_ranges": merge_addresses(addresses),
            "dma_write_ranges": merge_addresses(kinds.get("DmaWrite", [])),
            "cpu_write_ranges": merge_addresses(kinds.get("Write", [])),
        }

    all_addresses = [address for values in by_scene.values() for address in values]
    dma_events = [item for item in located if item["opType"] == "DmaWrite"]
    cpu_events = [item for item in located if item["opType"] == "Write"]
    status = (
        "complete"
        if not unlocated and not remapped
        else "partial_unlocated_vram_data_writes"
        if unlocated
        else "partial_unsupported_vram_address_remapping"
    )
    return {
        "status": status,
        "initial_registers": initial_registers,
        "vram_data_port_event_count": len(located) + len(unlocated) + len(remapped),
        "dma_vram_data_write_event_count": len(dma_events),
        "cpu_vram_data_write_event_count": len(cpu_events),
        "located_event_count": len(located),
        "unlocated_event_count": len(unlocated),
        "unsupported_remap_event_count": len(remapped),
        "unique_vram_byte_addresses_written": len(set(all_addresses)),
        "scene_summaries": scene_summaries,
        "unlocated_event_examples": unlocated[:100],
        "unsupported_remap_event_examples": remapped[:100],
        "note": "Addresses are reconstructed directly from Mesen2-Diz DmaWrite/Write events to $2118/$2119 and the live CPU writes to VMAIN/VMADD; this is not inferred only from DMA descriptors.",
    }


def select_ppu_layout_register_write_events(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Keep OBSEL, BG map/character bases, screen enables and color-math register writes."""
    selected: list[dict[str, Any]] = []
    for event in events or []:
        try:
            address = parse_number(event.get("address", 0)) & 0xFFFF
        except (TypeError, ValueError):
            continue
        if any(first <= address <= last for first, last in PPU_LAYOUT_REGISTER_WINDOWS):
            selected.append(event)
    return selected


class IpcTransport:
    def __init__(self, pipe_name: str, timeout_seconds: int = 45) -> None:
        self.pipe_name = pipe_name
        self.timeout_seconds = timeout_seconds
        self.socket: socket.socket | None = None
        self.stream = None
        self.pipe_path = "/tmp/CoreFxPipe_" + pipe_name

    def connect(self) -> None:
        deadline = time.monotonic() + self.timeout_seconds
        last_error = "not attempted"
        while time.monotonic() < deadline:
            client = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            try:
                client.connect(self.pipe_path)
                # Bound response reads/writes as well as connection attempts. Without
                # a socket timeout, readline() can block forever when the emulator
                # stops servicing IPC, bypassing the PPU-step timeout below.
                client.settimeout(self.timeout_seconds)
                self.socket = client
                self.stream = client.makefile("rwb", buffering=0)
                return
            except OSError as exc:
                last_error = f"{type(exc).__name__}: {exc}"
                client.close()
                time.sleep(0.25)
        raise TimeoutError(f"Timed out waiting for IPC pipe {self.pipe_path}: {last_error}")

    def command(self, name: str, **arguments: Any) -> dict[str, Any]:
        if name not in ALLOWED_COMMANDS:
            raise ValueError(f"Command is outside the trace allowlist: {name}")
        if self.stream is None:
            raise RuntimeError("IPC pipe is not connected.")
        payload = json.dumps({"command": name, **arguments}, separators=(",", ":")).encode("utf-8") + b"\n"
        try:
            self.stream.write(payload)
            line = self.stream.readline()
        except socket.timeout as exc:
            raise TimeoutError(
                f"Mesen2-Diz IPC response timed out for command {name!r} "
                f"after {self.timeout_seconds}s"
            ) from exc
        if not line:
            raise ConnectionError(f"IPC server closed while handling {name}.")
        response = json.loads(line.decode("utf-8-sig"))
        if not isinstance(response, dict):
            raise ValueError(f"Unexpected IPC response for {name}: {response!r}")
        return response

    def close(self) -> None:
        if self.stream is not None:
            self.stream.close()
            self.stream = None
        if self.socket is not None:
            self.socket.close()
            self.socket = None


class TraceRunner:
    def __init__(
        self, client: IpcTransport, frame_chunk: int, *,
        step_timeout_seconds: float = 60.0,
    ) -> None:
        self.client = client
        self.frame_chunk = max(1, min(frame_chunk, 500))
        self.step_timeout_seconds = max(0.01, float(step_timeout_seconds))
        self.frame_count = 0
        # Frames that elapse while the debugger is resumed and re-acquires a
        # safe pause point are real emulator progress, but are not part of the
        # requested PPU-step chunks. Track them separately so final accounting
        # reconciles exactly without hiding unexplained frame drift.
        self.frame_sync_overhead = 0
        self.last_ppu_frame_count: int | None = None
        self.boot_snapshot: dict[str, Any] | None = None
        self.step_index = -1
        self.active_scene: str | None = None
        self.events: list[dict[str, Any]] = []
        self.event_dropped = 0
        self.event_poll_count = 0
        self.event_ring_high_water = 0
        self.commands: list[dict[str, Any]] = []
        self.captures: list[dict[str, Any]] = []
        self.checkpoints: list[dict[str, Any]] = []
        self.ppu_layout_captures: list[dict[str, Any]] = []
        self.input_actions: list[dict[str, Any]] = []
        self.expectation_failures: list[dict[str, Any]] = []
        self.input_override_active = False
        self.commands_sent: list[str] = []

    def call(self, name: str, **kwargs: Any) -> dict[str, Any]:
        started = time.time()
        response = self.client.command(name, **kwargs)
        result = {
            "command": name,
            "ok": bool(response.get("success")),
            "elapsed_ms": round((time.time() - started) * 1000, 2),
            "response": response,
        }
        self.commands.append(result)
        self.commands_sent.append(name)
        if not result["ok"]:
            raise RuntimeError(f"{name} failed: {response}")
        return response

    def wait_for_event(self, event: str, timeout_ms: int = 20000) -> dict[str, Any]:
        response = self.call("waitForEvent", event=event, timeout=int(timeout_ms))
        data = response.get("data", {})
        if not data.get("triggered", False) or data.get("timedOut", False):
            raise TimeoutError(f"Timed out waiting for Mesen2-Diz event {event}: {data}")
        return data

    def wait_until_paused(self, timeout_seconds: float = 10.0) -> dict[str, Any]:
        deadline = time.monotonic() + timeout_seconds
        last: dict[str, Any] = {}
        while time.monotonic() < deadline:
            response = self.call("isPaused")
            last = response.get("data", {})
            if bool(last.get("paused")):
                return last
            time.sleep(0.05)
        raise TimeoutError(f"Mesen2-Diz did not pause before timeout: {last}")

    def boot_after_power_cycle(self) -> dict[str, Any]:
        # powerCycle only queues a background UI shortcut and returns before
        # the reset completes. Wait for the reset-vector signature while still
        # paused, then resume; calling resume immediately can race the queued
        # power-cycle task and leave the emulator paused at $00:8000.
        self.call("powerCycle")
        reset_deadline = time.monotonic() + 30.0
        reset_snapshot: dict[str, Any] = {}
        reset_seen = False
        while time.monotonic() < reset_deadline:
            status = self.call("getStatus").get("data", {})
            cpu = self.call("getCpuState", cpuType="Snes").get("data", {})
            ppu = self.call("getPpuState", cpuType="Snes").get("data", {})
            timing = self.call("getTimingInfo", cpuType="Snes").get("data", {})
            pc = str(cpu.get("pc", "0000")).upper().replace("0X", "")
            cycle_count = int(cpu.get("cycleCount", 0) or 0)
            ppu_frame = int(ppu.get("frameCount", 0) or 0)
            timing_frame = int(timing.get("frameCount", 0) or 0)
            reset_snapshot = {
                "status": status, "cpu_state": cpu,
                "ppu_state": ppu, "timing_info": timing,
            }
            if not status.get("romLoaded"):
                raise RuntimeError(f"ROM was unloaded during powerCycle: {status}")
            if (
                pc.endswith("8000")
                and cycle_count == 0
                and ppu_frame == 0
                and timing_frame == 0
                and bool(ppu.get("forcedBlank", False))
            ):
                reset_seen = True
                break
            time.sleep(0.10)
        if not reset_seen:
            raise TimeoutError(
                "Mesen2-Diz powerCycle reset signature was not observed before resume; "
                f"last_snapshot={reset_snapshot}"
            )

        # The queued power-cycle task is now finished. Resume only after the
        # reset signature is visible, and verify the emulator leaves pause.
        self.call("resume")
        resume_deadline = time.monotonic() + 10.0
        last_pause: dict[str, Any] = {}
        while time.monotonic() < resume_deadline:
            last_pause = self.call("isPaused").get("data", {})
            if not bool(last_pause.get("paused", True)):
                break
            time.sleep(0.10)
        else:
            raise TimeoutError(
                "Mesen2-Diz remained paused after resume issued after reset completion; "
                f"pause_state={last_pause}, reset_snapshot={reset_snapshot}"
            )

        live_deadline = time.monotonic() + 30.0
        last: dict[str, Any] = {}
        while time.monotonic() < live_deadline:
            status = self.call("getStatus").get("data", {})
            cpu = self.call("getCpuState", cpuType="Snes").get("data", {})
            ppu = self.call("getPpuState", cpuType="Snes").get("data", {})
            timing = self.call("getTimingInfo", cpuType="Snes").get("data", {})
            pc = str(cpu.get("pc", "0000")).upper().replace("0X", "")
            cycle_count = int(cpu.get("cycleCount", 0) or 0)
            ppu_frame = int(ppu.get("frameCount", 0) or 0)
            timing_frame = int(timing.get("frameCount", 0) or 0)
            last = {
                "status": status, "cpu_state": cpu,
                "ppu_state": ppu, "timing_info": timing,
            }
            if (
                status.get("romLoaded")
                and pc not in {"000000", "0000", "0", "8000"}
                and cycle_count > 0
                and ppu_frame > 0
                and timing_frame > 0
            ):
                break
            time.sleep(0.10)
        else:
            raise TimeoutError(
                "Mesen2-Diz resumed but did not reach live CPU/PPU frame execution; "
                f"last_snapshot={last}"
            )

        self.call("pause")
        self.wait_until_paused(timeout_seconds=15.0)
        status = self.call("getStatus").get("data", {})
        cpu = self.call("getCpuState", cpuType="Snes").get("data", {})
        ppu = self.call("getPpuState", cpuType="Snes").get("data", {})
        timing = self.call("getTimingInfo", cpuType="Snes").get("data", {})
        pc = str(cpu.get("pc", "0000")).upper().replace("0X", "")
        cycle_count = int(cpu.get("cycleCount", 0) or 0)
        ppu_frame = int(ppu.get("frameCount", 0) or 0)
        timing_frame = int(timing.get("frameCount", 0) or 0)
        if not status.get("romLoaded"):
            raise RuntimeError(f"ROM is not loaded after powerCycle: {status}")
        if pc in {"000000", "0000", "0", "8000"} or cycle_count <= 0 or ppu_frame <= 0 or timing_frame <= 0:
            raise RuntimeError(
                "Mesen2-Diz reset reached a non-live final state; "
                f"pc={pc}, cycleCount={cycle_count}, ppuFrame={ppu_frame}, "
                f"timingFrame={timing_frame}, status={status}"
            )
        self.last_ppu_frame_count = ppu_frame
        self.boot_snapshot = {
            "status": status, "cpu_state": cpu, "ppu_state": ppu,
            "timing_info": timing,
            "reset_completion_snapshot": reset_snapshot,
        }
        return self.boot_snapshot

    def set_button(self, button: str) -> None:
        key = BUTTON_KEYS.get(button.upper())
        if not key:
            raise ValueError(f"Unsupported button in scenario: {button}")
        buttons = {key: True}
        self.call("setControllerInput", port=0, buttons=buttons)
        self.input_override_active = True
        self.input_actions.append({"action": "press", "button": button.upper(), "frame": self.frame_count})

    def clear_buttons(self) -> None:
        self.call("clearControllerInput", port=0)
        self.input_override_active = False
        self.input_actions.append({"action": "release_all", "frame": self.frame_count})

    def poll_events(self) -> None:
        for _ in range(1024):
            response = self.call("pollMemoryEvents", maxEvents=MEMORY_WATCH_POLL_BATCH_SIZE)
            data = response.get("data", {})
            self.event_poll_count += 1
            self.event_dropped += int(data.get("dropped", 0) or 0)
            self.event_ring_high_water = max(
                self.event_ring_high_water,
                int(data.get("highWater", 0) or 0),
            )
            batch = data.get("events", []) or []
            for event in batch:
                self.events.append({
                    "scene": self.active_scene,
                    "scenario_step_index": self.step_index,
                    "frame_after_step_chunk": self.frame_count,
                    **event,
                })
            if len(batch) < MEMORY_WATCH_POLL_BATCH_SIZE:
                return
        raise RuntimeError("Mesen2-Diz memory-watch event queue did not drain within 1024 batches")

    @staticmethod
    def _frame_delta(before: int, after: int) -> int:
        return (int(after) - int(before)) & 0xFFFFFFFF

    def step_frames(self, frames: int) -> None:
        remaining = int(frames)
        if remaining < 0:
            raise ValueError("Frame count cannot be negative.")
        while remaining > 0:
            chunk = min(remaining, self.frame_chunk)

            # A completed PPU step leaves Mesen's debugger paused. The public
            # resume command clears that completed request and resumes both the
            # debugger and emulation thread. Re-arm the next PPU step only after
            # the emulator reports that it is running; otherwise a second
            # DebugApi.Step can be acknowledged while the emulation thread is
            # still parked at the previous pause.
            pause_state = self.call("isPaused").get("data", {})
            if bool(pause_state.get("paused")):
                self.call("resume")
                resume_deadline = time.monotonic() + min(10.0, self.step_timeout_seconds)
                while time.monotonic() < resume_deadline:
                    pause_state = self.call("isPaused").get("data", {})
                    if not bool(pause_state.get("paused")):
                        break
                    time.sleep(0.01)
                else:
                    raise TimeoutError(
                        "Mesen2-Diz did not resume before the next PPU step; "
                        f"pause_state={pause_state}"
                    )

            # Rebase immediately before arming the next step. Resuming can
            # advance the live PPU counter by a fraction of a frame before the
            # debugger's safe-instruction break is acquired.
            before = self.call("getPpuState", cpuType="Snes").get("data", {})
            if before.get("frameCount") is None:
                raise RuntimeError(f"Mesen2-Diz did not report a PPU frame counter: {before}")
            before_frame = int(before["frameCount"])
            if self.last_ppu_frame_count is not None:
                sync_delta = self._frame_delta(self.last_ppu_frame_count, before_frame)
                self.frame_sync_overhead += sync_delta
            self.last_ppu_frame_count = before_frame

            self.call("step", cpuType="Snes", count=chunk, stepType="PpuFrame")
            deadline = time.monotonic() + self.step_timeout_seconds
            last_ppu: dict[str, Any] = {}
            last_pause: dict[str, Any] = {}
            actual_delta = 0
            while time.monotonic() < deadline:
                last_ppu = self.call("getPpuState", cpuType="Snes").get("data", {})
                if last_ppu.get("frameCount") is None:
                    raise RuntimeError(f"Mesen2-Diz PPU frame counter disappeared during step: {last_ppu}")
                actual_delta = self._frame_delta(before_frame, int(last_ppu["frameCount"]))
                last_pause = self.call("isPaused").get("data", {})
                if actual_delta >= chunk and bool(last_pause.get("paused")):
                    break
                time.sleep(0.02)
            # The safe-instruction break can be acquired just after a VBlank
            # frame-counter edge. In that case the commanded PPU duration is
            # still exact, but the coarse frame counter reports one extra edge.
            if not (chunk <= actual_delta <= chunk + 1) or not bool(last_pause.get("paused")):
                raise TimeoutError(
                    "Mesen2-Diz frame step did not complete within the expected frame window; "
                    f"requested={chunk}, actual={actual_delta}, paused={last_pause.get('paused')}, "
                    f"ppu={last_ppu}"
                )

            self.last_ppu_frame_count = int(last_ppu["frameCount"])
            self.frame_count += actual_delta
            remaining -= chunk
            self.poll_events()

    def read_wram(self, address: str, width: int) -> dict[str, Any]:
        normalized = address.upper()
        if normalized not in ALLOWED_WRAM_ADDRESSES:
            raise ValueError(f"WRAM capture address is not on the allowlist: {address}")
        bank = int(normalized[1:3], 16)
        if bank not in {0x7E, 0x7F}:
            raise ValueError(f"WRAM capture address must be in bank $7E/$7F: {address}")
        offset = ((bank - 0x7E) << 16) | int(normalized[3:], 16)
        response = self.call(
            "readMemory",
            memoryType="SnesWorkRam",
            address=f"0x{offset:04X}",
            length=int(width),
        )
        data = response.get("data", {})
        raw = data.get("bytes", [])
        if len(raw) != width:
            raise RuntimeError(f"Unexpected read length at {address}: {data}")
        value = int.from_bytes(bytes(int(x) & 0xFF for x in raw), "little")
        return {
            "address": normalized,
            "width": width,
            "bytes": [int(x) & 0xFF for x in raw],
            "hex": " ".join(f"{int(x) & 0xFF:02X}" for x in raw),
            "value": value,
        }

    def read_flag_bytes(self) -> dict[str, int]:
        item = self.read_wram("$7E1CB1", 4)
        return {
            f"$7E{FLAG_START + index:04X}": byte
            for index, byte in enumerate(item["bytes"])
        }

    def capture_ppu_registers(self) -> dict[str, Any]:
        """Read raw PPU register windows at a paused, named map checkpoint."""
        windows = (
            ("bg_mode_and_tilemap_bases", "0x002105", [
                "BGMODE", "MOSAIC", "BG1SC", "BG2SC", "BG3SC", "BG4SC",
                "BG12NBA", "BG34NBA",
            ]),
            ("bg_scroll", "0x00210D", [
                "BG1HOFS", "BG1VOFS", "BG2HOFS", "BG2VOFS",
                "BG3HOFS", "BG3VOFS", "BG4HOFS", "BG4VOFS",
            ]),
            ("vram_ports", "0x002115", [
                "VMAIN", "VMADDL", "VMADDH", "VMDATAL", "VMDATAH",
            ]),
            ("main_sub_screen_enable", "0x00212C", ["TM", "TS"]),
            ("color_math", "0x002130", ["CGWSEL", "CGADSUB"]),
        )
        result: dict[str, Any] = {}
        for name, address, register_names in windows:
            response = self.call(
                "readMemory",
                memoryType="SnesRegister",
                address=address,
                length=len(register_names),
            )
            data = response.get("data", {}) or {}
            raw = [int(value) & 0xFF for value in (data.get("bytes") or [])]
            if len(raw) != len(register_names):
                raise RuntimeError(
                    f"Unexpected PPU register readback for {name}: expected "
                    f"{len(register_names)} bytes, received {len(raw)}"
                )
            result[name] = {
                "address": address,
                "length": len(raw),
                "bytes": raw,
                "hex": " ".join(f"{value:02X}" for value in raw),
                "registers": {
                    register_names[index]: raw[index]
                    for index in range(len(register_names))
                },
            }
        return result

    def capture_ppu_layout(self, scene: str, ppu_state: dict[str, Any]) -> None:
        # Read-only map-layout probe at the overview and the first Arff card.
        capture: dict[str, Any] = {
            "scene": scene, "ppu_state": ppu_state,
            "bg_state": {}, "tilemaps": [],
        }
        try:
            bg_state = self.call("getBgState").get("data", {})
            capture["bg_state"] = bg_state
            capture["bg_state_hardware_normalized"] = normalize_snes_bg_state(bg_state)
            capture["ppu_register_readbacks"] = self.capture_ppu_registers()
            capture["dma_state"] = self.call("getDmaState").get("data", {})
            # Read-only snapshot of the eight 4bpp tiles identified by the early $7F-to-VRAM DMA trace.
            source_buffer = self.read_wram("$7F1E00", 0x100)
            capture["resource_source_buffer_readback"] = {
                "address": source_buffer["address"],
                "length": source_buffer["width"],
                "sha256": hashlib.sha256(bytes(source_buffer["bytes"])).hexdigest(),
                "hex": "".join(f"{value:02X}" for value in source_buffer["bytes"]),
                "interpretation": "Current WRAM contents only; compare with the pristine decompressed ROM resource to detect post-decompression changes.",
            }
            resource_tail = self.read_wram("$7F2BB0", 0x0DF8)
            capture["original_resource_tail_readback"] = {
                "address": resource_tail["address"],
                "length": resource_tail["width"],
                "sha256": hashlib.sha256(bytes(resource_tail["bytes"])).hexdigest(),
                "hex": "".join(f"{value:02X}" for value in resource_tail["bytes"]),
            }
            append_buffer = self.read_wram("$7F35A8", 0x10A0)
            capture["proposed_append_buffer_readback"] = {
                "address": append_buffer["address"],
                "length": append_buffer["width"],
                "end_inclusive": "$7F4647",
                "sha256": hashlib.sha256(bytes(append_buffer["bytes"])).hexdigest(),
                "hex": "".join(f"{value:02X}" for value in append_buffer["bytes"]),
                "interpretation": "Original-ROM live WRAM snapshot only; this region is not claimed free merely because the stock decompressor outputs 0x35A8 bytes.",
            }
            normalized = capture["bg_state_hardware_normalized"]
            for layer in normalized.get("layers", []):
                layer_id = int(layer.get("layer", 0) or 0)
                if layer_id and layer.get("hardware_bpp", 0) > 0 and (
                    layer.get("main_screen_enabled_from_tm_mask")
                    or layer.get("sub_screen_enabled_from_ts_mask")
                ):
                    try:
                        tilemap_response = self.call("getTilemap", layer=layer_id)
                        tilemap = tilemap_response.get("data", {})
                        capture["tilemaps"].append({
                            "layer": layer_id,
                            "hardware_bpp": layer.get("hardware_bpp"),
                            "raw_ipc_bpp": tilemap.get("bpp"),
                            "data": tilemap,
                        })
                    except Exception as tilemap_exc:
                        capture.setdefault("tilemap_capture_errors", []).append({
                            "layer": layer_id,
                            "hardware_bpp": layer.get("hardware_bpp"),
                            "error": f"{type(tilemap_exc).__name__}: {tilemap_exc}",
                        })
            vram = self.call("getVram", address=0, length=32768).get("data", {})
            raw = [int(value) & 0xFF for value in (vram.get("bytes") or [])]
            if len(raw) != 65536:
                raise RuntimeError(f"Expected a 64 KiB VRAM dump, received {len(raw)} bytes.")
            capture["vram_bytes"] = raw
            capture["vram_word_address"] = vram.get("wordAddress")
            capture["vram_word_count"] = vram.get("wordCount")
        except Exception as exc:
            capture["capture_error"] = f"{type(exc).__name__}: {exc}"
        # OAM is a read-only 544-byte snapshot. Report the atlas probe and
        # CJK-font numeric windows independently; neither count proves that
        # the corresponding graphics are rendered from the same BG/OBJ memory.
        try:
            oam_state = self.call("getOam").get("data", {})
            capture["oam_state"] = oam_state
            sprites = oam_state.get("sprites", []) or []
            atlas_probe_sprites = select_overview_map_atlas_probe_oam_sprites(sprites)
            cjk_numeric_matches = select_translated_cjk_font_numeric_oam_matches(sprites)
            capture["oam_tile_id_analysis"] = {
                "overview_map_atlas_probe_range": {
                    "first": f"0x{OVERVIEW_MAP_ATLAS_PROBE_TILE_FIRST:03X}",
                    "last": f"0x{OVERVIEW_MAP_ATLAS_PROBE_TILE_END - 1:03X}",
                    "numeric_oam_match_count": len(atlas_probe_sprites),
                    "numeric_oam_matches": atlas_probe_sprites,
                    "unique_numeric_tile_ids": sorted({
                        item["tile_index"] for item in atlas_probe_sprites
                    }),
                },
                "translated_cjk_font_numeric_range": {
                    "first": f"0x{TRANSLATED_CJK_FONT_TILE_FIRST:03X}",
                    "last": f"0x{TRANSLATED_CJK_FONT_TILE_END - 1:03X}",
                    "numeric_oam_match_count": len(cjk_numeric_matches),
                    "numeric_oam_matches": cjk_numeric_matches,
                    "unique_numeric_tile_ids": sorted({
                        item["tile_index"] for item in cjk_numeric_matches
                    }),
                    "interpretation": (
                        "Numeric OAM tile-ID overlap only. OBJ character memory is separate "
                        "from BG character memory and from the ROM 2bpp CJK font slice; "
                        "this is not proof of a rendered CJK glyph."
                    ),
                },
                "interpretation": (
                    "The atlas probe window is a heuristic BG/static-map numeric tile-ID "
                    "window only; it is not the translated CJK font allocation."
                ),
            }
        except Exception as oam_exc:
            capture["oam_capture_error"] = f"{type(oam_exc).__name__}: {oam_exc}"
        self.ppu_layout_captures.append(capture)

    def checkpoint(self, scene: str) -> None:
        self.active_scene = scene
        flags = self.read_flag_bytes()
        cpu_response = self.call("getCpuState", cpuType="Snes")
        ppu_response = self.call("getPpuState", cpuType="Snes")
        cpu = cpu_response.get("data", {})
        ppu = ppu_response.get("data", {})
        pc = str(cpu.get("pc", "0000")).upper()
        cycle_count = int(cpu.get("cycleCount", 0) or 0)
        ppu_frame = int(ppu.get("frameCount", 0) or 0)
        if pc in {"0000", "0"} or cycle_count <= 0 or ppu_frame <= 0:
            raise RuntimeError(
                f"Invalid emulator checkpoint {scene}: pc={pc}, cycleCount={cycle_count}, "
                f"ppuFrame={ppu_frame}"
            )
        self.checkpoints.append({
            "scene": scene,
            "scenario_frames_stepped": self.frame_count,
            "emulator_ppu_frame": ppu_frame,
            "cpu_state": {
                "pc": cpu.get("pc"),
                "program_bank": cpu.get("k"),
                "a": cpu.get("a"),
                "x": cpu.get("x"),
                "y": cpu.get("y"),
                "sp": cpu.get("sp"),
                "cycle_count": cpu.get("cycleCount"),
            },
            "ppu_state": {
                "frame_count": ppu.get("frameCount"),
                "scanline": ppu.get("scanline"),
                "cycle": ppu.get("cycle"),
                "bg_mode": ppu.get("bgMode"),
                "forced_blank": ppu.get("forcedBlank"),
            },
            "flag_bytes": flags,
        })
        if scene in {
            "natural_world_map_open", "natural_arff_info_card_open", "natural_map_after_card_cancel",
            "natural_map_after_up", "natural_map_after_right", "natural_map_after_down",
            "natural_map_after_left", "natural_current_location_card_after_directions",
        }:
            self.capture_ppu_layout(scene, ppu)

    def run_scenario(self, scenario: dict[str, Any]) -> None:
        steps = scenario.get("steps")
        if not isinstance(steps, list) or not steps:
            raise ValueError("Scenario has no steps.")
        if any(step.get("action") == "wram_write" for step in steps):
            raise ValueError("Refusing scenario containing WRAM writes.")
        for index, step in enumerate(steps):
            self.step_index = index
            action = step.get("action")
            if action == "wait":
                self.step_frames(int(step.get("frames", 0)))
            elif action == "tap":
                button = str(step.get("button", "")).upper()
                self.set_button(button)
                try:
                    self.step_frames(int(step.get("press_frames", 2)))
                finally:
                    if self.input_override_active:
                        self.clear_buttons()
                self.step_frames(int(step.get("release_frames", 0)))
            elif action == "hold":
                button = str(step.get("button", "")).upper()
                self.set_button(button)
                try:
                    self.step_frames(int(step.get("frames", 0)))
                finally:
                    if self.input_override_active:
                        self.clear_buttons()
            elif action == "wram_capture":
                address = str(step.get("address", "")).upper()
                width = int(step.get("width", 1))
                capture = self.read_wram(address, width)
                capture.update({
                    "label": step.get("label"),
                    "scene": self.active_scene,
                    "frame": self.frame_count,
                    "scenario_step_index": index,
                })
                self.captures.append(capture)
            elif action == "wram_expect":
                address = str(step.get("address", "")).upper()
                width = int(step.get("width", 1))
                capture = self.read_wram(address, width)
                expected = int(step.get("expected_value", 0))
                if capture["value"] != expected:
                    self.expectation_failures.append({
                        "scenario_step_index": index,
                        "address": address,
                        "expected": expected,
                        "actual": capture["value"],
                        "frame": self.frame_count,
                    })
            else:
                raise ValueError(f"Unsupported scenario action at step {index}: {action}")

            scene = step.get("scene")
            if scene:
                self.checkpoint(str(scene))


def reconstruct_flag_transitions(initial: dict[str, int], events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    current = dict(initial)
    transitions: list[dict[str, Any]] = []
    for event in events:
        try:
            address = parse_number(event.get("address", 0))
            offset = address & 0xFFFF
            width = int(event.get("accessWidth", 1) or 1)
            value = parse_number(event.get("value", 0))
        except (TypeError, ValueError):
            continue
        if offset > FLAG_END or offset + max(1, min(width, 2)) - 1 < FLAG_START:
            continue
        for byte_index in range(max(1, min(width, 2))):
            byte_offset = offset + byte_index
            if not (FLAG_START <= byte_offset <= FLAG_END):
                continue
            key = f"$7E{byte_offset:04X}"
            new_value = (value >> (8 * byte_index)) & 0xFF
            old_value = current.get(key, 0)
            transitions.append({
                "frame": event.get("frame_after_step_chunk"),
                "scene": event.get("scene"),
                "scenario_step_index": event.get("scenario_step_index"),
                "address": key,
                "old_value": old_value,
                "new_value": new_value,
                "masterClock": event.get("masterClock"),
                "opType": event.get("opType"),
                "accessWidth": width,
                "old_value_source": "initial_snapshot_or_previous_watch_event",
            })
            current[key] = new_value
    return transitions


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--rom", required=True, type=Path)
    parser.add_argument("--expected-sha256", required=True)
    parser.add_argument("--scenario", required=True, type=Path)
    parser.add_argument("--pipe-name", default="RuinArmMesen2DizProbe")
    parser.add_argument("--timeout-seconds", type=int, default=45)
    parser.add_argument("--frame-chunk", type=int, default=300)
    parser.add_argument("--save-data-sandbox", required=True, type=Path)
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args()

    actual_sha = sha256_file(args.rom)
    if actual_sha.lower() != args.expected_sha256.lower():
        raise SystemExit(f"ROM SHA-256 mismatch: {actual_sha}")
    if actual_sha.lower() not in APPROVED_CANDIDATES:
        raise SystemExit("Natural world-map trace is restricted to the pristine Japanese base or two approved combined candidates.")
    sandbox = args.save_data_sandbox.resolve()
    runner_temp = Path(os.environ.get("RUNNER_TEMP", "")).resolve()
    if not runner_temp.is_dir() or not sandbox.is_relative_to(runner_temp):
        raise SystemExit("Save-data sandbox must be inside RUNNER_TEMP.")
    sandbox.mkdir(parents=True, exist_ok=True)
    if any(sandbox.iterdir()):
        raise SystemExit("Save-data sandbox must be empty before Mesen2-Diz starts.")
    scenario = json.loads(args.scenario.read_text(encoding="utf-8"))
    if scenario.get("candidate_sha256", "").lower() != actual_sha:
        raise SystemExit("Scenario candidate hash does not match the ROM.")
    if scenario.get("base_rom_sha256", "").lower() != APPROVED_BASE:
        raise SystemExit("Scenario base ROM hash does not match the approved Japanese ROM.")
    if any(step.get("action") == "wram_write" for step in scenario.get("steps", [])):
        raise SystemExit("Refusing scenario containing WRAM writes.")

    report: dict[str, Any] = {
        "schema_version": 1,
        "tool": "Mesen2-Diz",
        "probe_status": "starting",
        "platform": platform.platform(),
        "rom": {
            "filename": args.rom.name,
            "size_bytes": args.rom.stat().st_size,
            "sha256": actual_sha,
        },
        "scenario": {
            "label": scenario.get("label"),
            "filename": args.scenario.name,
            "steps": len(scenario.get("steps", [])),
            "frame_chunk": args.frame_chunk,
            "rom_write_steps": 0,
            "wram_write_steps": 0,
            "save_data_sandbox_name": sandbox.name,
        },
        "safety": {
            "rom_modified": False,
            "wram_write_commands_sent": False,
            "cpu_register_mutations_sent": False,
            "sram_ipc_commands_sent": False,
            "persistent_sram_untouched": True,
            "temporary_save_data_sandbox_used": True,
            "save_state_commands_sent": False,
            "cheat_commands_sent": False,
            "controller_input_overrides_sent": False,
            "all_controller_inputs_released": False,
            "scenario_save_state_markers_ignored": True,
            "commands_sent": [],
        },
        "checkpoints": [],
        "wram_captures": [],
        "memory_write_events": {},
        "dma_register_write_events": [],
        "flag_transitions": [],
        "expectation_failures": [],
        "input_actions": [],
        "commands": [],
    }

    client = IpcTransport(args.pipe_name, args.timeout_seconds)
    runner: TraceRunner | None = None
    try:
        client.connect()
        runner = TraceRunner(client, args.frame_chunk)
        report["ipc"] = {"connected": True, "pipe_path": client.pipe_path, "pipe_name": args.pipe_name}
        rom_info = runner.call("getRomInfo")
        status = runner.call("getStatus")
        report["emulator_before"] = {
            "rom": rom_info.get("data", {}),
            "status": status.get("data", {}),
        }

        boot = runner.boot_after_power_cycle()
        breakpoint_inventory = runner.call("getBreakpoints", cpuType="Snes")
        report["breakpoint_inventory"] = breakpoint_inventory.get("data", {})
        report["emulator_after_power_cycle"] = boot["status"]
        report["emulator_boot_snapshot"] = {
            "cpu_state": boot["cpu_state"],
            "ppu_state": boot["ppu_state"],
            "timing_info": boot["timing_info"],
        }
        ring = runner.call("setMemoryWatchRingSize", size=MEMORY_WATCH_RING_SIZE)
        report["memory_watch_ring"] = validate_memory_watch_ring_size(
            ring, MEMORY_WATCH_RING_SIZE
        )
        report["memory_watch_ring_size_events"] = MEMORY_WATCH_RING_SIZE
        # Read current VMAIN/VMADD before the watch starts; all subsequent
        # register writes are also captured for exact timeline reconstruction.
        initial_vram_registers: dict[str, Any] | None = None
        try:
            initial = runner.call(
                "readMemory",
                memoryType="SnesRegister",
                address="0x002115",
                length=3,
            ).get("data", {})
            raw = [int(value) & 0xFF for value in initial.get("bytes", [])]
            if len(raw) == 3:
                initial_vram_registers = {
                    "vmain": raw[0], "vmadd_low": raw[1], "vmadd_high": raw[2],
                    "address": "$002115-$002117",
                    "readback_source": "Mesen2-Diz SnesRegister readMemory before memory watch",
                }
        except Exception as exc:
            report["initial_vram_register_read_error"] = f"{type(exc).__name__}: {exc}"
        report["initial_vram_registers"] = initial_vram_registers
        watch = runner.call(
            "watchCpuMemory",
            cpuType="Snes",
            ranges=ALL_WATCH_RANGES,
        )
        report["memory_watch"] = watch.get("data", {})
        report["initial_flag_bytes"] = runner.read_flag_bytes()
        runner.poll_events()
        runner.run_scenario(scenario)
        report["final_flag_bytes"] = runner.read_flag_bytes()
        report["final_cpu_state"] = runner.call("getCpuState", cpuType="Snes").get("data", {})
        report["final_ppu_state"] = runner.call("getPpuState", cpuType="Snes").get("data", {})
        report["final_timing_info"] = runner.call("getTimingInfo", cpuType="Snes").get("data", {})
        runner.poll_events()
        report["checkpoints"] = runner.checkpoints
        report["ppu_layout_captures"] = runner.ppu_layout_captures
        report["wram_captures"] = runner.captures
        dma_queue_events = select_dma_queue_buffer_write_events(runner.events)
        dma_queue_read_events = select_dma_queue_buffer_read_events(runner.events)
        map_resource_data_reads = select_map_resource_data_read_events(runner.events)
        append_access_events = select_resource_interval_access_events(runner.events, 0x35A8, 0x4647)
        tail_access_events = select_resource_interval_access_events(runner.events, 0x2BB0, 0x35A7)
        map_resource_exec_events = select_map_resource_exec_events(runner.events)
        map_resource_exec_summary = summarize_map_resource_exec_events(map_resource_exec_events)
        dma_events = select_dma_register_write_events(runner.events)
        dma0_launch_analysis = reconstruct_channel0_dma_launches(dma_events)
        ppu_config_events = select_ppu_layout_register_write_events(runner.events)
        vram_data_events = select_vram_data_port_write_events(runner.events)
        vram_data_analysis = reconstruct_vram_data_write_analysis(
            runner.events, initial_vram_registers
        )
        register_event_count = len(dma_events) + len(ppu_config_events)
        report["memory_write_events"] = {
            "captured_event_count": len(runner.events),
            "dma_queue_buffer_write_event_count": len(dma_queue_events),
            "dma_queue_buffer_read_event_count": len(dma_queue_read_events),
            "map_resource_descriptor_table_read_event_count": len(map_resource_data_reads),
            "proposed_append_range_access_event_count": len(append_access_events),
            "original_resource_tail_access_event_count": len(tail_access_events),
            "map_resource_exec_event_count": len(map_resource_exec_events),
            "map_resource_exec_unique_pc_count": map_resource_exec_summary["unique_pc_count"],
            "dma_register_event_count": len(dma_events),
            "ppu_layout_register_event_count": len(ppu_config_events),
            "vram_data_port_event_count": len(vram_data_events),
            "dma_vram_data_write_event_count": sum(
                _normalize_op_type(event.get("opType")) == "dmawrite"
                for event in vram_data_events
            ),
            "cpu_vram_data_write_event_count": sum(
                _normalize_op_type(event.get("opType")) == "write"
                for event in vram_data_events
            ),
            "non_register_event_count": len(runner.events) - register_event_count,
            "raw_event_details_retained_once": True,
            "raw_event_details_fields": [
                "dma_queue_buffer_write_events", "dma_queue_buffer_read_events",
                "map_resource_descriptor_table_read_events", "proposed_append_range_access_events",
                "original_resource_tail_access_events", "map_resource_exec_events",
                "dma_register_write_events", "ppu_layout_register_write_events",
                "vram_data_port_write_events",
            ],
        }
        report["dma_queue_buffer_write_events"] = dma_queue_events
        report["dma_queue_buffer_read_events"] = dma_queue_read_events
        report["map_resource_descriptor_table_read_events"] = map_resource_data_reads
        report["proposed_append_range_access_events"] = append_access_events
        report["original_resource_tail_access_events"] = tail_access_events
        report["map_resource_exec_events"] = map_resource_exec_events
        report["map_resource_exec_summary"] = map_resource_exec_summary
        report["dma_register_write_events"] = dma_events
        report["dma0_launch_analysis"] = dma0_launch_analysis
        report["vram_data_port_write_events"] = vram_data_events
        report["vram_data_write_analysis"] = vram_data_analysis
        report["ppu_layout_register_write_events"] = ppu_config_events
        report["event_dropped"] = runner.event_dropped
        report["event_poll_count"] = runner.event_poll_count
        report["event_ring_high_water"] = runner.event_ring_high_water
        report["vram_write_trace_status"] = vram_data_analysis["status"]
        report["flag_transitions"] = reconstruct_flag_transitions(
            report["initial_flag_bytes"], runner.events
        )
        report["expectation_failures"] = runner.expectation_failures
        report["input_actions"] = runner.input_actions
        report["safety"]["controller_input_overrides_sent"] = any(
            item.get("action") == "press" for item in runner.input_actions
        )
        report["safety"]["all_controller_inputs_released"] = not runner.input_override_active
        report["safety"]["commands_sent"] = sorted(set(runner.commands_sent))
        report["commands"] = runner.commands
        ppu_frames = [item["ppu_state"].get("frame_count") for item in runner.checkpoints if item.get("ppu_state", {}).get("frame_count") is not None]
        ppu_frame_start = int(boot["ppu_state"]["frameCount"])
        ppu_frame_end = int(report["final_ppu_state"]["frameCount"])
        actual_ppu_delta = runner._frame_delta(ppu_frame_start, ppu_frame_end)
        trailing_sync_delta = 0
        if runner.last_ppu_frame_count is not None:
            trailing_sync_delta = runner._frame_delta(runner.last_ppu_frame_count, ppu_frame_end)
            runner.frame_sync_overhead += trailing_sync_delta
        accounted_ppu_delta = runner.frame_count + runner.frame_sync_overhead
        if actual_ppu_delta != accounted_ppu_delta:
            raise RuntimeError(
                "Scenario frame accounting does not reconcile after measured debugger synchronization: "
                f"scenario={runner.frame_count}, sync_overhead={runner.frame_sync_overhead}, "
                f"accounted={accounted_ppu_delta}, emulator={actual_ppu_delta}"
            )
        report["summary"] = {
            "frames_stepped": runner.frame_count,
            "frame_sync_overhead": runner.frame_sync_overhead,
            "trailing_sync_overhead": trailing_sync_delta,
            "accounted_ppu_frame_delta": accounted_ppu_delta,
            "ppu_frame_start": ppu_frame_start,
            "ppu_frame_end": ppu_frame_end,
            "ppu_frame_delta": actual_ppu_delta,
            "final_cpu_pc": report.get("final_cpu_state", {}).get("pc"),
            "checkpoints": len(runner.checkpoints),
            "wram_captures": len(runner.captures),
            "ppu_layout_captures": len(runner.ppu_layout_captures),
            "memory_write_events": len(runner.events),
            "dma_queue_buffer_write_event_count": len(report["dma_queue_buffer_write_events"]),
            "dma_queue_buffer_read_event_count": len(report["dma_queue_buffer_read_events"]),
            "map_resource_descriptor_table_read_event_count": len(report["map_resource_descriptor_table_read_events"]),
            "proposed_append_range_access_event_count": len(report["proposed_append_range_access_events"]),
            "original_resource_tail_access_event_count": len(report["original_resource_tail_access_events"]),
            "map_resource_exec_event_count": len(report["map_resource_exec_events"]),
            "map_resource_exec_pc_counts": report["map_resource_exec_summary"]["pc_counts"],
            "dma_register_write_event_count": len(report["dma_register_write_events"]),
            "dma0_channel0_launch_count": report["dma0_launch_analysis"]["channel0_launch_count"],
            "dma0_vram_data_launch_count": report["dma0_launch_analysis"]["channel0_vram_data_launch_count"],
            "ppu_layout_register_write_event_count": len(report["ppu_layout_register_write_events"]),
            "vram_data_port_write_event_count": report["vram_data_write_analysis"]["vram_data_port_event_count"],
            "dma_vram_data_write_event_count": report["vram_data_write_analysis"]["dma_vram_data_write_event_count"],
            "vram_byte_addresses_reconstructed": report["vram_data_write_analysis"]["unique_vram_byte_addresses_written"],
            "vram_unlocated_write_event_count": report["vram_data_write_analysis"]["unlocated_event_count"],
            "vram_remapped_write_event_count": report["vram_data_write_analysis"]["unsupported_remap_event_count"],
            "vram_write_trace_status": report["vram_write_trace_status"],
            "flag_transition_count": len(report["flag_transitions"]),
            "event_dropped": runner.event_dropped,
            "event_poll_count": runner.event_poll_count,
            "event_ring_high_water": runner.event_ring_high_water,
            "initial_flags": report["initial_flag_bytes"],
            "final_flags": report["final_flag_bytes"],
        }
        if runner.event_dropped:
            report["probe_status"] = "completed_with_memory_watch_drops"
        elif runner.expectation_failures:
            report["probe_status"] = "completed_with_scenario_expectation_failures"
        else:
            report["probe_status"] = "completed_natural_worldmap_flag_trace"
    except Exception as exc:
        report["probe_status"] = "failed"
        report["failure"] = f"{type(exc).__name__}: {exc}"
        if runner is not None:
            report["checkpoints"] = runner.checkpoints
            report["ppu_layout_captures"] = runner.ppu_layout_captures
            report["wram_captures"] = runner.captures
            dma_queue_events = select_dma_queue_buffer_write_events(runner.events)
            dma_queue_read_events = select_dma_queue_buffer_read_events(runner.events)
            map_resource_data_reads = select_map_resource_data_read_events(runner.events)
            append_access_events = select_resource_interval_access_events(runner.events, 0x35A8, 0x4647)
            tail_access_events = select_resource_interval_access_events(runner.events, 0x2BB0, 0x35A7)
            map_resource_exec_events = select_map_resource_exec_events(runner.events)
            map_resource_exec_summary = summarize_map_resource_exec_events(map_resource_exec_events)
            dma_events = select_dma_register_write_events(runner.events)
            dma0_launch_analysis = reconstruct_channel0_dma_launches(dma_events)
            ppu_config_events = select_ppu_layout_register_write_events(runner.events)
            register_event_count = len(dma_events) + len(ppu_config_events)
            report["memory_write_events"] = {
                "captured_event_count": len(runner.events),
                "dma_queue_buffer_write_event_count": len(dma_queue_events),
                "dma_queue_buffer_read_event_count": len(dma_queue_read_events),
                "map_resource_descriptor_table_read_event_count": len(map_resource_data_reads),
                "proposed_append_range_access_event_count": len(append_access_events),
                "original_resource_tail_access_event_count": len(tail_access_events),
                "map_resource_exec_event_count": len(map_resource_exec_events),
                "map_resource_exec_unique_pc_count": map_resource_exec_summary["unique_pc_count"],
                "dma_register_event_count": len(dma_events),
                "ppu_layout_register_event_count": len(ppu_config_events),
                "non_register_event_count": len(runner.events) - register_event_count,
                "raw_event_details_retained_once": True,
                "raw_event_details_fields": [
                    "dma_queue_buffer_write_events", "dma_queue_buffer_read_events",
                    "map_resource_descriptor_table_read_events", "proposed_append_range_access_events",
                    "original_resource_tail_access_events", "map_resource_exec_events",
                    "dma_register_write_events", "ppu_layout_register_write_events",
                ],
            }
            report["dma_queue_buffer_write_events"] = dma_queue_events
            report["dma_queue_buffer_read_events"] = dma_queue_read_events
            report["map_resource_descriptor_table_read_events"] = map_resource_data_reads
            report["proposed_append_range_access_events"] = append_access_events
            report["original_resource_tail_access_events"] = tail_access_events
            report["map_resource_exec_events"] = map_resource_exec_events
            report["map_resource_exec_summary"] = map_resource_exec_summary
            report["dma_register_write_events"] = dma_events
            report["dma0_launch_analysis"] = dma0_launch_analysis
            report["ppu_layout_register_write_events"] = ppu_config_events
            report["flag_transitions"] = reconstruct_flag_transitions(
                report.get("initial_flag_bytes", {}), runner.events
            )
            report["input_actions"] = runner.input_actions
            report["safety"]["controller_input_overrides_sent"] = any(
                item.get("action") == "press" for item in runner.input_actions
            )
            report["safety"]["all_controller_inputs_released"] = not runner.input_override_active
            report["safety"]["commands_sent"] = sorted(set(runner.commands_sent))
            report["commands"] = runner.commands
    finally:
        if runner is not None:
            try:
                if runner.input_override_active:
                    runner.clear_buttons()
                    report["safety"]["all_controller_inputs_released"] = True
                runner.call("clearCpuMemoryWatches")
                runner.call("pause")
            except Exception as cleanup_error:
                report["cleanup_error"] = f"{type(cleanup_error).__name__}: {cleanup_error}"
        if runner is not None:
            report["safety"]["commands_sent"] = sorted(set(runner.commands_sent))
            report["commands"] = runner.commands
            report["safety"]["all_controller_inputs_released"] = not runner.input_override_active
        client.close()

    # Store raw PPU VRAM separately from the JSON manifest. These are runtime
    # evidence only; ROM and persistent save data are never modified.
    for capture in report.get("ppu_layout_captures", []):
        raw = capture.pop("vram_bytes", None)
        if raw is not None:
            slug = "".join(ch if ch.isalnum() else "-" for ch in str(capture.get("scene", "scene"))).strip("-")
            vram_path = args.out.parent / f"{args.out.stem}-{slug}.vram.bin"
            vram_path.write_bytes(bytes(raw))
            capture["vram_file"] = vram_path.name
            capture["vram_size_bytes"] = len(raw)
            capture["vram_sha256"] = sha256_file(vram_path)

    sandbox_files = []
    for item in sorted(sandbox.iterdir()):
        if item.is_file():
            sandbox_files.append({
                "name": item.name,
                "size_bytes": item.stat().st_size,
                "sha256": sha256_file(item),
            })
    report["save_data_sandbox"] = {
        "temporary_only": True,
        "path_is_under_runner_temp": sandbox.is_relative_to(runner_temp),
        "files_created": sandbox_files,
        "cleanup_required": True,
    }
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({
        "probe_status": report["probe_status"],
        "rom_sha256": actual_sha,
        "frames_stepped": report.get("summary", {}).get("frames_stepped"),
        "memory_write_events": report.get("memory_write_events", {}).get("captured_event_count", 0),
        "dma_queue_buffer_write_events": len(report.get("dma_queue_buffer_write_events", [])),
        "dma_register_write_events": len(report.get("dma_register_write_events", [])),
        "ppu_layout_register_write_events": len(report.get("ppu_layout_register_write_events", [])),
        "vram_data_port_write_event_count": report.get("summary", {}).get("vram_data_port_write_event_count", 0),
        "dma_vram_data_write_event_count": report.get("summary", {}).get("dma_vram_data_write_event_count", 0),
        "vram_byte_addresses_reconstructed": report.get("summary", {}).get("vram_byte_addresses_reconstructed", 0),
        "vram_unlocated_write_event_count": report.get("summary", {}).get("vram_unlocated_write_event_count", 0),
        "vram_write_trace_status": report.get("vram_write_trace_status"),
        "flag_transition_count": len(report.get("flag_transitions", [])),
        "event_dropped": report.get("event_dropped", 0),
        "event_poll_count": report.get("event_poll_count", 0),
        "event_ring_high_water": report.get("event_ring_high_water", 0),
        "failure": report.get("failure"),
        "report": str(args.out),
    }, ensure_ascii=False))
    return 0 if report["probe_status"] == "completed_natural_worldmap_flag_trace" else 2


if __name__ == "__main__":
    raise SystemExit(main())
