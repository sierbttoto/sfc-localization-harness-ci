"""Stage implementations. Each is generic: all game-specific facts come from game.toml."""
from __future__ import annotations

import json
from pathlib import Path

from ..adapters import MesenAgentAdapter
from ..adapters.game import run_project_stage
from ..core import ConfigError, hashes, hash_file, read_json, write_json
from ..font.charset import CodeRange, build_target_table, collect_chars
from ..patch import apply_bps, apply_ips, create_bps, create_ips
from ..qa import (Finding, check_cells, check_control_codes, check_glyph_coverage, check_jp_residue,
                  check_pointer_targets, check_rom_checksum, check_write_ranges)
from ..rom import Mapper, analyze, fix_checksum, strip_copier_header
from ..text import Slot, Table, build_rom, extract_region, scan_pointer_tables
from ..text.extract import roundtrip_failures
from ..text.pointers import PointerRef, merge_refs
from ..translate import Glossary, build_batches, validate_results
from ..translate.glossary import check_taiwan_usage
from .base import Ctx, StageResult


def _working(c: Ctx) -> tuple[bytes, dict, Mapper]:
    info = read_json(c.p("analysis/rom_info.json"))
    data = c.p("rom/working.sfc").read_bytes()
    mapping = c.cfg.get("rom", {}).get("mapping") or info["mapping"]
    return data, info, Mapper(mapping, len(data))


def _hexrange(pair) -> tuple[int, int]:
    return int(pair[0]), int(pair[1])


def _load_table(c: Ctx, path) -> Table:
    """Load the source or target table with the game's shared token-width settings."""
    encoding = c.cfg.get("encoding", {})
    return Table.load(
        path,
        command_args=encoding.get("command_args"),
        prefix_args=encoding.get("prefix_args"),
    )


# 1 --------------------------------------------------------------------------------------
def st_identify(c: Ctx) -> StageResult:
    if c.rom_path is None or not c.rom_path.exists():
        return StageResult("failed", ["ROM path missing"])
    raw = c.rom_path.read_bytes()
    before = hashes(raw)
    info = analyze(raw)
    rom_cfg = c.cfg.get("rom", {})
    notes = []
    expect = (rom_cfg.get("sha256") or "").lower()
    if expect:
        if before["sha256"] != expect:
            return StageResult("failed", [f"sha256 {before['sha256']} != expected {expect}"])
    elif rom_cfg.get("allow_unverified"):
        notes.append("WARNING: ROM revision not verified (no rom.sha256 in game.toml)")
    else:
        return StageResult("failed", ["game.toml has no rom.sha256; set it or rom.allow_unverified=true"])
    data, copier = strip_copier_header(raw)
    if copier:
        notes.append(f"copier header ({copier}B) stripped in the working copy; patches apply to the headerless ROM")
    dst = c.p("rom/working.sfc")
    dst.parent.mkdir(parents=True, exist_ok=True)
    dst.write_bytes(data)
    if hash_file(c.rom_path) != before:
        return StageResult("failed", ["original ROM changed during identify"])
    out = c.p("analysis/identify.json")
    write_json(out, {"original": before, "working": hashes(data), "copier_header": copier})
    return StageResult("done", notes, [out])


# 2 --------------------------------------------------------------------------------------
def st_analyze(c: Ctx) -> StageResult:
    info = analyze(c.p("rom/working.sfc").read_bytes())
    out = c.p("analysis/rom_info.json")
    write_json(out, info.to_dict())
    if any("does not support" in w for w in info.warnings) and not c.cfg.get("rom", {}).get("mapping"):
        return StageResult("failed", info.warnings + ["set rom.mapping in game.toml only if you have proven the layout"], [out])
    return StageResult("done", info.warnings, [out])


# 3 / 8: honest stubs --------------------------------------------------------------------
def st_locate_text(c: Ctx) -> StageResult:
    custom = run_project_stage(c, "locate_text")
    if custom is not None:
        return custom
    return StageResult("not_implemented", ["automatic text location is not implemented; "
                                           "declare [[text_regions]] in game.toml (AI/human evidence-based)"])


def st_analyze_codecs(c: Ctx) -> StageResult:
    custom = run_project_stage(c, "analyze_codecs")
    if custom is not None:
        return custom
    return StageResult("not_implemented", ["compression auto-detection is not implemented; "
                                           "see docs/nextgen/roadmap (phase 3)"])


