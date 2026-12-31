#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Exercise the real USB and SWIO paths on a simulated, single-port probe."""
import argparse
from pathlib import Path
import struct
import subprocess
from types import SimpleNamespace

from utility import ACK, FAILED, INVALID, PAGE_TIMEOUT, Console, Utility, connect, running
import probe_ctl
import probe_openocd as launch

CAP = 16 * 1024
FLASH = 0x08000000
CHIP = 0x00300500
SET = bytes.fromhex("82 01 01 01")
CLOCK = bytes.fromhex("82 0c 01 01")


class Link(Utility):
    def model(self, fault=0):
        return int.from_bytes(self.exchange(b"SWIO", bytes([fault])), "little")

    def select(self, chip=CHIP, *, protected=False, signature=None):
        payload = struct.pack("<IB", chip, protected)
        if signature is not None:
            payload += struct.pack("<IH", *signature)
        assert not self.exchange(b"RVCP", payload)
        assert self.rv_state() == 0

    def attach(self, chip=CHIP, speed=0xff):
        self.command(12, bytes([1, speed]), CLOCK)
        self.command(13, 2, bytes.fromhex("82 0d 05 09") + chip.to_bytes(4, "big"))
        self.command(13, 3)
        assert self.rv_state() == 1
        assert self.dmi(0x7f) == chip and self.dmi(0x11) & 0x300 == 0x300
        self.model()  # Also verifies the CLK pin is still an input.

    def region(self, start, size):
        self.command(1, struct.pack(">II", start, size), SET)

    def transfer(self, addr, data, op=4, *, error=0, burst=False):
        self.region(addr, len(data))
        self.send_loader(512)
        self.command(2, 7)
        if op != 7:
            self.command(2, op)
        packets = data + bytes([0xa6]) * (-len(data) % (1024 if burst else 64))
        for pos in range(0, len(packets), 64):
            self.pipe(2, packets[pos:pos+64])
            if (pos + 64) % 1024 == 0 or pos + 64 == len(packets):
                status = self.pipe(0x82)
                assert status == ACK[:3] + bytes([error or 4]), (addr, pos, status.hex())
        self.command(2, 8, FAILED if error else None)

    def memory(self):
        return b"".join(self.sample(pos, 512) for pos in range(0, CAP + 512, 512))

    def patch(self, address, data, *, ok=True):
        self.command(10, struct.pack(">IB", address, len(data)), bytes.fromhex("82 0a 01 01"))
        self.pipe(2, data)
        assert self.pipe(0x82) == ACK[:3] + bytes([2 if ok else 3])


def switch_wires(h):
    cdc = Console(h.sock)
    assert probe_ctl.wire_request(h) == probe_ctl.wire_request(cdc, cdc=True) == "swio"
    count = h.model()
    assert probe_ctl.wire_request(h, "rvswd") == "rvswd"
    assert probe_ctl.wire_request(cdc, cdc=True) == "rvswd"
    assert h.model() == count  # Selecting a wire must not acquire the GPIOs.
    h.select(0x30300514)
    Utility.attach(h)
    assert h.dmi(0x7f) == 0x30300514 and h.rv_state() == 1
    h.dmi(0x17, 0x220301)
    assert h.dmi(4) == 0x40901125
    assert h.exchange(b"CDC\0", b"wire swio\n") == b"ERR busy\r\n"
    h.write(b"\x03MP\x01\x01\x00\x44" + bytes(9))
    assert h.read(3)[4:9] == bytes([1, 1, 1, 0x44, 3])
    # One 4 KiB ACK window, 256-byte pages, no SWIO pulses. A hint for
    # another family must not change wire, erase geometry or the live ID.
    h.command(12, b"\x09\xff", CLOCK)
    h.patch(2 * FLASH + 8, bytes.fromhex("73 00 10 00"), ok=False)
    assert h.memory() == b"Z" * (CAP + 512)
    data = bytes(range(251)) * 9
    h.send_image(4, data)
    assert h.memory() == data.ljust(CAP + 512, b"Z") and h.rv_state() == 0
    assert h.model() == count
    h.select(0x20540510)
    h.command(13, b"\xee\x02", bytes.fromhex("82 0d 01 00"))
    h.command(13, 2, bytes.fromhex("82 0d 05 ce 20 54 05 10"))
    h.command(13, b"\xee\x03", bytes.fromhex("82 0d 01 00"))
    h.send_image(4, data[:270])
    assert h.memory() == data[:270].ljust(CAP + 512, b"Z") and h.rv_state() == 0
    h.select()
    h.command(13, 2, FAILED)  # A single-wire ID cannot start a two-wire session.
    assert h.model() == count and h.rv_state() == 0
    assert probe_ctl.wire_request(cdc, "swio", cdc=True) == "swio"
    assert probe_ctl.wire_request(h) == "swio"
    h.attach()
    assert h.exchange(b"CDC\0", b"wire rvswd\n") == b"ERR busy\r\n"
    h.transfer(FLASH + 64, data[:81])
    h.command(13, 0xff)
    assert h.memory() == (b"Z" * 64 + data[:81]).ljust(CAP + 512, b"Z") and h.rv_state() == 0
    print("PASS wire HID and CDC, busy, SWIO to RVSWD V303 and V205 to V003, 256/64-byte pages")


