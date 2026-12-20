import os
import pytest
from sfcloc.core import PatchError
from sfcloc.patch import apply_bps, apply_ips, create_bps, create_ips


def _pair(seed=1, n=5000):
    r = bytearray(os.urandom(n))
    t = bytearray(r)
    for i in (0, 10, 11, 12, 2000, 4999):
        t[i] ^= 0x5A
    return bytes(r), bytes(t)


def test_bps_roundtrip_and_growth():
    s, t = _pair()
    assert apply_bps(create_bps(s, t), s) == t
    big = t + os.urandom(300)
    assert apply_bps(create_bps(s, big, b"meta"), s) == big
    assert apply_bps(create_bps(s, s), s) == s


def test_bps_rejects_wrong_base_and_corruption():
    s, t = _pair()
    p = create_bps(s, t)
    with pytest.raises(PatchError):
        apply_bps(p, s[:-1] + b"\x00" if s[-1] else s[:-1] + b"\x01")
    bad = bytearray(p)
    bad[8] ^= 1
    with pytest.raises(PatchError):
        apply_bps(bytes(bad), s)
    with pytest.raises(PatchError):
        apply_bps(b"nope", s)


def test_bps_applies_targetcopy_and_sourcecopy_actions():
    # hand-built patch using TargetCopy (RLE-style overlap) and SourceCopy
    import zlib
    from sfcloc.patch.bps import _enc
    src = b"ABCDEFGH"
    tgt = b"XYYYYYYYEFGH"
    body = bytearray(b"BPS1" + _enc(len(src)) + _enc(len(tgt)) + _enc(0))
    body += _enc((1 - 1) << 2 | 1) + b"X"                    # TargetRead "X"
    body += _enc((1 - 1) << 2 | 1) + b"Y"                    # TargetRead "Y"
    body += _enc((6 - 1) << 2 | 3) + _enc(1 << 1 | 0)        # TargetCopy 6 bytes from offset 1 (overlapping)
    body += _enc((4 - 1) << 2 | 2) + _enc(4 << 1 | 0)        # SourceCopy 4 bytes from offset 4
    body += zlib.crc32(src).to_bytes(4, "little") + zlib.crc32(tgt).to_bytes(4, "little")
    body += zlib.crc32(bytes(body)).to_bytes(4, "little")
    assert apply_bps(bytes(body), src) == tgt


def test_ips_roundtrip_including_eof_offset_trap():
    s = bytes(0x500000)
    t = bytearray(s)
    t[0x454F46] = 0x77            # offset spells "EOF"
    t[100] = 1
    t[101] = 2
    p = create_ips(s, bytes(t))
    assert apply_ips(p, s) == bytes(t)
    with pytest.raises(PatchError):
        create_ips(b"abcd", b"ab")