# 4 --------------------------------------------------------------------------------------
def st_extract(c: Ctx) -> StageResult:
    custom = run_project_stage(c, "extract")
    if custom is not None:
        return custom
    data, info, mapper = _working(c)
    table = _load_table(c, c.g(c.cfg["encoding"]["table"]))
    entries = []
    for r in c.cfg.get("text_regions", []):
        entries += extract_region(data, table, r["name"], int(r["start"]), int(r["end"]),
                                  bytes.fromhex(r.get("terminator", "00")))
    if not entries:
        return StageResult("failed", ["no strings extracted; check [[text_regions]]"])
    bad = roundtrip_failures(entries, table)
    ptr_tables = []
    targets = {e.pc for e in entries}
    for ps in c.cfg.get("pointer_scan", []):
        ptr_tables += scan_pointer_tables(data, mapper, targets, int(ps["bank"]), int(ps.get("width", 2)),
                                          int(ps.get("min_run", 3)))
    refs = merge_refs(ptr_tables)
    slots = [{"id": e.id, "pc": e.pc, "capacity": e.length,
              "refs": [[r.offset, r.width, r.bank] for r in refs.get(e.pc, [])]} for e in entries]
    o1, o2, o3 = c.p("text/extracted.json"), c.p("analysis/pointers.json"), c.p("analysis/slots.json")
    write_json(o1, [e.to_dict() for e in entries])
    write_json(o2, [t.to_dict() for t in ptr_tables])
    write_json(o3, slots)
    if bad:
        return StageResult("failed", [f"round-trip failed for {len(bad)} strings (first: {bad[:3]}); "
                                      "the character table is incomplete"], [o1, o2, o3])
    nref = sum(1 for s in slots if s["refs"])
    return StageResult("done", [f"{len(entries)} strings, {len(ptr_tables)} pointer tables, "
                                f"{nref} strings with pointers; identity round-trip OK"], [o1, o2, o3])


# 5 --------------------------------------------------------------------------------------
def st_translate(c: Ctx) -> StageResult:
    entries = read_json(c.p("text/extracted.json"))
    skip = set(c.cfg.get("translate", {}).get("skip_ids", []))
    todo = [e for e in entries if e["id"] not in skip]
    glossary = Glossary.load(c.g("glossary/terms.json")) if c.g("glossary/terms.json").exists() else None
    max_cells = c.cfg.get("qa", {}).get("max_cells_per_line")
    instructions_extra = None
    instructions_path = c.cfg.get("translate", {}).get("instructions")
    if instructions_path:
        guide = c.g(instructions_path)
        if not guide.is_file():
            return StageResult("failed", [f"translation instructions file missing: {guide}"])
        instructions_extra = guide.read_text(encoding="utf-8")
    batches = build_batches(todo, glossary, int(c.cfg.get("translate", {}).get("batch_size", 40)),
                            max_cells, instructions_extra=instructions_extra)
    outs = []
    for b in batches:
        p = c.p(f"text/batches/batch_{b['batch_id']}.json")
        write_json(p, b)
        outs.append(p)
    tr_path = c.g("text/translations.json")
    if not tr_path.exists():
        return StageResult("waiting", [f"{len(batches)} batch files written; have an AI agent produce "
                                       f"{tr_path} as {{id: zh}}"], outs)
    tr = json.loads(tr_path.read_text(encoding="utf-8"))
    expected_ids = {item["id"] for batch in batches for item in batch["items"]}
    unexpected_ids = sorted(set(tr) - expected_ids)
    if unexpected_ids:
        return StageResult("failed", [f"unexpected translation IDs: {unexpected_ids[:10]}"], outs)
    problems = []
    for b in batches:
        results = [{"id": item["id"], "zh": tr[item["id"]]}
                   for item in b["items"] if item["id"] in tr]
        _, p = validate_results(b, results)
        problems += p
    invalid = [p for p in problems if not p.startswith("missing:")]
    missing = [p for p in problems if p.startswith("missing:")]
    if invalid:
        return StageResult("failed", [f"{len(invalid)} invalid translation results: {invalid[:5]}"], outs)
    if missing:
        return StageResult("waiting", [
            f"{len(missing)}/{len(todo)} translations still missing; first: {missing[:5]}",
            "partial translations are retained; add the remaining IDs and rerun this stage",
        ], outs)
    return StageResult("done", [f"{len(todo)} translations validated"], outs)


# 6 --------------------------------------------------------------------------------------
def _translations(c: Ctx) -> dict[str, str]:
    return json.loads(c.g("text/translations.json").read_text(encoding="utf-8"))


