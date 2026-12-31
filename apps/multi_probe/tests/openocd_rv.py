#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Run upstream OpenOCD against the bit-level RISC-V debug fixture on target A."""
import argparse
from pathlib import Path
import struct
import subprocess
import time
from types import SimpleNamespace

from network import connect, dap, exact
from serial_host import running
from probe_ctl import control, console_exchange, selftest  # serial_host adds tools to sys.path
import probe_openocd as launch


def wire_test():
    with connect(4441) as sock:
        def bits(n, tms, tdi=0, read=False):
            data = tdi.to_bytes((n + 7) // 8, "little")
            flags = n | (0x40 if tms else 0) | (0x80 if read else 0)
            reply = dap(sock, 0x14, 1, flags, *data)
            assert reply[:2] == b"\x14\0", reply.hex()
            return int.from_bytes(reply[2:], "little")

        def scan(n, value, ir=False):
            bits(2 if ir else 1, True)
            bits(2, False)
            out = bits(n-1, False, value & ((1 << (n-1))-1), True)
            out |= bits(1, True, value >> (n-1), True) << (n-1)
            bits(1, True)
            bits(1, False)
            return out

        assert dap(sock, 2, 2) == bytes([2, 2])
        assert dap(sock, 0x80, 77, 80, 0) == b"\xff"
        assert dap(sock, 0x80, 77, 80, 1) == bytes.fromhex("80 18 05 70 30")
        bits(5, True)
        bits(1, False)
        assert scan(32, 0) == 0x4d500001
        assert scan(5, 0x10, True) == 1
        assert scan(32, 0) == 0x1071
        scan(5, 0x11, True)
        scan(41, (0x7f << 34) | 1)
        assert scan(41, 0) == (0x7f << 34) | (0x30700518 << 2)
        # Reserved opcode causes a sticky failure until DTMCS.dmireset.
        scan(41, 3)
        assert scan(41, 0) & 3 == 2
        scan(5, 0x10, True)
        assert scan(32, 1 << 16) == 0x1871
        assert scan(32, 0) == 0x1071
        assert dap(sock, 3) == bytes([3, 0])
    print("PASS virtual TAP ID, DTMCS, GPIO RVSWD CHIPID, sticky failure and dmireset")


class Channel:
    """Virtual USB host control pipes. The actual client lives in probe_ctl."""
    def __init__(self, sock):
        self.sock = sock

    def exchange(self, magic, payload):
        self.sock.sendall(struct.pack("<4sHBB", magic, len(payload), 1, 0) + payload)
        signature, size, kind, pad = struct.unpack("<4sHBB", exact(self.sock, 8))
        assert (signature, kind, pad) == (magic, 2, 0) and size <= 512
        return exact(self.sock, size)


class Feature(Channel):
    def write(self, msg):
        assert not self.exchange(b"HID\0", msg)

    def read(self):
        return self.exchange(b"HID\0", b"\x01")


class Console(Channel):
    def write(self, msg):
        self.reply = self.exchange(b"CDC\0", msg)
        return len(msg)

    def read_until(self, end, size):
        assert self.reply.endswith(end) and len(self.reply) <= size
        return self.reply


def control_test(two_wire):
    with connect(4441) as sock:
        hid, cdc = Feature(sock), Console(sock)
        count = 4 if two_wire else 5
        if two_wire:
            for fn, channel in ((control, hid), (console_exchange, cdc)):
                try:
                    fn(channel, "jtag")
                except ValueError as exc:
                    assert "not available" in str(exc)
                else:
                    raise AssertionError("two-wire port enabled physical JTAG")
        assert "mode=swd " in control(hid, "swd")
        result = selftest(hid, cdc)
        assert result == f"PASS HID and CDC cross-read {count} modes and restored swd"
        print(result)
        assert "mode=openocd " in control(hid, "openocd")
        assert dap(sock, 2, 2) == bytes([2, 2])
        assert dap(sock, 0x80, 77, 80, 1) == bytes.fromhex("80 18 05 70 30")
        for fn, channel in ((control, hid), (console_exchange, cdc)):
            assert "active=rvswd" in fn(channel, None)
            try:
                fn(channel, "swd")
            except RuntimeError as exc:
                assert "ERR busy" in str(exc)
            else:
                raise AssertionError("busy bridge changed mode")
        assert dap(sock, 3) == bytes([3, 0])
    print("PASS probe_ctl blocks both HID and CDC takeover of active RVSWD via virtual USB")


def stop_openocd(exe, *, arm=False):
    # The Windows process owns the Windows loopback address under WSL NAT.
    # Do not bind the Tcl socket to a LAN address to cross that boundary.
    cpu = "ch32f.cpu" if arm else "ch32.cpu"
    command = "if {[" + cpu + " curstate] eq {running}} {shutdown} else {shutdown error}"
    if exe.lower().endswith(".exe"):
        script = (
            "$c = [Net.Sockets.TcpClient]::new('127.0.0.1',6668);"
            "try { $s=$c.GetStream(); $b=[Text.Encoding]::ASCII.GetBytes('" + command + "' + [char]26);"
            " $s.Write($b,0,$b.Length) } finally { $c.Dispose() }"
        )
        subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script],
                       check=True, timeout=15)
    else:
        with connect(6668) as ctl:
            ctl.sendall(command.encode("ascii") + b"\x1a")


