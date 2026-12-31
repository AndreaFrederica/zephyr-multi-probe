#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Build named Multi-Probe variants with west and check the resulting images. Never flash."""
import argparse
from dataclasses import dataclass
from hashlib import sha256
import io
import json
import os
from pathlib import Path
import struct
import subprocess
import sys

APP = Path(__file__).resolve().parents[1]
V303 = "ch32v303vct6_evt/ch32v303"
LINKE = "wch_linke/ch32v305"
V307 = "ch32v307v_evt_r1/ch32v307"


@dataclass(frozen=True)
class Preset:
    board: str
    mode: str = "dap"
    conf: str = ""
    overlay: str = ""


PRESETS = {
    "303": Preset(V303),
    "303-full": Preset(V303, "full", "full", "full"),
    "303-native": Preset(V303, "wch-native", "full native", "full"),
    "303-wch": Preset(V303, "wch", "wch"),
    "303-debug": Preset(V303, "dap-only", "debug_only"),
    "303-ram": Preset(V303, "uart", "ram_303", "ram_303"),
    "linke": Preset(LINKE),
    "linke-full": Preset(LINKE, "full", "full", "full"),
    "linke-native": Preset(LINKE, "wch-native", "full native linke_power", "full"),
    "linke-wch": Preset(LINKE, "wch", "wch"),
    "307": Preset(V307),
    "307-full": Preset(V307, "full", "full", "full"),
    "307-native": Preset(V307, "wch-native", "full native", "full"),
    "307-net": Preset(V307 + "/ram_96k", "dap+tcp", "network", "second_target_307"),
    "307-tcp": Preset(V307 + "/ram_96k", "tcp", "network tcp_only", "second_target_307"),
    "307-quad": Preset(V307 + "/ram_128k", "dap+tcp", "network four_uart",
                       "second_target_307 four_uart_307"),
    "pico": Preset("rpi_pico/rp2040"),
    "pico-full": Preset("rpi_pico/rp2040", "full", "full", "full"),
    "nrf52840": Preset("nrf52840dk/nrf52840"),
    "nrf52840-full": Preset("nrf52840dk/nrf52840", "full", "full", "full"),
    "nrf-dongle": Preset("nrf52840dongle/nrf52840", "dap-only"),
    "nrf-dongle-full": Preset("nrf52840dongle/nrf52840", "full", "full", "full"),
    "nrf52832": Preset("nrf52dk/nrf52832", "uart"),
}


# Explicit opt-in. Neither the bootloader hand-off nor physical V003 timing
# has been verified. Keep them out of --all and the standard firmware kit.
EXPERIMENTAL = {
    "linke-slot": Preset(LINKE, "wch-native", "full native linke_power linke_slot", "full"),
    "linke-swio": Preset(LINKE, "wch-native", "full native linke_power swio", "full"),
    "303-swio": Preset(V303, "wch-native", "full native swio", "full"),
}


def build(preset, folder, args):
    env = os.environ.copy()
    local = APP.parents[1]
    if (local / "cmake/modules/zephyr_default.cmake").exists():
        env.setdefault("ZEPHYR_BASE", str(local))
    env["PATH"] = str(Path(sys.executable).parent / "Scripts") + os.pathsep + env["PATH"]
    env.setdefault("CMAKE_BUILD_PARALLEL_LEVEL", "7")
    env.setdefault("PYTHONUTF8", "1")
    cmd = [sys.executable, "-m", "west", "build", "-b", preset.board,
           "-d", str(folder), str(APP), "--"]
    # Optional offline copies used by the Windows checkout. A normal west
    # workspace with the SDK and modules already present needs no overrides.
    if os.name == "nt" and "ZEPHYR_SDK_INSTALL_DIR" not in env:
        sdk = local / "sdk-test-1.0.1"
        if (sdk / "cmake").is_dir() and "ZEPHYR_TOOLCHAIN_VARIANT" not in env:
            env["ZEPHYR_TOOLCHAIN_VARIANT"] = "zephyr"
            env["ZEPHYR_SDK_INSTALL_DIR"] = sdk.as_posix()
            cmd.append(f"-DZephyr-sdk_DIR={sdk.as_posix()}/cmake")
    hal = ("hal_nordic" if preset.board.startswith("nrf") else
           "hal_rpi_pico" if preset.board.startswith("rpi_pico") else None)
    if hal and not any("ZEPHYR_MODULES" in arg for arg in args.cmake_arg):
        candidates = ("cmsis_6", "cmsis", hal)
        missing = [m for m in candidates if not (local.parent / "modules/hal" / m.removeprefix("hal_")).is_dir()]
        extras = [local / "build-probe-tools" / m for m in missing]
        if extras and all(p.is_dir() for p in extras):
            cmd.append("-DEXTRA_ZEPHYR_MODULES=" + ";".join(p.as_posix() for p in extras))
    for names, option, suffix in ((preset.conf, "EXTRA_CONF_FILE", "conf"),
                                  (preset.overlay, "EXTRA_DTC_OVERLAY_FILE", "overlay")):
        if names:
            files = ";".join(f"profiles/{name}.{suffix}" for name in names.split())
            cmd.append(f"-D{option}={files}")
    cmd.extend(args.cmake_arg)
    if cmd[-1] == "--":
        cmd.pop()
    subprocess.run(cmd, cwd=APP, env=env, check=True)