def st_terminology(c: Ctx) -> StageResult:
    custom = run_project_stage(c, "terminology")
    if custom is not None:
        return custom
    entries = {e["id"]: e for e in read_json(c.p("text/extracted.json"))}
    tr = _translations(c)
    glossary = Glossary.load(c.g("glossary/terms.json")) if c.g("glossary/terms.json").exists() else None
    max_cells = c.cfg.get("qa", {}).get("max_cells_per_line")
    findings = []
    for sid, zh in tr.items():
        src = entries[sid]["text"]
        findings += check_control_codes(sid, src, zh) + check_jp_residue(sid, zh) + check_cells(sid, zh, max_cells)
        for code, msg in check_taiwan_usage(zh) + (glossary.check(src, zh) if glossary else []):
            findings.append(Finding("error", code, sid, msg))
    out = c.p("reports/terminology.json")
    write_json(out, [f.to_dict() for f in findings])
    errs = [f for f in findings if f.severity == "error"]
    if errs:
        return StageResult("failed", [f"{len(errs)} errors; first: {errs[0].where} {errs[0].code} {errs[0].message}"], [out])
    return StageResult("done", [f"{len(tr)} translations clean"], [out])


# 7 --------------------------------------------------------------------------------------
def _ranges(c: Ctx) -> list[CodeRange]:
    raw = c.cfg.get("font", {}).get("code_ranges")
    if not raw:
        raise ConfigError("game.toml needs [[font.code_ranges]] (free glyph code space)")
    return [CodeRange(int(r["start"]), int(r["end"]), int(r.get("width", 1)),
                      str(r.get("byteorder", "big"))) for r in raw]


def st_charset(c: Ctx) -> StageResult:
    source = _load_table(c, c.g(c.cfg["encoding"]["table"]))
    tr = _translations(c)
    chars = collect_chars(list(tr.values()))
    try:
        keep_ascii = bool(c.cfg.get("font", {}).get("keep_source_ascii", True))
        table, report = build_target_table(source, chars, _ranges(c), keep_ascii=keep_ascii)
    except ConfigError as exc:
        return StageResult("failed", [str(exc)])
    o1, o2 = c.p("encoding/target.tbl"), c.p("reports/charset.json")
    o1.parent.mkdir(parents=True, exist_ok=True)
    o1.write_text(table.dump(), encoding="utf-8")
    write_json(o2, report)
    return StageResult("done", [json.dumps(report)], [o1, o2])


# 9 -------------------------------------------------------------------------------------
def _slots(c: Ctx) -> list[Slot]:
    return [Slot(s["id"], s["pc"], s["capacity"], [PointerRef(*r) for r in s["refs"]])
            for s in read_json(c.p("analysis/slots.json"))]


def st_build(c: Ctx) -> StageResult:
    custom = run_project_stage(c, "build")
    if custom is not None:
        return custom
    data, info, mapper = _working(c)
    target = _load_table(c, c.p("encoding/target.tbl"))
    tr = _translations(c)
    new = {sid: target.encode(zh) for sid, zh in tr.items()}
    free = [_hexrange(r) for r in c.cfg.get("free_space", {}).get("ranges", [])]
    res = build_rom(data, mapper, _slots(c), new, free, int(c.cfg.get("build", {}).get("pad_byte", 0)))
    out, rep = c.p("build/translated.sfc"), c.p("build/build.json")
    out.parent.mkdir(parents=True, exist_ok=True)
    if not res.errors:
        fix_checksum(res.rom, info["header_offset"])
        out.write_bytes(bytes(res.rom))
    write_json(rep, {"errors": res.errors, "relocated": res.relocated, "placements": res.placements,
                     "changed": res.changed, "output": hashes(bytes(res.rom)) if not res.errors else None})
    if res.errors:
        return StageResult("failed", [f"{len(res.errors)} build errors; first: {res.errors[0]}"], [rep])
    return StageResult("done", [f"{len(new)} strings written, {len(res.relocated)} relocated"], [out, rep])


