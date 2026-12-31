#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Check generated WCH west commands using Zephyr's runner, without launching OpenOCD."""
import argparse
import os
from pathlib import Path
import sys
from unittest.mock import patch

import yaml


APP = Path(__file__).resolve().parents[1]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--zephyr-base", type=Path, default=os.environ.get("ZEPHYR_BASE", APP.parents[1]))
    parser.add_argument("--build-root", type=Path, default=Path("build-multi-probe"))
    parser.add_argument("presets", nargs="*", help="default: all WCH presets")
    opts = parser.parse_args()
    base = opts.zephyr_base.resolve(strict=True)
    sys.path[:0] = [str(base / "scripts/west_commands"), str(base / "scripts")]
    from run_common import get_runner_config
    from runners.openocd import OpenOcdBinaryRunner

    sys.path.insert(0, str(APP / "tools"))
    from build import PRESETS

    for name in opts.presets or [n for n in PRESETS if n.startswith(("linke", "303", "307"))]:
        build = (opts.build_root / name).resolve(strict=True)
        path = build / "zephyr/runners.yaml"
        doc = yaml.safe_load(path.read_text(encoding="utf-8"))
        linke = name.startswith("linke")
        script = (base / "boards/wch/wch_linke/support/openocd.cfg" if linke else
                  APP / "openocd/wch-riscv-zephyr.cfg")
        ram = name == "303-ram"
        for verify_only in (False, True):
            argv = doc["args"]["openocd"] + (["--verify-only"] if verify_only else [])
            runner_parser = argparse.ArgumentParser(allow_abbrev=False)
            OpenOcdBinaryRunner.add_parser(runner_parser)
            args = runner_parser.parse_args(argv)
            config = get_runner_config(str(build), path, doc, args)._replace(openocd="no-physical-usb")
            runner = OpenOcdBinaryRunner.create(config, args)
            with patch.object(runner, "require"), patch.object(runner, "check_call") as run:
                runner.run("flash")
            run.assert_called_once()
            cmd = run.call_args.args[0]
            actual = Path(cmd[cmd.index("-f") + 1])
            assert cmd.count("-f") == 1 and actual.read_bytes() == script.read_bytes(), cmd
            assert any(Path(cmd[i + 1]).resolve() == actual.parent.resolve()
                       for i, s in enumerate(cmd) if s == "-s"), cmd
            commands = [cmd[i + 1] for i, s in enumerate(cmd) if s == "-c"]
            if ram:
                elf = (build / "zephyr/zephyr.elf").resolve(strict=True).as_posix()
                expected = [f"verify_image {elf}"] if verify_only else ["halt", f"load_image {elf}"]
                assert commands[:-2] == expected and commands[-2].startswith("resume 0x000000002"), cmd
                assert commands[-1] == "shutdown" and not any("flash write" in s for s in cmd), cmd
                continue
            image = (build / "zephyr/zephyr.bin").resolve(strict=True).as_posix()
            expected = ["linke_check_target" if linke else f"multi_probe_check_family 0x{name[:3]}"]
            if not verify_only:
                expected += ["halt", f"flash write_image erase {image} 0x08000000"]
            expected += ["halt", f"verify_image {image} 0x08000000", "reset run", "shutdown"]
            assert commands == expected and not any("load_image" in s for s in cmd), cmd
        mode = "ELF load to SRAM" if ram else "BIN write at 0x08000000"
        print(f"PASS {name} west OpenOCD {mode} and verify-only (intercepted)")


if __name__ == "__main__":
    main()
