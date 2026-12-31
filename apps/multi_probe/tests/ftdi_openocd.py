#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Connect the unmodified OpenOCD ftdi driver to a native_sim USB/TAP fixture.

Run on a Linux host without access to physical USB buses. The .bit includes
synthetic test bytes only and is never intended for an FPGA.
"""
import argparse
import csv
import os
from pathlib import Path
import re
import socket
import struct
import subprocess as sp
import tempfile
import time


def read_devices():
    catalog = Path(__file__).resolve().parents[1] / "tools/xilinx_parts.csv"
    with catalog.open(encoding="ascii", newline="") as f:
        return {r["device"]: (int(r["ir_bits"]), [int(x, 16) for x in r["idcodes"].split("|")])
                for r in csv.DictReader(f)}


DEVICES = read_devices()
ALIASES = {"pl": "xc7z020", "zynq": "xc7z020", "artix": "xc7a35t"}


def pattern(start, count):
    return bytes((i * 71 + (i >> 8) + 0xa5) & 255 for i in range(start, start + count))


def bit_file(length, part):
    header = bytearray.fromhex("0009 0ff00ff00ff00ff000 0001")
    for key, field in zip(b"abcd", (b"usb-test", part, b"2000/01/01", b"00:00:00")):
        header.extend(struct.pack(">BH", key, len(field) + 1) + field + b"\0")
    return header + b"e" + struct.pack(">I", length) + pattern(0, length)


def bypass_svf(path, bits, size):
    # The all-ones instruction is independent of the SSI master SLR. Send
    # MSB-first test bytes in SVF scan order. No configuration commands.
    reverse = bytes(int(f"{i:08b}"[::-1], 2) for i in range(256))
    with path.open("w", encoding="ascii") as f:
        f.write(f"STATE RESET IDLE;\nSIR {bits} TDI ({(1 << bits) - 1:X});\n")
        for pos in range(0, size, 4096):
            data = pattern(pos, min(4096, size - pos)).translate(reverse)[::-1]
            f.write(f"SDR {len(data) * 8} TDI ({data.hex()});\n")


def run(args, root):
    if any(Path(p).exists() for p in ("/sys/bus/usb", "/dev/bus/usb")):
        raise SystemExit("Use an isolated test host without physical USB devices")
    deps = sp.check_output(["ldd", args.openocd], text=True)
    if "libusb-1.0.so" not in deps:
        raise SystemExit("This test needs OpenOCD linked to shared libusb-1.0")
    backend = root / "test-usb.so"
    sp.run(["cc", "-Wall", "-Werror", "-shared", "-fPIC", "-O2", "-o", backend,
            Path(__file__).resolve().with_name("ftdi_libusb.c")], check=True)
    model = ALIASES.get(args.target, args.target)
    width, codes = DEVICES[model]
    ident = args.idcode if args.idcode is not None else codes[0]
    if (ident & 0x0fffffff) not in codes or not 0 <= ident <= 0xffffffff:
        raise ValueError(f"unknown IDCODE for {model}")
    code = f"0x{ident:08x}"
    arm = "jtag newtap zynq cpu -irlen 4 -expected-id 0x4ba00477" if args.target == "zynq" else ""
    if width == 6:
        (root / "pattern.bit").write_bytes(bit_file(args.size, model[2:].encode("ascii")))
        driver = "pld create fixture.pld virtex2 -tap fixture.tap -no_jstart"
        test = "pld load fixture.pld pattern.bit"
    else:
        bypass_svf(root / "bypass.svf", width, args.size)
        driver = ""
        test = "svf bypass.svf -quiet"
    # The upstream scan_chain *formatter* uses buf_get_u32 even for IR=38.
    # Validate the IDCODEs from init itself, without the redundant formatter.
    cfg = root / "test.cfg"
    cfg.write_text(f"""gdb port disabled
    tcl port disabled
    telnet port disabled
    adapter driver ftdi
    adapter usb vid_pid 0x0403 0x6010
    ftdi channel 0
    ftdi layout_init 0x0008 0x000b
    adapter speed 1000
    transport select jtag
    jtag newtap fixture tap -irlen {width} -expected-id {code}
    {arm}
    {driver}
    init
    {test}
    runtest 16
    shutdown
    """, encoding="ascii")
    log = root / "native.log"
    with log.open("wb") as sink, sp.Popen([args.simulator, "-no-color"], cwd=root,
                                          stdout=sink, stderr=sp.STDOUT) as sim:
        try:
            deadline = time.monotonic() + 90
            while "Virtual FTDI USB host ready" not in log.read_text(errors="replace"):
                if sim.poll() is not None or time.monotonic() > deadline:
                    raise RuntimeError("virtual host did not start")
                time.sleep(0.05)
            mps = int(re.search(r"Virtual FTDI USB host ready, MPS (64|512)", log.read_text())[1])
            with socket.create_connection(("127.0.0.1", 4478 if mps == 64 else 4477), timeout=15) as sock:
                sock.settimeout(None)
                sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                sock.sendall(struct.pack("<BBIH", 0xf1, width | (0x80 if arm else 0), ident, 0))
                if sock.recv(2, socket.MSG_WAITALL) != bytes(2):
                    raise RuntimeError("model selection failed")
                fd = sock.fileno()
                env = dict(os.environ, LD_PRELOAD=str(backend), FTDI_TEST_SOCKET=str(fd))
                result = sp.run([args.openocd, "-f", cfg], cwd=root, env=env, pass_fds=(fd,),
                                text=True, stdout=sp.PIPE, stderr=sp.STDOUT,
                                timeout=max(600, args.size // 400))
                print(result.stdout)
                result.check_returncode()
                ids = re.findall(r"tap/device found: (0x[0-9a-f]+)", result.stdout.lower())
                if "Error:" in result.stdout or ids != [code] + (["0x4ba00477"] if arm else []):
                    raise RuntimeError(f"unexpected JTAG chain {ids}")
            if sim.wait(timeout=90):
                raise RuntimeError("simulated target rejected data")
            match = re.search(r"JPROGRAM=(\d+) CFG_IN=(\d+) mismatches=(\d+)", log.read_text())
            wanted = (1, args.size * 8, 0) if width == 6 else (0, 0, 0)
            if not match or tuple(map(int, match.groups())) != wanted:
                raise RuntimeError("wrong program count or bit sequence")
            scan = re.search(r"TAP IR=(\d+) BYPASS_BITS=(\d+)", log.read_text())
            if not scan or tuple(map(int, scan.groups())) != (width, 0 if width == 6 else args.size * 8):
                raise RuntimeError("wrong instruction length or BYPASS bit count")
        finally:
            if sim.poll() is None:
                sim.kill()
                sim.wait()
            print("\n".join(log.read_text(errors="replace").splitlines()[-7:]))
    kind = "CFG_IN" if width == 6 else "BYPASS (scan only)"
    print(f"PASS OpenOCD FTDI driver to Zephyr USB to simulated TAP, {args.size} {kind} bytes, "
          f"{model} {code} IR={width} MPS={mps}", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("simulator", type=Path)
    parser.add_argument("openocd", type=Path)
    parser.add_argument("--size", type=int, default=4097)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--target", type=str.lower, choices=(*ALIASES, *DEVICES), default="pl",
                      help="FPGA part, pl, zynq (PL + ARM DAP), or artix. IR > 6 exercises BYPASS only")
    mode.add_argument("--matrix", action="store_true", help="check every catalog part and ID variant")
    parser.add_argument("--idcode", type=lambda x: int(x, 0), help="one catalog ID including revision")
    options = parser.parse_args()
    options.simulator = options.simulator.resolve(strict=True)
    options.openocd = options.openocd.resolve(strict=True)
    if not 1 <= options.size <= 2**28:
        parser.error("test payload length must be 1..268435456 bytes")
    if options.matrix and options.idcode is not None:
        parser.error("--idcode requires a single target")
    cases = ([(name, code) for name, (_, ids) in DEVICES.items() for code in ids] if options.matrix
             else [(options.target, options.idcode)])
    for options.target, options.idcode in cases:
        with tempfile.TemporaryDirectory(prefix="ftdi-virtual-") as folder:
            run(options, Path(folder))
    if options.matrix:
        print(f"PASS {len(DEVICES)} part models, {len(cases)} ID cases, synthetic traffic only")
