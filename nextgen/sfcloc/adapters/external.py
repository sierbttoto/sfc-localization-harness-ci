"""Thin, testable wrappers around external CLIs. Nothing here is required to run the core
pipeline: when a tool is missing the stage that needs it reports ``skipped`` (never ``done``).
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

from ..core import ToolError


def find_tool(name: str, env_var: str | None = None) -> str | None:
    if env_var and os.environ.get(env_var):
        p = os.environ[env_var]
        return p if Path(p).exists() else None
    return shutil.which(name)


def _run(cmd: list[str], timeout: int) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, check=False)
    except subprocess.TimeoutExpired as exc:
        raise ToolError(f"{cmd[0]} timed out after {timeout}s") from exc


@dataclass
class AsarAdapter:
    exe: str | None = field(default_factory=lambda: find_tool("asar", "SFCLOC_ASAR"))

    @property
    def available(self) -> bool:
        return self.exe is not None

    def apply(self, asm: str | Path, rom: str | Path, timeout: int = 120) -> None:
        """Assemble ``asm`` into ``rom`` in place (rom must be a working copy)."""
        if not self.exe:
            raise ToolError("asar not found (set SFCLOC_ASAR or add it to PATH)")
        r = _run([self.exe, str(asm), str(rom)], timeout)
        if r.returncode != 0:
            raise ToolError(f"asar failed: {r.stderr.strip() or r.stdout.strip()}")


@dataclass
class FlipsAdapter:
    exe: str | None = field(default_factory=lambda: find_tool("flips", "SFCLOC_FLIPS"))

    @property
    def available(self) -> bool:
        return self.exe is not None

    def create_bps(self, base: str | Path, target: str | Path, out: str | Path, timeout: int = 300) -> None:
        if not self.exe:
            raise ToolError("flips not found (set SFCLOC_FLIPS or add it to PATH)")
        r = _run([self.exe, "--create", "--bps", str(base), str(target), str(out)], timeout)
        if r.returncode != 0:
            raise ToolError(f"flips failed: {r.stderr.strip() or r.stdout.strip()}")


@dataclass
class MesenAgentAdapter:
    """Headless Mesen via the mesen-agent CLI (JSON Lines on stdout, summary event last)."""
    exe: str | None = field(default_factory=lambda: find_tool("mesen-agent", "SFCLOC_MESEN_AGENT"))

    @property
    def available(self) -> bool:
        return self.exe is not None

    def build_command(self, rom: str | Path, lua: list[str | Path], frames: int,
                      extra: list[str] | None = None) -> list[str]:
        if not self.exe:
            raise ToolError("mesen-agent not found (set SFCLOC_MESEN_AGENT or add it to PATH)")
        cmd = [self.exe, str(rom)]
        for s in lua:
            cmd += ["--lua", str(s)]
        cmd += ["--frames", str(frames)]
        return cmd + list(extra or [])

    def run(self, rom, lua, frames: int, extra=None, timeout: int = 300) -> dict:
        r = _run(self.build_command(rom, lua, frames, extra), timeout)
        events = []
        for line in r.stdout.splitlines():
            try:
                events.append(json.loads(line))
            except ValueError:
                continue  # tolerate stray non-JSON lines
        summary = next((e for e in reversed(events) if e.get("event") == "summary"), None)
        return {"returncode": r.returncode, "summary": summary, "events": events, "stderr": r.stderr}
