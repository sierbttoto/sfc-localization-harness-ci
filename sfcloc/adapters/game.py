"""Game-specific adapter loader for the generic sfcloc pipeline.

A project may opt into a small adapter module stored inside its own game directory.
The module is intentionally confined to that directory; the generic engine never
contains game addresses or game-specific parsing rules.
"""
from __future__ import annotations

import importlib.util
import re
import sys
from pathlib import Path

from ..core import ConfigError


def load_project_adapter(ctx):
    cfg = ctx.cfg.get("game", {}).get("adapter")
    if not cfg:
        return None
    if not isinstance(cfg, dict):
        raise ConfigError("[game.adapter] must be a table with module and class")
    rel = cfg.get("module")
    if not isinstance(rel, str) or not rel.strip():
        raise ConfigError("[game.adapter].module must name a Python file")
    root = ctx.game_dir.resolve()
    path = (root / rel).resolve()
    try:
        path.relative_to(root)
    except ValueError as exc:
        raise ConfigError("game adapter must stay inside its game project directory") from exc
    if not path.is_file() or path.suffix != ".py":
        raise ConfigError(f"game adapter module not found: {path}")
    class_name = cfg.get("class", "GameAdapter")
    if not isinstance(class_name, str) or not class_name.isidentifier():
        raise ConfigError("[game.adapter].class must be a Python class name")
    module_name = "_sfcloc_game_" + re.sub(r"[^A-Za-z0-9_]", "_", ctx.game_id)
    module = sys.modules.get(module_name)
    if module is None or Path(getattr(module, "__file__", "")).resolve() != path:
        spec = importlib.util.spec_from_file_location(module_name, path)
        if spec is None or spec.loader is None:
            raise ConfigError(f"cannot load game adapter: {path}")
        module = importlib.util.module_from_spec(spec)
        sys.modules[module_name] = module
        try:
            spec.loader.exec_module(module)
        except Exception as exc:
            sys.modules.pop(module_name, None)
            raise ConfigError(f"game adapter import failed: {type(exc).__name__}: {exc}") from exc
    adapter_type = getattr(module, class_name, None)
    if adapter_type is None or not callable(adapter_type):
        raise ConfigError(f"game adapter class {class_name!r} is missing or not callable")
    try:
        return adapter_type(ctx)
    except Exception as exc:
        raise ConfigError(f"game adapter initialisation failed: {type(exc).__name__}: {exc}") from exc


def run_project_stage(ctx, stage: str):
    """Run an optional adapter hook; return None when the project has no such hook."""
    adapter = load_project_adapter(ctx)
    if adapter is None:
        return None
    fn = getattr(adapter, stage, None)
    if fn is None:
        return None
    if not callable(fn):
        raise ConfigError(f"game adapter attribute {stage!r} is not callable")
    from ..pipeline.base import StageResult
    result = fn()
    if not isinstance(result, StageResult):
        raise ConfigError(f"game adapter stage {stage!r} must return StageResult")
    return result
