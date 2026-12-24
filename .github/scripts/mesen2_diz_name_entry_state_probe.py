#!/usr/bin/env python3
"""Read-only Mesen2-Diz probe for Ruin Arm's custom-name state dispatcher.

The probe replays the ordinary new-game/name-grid route, sets execution
breakpoints, captures CPU flags/PC/callstack and reads WRAM state variables.
It never writes ROM, WRAM, SRAM, CPU registers, cheats, or save states.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import signal
import sys
import time
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import mesen2_diz_worldmap_flag_trace as worldmap  # noqa: E402

# Extend only this process' command allowlist with debugger inspection controls.
# These commands set/clear debugger breakpoints and read CPU/memory state; none
# writes game memory or mutates CPU registers.
worldmap.ALLOWED_COMMANDS.update({
    "addBreakpoint", "clearBreakpoints", "getCallstack",
})

IpcTransport = worldmap.IpcTransport
TraceRunner = worldmap.TraceRunner

APPROVED_CANDIDATE_SHA256 = "8e09cd827a19c7b8dccdbd41adeda3b8ef3213acf26c98a40e1fefa0694e3c92"
DISPATCHER_PC = 0x829607
STATE_TARGETS = {
    0: 0x82961A,
    1: 0x829694,
    2: 0x8296DD,
    3: 0x828547,
}
STATE_VARIABLE = 0x1814
SECONDARY_STATE_VARIABLE = 0x1812
DISPATCH_INSTRUCTION_COUNT = 5
TARGET_CONTROLS = ("UP", "LEFT", "RIGHT", "A", "DOWN", "R", "L", "B")


class ProbeTerminated(RuntimeError):
    """Catchable SIGTERM path so the probe's finally block can release inputs."""


def handle_sigterm(signum: int, _frame: Any) -> None:
    raise ProbeTerminated(f"Received signal {signum}; releasing controller input and debugger state.")


def parse_cpu_flags(value: Any) -> int:
    """Parse Mesen2's enum-formatted getCpuState.flags or a numeric byte."""
    if isinstance(value, int):
        result = value
    else:
        text = str(value).strip()
        if text.lower().startswith("0x"):
            result = int(text, 16)
        else:
            names = {
                "carry": 0x01,
                "zero": 0x02,
                "irqdisable": 0x04,
                "decimal": 0x08,
                "indexmode8": 0x10,
                "memorymode8": 0x20,
                "overflow": 0x40,
                "negative": 0x80,
            }
            tokens = [part.strip() for part in text.split(",") if part.strip()]
            normalized = [part.replace(" ", "").lower() for part in tokens]
            if normalized and all(part in names for part in normalized):
                result = 0
                for part in normalized:
                    result |= names[part]
            elif text.lower() in {"none", "0"}:
                result = 0
            elif any(ch in "abcdefABCDEF" for ch in text):
                result = int(text, 16)
            else:
                result = int(text, 10)
    if not 0 <= result <= 0xFF:
        raise ValueError(f"65816 P register must be one byte, got {value!r}")
    return result


def parse_cpu_pc(cpu_state: dict[str, Any]) -> int:
    """Return 24-bit K:PC from Mesen2-Diz's getCpuState response."""
    pc_text = str(cpu_state.get("pc", "")).strip().replace("$", "")
    if not pc_text:
        raise ValueError(f"CPU state has no PC: {cpu_state}")
    pc = int(pc_text, 16)
    if pc > 0xFFFF:
        return pc & 0xFFFFFF
    bank_text = str(cpu_state.get("k", "00")).strip().replace("$", "")
    bank = int(bank_text or "0", 16)
    return ((bank & 0xFF) << 16) | (pc & 0xFFFF)


def decode_flags(cpu_state: dict[str, Any]) -> dict[str, Any]:
    raw = parse_cpu_flags(cpu_state.get("flags"))
    return {
        "p_raw": raw,
        "p_hex": f"{raw:02X}",
        "carry": bool(raw & 0x01),
        "zero": bool(raw & 0x02),
        "irq_disable": bool(raw & 0x04),
        "decimal": bool(raw & 0x08),
        "x_index_8bit": bool(raw & 0x10),
        "m_accumulator_8bit": bool(raw & 0x20),
        "overflow": bool(raw & 0x40),
        "negative": bool(raw & 0x80),
        "emulation_mode": bool(cpu_state.get("emulationMode", False)),
    }


def expected_state_target(state_word: int) -> int:
    return STATE_TARGETS[int(state_word) & 0x03]


