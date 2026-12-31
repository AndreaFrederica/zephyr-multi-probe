#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Build and exercise Multi-Probe variants in native_sim. No physical device is opened."""
import argparse
import hashlib
import os
from pathlib import Path
import subprocess
import sys

APP = Path(__file__).resolve().parents[1]
USB = "tests/usb.conf"
FS = "tests/usb.overlay"
HS = FS + ";tests/usb_hs.overlay"
PROGRAMMERS = {"vwch", "vfull", "vfullhs", "vcompact"}
CASES = {
    "plain": ("", "", "network.py"),
    "model": ("tests/targets.conf", "", "openocd_test.py"),
    "rvdtm": ("tests/rv_dtm.conf", "", "openocd_rv.py"),
    "hostserial": ("tests/serial_host.conf", "tests/serial_host.overlay", "serial_host.py"),
    "vusb": (USB, FS, None),
    "vhs": (USB, HS, None),
    "vwch": (USB + ";profiles/wch.conf", FS, None),
    "vfull": (USB + ";profiles/full.conf", FS + ";profiles/full.overlay", None),
    "vfullhs": (USB + ";profiles/full.conf", HS + ";profiles/full.overlay", None),
    "vutility": (USB + ";profiles/full.conf;profiles/native.conf;tests/utility.conf",
                 FS + ";profiles/full.overlay", "utility.py"),
    "vswio": (USB + ";profiles/full.conf;profiles/native.conf;tests/utility.conf;profiles/swio.conf",
              FS + ";tests/swio.overlay;profiles/full.overlay", "swio.py"),
    "vcompact": (USB + ";profiles/full.conf;tests/two_wire.conf",
                 FS + ";tests/two_wire.overlay;profiles/full.overlay", None),
    "vdebug": (USB + ";profiles/full.conf;tests/rv_dtm.conf", HS + ";profiles/full.overlay", "openocd_rv.py"),
    "vdebug2": (USB + ";profiles/full.conf;tests/two_wire.conf;tests/rv_dtm.conf",
                FS + ";tests/two_wire.overlay;profiles/full.overlay", "openocd_rv.py"),
    "vnocdc": (USB + ";profiles/debug_only.conf;tests/two_wire.conf", FS + ";tests/two_wire.overlay", None),
    "vquad": (USB + ";tests/quad.conf", HS + ";tests/quad.overlay", None),
}


