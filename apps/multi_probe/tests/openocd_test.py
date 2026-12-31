#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Exercise native_sim's test-only GPIO fixtures via XVC and OpenOCD."""
import argparse
import os
import struct
import subprocess
import tempfile
import time
from pathlib import Path

from network import connect, dap, exact


def check_wires():
    with connect(2543) as sock:
        # Five TMS ones to reset, idle, select DR, capture, shift 32, update, idle.
        tms = [1] * 5 + [0, 1, 0, 0] + [0] * 31 + [1, 1, 0]
        width = (len(tms) + 7) // 8
        vector = sum(v << i for i, v in enumerate(tms)).to_bytes(width, "little")
        sock.sendall(b"shift:" + struct.pack("<I", len(tms)) + vector + bytes(width))
        bits = int.from_bytes(exact(sock, width), "little")
        assert ((bits >> 9) & 0xffffffff) == 0x4ba00477, hex(bits)
    with connect(4441) as sock:
        assert dap(sock, 2, 1) == bytes([2, 1])
        result = dap(sock, 5, 0, 1, 2)
        assert result == bytes([5, 1, 1]) + struct.pack("<I", 0x2ba01477), result.hex()
        # SELECT = 0, MEM-AP TAR = 0x20000000, write then read two words.
        def single(req, value):
            assert dap(sock, 5, 0, 1, req, *struct.pack("<I", value)) == bytes([5, 1, 1])
        single(8, 0)
        single(5, 0x20000000)
        data = struct.pack("<II", 0xdeadbeef, 0x11223344)
        assert dap(sock, 6, 0, 2, 0, 13, *data) == bytes([6, 2, 0, 1])
        single(5, 0x20000000)
        result = dap(sock, 6, 0, 2, 0, 15)
        assert result == bytes([6, 2, 0, 1]) + data, result.hex()
        # Three reserved AP selections make the wire model inject two
        # WAITs, a persistent FAULT or a wrong data parity bit, respectively.
        assert dap(sock, 4, 0, 1, 0, 0, 0) == bytes([4, 0])
        single(8, 0xfe000000)
        assert dap(sock, 5, 0, 1, 3) == bytes([5, 0, 2])
        assert dap(sock, 4, 0, 2, 0, 0, 0) == bytes([4, 0])
        single(8, 0xfe000000)
        assert dap(sock, 5, 0, 1, 3) == bytes([5, 1, 1]) + bytes(4)
        single(8, 0xfd000000)
        assert dap(sock, 5, 0, 1, 3) == bytes([5, 0, 4])
        single(8, 0xfc000000)
        assert dap(sock, 5, 0, 1, 3) == bytes([5, 0, 8])
        single(8, 0)
        assert dap(sock, 5, 0, 1, 2) == bytes([5, 1, 1]) + struct.pack("<I", 0x2ba01477)
        print("PASS SWD WAIT retry limit, recovery, FAULT and parity rejection")
        assert dap(sock, 3) == bytes([3, 0])
    print("PASS GPIO XVC IDCODE, SWD DPIDR, AP block write and posted read")
    with connect(4442) as sock:
        assert dap(sock, 2, 2) == bytes([2, 2])
        assert dap(sock, 0x12, 6, 31) == bytes([0x12, 0])  # Reset, Run-Test/Idle
        assert dap(sock, 0x15, 1, 4) == bytes([0x15, 0])
        assert dap(sock, 0x16, 0) == bytes([0x16, 0]) + struct.pack("<I", 0x4ba00477)
        assert dap(sock, 5, 1, 1, 2) == bytes([5, 0, 8])  # no such TAP
        assert dap(sock, 4, 1, 1, 0, 0, 0) == bytes([4, 0])
        assert dap(sock, 5, 0, 1, 8, 0, 0, 0, 0xfe) == bytes([5, 0, 2])
        assert dap(sock, 8, 0, 1, 0, 0, 0) == bytes([8, 0])
        assert dap(sock, 4, 1, 2, 0, 1, 0) == bytes([4, 0])
        assert dap(sock, 5, 0, 1, 8, 0, 0, 0, 0xfe) == bytes([5, 1, 1])
        single(8, 0)
        single(1, 0x23000052)
        single(5, 0x20000020)
        data = struct.pack("<II", 0xfa11cafe, 0x87651234)
        assert dap(sock, 6, 0, 2, 0, 13, *data) == bytes([6, 2, 0, 1])
        single(5, 0x20000020)
        assert dap(sock, 6, 0, 2, 0, 15) == bytes([6, 2, 0, 1]) + data
        single(0x20, 0xffffffff)
        single(5, 0x20000020)
        assert dap(sock, 5, 0, 1, 0x1f, *data[:4]) == bytes([5, 1, 1])
        assert dap(sock, 3) == bytes([3, 0])
    print("PASS ADIv5 JTAG-DP IDCODE, index, WAIT, WriteABORT, TransferBlock, match and MEM-AP")


