"""Synthetic regression for distinct source and target byte-code profiles."""
from sfcloc.text import Table, extract_region
from sfcloc.text.extract import roundtrip_failures


def test_source_prefix_and_command_grammar_roundtrips_without_swallowing_06():
    source = Table.parse(
        "00=<END>\n04=<CTRL>\n05=<AUX>\n06=六\n41=A\n",
        command_args={0x05: 1},
        prefix_args={0x01: 1, 0x02: 1, 0x03: 1},
    )
    raw = bytes.fromhex("01 1F 02 20 03 21 05 11 06 41 04 00")
    rom = bytes(0x100) + raw + bytes(0x20)

    entries = extract_region(
        rom,
        source,
        "source-profile",
        0x100,
        0x100 + len(raw),
        b"\x00",
    )

    assert len(entries) == 1
    assert entries[0].raw == raw
    assert entries[0].text == "<$011F><$0220><$0321><AUX:11>六A<CTRL><END>"
    assert roundtrip_failures(entries, source) == []


def test_target_table_can_map_06xx_without_declaring_06_a_source_prefix():
    target = Table.parse(
        "00=<END>\n06=六\n06A4=繁\n",
        command_args={0x05: 1},
        prefix_args={0x01: 1, 0x02: 1, 0x03: 1},
    )

    # Source profile treats 06 as a one-byte glyph; the target table may still
    # use its longest 2-byte key to encode one Chinese character as 06A4.
    assert target.decode(bytes.fromhex("06 A4")) == "繁"
    assert target.encode("繁") == bytes.fromhex("06 A4")
    assert target.decode(bytes.fromhex("06")) == "六"
