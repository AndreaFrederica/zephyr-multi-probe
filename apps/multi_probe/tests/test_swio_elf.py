#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Exercise the CH32V30x SWIO MMIO code compiled into two probe ELFs.

The timer advances on reads and the target extends read pulses for zero bits.
This validates accesses and counter rollover. Unicorn has no silicon timing model.
"""
import argparse
from pathlib import Path

from unicorn import UC_HOOK_MEM_READ, UC_HOOK_MEM_WRITE
from test_management_elf import Console, Feature, Image, probe_ctl, word

PA = 0x40010800
PC = 0x40011000
CNT = 0xe000f008
PERIOD = 144000


class Wire:
    def __init__(self, image, pin):
        self.hw = image
        self.mask = 1 << pin
        self.mode = PA + (4 if pin >= 8 else 0)
        self.shift = pin % 8 * 4
        self.idle = 0x44444444
        self.base = self.idle & ~(15 << self.shift)
        self.tick = PERIOD - 43
        self.rollovers = 0
        self.low = None
        self.sent, self.seen, self.sleeps = [], [], []
        self.reply = {124: 0x10403, 127: 0x00300500, 4: 0x80000001}
        self.active = self.held = self.timeout = False
        self.extension = 0
        self.pulses = 0
        cpu = image.cpu
        cpu.mem_map(PA & ~0xfff, 8192)
        cpu.mem_map(CNT & ~0xfff, 4096)
        for address in (PA, PA + 4, PC, PC + 4):
            cpu.mem_write(address, word(self.idle))
        cpu.hook_add(UC_HOOK_MEM_WRITE, self.gpio, begin=PA, end=PA + 0x1f)
        cpu.hook_add(UC_HOOK_MEM_READ, self.level, begin=PA + 8, end=PA + 11)
        cpu.hook_add(UC_HOOK_MEM_READ, self.timer, begin=CNT, end=CNT + 3)
        image.replace("z_impl_k_sleep", self.sleep)

    def sleep(self, ticks, *_):
        self.sleeps.append(ticks)
        self.tick += ticks * PERIOD

    def timer(self, cpu, access, addr, size, value, _):
        assert addr == CNT and size == 4
        self.tick += 5
        self.rollovers += (self.tick % PERIOD) < 5
        cpu.mem_write(CNT, word(self.tick % PERIOD))

    def level(self, cpu, access, addr, size, value, _):
        assert addr == PA + 8 and size == 4
        zero = self.held or self.low is not None or self.tick < self.extension
        cpu.mem_write(addr, word(0 if zero else self.mask))

    def gpio(self, cpu, access, addr, size, value, _):
        assert size == 4
        if addr == self.mode:
            assert value & ~(15 << self.shift) == self.base, hex(value)
            config = (value >> self.shift) & 15
            assert config == (4 if self.active else 7), config
            if self.active:
                assert self.low is None
                if self.pulses:
                    if not self.timeout:
                        assert self.pulses == 41
                        h = self.seen[0]
                        assert h & 256
                        self.sent.append((h >> 1 & 127, self.seen[1] if h & 1 else None))
            else:
                self.seen = [0, 0]
                self.pulses = 0
            self.active = not self.active
            return
        assert addr == PA + 16 and value in (self.mask, self.mask << 16), (hex(addr), hex(value))
        if value == self.mask << 16:
            assert self.active and self.low is None
            self.low = self.tick
        elif self.low is not None:
            elapsed = self.tick - self.low
            if elapsed > PERIOD:
                assert self.pulses == 0 and len(self.sleeps) >= 2
                self.low = None
                return
            bit = elapsed < 72
            assert (18 < elapsed < 72) if bit else (108 < elapsed < 1152), elapsed
            if self.pulses < 9:
                self.seen[0] = self.seen[0] * 2 + bit
            elif self.seen[0] & 1:
                self.seen[1] = self.seen[1] * 2 + bit
            else:
                assert bit
                data = self.reply[self.seen[0] >> 1 & 127]
                if self.timeout or not (data & (1 << (40 - self.pulses))):
                    self.extension = self.low + (1700 if self.timeout else 140)
            self.pulses += 1
            self.low = None


def management(path):
    image = Image(path)
    image.invoke("management_link_supported", 1)
    hid, console = Feature(image), Console(image)
    assert probe_ctl.wire_request(hid) == probe_ctl.wire_request(console, cdc=True) == "swio"
    assert probe_ctl.wire_request(console, "rvswd", cdc=True) == probe_ctl.wire_request(hid) == "rvswd"
    original = hid.read()
    # Reserved bytes must stall, and invalid choices must leave the bus alone.
    bad = b"\x03MP\x01\x01\x00\x2a" + bytes(8) + b"\x01"
    image.cpu.mem_write(image.buf, bad)
    assert image.invoke("hid_set", 0, 3, 3, 16, image.buf) != 0
    hid.write(b"\x03MP\x01\x01\x02\x2b" + bytes(9))
    assert hid.read(3)[4:9] == bytes([1, 0, 2, 43, 3]) and hid.read() == original
    assert image.invoke("management_begin") == 0
    for state in ("processing", "active", "pending USB"):
        if state == "active":
            image.invoke("management_end", 4)
        elif state == "pending USB":
            image.invoke("management_end", 0)
            assert probe_ctl.usb_request(hid, "wch-native") == (0, 1, 15)
        hid.write(b"\x03MP\x01\x01\x00\x2c" + bytes(9))
        assert hid.read(3)[4:9] == bytes([1, 1, 1, 44, 3]), state
        console.write(b"wire swio\r\n")
        assert console.read_until(b"\n", 96) == b"ERR busy\r\n", state
    image.invoke("management_switched", 1)
    assert probe_ctl.wire_request(hid) == "rvswd"
    assert probe_ctl.wire_request(hid, "swio") == probe_ctl.wire_request(console, cdc=True) == "swio"
    assert probe_ctl.usb_request(hid) == (1, 1, 15) and hid.read()[4] == 4
    print(f"PASS wire ELF {path.parent.parent.name} HID ID 3, CDC, busy, invalid, identity and route independence")


def exercise(path, pin):
    management(path)
    i = Image(path)
    assert not i.arm and i.sym["CONFIG_PROBE_WCH_SWIO"] == 1
    assert i.sym["CONFIG_SYS_CLOCK_HW_CYCLES_PER_SEC"] == 144000000
    assert i.sym["CONFIG_SYS_CLOCK_TICKS_PER_SEC"] == 1000
    line = Wire(i, pin)
    p = i.sym["probe_ports"]
    assert i.invoke("port_acquire", p, 1, 3) == 0
    i.invoke("rvswd_bus_init", p)
    i.invoke("rvswd_bus_wake", p)
    assert line.sleeps in ([5, 20], [6, 21]), line.sleeps
    assert line.sent == [(126, 0x5aa50400), (125, 0x5aa50400), (124, None)], line.sent
    for period, data in ((2000, 0xaabb33cc), (4000, 0), (10000, 0xffffffff)):
        i.invoke("port_period", p, period)
        line.tick = (line.tick // PERIOD + 1) * PERIOD - 43
        assert not i.invoke("rvswd_bus_write", p, 4, data)
        assert line.sent[-1] == (4, data)
        for addr in (127, 4):
            assert not i.invoke("rvswd_bus_read", p, addr, i.buf)
            assert i.read(i.buf) == line.reply[addr] and line.sent[-1] == (addr, None)
        assert not line.active and i.read(PA) == i.read(PA + 4) == line.idle
    assert line.rollovers >= 3
    line.timeout = True
    assert i.invoke("rvswd_bus_read", p, 4, i.buf) == 2 and i.read(i.buf) == 0
    line.timeout = False
    line.held = True
    assert i.invoke("rvswd_bus_write", p, 4, 0x5811) == 2
    line.held = False
    assert not line.active and i.read(PA) == i.read(PA + 4) == line.idle
    assert len(line.sent) == 12 and i.invoke("rvswd_bus_read", p, 128, i.buf) == 2
    print(f"PASS SWIO ELF PA{pin}, CLK parked, 12 frames, 3 rates, timer rollover, high impedance after faults")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--linke", type=Path, required=True)
    parser.add_argument("--v303", type=Path, required=True)
    args = parser.parse_args()
    if not __debug__:
        parser.error("Python assertions must be enabled")
    exercise(args.linke, 13)
    exercise(args.v303, 0)