def check_uf2(raw, base, data):
    """Check every RP2040 block, including its destination and final padding."""
    if len(raw) % 512 or len(raw) // 512 != (len(data) + 255) // 256:
        raise ValueError("incomplete UF2")
    for i in range(len(raw) // 512):
        block = raw[i * 512:(i + 1) * 512]
        a, b, flags, addr, size, seq, total, family = struct.unpack_from("<8I", block)
        if ((a, b, block[508:]) != (0x0A324655, 0x9E5D5157, b"0o\xb1\n")
                or not flags & 0x2000 or family != 0xE48BFF56
                or (addr, size, seq, total) != (base + 256 * i, 256, i, len(raw) // 512)
                or block[32:288] != data[256 * i:256 * (i + 1)].ljust(256, b"\0")):
            raise ValueError(f"UF2 block {i} does not match the RP2040 binary")


def flat_hex(base, data, start_addr):
    """Encode all BIN bytes, including the gaps WCH-LinkUtility otherwise zero-fills."""
    from intelhex import IntelHex

    image = IntelHex()
    image.frombytes(data, offset=base)
    image.start_addr = start_addr
    stream = io.StringIO()
    image.write_hex_file(stream)
    lines = stream.getvalue().splitlines()
    # Match objcopy's record ordering, with the entry point just before EOF.
    if lines[0][7:9] in ("03", "05"):
        entry = lines.pop(0)
        lines.insert(-1, entry)
    text = "\r\n".join(lines) + "\r\n"
    checked = IntelHex(io.StringIO(text))
    if (checked.segments() != [(base, base + len(data))] or checked.tobinstr() != data
            or checked.start_addr != start_addr):
        raise ValueError("non-contiguous or mismatched WCH HEX export")
    return text.encode("ascii")


def verify(name, directory, output=None):
    from elftools.elf.elffile import ELFFile
    from intelhex import IntelHex

    preset = {**PRESETS, **EXPERIMENTAL}[name]
    path = directory / "zephyr"
    config = dict(line.split("=", 1) for line in (path / ".config").read_text().splitlines()
                  if line.startswith("CONFIG_") and "=" in line)
    ram = name == "303-ram"
    slot = name == "linke-slot"
    kind = "slot" if slot else "ram" if ram else "flash"
    full = preset.mode in ("full", "wch-native")
    console_only = name == "nrf-dongle-full"
    checks = {"PROBE_USB_DAP": preset.mode.startswith("dap") or full, "PROBE_USB_WCH": preset.mode == "wch",
              "PROBE_CDC": (full or preset.mode in ("dap", "wch", "dap+tcp")) and not console_only,
              "PROBE_LINK_IDENTITIES": full and not console_only,
              "PROBE_LINK_BOOT_RV": preset.mode == "wch-native",
              "PROBE_LINKE_RESTORE": name in ("linke-full", "linke-native"),
              "PROBE_FTDI": preset.mode == "full" and not console_only,
              "PROBE_FTDI_WCH_GPIO": name in ("linke-full", "303-full", "307-full"),
              "PROBE_LINK_POWER": name in ("linke-native", "linke-slot", "linke-swio"),
              "PROBE_WCH_SWIO": name.endswith("-swio"),
              "PROBE_TCP": "tcp" in preset.mode,
              "PROBE_MANAGEMENT": full, "PROBE_WCH_ENGINE": full or preset.mode == "wch",
              "PROBE_RVSWD_DTM": full, "USBD_HID_SUPPORT": full, "PROBE_JTAG_DP": full,
              "PROBE_HOST_UART": preset.mode == "uart", "XIP": not ram,
              "PROBE_GPIO_READBACK": preset.board.startswith(("rpi_pico/", "nrf")),
              "PROBE_WCH_DMA": name in ("303", "303-wch", "303-full", "303-native", "303-swio"),
              "USBD_MAX_SPEED_HIGH": name in ("linke", "307", "307-net", "307-quad", "linke-full", "307-full",
                                               "linke-native", "linke-slot", "linke-swio", "307-native")}
    pid = "0x0207" if console_only else "0x0206"
    if full and ((config["CONFIG_PROBE_VID"], config["CONFIG_PROBE_PID"]) != ("0x2fe3", pid)
                 or config.get("CONFIG_USBD_CDC_ACM_CLASS") != "y"):
        raise ValueError(f"Invalid control layout for {name}, expected 2fe3:{pid[2:]} with CDC ACM")
    if config["CONFIG_BOARD_TARGET"].strip('"') != preset.board:
        raise ValueError(f"{name} has the wrong board")
    for key, expected in checks.items():
        if (config.get("CONFIG_" + key) == "y") != expected:
            raise ValueError(f"{name} has unexpected CONFIG_{key}")
    data = (path / "zephyr.bin").read_bytes()
    if f"[multi_probe {preset.board} {kind}]".encode() not in data:
        raise ValueError(f"{name} missing board/placement marker")
    base = int(config["CONFIG_" + ("SRAM" if ram else "FLASH") + "_BASE_ADDRESS"], 0)
    if preset.board == LINKE:
        offset = int(config.get("CONFIG_FLASH_LOAD_OFFSET", "0"), 0)
        if offset != (0x2000 if slot else 0):
            raise ValueError("unexpected LinkE Flash offset")
        if slot:
            base += offset
            if (base != 0x08002000 or int(config["CONFIG_FLASH_LOAD_SIZE"], 0) != 119 * 1024
                    or len(data) > 119 * 1024 or data[:1] != bytes([0x6f])):
                raise ValueError("invalid bootloader application region")
            if any(not base <= v < base + len(data) for v in struct.unpack_from("<103I", data, 12)):
                raise ValueError("LinkE vector outside application region")
    # The dongle uses the factory MBR. Unlike Pico's boot2, that code is
    # already on the board and must not appear in the application BIN or HEX.
    if preset.board == "nrf52840dongle/nrf52840":
        base += int(config["CONFIG_FLASH_LOAD_OFFSET"], 0)
        if (config.get("CONFIG_BOARD_HAS_NRF5_BOOTLOADER") != "y" or base != 0x1000
                or base + len(data) > 0xe0000
                or config.get("CONFIG_BOARD_SERIAL_BACKEND_CDC_ACM") == "y"):
            raise ValueError("unexpected nRF52840 Dongle USB or bootloader layout")
    sram = int(config["CONFIG_SRAM_BASE_ADDRESS"], 0)
    ram_end = sram
    with (path / "zephyr.elf").open("rb") as f:
        elf = ELFFile(f)
        if checks["PROBE_LINKE_RESTORE"]:
            syms = {s.name: s["st_value"] for s in elf.get_section_by_name(".symtab").iter_symbols()}
            worker = (directory / "linke-restore.bin").read_bytes()
            start = syms["linke_restore_blob"] - base
            # jal x0 at byte 8 must jump straight to the recovery region. A
            # relocation left pointing to the original page 1 is unsafe.
            first, second, jal = struct.unpack_from("<3I", data)
            target = base + 8 + ((jal >> 21 & 1023) << 1 | (jal >> 20 & 1) << 11 |
                                 jal & 0xff000) - (jal >> 31 << 20)
            if ((first, second, jal & 0xfff) != (0x080002b7, 0x00828067, 0x6f) or
                    target != base + 0x1d100 or syms["__start"] != target or
                    syms["linke_restore_reset"] != target or syms["linke_restore_launch"] != target + 32 or
                    data[0x1d000:0x1d100] != b"\xff" * 256 or start < 0x1d100 or
                    not 1024 <= len(worker) <= 0x1fc00 - start or
                    data[start:start + len(worker)] != worker or len(data) > 0x1fc00):
                raise ValueError("invalid LinkE self-restore layout or SRAM payload")
        segments = [s for s in elf.iter_segments() if s["p_type"] == "PT_LOAD"]
        for seg in segments:
            if 0x20000000 <= seg["p_vaddr"] < 0x21000000:
                ram_end = max(ram_end, seg["p_vaddr"] + seg["p_memsz"])
        # Zephyr's objcopy fills inter-section holes with 0xff. ELF segment
        # padding is often zero, and HEX omits those addresses altogether.
        expected = bytearray(b"\xff" * len(data))
        lo, hi = len(data), 0
        for section in elf.iter_sections():
            if (not section["sh_flags"] & 2 or not section["sh_size"]
                    or section["sh_type"] == "SHT_NOBITS"):
                continue
            seg = next((s for s in segments if s.section_in_segment(section)), None)
            if seg is None:
                raise ValueError(f"{name} unmapped section {section.name}")
            start = seg["p_paddr"] + section["sh_offset"] - seg["p_offset"] - base
            end = start + section["sh_size"]
            if start < 0 or end > len(data):
                raise ValueError(f"{name} unexpected load address for {section.name}")
            expected[start:end] = section.data()
            lo, hi = min(lo, start), max(hi, end)
    if (lo != 0 or hi != len(data) or expected != data
            or ram_end - sram > int(config["CONFIG_SRAM_SIZE"]) * 1024):
        raise ValueError(f"{name} ELF/BIN mismatch or memory overflow")
    ihex = IntelHex(str(path / "zephyr.hex"))
    if (ihex.minaddr() != base or ihex.maxaddr() != base + len(data) - 1
            or ihex.tobinstr() != data):
        raise ValueError(f"{name} HEX/BIN mismatch")
    images = {"bin": data, "hex": (path / "zephyr.hex").read_bytes()}
    if not ram and not slot and preset.board.startswith((V303, V307, LINKE)):
        images["flat.hex"] = flat_hex(base, data, ihex.start_addr)
    if preset.board == "rpi_pico/rp2040":
        images["uf2"] = (path / "zephyr.uf2").read_bytes()
        check_uf2(images["uf2"], base, data)
    record = {"board": preset.board, "mode": preset.mode, "placement": kind,
              "address": f"0x{base:08x}", "bytes": len(data), "ram_bytes": ram_end - sram,
              "sha256": {f"{name}.{ext}": sha256(blob).hexdigest() for ext, blob in images.items()}}
    if output:
        output.mkdir(parents=True, exist_ok=True)
        for ext, blob in images.items():
            (output / f"{name}.{ext}").write_bytes(blob)
        (output / f"{name}.json").write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")
    print(f"PASS {name} {preset.board} {kind} {record['address']} {len(data)} bytes, "
          f"RAM {ram_end - sram} bytes, ELF/" + "/".join(images), flush=True)
    return record


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("variants", nargs="*", metavar="VARIANT")
    parser.add_argument("--all", action="store_true", help="build the standard presets (experimental images are explicit)")
    parser.add_argument("--list", action="store_true")
    parser.add_argument("--build-root", type=Path, default=Path("build-multi-probe"))
    parser.add_argument("--output", type=Path, help="export checked images and SHA256 metadata")
    parser.add_argument("--check-only", action="store_true", help="verify existing builds without west")
    parser.add_argument("--cmake-arg", action="append", default=[])
    args = parser.parse_args()
    choices = {**PRESETS, **EXPERIMENTAL}
    if args.list:
        for name, item in choices.items():
            label = " (experimental, no west flash)" if name == "linke-slot" else (
                " (experimental, CH32V003 SWIO)" if name in EXPERIMENTAL else "")
            print(f"{name:12} {item.board:38} {item.mode}{label}")
        return
    if (not args.variants and not args.all) or any(v not in choices for v in args.variants):
        parser.error("specify one or more presets, see --list")
    if args.all and args.variants:
        parser.error("choose --all or name the explicit presets")
    for name in PRESETS if args.all else args.variants:
        directory = args.build_root.resolve() / name
        if not args.check_only:
            build(choices[name], directory, args)
        verify(name, directory, args.output)


if __name__ == "__main__":
    main()
