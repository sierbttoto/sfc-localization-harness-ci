#!/usr/bin/env python3
"""Unit tests for Mesen2-Diz asynchronous frame synchronization."""
from __future__ import annotations

import importlib.util
import socket
import unittest
from unittest.mock import Mock, patch
from pathlib import Path
from typing import Any

SCRIPT = Path(__file__).with_name("mesen2_diz_worldmap_flag_trace.py")
SPEC = importlib.util.spec_from_file_location("mesen2_diz_worldmap_flag_trace", SCRIPT)
if SPEC is None or SPEC.loader is None:
    raise RuntimeError(f"Unable to import {SCRIPT}")
MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)
TraceRunner = MODULE.TraceRunner
select_vram_data_port_write_events = MODULE.select_vram_data_port_write_events
select_dma_queue_buffer_write_events = MODULE.select_dma_queue_buffer_write_events
select_map_resource_exec_events = MODULE.select_map_resource_exec_events
select_dma_queue_buffer_read_events = MODULE.select_dma_queue_buffer_read_events
select_map_resource_data_read_events = MODULE.select_map_resource_data_read_events
select_resource_interval_access_events = MODULE.select_resource_interval_access_events
reconstruct_channel0_dma_launches = MODULE.reconstruct_channel0_dma_launches
reconstruct_vram_data_write_analysis = MODULE.reconstruct_vram_data_write_analysis


class FakeIpcClient:
    def __init__(self, *, advance_steps: bool = True, poll_batches: list[dict[str, Any]] | None = None) -> None:
        self.poll_batches = list(poll_batches or [])
        self.frame = 90
        self.paused = True
        self.advance_steps = advance_steps
        self.pc = "A899"
        self.cycle_count = 12000
        self.reset_pending = False
        self.reset_ready = False
        self.resume_after_reset = False
        self.commands: list[str] = []

    def command(self, name: str, **arguments: Any) -> dict[str, Any]:
        self.commands.append(name)
        data: dict[str, Any] = {}
        if name == "powerCycle":
            # Like Mesen2-Diz, powerCycle only queues a reset. The emulated
            # machine reaches the reset vector asynchronously after a later
            # status poll; an early resume must not beat the queued reset.
            self.reset_pending = True
            self.reset_ready = False
        elif name == "resume":
            self.resume_after_reset = self.reset_ready
            # A resume during normal stepping must unpause immediately.
            # Only suppress it while an asynchronous power-cycle is pending;
            # the boot test then waits for the reset signature before resume.
            if not self.reset_pending or self.reset_ready:
                self.paused = False
        elif name == "waitForEvent":
            self.frame += 1
            self.pc = "A89C"
            self.cycle_count = 341 * 262
            self.paused = False
            data = {"triggered": True, "event": arguments["event"], "timedOut": False}
        elif name == "pause":
            self.paused = True
        elif name == "isPaused":
            data = {"paused": self.paused}
        elif name == "getStatus":
            if self.reset_pending and not self.reset_ready:
                self.reset_ready = True
                self.frame = 0
                self.paused = True
                self.pc = "8000"
                self.cycle_count = 0
            data = {
                "romLoaded": True, "paused": self.paused,
                "cpuState": {"pc": self.pc},
            }
        elif name == "getCpuState":
            data = {"pc": self.pc, "cycleCount": self.cycle_count}
        elif name == "getPpuState":
            if not self.paused:
                self.frame += 1
                self.pc = "A89C"
                self.cycle_count += 341 * 262
            data = {
                "frameCount": self.frame, "scanline": 0, "cycle": 0,
                "forcedBlank": self.frame == 0,
            }
        elif name == "getTimingInfo":
            data = {"frameCount": self.frame}
        elif name == "step":
            if self.advance_steps:
                self.frame += int(arguments["count"])
                self.cycle_count += int(arguments["count"]) * 341 * 262
            self.paused = True
            data = {
                "cpuType": "Snes", "count": arguments["count"],
                "stepType": arguments["stepType"],
            }
        elif name == "pollMemoryEvents":
            data = self.poll_batches.pop(0) if self.poll_batches else {"events": [], "dropped": 0, "count": 0, "highWater": 0}
        elif name == "getBreakpoints":
            data = {"breakpoints": []}
        elif name == "getBgState":
            data = {"layers": []}
        elif name == "getDmaState":
            data = {"channels": []}
        elif name == "getVram":
            data = {"bytes": [0] * 65536, "wordAddress": 0, "wordCount": 32768}
        elif name == "getOam":
            data = {"raw": [0] * 544, "oamMode": 0, "sprites": []}
        elif name == "readMemory":
            address = int(str(arguments.get("address", "0")).replace("0x", ""), 16)
            length = int(arguments.get("length", 0))
            data = {"bytes": [(address + i) & 0xFF for i in range(length)]}
        else:
            data = {}
        return {"success": True, "data": data}


