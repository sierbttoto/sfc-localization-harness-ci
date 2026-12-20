"""Probe Stable-Retro's bundled Snes9x core with a synthetic, non-game LoROM."""
from __future__ import annotations

import ctypes
import hashlib
import json
from pathlib import Path
import time

import numpy as np
from PIL import Image
import stable_retro


def build_probe_rom(path: Path) -> None:
    rom = bytearray([0xFF]) * 0x8000
    # Reset code: enter native mode, force blank, write CGRAM[0]=red,
    # then enable the display at full brightness and loop forever.
    code = bytes.fromhex(
        "78"          # SEI
        "18"          # CLC
        "FB"          # XCE
        "C230"        # REP #$30
        "E220"        # SEP #$20 (8-bit accumulator for byte-wide PPU registers)
        "A980"        # LDA #$80 (force blank)
        "8D0021"      # STA $2100
        "A900"        # LDA #$00 (CGRAM address 0)
        "8D2121"      # STA $2121
        "A91F"        # LDA #$1F (red low byte)
        "8D2221"      # STA $2122
        "A900"        # LDA #$00 (red high byte)
        "8D2221"      # STA $2122
        "A90F"        # LDA #$0F (full brightness, display on)
        "8D0021"      # STA $2100
        "80FE"        # BRA -2
    )
    rom[:len(code)] = code
    header = 0x7FC0
    title = b"STABLE RETRO SFC PROBE"[:21]
    rom[header:header + 21] = title.ljust(21, b" ")
    rom[header + 21] = 0x20
    rom[header + 22] = 0x00
    rom[header + 23] = 0x05
    rom[header + 24] = 0x00
    rom[header + 25] = 0x01
    rom[header + 26] = 0x00
    rom[header + 27] = 0x00
    rom[header + 28:header + 32] = bytes((0xCB, 0xED, 0x34, 0x12))
    rom[0x7FFC:0x7FFE] = bytes((0x00, 0x80))
    assert len(rom) == 0x8000
    path.write_bytes(rom)


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def main() -> int:
    started = time.time()
    out = Path("artifacts/stable-retro-snes9x-probe")
    out.mkdir(parents=True, exist_ok=True)
    rom = out / "synthetic-snes-probe.sfc"
    build_probe_rom(rom)

    system = stable_retro.get_romfile_system(str(rom))
    core_info = stable_retro.get_system_info(system)
    core_path = Path(stable_retro.get_core_path(system))
    if not core_path.is_file():
        raise RuntimeError(f"Bundled core not found: {core_path}")
    if core_info.get("lib", "").lower() != "snes9x":
        raise RuntimeError(f"Expected Snes9x core, received {core_info.get('lib')}")

    emulator = stable_retro.RetroEmulator(str(rom))
    try:
        # Stable-Retro 1.0.2 keeps the core audio/video flags at their defaults.
        mask = np.zeros(len(core_info["buttons"]), dtype=np.uint8)
        for _ in range(120):
            emulator.set_button_mask(mask, 0)
            emulator.step()
        rgb = np.asarray(emulator.get_screen(), dtype=np.uint8)
        if rgb.ndim != 3 or rgb.shape[2] != 3:
            raise RuntimeError(f"Unexpected framebuffer shape: {rgb.shape}")
        Image.fromarray(rgb, mode="RGB").resize(
            (rgb.shape[1] * 3, rgb.shape[0] * 3), Image.Resampling.NEAREST
        ).save(out / "snes9x-probe-frame.png")

        # Libretro defines RETRO_MEMORY_VIDEO_RAM=3. The core is already loaded
        # by Stable-Retro; dlopen of the same .so shares its process-global core.
        memory_report = {}
        try:
            core = ctypes.CDLL(str(core_path))
            get_size = core.retro_get_memory_size
            get_size.argtypes = [ctypes.c_uint]
            get_size.restype = ctypes.c_size_t
            get_data = core.retro_get_memory_data
            get_data.argtypes = [ctypes.c_uint]
            get_data.restype = ctypes.c_void_p
            for memory_id, label in ((0, "save_ram"), (1, "rtc"), (2, "system_ram"), (3, "video_ram")):
                size = int(get_size(memory_id))
                ptr = get_data(memory_id)
                memory_report[label] = {"size_bytes": size, "available": bool(ptr and size)}
                if memory_id == 3 and ptr and size:
                    vram = ctypes.string_at(ptr, size)
                    (out / "snes9x-probe-vram.bin").write_bytes(vram)
                    memory_report[label]["sha256"] = hashlib.sha256(vram).hexdigest()
        except (AttributeError, OSError) as exc:
            memory_report["api_error"] = type(exc).__name__

        report = {
            "status": "passed",
            "stable_retro_version": stable_retro.__version__.strip(),
            "system": system,
            "core": core_info.get("lib"),
            "core_path_exists": core_path.is_file(),
            "rom": rom.name,
            "rom_size_bytes": rom.stat().st_size,
            "rom_sha256": sha256(rom),
            "frames_advanced": 120,
            "resolution": list(emulator.get_resolution()),
            "framebuffer_shape": list(rgb.shape),
            "buttons": core_info["buttons"],
            "screenshot_sha256": sha256(out / "snes9x-probe-frame.png"),
            "libretro_memory": memory_report,
            "elapsed_seconds": round(time.time() - started, 3),
            "note": "Synthetic homebrew probe only; no commercial game ROM was used."
        }
    finally:
        del emulator

    (out / "probe-report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