def read_wram_word(runner: TraceRunner, address: int) -> dict[str, Any]:
    response = runner.call(
        "readMemory",
        memoryType="SnesWorkRam",
        address=f"0x{address:04X}",
        length=2,
    ).get("data", {})
    raw = response.get("bytes", [])
    if len(raw) != 2:
        raise RuntimeError(f"Unexpected WRAM read at 0x{address:04X}: {response}")
    values = [int(item) & 0xFF for item in raw]
    return {
        "address": f"$7E{address:04X}",
        "bytes": values,
        "hex": " ".join(f"{value:02X}" for value in values),
        "value": values[0] | (values[1] << 8),
    }


def capture_cpu_context(runner: TraceRunner, label: str) -> dict[str, Any]:
    cpu = runner.call("getCpuState", cpuType="Snes").get("data", {})
    pc = parse_cpu_pc(cpu)
    state_word = read_wram_word(runner, STATE_VARIABLE)
    secondary = read_wram_word(runner, SECONDARY_STATE_VARIABLE)
    expected_target = expected_state_target(state_word["value"])
    callstack = runner.call("getCallstack", cpuType="Snes").get("data", [])
    return {
        "label": label,
        "pc": f"{pc:06X}",
        "cpu_state": cpu,
        "flags": decode_flags(cpu),
        "state_variable_1814": state_word,
        "secondary_state_variable_1812": secondary,
        "expected_state_handler_from_1814_low_bits": f"{expected_target:06X}",
        "callstack": callstack,
    }


def add_dispatch_breakpoint(runner: TraceRunner) -> None:
    runner.call(
        "addBreakpoint",
        address=f"0x{DISPATCHER_PC:06X}",
        memoryType="SnesMemory",
        cpuType="Snes",
        breakOnExec=True,
    )


def wait_for_dispatcher_break(runner: TraceRunner, timeout_seconds: float) -> dict[str, Any]:
    runner.call("resume")
    deadline = time.monotonic() + timeout_seconds
    last_cpu: dict[str, Any] = {}
    last_paused = False
    while time.monotonic() < deadline:
        paused_data = runner.call("isPaused").get("data", {})
        last_paused = bool(paused_data.get("paused", False))
        last_cpu = runner.call("getCpuState", cpuType="Snes").get("data", {})
        try:
            pc = parse_cpu_pc(last_cpu)
        except (TypeError, ValueError):
            pc = -1
        if last_paused and pc == DISPATCHER_PC:
            return last_cpu
        time.sleep(0.02)
    raise TimeoutError(
        "Dispatcher execution breakpoint was not reached; "
        f"paused={last_paused}, last_cpu={last_cpu}"
    )


def step_to_state_handler(runner: TraceRunner, timeout_seconds: float) -> dict[str, Any]:
    """Single-step LDA, AND, ASL, TAX, JMP from $829607 to the selected handler."""
    runner.call(
        "step",
        cpuType="Snes",
        count=DISPATCH_INSTRUCTION_COUNT,
        stepType="Step",
    )
    deadline = time.monotonic() + timeout_seconds
    last_cpu: dict[str, Any] = {}
    last_paused = False
    while time.monotonic() < deadline:
        last_cpu = runner.call("getCpuState", cpuType="Snes").get("data", {})
        last_paused = bool(runner.call("isPaused").get("data", {}).get("paused", False))
        try:
            pc = parse_cpu_pc(last_cpu)
        except (TypeError, ValueError):
            pc = -1
        if last_paused and pc in STATE_TARGETS.values():
            return last_cpu
        time.sleep(0.02)
    raise TimeoutError(
        "Five-instruction dispatcher step did not land at a state target; "
        f"paused={last_paused}, last_cpu={last_cpu}"
    )