def openocd(exe, backend, wire, *, dpidr=0x2ba01477):
    port = (4441 if backend == "cmsis-dap" else 9824) + int(wire == "jtag")
    prefix = "cmsis-dap tcp" if backend == "cmsis-dap" else backend
    cmds = ["gdb port disabled", "tcl port disabled", "telnet port disabled",
            f"adapter driver {backend}"]
    if backend == "cmsis-dap":
        cmds.append("cmsis-dap backend tcp")
    cmds.extend([f"{prefix} host 127.0.0.1", f"{prefix} port {port}",
                 f"transport select {wire}", "adapter speed 500"])
    if wire == "jtag":
        cmds.extend(["jtag newtap sim tap -irlen 4 -expected-id 0x4ba00477",
                     "dap create sim.dap -tap sim.tap",
                     "target create sim.ap mem_ap -dap sim.dap -ap-num 0", "init", "scan_chain",
                     "mww 0x20000040 0x31afc0de", "mdw 0x20000040 1"])
        marker = "31afc0de"
    else:
        cmds.extend([f"swd newdap sim cpu -expected-id {dpidr:#x}",
                     "dap create sim.dap -chain-position sim.cpu",
                     "target create sim.ap mem_ap -dap sim.dap -ap-num 0", "init",
                     "mww 0x20000000 0x51a7c0de", "mdw 0x20000000 1"])
        marker = "51a7c0de"
    cmds.append("shutdown")
    proc = subprocess.run([exe] + [x for cmd in cmds for x in ("-c", cmd)],
                          text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=20)
    if proc.returncode or marker not in proc.stdout.lower() or "Error:" in proc.stdout:
        raise RuntimeError(f"{backend}/{wire} rc={proc.returncode}\n{proc.stdout}")
    print(f"PASS OpenOCD {backend}/{wire} {marker}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("executable", type=Path)
    parser.add_argument("--openocd", default="openocd")
    parser.add_argument("--wires-only", action="store_true")
    args = parser.parse_args()
    with tempfile.TemporaryFile() as log:
        proc = subprocess.Popen([str(args.executable.resolve()), "-rt", "-no-color"],
                                stdout=log, stderr=subprocess.STDOUT)
        try:
            for _ in range(160):
                if b"127.0.0.1:7000" in os.pread(log.fileno(), 65536, 0):
                    break
                time.sleep(0.05)
            else:
                raise RuntimeError("simulator did not start listening")
            check_wires()
            if not args.wires_only:
                for adapter in ("cmsis-dap", "remote_bitbang"):
                    for wire in ("jtag", "swd"):
                        openocd(args.openocd, adapter, wire)
        except Exception:
            print(os.pread(log.fileno(), 65536, 0).decode(errors="replace"))
            raise
        finally:
            proc.terminate()
            proc.wait(timeout=3)


if __name__ == "__main__":
    main()
