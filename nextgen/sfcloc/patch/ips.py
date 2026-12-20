"""IPS creator/applier (same-size or growing ROMs up to 16 MiB)."""
from __future__ import annotations

from ..core import PatchError

_EOF_OFFSET = 0x454F46  # 'EOF'; a record at this offset would be misread as the footer


def create_ips(source: bytes, target: bytes, merge_gap: int = 6) -> bytes:
    if len(target) > 0xFFFFFF or len(target) < len(source):
        raise PatchError("IPS cannot express this size change; use BPS")
    out = bytearray(b"PATCH")
    n = len(target)
    i = 0
    while i < n:
        if i < len(source) and source[i] == target[i]:
            i += 1
            continue
        start, j, last_diff = i, i, i
        while j < n and j - last_diff <= merge_gap:
            if not (j < len(source) and source[j] == target[j]):
                last_diff = j
            j += 1
        end = last_diff + 1
        while start < end:
            s = start - 1 if start == _EOF_OFFSET else start
            chunk = target[s:min(end, s + 0xFFFF)]
            out += s.to_bytes(3, "big") + len(chunk).to_bytes(2, "big") + chunk
            start = s + len(chunk)
        i = end
    return bytes(out + b"EOF")


def apply_ips(patch: bytes, source: bytes) -> bytes:
    if patch[:5] != b"PATCH" or patch[-3:] != b"EOF":
        raise PatchError("not an IPS patch")
    rom = bytearray(source)
    pos, end = 5, len(patch) - 3
    while pos < end:
        off = int.from_bytes(patch[pos:pos + 3], "big")
        size = int.from_bytes(patch[pos + 3:pos + 5], "big")
        pos += 5
        if size == 0:  # RLE record
            run = int.from_bytes(patch[pos:pos + 2], "big")
            data = patch[pos + 2:pos + 3] * run
            pos += 3
        else:
            data = patch[pos:pos + size]
            pos += size
        if off > len(rom):
            rom += b"\x00" * (off - len(rom))
        rom[off:off + len(data)] = data
    return bytes(rom)
