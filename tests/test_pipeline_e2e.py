"""End-to-end proof on a synthetic ROM: identify -> ... -> verified BPS, plus failure paths."""
import hashlib
import json
import shutil

import pytest
from sfcloc.core import hash_file
from sfcloc.patch import apply_bps
from sfcloc.pipeline import Ctx, load_state, run_all, run_stage
from sfcloc.__main__ import main
from helpers import make_rom, write_game

TR = {"dlg:000100": "愛你<END>", "dlg:000104": "再見<LF>朋友<END>", "dlg:00010A": "勇<$49><END>",
      "dlg:00010D": "我是勇者的朋友<END>", "dlg:000112": "第01<END>"}


@pytest.fixture
def game(tmp_path):
    rom, _ = make_rom()
    rp = tmp_path / "orig.sfc"
    rp.write_bytes(rom)
    rp.chmod(0o444)
    gd = tmp_path / "game"
    gd.mkdir()
    write_game(gd, rom, hashlib.sha256(rom).hexdigest(), None)
    return gd, rp, rom


def statuses(ctx):
    return {k: v["status"] for k, v in load_state(ctx)["stages"].items()}


def test_full_pipeline_with_ai_step_in_the_middle(game):
    gd, rp, rom = game
    ctx = Ctx(gd, rp)
    run_all(ctx)
    st = statuses(ctx)
    assert st["extract"] == "done" and st["translate"] == "waiting" and st["terminology"] == "blocked"
    assert "patch" not in st or st["patch"] != "done"
    assert any((ctx.p("text/batches")).glob("batch_*.json"))
    # the AI agent delivers translations
    (gd / "text" / "translations.json").write_text(json.dumps(TR, ensure_ascii=False), encoding="utf-8")
    run_all(ctx)
    st = statuses(ctx)
    for s in ("identify", "analyze", "extract", "translate", "terminology", "charset", "build", "qa", "patch", "report"):
        assert st[s] == "done", (s, load_state(ctx)["stages"][s])
    assert st["emulator"] == "skipped" and st["locate_text"] == st["analyze_codecs"] == "not_implemented"
    # patch really reproduces the translated ROM from the original
    bps = ctx.p("release/synth.bps").read_bytes()
    out = apply_bps(bps, rom)
    assert out == ctx.p("build/translated.sfc").read_bytes() and out != rom and len(out) == len(rom)
    # two strings had to move into free space
    b = json.loads(ctx.p("build/build.json").read_text())
    assert sorted(b["relocated"]) == ["dlg:00010D", "dlg:000112"]
    # original ROM untouched
    assert rp.read_bytes() == rom
    assert "完成階段" in ctx.p("reports/synth_report.md").read_text(encoding="utf-8")


def test_wrong_rom_hash_fails_and_blocks_everything(game, tmp_path):
    gd, rp, rom = game
    other = tmp_path / "other.sfc"
    other.write_bytes(rom[:-1] + b"\x00" if rom[-1] else rom[:-1] + b"\x01")
    ctx = Ctx(gd, other)
    run_all(ctx)
    st = statuses(ctx)
    assert st == {"identify": "failed"}                 # run_all stops at the first failure
    assert run_stage(ctx, "analyze")["status"] == "blocked"
    assert not ctx.p("rom/working.sfc").exists()


def test_qa_catches_tampering_with_the_built_rom(game):
    gd, rp, rom = game
    (gd / "text" / "translations.json").write_text(json.dumps(TR, ensure_ascii=False), encoding="utf-8")
    ctx = Ctx(gd, rp)
    run_all(ctx, upto="build")
    built = bytearray(ctx.p("build/translated.sfc").read_bytes())
    built[0x2000] ^= 0xFF                       # stray write outside any declared range
    ctx.p("build/translated.sfc").write_bytes(bytes(built))
    rec = run_stage(ctx, "qa")
    assert rec["status"] == "failed" and "QA errors" in rec["notes"][0]
    assert run_stage(ctx, "patch")["status"] == "blocked"


def test_bad_translations_are_rejected_at_the_right_gate(game):
    gd, rp, rom = game
    bad = dict(TR)
    bad["dlg:000104"] = "再见<LF>朋友<END>"          # simplified 见
    bad["dlg:000100"] = "你好<END>"                 # glossary: あい must be 愛
    (gd / "text" / "translations.json").write_text(json.dumps(bad, ensure_ascii=False), encoding="utf-8")
    ctx = Ctx(gd, rp)
    run_all(ctx)
    st = statuses(ctx)
    assert st["translate"] == "done" and st["terminology"] == "failed" and "charset" not in st
    assert run_stage(ctx, "charset")["status"] == "blocked"
    codes = {f["code"] for f in json.loads(ctx.p("reports/terminology.json").read_text())}
    assert codes == {"simplified-char", "term-mismatch"}


def test_dropped_control_code_fails_translate_gate(game):
    gd, rp, rom = game
    bad = dict(TR)
    bad["dlg:000104"] = "再見朋友<END>"
    (gd / "text" / "translations.json").write_text(json.dumps(bad, ensure_ascii=False), encoding="utf-8")
    ctx = Ctx(gd, rp)
    run_all(ctx)
    assert statuses(ctx)["translate"] == "failed"


def test_glyph_budget_overflow_fails_charset(game):
    gd, rp, rom = game
    (gd / "game.toml").write_text((gd / "game.toml").read_text().replace("end = 0xFF", "end = 0x81"), encoding="utf-8")
    (gd / "text" / "translations.json").write_text(json.dumps(TR, ensure_ascii=False), encoding="utf-8")
    ctx = Ctx(gd, rp)
    run_all(ctx)
    st = load_state(ctx)["stages"]
    assert st["charset"]["status"] == "failed" and "glyph budget exceeded" in st["charset"]["notes"][0]


def test_cli(game, capsys):
    gd, rp, rom = game
    assert main(["stages"]) == 0
    assert "identify" in capsys.readouterr().out
    assert main(["run", str(gd), "--rom", str(rp), "--to", "extract"]) == 0
    out = capsys.readouterr().out
    assert "extract" in out and "done" in out
    assert main(["status", str(gd)]) == 0
    assert main(["run", str(gd / "nope"), "--rom", str(rp)]) == 2


def test_partial_translation_file_waits_instead_of_failing(game):
    gd, rp, rom = game
    (gd / "text" / "translations.json").write_text(
        json.dumps({"dlg:000100": "愛你<END>"}, ensure_ascii=False), encoding="utf-8")
    ctx = Ctx(gd, rp)
    run_all(ctx)
    st = statuses(ctx)
    assert st["extract"] == "done"
    assert st["translate"] == "waiting"
    assert st["terminology"] == "blocked"
