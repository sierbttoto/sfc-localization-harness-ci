"""Provider-agnostic AI translation interface.

The engine never calls a model itself. It writes self-contained *batch files* (prompt +
glossary + items) that any agent (Claude, a local model, a human) can fulfil, and then
validates what comes back. That keeps the pipeline reproducible and API-key free.
"""
from __future__ import annotations

from ..text.table import TAG
from .glossary import Glossary

INSTRUCTIONS = (
    "你是日翻台灣繁體中文的遊戲在地化譯者。規則：\n"
    "1. 只輸出台灣慣用的繁體中文，禁止簡體字與中國大陸用語。\n"
    "2. 原文中的控制碼（如 <LF>、<END>、<$XX>）必須原樣保留，數量與順序不得變動。\n"
    "3. 專有名詞必須使用 glossary 指定譯名。\n"
    "4. 輸入若有 max_pixels，必須遵守每行像素寬度；若有 max_cells，固定欄位必須遵守字格容量。max_bytes 為 null 時表示可搬移／擴充，不設原位元組上限。\\n"
    "5. 語氣依角色與場景；不要加入原文沒有的資訊。\n"
    '6. 輸出 JSON：{"results":[{"id":"...","zh":"..."}]}，id 必須與輸入一致。'

    "7. kind=fixed 代表選單、道具、地名、姓名、狀態等固定 UI 欄位；不可新增換行，必須遵守 max_cells。\n"
    "8. 固定 UI 用語要短而自然，專有名詞以 glossary 為準；translation_notes 指示的字格分組不得破壞。"
)


def build_batches(entries: list[dict], glossary: Glossary | None, batch_size: int = 40,
                  max_cells: float | None = None, instructions_extra: str | None = None) -> list[dict]:
    batches = []
    instructions = INSTRUCTIONS + (("\n\n" + instructions_extra.strip()) if instructions_extra and instructions_extra.strip() else "")
    for n in range(0, len(entries), batch_size):
        chunk = entries[n:n + batch_size]
        terms = {}
        if glossary:
            for e in chunk:
                for t in glossary.relevant(e["text"]):
                    terms[t.ja] = t.zh
        batches.append({
            "batch_id": f"{n // batch_size:04d}",
            "instructions": instructions,
            "glossary": terms,
            "items": [{
                "id": e["id"], "ja": e["text"],
                "max_cells": e.get("max_cells", max_cells),
                "max_pixels": e.get("max_pixels"),
                "max_bytes": e.get("max_bytes", e["length"]),
                "kind": e.get("kind", "message"),
                "region": e.get("region"),
                "source_cells": e.get("source_cells"),
                "translation_notes": e.get("translation_notes"),
            } for e in chunk],
        })
    return batches


def validate_results(batch: dict, results: list[dict]) -> tuple[dict[str, str], list[str]]:
    """Check an agent's answer for one batch; returns (accepted id->zh, problems)."""
    problems: list[str] = []
    want = {i["id"]: i for i in batch["items"]}
    got: dict[str, str] = {}
    for r in results:
        rid, zh = r.get("id"), r.get("zh")
        if rid not in want:
            problems.append(f"unknown-id: {rid!r}")
        elif not isinstance(zh, str) or not zh.strip():
            problems.append(f"empty-translation: {rid}")
        elif TAG.findall(want[rid]["ja"]) != TAG.findall(zh):
            problems.append(f"control-code-mismatch: {rid}")
        else:
            got[rid] = zh
    for rid in want:
        if rid not in got and not any(rid in p for p in problems):
            problems.append(f"missing: {rid}")
    return got, problems
