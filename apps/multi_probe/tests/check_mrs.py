#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Exercise an installed MounRiver Studio toolchain with the kit's Flash ELFs, offline."""
import argparse
import hashlib
import json
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET


GENERATOR = Path(__file__).resolve().parents[1] / "tools/mrs_workspace.py"
PARTS = {"303": "CH32V303VCT6", "307": "CH32V307VCT6", "linke": "CH32V305FBP6"}


def validate(folder, elf, mcu, download):
    name = "EraseFlash" if download else "MultiProbe"
    project = folder / ("ERASE-FLASH" if download else "symbols-only")
    settings = project / ".mrs"
    workspace = json.loads((settings / (name + ".mrs-workspace")).read_bytes())
    assert workspace["folders"][-1]["path"] == project.as_posix()
    assert (project / (name + ".wvproj")).is_file()
    fields = dict(line.split("=", 1) for line in (project / ".template").read_text().splitlines() if "=" in line)
    assert fields["MCU"] == mcu and fields["Address"] == "0x08000000"
    enabled = {k for k, v in fields.items() if v == "true"}
    expected = {"Program", "Verify", "Reset"} if download else set()
    if download and mcu != PARTS["linke"]:
        expected.add("Erase All")
    assert enabled == expected and fields["Target Path"] == ("image.bin" if download else "")
    path = (project / "image.elf").as_posix() if download else elf.as_posix()
    attrs = {e.get("key").split(".")[-1]: e.get("value") for e in ET.parse(project / (name + ".launch")).getroot()}
    assert attrs["doStartGdbServer"] == attrs["doFirstReset"] == attrs["doContinue"] == "false"
    assert attrs["doSecondReset"] == attrs["loadImage"] == str(download).lower()
    assert attrs["symbolsFileName"] == path
    assert attrs["imageFileName"] == ((project / "load.elf").as_posix() if download else "")
    config, = json.loads((settings / "launch.json").read_bytes())["configurations"]
    server = config["openOCDCfg"]
    assert server["host"] == "127.0.0.1" and server["port"] == 3333 and not server["useLocalOpenOCD"]
    assert server["skipDownloadBeforeDebug"] != download and "preLaunchTask" not in config
    assert config["startup"]["loadedFiles"]["symbolFile"] == path
    assert config["startup"]["loadedFiles"]["executableFile"] == attrs["imageFileName"]
    task, = json.loads((settings / "tasks.json").read_bytes())["tasks"]
    assert task["type"] == "process" and task["args"][task["args"].index("--elf") + 1] == path
    assert "runOptions" not in task and "--inspect" not in task["args"]
    if not download:
        assert not list(project.glob("image.*"))
        assert not (project / "load.elf").exists()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mrs", required=True, type=Path, help="installed Studio 3 directory")
    parser.add_argument("--kit", type=Path, default=Path.cwd(), help="extracted Windows or debug kit")
    parser.add_argument("presets", nargs="*", help="optional list, defaults to every WCH Flash image")
    args = parser.parse_args()
    if not __debug__:
        parser.error("this test needs Python assertions enabled")
    root = args.kit.resolve(strict=True)
    symbols = root / "symbols"
    images = json.loads((symbols / "manifest.json").read_bytes())["images"]
    presets = {name: PARTS[name.split("-")[0]] for name, rec in images.items()
               if rec["placement"] == "flash" and name.split("-")[0] in PARTS and Path(name).name == name}
    if not presets or any(name not in presets for name in args.presets):
        parser.error("choose a WCH Flash preset from symbols/manifest.json")

    # Only the generator runs. It calls local GDB in batch mode, objcopy and
    # the launcher's --check. Never open Studio, its tasks, or a USB device.
    for preset in args.presets or sorted(presets):
        mcu = presets[preset]
        elf = symbols / (preset + ".elf")
        with tempfile.TemporaryDirectory(prefix="MRS check ") as tmp:
            folder = Path(tmp).resolve() / "Test project"
            cmd = [sys.executable, "-B", str(GENERATOR), "--mrs", str(args.mrs), "--target", "ch32",
                   "--mcu", mcu, "--elf", str(elf), "--output", str(folder), "--add-download"]
            result = subprocess.run(cmd, capture_output=True, text=True, errors="replace", timeout=120)
            if result.returncode or "PASS offline GDB" not in result.stdout or "PASS config only" not in result.stdout:
                sys.exit(f"{preset} failed\n{result.stdout}\n{result.stderr}")
            for download in (False, True):
                validate(folder, elf, mcu, download)
                project = folder / ("ERASE-FLASH" if download else "symbols-only")
                note = (project / "BREAKPOINTS.txt").read_text(encoding="utf-8").strip()
                assert "rewrite target Flash" in note and "CH32V203" in note and note in result.stdout
            image = folder / "ERASE-FLASH"
            assert (image / "image.elf").read_bytes() == elf.read_bytes()
            data = (image / "image.bin").read_bytes()
            assert hashlib.sha256(data).hexdigest() == images[preset]["bin_sha256"]
            load = (image / "load.elf").read_bytes()
            assert load[:28] == elf.read_bytes()[:28]
            typ, off, vma, lma, size, mem, flags, align = struct.unpack_from("<8I", load, 52)
            assert (typ, vma, lma, mem, flags, align) == (1, 0x08000000, 0x08000000, size, 5, 4)
            assert size == (len(data) + 255) & ~255 and load[off:] == data.ljust(size, b"\xff")
            if (root / "firmware").is_dir():
                assert data == (root / "firmware" / (preset + ".bin")).read_bytes()
            status = "SDK template missing" if "WARNING No Studio SDK" in result.stdout else "SDK matched"
            print(f"PASS offline MRS {preset} {mcu} {len(data)} bytes, {status}, no USB", flush=True)


if __name__ == "__main__":
    main()
