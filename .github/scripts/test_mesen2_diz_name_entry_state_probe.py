#!/usr/bin/env python3
"""Unit tests for the read-only Mesen2-Diz name-entry dispatcher probe."""
from __future__ import annotations

import importlib.util
import signal
import sys
import unittest
from pathlib import Path

SCRIPT = Path(__file__).with_name("mesen2_diz_name_entry_state_probe.py")
SPEC = importlib.util.spec_from_file_location("mesen2_diz_name_entry_state_probe", SCRIPT)
if SPEC is None or SPEC.loader is None:
    raise RuntimeError(f"Unable to import {SCRIPT}")
MODULE = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = MODULE
SPEC.loader.exec_module(MODULE)


class NameEntryStateProbeTests(unittest.TestCase):
    def test_dispatch_state_targets_match_four_entry_table(self) -> None:
        self.assertEqual(MODULE.expected_state_target(0), 0x82961A)
        self.assertEqual(MODULE.expected_state_target(1), 0x829694)
        self.assertEqual(MODULE.expected_state_target(2), 0x8296DD)
        self.assertEqual(MODULE.expected_state_target(3), 0x828547)
        self.assertEqual(MODULE.expected_state_target(0xFFFF), 0x828547)

    def test_cpu_flags_decode_m_and_x_width_bits(self) -> None:
        flags = MODULE.decode_flags({"flags": "32", "emulationMode": False})
        self.assertEqual(flags["p_hex"], "20")
        self.assertTrue(flags["m_accumulator_8bit"])
        self.assertFalse(flags["x_index_8bit"])

        flags = MODULE.decode_flags({"flags": "48", "emulationMode": False})
        self.assertEqual(flags["p_hex"], "30")
        self.assertTrue(flags["m_accumulator_8bit"])
        self.assertTrue(flags["x_index_8bit"])

        flags = MODULE.decode_flags({"flags": "0x00", "emulationMode": False})
        self.assertEqual(flags["p_hex"], "00")
        self.assertFalse(flags["m_accumulator_8bit"])
        self.assertFalse(flags["x_index_8bit"])

    def test_cpu_flags_parser_accepts_mesen2_enum_names(self) -> None:
        self.assertEqual(MODULE.parse_cpu_flags("MemoryMode8"), 0x20)
        self.assertEqual(MODULE.parse_cpu_flags("Carry, MemoryMode8"), 0x21)
        self.assertEqual(MODULE.parse_cpu_flags("MemoryMode8, IndexMode8"), 0x30)
        self.assertEqual(MODULE.parse_cpu_flags("None"), 0x00)
        self.assertEqual(MODULE.parse_cpu_flags("0xA1"), 0xA1)

    def test_cpu_pc_combines_bank_and_program_counter(self) -> None:
        self.assertEqual(MODULE.parse_cpu_pc({"k": "82", "pc": "9607"}), 0x829607)
        self.assertEqual(MODULE.parse_cpu_pc({"k": "00", "pc": "829607"}), 0x829607)

    def test_dispatch_step_count_is_exactly_five_instructions(self) -> None:
        self.assertEqual(MODULE.DISPATCH_INSTRUCTION_COUNT, 5)

    def test_sigterm_is_converted_to_catchable_exception_for_cleanup(self) -> None:
        with self.assertRaises(MODULE.ProbeTerminated):
            MODULE.handle_sigterm(signal.SIGTERM, None)

    def test_probe_command_allowlist_contains_only_debugger_and_read_commands(self) -> None:
        expected = {"addBreakpoint", "clearBreakpoints", "getCallstack"}
        self.assertTrue(expected.issubset(MODULE.worldmap.ALLOWED_COMMANDS))
        forbidden = {
            "writeMemory", "setCpuState", "setProgramCounter", "setCheats",
            "saveStateSlot", "saveStateFile", "loadStateFile",
        }
        self.assertTrue(forbidden.isdisjoint(MODULE.worldmap.ALLOWED_COMMANDS))

    def test_target_controls_are_the_isolated_name_grid_inputs(self) -> None:
        self.assertEqual(MODULE.TARGET_CONTROLS, ("UP", "LEFT", "RIGHT", "A", "DOWN", "R", "L", "B"))

    def test_probe_reports_65816_m_and_x_bits_independently(self) -> None:
        cases = [
            (0x00, False, False),
            (0x10, False, True),
            (0x20, True, False),
            (0x30, True, True),
        ]
        for value, memory8, index8 in cases:
            decoded = MODULE.decode_flags({"flags": str(value), "emulationMode": False})
            self.assertEqual(decoded["m_accumulator_8bit"], memory8)
            self.assertEqual(decoded["x_index_8bit"], index8)


if __name__ == "__main__":
    unittest.main(verbosity=2)