def inspect_test(exe, configs):
    opts = SimpleNamespace(check=False, inspect=True, tcp_port=4441, serial=None, speed=400,
                           gdb_port=3333, dap_only=False, stock_linke=False, transport="jtag")
    cmd, _ = launch.make_command(exe, configs, launch.CH32, opts)
    # Windows OpenOCD under WSL accepts a translated cwd, not Linux path strings.
    args = [exe] + [arg.removeprefix(str(configs) + "/") for arg in cmd[5:]]
    result = subprocess.run(args, cwd=configs, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                            timeout=55, text=True)
    if result.returncode or "Error:" in result.stdout or any(s not in result.stdout for s in (
            "WCH chip ID 0x30700518", "CH32 memory ID 0x30700518", "PASS CH32 inspect and resume")):
        raise RuntimeError(f"incomplete --inspect ({result.returncode})\n{result.stdout}")
    print("PASS launcher --inspect validates simulated DMI and ESIG, reads PC and resumes")


def gdb_test(args, configs):
    cmd = [args.openocd, "-c", "gdb port 3338", "-c", "tcl port 6668", "-c", "telnet port disabled",
           "-c", "set MP_TCP_PORT 4441", "-f", "interface/multi-probe.cfg", "-f", "target/multi-probe-ch32.cfg",
           "-c", "init", "-c", "mp_release"]
    with running(cmd, "Listening on port 6668", cwd=configs, check_shutdown=True):
        client = [args.gdb, "-q", "-nx", "-batch"]
        for line in ("set architecture riscv:rv32", "set remotetimeout 40", "target extended-remote 127.0.0.1:3338",
                     "monitor mp_chipid", "set $a0=0x1c3e5a79", "set {unsigned int}0x20000010=0xcafe4321",
                     "x/wx 0x20000010", "x/2wx $pc", "x/i $pc", "stepi",
                     r'printf "PC=%#x A0=%#x\n", $pc, $a0',
                     "hbreak *0x08000114", "continue", r'printf "STOP=%#x\n", $pc',
                     "delete breakpoints", "stepi", r'printf "AFTER=%#x\n", $pc',
                     "break *0x08000120", "continue", r'printf "PLAIN=%#x\n", $pc',
                     "delete breakpoints", "x/wx 0x08000120", "detach"):
            client.extend(("-ex", line))
        try:
            # A virtual USB transaction clocks the probe and the target GPIO
            # models. Allow slow hosts time to complete both breakpoint runs.
            result = subprocess.run(client, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                    timeout=240, text=True, errors="replace")
        except subprocess.TimeoutExpired as exc:
            if exc.stdout:
                print(exc.stdout.decode(errors="replace"), flush=True)
            raise
        finally:
            stop_openocd(args.openocd)
        print(result.stdout)
        out = result.stdout.lower()
        expected = ("0x30700518", "0xcafe4321", "0x00000013", "nop", "pc=0x8000108 a0=0x1c3e5a79",
                    "breakpoint 1,", "stop=0x8000114", "after=0x8000118", "breakpoint 2,",
                    "plain=0x8000120", "detached")
        if (result.returncode or "cannot insert breakpoint" in out or any(s not in out for s in expected)
                or "0x00000013" not in out.partition("plain=0x8000120")[2]):
            raise RuntimeError(f"incomplete GDB session ({result.returncode})")
    print("PASS RV hardware trigger, continue to 0x08000114, delete, step to 0x08000118")
    print("PASS RV GDB break at 0x08000120 used a trigger, instruction still NOP")
    print("PASS GDB remote attach, chip ID, RAM, NOP, step, register and automatic resume on detach")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("executable", type=Path)
    parser.add_argument("--openocd", default="openocd")
    parser.add_argument("--gdb")
    parser.add_argument("--usb-host", action="store_true")
    parser.add_argument("--two-wire", action="store_true")
    parser.add_argument("--wires-only", action="store_true")
    args = parser.parse_args()
    configs = Path(__file__).resolve().parents[1] / "openocd"
    banner = "Virtual USB host on" if args.usb_host else "127.0.0.1:7000"
    with running([str(args.executable.resolve()), "-rt", "-no-color"], banner):
        if args.usb_host:
            control_test(args.two_wire)
        wire_test()
        if args.wires_only:
            return
        time.sleep(0.05)
        inspect_test(args.openocd, configs)
        cmd = [args.openocd, "-c", "gdb port disabled", "-c", "tcl port disabled",
               "-c", "telnet port disabled", "-c", "set MP_TCP_PORT 4441",
               "-f", "interface/multi-probe.cfg", "-f", "target/multi-probe-ch32.cfg"]
        for item in ("init", "mp_chipid", "halt", "reg pc", "reg a0 0x71abcdef", "reg a0",
                     "mww 0x20000000 0x1a2b3c4d", "mdw 0x20000000", "resume", "halt", "reg a0 force",
                     "step", "reg pc", "shutdown"):
            cmd.extend(("-c", item))
        result = subprocess.run(cmd, cwd=configs, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                timeout=55, text=True)
        print(result.stdout)
        out = result.stdout.lower()
        if result.returncode or "error:" in out or any(s not in out for s in (
                "0x4d500001", "wch chip id 0x30700518", "71abcdef", "1a2b3c4d", "08000104")):
            raise RuntimeError(f"incomplete OpenOCD debug session ({result.returncode})")
        print("PASS OpenOCD RISC-V examine, CHIPID, halt/resume, register, RAM and step via RVSWD")
        if args.gdb:
            gdb_test(args, configs)
        if args.usb_host:
            with connect(4441) as sock:
                assert "active=idle" in control(Feature(sock), None)
            speed = "FS (two-wire)" if args.two_wire else "HS"
            print(f"PASS upstream OpenOCD via the virtual USB {speed} endpoints, released on disconnect")


if __name__ == "__main__":
    main()
