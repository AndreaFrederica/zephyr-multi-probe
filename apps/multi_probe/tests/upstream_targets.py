#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Run unmodified upstream target scripts against the native_sim debug ports.

Use the vutility build produced by tests/run.py. Each --tool accepts an
OpenOCD executable and its scripts directory. With WSL interop the Windows
executable, scripts and app must be on the same Windows drive. No USB devices
are opened. The fixture models the debug port, not vendor Flash algorithms.
"""
import argparse
from contextlib import redirect_stdout
from hashlib import sha256
import io
import os
from pathlib import Path
import struct
from types import SimpleNamespace

from utility import Utility, connect, launch, running


TARGETS = (
    ("swd", "st/stm32f1x", "stm32f1x.cpu", b"CHIP", "SWD DPIDR 0x1ba01477"),
    ("jtag", "silabs/sim3x", "SiM3x.cpu", b"JTAP", "tap/device found: 0x4ba00477"),
)


def fingerprint(label, path):
    print(f"Input SHA256 {label} {sha256(path.read_bytes()).hexdigest()}")


def inspect(exe, scripts, identity, ids, port):
    host = "windows" if exe.suffix.lower() == ".exe" else "linux"
    # launch.inspect_cpus runs with the app's openocd/ as working directory.
    # Relative names let the WSL and Windows processes use identical files.
    root = Path(os.path.relpath(scripts, launch.LOCAL))
    opts = SimpleNamespace(check=False, inspect=True, tcp_port=port, serial=None,
                           speed=500, gdb_port=3333, dap_only=False, stock_linke=False)
    for wire, target, cpu, fixture, dp in TARGETS:
        with connect(port) as sock:
            device = Utility(sock)
            assert not device.exchange(fixture, struct.pack("<I", 0x20004102))
            assert device.arm_state() == 0
        opts.transport = wire
        cmd, _ = launch.make_command(exe, root, target, opts)
        assert cmd[1:3] == ["-s", str(launch.LOCAL)]
        cmd[2] = "."
        cmd[3:] = [arg.removeprefix(str(launch.LOCAL) + "/") for arg in cmd[3:]]
        log = io.StringIO()
        try:
            with redirect_stdout(log):
                launch.inspect_cpus(cmd)
            assert dp in log.getvalue() and f"MP_CPU {cpu} cortex_m running" in log.getvalue()
            assert "MP_INSPECT_DONE 1" in log.getvalue()
        except (AssertionError, RuntimeError):
            print(log.getvalue())
            raise
        with connect(port) as sock:
            device = Utility(sock)
            assert device.arm_state() == 0
            flash = b"".join(device.arm_sample(i) for i in range(0, 65536, 512))
            assert flash == b"\x5a" * 65536 and device.arm_state() == 0
        print(f"PASS upstream --inspect {host} {identity} {ids[0]:04x}:{ids[1]:04x} {wire} {dp} "
              f"{cpu} Cortex-M3 running, no reset and 65536-byte flash unchanged.", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("executable", type=Path, help="vutility/zephyr/zephyr.exe")
    parser.add_argument("--tool", action="append", nargs=2, metavar=("OPENOCD", "SCRIPTS"), required=True)
    parser.add_argument("--port", type=int, default=4441, help="port compiled into this test model")
    args = parser.parse_args()
    if not __debug__ or not 1 <= args.port <= 65535:
        parser.error("enable Python assertions and select a valid TCP port")
    tools = [launch.paths(exe, Path(root)) for exe, root in args.tool]
    print("INTEROPERABILITY | Unmodified upstream scripts with CMSIS-DAP TCP, virtual USB and GPIO.")
    for exe, root in tools:
        fingerprint("dap-openocd/openocd.exe" if exe.suffix == ".exe" else "Linux upstream OpenOCD", exe)
        for _, target, *_ in TARGETS:
            file = f"target/{target}.cfg"
            fingerprint(file, root / file)
    fingerprint("openocd/inspect.cfg", launch.LOCAL / "inspect.cfg")
    fingerprint("tools/probe_openocd.py", Path(launch.__file__))
    marker = f"Virtual USB host on 127.0.0.1:{args.port}"
    with running([str(args.executable.resolve()), "-no-color"], marker, start_timeout=140) as log:
        assert "PASS native RV cold start" in log
        for identity, ids in (("linkdap", (0x1a86, 0x8012)), ("multi", (0x2fe3, 0x0206))):
            with connect(args.port) as sock:
                device = Utility(sock)
                reply = device.exchange(b"CDC\0", f"usb {identity}\n".encode())
                assert reply == f"OK next={identity}\r\n".encode()
                assert not device.exchange(b"ENUM", b"\0")
                assert struct.unpack_from("<HH", device.exchange(b"DESC", b"\0"), 8) == ids
            for exe, scripts in tools:
                inspect(exe, scripts, identity, ids, args.port)
    print("Snapshot SHA256 all 64 KiB images", sha256(bytes([0x5a]) * 65536).hexdigest())
    print("LIMITS | Cortex-M3 debug port only. Neither the STM32 nor SiM3x Flash algorithm was executed.")


if __name__ == "__main__":
    main()