def capture_dispatch_sample(
    runner: TraceRunner,
    label: str,
    timeout_seconds: float,
) -> dict[str, Any]:
    result: dict[str, Any] = {"label": label, "dispatcher_breakpoint": f"{DISPATCHER_PC:06X}"}
    try:
        add_dispatch_breakpoint(runner)
        dispatcher_cpu = wait_for_dispatcher_break(runner, timeout_seconds)
        result["dispatcher"] = capture_cpu_context(runner, f"{label}:dispatcher")
        result["dispatcher"]["cpu_state"] = dispatcher_cpu
        target_cpu = step_to_state_handler(runner, timeout_seconds)
        result["state_handler"] = capture_cpu_context(runner, f"{label}:state-handler")
        result["state_handler"]["cpu_state"] = target_cpu
        observed_pc = parse_cpu_pc(target_cpu)
        state_word = result["dispatcher"]["state_variable_1814"]["value"]
        expected_pc = expected_state_target(state_word)
        result["dispatch_target"] = {
            "state_low_2_bits": state_word & 0x03,
            "expected_pc": f"{expected_pc:06X}",
            "observed_pc": f"{observed_pc:06X}",
            "matches": observed_pc == expected_pc,
        }
    except Exception as exc:
        result["error"] = f"{type(exc).__name__}: {exc}"
    finally:
        try:
            runner.call("clearBreakpoints")
            runner.call("pause")
            runner.wait_until_paused(timeout_seconds=5.0)
        except Exception as cleanup_error:
            result["cleanup_error"] = f"{type(cleanup_error).__name__}: {cleanup_error}"
    return result


def replay_step(runner: TraceRunner, step: dict[str, Any], index: int) -> None:
    action = str(step.get("action", "")).lower()
    runner.step_index = index
    if action == "wait":
        runner.step_frames(int(step.get("frames", 0)))
    elif action == "tap":
        button = str(step.get("button", "")).upper()
        runner.set_button(button)
        try:
            runner.step_frames(int(step.get("press_frames", 2)))
        finally:
            if runner.input_override_active:
                runner.clear_buttons()
        runner.step_frames(int(step.get("release_frames", 0)))
    elif action == "hold":
        button = str(step.get("button", "")).upper()
        runner.set_button(button)
        try:
            runner.step_frames(int(step.get("frames", 0)))
        finally:
            if runner.input_override_active:
                runner.clear_buttons()
    else:
        raise ValueError(f"Unsupported read-only route action at step {index}: {step}")


