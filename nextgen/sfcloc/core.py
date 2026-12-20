"""Core primitives shared by every module: errors, hashing, safe ROM handling, JSONL events."""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import time
import zlib
from pathlib import Path


class SfcLocError(Exception):
    """Base class for all expected, user-reportable failures."""


class RomError(SfcLocError):
    pass


class ConfigError(SfcLocError):
    pass


class PatchError(SfcLocError):
    pass


class ToolError(SfcLocError):
    pass


def hashes(data: bytes) -> dict:
    return {
        "size": len(data),
        "crc32": f"{zlib.crc32(data) & 0xFFFFFFFF:08x}",
        "sha1": hashlib.sha1(data).hexdigest(),
        "sha256": hashlib.sha256(data).hexdigest(),
    }


def hash_file(path: str | Path) -> dict:
    return hashes(Path(path).read_bytes())


def make_working_copy(src: str | Path, dst: str | Path) -> dict:
    """Copy the original ROM to a separate working file.

    Refuses to touch the original: dst must differ from src, and the source hash is
    re-verified after copying. Returns the original's hashes (the audit record).
    """
    src, dst = Path(src), Path(dst)
    if src.resolve() == dst.resolve():
        raise SfcLocError("working copy must not be the original ROM path")
    before = hash_file(src)
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(src, dst)
    after = hash_file(src)
    if before != after:
        raise SfcLocError("original ROM changed while copying; aborting")
    if hash_file(dst)["sha256"] != before["sha256"]:
        raise SfcLocError("working copy differs from original after copy")
    return before


def protect_readonly(path: str | Path) -> None:
    os.chmod(path, 0o444)


def event(log_path: str | Path | None, kind: str, **fields) -> dict:
    """Append one structured JSON line to the run log (and return the record)."""
    rec = {"ts": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "kind": kind, **fields}
    if log_path is not None:
        p = Path(log_path)
        p.parent.mkdir(parents=True, exist_ok=True)
        with p.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
    return rec


def write_json(path: str | Path, obj) -> None:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(obj, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def read_json(path: str | Path):
    return json.loads(Path(path).read_text(encoding="utf-8"))