# 10 -------------------------------------------------------------------------------------
def st_qa(c: Ctx) -> StageResult:
    custom = run_project_stage(c, "qa")
    if custom is not None:
        return custom
    data, info, mapper = _working(c)
    new = c.p("build/translated.sfc").read_bytes()
    build = read_json(c.p("build/build.json"))
    slots = _slots(c)
    target = _load_table(c, c.p("encoding/target.tbl"))
    tr = _translations(c)
    hdr = info["header_offset"]
    allowed = [(s.pc, s.pc + s.capacity) for s in slots] + [_hexrange(r) for r in c.cfg.get("free_space", {}).get("ranges", [])]
    allowed += [(r.offset, r.offset + r.width) for s in slots for r in s.refs] + [(hdr + 0x1C, hdr + 0x20)]
    findings = check_write_ranges(data, new, allowed) + check_rom_checksum(new, hdr)
    starts = {int(v) for v in build["placements"].values()}
    refs = [(r.offset, r.width, r.bank) for s in slots for r in s.refs if s.id in build["placements"]]
    findings += check_pointer_targets(new, mapper, refs, starts)
    # each pointer must reach *its own* string's new location
    place = build["placements"]
    for s in slots:
        for r in s.refs:
            if s.id not in place:
                continue
            v = int.from_bytes(new[r.offset:r.offset + r.width], "little")
            snes = v if r.width == 3 else (r.bank << 16) | v
            if mapper.snes_to_pc(snes) != place[s.id]:
                findings.append(Finding("error", "pointer-wrong-string", s.id, f"pointer {r.offset:#x} skips its string"))
    for sid, zh in tr.items():
        pc = place[sid]
        enc = target.encode(zh)
        if target.decode(new[pc:pc + len(enc)]) != zh:
            findings.append(Finding("error", "readback-mismatch", sid, "decoded ROM text differs from translation"))
        findings += check_glyph_coverage(sid, zh, target.glyph_chars())
    out = c.p("reports/qa.json")
    write_json(out, [f.to_dict() for f in findings])
    errs = [f for f in findings if f.severity == "error"]
    if errs:
        return StageResult("failed", [f"{len(errs)} QA errors; first: {errs[0].code} @ {errs[0].where}"], [out])
    return StageResult("done", [f"{len(tr)} strings read back OK; write ranges, pointers, checksum verified"], [out])


# 11 -------------------------------------------------------------------------------------
def st_emulator(c: Ctx) -> StageResult:
    custom = run_project_stage(c, "emulator")
    if custom is not None:
        return custom
    emu = c.cfg.get("emulator")
    if not emu or not emu.get("lua"):
        return StageResult("skipped", ["no [emulator] lua scripts configured; runtime verification NOT performed"])
    ad = MesenAgentAdapter()
    if not ad.available:
        return StageResult("skipped", ["mesen-agent not installed; runtime verification NOT performed"])
    lua = [c.g(p) for p in emu["lua"]]
    r = ad.run(c.p("build/translated.sfc"), lua, int(emu.get("frames", 600)), emu.get("extra_args"))
    out = c.p("reports/emulator.json")
    write_json(out, {k: r[k] for k in ("returncode", "summary")})
    if r["returncode"] != 0 or r["summary"] is None:
        return StageResult("failed", [f"mesen-agent exit {r['returncode']}, summary={r['summary']}"], [out])
    return StageResult("done", ["emulator scripts passed"], [out])


# 12 -------------------------------------------------------------------------------------
def st_patch(c: Ctx) -> StageResult:
    custom = run_project_stage(c, "patch")
    if custom is not None:
        return custom
    base = c.p("rom/working.sfc").read_bytes()
    tgt = c.p("build/translated.sfc").read_bytes()
    meta = json.dumps({"game": c.game_id, "base_sha256": hashes(base)["sha256"]}).encode()
    bps = create_bps(base, tgt, meta)
    if apply_bps(bps, base) != tgt:
        return StageResult("failed", ["BPS re-apply did not reproduce the translated ROM"])
    outs = []
    p = c.p(f"release/{c.game_id}.bps")
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(bps)
    outs.append(p)
    manifest = {"game": c.game_id, "base": hashes(base), "target": hashes(tgt), "bps": hashes(bps)}
    try:
        ips = create_ips(base, tgt)
        if apply_ips(ips, base) == tgt:
            ip = c.p(f"release/{c.game_id}.ips")
            ip.write_bytes(ips)
            outs.append(ip)
            manifest["ips"] = hashes(ips)
    except Exception as exc:  # IPS is optional; BPS already verified
        manifest["ips_error"] = str(exc)
    m = c.p("release/manifest.json")
    write_json(m, manifest)
    return StageResult("done", [f"BPS {len(bps)}B verified by re-apply"], outs + [m])


# 13 -------------------------------------------------------------------------------------
def st_report(c: Ctx) -> StageResult:
    from .runner import STAGES, load_state
    st = load_state(c)["stages"]
    lines = [f"# {c.game_id} 漢化工程報告", "", "| 階段 | 狀態 | 備註 |", "|---|---|---|"]
    for name, _, _, desc in STAGES:
        rec = st.get(name, {"status": "pending", "notes": []})
        lines.append(f"| {name} | {rec['status']} | {'; '.join(rec.get('notes', []))[:160]} |")
    done = [n for n, *_ in STAGES if st.get(n, {}).get("status") == "done"]
    lines += ["", f"完成階段 {len(done)}/{len(STAGES)}。`skipped` / `not_implemented` / `waiting` 不計入完成。"]
    out = c.p(f"reports/{c.game_id}_report.md")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return StageResult("done", [], [out])
