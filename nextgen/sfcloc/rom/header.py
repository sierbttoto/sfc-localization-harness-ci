"""ROM identification: copier header, internal header, mapping, checksum."""
from __future__ import annotations

from dataclasses import asdict, dataclass, field

from ..core import RomError, hashes

HEADER_CANDIDATES = {"lorom": 0x7FC0, "hirom": 0xFFC0, "exhirom": 0x40FFC0}
COPROCESSORS = {0x0: "DSP", 0x1: "SuperFX", 0x2: "OBC1", 0x3: "SA-1", 0x4: "S-DD1", 0x5: "S-RTC",
                0xE: "other", 0xF: "custom (SPC7110/ST010/Cx4)"}
UNSUPPORTED_COPROCESSORS = {"SuperFX", "SA-1", "S-DD1", "custom (SPC7110/ST010/Cx4)", "OBC1"}


def strip_copier_header(data: bytes) -> tuple[bytes, int]:
    if len(data) % 1024 == 512:
        return data[512:], 512
    return data, 0


def _u16(d: bytes, o: int) -> int:
    return d[o] | (d[o + 1] << 8)


def snes_checksum(data: bytes) -> int:
    n = len(data)
    if n == 0:
        return 0
    if n & (n - 1) == 0:
        return sum(data) & 0xFFFF
    p = 1 << (n.bit_length() - 1)
    rest = data[p:]
    total = sum(data[:p])
    total += sum(rest) * (p // len(rest)) + sum(rest[: p % len(rest)])
    return total & 0xFFFF


def fix_checksum(rom: bytearray, header_off: int) -> int:
    """Recompute and store the complement/checksum pair; returns the checksum."""
    rom[header_off + 0x1C:header_off + 0x20] = b"\xff\xff\x00\x00"
    chk = snes_checksum(bytes(rom))
    comp = chk ^ 0xFFFF
    rom[header_off + 0x1C:header_off + 0x1E] = comp.to_bytes(2, "little")
    rom[header_off + 0x1E:header_off + 0x20] = chk.to_bytes(2, "little")
    return chk


def _score(d: bytes, off: int, mapping: str) -> int:
    if off + 0x40 > len(d):
        return -99
    s = 0
    if (_u16(d, off + 0x1C) ^ _u16(d, off + 0x1E)) == 0xFFFF:
        s += 4
    mm = d[off + 0x15]
    if mm & 0xE0 == 0x20:
        s += 2
    low = mm & 0x0F
    if (mapping == "lorom" and low in (0, 2, 3)) or (mapping == "hirom" and low == 1) or (
            mapping == "exhirom" and low == 5):
        s += 3
    if _u16(d, off + 0x3C) >= 0x8000:
        s += 2
    if 7 <= d[off + 0x17] <= 0x0D:
        s += 1
    title = d[off:off + 21]
    if all(0x20 <= b <= 0x7E or 0xA1 <= b <= 0xDF or 0x81 <= b <= 0x9F or 0xE0 <= b <= 0xFC for b in title):
        s += 1
    return s


@dataclass
class RomInfo:
    hashes: dict
    copier_header: int
    mapping: str
    header_offset: int
    score: int
    title: str
    map_mode: int
    fastrom: bool
    rom_type: int
    coprocessor: str | None
    declared_size_kb: int
    ram_kb: int
    country: int
    version: int
    checksum_stored: int
    checksum_computed: int
    checksum_ok: bool
    reset_vector: int
    nmi_vector: int
    warnings: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return asdict(self)


def analyze(raw: bytes) -> RomInfo:
    data, copier = strip_copier_header(raw)
    if len(data) < 0x8000:
        raise RomError("file too small to be an SNES ROM")
    best = max(HEADER_CANDIDATES.items(), key=lambda kv: _score(data, kv[1], kv[0]))
    mapping, off = best
    score = _score(data, off, mapping)
    warnings: list[str] = []
    if score < 8:
        raise RomError(f"no convincing SNES header found (best score {score})")
    rom_type = data[off + 0x16]
    coproc = COPROCESSORS.get(rom_type >> 4) if (rom_type & 0x0F) >= 3 else None
    if coproc in UNSUPPORTED_COPROCESSORS:
        warnings.append(f"coprocessor {coproc}: address mapper does not support this cartridge")
    declared = (1 << data[off + 0x17]) if data[off + 0x17] < 20 else 0
    if declared and declared * 1024 < len(data) // 2:
        warnings.append("declared ROM size is much smaller than the file")
    stored = _u16(data, off + 0x1E)
    computed = snes_checksum(data)
    if stored != computed:
        warnings.append("internal checksum does not match file contents")
    try:
        title = data[off:off + 21].decode("shift_jis").rstrip()
    except UnicodeDecodeError:
        title = data[off:off + 21].decode("latin-1").rstrip()
    return RomInfo(
        hashes=hashes(raw), copier_header=copier, mapping=mapping, header_offset=off, score=score,
        title=title, map_mode=data[off + 0x15], fastrom=bool(data[off + 0x15] & 0x10), rom_type=rom_type,
        coprocessor=coproc, declared_size_kb=declared, ram_kb=(1 << data[off + 0x18]) if data[off + 0x18] else 0,
        country=data[off + 0x19], version=data[off + 0x1B], checksum_stored=stored,
        checksum_computed=computed, checksum_ok=stored == computed, reset_vector=_u16(data, off + 0x3C),
        nmi_vector=_u16(data, off + 0x3A), warnings=warnings,
    )
