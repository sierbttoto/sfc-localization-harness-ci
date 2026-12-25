"""Unit tests for strict Mesen2-Diz disassembly evidence validation."""
import socket
import sys
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from mesen2_diz_ipc_probe import (  # noqa: E402
    DMA_QUEUE_ROUTINE_PROBES, IpcTransport, NAME_ENTRY_ROUTINE_PROBES,
    NAME_ENTRY_STATE_JUMP_TABLE_EXPECTED, parse_cpu_address, verify_disassembly_target,
)


def _item(rows, ok=True):
    return {
        "ok": ok,
        "response": {"success": ok, "data": rows},
    }


def test_parse_cpu_address_supports_mesen_formats():
    assert parse_cpu_address("AC8AD6") == 0xAC8AD6
    assert parse_cpu_address("0xAC8AD6") == 0xAC8AD6
    assert parse_cpu_address("$AC:8AD6") == 0xAC8AD6
    assert parse_cpu_address("AC:8AD6") == 0xAC8AD6
    assert parse_cpu_address("not-an-address") is None


def test_exact_target_instruction_is_verified():
    item = _item([
        {"address": "AC8AD5", "text": "NOP", "byteCode": "EA"},
        {"address": "AC8AD6", "text": "LDA #$01", "byteCode": "A9 01"},
        {"address": "AC8AD8", "text": "STA $1CB1", "byteCode": "8D B1 1C"},
    ])
    result = verify_disassembly_target("0xAC8AD6", item)
    assert result["verified"] is True
    assert result["reason"] == "requested_instruction_decoded"
    assert result["first_returned_cpu_address"] == "0xAC8AD5"
    assert result["returned_target_row_count"] == 1
    assert result["decoded_instruction"] == {
        "address": "AC8AD6",
        "text": "LDA #$01",
        "byte_code": "A9 01",
    }


def test_adjacent_boundary_rows_do_not_count_as_disassembly_evidence():
    # This mirrors the old failure: IPC returned a successful response, but only
    # generic boundary/unmapped rows before the requested function address.
    item = _item([
        {"address": "AC86FE", "text": "", "byteCode": "", "flags": "8193"},
        {"address": "ACFFFF", "text": "", "byteCode": "", "flags": "65"},
        {"address": "AD0000", "text": "unidentified", "byteCode": "", "flags": "34"},
    ])
    result = verify_disassembly_target("0xAC8AD6", item)
    assert result["verified"] is False
    assert result["reason"] == "requested_address_missing_or_not_decoded"
    assert result["returned_target_row_count"] == 0


def test_matching_address_without_opcode_bytes_is_not_verified():
    item = _item([
        {"address": "AC8AD6", "text": "unidentified", "byteCode": ""},
    ])
    result = verify_disassembly_target("0xAC8AD6", item)
    assert result["verified"] is False
    assert result["returned_target_row_count"] == 1
    assert result["decoded_target_row_count"] == 0


def test_failed_ipc_response_is_not_verified_even_if_payload_contains_rows():
    item = _item(
        [{"address": "AC8AD6", "text": "LDA #$01", "byteCode": "A9 01"}],
        ok=False,
    )
    result = verify_disassembly_target("0xAC8AD6", item)
    assert result["verified"] is False
    assert result["reason"] == "ipc_failed_or_disassembly_rows_missing"


def test_empty_or_invalid_rows_are_not_verified():
    assert not verify_disassembly_target("0xAC8AD6", _item([]))["verified"]
    assert not verify_disassembly_target("bad", _item([]))["verified"]
    assert not verify_disassembly_target("0xAC8AD6", _item(None))["verified"]


def test_aux_wram_writer_selector_filters_reads_and_direct_page_hits():
    from mesen2_diz_ipc_probe import BASE_SHA256, select_aux_wram_writer_candidates

    report = {
        "status": "read_only_worldmap_aux_wram_reference_candidates_collected_semantics_pending",
        "rom": {"sha256": BASE_SHA256},
        "target_references": {
            "$7E:03E8": {
                "absolute_mirror_reference_candidates": {
                    "candidate_instruction_sites": [
                        {"classification": "read_or_compare", "cpu": "$86:$A500", "pc": "0x032500"},
                        {"classification": "write_or_rmw", "cpu": "$86:$A541", "pc": "0x032541", "opcode": "8D", "mnemonic_candidate": "STA abs"},
                    ]
                },
                "long_wram_reference_candidates": {"candidate_instruction_sites": []},
                "direct_page_low_byte_candidates": {
                    "first_candidate_sites": [
                        {"cpu": "$86:$A550", "opcode": "85", "mnemonic_candidate": "STA dp"}
                    ]
                },
            },
            "$7E:0380": {
                "absolute_mirror_reference_candidates": {"candidate_instruction_sites": []},
                "long_wram_reference_candidates": {
                    "candidate_instruction_sites": [
                        {"classification": "write_candidate", "cpu": "$87:$9000", "pc": "0x038000", "opcode": "8F", "mnemonic_candidate": "STA long"}
                    ]
                },
                "direct_page_low_byte_candidates": {"first_candidate_sites": []},
            },
            "$7E:008A": {
                "absolute_mirror_reference_candidates": {
                    "candidate_instruction_sites": [
                        {"classification": "write_or_rmw", "cpu": "$86:$A541", "pc": "0x032541", "opcode": "8D", "mnemonic_candidate": "STA abs"}
                    ]
                },
                "long_wram_reference_candidates": {"candidate_instruction_sites": []},
                "direct_page_low_byte_candidates": {"first_candidate_sites": []},
            },
        },
    }
    selected, total = select_aux_wram_writer_candidates(report, 10)
    assert total == 2
    assert [item["target"] for item in selected] == ["$7E:03E8", "$7E:0380"]
    assert selected[0]["source_kind"] == "absolute_mirror_opcode_candidate"
    assert selected[1]["source_kind"] == "full_24bit_long_address_opcode_candidate"


