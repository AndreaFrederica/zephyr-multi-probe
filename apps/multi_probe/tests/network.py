#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Run native_sim with two target ports, real sockets and a target UART PTY."""
import argparse
import os
import re
import select
import socket
import struct
import subprocess
import tempfile
import time
import tty
from contextlib import closing
from pathlib import Path


def exact(sock, count):
    data = bytearray()
    while len(data) < count:
        part = sock.recv(count - len(data))
        if not part:
            raise EOFError(f"peer closed after {len(data)}/{count} bytes")
        data.extend(part)
    return bytes(data)


def connect(port):
    return socket.create_connection(("127.0.0.1", port), timeout=3)


def expect_closed(sock):
    try:
        assert sock.recv(1) == b"", "connection not rejected"
    except (ConnectionResetError, BrokenPipeError):
        pass


def frame(payload):
    return struct.pack("<4sHBB", b"DAP\0", len(payload), 1, 0) + bytes(payload)


def response(sock):
    magic, size, kind, reserved = struct.unpack("<4sHBB", exact(sock, 8))
    assert (magic, kind, reserved) == (b"DAP\0", 2, 0) and 0 < size <= 512
    return exact(sock, size)


def dap(sock, *payload):
    sock.sendall(frame(payload))
    return response(sock)


def test_protocols():
    with connect(2542) as xvc, connect(4442) as other:
        xvc.sendall(b"getin")
        assert dap(other, 0, 0xff) == b"\x00\x02\x00\x02"
        xvc.sendall(b"fo:settck:" + struct.pack("<I", 100))
        banner = b"xvcServer_v1.0:512\n"
        assert exact(xvc, len(banner)) == banner
        assert struct.unpack("<I", exact(xvc, 4))[0] >= 100
        with connect(9824) as busy:
            expect_closed(busy)
        # Keep A mid-frame while the other target connects and clocks JTAG.
        xvc.sendall(b"shift:" + struct.pack("<I", 9) + b"\xff")
        assert dap(other, 2, 2) == b"\x02\x02"
        assert dap(other, 0x14, 1, 0x89, 0xff, 1) == b"\x14\x00\x00\x00"
        assert dap(other, 0x14, 1, 0x89, 0xff) == b"\x14\xff"
        assert dap(other, 0x15, 2, 4, 5) == b"\x15\0"
        assert dap(other, 0x16, 1) == b"\x16\0" + bytes(4)
        assert dap(other, 0x16, 2) == b"\x16\xff"
        xvc.sendall(b"\x01\x5a\x01getinfo:")
        assert exact(xvc, 2 + len(banner)) == bytes(2) + banner
        xvc.sendall(b"shift:" + struct.pack("<I", 4096) + bytes(1024))
        assert exact(xvc, 512) == bytes(512)
        xvc.sendall(b"shift:" + struct.pack("<I", 0xffffffff))
        expect_closed(xvc)
        assert dap(other, 3) == b"\x03\0"
    print("PASS XVC and JTAG, split and coalesced reads, exclusive sessions, two targets")
    with connect(2542) as slow, connect(4442) as other:
        slow.sendall(b"settck:" + struct.pack("<I", 1_000_000))
        assert struct.unpack("<I", exact(slow, 4))[0] == 1_000_000
        slow.sendall(b"shift:" + struct.pack("<I", 768) + bytes(192))
        time.sleep(0.05)
        assert dap(other, 0, 0xfe) == b"\0\1\1"
        assert not select.select([slow], [], [], 0)[0], "one slow shift blocked target B"
        assert exact(slow, 96) == bytes(96)
    print("PASS second target services DAP during a 768 ms XVC shift")
    with connect(9824) as rbb:
        rbb.sendall(b"B01234567RrstuRbocefgOdzZQ")
        assert exact(rbb, 3) == b"000"
        expect_closed(rbb)
    print("PASS remote_bitbang JTAG, SWD direction, reset, sleep and quit")
    with connect(4441) as s:
        wire = frame([0, 0xf0]) + frame([0, 0xfe]) + frame([2, 1])
        for piece in (wire[:1], wire[1:7], wire[7:9], wire[9:]):
            s.sendall(piece)
        assert response(s) == bytes([0, 1, 3])
        assert response(s) == bytes([0, 1, 1])
        assert response(s) == bytes([2, 1])
        assert dap(s, 0x11, 0, 0, 0, 0) == b"\x11\xff"
        assert dap(s, 0x11, *struct.pack("<I", 100000)) == b"\x11\0"
        assert dap(s, 0x12, 8, 0xff) == b"\x12\0"
        assert dap(s, 0x13, 0) == b"\x13\0"
        assert dap(s, 0x1d, 2, 8, 0xe7, 0x89) == bytes([0x1d, 0, 0, 0])
        assert dap(s, 4, 0, 3, 0, 0, 0) == bytes([4, 0])
        # No external target is wired to the emulated pins. Never fake a DPIDR.
        assert dap(s, 5, 0, 1, 2) == bytes([5, 0, 7])
        assert dap(s, 5, 0, 2, 2) == bytes([5, 0, 8])
        assert dap(s, 6, 0, 255, 255, 2) == bytes([6, 0, 0, 8])
        assert dap(s, 6, 0, 1, 0, 0) == bytes([6, 0, 0, 8])
        assert dap(s, 0xfe) == b"\xff"
        assert dap(s, 0x0a) == bytes([10, 0, 1])
        assert dap(s, 3) == b"\x03\0"
        s.sendall(b"DAP\0\xff\xff\x01\x00")
        expect_closed(s)
    for value in (b"BAD\0\x02\0\1\0", b"DAP\0\0\0\1\0", b"DAP\0\x01\0\2\0"):
        with connect(4441) as s:
            s.sendall(value)
            expect_closed(s)
    with connect(4441) as s:
        assert dap(s, 2, 1) == b"\x02\x01"
        assert dap(s, 3) == b"\x03\0"
    print("PASS DAP TCP framing, SWD, no-target, invalid lengths, recovery")


