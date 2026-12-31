#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Query CMSIS-DAP probe information without connecting or driving the target."""
import argparse
import socket
import struct
import sys

from probe_usb import WCH_DAP, bulk_pair, devices


class TcpProbe:
    def __init__(self, address, port):
        self.socket = socket.create_connection((address, port), timeout=4)

    def read(self, n):
        buf = bytearray()
        while len(buf) < n:
            chunk = self.socket.recv(n - len(buf))
            if not chunk:
                raise EOFError("short CMSIS-DAP TCP response")
            buf.extend(chunk)
        return buf

    def request(self, data):
        self.socket.sendall(struct.pack("<4sHBB", b"DAP\0", len(data), 1, 0) + data)
        magic, size, kind, reserved = struct.unpack("<4sHBB", self.read(8))
        if (magic, kind, reserved) != (b"DAP\0", 2, 0) or not 0 < size <= 1024:
            raise ValueError("invalid CMSIS-DAP TCP response")
        return self.read(size)

    def close(self):
        self.socket.close()


class UsbProbe:
    def __init__(self, vid, pid, serial):
        found = devices(vid, pid)
        if serial:
            found = [d for d in found if (d.serial_number or "").casefold() == serial.casefold()]
        if len(found) != 1:
            raise ValueError(f"expected one CMSIS-DAP probe, found {len(found)}")
        import usb.util
        dev = found[0]
        try:
            iface = dev.get_active_configuration()[(0, 0)]
            self.tx, self.rx = bulk_pair(iface, linkdap=(vid, pid) == WCH_DAP, vendor=False)
        except BaseException:
            usb.util.dispose_resources(dev)
            raise
        self.release = lambda: usb.util.dispose_resources(dev)

    def request(self, data):
        if self.tx.write(data, timeout=2000) != len(data):
            raise OSError("short USB transfer")
        return bytes(self.rx.read(self.rx.wMaxPacketSize, timeout=2000))

    def close(self):
        self.release()


def query(probe, *, expected_link_serial=None):
    def info(field):
        reply = probe.request(bytes([0, field]))
        if len(reply) < 2 or reply[0] or len(reply) < 2 + reply[1]:
            raise ValueError(f"bad DAP_Info response for 0x{field:02x}")
        return reply[2:2 + reply[1]]

    for field, label in [(1, "Vendor"), (2, "Product"), (3, "Serial"), (4, "Protocol")]:
        value = info(field).rstrip(b"\0").decode("ascii")
        if expected_link_serial is None or field != 3:
            print(f"{label} {value}")
        elif value.casefold() != expected_link_serial[:61].casefold():
            # A 64-byte DAP_Info packet has a two-byte header and a final NUL.
            raise ValueError("DAP serial does not match the management interface")
        if field == 2 and value != "Multi-Probe CMSIS-DAP":
            raise ValueError("unexpected device")
    flags = int.from_bytes(info(0xf0), "little")
    size = int.from_bytes(info(0xff), "little")
    if expected_link_serial is not None and (not flags & 1 or size != 64):
        raise ValueError("LinkDAP requires SWD and 64-byte packets for CH32F")
    if not flags & 3 or not 64 <= size <= 1024 or info(0xfe) != b"\x01":
        raise ValueError("unexpected Multi-Probe capabilities")
    print(f"PASS SWD={bool(flags & 1)}, JTAG={bool(flags & 2)}, packet={size}, queue=1")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=4441)
    parser.add_argument("--usb", action="store_true", help="use PyUSB instead of TCP")
    profile = parser.add_mutually_exclusive_group()
    profile.add_argument("--full", action="store_true", help="query a full image over USB (2fe3:0206 or 0207)")
    profile.add_argument("--linkdap", action="store_true", help="query Multi-Probe LinkDAP on 01/81 (1a86:8012)")
    parser.add_argument("--vid", type=lambda v: int(v, 0), default=0x2fe3)
    parser.add_argument("--pid", type=lambda v: int(v, 0), default=0x0204)
    parser.add_argument("--serial")
    args = parser.parse_args()
    if args.full:
        args.usb, args.vid, args.pid = True, 0x2fe3, None
    elif args.linkdap:
        args.usb = True
        args.vid, args.pid = WCH_DAP
    probe = (UsbProbe(args.vid, args.pid, args.serial) if args.usb else
             TcpProbe(args.host, args.port))
    try:
        query(probe)
    finally:
        probe.close()


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, RuntimeError, EOFError) as error:
        sys.exit(str(error))
