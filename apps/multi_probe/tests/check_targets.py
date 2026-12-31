#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Parse the trusted upstream target scripts with both CMSIS-DAP transports. No init."""
import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
import csv
from pathlib import Path
import sys
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import probe_openocd as launch  # noqa: E402


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path, help="destination CSV for config-only results")
    parser.add_argument("--openocd")
    parser.add_argument("--scripts", type=Path)
    parser.add_argument("--jobs", type=int, choices=range(1, 9), default=3)
    args = parser.parse_args()
    exe, root = launch.paths(args.openocd, args.scripts)
    names = launch.targets(root)

    def check(name):
        result = []
        for wire in ("swd", "jtag"):
            conf = SimpleNamespace(transport=wire, dap_only=False, serial=None, speed=500,
                                   check=True, gdb_port=3333, tcp_port=None, inspect=False)
            try:
                cpus = launch.check_config(*launch.make_command(exe, root, name, conf))
            except RuntimeError:
                cpus = ""
            result.append(cpus)
        return name, *result

    counts = Counter()
    with args.output.open("w", encoding="utf-8", newline="") as stream, ThreadPoolExecutor(args.jobs) as pool:
        writer = csv.writer(stream)
        writer.writerow(("target_script", "swd_config_only", "jtag_config_only"))
        for i, (name, swd, jtag) in enumerate(pool.map(check, names), 1):
            writer.writerow((name, swd, jtag))
            counts[bool(swd), bool(jtag)] += 1
            if i % 50 == 0:
                print(f"Parsed {i}/{len(names)} target files", flush=True)
    print(f"PASS OpenOCD config-only matrix {len(names)} upstream files, "
          f"SWD only {counts[True, False]}, JTAG only {counts[False, True]}, "
          f"both {counts[True, True]}, neither {counts[False, False]}")


if __name__ == "__main__":
    main()
