from pathlib import Path

import pytest

from sfcloc.core import ConfigError
from sfcloc.pipeline import Ctx, StageResult
from sfcloc.adapters.game import load_project_adapter, run_project_stage


def _project(tmp_path, module_text, adapter_path="adapter.py"):
    gd = tmp_path / "game"
    gd.mkdir()
    (gd / "game.toml").write_text(
        '[game]\nid = "adapter-test"\n[game.adapter]\n'
        f'module = "{adapter_path}"\nclass = "Adapter"\n',
        encoding="utf-8",
    )
    if module_text is not None:
        (gd / "adapter.py").write_text(module_text, encoding="utf-8")
    return gd


def test_project_adapter_hook_returns_stage_result(tmp_path):
    gd = _project(
        tmp_path,
        "from sfcloc.pipeline.base import StageResult\n"
        "class Adapter:\n"
        "    def __init__(self, ctx): self.ctx = ctx\n"
        "    def locate_text(self): return StageResult('done', ['fixture'])\n",
    )
    ctx = Ctx(gd, None)
    adapter = load_project_adapter(ctx)
    assert adapter is not None
    result = run_project_stage(ctx, "locate_text")
    assert isinstance(result, StageResult)
    assert result.status == "done" and result.notes == ["fixture"]


def test_project_adapter_path_cannot_escape_game_directory(tmp_path):
    gd = _project(tmp_path, None, "../outside.py")
    ctx = Ctx(gd, None)
    with pytest.raises(ConfigError, match="inside its game project"):
        load_project_adapter(ctx)


def test_project_adapter_requires_stage_result(tmp_path):
    gd = _project(
        tmp_path,
        "class Adapter:\n"
        "    def __init__(self, ctx): pass\n"
        "    def locate_text(self): return {'status': 'done'}\n",
    )
    ctx = Ctx(gd, None)
    with pytest.raises(ConfigError, match="must return StageResult"):
        run_project_stage(ctx, "locate_text")


def test_project_adapter_can_gate_emulator_and_patch_pipeline_stages(tmp_path):
    from sfcloc.pipeline.stages import st_emulator, st_patch

    gd = _project(
        tmp_path,
        "from sfcloc.pipeline.base import StageResult\n"
        "class Adapter:\n"
        "    def __init__(self, ctx): self.ctx = ctx\n"
        "    def emulator(self): return StageResult('waiting', ['runtime QA pending'])\n"
        "    def patch(self): return StageResult('waiting', ['release gate pending'])\n",
    )
    ctx = Ctx(gd, None)
    assert st_emulator(ctx).status == "waiting"
    assert st_patch(ctx).status == "waiting"
