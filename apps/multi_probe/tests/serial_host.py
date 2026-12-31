#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Test the dedicated UART through a native_sim PTY and a real OpenOCD process."""
import argparse
import os
import re
import subprocess
import sys
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path

import serial

from network import connect, dap, expect_closed
from openocd_test import openocd

TOOLS = Path(__file__).resolve().parents[1] / "tools"
sys.path.insert(0, str(TOOLS))
from dap_serial import Probe, frame  # noqa: E402


@contextmanager
def running(cmd, marker, cwd=None, check_shutdown=False, start_timeout=20):
    with tempfile.TemporaryFile() as log:
        proc = subprocess.Popen(cmd, stdout=log, stderr=subprocess.STDOUT, cwd=cwd)
        try:
            for _ in range(int(start_timeout * 20)):
                text = os.pread(log.fileno(), 65536, 0).decode(errors="replace")
                if marker in text:
                    yield text
                    if check_shutdown:
                        rc = proc.wait(8)
                        output = os.pread(log.fileno(), 65536, 0)
                        if rc or b"Error:" in output or b"shutdown command invoked" not in output:
                            raise RuntimeError(f"unclean OpenOCD session ({rc})")
                    break
                if proc.poll() is not None:
                    raise RuntimeError(f"{cmd} exited with status {proc.returncode}")
                time.sleep(0.05)
            else:
                raise TimeoutError(f"{marker!r} never appeared")
        except Exception:
            print(os.pread(log.fileno(), 65536, 0).decode(errors="replace"))
            raise
        finally:
            proc.terminate()
            try:
                proc.wait(3)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()


def check_link(device):
    with serial.Serial(device, 115200, timeout=0.1, write_timeout=2) as uart:
        bad = frame(0, 1, b"\x02\x01")
        bad[3] ^= 1
        uart.write(bad + frame(5, 2, b"\x02\x01"))
        assert not uart.read(1), "bad CRC or target accepted"
        uart.write(b"\x7e" + bytes(150) + b"\x7e\x7d\x7e")
        assert not uart.read(1), "oversized or incomplete frame accepted"
        probe = Probe(uart, 0)
        probe.sequence = 0x7c
        assert probe.exchange(b"\x00\xff") == b"\x00\x02\x80\x00"
        assert probe.exchange(b"\x00\xf0" + b"\x7d\x7e" * 63) == b"\x00\x01\x03"
        assert probe.exchange(b"\x05\x00\x01\x02") == bytes([5, 0, 8])
    print("PASS UART bad CRC, wrong target, oversized frame, escaped sequence and max packet")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("executable", type=Path)
    parser.add_argument("--openocd", default="openocd")
    parser.add_argument("--wires-only", action="store_true")
    args = parser.parse_args()
    with running([str(args.executable.resolve()), "-rt", "-no-color"], "Multi-probe:") as log:
        path = re.search(r"uart_1 connected to pseudotty: (\S+)", log).group(1)
        check_link(path)
        for target, wire in enumerate(("swd", "jtag")):
            port = 4441 + target
            cmd = [sys.executable, str(TOOLS / "dap_serial.py"), path,
                   "--port", str(port), "--target", str(target)]
            with running(cmd, "Listening on"):
                with connect(port) as s:
                    assert dap(s, 0, 0xff) == b"\x00\x02\x80\x00"
                    assert dap(s, 2, target + 1) == bytes([2, target + 1])
                with connect(port) as s:
                    assert dap(s, 5, 0, 1, 2) == bytes([5, 0, 8])
                    s.sendall(b"DAP\0\x81\0\x01\0")
                    expect_closed(s)
                print(f"PASS UART proxy {wire} connect, disconnect and size limit")
                if not args.wires_only:
                    openocd(args.openocd, "cmsis-dap", wire)


if __name__ == "__main__":
    main()