class OriginalBg1AuditTests(unittest.TestCase):
    def test_channel0_dma_launch_reconstruction_reports_source_vram_and_length(self) -> None:
        events = [
            {"address": "$002115", "value": "80", "opType": "Write", "masterClock": 1},
            {"address": "$002116", "value": "00", "opType": "Write", "masterClock": 2},
            {"address": "$002117", "value": "3C", "opType": "Write", "masterClock": 3},
            {"address": "$004300", "value": "01", "opType": "Write", "masterClock": 4},
            {"address": "$004301", "value": "18", "opType": "Write", "masterClock": 5},
            {"address": "$004302", "value": "00", "opType": "Write", "masterClock": 6},
            {"address": "$004303", "value": "18", "opType": "Write", "masterClock": 7},
            {"address": "$004304", "value": "7F", "opType": "Write", "masterClock": 8},
            {"address": "$004305", "value": "00", "opType": "Write", "masterClock": 9},
            {"address": "$004306", "value": "0C", "opType": "Write", "masterClock": 10},
            {"address": "$00420B", "value": "01", "opType": "Write", "masterClock": 11,
             "frame_after_step_chunk": 120, "scene": "natural_world_map_open"},
        ]
        result = reconstruct_channel0_dma_launches(events)
        self.assertEqual(result["channel0_launch_count"], 1)
        self.assertEqual(result["channel0_vram_data_launch_count"], 1)
        launch = result["launches"][0]
        self.assertEqual(launch["source_address"], "$7F1800")
        self.assertEqual(launch["source_bank"], 0x7F)
        self.assertEqual(launch["bbus_port"], "$2118")
        self.assertEqual(launch["vmain"], 0x80)
        self.assertEqual(launch["vmadd_word"], 0x3C00)
        self.assertEqual(launch["remapped_vmadd_word"], 0x3C00)
        self.assertEqual(launch["vram_start_byte"], "0x7800")
        self.assertEqual(launch["length_bytes"], 0x0C00)
        self.assertEqual(launch["scene"], "natural_world_map_open")

    def test_channel0_dma_launch_reconstruction_handles_alternate_bank_and_second_vram_range(self) -> None:
        events = [
            {"address": "$2115", "value": "80", "opType": "Write"},
            {"address": "$2116", "value": "C0", "opType": "Write"},
            {"address": "$2117", "value": "34", "opType": "Write"},
            {"address": "$4300", "value": "01", "opType": "Write"},
            {"address": "$4301", "value": "18", "opType": "Write"},
            {"address": "$4302", "value": "80", "opType": "Write"},
            {"address": "$4303", "value": "81", "opType": "Write"},
            {"address": "$4304", "value": "7E", "opType": "Write"},
            {"address": "$4305", "value": "80", "opType": "Write"},
            {"address": "$4306", "value": "06", "opType": "Write"},
            {"address": "$420B", "value": "01", "opType": "Write"},
        ]
        launch = reconstruct_channel0_dma_launches(events)["launches"][0]
        self.assertEqual(launch["source_address"], "$7E8180")
        self.assertEqual(launch["bbus_port"], "$2118")
        self.assertEqual(launch["vmadd_word"], 0x34C0)
        self.assertEqual(launch["vram_start_byte"], "0x6980")
        self.assertEqual(launch["length_bytes"], 0x0680)

    def test_original_bg1_audit_watch_ranges_cover_descriptor_tables_queue_and_appended_wram(self) -> None:
        ranges = MODULE.ALL_WATCH_RANGES
        self.assertIn(
            {"start": "$00C4E0", "end": "$00C520", "ops": ["read"], "sampleRate": 1},
            ranges,
        )
        self.assertIn(
            {"start": "$7F35A8", "end": "$7F4647",
             "ops": ["read", "write", "dmaread", "dmawrite"], "sampleRate": 1},
            ranges,
        )
        self.assertIn(
            {"start": "$7F2BB0", "end": "$7F35A7",
             "ops": ["read", "write", "dmaread", "dmawrite"], "sampleRate": 1},
            ranges,
        )
        self.assertIn(
            {"start": "$7E0120", "end": "$7E021F", "ops": ["read"], "sampleRate": 1},
            ranges,
        )
        self.assertIn(
            {"start": "$008F01", "end": "$00900D",
             "ops": ["exec", "execoperand"], "sampleRate": 1},
            ranges,
        )
        self.assertIn("$7F35A8", MODULE.ALLOWED_WRAM_ADDRESSES)
        self.assertIn("$7F2BB0", MODULE.ALLOWED_WRAM_ADDRESSES)

    def test_queue_read_selector_keeps_only_descriptor_queue_reads(self) -> None:
        events = [
            {"address": "$7E0120", "opType": "Read"},
            {"address": "$800121", "opType": "Read"},
            {"address": "$7E021F", "opType": "Read"},
            {"address": "$7E0220", "opType": "Read"},
            {"address": "$7E0120", "opType": "Write"},
            {"address": "$004300", "opType": "Read"},
        ]
        self.assertEqual(
            [item["address"] for item in select_dma_queue_buffer_read_events(events)],
            ["$7E0120", "$800121", "$7E021F"],
        )

    def test_map_descriptor_table_read_selector_captures_c501_and_c50b_area(self) -> None:
        events = [
            {"address": "$80C4F7", "opType": "Read"},
            {"address": "$80C501", "opType": "Read"},
            {"address": "$80C50B", "opType": "Read"},
            {"address": "$80C521", "opType": "Read"},
            {"address": "$80C501", "opType": "ExecOpCode"},
            {"address": "$7FC501", "opType": "Read"},
        ]
        self.assertEqual(
            [item["address"] for item in select_map_resource_data_read_events(events)],
            ["$80C4F7", "$80C501", "$80C50B"],
        )

    def test_resource_interval_access_selector_requires_bank7f_and_exact_bounds(self) -> None:
        events = [
            {"address": "$7F35A8", "opType": "Write"},
            {"address": "$7F4647", "opType": "DmaRead"},
            {"address": "$7F4648", "opType": "Write"},
            {"address": "$7E35A8", "opType": "Read"},
            {"address": "$7F35A7", "opType": "Read"},
            {"address": "$7F3788", "opType": "Read"},
        ]
        selected = select_resource_interval_access_events(events, 0x35A8, 0x4647)
        self.assertEqual(
            [(item["address"], item["opType"]) for item in selected],
            [("$7F35A8", "Write"), ("$7F4647", "DmaRead"), ("$7F3788", "Read")],
        )

