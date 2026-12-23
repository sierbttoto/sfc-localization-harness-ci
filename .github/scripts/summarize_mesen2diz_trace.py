#!/usr/bin/env python3
"""Stream a large Mesen2-Diz gzip trace into a compact, reviewable QA summary.

The raw report can exceed 600 MiB after decompression. This reader walks the
JSON token stream and materializes only small diagnostic sections; the large
raw DMA/VRAM/command event arrays are deliberately skipped.
"""
from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import re
from decimal import Decimal
from pathlib import Path
from typing import Any, Iterable

KEEP_ROOT_KEYS = {
    "schema_version", "tool", "probe_status", "failure", "platform", "rom",
    "scenario", "safety", "initial_flag_bytes", "final_flag_bytes", "summary",
    "memory_write_events", "vram_write_trace_status",
    "vram_data_write_analysis", "flag_transitions", "expectation_failures",
    "input_actions", "checkpoints", "wram_captures", "ppu_layout_captures",
    "event_dropped", "event_poll_count", "event_ring_high_water",
}
DROP_NESTED_KEYS = {"vram_bytes"}
FLAG_ADDRESSES = {"$7E1CB1", "$7E1CB2", "$7E1CB3", "$7E1CB4"}


def read_node(events: Iterable, first: tuple, keep: bool = True) -> Any:
    """Consume one ijson value; return it only when keep=True."""
    _prefix, event, value = first
    if event == "start_map":
        result: dict[str, Any] = {}
        while True:
            item = next(events)
            _p, kind, token = item
            if kind == "end_map":
                return result if keep else None
            if kind != "map_key":
                raise ValueError(f"Unexpected JSON map event: {kind}")
            child_keep = keep and token not in DROP_NESTED_KEYS
            child = read_node(events, next(events), child_keep)
            if child_keep:
                result[token] = child
    if event == "start_array":
        result_list: list[Any] = []
        while True:
            item = next(events)
            if item[1] == "end_array":
                return result_list if keep else None
            child = read_node(events, item, keep)
            if keep:
                result_list.append(child)
    if event in {"end_map", "end_array", "map_key"}:
        raise ValueError(f"Unexpected standalone JSON event: {event}")
    return value if keep else None


def read_selected_report(path: Path) -> dict[str, Any]:
    try:
        import ijson
    except ImportError as exc:
        raise SystemExit("Missing dependency: install ijson before running this report.") from exc

    selected: dict[str, Any] = {}
    with gzip.open(path, "rb") as stream:
        events = iter(ijson.parse(stream))
        first = next(events, None)
        if first is None or first[1] != "start_map":
            raise ValueError("Expected a top-level JSON object in the gzip trace.")
        while True:
            item = next(events, None)
            if item is None:
                raise ValueError("Unexpected end of JSON trace.")
            _prefix, kind, token = item
            if kind == "end_map":
                break
            if kind != "map_key":
                raise ValueError(f"Unexpected top-level JSON event: {kind}")
            keep = token in KEEP_ROOT_KEYS
            parsed = read_node(events, next(events), keep)
            if keep:
                selected[token] = parsed
    return selected


def parse_hex(value: Any) -> int | None:
    if value is None:
        return None
    if isinstance(value, int):
        return value
    text = str(value).strip().replace("$", "")
    if text.lower().startswith("0x"):
        text = text[2:]
    try:
        return int(text, 16)
    except ValueError:
        return None


