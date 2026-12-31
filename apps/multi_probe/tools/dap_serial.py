#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Serve a probe's dedicated UART as a loopback OpenOCD CMSIS-DAP TCP endpoint."""
import argparse
import binascii
import logging
import secrets
import socket
import struct
import time

import serial

FLAG = 0x7E
ESC = 0x7D
MAX_DAP = 128
HEADER = struct.Struct("<4sHBB")


def frame(target, sequence, data):
    if not 0 < len(data) <= MAX_DAP:
        raise ValueError("invalid DAP request size")
    raw = bytes([target, sequence]) + data
    raw += struct.pack("<H", binascii.crc_hqx(raw, 0xFFFF))
    wire = bytearray([FLAG])
    for value in raw:
        if value in (FLAG, ESC):
            wire.extend((ESC, value ^ 0x20))
        else:
            wire.append(value)
    wire.append(FLAG)
    return wire


class Probe:
    def __init__(self, port, target, timeout=2.0):
        self.port = port
        self.target = target
        self.sequence = secrets.randbelow(256)
        self.timeout = timeout

    def exchange(self, data):
        """Send once. Even a lost response may correspond to a completed write."""
        self.sequence = (self.sequence + 1) & 255
        prefix = bytes([self.target, self.sequence])
        request = frame(*prefix, data)
        if self.port.write(request) != len(request):
            raise OSError("short UART write")
        deadline = time.monotonic() + self.timeout
        raw = bytearray()
        escaped, drop = False, True
        while time.monotonic() < deadline:
            for c in self.port.read(max(1, min(512, self.port.in_waiting))):
                if c == FLAG:
                    if (not drop and not escaped and len(raw) >= 5 and raw[:2] == prefix
                            and binascii.crc_hqx(raw[:-2], 0xFFFF) == int.from_bytes(raw[-2:], "little")):
                        return bytes(raw[2:-2])
                    raw.clear()
                    escaped = drop = False
                elif drop or len(raw) >= MAX_DAP + 4:
                    drop = True
                elif escaped:
                    raw.append(c ^ 0x20)
                    escaped = False
                elif c == ESC:
                    escaped = True
                else:
                    raw.append(c)
        raise TimeoutError(f"no valid UART response for sequence {self.sequence}, request not retried")


def receive(conn, n):
    buf = bytearray()
    while len(buf) < n:
        part = conn.recv(n - len(buf))
        if not part:
            raise EOFError
        buf.extend(part)
    return bytes(buf)


def forward(conn, probe):
    conn.settimeout(60)
    conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
    try:
        while True:
            magic, size, kind, reserved = HEADER.unpack(receive(conn, HEADER.size))
            if magic != b"DAP\0" or not 0 < size <= MAX_DAP or kind != 1 or reserved:
                raise ValueError("bad CMSIS-DAP TCP request header")
            reply = probe.exchange(receive(conn, size))
            conn.sendall(HEADER.pack(b"DAP\0", len(reply), 2, 0) + reply)
    except EOFError:
        pass
    finally:
        # TCP hangup, malformed packet or debug client crash. Release the pins.
        probe.exchange(b"\x03")


def serve(probe, port, once=False):
    # Query packet size before announcing the service, without claiming pins.
    if probe.exchange(b"\x00\xff") != struct.pack("<BBH", 0, 2, MAX_DAP):
        raise RuntimeError("unexpected DAP_Info response on host UART")
    with socket.create_server(("127.0.0.1", port), backlog=1) as server:
        print(f"Listening on 127.0.0.1:{server.getsockname()[1]} for target {probe.target}",
              flush=True)
        while True:
            conn, _ = server.accept()
            with conn:
                try:
                    forward(conn, probe)
                except serial.SerialException:
                    raise
                except (OSError, ValueError) as error:
                    logging.warning("Session ended: %s", error)
            if once:
                return


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("device", help="Dedicated UART, for example COM5 or /dev/ttyACM0")
    parser.add_argument("--baud", type=int, default=115200)
    parser.add_argument("--port", type=int, default=4441, help="TCP port on 127.0.0.1")
    parser.add_argument("--target", type=int, default=0, choices=range(16))
    parser.add_argument("--once", action="store_true", help="exit after one TCP session")
    args = parser.parse_args()
    with serial.Serial(args.device, args.baud, timeout=0.05, write_timeout=1) as uart:
        serve(Probe(uart, args.target), args.port, args.once)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass
