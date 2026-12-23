import hashlib
import json

import pytest

from sfcloc.patch import apply_bps
from sfcloc.pipeline import Ctx, run_all, run_stage
from sfcloc.qa import check_protected_ranges, check_staff_roll_requirement
from helpers import make_rom, write_game


TR = {
    "dlg:000100": "愛你<END>",
    "dlg:000104": "再見<LF>朋友<END>",
    "dlg:00010A": "勇<$49><END>",
    "dlg:00010D": "我是勇者的朋友<END>",
    "dlg:000112": "第01<END>",
}


def staff_roll_config(game_dir, *, verified=True):
    with (game_dir / "game.toml").open("a", encoding="utf-8") as f:
        f.write(
            "\n[[protected_ranges]]\n"
            'name = "staff-roll-japanese"\n'
            'role = "staff_roll"\n'
            "start = 0x2000\n"
            "end = 0x2010\n"
            f"verified = {str(verified).lower()}\n"
            "\n[release]\n"
            "require_staff_roll_protection = true\n"
        )


@pytest.fixture
def game(tmp_path):
    rom, _ = make_rom()
    source = tmp_path / "original.sfc"
    source.write_bytes(rom)
    source.chmod(0o444)
    game_dir = tmp_path / "game"
    game_dir.mkdir()
    write_game(game_dir, rom, hashlib.sha256(rom).hexdigest(), TR)
    return game_dir, source, rom


def test_protected_range_accepts_exact_byte_identity():
    original = bytes(range(64))
    assert check_protected_ranges(
        original, original,
        [{"name": "staff-roll", "start": 8, "end": 24, "verified": True}],
    ) == []


def test_protected_range_rejects_first_changed_byte():
    original = bytes(range(64))
    changed = bytearray(original)
    changed[13] ^= 0xFF
    findings = check_protected_ranges(
        original, bytes(changed),
        [{"name": "credits", "start": 8, "end": 24, "verified": True}],
    )
    assert len(findings) == 1
    assert findings[0].code == "protected-range-modified"
    assert findings[0].where == "credits"
    assert "0xD" in findings[0].message


def test_protected_range_requires_verified_source_evidence():
    original = bytes(64)
    findings = check_protected_ranges(
        original, original,
        [{"name": "ending", "start": 8, "end": 24, "verified": False}],
    )
    assert [finding.code for finding in findings] == ["protected-range-unverified"]


@pytest.mark.parametrize(
    "record,expected",
    [
        ({"name": "bad", "start": -1, "end": 10, "verified": True}, "protected-range-invalid"),
        ({"name": "bad", "start": 10, "end": 10, "verified": True}, "protected-range-invalid"),
        ({"name": "bad", "start": 8, "end": 100, "verified": True}, "protected-range-out-of-bounds"),
        ({"name": "bad", "start": "8", "end": 10, "verified": True}, "protected-range-invalid"),
    ],
)
def test_protected_range_rejects_invalid_offsets(record, expected):
    findings = check_protected_ranges(bytes(64), bytes(64), [record])
    assert expected in {finding.code for finding in findings}


def test_staff_roll_requirement_is_explicit_and_verified():
    assert check_staff_roll_requirement([], True)[0].code == "staff-roll-protection-missing"
    assert check_staff_roll_requirement(
        [{"name": "credits", "role": "staff_roll", "start": 1, "end": 2, "verified": False}],
        True,
    )[0].code == "staff-roll-protection-missing"
    assert check_staff_roll_requirement(
        [{"name": "credits", "role": "staff_roll", "start": 1, "end": 2, "verified": True}],
        True,
    ) == []
    assert check_staff_roll_requirement([], False) == []
    assert check_staff_roll_requirement([], "true")[0].code == "staff-roll-policy-invalid"


def test_pipeline_passes_when_verified_staff_roll_is_unchanged(game):
    game_dir, source, original = game
    staff_roll_config(game_dir)
    ctx = Ctx(game_dir, source)
    run_all(ctx)
    qa = run_stage(ctx, "qa")
    patch = run_stage(ctx, "patch")
    assert qa["status"] == "done", qa
    assert patch["status"] == "done", patch
    bps = ctx.p("release/synth.bps").read_bytes()
    assert apply_bps(bps, original) == ctx.p("build/translated.sfc").read_bytes()
    assert source.read_bytes() == original


def test_pipeline_blocks_patch_when_staff_roll_bytes_are_changed(game):
    game_dir, source, original = game
    staff_roll_config(game_dir)
    ctx = Ctx(game_dir, source)
    run_all(ctx, upto="build")
    candidate = bytearray(ctx.p("build/translated.sfc").read_bytes())
    candidate[0x2008] ^= 0x01
    ctx.p("build/translated.sfc").write_bytes(bytes(candidate))

    qa = run_stage(ctx, "qa")
    report = json.loads(ctx.p("reports/qa.json").read_text(encoding="utf-8"))
    patch = run_stage(ctx, "patch")

    assert qa["status"] == "failed"
    assert any(item["code"] == "protected-range-modified" for item in report)
    assert patch["status"] == "blocked"


def test_pipeline_requires_staff_roll_range_when_release_policy_demands_it(game):
    game_dir, source, _ = game
    with (game_dir / "game.toml").open("a", encoding="utf-8") as f:
        f.write("\n[release]\nrequire_staff_roll_protection = true\n")
    ctx = Ctx(game_dir, source)
    run_all(ctx, upto="build")

    qa = run_stage(ctx, "qa")
    report = json.loads(ctx.p("reports/qa.json").read_text(encoding="utf-8"))

    assert qa["status"] == "failed"
    assert any(item["code"] == "staff-roll-protection-missing" for item in report)