def run_case(name, args):
    conf, overlay, test = CASES[name]
    long_test = name in PROGRAMMERS and args.linke_image is not None
    output = args.build_dir.resolve() / name
    exe = output / "zephyr/zephyr.exe"
    print(f"\n=== {name} ===", flush=True)
    if not args.no_build:
        cmd = [sys.executable, "-m", "west", "build", "-b", "native_sim/native/64",
               "-d", str(output), str(APP), "--", "-DZEPHYR_TOOLCHAIN_VARIANT=host"]
        if conf:
            cmd.append(f"-DEXTRA_CONF_FILE={conf}")
        if overlay:
            cmd.append(f"-DEXTRA_DTC_OVERLAY_FILE={overlay}")
        if name in PROGRAMMERS:
            image = args.linke_image.resolve() if args.linke_image else ""
            cmd.append(f"-DPROBE_TEST_LINKE_IMAGE={image}")
        cmd.extend(args.cmake_arg)
        subprocess.run(cmd, check=True)
        if long_test:
            inc = output / "zephyr/include/generated/linke_image.inc"
            embedded = bytes(int(word, 0) for word in inc.read_text().split(",") if word.strip())
            if embedded != args.linke_image.read_bytes():
                raise ValueError("generated LinkE test data does not match the input image")
    if test:
        cmd = [sys.executable, "-B", "-u", str(APP / "tests" / test), str(exe)]
        if test != "network.py":
            cmd.extend(["--openocd", args.openocd])
            if name in ("vdebug", "vdebug2"):
                cmd.append("--usb-host")
            if name == "vdebug2":
                cmd.append("--two-wire")
            if args.gdb and test == "openocd_rv.py":
                cmd.extend(["--gdb", args.gdb])
            if args.arm_gdb and test == "utility.py":
                cmd.extend(["--arm-gdb", args.arm_gdb])
            if args.wires_only:
                cmd.append("--wires-only")
    else:
        stop = 180 if name in PROGRAMMERS else 17
        cmd = [str(exe), "-no-color", f"-stop_at={stop}"]
        # A whole LinkE image needs millions of virtual clocks. No wall-time
        # pacing is necessary since both ends are on the same virtual bus.
        if not long_test:
            cmd.append("-rt")
    # vquad also binds TCP sockets. Never run these programs concurrently.
    log = output / "multi-probe-test.log"
    # A complete LinkE image clocks millions of simulated GPIO edges. Keep
    # partial output on disk even if the simulator or the host times out.
    # V3B issues a buffer load per word. The simulated GPIO bus can take
    # several minutes for that sequence and the cross-page breakpoints.
    timeouts = {"utility.py": 2400, "swio.py": 600, "openocd_rv.py": 420}
    with log.open("w", encoding="utf-8") as stream:
        proc = subprocess.run(cmd, stdout=stream, stderr=subprocess.STDOUT,
                              timeout=3600 if long_test else timeouts.get(test, 180))
    result = log.read_text(encoding="utf-8")
    print(result, end="", flush=True)
    proc.check_returncode()
    if test == "utility.py" and "PASS native utility protocol" not in result:
        raise RuntimeError("native USB utility regression did not finish")
    if not test and "PASS virtual USB bulk traffic" not in result:
        raise RuntimeError(f"{name} terminated before the virtual host finished")
    if name in ("vfull", "vfullhs", "vcompact") and "PASS console and HID" not in result:
        raise RuntimeError("management interfaces were not exercised")
    if name in PROGRAMMERS and "PASS CH32V305FB" not in result:
        raise RuntimeError("LinkE target page programming was not exercised")
    if long_test:
        data = args.linke_image.read_bytes()
        if f"PASS LinkE image {len(data)} bytes" not in result:
            raise RuntimeError("missing full LinkE image readback")
        print(f"LinkE image SHA256 {hashlib.sha256(data).hexdigest()}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--build-dir", type=Path, default=Path("build-multi-probe-tests"))
    parser.add_argument("--case", action="append", choices=CASES)
    parser.add_argument("--cmake-arg", action="append", default=[])
    parser.add_argument("--linke-image", type=Path, help="exercise a LinkE BIN on the virtual WCH target")
    parser.add_argument("--openocd", default="openocd", help="upstream build with CMSIS-DAP TCP")
    parser.add_argument("--gdb", help="also exercise RISC-V debug sessions through a real GDB")
    parser.add_argument("--arm-gdb", help="also debug the LinkDAP Cortex-M3 model through an ARM GDB")
    parser.add_argument("--no-build", action="store_true", help="run existing native_sim executables")
    parser.add_argument("--wires-only", action="store_true", help="skip external OpenOCD processes")
    args = parser.parse_args()
    if os.name != "posix" or not __debug__:
        parser.error("run on Linux or WSL with Python assertions enabled")
    if args.linke_image:
        if args.no_build or (args.case and not PROGRAMMERS.intersection(args.case)):
            parser.error("--linke-image requires a vwch, vfull, vfullhs or vcompact build")
        data = args.linke_image.read_bytes()
        if not 512 <= len(data) <= 131072 or b"[multi_probe wch_linke/ch32v305 flash]" not in data:
            parser.error("expected a Multi-Probe WCH-LinkE flash BIN")
    for name in args.case or CASES:
        run_case(name, args)
    print("PASS all selected native_sim cases")


if __name__ == "__main__":
    main()