def analyze_visible_probe_tiles(analysis: dict[str, Any], atlas_report: dict[str, Any]) -> dict[str, Any]:
    """Derive VRAM ranges from actual captured PPU char bases and visible probe tile IDs."""
    static = atlas_report.get("static_worldmap_resource") or {}
    probe_range = static.get("overview_map_atlas_probe_tile_range") or []
    if len(probe_range) != 2:
        return {"status": "missing_probe_tile_range", "captures": []}
    first_id, last_id = (parse_hex(value) for value in probe_range)
    if first_id is None or last_id is None:
        return {"status": "invalid_probe_tile_range", "captures": []}

    scene_summaries = analysis.get("scene_summaries") or {}
    capture_results = []
    for capture in atlas_report.get("captures", []) or []:
        layer_results = []
        for layer in capture.get("layers", []) or []:
            occurrences = layer.get("overview_map_atlas_probe_tile_occurrences") or {}
            bpp = int(layer.get("bpp", 0) or 0)
            char_base_word = int(layer.get("char_base_word", 0) or 0)
            if bpp not in {2, 4, 8} or not occurrences:
                continue
            tile_bytes = bpp * 8
            tile_summaries = {int(item.get("tile_index", -1)): item for item in (layer.get("tiles") or [])}
            active_tiles = []
            for tile_key, positions in sorted(occurrences.items()):
                tile_id = parse_hex(tile_key)
                if tile_id is None or not first_id <= tile_id <= last_id:
                    continue
                start = char_base_word * 2 + tile_id * tile_bytes
                end = start + tile_bytes
                detail = tile_summaries.get(tile_id, {})
                active_tiles.append({
                    "tile_id": f"0x{tile_id:03X}",
                    "tilemap_occurrences": len(positions or []),
                    "vram_start": f"0x{start:04X}",
                    "vram_end_exclusive": f"0x{end:04X}",
                    "nonzero_pixels": detail.get("nonzero_pixels"),
                    "raw_tile_sha256": detail.get("raw_tile_sha256"),
                })

            merged = []
            for tile in active_tiles:
                start = parse_hex(tile["vram_start"])
                end = parse_hex(tile["vram_end_exclusive"])
                if merged and merged[-1]["end_byte"] == start:
                    merged[-1]["end_byte"] = end
                    merged[-1]["tile_ids"].append(tile["tile_id"])
                    merged[-1]["tile_count"] += 1
                else:
                    merged.append({"start_byte": start, "end_byte": end, "tile_ids": [tile["tile_id"]], "tile_count": 1})
            ranges = [{
                "start": f"0x{item['start_byte']:04X}",
                "end_exclusive": f"0x{item['end_byte']:04X}",
                "tile_ids": item["tile_ids"],
                "tile_count": item["tile_count"],
            } for item in merged]

            overlaps = []
            for write_scene, detail in scene_summaries.items():
                for write_range in detail.get("all_write_ranges", []) or []:
                    write_start = parse_hex(write_range.get("start"))
                    write_end = parse_hex(write_range.get("end_exclusive"))
                    if write_start is None or write_end is None:
                        continue
                    for candidate in ranges:
                        lo = max(write_start, parse_hex(candidate["start"]))
                        hi = min(write_end, parse_hex(candidate["end_exclusive"]))
                        if lo < hi:
                            overlaps.append({
                                "write_scene": write_scene,
                                "write_range_start": write_range.get("start"),
                                "write_range_end_exclusive": write_range.get("end_exclusive"),
                                "overlap_start": f"0x{lo:04X}",
                                "overlap_end_exclusive": f"0x{hi:04X}",
                                "overlap_bytes": hi - lo,
                            })
            layer_results.append({
                "layer": layer.get("layer"),
                "bpp": bpp,
                "char_base_word": char_base_word,
                "tilemap_base_word": layer.get("map_base_word"),
                "active_probe_tiles": active_tiles,
                "derived_vram_ranges": ranges,
                "write_overlaps_by_scene": overlaps,
            })
        capture_results.append({"scene": capture.get("scene"), "layers_with_probe_tiles": layer_results})

    return {
        "status": "derived_from_live_ppu_char_base_and_atlas",
        "probe_tile_id_window": [f"0x{first_id:03X}", f"0x{last_id:03X}"],
        "captures": capture_results,
        "note": (
            "Ranges are derived from the captured layer character base, bit depth, and visible "
            "heuristic tile IDs. Their use in a map tilemap does not prove those tiles are location-label glyphs."
        ),
    }

def compact_ppu_capture(capture: dict[str, Any]) -> dict[str, Any]:
    bg = capture.get("bg_state") or {}
    layers = []
    for layer in bg.get("layers", []) or []:
        layers.append({
            key: layer.get(key)
            for key in (
                "layer", "enabled", "bpp", "charBaseAddress", "mapBaseAddress",
                "mapSize", "tileSize", "hScroll", "vScroll", "mainScreen",
                "subScreen",
            )
            if key in layer
        })
    registers = capture.get("ppu_register_readbacks") or {}
    return {
        "scene": capture.get("scene"),
        "ppu_state": capture.get("ppu_state"),
        "bg_mode": bg.get("bgMode"),
        "main_screen_layers": bg.get("mainScreenLayers"),
        "sub_screen_layers": bg.get("subScreenLayers"),
        "layers": layers,
        "ppu_register_readbacks": registers,
        "capture_error": capture.get("capture_error"),
        "oam_capture_error": capture.get("oam_capture_error"),
        "oam_sprite_count": len((capture.get("oam_state") or {}).get("sprites", []) or []),
        "tilemap_layer_count": len(capture.get("tilemaps", []) or []),
        "vram_bytes_omitted_from_summary": True,
    }


