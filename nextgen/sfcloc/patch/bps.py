"""BPS (byuu patch format) creator and strict applier.

The creator emits SourceRead/TargetRead only (valid, but larger than Flips' output);
for release-size patches use the Flips adapter and then verify with ``apply_bps`` here.
The applier supports all four actions and validates all three CRC32s.
"""
from __future__ import annotations

import zlib

from ..core import PatchError


def _enc(n: int) -> bytes:
    out = bytearray()
    while True:
        x = n & 0x7F
        n >>= 7
        if n == 0:
            out.append(0x80 | x)
            return bytes(out)
        out.append(x)
        n -= 1


def _dec(buf: bytes, pos: int) -> tuple[int, int]:
    data, shift = 0, 1
    while True:
        if pos >= len(buf):
            raise PatchError("truncated BPS number")
        x = buf[pos]
        pos += 1
        data += (x & 0x7F) * shift
        if x & 0x80:
            return data, pos
        shift <<= 7
        data += shift


def create_bps(source: bytes, target: bytes, metadata: bytes = b"") -> bytes:
    out = bytearray(b"BPS1")
    out += _enc(len(source)) + _enc(len(target)) + _enc(len(metadata)) + metadata
    n, i = len(target), 0
    while i < n:
        if i < len(source) and source[i] == target[i]:
            j = i
            while j < n and j < len(source) and source[j] == target[j]:
                j += 1
            out += _enc(((j - i) - 1) << 2 | 0)           # SourceRead
        else:
            j = i
            while j < n and not (j < len(source) and source[j] == target[j]):
                j += 1
            out += _enc(((j - i) - 1) << 2 | 1) + target[i:j]  # TargetRead
        i = j
    out += (zlib.crc32(source) & 0xFFFFFFFF).to_bytes(4, "little")
    out += (zlib.crc32(target) & 0xFFFFFFFF).to_bytes(4, "little")
    out += (zlib.crc32(bytes(out)) & 0xFFFFFFFF).to_bytes(4, "little")
    return bytes(out)


def apply_bps(patch: bytes, source: bytes) -> bytes:
    if len(patch) < 19 or patch[:4] != b"BPS1":
        raise PatchError("not a BPS1 patch")
    if zlib.crc32(patch[:-4]) & 0xFFFFFFFF != int.from_bytes(patch[-4:], "little"):
        raise PatchError("patch CRC32 mismatch (corrupt patch)")
    if zlib.crc32(source) & 0xFFFFFFFF != int.from_bytes(patch[-12:-8], "little"):
        raise PatchError("source ROM CRC32 mismatch (wrong base ROM)")
    pos = 4
    ssize, pos = _dec(patch, pos)
    tsize, pos = _dec(patch, pos)
    msize, pos = _dec(patch, pos)
    pos += msize
    if ssize != len(source):
        raise PatchError("source size mismatch")
    target = bytearray()
    end = len(patch) - 12
    src_rel = tgt_rel = 0
    while pos < end:
        v, pos = _dec(patch, pos)
        mode, length = v & 3, (v >> 2) + 1
        if mode == 0:
            if len(target) + length > len(source):
                raise PatchError("SourceRead beyond source")
            target += source[len(target):len(target) + length]
        elif mode == 1:
            target += patch[pos:pos + length]
            pos += length
        else:
            d, pos = _dec(patch, pos)
            delta = -(d >> 1) if d & 1 else d >> 1
            if mode == 2:
                src_rel += delta
                if src_rel < 0 or src_rel + length > len(source):
                    raise PatchError("SourceCopy out of range")
                target += source[src_rel:src_rel + length]
                src_rel += length
            else:
                tgt_rel += delta
                if tgt_rel < 0 or tgt_rel >= len(target) + 1:
                    raise PatchError("TargetCopy out of range")
                for _ in range(length):
                    target.append(target[tgt_rel])
                    tgt_rel += 1
    if len(target) != tsize:
        raise PatchError("target size mismatch")
    if zlib.crc32(bytes(target)) & 0xFFFFFFFF != int.from_bytes(patch[-8:-4], "little"):
        raise PatchError("target CRC32 mismatch (patch did not reproduce the expected ROM)")
    return bytes(target)
