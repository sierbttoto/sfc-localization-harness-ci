#!/usr/bin/env python3
"""Read-only Mesen2-Diz IPC smoke probe; supports Windows named pipes and Linux AF_UNIX."""
from __future__ import annotations

import argparse
import ctypes
import hashlib
import json
import os
import platform
import socket
import time
from pathlib import Path
from typing import Any

NAME_ENTRY_STATE_JUMP_TABLE_ADDRESS = "0x829612"
NAME_ENTRY_STATE_JUMP_TABLE_EXPECTED = (
    "0x82961A", "0x829694", "0x8296DD", "0x828547",
)
DMA_QUEUE_ROUTINE_PROBES = (
    {
        "label": "dma_queue_slot_allocator",
        "cpu_address": "0x8089D6",
        "rows": 40,
        "purpose": "read-only exact-PC decode of queue slot allocation, capacity, wrap and full behavior",
    },
    {
        "label": "dma_descriptor_enqueue_helper",
        "cpu_address": "0x80C860",
        "rows": 64,
        "purpose": "read-only exact-PC decode of zero-terminated descriptor copy into $7E:0120 queue",
    },
    {
        "label": "dma_descriptor_queue_consumer",
        "cpu_address": "0x8086C0",
        "rows": 64,
        "purpose": "read-only exact-PC decode of DMA channel 0 descriptor execution",
    },
    {
        "label": "dbr7e_map_resource_hook",
        "cpu_address": "0x80462A",
        "rows": 24,
        "purpose": "read-only exact-PC decode of the DBR7E map-resource JSL hook and following bytes",
    },
    {
        "label": "map_resource_loader",
        "cpu_address": "0x80C620",
        "rows": 48,
        "purpose": "read-only exact-PC decode of decompressed map resource loader and descriptor list selection",
    },
)

NAME_ENTRY_ROUTINE_PROBES = (
    {
        "label": "name_entry_grid_entry_primary_boundary",
        "cpu_address": "0x85B1C7",
        "upstream_reference_address": "0x85B1C8",
        "rows": 96,
        "upstream_source": "mtlgames/ruin-arm-en docs/re/text.md",
        "upstream_interpretation": "row-count-bearing primary grid entry; upstream label is one byte after the first decoded instruction boundary",
        "semantic_status": "candidate_entry_boundary_only_runtime_context_pending",
    },
    {
        "label": "name_entry_grid_entry_secondary_boundary",
        "cpu_address": "0x85BDA1",
        "upstream_reference_address": "0x85BDA0",
        "rows": 96,
        "upstream_source": "mtlgames/ruin-arm-en docs/re/text.md",
        "upstream_interpretation": "copy grid entry; upstream label points at the preceding BIT operand, next decoded instruction begins at this candidate boundary",
        "semantic_status": "candidate_entry_boundary_only_runtime_context_pending",
    },
    {
        "label": "name_entry_object_state_machine_prologue",
        "cpu_address": "0x829607",
        "upstream_reference_address": "0x829600",
        "rows": 96,
        "upstream_source": "mtlgames/ruin-arm-en docs/re/text.md",
        "upstream_interpretation": "candidate state dispatcher following the helper at 829600; reads $1814 and dispatches through the pointer table at $829612",
        "semantic_status": "candidate_dispatcher_structure_runtime_state_mapping_pending",
    },
    {
        "label": "name_entry_object_state_helper",
        "cpu_address": "0x829600",
        "upstream_reference_address": "0x829600",
        "rows": 16,
        "upstream_source": "mtlgames/ruin-arm-en docs/re/text.md",
        "upstream_interpretation": "small object-state helper; exact instruction sequence is not itself the category input handler",
        "semantic_status": "candidate_helper_only",
    },
    {
        "label": "name_entry_state_0",
        "cpu_address": "0x82961A",
        "upstream_reference_address": "0x829612",
        "rows": 64,
        "upstream_source": "candidate pointer decoded from the state table at $829612",
        "upstream_interpretation": "candidate state-0 handler; input semantics pending",
        "semantic_status": "candidate_state_target_only",
    },
    {
        "label": "name_entry_state_1",
        "cpu_address": "0x829694",
        "upstream_reference_address": "0x829612",
        "rows": 64,
        "upstream_source": "candidate pointer decoded from the state table at $829612",
        "upstream_interpretation": "candidate state-1 handler; input semantics pending",
        "semantic_status": "candidate_state_target_only",
    },
    {
        "label": "name_entry_state_2",
        "cpu_address": "0x8296DD",
        "upstream_reference_address": "0x829612",
        "rows": 64,
        "upstream_source": "candidate pointer decoded from the state table at $829612",
        "upstream_interpretation": "candidate state-2 handler; input semantics pending",
        "semantic_status": "candidate_state_target_only",
    },
    {
        "label": "name_entry_state_3",
        "cpu_address": "0x828547",
        "upstream_reference_address": "0x829612",
        "rows": 64,
        "upstream_source": "candidate pointer decoded from the state table at $829612",
        "upstream_interpretation": "candidate state-3 handler; input semantics pending",
        "semantic_status": "candidate_state_target_only",
    },
    {
        "label": "name_entry_password_compare_control",
        "cpu_address": "0x8296F0",
        "upstream_reference_address": "0x8296F0",
        "rows": 48,
        "upstream_source": "mtlgames/ruin-arm-en docs/re/text.md",
        "upstream_interpretation": "related typed-name password comparison routine; control/reference only, not tab selector proof",
        "semantic_status": "password_compare_control_only",
    },
)