def build_summary(report: dict[str, Any], source: Path, atlas_report: dict[str, Any], atlas_source: Path) -> dict[str, Any]:
    analysis = report.get("vram_data_write_analysis") or {}
    transitions = [
        item for item in (report.get("flag_transitions") or [])
        if str(item.get("address", "")).upper() in FLAG_ADDRESSES
    ]
    captures = report.get("wram_captures") or []
    relevant_captures = [
        item for item in captures
        if str(item.get("address", "")).upper() in FLAG_ADDRESSES
        or re.search(r"flag|travel|destination|map.?index|choice|confirm|natural", str(item.get("label", "")), re.I)
    ]
    return {
        "schema_version": 1,
        "summary_tool": "summarize_mesen2diz_trace.py",
        "source_report": source.name,
        "source_report_size_bytes": source.stat().st_size,
        "source_report_sha256": hashlib.sha256(source.read_bytes()).hexdigest(),
        "source_atlas_report": atlas_source.name,
        "source_atlas_report_sha256": hashlib.sha256(atlas_source.read_bytes()).hexdigest(),
        "trace": {
            "tool": report.get("tool"),
            "probe_status": report.get("probe_status"),
            "failure": report.get("failure"),
            "rom": report.get("rom"),
            "scenario": report.get("scenario"),
            "summary": report.get("summary"),
            "memory_write_events": report.get("memory_write_events"),
            "event_dropped": report.get("event_dropped"),
            "event_poll_count": report.get("event_poll_count"),
            "event_ring_high_water": report.get("event_ring_high_water"),
            "vram_write_trace_status": report.get("vram_write_trace_status"),
            "vram_analysis": {
                "status": analysis.get("status"),
                "vram_data_port_event_count": analysis.get("vram_data_port_event_count"),
                "dma_vram_data_write_event_count": analysis.get("dma_vram_data_write_event_count"),
                "cpu_vram_data_write_event_count": analysis.get("cpu_vram_data_write_event_count"),
                "located_event_count": analysis.get("located_event_count"),
                "unlocated_event_count": analysis.get("unlocated_event_count"),
                "unsupported_remap_event_count": analysis.get("unsupported_remap_event_count"),
                "unique_vram_byte_addresses_written": analysis.get("unique_vram_byte_addresses_written"),
                "scene_summaries": analysis.get("scene_summaries"),
                "visible_probe_tiles": analyze_visible_probe_tiles(analysis, atlas_report),
                "unlocated_event_examples": analysis.get("unlocated_event_examples"),
                "unsupported_remap_event_examples": analysis.get("unsupported_remap_event_examples"),
            },
            "flags": {
                "addresses": sorted(FLAG_ADDRESSES),
                "initial": report.get("initial_flag_bytes"),
                "final": report.get("final_flag_bytes"),
                "transitions": transitions,
            },
            "expectation_failures": report.get("expectation_failures") or [],
            "checkpoints": report.get("checkpoints") or [],
            "wram_capture_count": len(captures),
            "relevant_wram_captures": relevant_captures,
            "ppu_layout_captures": [
                compact_ppu_capture(item)
                for item in (report.get("ppu_layout_captures") or [])
            ],
            "input_action_count": len(report.get("input_actions") or []),
            "input_actions": report.get("input_actions") or [],
            "safety": report.get("safety"),
        },
        "raw_event_arrays_omitted": [
            "dma_register_write_events",
            "vram_data_port_write_events",
            "ppu_layout_register_write_events",
            "commands",
        ],
        "notes": [
            "This file is a selective streaming summary; the original gzip trace is preserved unchanged.",
            "VRAM range overlap is evidence of writes to those addresses, not by itself proof that the written graphics are the fixed location labels.",
            "Unsupported VMAIN remapping and unlocated writes must remain explicit limitations.",
            "A successful workflow step does not imply story-flag semantics or destination travel has been proven.",
        ],
    }


def json_default(value: Any) -> Any:
    if isinstance(value, Decimal):
        return float(value)
    raise TypeError(f"Not JSON serializable: {type(value).__name__}")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--report", required=True, type=Path)
    parser.add_argument("--atlas-report", required=True, type=Path)
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args()
    atlas_report = json.loads(args.atlas_report.read_text(encoding="utf-8"))
    summary = build_summary(read_selected_report(args.report), args.report, atlas_report, args.atlas_report)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(
        json.dumps(summary, ensure_ascii=False, indent=2, default=json_default) + "\n",
        encoding="utf-8",
    )
    trace = summary["trace"]
    vram = trace["vram_analysis"]
    print(json.dumps({
        "status": "summary_written",
        "probe_status": trace.get("probe_status"),
        "vram_write_trace_status": trace.get("vram_write_trace_status"),
        "located_vram_events": vram.get("located_event_count"),
        "unsupported_vram_remap_events": vram.get("unsupported_remap_event_count"),
        "unlocated_vram_events": vram.get("unlocated_event_count"),
        "flag_transition_count": len(trace["flags"]["transitions"]),
        "atlas_captures_with_probe_tiles": sum(bool(item.get("layers_with_probe_tiles")) for item in vram["visible_probe_tiles"]["captures"]),
        "output": str(args.out),
    }, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
