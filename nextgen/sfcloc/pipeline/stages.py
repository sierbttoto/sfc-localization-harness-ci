"""Stage implementations. Each is generic: all game-specific facts come from game.toml."""
from __future__ import annotations

import json
from pathlib import Path

from ..adapters import MesenAgentAdapter
from ..core import ConfigError, hashes, hash_file, read_json, write_json
from ..font.charset import CodeRange, build_target_table, collect_chars
from ..patch import apply_bps, apply_ips, create_bps, create_ips
from ..qa import (Finding, check_cells, check_control_codes, check_glyph_coverage, check_jp_residue,
                  check_pointer_targets, check_protected_ranges, check_rom_checksum,
                  check_staff_roll_requirement, check_write_ranges)
from ..rom import Mapper, analyze, fix_checksum, strip_copier_header
from ..text import Slot, Table, build_rom, extract_region, scan_pointer_tables
from ..text.candidate_scan import scan_message_candidates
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


# 3 / 8: evidence-backed candidate scan -----------------------------------------------
def _scan_config_int(value) -> int:
    if isinstance(value, bool):
        raise ConfigError("text_scan numeric options cannot be booleans")
    try:
        return int(value, 0) if isinstance(value, str) else int(value)
    except (TypeError, ValueError) as exc:
        raise ConfigError(f"invalid text_scan integer value: {value!r}") from exc


def _token_arg_map(values, name: str):
    if values is None:
        return None
    if not isinstance(values, dict):
        raise ConfigError(f"{name} must be a TOML inline table")
    result = {}
    for raw_key, raw_count in values.items():
        def parse_byte_count(value):
            if isinstance(value, bool):
                raise ConfigError(f"{name} keys and counts cannot be booleans")
            try:
                if isinstance(value, str):
                    try:
                        return int(value.strip(), 0)
                    except ValueError:
                        return int(value.strip(), 10)
                return int(value)
            except (TypeError, ValueError) as exc:
                raise ConfigError(f"{name} keys and counts must be integers") from exc

        key = parse_byte_count(raw_key)
        count = parse_byte_count(raw_count)
        minimum = 1 if name == "prefix_args" else 0
        if not 0 <= key <= 0xFF or not minimum <= count <= 0xFF:
            raise ConfigError(f"{name} requires byte keys 0..255 and counts {minimum}..255")
        result[key] = count
    return result


def _token_width_config(c: Ctx) -> dict:
    encoding = c.cfg.get("encoding", {})
    scan = c.cfg.get("text_scan") or {}
    if not isinstance(encoding, dict) or not isinstance(scan, dict):
        raise ConfigError("encoding and text_scan must be TOML tables")
    result = {}
    for option in ("command_args", "prefix_args"):
        configured = _token_arg_map(encoding.get(option), option)
        legacy = _token_arg_map(scan.get(option), option)
        if configured is not None and legacy is not None and configured != legacy:
            raise ConfigError(
                f"conflicting {option}; define the mapping once under [encoding] "
                "or keep the legacy [text_scan] mapping identical"
            )
        result[option] = configured if configured is not None else legacy
    return result


def _load_table(c: Ctx, path) -> Table:
    widths = _token_width_config(c)
    return Table.load(
        path,
        command_args=widths["command_args"],
        prefix_args=widths["prefix_args"],
    )


def st_locate_text(c: Ctx) -> StageResult:
    cfg = c.cfg.get("text_scan")
    if cfg is None:
        return StageResult("not_implemented", [
            "未設定 [text_scan]；請先以 Mesen/追蹤證據建立字表與訊息文法，或在 game.toml 設定候選掃描參數"
        ])
    if not isinstance(cfg, dict):
        return StageResult("failed", ["[text_scan] 必須是 TOML table"])

    try:
        table_path = c.cfg.get("encoding", {}).get("table")
        if not table_path:
            raise ConfigError("text_scan requires encoding.table")
        table = _load_table(c, c.g(table_path))
        rom = c.p("rom/working.sfc").read_bytes()

        terminator_hex = cfg.get("terminator_hex", "00")
        if not isinstance(terminator_hex, str):
            raise ConfigError("text_scan.terminator_hex must be a hex string")
        try:
            terminator = bytes.fromhex(terminator_hex)
        except ValueError as exc:
            raise ConfigError(f"invalid text_scan.terminator_hex: {exc}") from exc

        raw_ranges = cfg.get("ranges")
        scan_ranges = None
        if raw_ranges is not None:
            if not isinstance(raw_ranges, list):
                raise ConfigError("text_scan.ranges must be an array of [start, end] pairs")
            scan_ranges = []
            for pair in raw_ranges:
                if not isinstance(pair, list) or len(pair) != 2:
                    raise ConfigError("each text_scan.ranges item must contain [start, end]")
                scan_ranges.append((_scan_config_int(pair[0]), _scan_config_int(pair[1])))

        raw_starts = cfg.get("candidate_starts")
        candidate_starts = None
        if raw_starts is not None:
            if not isinstance(raw_starts, list):
                raise ConfigError("text_scan.candidate_starts must be an array")
            candidate_starts = [_scan_config_int(value) for value in raw_starts]

        for option in ("command_args", "prefix_args"):
            if cfg.get(option) is not None and not isinstance(cfg.get(option), dict):
                raise ConfigError(f"text_scan.{option} must be a TOML inline table")
        include_rom_start = cfg.get("include_rom_start", True)
        if not isinstance(include_rom_start, bool):
            raise ConfigError("text_scan.include_rom_start must be a TOML boolean")

        raw_glyphs = cfg.get("valid_glyph_codes")
        valid_glyph_codes = None
        if raw_glyphs is not None:
            if not isinstance(raw_glyphs, list) or any(not isinstance(value, str) for value in raw_glyphs):
                raise ConfigError("text_scan.valid_glyph_codes must be an array of hex strings")
            try:
                valid_glyph_codes = [bytes.fromhex(value) for value in raw_glyphs]
            except ValueError as exc:
                raise ConfigError(f"invalid text_scan.valid_glyph_codes entry: {exc}") from exc

        report = scan_message_candidates(
            rom,
            table,
            terminator=terminator,
            command_args=table.command_args,
            prefix_args=table.prefix_args,
            min_glyphs=_scan_config_int(cfg.get("min_glyphs", 4)),
            min_run=_scan_config_int(cfg.get("min_run", 2)),
            max_message_bytes=_scan_config_int(cfg.get("max_message_bytes", 600)),
            min_kana_ratio=float(cfg.get("min_kana_ratio", 0.0)),
            anchor_mode=str(cfg.get("anchor_mode", "terminator")),
            include_rom_start=include_rom_start,
            start_ranges=scan_ranges,
            candidate_starts=candidate_starts,
            valid_glyph_codes=valid_glyph_codes,
            max_candidates=(
                _scan_config_int(cfg["max_candidates"])
                if "max_candidates" in cfg else None
            ),
        )
    except (OSError, ConfigError, TypeError, ValueError) as exc:
        return StageResult("failed", [f"text candidate scan failed: {exc}"])

    out = c.p("analysis/text_candidates.json")
    write_json(out, report)
    count = report["summary"]["candidate_messages"]
    runs = report["summary"]["candidate_runs"]
    if count:
        return StageResult("waiting", [
            f"找到 {count} 條候選訊息、{runs} 個連續區段；全部仍是 candidate_only，必須用 Mesen/Snes9x 讀取中斷點或追蹤證據確認後才能寫入 text_regions"
        ], [out])
    return StageResult("waiting", [
        "掃描完成但沒有候選訊息；請檢查字表、控制碼參數、掃描範圍與結束碼，或以 Mesen 提供明確候選起點"
    ], [out])