def test_aux_wram_writer_selector_applies_a_strict_candidate_limit():
    from mesen2_diz_ipc_probe import BASE_SHA256, select_aux_wram_writer_candidates

    sites = [
        {"classification": "write_or_rmw", "cpu": f"$86:$A5{i:02X}", "pc": f"0x0325{i:02X}", "opcode": "8D", "mnemonic_candidate": "STA abs"}
        for i in range(40)
    ]
    report = {
        "status": "read_only_worldmap_aux_wram_reference_candidates_collected_semantics_pending",
        "rom": {"sha256": BASE_SHA256},
        "target_references": {
            target: {
                "absolute_mirror_reference_candidates": {"candidate_instruction_sites": sites if target == "$7E:03E8" else []},
                "long_wram_reference_candidates": {"candidate_instruction_sites": []},
                "direct_page_low_byte_candidates": {"first_candidate_sites": []},
            }
            for target in ("$7E:03E8", "$7E:0380", "$7E:008A")
        },
    }
    selected, total = select_aux_wram_writer_candidates(report, 12)
    assert total == 40
    assert len(selected) == 12


def test_aux_wram_writer_selector_rejects_a_report_for_another_base_rom():
    from mesen2_diz_ipc_probe import select_aux_wram_writer_candidates

    report = {
        "status": "read_only_worldmap_aux_wram_reference_candidates_collected_semantics_pending",
        "rom": {"sha256": "0" * 64},
        "target_references": {},
    }
    try:
        select_aux_wram_writer_candidates(report)
    except ValueError as exc:
        assert "approved pristine Japanese ROM" in str(exc)
    else:
        raise AssertionError("A mismatched base-ROM report must be rejected.")

def test_name_entry_routine_probe_inventory_is_unique_and_explicitly_unproven():
    addresses = [item["cpu_address"] for item in NAME_ENTRY_ROUTINE_PROBES]
    labels = [item["label"] for item in NAME_ENTRY_ROUTINE_PROBES]
    assert len(addresses) == len(set(addresses))
    assert len(labels) == len(set(labels))
    for address in (
        "0x85B1C7", "0x85BDA1", "0x829607", "0x829600",
        "0x82961A", "0x829694", "0x8296DD", "0x828547", "0x8296F0",
    ):
        assert address in addresses
    assert all(item["upstream_interpretation"] for item in NAME_ENTRY_ROUTINE_PROBES)
    assert list(NAME_ENTRY_STATE_JUMP_TABLE_EXPECTED) == [
        "0x82961A", "0x829694", "0x8296DD", "0x828547"
    ]


def test_ipc_transport_sets_socket_timeout_and_bounds_unresponsive_reader():
    stream = Mock()
    stream.readline.side_effect = socket.timeout("read timed out")
    fake_socket = Mock()
    fake_socket.makefile.return_value = stream
    transport = IpcTransport("unit-test", timeout_seconds=3)

    with patch("socket.socket", return_value=fake_socket):
        transport.connect()

    fake_socket.connect.assert_called_once_with(transport.pipe_path)
    fake_socket.settimeout.assert_called_once_with(3)
    with __import__("pytest").raises(TimeoutError, match="IPC response timed out.*3s"):
        transport.command("getStatus")

    transport.close()
    stream.close.assert_called_once()
    fake_socket.close.assert_called_once()


def test_dma_queue_routine_probe_inventory_targets_exact_read_only_entry_points():
    expected = {
        "dma_queue_slot_allocator": "0x8089D6",
        "dma_descriptor_enqueue_helper": "0x80C860",
        "dma_descriptor_queue_consumer": "0x8086C0",
        "dbr7e_map_resource_hook": "0x80C62A",
        "map_resource_loader": "0x80C620",
    }
    actual = {item["label"]: item["cpu_address"] for item in DMA_QUEUE_ROUTINE_PROBES}
    assert actual == expected
    assert len({item["cpu_address"] for item in DMA_QUEUE_ROUTINE_PROBES}) == len(expected)
    assert all(item["rows"] > 0 and item["purpose"] for item in DMA_QUEUE_ROUTINE_PROBES)