class MesenFrameSynchronizationTests(unittest.TestCase):
    def test_memory_watch_ring_validation_accepts_actual_ipc_data_shape(self) -> None:
        response = {"success": True, "data": {"size": 1 << 20}}
        self.assertEqual(
            MODULE.validate_memory_watch_ring_size(response, 1 << 20),
            {"requested_size": 1 << 20, "actual_size": 1 << 20},
        )

    def test_memory_watch_ring_validation_rejects_too_small_ring(self) -> None:
        response = {"success": True, "data": {"size": 65536}}
        with self.assertRaisesRegex(RuntimeError, "smaller than requested"):
            MODULE.validate_memory_watch_ring_size(response, 1 << 20)

    def test_memory_watch_ring_validation_rejects_missing_size(self) -> None:
        with self.assertRaisesRegex(RuntimeError, "smaller than requested"):
            MODULE.validate_memory_watch_ring_size({"success": True, "data": {}}, 1 << 20)

    def test_breakpoint_and_dma_commands_are_read_only_allowlisted(self) -> None:
        self.assertIn("getBreakpoints", MODULE.ALLOWED_COMMANDS)
        self.assertIn("getDmaState", MODULE.ALLOWED_COMMANDS)
        self.assertIn("getOam", MODULE.ALLOWED_COMMANDS)
        client = FakeIpcClient()
        runner = TraceRunner(client, frame_chunk=3)
        breakpoints = runner.call("getBreakpoints", cpuType="Snes")
        self.assertEqual(breakpoints["data"]["breakpoints"], [])
        oam = runner.call("getOam")
        self.assertEqual(len(oam["data"]["raw"]), 544)

    def test_overview_map_atlas_probe_oam_filter_is_not_cjk_font_filter(self) -> None:
        sprites = [
            {"index": 0, "tile": "0EA"},
            {"index": 1, "tile": "0EB"},
            {"index": 2, "tile": "0F7"},
            {"index": 3, "tile": "0FA"},
            {"index": 4, "tile": "0FF"},
            {"index": 5, "tile": "100"},
            {"index": 6, "tile": "11F"},
            {"index": 7, "tile": "120"},
            {"index": 8, "tile": "17A"},
            {"index": 9, "tile": "17B"},
            {"index": 10, "tile": "$0F8"},
            {"index": 11, "tile": "not-hex"},
        ]
        atlas_probe = MODULE.select_overview_map_atlas_probe_oam_sprites(sprites)
        cjk_numeric = MODULE.select_translated_cjk_font_numeric_oam_matches(sprites)
        self.assertEqual(
            [(item["index"], item["tile_index"]) for item in atlas_probe],
            [(1, 0x0EB), (2, 0x0F7), (3, 0x0FA), (4, 0x0FF),
             (5, 0x100), (6, 0x11F), (10, 0x0F8)],
        )
        self.assertEqual(
            [(item["index"], item["tile_index"]) for item in cjk_numeric],
            [(5, 0x100), (6, 0x11F), (7, 0x120), (8, 0x17A)],
        )
        self.assertNotIn(9, [item["index"] for item in cjk_numeric])
        self.assertIn(
            "Numeric overlap alone is not a glyph match",
            MODULE.select_translated_cjk_font_numeric_oam_matches.__doc__,
        )


    def test_dma_queue_buffer_watches_cover_bank_7e_and_bank_80_mirrors(self) -> None:
        ranges = MODULE.DMA_QUEUE_BUFFER_WATCH_RANGES
        self.assertIn(
            {"start": "$7E0120", "end": "$7E021F", "ops": ["write"], "sampleRate": 1},
            ranges,
        )
        self.assertIn(
            {"start": "$800120", "end": "$80021F", "ops": ["write"], "sampleRate": 1},
            ranges,
        )
        self.assertTrue(all(item in MODULE.ALL_WATCH_RANGES for item in ranges))

    def test_dma_queue_buffer_filter_keeps_only_writes_in_queue_window(self) -> None:
        events = [
            {"address": "$7E0120", "value": "80", "opType": "Write"},
            {"address": "$800121", "value": "E8", "opType": "Write"},
            {"address": "$7E021F", "value": "00", "opType": "Write"},
            {"address": "$7E0220", "value": "AA", "opType": "Write"},
            {"address": "$7E0120", "value": "80", "opType": "Read"},
            {"address": "$004300", "value": "01", "opType": "Write"},
        ]
        selected = select_dma_queue_buffer_write_events(events)
        self.assertEqual([item["address"] for item in selected], [
            "$7E0120", "$800121", "$7E021F",
        ])

    def test_map_resource_exec_watches_cover_loader_and_wrapper(self) -> None:
        expected = [
            {"start": "$00C4E0", "end": "$00C643", "ops": ["exec", "execoperand"], "sampleRate": 1},
            {"start": "$00C860", "end": "$00C87F", "ops": ["exec", "execoperand"], "sampleRate": 1},
            {"start": "$00EB00", "end": "$00EB26", "ops": ["exec", "execoperand"], "sampleRate": 1},
            {"start": "$008F01", "end": "$00900D", "ops": ["exec", "execoperand"], "sampleRate": 1},
        ]
        for item in expected:
            self.assertIn(item, MODULE.MAP_RESOURCE_EXEC_WATCH_RANGES)
            self.assertIn(item, MODULE.ALL_WATCH_RANGES)

    def test_map_resource_exec_filter_keeps_only_loader_and_wrapper_execution(self) -> None:
        events = [
            {"address": "$80C620", "opType": "ExecOpCode"},
            {"address": "$80C62A", "opType": "ExecOperand"},
            {"address": "$80EB00", "opType": "ExecOpCode"},
            {"address": "$00C501", "opType": "ExecOpCode"},
            {"address": "$80C860", "opType": "ExecOpCode"},
            {"address": "$00EB00", "opType": "ExecOpCode"},
            {"address": "$80C644", "opType": "ExecOpCode"},
            {"address": "$80C87F", "opType": "ExecOpCode"},
            {"address": "$808F01", "opType": "ExecOpCode"},
            {"address": "$80900D", "opType": "ExecOperand"},
            {"address": "$7EC620", "opType": "ExecOpCode"},
            {"address": "$80C620", "opType": "Write"},
            {"address": "$80EB27", "opType": "ExecOpCode"},
        ]
        selected = select_map_resource_exec_events(events)
        self.assertEqual([item["address"] for item in selected], [
            "$80C620", "$80C62A", "$80EB00",
            "$00C501", "$80C860", "$00EB00",
            "$80C87F", "$808F01", "$80900D", "$7EC620",
        ])

    def test_map_resource_exec_summary_counts_exact_cpu_addresses(self) -> None:
        events = [
            {"address": "$80C620", "opType": "ExecOpCode"},
            {"address": "$80C620", "opType": "ExecOpCode"},
            {"address": "$80EB00", "opType": "ExecOpCode"},
            {"address": "$00C620", "opType": "ExecOpCode"},
        ]
        summary = MODULE.summarize_map_resource_exec_events(events)
        self.assertEqual(summary["event_count"], 4)
        self.assertEqual(summary["unique_pc_count"], 3)
        self.assertEqual(summary["pc_counts"], {"$00:C620": 1, "$80:C620": 2, "$80:EB00": 1})

    def test_dma_register_watch_ranges_cover_launch_channel_vram_address_and_data(self) -> None:
        ranges = MODULE.ALL_WATCH_RANGES
        self.assertIn(
            {"start": "$00420B", "end": "$00420B", "ops": ["write"], "sampleRate": 1},
            ranges,
        )
        self.assertIn(
            {"start": "$004300", "end": "$00437A", "ops": ["write"], "sampleRate": 1},
            ranges,
        )
        self.assertIn(
            {"start": "$002115", "end": "$002119", "ops": ["write"], "sampleRate": 1},
            ranges,
        )
        self.assertIn(
            {"start": "$002118", "end": "$002119", "ops": ["dmawrite"], "sampleRate": 1},
            ranges,
        )
        self.assertIn("setMemoryWatchRingSize", MODULE.ALLOWED_COMMANDS)
        self.assertEqual(MODULE.MEMORY_WATCH_RING_SIZE, 1 << 20)
        self.assertEqual(MODULE.MEMORY_WATCH_POLL_BATCH_SIZE, 4096)
        self.assertIn(
            {"start": "$7E1CB0", "end": "$7E1CB5", "ops": ["write"], "sampleRate": 1},
            ranges,
        )
        for expected in MODULE.PPU_LAYOUT_REGISTER_WATCH_RANGES:
            self.assertIn(expected, ranges)
        self.assertIn("$7F1E00", MODULE.ALLOWED_WRAM_ADDRESSES)

    def test_poll_events_drains_all_full_batches_and_records_ring_pressure(self) -> None:
        batches = [
            {"events": [{"address": "$002118", "opType": "DmaWrite"}] * 4096,
             "dropped": 0, "count": 4096, "highWater": 4096},
            {"events": [{"address": "$002119", "opType": "DmaWrite"}] * 2,
             "dropped": 0, "count": 2, "highWater": 4096},
        ]
        client = FakeIpcClient(poll_batches=batches)
        runner = TraceRunner(client, frame_chunk=3)
        runner.poll_events()
        self.assertEqual(len(runner.events), 4098)
        self.assertEqual(runner.event_poll_count, 2)
        self.assertEqual(runner.event_ring_high_water, 4096)
        self.assertEqual(runner.event_dropped, 0)

    def test_dma_vram_port_watch_captures_only_dmawrite_to_2118_2119(self) -> None:
        events = [
            {"address": "$002118", "value": "34", "opType": "DmaWrite"},
            {"address": "$002119", "value": "12", "opType": "DmaWrite"},
            {"address": "$002118", "value": "56", "opType": "Write"},
            {"address": "$002118", "value": "78", "opType": "DmaRead"},
            {"address": "$002117", "value": "10", "opType": "DmaWrite"},
            {"address": "$004300", "value": "01", "opType": "DmaWrite"},
        ]
        selected = select_vram_data_port_write_events(events)
        self.assertEqual(
            [(item["address"], item["opType"]) for item in selected],
            [("$002118", "DmaWrite"), ("$002119", "DmaWrite"), ("$002118", "Write")],
        )

    def test_vram_dma_write_destinations_follow_vmain_vmadd_and_ports(self) -> None:
        events = [
            {"masterClock": 1, "address": "$002115", "value": "80", "opType": "Write"},
            {"masterClock": 2, "address": "$002116", "value": "00", "opType": "Write"},
            {"masterClock": 3, "address": "$002117", "value": "10", "opType": "Write"},
            {"masterClock": 4, "address": "$002118", "value": "AA", "opType": "DmaWrite", "scene": "map"},
            {"masterClock": 5, "address": "$002119", "value": "BB", "opType": "DmaWrite", "scene": "map"},
            {"masterClock": 6, "address": "$002118", "value": "CC", "opType": "DmaWrite", "scene": "map"},
        ]
        result = reconstruct_vram_data_write_analysis(events)
        self.assertEqual(result["status"], "complete")
        self.assertEqual(result["dma_vram_data_write_event_count"], 3)
        self.assertEqual(result["unique_vram_byte_addresses_written"], 3)
        ranges = result["scene_summaries"]["map"]["dma_write_ranges"]
        self.assertEqual(ranges, [{"start": "0x2000", "end_exclusive": "0x2003", "length_bytes": 3}])

    def test_vram_dma_write_address_updates_when_low_port_is_increment_port(self) -> None:
        events = [
            {"masterClock": 1, "address": "$002115", "value": "00", "opType": "Write"},
            {"masterClock": 2, "address": "$002116", "value": "00", "opType": "Write"},
            {"masterClock": 3, "address": "$002117", "value": "20", "opType": "Write"},
            {"masterClock": 4, "address": "$002118", "value": "A1", "opType": "DmaWrite"},
            {"masterClock": 5, "address": "$002119", "value": "B2", "opType": "DmaWrite"},
            {"masterClock": 6, "address": "$002118", "value": "C3", "opType": "DmaWrite"},
        ]
        result = reconstruct_vram_data_write_analysis(events)
        ranges = result["scene_summaries"]["unknown"]["dma_write_ranges"]
        self.assertEqual(
            ranges,
            [
                {"start": "0x4000", "end_exclusive": "0x4001", "length_bytes": 1},
                {"start": "0x4002", "end_exclusive": "0x4004", "length_bytes": 2},
            ],
        )

    def test_vram_dma_write_missing_initial_register_state_is_not_guessed(self) -> None:
        events = [
            {"masterClock": 1, "address": "$002118", "value": "AA", "opType": "DmaWrite"},
        ]
        result = reconstruct_vram_data_write_analysis(events)
        self.assertEqual(result["status"], "partial_unlocated_vram_data_writes")
        self.assertEqual(result["unlocated_event_count"], 1)
        self.assertEqual(result["located_event_count"], 0)

    def test_vmain_remap_modes_match_snes_bit_permutations(self) -> None:
        remap = MODULE.remap_snes_vram_word_address
        # VMAIN bits 2-3 select no remap, 8-bit, 9-bit and 10-bit rotations.
        self.assertEqual(remap(0x0620, 0x00), 0x0620)
        self.assertEqual(remap(0x0620, 0x04), 0x0601)
        self.assertEqual(remap(0x063F, 0x04), 0x06F9)
        self.assertEqual(remap(0x07E0, 0x04), 0x0707)
        self.assertEqual(remap(0x0620, 0x08), 0x0700)
        self.assertEqual(remap(0x01C0, 0x08), 0x0007)
        self.assertEqual(remap(0x0620, 0x0C), 0x0504)
        self.assertEqual(remap(0x0380, 0x0C), 0x0007)

    def test_vmain_remap_preserves_high_bits_for_all_translation_sizes(self) -> None:
        remap = MODULE.remap_snes_vram_word_address
        for mode_bits, address_window in ((0x04, 8), (0x08, 9), (0x0C, 10)):
            high_mask = 0x7FFF & ~((1 << address_window) - 1)
            for high in (0, 1, 0x12, 0x3F, 0x7F):
                vmadd = ((high << address_window) | 0x2D) & 0x7FFF
                self.assertEqual(
                    remap(vmadd, mode_bits) & high_mask,
                    vmadd & high_mask,
                )

    def test_vram_dma_writes_with_vmain_mode1_map_to_remapped_byte_address(self) -> None:
        events = [
            {"masterClock": 1, "address": "$002115", "value": "86", "opType": "Write"},
            {"masterClock": 2, "address": "$002116", "value": "20", "opType": "Write"},
            {"masterClock": 3, "address": "$002117", "value": "06", "opType": "Write"},
            {"masterClock": 4, "address": "$002118", "value": "AA", "opType": "DmaWrite"},
            {"masterClock": 5, "address": "$002119", "value": "BB", "opType": "DmaWrite"},
        ]
        result = reconstruct_vram_data_write_analysis(events)
        self.assertEqual(result["status"], "complete")
        self.assertEqual(result["unsupported_remap_event_count"], 0)
        self.assertEqual(result["located_event_count"], 2)
        writes = result["scene_summaries"]["unknown"]["dma_write_ranges"]
        self.assertEqual(writes, [{"start": "0x0C02", "end_exclusive": "0x0C04", "length_bytes": 2}])

    def test_vram_dma_write_vmain_mode2_uses_remapped_byte_address(self) -> None:
        # Mode 2 permutes the low 9 VMADD bits. This address exercises both
        # the 3-bit row field and 6-bit column field while preserving high bits.
        events = [
            {"masterClock": 1, "address": "$002115", "value": "88", "opType": "Write"},
            {"masterClock": 2, "address": "$002116", "value": "D5", "opType": "Write"},
            {"masterClock": 3, "address": "$002117", "value": "12", "opType": "Write"},
            {"masterClock": 4, "address": "$002118", "value": "AA", "opType": "DmaWrite"},
        ]
        self.assertEqual(MODULE.remap_snes_vram_word_address(0x12D5, 0x88), 0x12AB)
        result = reconstruct_vram_data_write_analysis(events)
        self.assertEqual(result["status"], "complete")
        self.assertEqual(result["unsupported_remap_event_count"], 0)
        self.assertEqual(result["unlocated_event_count"], 0)
        self.assertEqual(result["located_event_count"], 1)
        self.assertEqual(
            result["scene_summaries"]["unknown"]["dma_write_ranges"],
            [{"start": "0x2556", "end_exclusive": "0x2557", "length_bytes": 1}],
        )

    def test_dma_register_event_filter_keeps_only_relevant_register_writes(self) -> None:
        events = [
            {"address": "$00420B", "value": "01"},   # DMA launch mask
            {"address": "0x004300", "value": "01"}, # channel 0 mode
            {"address": "004370", "value": "18"},   # channel 7 B-bus register
            {"address": "$002116", "value": "00"},  # VRAM address low
            {"address": "$002118", "value": "34"},  # VRAM data low (direct CPU write)
            {"address": "$002119", "value": "12"},  # VRAM data high (direct CPU write)
            {"address": "80:420B", "value": "02"},  # mirrored DMA launch register
            {"address": "$7E1CB1", "value": "01"},  # map flag, not DMA
            {"address": "$00421B", "value": "01"},  # unrelated register
            {"address": "not-hex", "value": "00"},
        ]
        selected = MODULE.select_dma_register_write_events(events)
        self.assertEqual(
            [item["address"] for item in selected],
            ["$00420B", "0x004300", "004370", "$002116", "$002118", "$002119", "80:420B"],
        )
        self.assertIs(selected[0], events[0])
        ppu_events = [
            {"address": "$002101"}, {"address": "$002107"}, {"address": "$00210C"},
            {"address": "$00212C"}, {"address": "$002131"},
        ]
        selected_ppu = MODULE.select_ppu_layout_register_write_events(ppu_events)
        self.assertEqual([item["address"] for item in selected_ppu], [
            "$002101", "$002107", "$00210C", "$00212C", "$002131",
        ])
        self.assertEqual(MODULE.select_dma_register_write_events(ppu_events), [])

    def test_wram_bank_7f_read_uses_second_64k_of_snes_work_ram(self) -> None:
        client = FakeIpcClient()
        runner = TraceRunner(client, frame_chunk=3)
        result = runner.read_wram("$7F1E00", 0x100)
        command = next(item for item in runner.commands if item["command"] == "readMemory")
        self.assertEqual(command["response"]["data"]["bytes"][0], 0x00)
        self.assertEqual(command["response"]["data"]["bytes"][1], 0x01)
        self.assertEqual(command["response"]["data"]["bytes"][0xFF], 0xFF)
        self.assertEqual(result["address"], "$7F1E00")
        self.assertEqual(result["width"], 0x100)

    def test_mode1_bg_depths_use_snes_hardware_table_and_tm_ts_masks(self) -> None:
        raw = {
            "bgMode": 1,
            "mainScreenLayers": 0x13,
            "subScreenLayers": 0x04,
            "layers": [
                {"layer": 1, "bpp": 4, "enabled": True, "mainScreen": True, "subScreen": False,
                 "charBaseAddress": "0000", "mapBaseAddress": "4000"},
                {"layer": 2, "bpp": 2, "enabled": True, "mainScreen": True, "subScreen": False,
                 "charBaseAddress": "0000", "mapBaseAddress": "4400"},
                {"layer": 3, "bpp": 0, "enabled": False, "mainScreen": False, "subScreen": False,
                 "charBaseAddress": "6000", "mapBaseAddress": "5000"},
                {"layer": 4, "bpp": 0, "enabled": False, "mainScreen": False, "subScreen": False,
                 "charBaseAddress": "0000", "mapBaseAddress": "0000"},
            ],
        }
        normalized = MODULE.normalize_snes_bg_state(raw)
        self.assertEqual(normalized["hardware_bpp_by_layer"], [4, 4, 2, 0])
        self.assertTrue(normalized["layers"][0]["main_screen_enabled_from_tm_mask"])
        self.assertTrue(normalized["layers"][1]["main_screen_enabled_from_tm_mask"])
        self.assertTrue(normalized["layers"][2]["sub_screen_enabled_from_ts_mask"])
        self.assertEqual(
            [item["layer"] for item in normalized["raw_ipc_metadata_mismatches"]],
            [2, 3],
        )

    def test_ppu_register_capture_reads_bgmodes_tm_ts_and_color_math(self) -> None:
        client = FakeIpcClient()
        runner = TraceRunner(client, frame_chunk=3)
        registers = runner.capture_ppu_registers()
        self.assertEqual(registers["bg_mode_and_tilemap_bases"]["registers"]["BGMODE"], 0x05)
        self.assertEqual(
            registers["main_sub_screen_enable"]["registers"],
            {"TM": 0x2C, "TS": 0x2D},
        )
        self.assertEqual(
            registers["color_math"]["registers"],
            {"CGWSEL": 0x30, "CGADSUB": 0x31},
        )
        self.assertEqual(client.commands.count("readMemory"), 5)

    def test_live_ppu_layout_capture_includes_dma_and_full_vram(self) -> None:
        client = FakeIpcClient()
        runner = TraceRunner(client, frame_chunk=3)
        runner.capture_ppu_layout("natural_world_map_open", {})
        capture = runner.ppu_layout_captures[0]
        self.assertEqual(capture["dma_state"], {"channels": []})
        self.assertEqual(capture["resource_source_buffer_readback"]["address"], "$7F1E00")
        self.assertEqual(capture["resource_source_buffer_readback"]["length"], 0x100)
        self.assertEqual(len(capture["resource_source_buffer_readback"]["hex"]), 0x200)
        self.assertEqual(capture["original_resource_tail_readback"]["address"], "$7F2BB0")
        self.assertEqual(capture["original_resource_tail_readback"]["length"], 0x0DF8)
        self.assertEqual(capture["proposed_append_buffer_readback"]["address"], "$7F35A8")
        self.assertEqual(capture["proposed_append_buffer_readback"]["length"], 0x10A0)
        self.assertEqual(capture["proposed_append_buffer_readback"]["end_inclusive"], "$7F4647")
        self.assertEqual(len(capture["proposed_append_buffer_readback"]["hex"]), 0x2140)
        self.assertEqual(capture["vram_word_count"], 32768)
        self.assertEqual(len(capture["vram_bytes"]), 65536)
        self.assertEqual(len(capture["oam_state"]["raw"]), 544)
        self.assertEqual(
            capture["oam_tile_id_analysis"]["overview_map_atlas_probe_range"]["numeric_oam_match_count"],
            0,
        )
        self.assertEqual(
            capture["oam_tile_id_analysis"]["translated_cjk_font_numeric_range"]["numeric_oam_match_count"],
            0,
        )
        self.assertNotIn("candidate_glyph_sprite_count", capture)
        self.assertNotIn("capture_error", capture)

    def test_power_cycle_waits_for_live_cpu_and_ppu(self) -> None:
        client = FakeIpcClient()
        runner = TraceRunner(client, frame_chunk=300)
        snapshot = runner.boot_after_power_cycle()
        self.assertEqual(snapshot["cpu_state"]["pc"], "A89C")
        self.assertGreater(snapshot["cpu_state"]["cycleCount"], 0)
        self.assertGreater(snapshot["ppu_state"]["frameCount"], 0)
        self.assertIn("resume", client.commands)
        self.assertTrue(client.resume_after_reset)
        self.assertLess(client.commands.index("powerCycle"), client.commands.index("resume"))
        self.assertGreaterEqual(client.commands.index("resume"), client.commands.index("getTimingInfo"))
        self.assertGreaterEqual(client.commands.count("getPpuState"), 2)
        self.assertGreaterEqual(client.commands.count("getCpuState"), 2)
        self.assertGreaterEqual(client.commands.count("getTimingInfo"), 2)

    def test_step_frames_resumes_before_each_repeated_ppu_step(self) -> None:
        client = FakeIpcClient()
        runner = TraceRunner(client, frame_chunk=3, step_timeout_seconds=0.2)
        runner.last_ppu_frame_count = client.frame
        runner.step_frames(7)
        self.assertEqual(runner.frame_count, 7)
        self.assertEqual(runner.frame_sync_overhead, 3)
        # The fake emulator advances one live frame between resume and the
        # pre-step PPU snapshot for each chunk; those frames are excluded from
        # the requested step total but retained in the live frame baseline.
        self.assertEqual(runner.last_ppu_frame_count, 100)
        self.assertEqual(client.commands.count("step"), 3)
        self.assertEqual(client.commands.count("resume"), 3)
        last_step = -1
        for index, command in enumerate(client.commands):
            if command == "step":
                last_resume = max(
                    (position for position, name in enumerate(client.commands[:index]) if name == "resume"),
                    default=-1,
                )
                self.assertGreater(last_resume, last_step)
                last_step = index
        self.assertEqual(client.commands.count("isPaused"), 9)

    def test_step_frames_fails_when_emulator_does_not_advance(self) -> None:
        client = FakeIpcClient(advance_steps=False)
        runner = TraceRunner(client, frame_chunk=2, step_timeout_seconds=0.03)
        runner.last_ppu_frame_count = client.frame
        with self.assertRaisesRegex(TimeoutError, "did not complete within the expected frame window"):
            runner.step_frames(2)
        self.assertEqual(runner.frame_count, 0)

    def test_frame_delta_handles_counter_wrap(self) -> None:
        self.assertEqual(TraceRunner._frame_delta(0xFFFFFFFE, 1), 3)


class IpcTransportTimeoutTests(unittest.TestCase):
    def test_connect_sets_socket_timeout_before_creating_stream(self) -> None:
        stream = Mock()
        stream.readline.side_effect = socket.timeout("read timed out")
        fake_socket = Mock()
        fake_socket.makefile.return_value = stream
        transport = MODULE.IpcTransport("unit-test", timeout_seconds=3)

        with patch("socket.socket", return_value=fake_socket):
            transport.connect()

        fake_socket.connect.assert_called_once_with(transport.pipe_path)
        fake_socket.settimeout.assert_called_once_with(3)
        with self.assertRaisesRegex(TimeoutError, "IPC response timed out.*3s"):
            transport.command("getStatus")

        stream.close.assert_not_called()
        transport.close()
        stream.close.assert_called_once()
        fake_socket.close.assert_called_once()


if __name__ == "__main__":
    unittest.main(verbosity=2)
