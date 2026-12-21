#!/usr/bin/env python3
"""Unit tests for Mesen2-Diz asynchronous frame synchronization."""
from __future__ import annotations

import importlib.util
import unittest
from pathlib import Path
from typing import Any

SCRIPT = Path(__file__).with_name("mesen2_diz_worldmap_flag_trace.py")
SPEC = importlib.util.spec_from_file_location("mesen2_diz_worldmap_flag_trace", SCRIPT)
if SPEC is None or SPEC.loader is None:
    raise RuntimeError(f"Unable to import {SCRIPT}")
MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)
TraceRunner = MODULE.TraceRunner


class FakeIpcClient:
    def __init__(self, *, advance_steps: bool = True) -> None:
        self.frame = 90
        self.paused = True
        self.advance_steps = advance_steps
        self.pc = "0000"
        self.cycle_count = 0
        self.commands: list[str] = []

    def command(self, name: str, **arguments: Any) -> dict[str, Any]:
        self.commands.append(name)
        data: dict[str, Any] = {}
        if name == "powerCycle":
            self.frame = 0
            self.paused = True
            self.pc = "0000"
            self.cycle_count = 0
        elif name == "resume":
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
            data = {"frameCount": self.frame, "scanline": 0, "cycle": 0}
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
            data = {"events": [], "dropped": 0, "count": 0}
        else:
            data = {}
        return {"success": True, "data": data}


class MesenFrameSynchronizationTests(unittest.TestCase):
    def test_power_cycle_waits_for_live_cpu_and_ppu(self) -> None:
        client = FakeIpcClient()
        runner = TraceRunner(client, frame_chunk=300)
        snapshot = runner.boot_after_power_cycle()
        self.assertEqual(snapshot["cpu_state"]["pc"], "A89C")
        self.assertGreater(snapshot["cpu_state"]["cycleCount"], 0)
        self.assertGreater(snapshot["ppu_state"]["frameCount"], 0)
        self.assertIn("resume", client.commands)
        self.assertGreaterEqual(client.commands.count("getPpuState"), 2)
        self.assertGreaterEqual(client.commands.count("getCpuState"), 2)
        self.assertGreaterEqual(client.commands.count("getTimingInfo"), 2)

    def test_step_frames_counts_real_ppu_progress(self) -> None:
        client = FakeIpcClient()
        runner = TraceRunner(client, frame_chunk=3, step_timeout_seconds=0.2)
        runner.last_ppu_frame_count = client.frame
        runner.step_frames(7)
        self.assertEqual(runner.frame_count, 7)
        self.assertEqual(runner.last_ppu_frame_count, 97)
        self.assertEqual(client.commands.count("step"), 3)
        self.assertEqual(client.commands.count("isPaused"), 3)

    def test_step_frames_fails_when_emulator_does_not_advance(self) -> None:
        client = FakeIpcClient(advance_steps=False)
        runner = TraceRunner(client, frame_chunk=2, step_timeout_seconds=0.03)
        runner.last_ppu_frame_count = client.frame
        with self.assertRaisesRegex(TimeoutError, "frame step did not complete"):
            runner.step_frames(2)
        self.assertEqual(runner.frame_count, 0)

    def test_frame_delta_handles_counter_wrap(self) -> None:
        self.assertEqual(TraceRunner._frame_delta(0xFFFFFFFE, 1), 3)


if __name__ == "__main__":
    unittest.main(verbosity=2)
