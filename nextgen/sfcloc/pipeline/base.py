"""Shared pipeline types (separate module to avoid import cycles)."""
from __future__ import annotations

import tomllib
from dataclasses import dataclass, field
from pathlib import Path

from ..core import ConfigError


@dataclass
class StageResult:
    status: str                      # done | failed | waiting | skipped | not_implemented
    notes: list[str] = field(default_factory=list)
    outputs: list[Path] = field(default_factory=list)


class Ctx:
    def __init__(self, game_dir: str | Path, rom_path: str | Path | None, workspace: str | Path | None = None):
        self.game_dir = Path(game_dir)
        self.rom_path = Path(rom_path) if rom_path else None
        self.ws = Path(workspace) if workspace else self.game_dir / "workspace"
        cfg_path = self.game_dir / "game.toml"
        if not cfg_path.exists():
            raise ConfigError(f"missing {cfg_path}")
        try:
            self.cfg = tomllib.loads(cfg_path.read_text(encoding="utf-8"))
        except tomllib.TOMLDecodeError as exc:
            raise ConfigError(f"bad game.toml: {exc}") from exc
        if "game" not in self.cfg or "id" not in self.cfg["game"]:
            raise ConfigError("game.toml needs [game] id")
        self.game_id: str = self.cfg["game"]["id"]
        self.log_path = self.ws / "logs" / "run.jsonl"

    def p(self, rel: str) -> Path:
        return self.ws / rel

    def g(self, rel: str) -> Path:
        return self.game_dir / rel
