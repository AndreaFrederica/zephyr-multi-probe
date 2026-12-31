#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Compile the WCH host DMI driver and target caller with an in-memory USB link."""
import argparse
from hashlib import sha256
import os
from pathlib import Path
import subprocess
import tempfile

from check_protocol_sources import APP, DMI_TARGET, DRIVER, NOR, WCH, sources
from source_review import git_env
from test_wch_openocd import driver_parts, flash_parts


def exercise(root, cc, patched):
    driver = (root / DRIVER).read_text(encoding="latin1")
    target = (root / DMI_TARGET).read_text(encoding="latin1")
    (root / "dmi-driver.inc").write_text(driver_parts(driver, (), ("DMI_OP",)), encoding="latin1")
    caller, = flash_parts(target, ("dmi_op_timeout",))
    (root / "dmi-target.inc").write_text(caller, encoding="latin1")
    exe = root / ("kit.exe" if patched else "original.exe")
    subprocess.run([cc, "-std=c17", "-O2", f"-DKIT={int(patched)}", "-I", root,
                    APP / "tests/dmi_host.c", "-o", exe], timeout=60, check=True)
    subprocess.run([exe], check=True, timeout=15)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("tree", type=Path, help="pinned WCH source directory or wch-openocd-src.tar")
    parser.add_argument("--cc", default=os.environ.get("CC", "gcc"))
    args = parser.parse_args()
    source = sources(args.tree, WCH)
    patch = (APP / "tools/wch-write.patch").read_bytes().replace(b"\r\n", b"\n")
    with tempfile.TemporaryDirectory(prefix="wch-dmi-check-") as work:
        root = Path(work)
        for name in (DRIVER, NOR, DMI_TARGET):
            dest = root / name
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(source[name].encode("latin1"))
        exercise(root, args.cc, False)
        subprocess.run(["git", "-c", "core.autocrlf=false", "apply", "--whitespace=error", "-"], cwd=root, input=patch,
                       check=True, timeout=30, env=git_env(root))
        exercise(root, args.cc, True)
    print("Input SHA256 wch-write.patch", sha256(patch).hexdigest())


if __name__ == "__main__":
    main()