BASE_SHA256 = "5539832423c97a2a1be2d3e47403ca73a1d34c477d2b169508ce92a239eaf364"
CANDIDATE_SHA256 = "8e09cd827a19c7b8dccdbd41adeda3b8ef3213acf26c98a40e1fefa0694e3c92"
DBR7E_CANDIDATE_SHA256 = "4d2aa5c56882e08528ee8a85be9a4dc1ecdae517fc13e74bebdc3e76629c1f93"
APPROVED_ROM_SHA256S = {BASE_SHA256, CANDIDATE_SHA256, DBR7E_CANDIDATE_SHA256}

READ_ONLY_COMMANDS = {
    "getIpcInfo", "getStatus", "getRomInfo", "pause", "isPaused", "getAbsoluteAddress",
    "getCpuState", "getProgramCounter", "getDisassembly", "readMemory",
    "getBgState", "getPpuState", "getDmaState", "getVram", "getTimingInfo",
    "getCdlStatistics", "getBreakpoints", "getOam", "watchCpuMemory", "pollMemoryEvents",
    "clearCpuMemoryWatches",
}


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        while chunk := stream.read(1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest()


class IpcTransport:
    def __init__(self, pipe_name: str, timeout_seconds: int = 40) -> None:
        self.pipe_name = pipe_name
        self.timeout_seconds = timeout_seconds
        self.stream = None
        self.socket = None
        self.pipe_path = None

    def connect(self) -> None:
        deadline = time.monotonic() + self.timeout_seconds
        last_error: str | None = None

        if os.name == "nt":
            import msvcrt
            from ctypes import wintypes

            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel32.CreateFileW.argtypes = [
                wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
                wintypes.LPVOID, wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE,
            ]
            kernel32.CreateFileW.restype = wintypes.HANDLE
            path = r"\\.\pipe" + "\\" + self.pipe_name
            self.pipe_path = path

            while time.monotonic() < deadline:
                handle = kernel32.CreateFileW(
                    path,
                    0x80000000 | 0x40000000,  # GENERIC_READ | GENERIC_WRITE
                    0,
                    None,
                    3,  # OPEN_EXISTING
                    0,
                    None,
                )
                invalid = ctypes.c_void_p(-1).value
                if handle not in (None, invalid):
                    fd = msvcrt.open_osfhandle(int(handle), os.O_RDWR | os.O_BINARY)
                    self.stream = os.fdopen(fd, "r+b", buffering=0)
                    return
                last_error = f"Win32 error {ctypes.get_last_error()}"
                time.sleep(0.5)
        else:
            path = "/tmp/CoreFxPipe_" + self.pipe_name
            self.pipe_path = path
            while time.monotonic() < deadline:
                client = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                try:
                    client.connect(path)
                    # Bound reads/writes after connect so a silent emulator cannot
                    # block readline() forever and prevent the QA wrapper from cleaning up.
                    client.settimeout(self.timeout_seconds)
                    self.socket = client
                    self.stream = client.makefile("rwb", buffering=0)
                    return
                except OSError as exc:
                    last_error = f"{type(exc).__name__}: {exc}"
                    client.close()
                    time.sleep(0.5)

        raise TimeoutError(
            f"Timed out waiting for Mesen2-Diz pipe {self.pipe_path}; last error: {last_error}"
        )

    def command(self, name: str, **arguments: Any) -> dict[str, Any]:
        if name not in READ_ONLY_COMMANDS:
            raise ValueError(f"Command is not on the read-only allowlist: {name}")
        if self.stream is None:
            raise RuntimeError("IPC pipe is not connected.")
        payload = json.dumps(
            {"command": name, **arguments}, separators=(",", ":")
        ).encode("utf-8") + b"\n"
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


def parse_cpu_address(value: Any) -> int | None:
    """Parse a CPU bus address returned by Mesen2-Diz (e.g. AC8AD6 or $AC:8AD6)."""
    if value is None:
        return None
    text = str(value).strip().replace("$", "")
    if text.lower().startswith("0x"):
        text = text[2:]
    if ":" in text:
        bank, offset = text.rsplit(":", 1)
        try:
            return (int(bank, 16) << 16) | int(offset, 16)
        except ValueError:
            return None
    try:
        return int(text, 16)
    except ValueError:
        return None


def verify_disassembly_target(requested_address: str, item: dict[str, Any]) -> dict[str, Any]:
    """Verify that getDisassembly returned a real decoded instruction at the requested PC.

    An IPC success response is not enough: Mesen can return empty or adjacent
    unmapped/CDL-boundary rows when unidentified blocks are hidden.
    """
    requested = parse_cpu_address(requested_address)
    response = item.get("response", {}) if isinstance(item, dict) else {}
    rows = response.get("data") if isinstance(response, dict) else None
    if requested is None:
        return {
            "verified": False,
            "reason": "invalid_requested_cpu_address",
            "requested_cpu_address": requested_address,
        }
    if item.get("ok") is not True or not isinstance(rows, list):
        return {
            "verified": False,
            "reason": "ipc_failed_or_disassembly_rows_missing",
            "requested_cpu_address": requested_address,
            "returned_line_count": len(rows) if isinstance(rows, list) else 0,
        }

    returned_addresses = []
    matching_rows = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        address = parse_cpu_address(row.get("address"))
        if address is not None:
            returned_addresses.append(address)
            if address == requested:
                matching_rows.append(row)

    decoded_rows = []
    for row in matching_rows:
        text = str(row.get("text") or "").strip()
        byte_code = str(row.get("byteCode") or "").strip()
        if text and text.lower() not in {"unidentified", "unmapped"} and byte_code:
            decoded_rows.append(row)

    first_address = f"0x{returned_addresses[0]:06X}" if returned_addresses else None
    matched = decoded_rows[0] if decoded_rows else None
    return {
        "verified": matched is not None,
        "reason": (
            "requested_instruction_decoded"
            if matched is not None
            else "requested_address_missing_or_not_decoded"
        ),
        "requested_cpu_address": f"0x{requested:06X}",
        "first_returned_cpu_address": first_address,
        "returned_line_count": len(rows),
        "returned_target_row_count": len(matching_rows),
        "decoded_target_row_count": len(decoded_rows),
        "decoded_instruction": (
            {
                "address": str(matched.get("address")),
                "text": str(matched.get("text")),
                "byte_code": str(matched.get("byteCode")),
            }
            if matched is not None else None
        ),
    }



def select_aux_wram_writer_candidates(
    aux_report: dict[str, Any], max_count: int = 32
) -> tuple[list[dict[str, Any]], int]:
    """Select bounded exact-PC candidates from raw absolute/long WRAM writer signatures.

    Direct-page low-byte hits are intentionally excluded because they are
    too ambiguous without a proven D register and memory-bank context.
    Returned entries are candidates only; they are not execution evidence.
    """
    if (
        aux_report.get("status") != "read_only_worldmap_aux_wram_reference_candidates_collected_semantics_pending"
        or str(aux_report.get("rom", {}).get("sha256", "")).lower() != BASE_SHA256
    ):
        raise ValueError("Auxiliary WRAM locator report is not bound to the approved pristine Japanese ROM.")
    limit = max(1, min(int(max_count), 64))
    priority = {"$7E:03E8": 0, "$7E:0380": 1, "$7E:008A": 2}
    candidates: list[dict[str, Any]] = []
    for target in ("$7E:03E8", "$7E:0380", "$7E:008A"):
        target_report = (aux_report.get("target_references") or {}).get(target, {})
        absolute = target_report.get("absolute_mirror_reference_candidates", {})
        for entry in absolute.get("candidate_instruction_sites", []) or []:
            if entry.get("classification") == "write_or_rmw" and entry.get("cpu"):
                candidates.append({
                    "target": target,
                    "source_kind": "absolute_mirror_opcode_candidate",
                    "classification": entry.get("classification"),
                    "opcode_candidate": entry.get("opcode"),
                    "mnemonic_candidate": entry.get("mnemonic_candidate"),
                    "pc": entry.get("pc"),
                    "cpu_address": entry.get("cpu"),
                })
        long_refs = target_report.get("long_wram_reference_candidates", {})
        for entry in long_refs.get("candidate_instruction_sites", []) or []:
            if entry.get("classification") == "write_candidate" and entry.get("cpu"):
                candidates.append({
                    "target": target,
                    "source_kind": "full_24bit_long_address_opcode_candidate",
                    "classification": entry.get("classification"),
                    "opcode_candidate": entry.get("opcode"),
                    "mnemonic_candidate": entry.get("mnemonic_candidate"),
                    "pc": entry.get("pc"),
                    "cpu_address": entry.get("cpu"),
                })
    unique: list[dict[str, Any]] = []
    seen: set[int] = set()
    for candidate in sorted(
        candidates,
        key=lambda item: (priority.get(item["target"], 99), item.get("pc") or ""),
    ):
        parsed = parse_cpu_address(candidate["cpu_address"])
        if parsed is None or parsed in seen:
            continue
        seen.add(parsed)
        unique.append(candidate)
    return unique[:limit], len(unique)


def record(client: IpcTransport, name: str, **kwargs: Any) -> dict[str, Any]:
    started = time.time()
    try:
        response = client.command(name, **kwargs)
        return {
            "command": name,
            "ok": bool(response.get("success")),
            "elapsed_ms": round((time.time() - started) * 1000, 2),
            "response": response,
        }
    except Exception as exc:
        return {
            "command": name,
            "ok": False,
            "elapsed_ms": round((time.time() - started) * 1000, 2),
            "error": f"{type(exc).__name__}: {exc}",
        }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--rom", required=True, type=Path)
    parser.add_argument("--expected-sha256", required=True)
    parser.add_argument("--pipe-name", default="RuinArmMesen2DizProbe")
    parser.add_argument("--timeout-seconds", type=int, default=40)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--aux-wram-report", type=Path, default=None)
    parser.add_argument("--max-aux-wram-writers", type=int, default=32)
    args = parser.parse_args()

    actual_sha = sha256_file(args.rom)
    if actual_sha.lower() != args.expected_sha256.lower():
        raise SystemExit(f"ROM SHA-256 mismatch: {actual_sha}")
    if actual_sha.lower() not in APPROVED_ROM_SHA256S:
        raise SystemExit("ROM hash is not one of the three approved Ruin Arm inputs.")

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
        "ipc": {"pipe_name": args.pipe_name, "protocol": "newline-delimited JSON"},
        "safety": {
            "rom_modified": False,
            "sram_accessed": False,
            "save_state_created": False,
            "write_memory_commands_sent": False,
            "cpu_register_mutations_sent": False,
            "controller_input_overrides_sent": False,
            "commands_sent": [],
        },
        "commands": [],
    }

    client = IpcTransport(args.pipe_name, args.timeout_seconds)
    try:
        client.connect()
        report["ipc"]["connected"] = True
        report["ipc"]["pipe_path"] = client.pipe_path

        for name in ("getIpcInfo", "getStatus", "getRomInfo"):
            item = record(client, name)
            report["commands"].append(item)
            report["safety"]["commands_sent"].append(name)
            if not item["ok"]:
                raise RuntimeError(f"{name} failed: {item.get('error') or item['response']}")

        pause = record(client, "pause")
        report["commands"].append(pause)
        report["safety"]["commands_sent"].append("pause")
        if not pause["ok"]:
            raise RuntimeError(f"pause failed: {pause.get('error') or pause['response']}")

        watch = record(
            client,
            "watchCpuMemory",
            cpuType="Snes",
            ranges=[{
                "start": "$7E1CB1",
                "end": "$7E1CB4",
                "ops": ["write"],
                "sampleRate": 1,
            }],
        )
        report["commands"].append(watch)
        report["safety"]["commands_sent"].append("watchCpuMemory")

        cpu = record(client, "getCpuState", cpuType="Snes")
        report["commands"].append(cpu)
        report["safety"]["commands_sent"].append("getCpuState")
        if cpu["ok"]:
            data = cpu["response"].get("data", {})
            bank = int(str(data.get("k", "00")), 16)
            pc = int(str(data.get("pc", "0000")), 16)
            address = (bank << 16) | pc
            report["cpu_disassembly_address"] = f"0x{address:06X}"
            dis = record(
                client, "getDisassembly",
                cpuType="Snes", address=f"0x{address:06X}", rows=12,
            )
            report["commands"].append(dis)
            report["safety"]["commands_sent"].append("getDisassembly")

        # Decode the generic event-flag mutators and their shared helpers.
        # Addresses were identified by the read-only raw ROM locator audit.
        report["event_flag_handler_disassembly"] = []
        for label, cpu_address, rows in [
            ("event_opcode_dispatch_table", "0xAC8AD6", 32),
            ("event_opcode_1d_direct_write", "0xAC90E0", 32),
            ("event_opcode_23_set_flag", "0xAC9138", 40),
            ("event_opcode_24_clear_flag", "0xAC914B", 40),
            ("event_opcode_25_toggle_flag", "0xAC9160", 40),
            ("event_flag_helper_a769", "0xACA769", 32),
            ("event_flag_helper_a797", "0xACA797", 40),
            ("event_flag_helper_a7c2", "0xACA7C2", 40),
        ]:
            mapping = record(
                client, "getAbsoluteAddress",
                address=cpu_address, memoryType="SnesMemory",
            )
            mapping["label"] = label
            mapping["cpu_address"] = cpu_address
            report["commands"].append(mapping)
            report["safety"]["commands_sent"].append("getAbsoluteAddress")
            mapped_address = None
            if mapping["ok"]:
                mapped_address = mapping["response"].get("data", {}).get("address")
            if not mapped_address:
                item = {
                    "label": label,
                    "cpu_address": cpu_address,
                    "ok": False,
                    "ipc_ok": bool(mapping.get("ok")),
                    "verified": False,
                    "error": "CPU address did not map to ROM.",
                    "disassembly_verification": {
                        "verified": False,
                        "reason": "cpu_address_did_not_map_to_rom",
                        "requested_cpu_address": cpu_address,
                    },
                }
            else:
                # getDisassembly consumes a SNES CPU bus address, not the
                # absolute SnesPrgRom address returned by getAbsoluteAddress.
                # Keep the mapped ROM address as evidence, but disassemble at
                # the original CPU address (for example $AC:8AD6).
                item = record(
                    client, "getDisassembly",
                    cpuType="Snes", address=cpu_address, rows=rows,
                )
                item["label"] = label
                item["cpu_address"] = cpu_address
                item["absolute_rom_address"] = mapped_address
                item["disassembly_address_space"] = "Snes CPU bus address"
                item["ipc_ok"] = bool(item.get("ok"))
                verification = verify_disassembly_target(cpu_address, item)
                item["disassembly_verification"] = verification
                item["verified"] = bool(verification["verified"])
                # Preserve the original IPC result separately. The evidence-level
                # ok flag now requires a decoded instruction at the exact target PC.
                item["ok"] = bool(item["ipc_ok"] and item["verified"])
                report["safety"]["commands_sent"].append("getDisassembly")
            report["event_flag_handler_disassembly"].append(item)
            report["commands"].append(item)

        jump_table = record(
            client, "readMemory",
            memoryType="SnesMemory",
            address=NAME_ENTRY_STATE_JUMP_TABLE_ADDRESS,
            length=8,
        )
        jump_data = jump_table.get("response", {}).get("data", {})
        jump_bytes = [int(value) & 0xFF for value in (jump_data.get("bytes") or [])]
        jump_targets = [
            f"0x82{(jump_bytes[index] | (jump_bytes[index + 1] << 8)):04X}"
            for index in range(0, len(jump_bytes) - 1, 2)
        ]
        report["name_entry_state_jump_table"] = {
            "cpu_address": NAME_ENTRY_STATE_JUMP_TABLE_ADDRESS,
            "mapping_space": "Snes CPU bus",
            "readback_ok": bool(jump_table.get("ok")) and len(jump_bytes) == 8,
            "raw_bytes_hex": " ".join(f"{value:02X}" for value in jump_bytes),
            "decoded_targets": jump_targets,
            "expected_targets": list(NAME_ENTRY_STATE_JUMP_TABLE_EXPECTED),
            "matches_expected_targets": jump_targets == list(NAME_ENTRY_STATE_JUMP_TABLE_EXPECTED),
            "semantic_status": "candidate_state_pointer_table_only_runtime_state_mapping_pending",
        }
        report["commands"].append(jump_table)
        report["safety"]["commands_sent"].append("readMemory")

        report["name_entry_routine_disassembly"] = []
        for probe in NAME_ENTRY_ROUTINE_PROBES:
            cpu_address = probe["cpu_address"]
            mapping = record(
                client, "getAbsoluteAddress",
                address=cpu_address, memoryType="SnesMemory",
            )
            report["commands"].append(mapping)
            report["safety"]["commands_sent"].append("getAbsoluteAddress")
            mapped_address = None
            if mapping.get("ok"):
                mapped_address = mapping["response"].get("data", {}).get("address")
            item: dict[str, Any] = {
                **probe,
                "mapping_ok": bool(mapped_address),
                "absolute_rom_address": mapped_address,
                "disassembly_address_space": "Snes CPU bus address",
                "source_basis": "upstream reference lead only; verify against exact candidate ROM decode",
                "semantic_status": "candidate_routine_only_not_runtime_input_handler_proof",
            }
            if mapped_address:
                dis = record(
                    client, "getDisassembly",
                    cpuType="Snes", address=cpu_address, rows=int(probe["rows"]),
                )
                item["ipc_ok"] = bool(dis.get("ok"))
                item["disassembly"] = dis.get("response", {}).get("data", [])
                item["disassembly_verification"] = verify_disassembly_target(cpu_address, dis)
                item["verified"] = bool(item["disassembly_verification"]["verified"])
                report["commands"].append(dis)
                report["safety"]["commands_sent"].append("getDisassembly")
            else:
                item["ipc_ok"] = False
                item["verified"] = False
                item["disassembly"] = []
                item["disassembly_verification"] = {
                    "verified": False,
                    "reason": "cpu_address_did_not_map_to_rom",
                    "requested_cpu_address": cpu_address,
                }
            report["name_entry_routine_disassembly"].append(item)

        report["name_entry_routine_disassembly_summary"] = {
            "expected_routine_count": len(NAME_ENTRY_ROUTINE_PROBES),
            "mapping_count": sum(1 for item in report["name_entry_routine_disassembly"] if item["mapping_ok"]),
            "exact_pc_decoded_count": sum(1 for item in report["name_entry_routine_disassembly"] if item["verified"]),
            "category_tab_input_dispatcher_proven": False,
            "accumulator_index_width_context_proven": False,
            "semantic_note": (
                "Exact-PC decoding establishes candidate instruction boundaries only. "
                "M/X register width at these entries has not been captured, so immediate operands "
                "and branch alignment must not be interpreted as final 65816 semantics. "
                "The state pointer table is a candidate structural map, not proof of LEFT/RIGHT/SELECT dispatch."
            ),
        }

        # Exact-PC, read-only probes for the map DMA descriptor queue.
        # These establish instruction bytes only; queue capacity and runtime
        # execution still require control-flow/event evidence.
        report["dma_queue_routine_disassembly"] = []
        for probe in DMA_QUEUE_ROUTINE_PROBES:
            cpu_address = probe["cpu_address"]
            mapping = record(
                client, "getAbsoluteAddress",
                address=cpu_address, memoryType="SnesMemory",
            )
            report["commands"].append(mapping)
            report["safety"]["commands_sent"].append("getAbsoluteAddress")
            mapped_address = None
            if mapping.get("ok"):
                mapped_address = mapping["response"].get("data", {}).get("address")
            item: dict[str, Any] = {
                **probe,
                "mapping_ok": bool(mapped_address),
                "absolute_rom_address": mapped_address,
                "disassembly_address_space": "Snes CPU bus address",
            }
            if mapped_address:
                dis = record(
                    client, "getDisassembly",
                    cpuType="Snes", address=cpu_address, rows=int(probe["rows"]),
                )
                verification = verify_disassembly_target(cpu_address, dis)
                item["ipc_ok"] = bool(dis.get("ok"))
                item["verified"] = bool(verification["verified"])
                item["disassembly_verification"] = verification
                item["disassembly"] = dis.get("response", {}).get("data", [])
                report["commands"].append(dis)
                report["safety"]["commands_sent"].append("getDisassembly")
            else:
                item["ipc_ok"] = False
                item["verified"] = False
                item["disassembly"] = []
                item["disassembly_verification"] = {
                    "verified": False,
                    "reason": "cpu_address_did_not_map_to_rom",
                    "requested_cpu_address": cpu_address,
                }
            report["dma_queue_routine_disassembly"].append(item)

        report["dma_queue_routine_disassembly_summary"] = {
            "expected_routine_count": len(DMA_QUEUE_ROUTINE_PROBES),
            "mapping_count": sum(1 for item in report["dma_queue_routine_disassembly"] if item["mapping_ok"]),
            "exact_pc_decoded_count": sum(1 for item in report["dma_queue_routine_disassembly"] if item["verified"]),
            "queue_capacity_semantics_proven": False,
            "runtime_descriptor_enqueue_proven": False,
            "semantic_note": (
                "The probe captures exact instruction bytes and mapping for the DBR7E hook, "
                "LZSS loader, descriptor enqueuer, queue allocator and DMA consumer. "
                "It does not infer runtime execution or queue capacity from static disassembly."
            ),
        }

        handler_items = report["event_flag_handler_disassembly"]
        report["event_flag_disassembly_verification"] = {
            "expected_handler_count": len(handler_items),
            "verified_handler_count": sum(1 for entry in handler_items if entry.get("verified")),
            "all_handlers_verified": bool(handler_items) and all(
                entry.get("verified") is True for entry in handler_items
            ),
            "unverified_handlers": [
                {
                    "label": entry.get("label"),
                    "cpu_address": entry.get("cpu_address"),
                    "reason": (entry.get("disassembly_verification") or {}).get("reason", entry.get("error")),
                    "first_returned_cpu_address": (
                        entry.get("disassembly_verification") or {}
                    ).get("first_returned_cpu_address"),
                }
                for entry in handler_items if entry.get("verified") is not True
            ],
        }

        # Optional read-only exact-PC checks for raw auxiliary-WRAM writer candidates.
        # Raw-byte hits are never promoted to semantic reads/writes by this step.
        report["auxiliary_wram_disassembly"] = []
        report["auxiliary_wram_disassembly_verification"] = {
            "status": "not_requested",
            "source_base_rom_sha256": None,
            "loaded_rom_sha256": actual_sha,
            "candidate_count": 0,
            "probed_count": 0,
            "verified_count": 0,
            "all_probed_exact_pc_decoded": False,
            "interpretation": "Exact-PC disassembly only; no runtime write or story-location semantics are inferred.",
        }
        if args.aux_wram_report is not None:
            aux_report = json.loads(args.aux_wram_report.read_text(encoding="utf-8"))
            source_sha = str(aux_report.get("rom", {}).get("sha256", "")).lower()
            if (
                aux_report.get("status") != "read_only_worldmap_aux_wram_reference_candidates_collected_semantics_pending"
                or source_sha != BASE_SHA256
            ):
                raise ValueError("Auxiliary WRAM locator report is not bound to the approved pristine Japanese ROM.")
            selected, unique_count = select_aux_wram_writer_candidates(
                aux_report, args.max_aux_wram_writers
            )
            limit = max(1, min(int(args.max_aux_wram_writers), 64))
            report["auxiliary_wram_disassembly_verification"] = {
                "status": "exact_pc_probe_completed_semantics_pending",
                "source_base_rom_sha256": source_sha,
                "loaded_rom_sha256": actual_sha,
                "candidate_count": unique_count,
                "probed_count": len(selected),
                "verified_count": 0,
                "all_probed_exact_pc_decoded": False,
                "max_aux_wram_writers": limit,
                "selection_policy": "Write/RMW opcode-byte candidates only; full long-address writers and absolute-mirror writers are considered. Ambiguous direct-page candidates are excluded.",
                "interpretation": "Exact-PC decoding proves the bytes at the requested CPU address in the loaded candidate ROM. It does not prove execution, DBR semantics for absolute operands, or story-location meaning.",
            }
            for candidate in selected:
                cpu_address = str(candidate["cpu_address"])
                mapping = record(
                    client, "getAbsoluteAddress",
                    address=cpu_address, memoryType="SnesMemory",
                )
                mapped_address = None
                if mapping.get("ok"):
                    mapped_address = mapping.get("response", {}).get("data", {}).get("address")
                if not mapped_address:
                    item = {
                        **candidate,
                        "mapping_ok": bool(mapping.get("ok")),
                        "verified": False,
                        "error": "CPU address did not map to a ROM address in the loaded candidate.",
                        "disassembly_verification": {
                            "verified": False,
                            "reason": "cpu_address_did_not_map_to_rom",
                            "requested_cpu_address": cpu_address,
                        },
                    }
                else:
                    dis = record(
                        client, "getDisassembly",
                        cpuType="Snes", address=cpu_address, rows=10,
                    )
                    verification = verify_disassembly_target(cpu_address, dis)
                    item = {
                        **candidate,
                        "mapping_ok": True,
                        "absolute_rom_address": mapped_address,
                        "ipc_ok": bool(dis.get("ok")),
                        "verified": bool(verification["verified"]),
                        "disassembly_verification": verification,
                    }
                report["auxiliary_wram_disassembly"].append(item)
                report["safety"]["commands_sent"].append("getAbsoluteAddress")
                if mapped_address:
                    report["safety"]["commands_sent"].append("getDisassembly")
                report["commands"].append({
                    "command": "auxiliary_wram_exact_pc_probe",
                    "target": candidate["target"],
                    "cpu_address": cpu_address,
                    "mapping_ok": bool(mapped_address),
                    "verified": bool(item.get("verified")),
                    "disassembly_verification": item.get("disassembly_verification"),
                })
            verified = sum(1 for item in report["auxiliary_wram_disassembly"] if item.get("verified") is True)
            report["auxiliary_wram_disassembly_verification"]["verified_count"] = verified
            report["auxiliary_wram_disassembly_verification"]["all_probed_exact_pc_decoded"] = bool(selected) and verified == len(selected)
            report["auxiliary_wram_disassembly_verification"]["unverified"] = [
                {
                    "target": item.get("target"),
                    "cpu_address": item.get("cpu_address"),
                    "reason": (item.get("disassembly_verification") or {}).get("reason", item.get("error")),
                    "first_returned_cpu_address": (item.get("disassembly_verification") or {}).get("first_returned_cpu_address"),
                }
                for item in report["auxiliary_wram_disassembly"] if item.get("verified") is not True
            ]

        queries = [
            ("getProgramCounter", {"cpuType": "Snes"}),
            ("getBreakpoints", {"cpuType": "Snes"}),
            ("getOam", {}),
            ("readMemory", {"memoryType": "SnesWorkRam", "address": "0x1CB1", "length": 4}),
            ("readMemory", {"memoryType": "SnesMemory", "address": "0x7E1CB1", "length": 4}),
            ("getPpuState", {"cpuType": "Snes"}),
            ("getBgState", {}),
            ("getDmaState", {}),
            ("getVram", {"address": 0, "length": 16}),
            ("getTimingInfo", {"cpuType": "Snes"}),
            ("getCdlStatistics", {"memoryType": "SnesPrgRom"}),
        ]
        for name, kwargs in queries:
            item = record(client, name, **kwargs)
            report["commands"].append(item)
            report["safety"]["commands_sent"].append(name)
            if name == "getBreakpoints" and item.get("ok"):
                report["breakpoint_inventory"] = item.get("response", {}).get("data", {})
            if name == "getOam" and item.get("ok"):
                oam_data = item.get("response", {}).get("data", {})
                report["oam_inventory"] = {
                    "oam_mode": oam_data.get("oamMode"),
                    "sprite_count": len(oam_data.get("sprites", []) or []),
                    "sprite_tile_ids": sorted({
                        str(sprite.get("tile", "")) for sprite in (oam_data.get("sprites", []) or [])
                    }),
                }

        report["commands"].append(record(client, "pollMemoryEvents", maxEvents=256))
        report["safety"]["commands_sent"].append("pollMemoryEvents")
        report["probe_status"] = "completed_read_only_smoke"
    except Exception as exc:
        report["probe_status"] = "failed"
        report["failure"] = f"{type(exc).__name__}: {exc}"
    finally:
        try:
            if client.stream is not None:
                report["cleanup_watch"] = record(client, "clearCpuMemoryWatches")
        except Exception:
            pass
        client.close()

    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({
        "probe_status": report["probe_status"],
        "rom_sha256": actual_sha,
        "pipe_name": args.pipe_name,
        "commands_ok": sum(bool(item.get("ok")) for item in report["commands"]),
        "commands_total": len(report["commands"]),
        "event_flag_disassembly_verification": report.get("event_flag_disassembly_verification"),
        "failure": report.get("failure"),
        "report": str(args.out),
    }, ensure_ascii=False))
    return 0 if report["probe_status"] == "completed_read_only_smoke" else 2


if __name__ == "__main__":
    raise SystemExit(main())
