#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Run the built RV32 self-restore worker and the Python host together.

Only simulated MMIO, USB tokens and flash. No USB libraries, devices, drivers
or OpenOCD are opened. Supply a local stock file for the positive transfer.
"""
import argparse
import contextlib
import io
from pathlib import Path
import struct
import sys

from elftools.elf.elffile import ELFFile
from unicorn import (Uc, UC_ARCH_RISCV, UC_MODE_RISCV32, UC_HOOK_MEM_READ, UC_HOOK_MEM_WRITE,
                     UC_HOOK_INTR)
from unicorn.riscv_const import UC_RISCV_REG_PC, UC_RISCV_REG_RA

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import linke_restore as restore  # noqa: E402

FLASH, RAM, RCC = 0x08000000, 0x20000000, 0x40021000
FC, USB, PFIC = 0x40022000, 0x40023400, 0xe000e000
MARK, END, SENTINEL = 0x1d000, 0x1fc00, 0x52504d31
BUTTON = 0x40011008
UID = bytes.fromhex("123456781011121314151617")
STOP = RAM + 0x7ffc
PAGE = 256
ERASED = 0xe339e339


def symbols(path):
    with path.open("rb") as f:
        elf = ELFFile(f)
        assert elf["e_machine"] == "EM_RISCV" and elf.elfclass == 32
        return {e.name: e["st_value"] for e in elf.get_section_by_name(".symtab").iter_symbols()}


class PowerLoss(Exception):
    pass


class Board:
    serial = UID.hex()

    def __init__(self, folder, *, restart=None, cut=None, fault=None, blank=ERASED):
        main = folder / "zephyr/zephyr.elf"
        self.app = symbols(main)
        self.worker = symbols(folder / "linke-restore.elf")
        self.cut, self.fault = cut, fault
        self.pages, self.booted = [], False
        self.auto_button = False
        self.ready_reads = 0
        self.words, self.keys = [], []
        self.errors, self.status_flags = [], 0
        self.blank = blank
        self.ctrl, self.busy = 0x8080, 0
        self.timing = 0x03000000 if blank == ERASED else 0
        self.ram = (folder / "linke-restore.bin").read_bytes()
        self.cpu = u = Uc(UC_ARCH_RISCV, UC_MODE_RISCV32)
        raw = main.with_suffix(".bin").read_bytes()
        pos = self.app["linke_restore_blob"] - FLASH
        assert len(raw) <= END and raw[pos:pos + len(self.ram)] == self.ram
        self.initial = raw.ljust(END, b"\xff") + bytes(range(256)) * 4
        data = restart if restart is not None else self.initial
        for base in (FLASH, 0):
            u.mem_map(base, 128 * 1024)
            u.mem_write(base, data)
        u.mem_map(RAM, 32768)
        u.mem_write(RAM, b"\x5a" * 32768)
        u.mem_map(0x1ffff000, 4096)
        u.mem_map(0x40010000, 0x14000)
        u.mem_map(PFIC, 0x2000)
        for port in (0x40010800, 0x40010c00, 0x40011000):
            u.mem_write(port, b"\x44" * 8)
        self.put(BUTTON, 0x80)
        self.put(0x1ffff704, 0x30520518)
        self.put(0x1ffff7e0, 128)
        u.mem_write(0x1ffff7e8, UID)
        self.put(FC + 32, 0xffffffff)
        self.put(RCC, 0x83 if restart else 0x03030083)
        self.put(RCC + 4, 0 if restart else 0x0029040a)
        u.hook_add(UC_HOOK_MEM_READ, self.on_read, begin=RCC, end=FC + 0x1b)
        u.hook_add(UC_HOOK_MEM_WRITE, self.flash_reg, begin=FC, end=FC + 255)
        u.hook_add(UC_HOOK_MEM_WRITE, self.write_word, begin=FLASH, end=FLASH + 0x1ffff)
        u.hook_add(UC_HOOK_MEM_WRITE, self.reset, begin=PFIC, end=PFIC + 0xfff)
        assert self.app["__start"] == self.app["linke_restore_reset"] == FLASH + MARK + PAGE
        assert self.app["linke_restore_launch"] == FLASH + MARK + PAGE + 32
        assert self.worker["restore_main"] == RAM
        if restart is None:
            u.emu_start(0, self.app["__initialize"], count=24)
            assert self.pc == self.app["__initialize"]
        else:
            assert self.get(FLASH + MARK) == SENTINEL
        start = 0 if restart else self.app["linke_restore_launch"]
        u.emu_start(start, self.worker["restore_poll"], count=200000)
        assert self.pc == self.worker["restore_poll"], hex(self.pc)
        self.ep = self.get(USB + 28)
        assert self.ep == self.worker["ep"] and self.ep % 4 == 0
        assert RAM <= self.ep < RAM + 0x7000 and self.get(USB) == 0x231019
        assert self.get(USB + 16) == 0x10001 and self.get(RCC + 44) == 0xd2000000
        assert self.get(RCC + 4) & 0x3fffff == 0x29040a
        assert self.get(0x40010810) == 1 << 5 and self.get(0x40010c10) == 1 << 12
        self.enumerate()

    @property
    def pc(self):
        return self.cpu.reg_read(UC_RISCV_REG_PC)

    def get(self, a, n=4):
        return int.from_bytes(self.cpu.mem_read(a, n), "little")

    def put(self, a, v, n=4):
        self.cpu.mem_write(a, v.to_bytes(n, "little"))

    def flash(self):
        return bytes(self.cpu.mem_read(FLASH, 128 * 1024))

    def on_read(self, u, op, a, n, val, user):
        if a == RCC:
            val = self.get(a) & ~0x02020002
            self.put(a, val | ((val & 0x01010001) << 1))
        elif a == RCC + 4:
            self.put(a, (self.get(a) & ~12) | ((self.get(a) & 3) << 2))
        elif a == FC + 16:
            self.put(a, self.ctrl | self.timing)
        elif a == FC + 12:
            self.put(a, self.status_flags | self.busy)
            self.busy = 0

    def reset(self, u, op, a, n, v, user):
        assert a == PFIC + 0x48 and n == 4 and v == 0xbeef0080
        self.booted = True
        u.emu_stop()

    def write_word(self, u, op, a, n, v, user):
        assert RAM <= self.pc < RAM + len(self.ram) and self.ctrl == 0x10000 and n == 4
        assert a == FLASH + self.pages[-1] + len(self.words) * 4
        assert self.get(a) == self.blank and not self.busy
        self.busy = 2
        self.words.append(v)

    def flash_reg(self, u, op, a, n, v, user):
        assert RAM <= self.pc < RAM + len(self.ram) and n == 4
        if a in (FC + 4, FC + 36):
            self.keys.append((a, v))
            if len(self.keys) == 2:
                assert self.keys == [(a, 0x45670123), (a, 0xcdef89ab)]
                self.ctrl &= ~(0x80 if a == FC + 4 else 0x8000)
                self.keys.clear()
            return
        if a == FC + 12:
            assert v == 0x20
            self.status_flags &= ~v
            return
        if a == FC + 20:
            assert self.ctrl == 0x20000 and FLASH <= v < FLASH + END and v % PAGE == 0
            return
        assert (v & 0x03000000) == self.timing and not self.busy
        v &= ~self.timing
        assert a == FC + 16 and (v == 0x8080 or self.ctrl & 0x8080 == 0)
        assert v in (0, 0x8080, 0x20000, 0x20040, 0x10000, 0x210000), hex(v)
        if v == 0x20040:
            assert self.ctrl == 0x20000
            addr = self.get(FC + 20)
            p = addr - FLASH
            self.pages.append(p)
            if self.fault == ("erase", p):
                self.status_flags = 0x10
            else:
                self.cpu.mem_write(addr, self.blank.to_bytes(4, "little") * (PAGE // 4))
                if self.fault == ("mixed", p):
                    self.put(addr + PAGE - 4, self.blank ^ 0xffffffff)
                self.status_flags = 0x20
            self.busy = 1
            if p == self.cut:
                u.emu_stop()
        if v == 0x10000:
            self.busy = 3
        if v == 0x210000:
            assert self.ctrl == 0x10000 and len(self.words) == 64
            if self.fault == ("write", self.pages[-1]):
                addr = FLASH + self.pages[-1]
                self.put(addr, self.get(addr) ^ 1)
            self.words.clear()
            self.status_flags = 4 if self.fault == ("pgerr", self.pages[-1]) else 0x20
            self.busy = 1
        self.ctrl = v

    def pulse(self, flags, token=0, *, reboot=False):
        self.put(USB + 10, flags, 1)
        self.put(USB + 11, token, 1)
        self.cpu.reg_write(UC_RISCV_REG_RA, STOP)
        self.cpu.emu_start(self.worker["restore_poll"], STOP, count=100_000_000)
        if self.pages and self.pages[-1] == self.cut:
            raise PowerLoss
        assert self.pc == STOP or reboot and self.booted, hex(self.pc)
        assert self.get(USB + 10, 1) == flags

    def control(self, request, value=0, index=0, size=0, payload=None, *, stall=False):
        self.cpu.mem_write(self.ep, struct.pack("<HHHH", request, value, index, size))
        self.pulse(32)
        if stall:
            assert self.get(USB + 0xda, 2) == 0x303
            return
        if payload is not None:
            assert len(payload) == size and self.get(USB + 0xdb, 1) == 8
            self.cpu.mem_write(self.ep, payload)
            self.put(USB + 12, len(payload), 2)
            self.pulse(2, 0x40)
        assert self.get(USB + 0xda, 1) == 8
        length = self.get(USB + 0xd8, 2)
        assert length <= size
        data = bytes(self.cpu.mem_read(self.ep, length))
        if payload:
            assert not data
        self.pulse(2, 0x20, reboot=bool(payload and payload[1] == restore.REBOOT))
        if size and payload is None:
            assert self.get(USB + 0xdb, 1) == 8
            self.put(USB + 12, 0, 2)
            self.pulse(2, 0x40)
        return data

    def enumerate(self):
        self.pulse(1)
        assert self.control(0x0680, 256, size=8) == bytes.fromhex("1201000200000040")
        self.control(0x0500, 27)
        assert self.get(USB + 3, 1) == 27
        device = self.control(0x0680, 256, size=18)
        assert struct.unpack_from("<HH", device, 8) == restore.usb.LINKE_RESTORE
        cfg = self.control(0x0680, 512, size=255)
        assert len(cfg) == 34 and cfg[4] == 1 and cfg[14] == 3 and cfg[29] == 0x81
        assert self.control(0x0680, 768, size=255) == bytes.fromhex("04030904")
        serial = self.control(0x0680, 771, 0x409, 255)
        assert serial[2:].decode("utf-16-le") == self.serial
        self.control(0x0921, 0x305, 0, 64, stall=True)
        self.control(0x0900, 1)
        assert self.control(0x0880, size=1) == b"\1"
        assert self.control(0x0681, 0x2100, size=9) == cfg[18:27]
        report = self.control(0x0681, 0x2200, size=255)
        assert len(report) == cfg[25] and b"\x85\x05" in report and b"\x95\x3f" in report
        self.control(0x0921, 0x305, 0, 63, stall=True)
        self.control(0x0921, 0x304, 0, 64, stall=True)
        self.control(0x01a1, 0x305, 1, 64, stall=True)
        self.control(0x0a21, 0x0905)
        assert self.control(0x02a1, 5, size=1) == bytes([9])
        self.control(0x0302, 0, 0x81)
        assert self.control(0x0082, 0, 0x81, 2) == bytes([1, 0])
        self.control(0x0102, 0, 0x81)
        assert self.control(0x0082, 0, 0x81, 2) == bytes(2)
        assert self.control(0x0a81, size=1) == bytes(1)
        self.control(0x0b01)
        assert restore.status(self, self.serial).phase == restore.IDLE

    def read(self, report):
        assert report == 5
        data = self.control(0x01a1, 0x305, size=64)
        if self.auto_button and data[5] == restore.READY:
            # Released after preview, then a separate press to arm.
            self.ready_reads += 1
            self.put(BUTTON, 0x80 if self.ready_reads == 1 else 0)
        return data

    def write(self, packet):
        self.control(0x0921, 0x305, 0, 64, packet)
        if self.auto_button and packet[1] == restore.ARM:
            self.put(BUTTON, 0x80)


def warm_entry(folder):
    """Run a real management request and then the main USB worker to SRAM.

    Model scheduler and UDC calls, configuration completion and GPIO reads.
    The firmware must first disconnect, wait and disable interrupts.
    """
    from test_management_elf import Feature, Image, word
    from unicorn.riscv_const import UC_RISCV_REG_MSTATUS

    i = Image(folder / "zephyr/zephyr.elf")
    hid = Feature(i)
    hid.serial = UID.hex()
    hid.ids = restore.usb.MANAGED[0]
    i.cpu.mem_map(0x1ffff000, 4096)
    i.cpu.mem_map(0x40010000, 0x14000)
    i.cpu.mem_map(PFIC, 8192)
    i.cpu.mem_write(0x1ffff704, word(0x30520518))
    i.cpu.mem_write(0x1ffff7e8, UID)
    i.invoke("management_link_supported", 1)
    assert restore.check_running(hid) == (hid.serial, 0)
    assert restore.ctl.usb_request(hid, "maintenance")[:2] == (0, 3)
    i.invoke("management_switched", 3)
    assert restore.check_running(hid) == (hid.serial, 3)
    events = []
    ms = 0

    def tick(*args):
        nonlocal ms
        ms += 100
        assert ms <= 2600, (events, ms)
        i.cpu.mem_write(i.sym["online"], word(int(ms >= 300)))
        i.cpu.mem_write(BUTTON, word(0x80 if ms == 400 else 0))

    def detach(*args):
        events.append(("detach", ms))
        return 1 if len(events) == 1 else 0

    def suspend(ticks, *args):
        events.append(("wait", ticks))

    rate = i.sym["CONFIG_SYS_CLOCK_TICKS_PER_SEC"]
    i.replace("z_impl_k_sem_take", tick)
    i.replace("z_impl_k_msgq_get", lambda *_: 1)
    i.replace("z_impl_k_uptime_ticks", lambda *_: ms * rate // 1000)
    for name in ("start_request", "probe_sdi_enable", "ftdi_usb_reset", "linkdap_reset", "high_speed"):
        if name in i.sym:
            i.replace(name, lambda *_: 0)
    i.replace("usbd_disable", detach)
    i.replace("z_impl_k_sleep", suspend)
    i.cpu.reg_write(UC_RISCV_REG_MSTATUS, 8)
    i.cpu.emu_start(i.sym["probe_usb_run"], RAM, count=1_000_000)
    assert i.cpu.reg_read(UC_RISCV_REG_PC) == RAM
    assert not i.cpu.reg_read(UC_RISCV_REG_MSTATUS) & 8
    assert events == [("detach", 2000), ("detach", 2100), ("wait", (350 * rate + 999) // 1000)], events
    worker = (folder / "linke-restore.bin").read_bytes()
    assert i.cpu.mem_read(RAM, len(worker)) == worker
    assert not any(i.cpu.mem_read(RAM + len(worker), 32768 - len(worker)))
    print(f"PASS {folder.name} actual HID request, maintenance, S1, detach failure blocks jump, 350 ms wait and SRAM copy")


def stock_entry(data):
    """Run local IAP bytes until app entry. Model straps, not stock USB."""
    cpu = Uc(UC_ARCH_RISCV, UC_MODE_RISCV32)
    systick, pending = PFIC + 4096, []

    def get(addr):
        return int.from_bytes(cpu.mem_read(addr, 4), "little")

    def put(addr, value):
        cpu.mem_write(addr, struct.pack("<I", value & 0xffffffff))

    def ready(u, op, addr, size, value, ctx):
        if addr == RCC:
            put(addr, get(addr) | ((get(addr) & 0x01010001) << 1))
        elif addr == RCC + 4:
            put(addr, (get(addr) & ~12) | ((get(addr) & 3) << 2))
        elif addr == systick + 4:
            put(addr, 1)
        elif addr == systick + 8:
            put(addr, get(addr) + 10000)
        elif addr == 0x40012400:
            put(addr, 2)  # ADC ready, sample zero

    def trap(u, kind, ctx):
        # Unicorn lacks these QingKe CSRs. Only skip the two known writes.
        ins = get(u.reg_read(UC_RISCV_REG_PC) - 4)
        assert kind == 2 and ins & 0xfff07fff in (0xbc001073, 0x80401073), hex(ins)

    def interrupt(u, op, addr, size, value, ctx):
        if value & 0x4000:
            pending.append(14)
            u.emu_stop()

    for base in (0, FLASH):
        # Vendor startup also samples 0x08037f00. Return a fixed unused
        # value beyond the worker's 128 KiB. Only map this for the IAP.
        cpu.mem_map(base, 0x38000)
        cpu.mem_write(base, data.ljust(0x38000, b"\xff"))
    for base, size in ((RAM, 0x8000), (0x1fff0000, 0x10000), (0x40000000, 0x30000), (PFIC, 0x2000)):
        cpu.mem_map(base, size)
    for base in range(0x40010800, 0x40011800, 0x400):
        cpu.mem_write(base, b"\x44" * 8)
        put(base + 8, 0xffff)
    put(0x40010808, 0xbfff)  # PB13/PA14 low, S1 released
    put(RCC, 0x83)
    put(RCC + 36, 0x08000000)
    put(FC + 16, 0x8080)
    put(FC + 32, 0xffffffff)
    put(0x1ffff704, 0x30520518)
    put(0x1ffff7e0, 128)
    cpu.mem_write(0x1ffff7e8, UID)
    cpu.hook_add(UC_HOOK_MEM_READ, ready, begin=0x40010000, end=0x4002ffff)
    cpu.hook_add(UC_HOOK_MEM_READ, ready, begin=systick, end=systick + 0xfff)
    cpu.hook_add(UC_HOOK_MEM_WRITE, interrupt, begin=PFIC + 0x200, end=PFIC + 0x203)
    cpu.hook_add(UC_HOOK_INTR, trap)
    cpu.emu_start(0, 0x2000, count=3_600_000)
    assert pending == [14]
    handler = get(0x38 + 14 * 4)
    assert 0 < handler < 0x2000
    cpu.emu_start(handler, 0x2000, count=3_600_000)
    assert cpu.reg_read(UC_RISCV_REG_PC) == 0x2000


def exercise(folder, image, *, cut=None, fault=None, preview=False, blank=ERASED):
    board = Board(folder, cut=cut, fault=fault, blank=blank)
    board.auto_button = True
    board.put(BUTTON, 0)
    with contextlib.redirect_stdout(io.StringIO()):
        try:
            restore.transfer(board, board.serial, image, write=not preview, timeout=1)
        except PowerLoss:
            assert cut is not None and PAGE <= cut < MARK and board.pages[-1] == cut
            partial = board.flash()
            assert partial[:PAGE] == board.initial[:PAGE] and board.get(FLASH + MARK) == SENTINEL
            assert partial[MARK + PAGE:] == board.initial[MARK + PAGE:]
            board = Board(folder, restart=partial, blank=blank)
            board.auto_button = True
            board.put(BUTTON, 0)
            restore.transfer(board, board.serial, image, write=True, timeout=1)
        except RuntimeError:
            if fault is None:
                raise
            assert not board.booted and board.pages[-1] == fault[1]
            assert board.flash()[:PAGE] == board.initial[:PAGE]
            assert board.ctrl == 0x8080
            return
    if preview:
        assert not board.pages and board.flash() == board.initial and not board.booted
        return
    assert not fault and board.booted and board.ctrl == 0x8080
    data = board.flash()
    assert data[:len(image.data)] == image.data
    tail = (len(image.data) + PAGE - 1) & -PAGE
    assert data[len(image.data):tail] == b"\xff" * (tail - len(image.data))
    assert all(data[p:p + PAGE] in (b"\xff" * PAGE, blank.to_bytes(4, "little") * (PAGE // 4))
               for p in range(tail, END, PAGE))
    assert data[END:] == board.initial[END:]
    assert board.pages.count(0) == 1
    i = board.pages.index(0)
    assert all(p >= len(image.data) for p in board.pages[i + 1:])
    if cut is None:
        assert board.pages[0] == MARK
    stock_entry(data)
    print(f"PASS {folder.name} stock 2.{image.minor}, {len(image.data)} bytes, {blank:#x} erased {len(board.pages)} pages, "
          "readback identical, prefix last, marker cleared, final KiB unchanged, PFIC reset, IAP to 0x2000" +
          (f", cold restart after erase at {cut:#x}" if cut is not None else ""), flush=True)


def negative(folder, image):
    board = Board(folder)
    token = UID + bytes([image.minor]) + image.digest
    size = len(image.data)
    write, check = restore.WRITE_DATA, restore.CHECK_DATA
    begin = restore.message(restore.BEGIN, 0, token)
    arm = restore.message(restore.ARM, size, token)
    packet = restore.message(write, 0, image.data[:56])

    def stopped(code):
        raw = board.read(5)
        assert raw[5:7] == bytes([restore.STOPPED, code]), raw[5:8]
        assert not board.booted and board.ctrl == 0x8080
        assert not board.pages and board.flash() == board.initial

    def reject(data, code):
        board.write(data)
        stopped(code)

    for addr, bad in ((0x1ffff704, 0x30300514), (0x1ffff7e0, 224), (0x1ffff7e0, 64),
                      (FC + 28, 1), (FC + 28, 2), (FC + 32, 0xfffffffe)):
        good = board.get(addr)
        board.put(addr, bad)
        reject(begin, 2)
        board.put(addr, good)
    for value in (0, ERASED, 0xffffffff):
        board.put(0x1ffff7e8, value)
        board.put(0x1ffff7ec, value)
        reject(begin, 2)
    board.cpu.mem_write(0x1ffff7e8, UID)
    for index in (0, 12, len(token) - 1):
        bad = bytearray(token)
        bad[index] ^= 1
        reject(restore.message(restore.BEGIN, 0, bytes(bad)), 3)
    for index in (0, 1, 2, 3, 4, 63):
        data = bytearray(begin)
        data[index] ^= 128
        reject(bytes(data), 1)
    board.write(begin)
    reject(restore.message(check, 56, image.data[:56]), 1)
    board.write(begin)
    reject(restore.message(check, 0, image.data[:55]), 1)
    board.write(begin)
    reject(packet, 1)
    board.write(begin)
    reject(restore.message(restore.ARM, 0, token), 1)
    board.write(begin)
    board.enumerate()
    reject(restore.message(check, 0, image.data[:56]), 1)
    print("PASS device rejects invalid chip, capacity, UID, protection, header, selection, order, lengths and USB reset")

    def stream(op, end, corrupt=None):
        pos = 0
        while pos < end:
            n = min(56, PAGE - pos % PAGE, end - pos)
            part = bytearray(image.data[pos:pos + n])
            if pos == corrupt:
                part[0] ^= 1
            board.write(restore.message(op, pos, bytes(part)))
            pos += n

    board.write(begin)
    stream(check, size, PAGE * 3)
    stopped(5)
    board.put(BUTTON, 0)
    with contextlib.redirect_stdout(io.StringIO()):
        restore.transfer(board, board.serial, image, write=False)
    # Branch from the exact same verified SRAM state for each consent test.
    ready = bytes(board.cpu.mem_read(RAM, 32768))

    def authorize():
        board.cpu.mem_write(RAM, ready)
        board.put(BUTTON, 0x80)
        assert board.read(5)[5] == restore.READY
        board.put(BUTTON, 0)
        board.write(arm)
        assert board.read(5)[5] == restore.WRITING

    reject(arm, 4)  # Continuously held since entry
    board.cpu.mem_write(RAM, ready)
    board.put(BUTTON, 0x80)
    assert board.read(5)[5] == restore.READY
    reject(arm, 4)  # No new press
    authorize()
    reject(packet, 4)  # Release required after authorization
    authorize()
    board.put(BUTTON, 0x80)
    stream(write, PAGE * 2, PAGE)
    stopped(5)  # Changed after good preflight, before first body erase
    authorize()
    board.put(BUTTON, 0x80)
    board.enumerate()
    reject(packet, 1)  # A bus reset cancels the authorization
    print("PASS corrupt preview, stuck or released S1, missing release, changed page and stale ARM produce zero erases")
    authorize()
    board.put(BUTTON, 0x80)
    stream(write, size)
    assert restore.status(board, board.serial).phase == restore.VERIFIED
    board.put(FLASH + 4096, board.get(FLASH + 4096) ^ 1)
    board.write(restore.message(restore.FINISH, size, token))
    raw = board.read(5)
    assert raw[5:7] == bytes([restore.STOPPED, 5])
    assert 0 not in board.pages and board.flash()[:PAGE] == board.initial[:PAGE]
    assert board.ctrl == 0x8080 and not board.booted
    print("PASS corruption after verified body stops final reset page commit")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("build", type=Path)
    parser.add_argument("stock", type=Path, nargs="+")
    parser.add_argument("--faults", action="store_true")
    args = parser.parse_args()
    if not __debug__:
        parser.error("enable assertions")
    warm_entry(args.build)
    for path in args.stock:
        image = restore.read_image(path)
        exercise(args.build, image)
        if args.faults:
            exercise(args.build, image, blank=0xffffffff)
    if args.faults:
        negative(args.build, image)
        exercise(args.build, image, preview=True)
        print("PASS device preflight with zero flash writes", flush=True)
        for fault in (("write", 1024), ("erase", 768), ("mixed", 512), ("pgerr", PAGE)):
            exercise(args.build, image, fault=fault)
            print("PASS simulated flash failure", fault, "reset page untouched and controller locked", flush=True)
        exercise(args.build, image, cut=PAGE)
        exercise(args.build, image, cut=0x10400)


if __name__ == "__main__":
    main()
