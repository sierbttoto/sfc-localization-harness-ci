import json
import stat
import sys

import pytest
from sfcloc.adapters import AsarAdapter, FlipsAdapter, MesenAgentAdapter, find_tool
from sfcloc.core import ToolError


def _fake(tmp_path, body, name="tool"):
    p = tmp_path / name
    p.write_text("#!/bin/sh\n" + body)
    p.chmod(p.stat().st_mode | stat.S_IXUSR)
    return str(p)


def test_missing_tools_are_reported_not_faked(monkeypatch):
    for v in ("SFCLOC_ASAR", "SFCLOC_FLIPS", "SFCLOC_MESEN_AGENT"):
        monkeypatch.delenv(v, raising=False)
    monkeypatch.setenv("PATH", "/nonexistent")
    assert not AsarAdapter().available and not FlipsAdapter().available and not MesenAgentAdapter().available
    with pytest.raises(ToolError):
        MesenAgentAdapter().run("x.sfc", [], 10)
    assert find_tool("definitely-not-a-tool") is None


def test_mesen_agent_jsonl_parsing_and_command(tmp_path):
    out = '{"event":"loaded"}\\nnoise line\\n{"event":"summary","frames":60}\\n'
    exe = _fake(tmp_path, f"printf '{out}'\nexit 0\n")
    ad = MesenAgentAdapter(exe=exe)
    assert ad.build_command("r.sfc", ["a.lua"], 60) == [exe, "r.sfc", "--lua", "a.lua", "--frames", "60"]
    r = ad.run("r.sfc", ["a.lua"], 60)
    assert r["returncode"] == 0 and r["summary"] == {"event": "summary", "frames": 60} and len(r["events"]) == 2


def test_asar_and_flips_failures_raise(tmp_path):
    bad = _fake(tmp_path, "echo boom >&2\nexit 3\n")
    with pytest.raises(ToolError, match="boom"):
        AsarAdapter(exe=bad).apply("p.asm", "r.sfc")
    with pytest.raises(ToolError, match="boom"):
        FlipsAdapter(exe=bad).create_bps("a", "b", "c")
    ok = _fake(tmp_path, "exit 0\n", "ok")
    AsarAdapter(exe=ok).apply("p.asm", "r.sfc")
