"""Unit tests for strict Mesen2-Diz disassembly evidence validation."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from mesen2_diz_ipc_probe import parse_cpu_address, verify_disassembly_target  # noqa: E402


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
