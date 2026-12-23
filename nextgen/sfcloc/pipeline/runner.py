"""Stage orchestrator.

Rules enforced here (not left to convention):
  * a stage is ``done`` only if its own gate passed - never because it merely ran;
  * a stage runs only when every stage it requires is ``done``;
  * unimplemented / tool-missing / awaiting-AI stages report honestly
    (``not_implemented`` / ``skipped`` / ``waiting``) and never count as done;
  * the original ROM is only ever read; all writes go to ``<game>/workspace/``.
"""
from __future__ import annotations

import time
from pathlib import Path
from typing import Callable

from ..core import ConfigError, SfcLocError, event, hash_file, read_json, write_json
from . import stages as S
from .base import Ctx, StageResult


Fn = Callable[[Ctx], StageResult]
# name, function, required-done stages, description
STAGES: list[tuple[str, Fn, list[str], str]] = [
    ("identify", S.st_identify, [], "ROM 識別、雜湊驗證、建立唯讀原檔的獨立工作副本"),
    ("analyze", S.st_analyze, ["identify"], "標頭／映射／檢查碼／協同處理器分析"),
    ("locate_text", S.st_locate_text, ["analyze"], "依已知字表與文法產生只讀候選；必須經 runtime read evidence 確認"),
    ("extract", S.st_extract, ["analyze"], "文字抽取、指標掃描、無損往返閘門"),
    ("translate", S.st_translate, ["extract"], "產生 AI 翻譯批次／匯入並驗證譯文"),
    ("terminology", S.st_terminology, ["translate"], "術語、台灣用語、控制碼、日文殘留、寬度檢查"),
    ("charset", S.st_charset, ["terminology"], "中文字庫容量管理與目標碼表產生"),
    ("analyze_codecs", S.st_analyze_codecs, ["analyze"], "壓縮演算法自動辨識（尚未實作）"),
    ("build", S.st_build, ["charset"], "文字寫回／搬移／指標改寫／檢查碼修正"),
    ("qa", S.st_qa, ["build"], "寫入範圍、指標、往返解碼、檢查碼 QA"),
    ("emulator", S.st_emulator, ["qa"], "無頭模擬器自動化測試（需外部工具）"),
    ("patch", S.st_patch, ["qa"], "BPS／IPS 產生並重套驗證"),
    ("report", S.st_report, [], "產生工程報告"),
]
_BY_NAME = {s[0]: s for s in STAGES}


def _state_path(ctx: Ctx) -> Path:
    return ctx.p("state.json")


def load_state(ctx: Ctx) -> dict:
    p = _state_path(ctx)
    return read_json(p) if p.exists() else {"game": ctx.game_id, "stages": {}}


def run_stage(ctx: Ctx, name: str) -> dict:
    if name not in _BY_NAME:
        raise ConfigError(f"unknown stage {name!r}")
    _, fn, requires, _ = _BY_NAME[name]
    state = load_state(ctx)
    missing = [r for r in requires if state["stages"].get(r, {}).get("status") != "done"]
    if missing:
        rec = {"status": "blocked", "notes": [f"requires done: {', '.join(missing)}"], "outputs": {}}
    else:
        try:
            res = fn(ctx)
        except SfcLocError as exc:
            res = StageResult("failed", [f"{type(exc).__name__}: {exc}"])
        rec = {"status": res.status, "notes": res.notes,
               "outputs": {str(o.relative_to(ctx.ws)): hash_file(o)["sha256"] for o in res.outputs if o.exists()}}
    rec["ts"] = time.strftime("%Y-%m-%dT%H:%M:%S%z")
    state["stages"][name] = rec
    write_json(_state_path(ctx), state)
    event(ctx.log_path, "stage", stage=name, status=rec["status"], notes=rec["notes"])
    return rec


def run_all(ctx: Ctx, upto: str | None = None) -> dict:
    for name, _, _, _ in STAGES:
        rec = run_stage(ctx, name)
        if rec["status"] in ("failed", "blocked") and name not in ("emulator",):
            if name in ("locate_text", "analyze_codecs"):
                continue
            break
        if name == upto:
            break
    return load_state(ctx)