def test_serial(path):
    with closing(os.fdopen(os.open(path, os.O_RDWR | os.O_NOCTTY), "r+b", buffering=0)) as uart:
        tty.setraw(uart.fileno())
        with connect(7000) as s, connect(2543) as xvc:
            data = bytes(range(256)) * 5 + b"\0\xff"
            s.sendall(data)
            rx = bytearray()
            while len(rx) < len(data):
                assert select.select([uart], [], [], 4)[0], f"PTY timeout at byte {len(rx)}"
                rx.extend(uart.read(len(data) - len(rx)))
            assert rx == data
            assert uart.write(data[::-1]) == len(data)
            xvc.sendall(b"getinfo:")
            assert exact(xvc, 19) == b"xvcServer_v1.0:512\n"
            assert exact(s, len(data)) == data[::-1]
    print("PASS TCP UART binary transfers across ring wrap, concurrent XVC")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("executable", type=Path)
    args = parser.parse_args()
    with tempfile.TemporaryFile() as log:
        proc = subprocess.Popen([str(args.executable.resolve()), "-rt", "-no-color"],
                                stdout=log, stderr=subprocess.STDOUT)
        try:
            deadline = time.monotonic() + 8
            while time.monotonic() < deadline and proc.poll() is None:
                text = os.pread(log.fileno(), 65536, 0).decode(errors="replace")
                if "127.0.0.1:7000" in text:
                    break
                time.sleep(0.05)
            else:
                raise RuntimeError("simulator did not start listening")
            match = re.search(r"uart_1 connected to pseudotty: (\S+)", text)
            assert match, "target PTY not found"
            test_protocols()
            test_serial(match.group(1))
        except Exception:
            print(os.pread(log.fileno(), 65536, 0).decode(errors="replace"))
            raise
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()


if __name__ == "__main__":
    main()