def st_analyze_codecs(c: Ctx) -> StageResult:
    return StageResult("not_implemented", ["compression auto-detection is not implemented; "
                                           "see docs/nextgen/roadmap (phase 3)"])


# 4 --------------------------------------------------------------------------------------
def st_extract(c: Ctx) -> StageResult:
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
        ptr_tables += scan_pointer_tables(data, mapper, targets, int(ps.get("bank", 0)), int(ps.get("width", 2)),
                                          int(ps.get("min_run", 3)),
                                          int(ps["base"]) if "base" in ps else None,
                                          int(ps.get("min_distinct", 1)))
    refs = merge_refs(ptr_tables)
    slots = [{"id": e.id, "pc": e.pc, "capacity": e.length,
              "refs": [[r.offset, r.width, r.bank, r.base] for r in refs.get(e.pc, [])]} for e in entries]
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
    batches = build_batches(todo, glossary, int(c.cfg.get("translate", {}).get("batch_size", 40)), max_cells)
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
    problems = []
    for b in batches:
        _, p = validate_results(b, [{"id": i["id"], "zh": tr.get(i["id"])} for i in b["items"]])
        problems += p
    if problems:
        return StageResult("failed", [f"{len(problems)} translation problems: {problems[:5]}"], outs)
    return StageResult("done", [f"{len(todo)} translations validated"], outs)


# 6 --------------------------------------------------------------------------------------
def _translations(c: Ctx) -> dict[str, str]:
    return json.loads(c.g("text/translations.json").read_text(encoding="utf-8"))


def st_terminology(c: Ctx) -> StageResult:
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
    return [CodeRange(int(r["start"]), int(r["end"]), int(r.get("width", 1))) for r in raw]


def st_charset(c: Ctx) -> StageResult:
    source = _load_table(c, c.g(c.cfg["encoding"]["table"]))
    tr = _translations(c)
    chars = collect_chars(list(tr.values()))
    try:
        table, report = build_target_table(source, chars, _ranges(c))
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
    data, info, mapper = _working(c)
    new = c.p("build/translated.sfc").read_bytes()
    build = read_json(c.p("build/build.json"))
    slots = _slots(c)
    target = _load_table(c, c.p("encoding/target.tbl"))
    tr = _translations(c)
    hdr = info["header_offset"]
    allowed = [(s.pc, s.pc + s.capacity) for s in slots] + [_hexrange(r) for r in c.cfg.get("free_space", {}).get("ranges", [])]
    allowed += [(r.offset, r.offset + r.width) for s in slots for r in s.refs] + [(hdr + 0x1C, hdr + 0x20)]
    protected_ranges = c.cfg.get("protected_ranges", [])
    release_cfg = c.cfg.get("release", {})
    findings = (
        check_write_ranges(data, new, allowed)
        + check_rom_checksum(new, hdr)
        + check_protected_ranges(data, new, protected_ranges)
        + check_staff_roll_requirement(
            protected_ranges,
            release_cfg.get("require_staff_roll_protection"),
        )
    )
    starts = {int(v) for v in build["placements"].values()}
    refs = [(r.offset, r.width, r.bank, r.base) for s in slots for r in s.refs if s.id in build["placements"]]
    findings += check_pointer_targets(new, mapper, refs, starts)
    # each pointer must reach *its own* string's new location
    place = build["placements"]
    for s in slots:
        for r in s.refs:
            if s.id not in place:
                continue
            v = int.from_bytes(new[r.offset:r.offset + r.width], "little")
            if r.base is not None:
                got = r.base + v
            else:
                got = mapper.snes_to_pc(v if r.width == 3 else (r.bank << 16) | v)
            if got != place[s.id]:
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