def exercise(h):
    h.info()
    h.select()
    count = h.model()
    h.command(13, 3, FAILED)
    h.command(12, b"\x09\0", INVALID)
    h.command(12, b"\x09\x04", INVALID)
    h.command(13, b"\xee\x03", INVALID)
    assert h.model() == count
    for fault in (1, 2, 3, 4):
        h.model(fault)
        h.command(13, 2, FAILED)
        h.model()
        assert h.rv_state() == 0 and h.power() == 0
    print("PASS SWIO no clocks during discovery, stuck low/high, missing reply, receive timeout, recovery")
    for i, chip in enumerate((CHIP, 0x00310510, 0x00320520, 0x003305f0)):
        h.select(chip)
        h.attach(chip, (1, 2, 3, 0xff)[i])
        h.command(17, 9, bytes.fromhex("00000010 12345678 90abcdef 77665544") + chip.to_bytes(4, "big"))
        h.command(13, 0x17, FAILED)
        h.command(6, 4, bytes.fromhex("82 06 01 00"))
        h.command(6, 2, INVALID)
        h.dmi(0x17, 0x220301)
        assert h.dmi(4) == 0x40000014
        h.dmi(0x17, 0x221010)  # x16 does not exist on RV32E
        assert h.dmi(0x16) & 0x700 == 0x200
        h.dmi(0x16, 0x700)
        for start, size in ((FLASH + CAP - 64, 65), (CAP, 1), (FLASH + 63, 1), (0, 0)):
            h.region(start, size)
            h.command(2, 4, FAILED)
        h.command(13, 0xff)
        assert h.rv_state() == 0
    print("PASS SWIO four V003 IDs, RV32EC, 16 KiB ESIG, speed hints, unaligned and out-of-range refusal")
    for chip in (0x00340500, 0x00310501, 0x30300514):
        h.select(chip)
        h.command(13, 2, FAILED)
        assert h.rv_state() == 0
    for protected, signature in ((True, None), (False, (CHIP, 32)), (False, (0x00310500, 16))):
        h.select(protected=protected, signature=signature)
        h.attach()
        h.command(2, 1, FAILED)
        h.region(FLASH, 64)
        h.command(2, 4, FAILED)
        h.command(13, 0xff)
        assert h.memory() == b"Z" * (CAP + 512)
    for new_id, prot, size in ((0x00310500, 0, 16), (CHIP, 1, 16), (CHIP, 0, 32)):
        h.select()
        h.attach()
        h.region(0, 64)
        h.command(2, 4)
        h.command(13, 3, FAILED)
        assert not h.exchange(b"RVCH", struct.pack("<IBH", new_id, prot, size))
        h.pipe(2, bytes(64))
        assert h.pipe(0x82) == ACK[:3] + bytes([3])
        h.command(2, 8, FAILED)
        h.command(13, 0xff)
        assert h.memory() == b"Z" * (CAP + 512) and not h.rv_state() & 6
    print("PASS SWIO protected, unknown ID, wrong ESIG and chip replacement before first data packet")
    data = bytes((j * 59 + 1) & 255 for j in range(2119))
    h.select()
    h.attach()
    h.command(12, bytes([6, 1]), CLOCK)  # a V30x hint cannot change the page geometry
    h.transfer(FLASH, data)
    expected = data.ljust(CAP + 512, b"Z")
    assert h.memory() == expected
    h.transfer(FLASH, data, 3)
    h.transfer(FLASH, data[:62] + b"\x81", 3, error=5)
    assert h.memory() == expected
    h.expect_memory(FLASH, data[:132])
    h.expect_memory(FLASH + 63, data[63:140])
    print("PASS SWIO ReadMemory big-endian words, aligned and unaligned, 64-byte boundary")
    h.patch(FLASH + 62, bytes.fromhex("73 00 10 00"))
    assert h.memory() == expected[:62] + bytes.fromhex("73 00 10 00") + expected[66:]
    h.patch(FLASH + 62, data[62:66])
    assert h.memory() == expected
    # The V003 branch of WCH OpenOCD can add the Flash base twice.
    doubled = 2 * FLASH
    trap = bytes.fromhex("73 00 10 00")
    for addr in (doubled - 2, doubled + 1, doubled + CAP - 2, doubled + CAP, 3 * FLASH):
        h.patch(addr, trap, ok=False)
    h.patch(doubled + 8, b"test", ok=False)
    h.region(doubled, 64)
    h.command(2, 4, FAILED)
    assert h.memory() == expected and h.rv_state() == 1
    for pos, instruction in ((62, trap), (CAP - 2, bytes.fromhex("02 90"))):
        end = pos + len(instruction)
        h.patch(doubled + pos, instruction)
        assert h.memory() == expected[:pos] + instruction + expected[end:]
        h.patch(doubled + pos, expected[pos:end])
        assert h.memory() == expected and h.rv_state() == 1
    print("PASS SWIO WCH double-base EBREAK, C.EBREAK, no bulk alias, boundary and instruction checks")
    h.transfer(CAP - 64, data[:19], 7, burst=True)
    assert h.memory() == expected[:CAP-64] + data[:19] + expected[CAP-45:]
    h.command(13, 0xff)
    assert h.rv_state() == 0
    print("PASS SWIO 2119-byte program, 1024-byte ACKs, partial page, read, compare, cross-page EBREAK and alias")
    h.select()
    h.attach()
    assert h.rv_state(True) == 1
    h.transfer(FLASH, data[:64], error=3)
    assert h.memory() == b"Z" * (CAP + 512) and h.rv_state() == 1
    h.command(2, 1)
    assert h.memory() == b"\xff" * CAP + b"Z" * 512
    h.transfer(FLASH, data[:256], 7, burst=True)
    h.command(13, 0xff)
    assert h.memory() == data[:256] + b"\xff" * (CAP-256) + b"Z" * 512 and h.rv_state() == 0
    print("PASS SWIO page failure, dual lock restoration, bounded erase, 1 KiB host padding and resume")
    print(f"PASS SWIO native USB completed {h.model() - count} DMI frames with CLK parked")
    switch_wires(h)
    h.select()
    assert h.exchange(b"CDC\0", b"usb multi\n") == b"OK next=multi\r\n"
    assert not h.exchange(b"ENUM", b"\0")