def replay_to_character_list(
    runner: TraceRunner,
    scenario: dict[str, Any],
) -> tuple[int, list[dict[str, Any]]]:
    steps = scenario.get("steps")
    if not isinstance(steps, list) or not steps:
        raise ValueError("Name-entry scenario has no steps.")
    if any(str(item.get("action", "")).lower() == "wram_write" for item in steps):
        raise ValueError("Refusing a name-entry scenario containing WRAM writes.")
    route_log: list[dict[str, Any]] = []
    for index, step in enumerate(steps):
        replay_step(runner, step, index)
        route_log.append({
            "step_index": index,
            "action": step.get("action"),
            "button": step.get("button"),
            "frames": step.get("frames"),
            "scene": step.get("scene"),
        })
        if step.get("scene") == "hero_name_character_list_open":
            return index, route_log
    raise RuntimeError("Scenario did not reach hero_name_character_list_open.")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rom", required=True, type=Path)
    parser.add_argument("--expected-sha256", default=APPROVED_CANDIDATE_SHA256)
    parser.add_argument("--scenario", required=True, type=Path)
    parser.add_argument("--pipe-name", default="RuinArmMesen2DizProbe")
    parser.add_argument("--timeout-seconds", type=int, default=15)
    parser.add_argument("--step-timeout-seconds", type=float, default=30.0)
    parser.add_argument("--breakpoint-timeout-seconds", type=float, default=8.0)
    parser.add_argument("--frame-chunk", type=int, default=500)
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args()
    # GNU timeout sends SIGTERM first. Convert it to a normal exception so the
    # finally block below can release controller overrides and clear breakpoints
    # before the wrapper escalates to SIGKILL after its grace period.
    signal.signal(signal.SIGTERM, handle_sigterm)

    report: dict[str, Any] = {
        "schema_version": 1,
        "tool": "Mesen2-Diz",
        "probe": "Ruin Arm custom-name dispatcher and 65816 M/X state probe",
        "probe_status": "not_started",
        "candidate_sha256": None,
        "scenario_sha256": None,
        "route": [],
        "dispatch_samples": [],
        "safety": {
            "rom_modified": False,
            "wram_write_commands_sent": False,
            "cpu_register_mutations_sent": False,
            "sram_ipc_commands_sent": False,
            "persistent_sram_untouched": True,
            "save_state_commands_sent": False,
            "cheat_commands_sent": False,
            "controller_input_overrides_sent": True,
            "all_controller_inputs_released": True,
            "debugger_breakpoints_set": True,
            "debugger_breakpoints_cleared": False,
        },
    }

    client = IpcTransport(args.pipe_name, args.timeout_seconds)
    runner: TraceRunner | None = None
    try:
        if worldmap.sha256_file(args.rom) != args.expected_sha256:
            raise RuntimeError("Candidate ROM SHA-256 does not match the approved value.")
        scenario_bytes = args.scenario.read_bytes()
        scenario = json.loads(scenario_bytes.decode("utf-8"))
        report["candidate_sha256"] = args.expected_sha256
        report["scenario_sha256"] = hashlib.sha256(scenario_bytes).hexdigest()
        client.connect()
        runner = TraceRunner(client, args.frame_chunk, step_timeout_seconds=args.step_timeout_seconds)
        report["rom_info"] = runner.call("getRomInfo").get("data", {})
        runner.boot_after_power_cycle()
        report["boot_snapshot"] = runner.boot_snapshot
        list_step, route_log = replay_to_character_list(runner, scenario)
        report["route"] = route_log
        report["character_list_open_step"] = list_step
        report["baseline_dispatch"] = capture_dispatch_sample(
            runner, "baseline", args.breakpoint_timeout_seconds
        )

        steps = scenario.get("steps", [])
        start = next(
            (i + 1 for i, item in enumerate(steps) if item.get("scene") == "hero_name_character_list_open"),
            len(steps),
        )
        i = start
        while i < len(steps):
            step = steps[i]
            if str(step.get("action", "")).lower() in {"tap", "hold"}:
                button = str(step.get("button", "")).upper()
                if button in TARGET_CONTROLS:
                    replay_step(runner, step, i)
                    if i + 1 < len(steps) and str(steps[i + 1].get("action", "")).lower() == "wait":
                        i += 1
                        replay_step(runner, steps[i], i)
                    input_readback = {
                        "control": button,
                        "state_variable_1814": read_wram_word(runner, STATE_VARIABLE),
                        "secondary_state_variable_1812": read_wram_word(runner, SECONDARY_STATE_VARIABLE),
                    }
                    sample = capture_dispatch_sample(
                        runner, f"after_{button}", args.breakpoint_timeout_seconds
                    )
                    sample["input_readback_after_control"] = input_readback
                    report["dispatch_samples"].append(sample)
            i += 1

        mapped = [
            item for item in [report.get("baseline_dispatch"), *report["dispatch_samples"]]
            if item and item.get("dispatch_target", {}).get("matches")
        ]
        distinct_targets = sorted({
            item["dispatch_target"]["observed_pc"] for item in mapped
        })
        report["summary"] = {
            "baseline_dispatch_captured": bool(report.get("baseline_dispatch", {}).get("dispatch_target")),
            "input_samples": len(report["dispatch_samples"]),
            "dispatch_samples_with_matching_target": len(mapped),
            "distinct_state_targets_observed": distinct_targets,
            "all_four_state_targets_observed": len(distinct_targets) == 4,
            "runtime_m_bit_samples": [
                {
                    "label": item.get("label"),
                    "m_accumulator_8bit": item.get("dispatcher", {}).get("flags", {}).get("m_accumulator_8bit"),
                    "x_index_8bit": item.get("dispatcher", {}).get("flags", {}).get("x_index_8bit"),
                }
                for item in [report.get("baseline_dispatch"), *report["dispatch_samples"]]
                if item and item.get("dispatcher")
            ],
            "category_tab_semantics_proven": False,
            "note": (
                "The probe records state values and selected handler PCs. It does not assign "
                "state 0-3 to 符號／常用／更多 without matching UI evidence."
            ),
        }
        report["probe_status"] = "completed" if report["dispatch_samples"] else "completed_baseline_only"
    except Exception as exc:
        report["probe_status"] = "failed"
        report["failure"] = f"{type(exc).__name__}: {exc}"
        if runner is not None:
            report["partial_commands"] = runner.commands
    finally:
        if runner is not None:
            try:
                if runner.input_override_active:
                    runner.clear_buttons()
                runner.call("clearBreakpoints")
                runner.call("pause")
                runner.wait_until_paused(timeout_seconds=5.0)
                report["safety"]["all_controller_inputs_released"] = not runner.input_override_active
                report["safety"]["debugger_breakpoints_cleared"] = True
                report["commands"] = runner.commands
            except Exception as cleanup_error:
                report["cleanup_error"] = f"{type(cleanup_error).__name__}: {cleanup_error}"
        client.close()

    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report.get("summary", {"probe_status": report["probe_status"], "failure": report.get("failure")}), indent=2))
    return 0 if report["probe_status"] in {"completed", "completed_baseline_only"} else 1


if __name__ == "__main__":
    raise SystemExit(main())
