import hashlib
import json

from sfcloc.pipeline import Ctx, run_stage
from helpers import make_rom, write_game


def test_locate_text_stage_writes_candidate_only_report(tmp_path):
    rom, _ = make_rom()
    source = tmp_path / "synthetic.sfc"
    source.write_bytes(rom)
    game = tmp_path / "synthetic-game"
    game.mkdir()
    write_game(game, rom, hashlib.sha256(rom).hexdigest(), None)
    with (game / "game.toml").open("a", encoding="utf-8") as f:
        f.write(
            "\n[text_scan]\n"
            'terminator_hex = "00"\n'
            "min_glyphs = 2\n"
            "min_run = 2\n"
            "ranges = [[0x100, 0x180]]\n"
            "candidate_starts = [0x100, 0x104, 0x10A, 0x10D, 0x112]\n"
        )

    ctx = Ctx(game, source)
    assert run_stage(ctx, "identify")["status"] == "done"
    assert run_stage(ctx, "analyze")["status"] == "done"

    result = run_stage(ctx, "locate_text")
    report = json.loads(ctx.p("analysis/text_candidates.json").read_text(encoding="utf-8"))

    assert result["status"] == "waiting"
    assert report["summary"]["candidate_messages"] == 4
    assert report["summary"]["candidate_runs"] == 2
    assert report["summary"]["verification_status"] == "candidate_only"
    assert all(item["verification_status"] == "candidate_only" for item in report["candidates"])
    assert report["candidates"][0]["start_pc"] == 0x100
    assert report["candidates"][0]["anchor"] == "explicit_start"
    assert report["source_rom"]["sha256"] == hashlib.sha256(rom).hexdigest()
    assert source.read_bytes() == rom


def test_locate_text_stage_requires_evidence_backed_scan_configuration(tmp_path):
    rom, _ = make_rom()
    source = tmp_path / "synthetic.sfc"
    source.write_bytes(rom)
    game = tmp_path / "synthetic-game"
    game.mkdir()
    write_game(game, rom, hashlib.sha256(rom).hexdigest(), None)

    ctx = Ctx(game, source)
    assert run_stage(ctx, "identify")["status"] == "done"
    assert run_stage(ctx, "analyze")["status"] == "done"
    result = run_stage(ctx, "locate_text")

    assert result["status"] == "not_implemented"
    assert not ctx.p("analysis/text_candidates.json").exists()


def test_locate_text_stage_fails_closed_on_invalid_command_grammar(tmp_path):
    rom, _ = make_rom()
    source = tmp_path / "synthetic.sfc"
    source.write_bytes(rom)
    game = tmp_path / "synthetic-game"
    game.mkdir()
    write_game(game, rom, hashlib.sha256(rom).hexdigest(), None)
    with (game / "game.toml").open("a", encoding="utf-8") as f:
        f.write("\n[text_scan]\ncommand_args = [5, 1]\n")

    ctx = Ctx(game, source)
    assert run_stage(ctx, "identify")["status"] == "done"
    assert run_stage(ctx, "analyze")["status"] == "done"
    result = run_stage(ctx, "locate_text")

    assert result["status"] == "failed"
    assert "command_args must be a TOML inline table" in result["notes"][0]