def inspect(exe, chip):
    configs = Path(__file__).resolve().parents[1] / "openocd"
    opts = SimpleNamespace(check=False, inspect=True, tcp_port=4441, serial=None, speed=400,
                           gdb_port=3333, dap_only=False, stock_linke=False, transport="jtag")
    cmd, _ = launch.make_command(exe, configs, launch.CH32, opts)
    args = [exe] + [arg.removeprefix(str(configs) + "/") for arg in cmd[5:]]
    result = subprocess.run(args, cwd=configs, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                            timeout=65, text=True)
    if result.returncode or "Error:" in result.stdout or any(s not in result.stdout for s in (
            f"WCH chip ID {chip:#010x}", f"CH32 memory ID {chip:#010x}", "PASS CH32 inspect and resume")):
        raise RuntimeError(f"incomplete RV inspect ({result.returncode})\n{result.stdout}")
    with connect(4441) as sock:
        assert Link(sock).rv_state() == 0
    if chip == CHIP:
        print("PASS upstream OpenOCD RV32E, SWIO DMI ID and ESIG 0x1ffff7c4, PC and resume")
    else:
        print("PASS upstream OpenOCD after wire rvswd, V303 DMI ID and ESIG 0x1ffff704, PC and resume")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("executable", type=Path)
    parser.add_argument("--openocd", default="openocd")
    parser.add_argument("--wires-only", action="store_true")
    args = parser.parse_args()
    if not __debug__:
        parser.error("Python assertions must be enabled")
    with running([str(args.executable.resolve()), "-no-color"], "Virtual USB host on", start_timeout=120) as log:
        assert "PASS native RV cold start" in log and "PASS console and HID" in log
        with connect(4441) as sock:
            sock.settimeout(PAGE_TIMEOUT)
            exercise(Link(sock))
        if not args.wires_only:
            inspect(args.openocd, CHIP)
            with connect(4441) as sock:
                h = Link(sock)
                assert probe_ctl.wire_request(h, "rvswd") == "rvswd"
                h.select(0x30300514)
            inspect(args.openocd, 0x30300514)
            with connect(4441) as sock:
                h = Link(sock)
                assert h.exchange(b"CDC\0", b"usb wch-native\n") == b"OK next=wch-native\r\n"
                assert not h.exchange(b"ENUM", b"\0")
                assert probe_ctl.wire_request(h) == "rvswd"
                assert probe_ctl.wire_request(h, "swio") == "swio"
                print("PASS RISC-V wire retained on USB identity change, explicitly restored SWIO")


if __name__ == "__main__":
    main()
