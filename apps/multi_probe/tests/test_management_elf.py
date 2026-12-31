#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Run each released -full or -native binary's control callbacks on an emulated CPU.

The CDC FIFO and IRQ sources are fixtures. Host commands and HID reports use
probe_ctl directly. No hardware is opened or flashed. Run without python -O.
"""
import argparse
from pathlib import Path
import struct
import sys

from elftools.elf.elffile import ELFFile
from unicorn import (Uc, UC_ARCH_ARM, UC_ARCH_RISCV, UC_HOOK_CODE, UC_HOOK_MEM_READ,
                     UC_HOOK_MEM_WRITE, UC_MEM_READ, UC_MODE_MCLASS, UC_MODE_RISCV32, UC_MODE_THUMB)
from unicorn.arm_const import (UC_ARM_REG_R0, UC_ARM_REG_SP, UC_ARM_REG_LR, UC_ARM_REG_PC)
from unicorn.riscv_const import (UC_RISCV_REG_A0, UC_RISCV_REG_GP, UC_RISCV_REG_PC,
                                 UC_RISCV_REG_RA, UC_RISCV_REG_SP)

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import probe_ctl  # noqa: E402
import ftdi_check  # noqa: E402
import linke_restore  # noqa: E402


def word(value):
    return struct.pack("<I", value)


class Image:
    def __init__(self, path):
        raw = path.with_suffix(".bin").read_bytes()
        with path.open("rb") as stream:
            elf = ELFFile(stream)
            assert elf.elfclass == 32 and elf["e_machine"] in ("EM_ARM", "EM_RISCV")
            self.arm = elf["e_machine"] == "EM_ARM"
            self.sym = {s.name: s["st_value"] for s in elf.get_section_by_name(".symtab").iter_symbols()}
            assert self.sym["CONFIG_PROBE_MANAGEMENT"] == 1
            segments = [s for s in elf.iter_segments() if s["p_type"] == "PT_LOAD"]
            flash = min(s["p_paddr"] for s in segments if s["p_filesz"])
            # objcopy fills inter-section padding with 0xff, unlike ELF.
            for section in elf.iter_sections():
                if not section["sh_flags"] & 2 or not section["sh_size"] or section["sh_type"] == "SHT_NOBITS":
                    continue
                s = next(s for s in segments if s.section_in_segment(section))
                offset = s["p_paddr"] + section["sh_offset"] - s["p_offset"] - flash
                assert raw[offset:offset + section["sh_size"]] == section.data()
        if self.arm:
            self.cpu = Uc(UC_ARCH_ARM, UC_MODE_THUMB | UC_MODE_MCLASS)
            self.arg, self.pc, self.lr, sp = UC_ARM_REG_R0, UC_ARM_REG_PC, UC_ARM_REG_LR, UC_ARM_REG_SP
        else:
            self.cpu = Uc(UC_ARCH_RISCV, UC_MODE_RISCV32)
            self.cpu.reg_write(UC_RISCV_REG_GP, self.sym.get("__global_pointer$", 0))
            self.arg, self.pc, self.lr, sp = (UC_RISCV_REG_A0, UC_RISCV_REG_PC,
                                             UC_RISCV_REG_RA, UC_RISCV_REG_SP)
        ram = self.sym["CONFIG_SRAM_BASE_ADDRESS"]
        size = self.sym["CONFIG_SRAM_SIZE"] * 1024
        self.end = flash + ((len(raw) + 4095) & ~4095)
        self.cpu.mem_map(flash, self.end - flash + 4096)
        self.cpu.mem_write(flash, raw)
        self.cpu.mem_map(ram, size)
        self.sp = ram + size - 16
        # Use the configured main stack budget and a separate 128-byte
        # fixture area. Keep the entire callback inside the board's RAM.
        self.buf = self.sp - self.sym["CONFIG_MAIN_STACK_SIZE"] - 128
        assert max(s["p_vaddr"] + s["p_memsz"] for s in segments if s["p_vaddr"] >= ram) < self.buf
        self.cpu.mem_write(self.buf + 112, b"\xa5" * 16)
        self.cpu.reg_write(sp, self.sp)
        start, stop = self.sym["__data_region_start"], self.sym["__data_region_end"]
        src = self.sym["__data_region_load_start"] - flash
        self.cpu.mem_write(start, raw[src:src + stop - start])

    def read(self, address):
        return int.from_bytes(self.cpu.mem_read(address, 4), "little")

    def replace(self, name, callback):
        def handler(cpu, address, size, _):
            result = callback(*(cpu.reg_read(self.arg + i) for i in range(3)))
            cpu.reg_write(self.arg, result or 0)
            cpu.reg_write(self.pc, cpu.reg_read(self.lr))

        address = self.sym[name] & ~1
        self.cpu.hook_add(UC_HOOK_CODE, handler, begin=address, end=address)

    def invoke(self, name, *args):
        self.cpu.reg_write(self.lr, self.end | self.arm)
        for i, val in enumerate(args):
            if self.arm and i >= 4:
                self.cpu.mem_write(self.sp + 4 * (i - 4), word(val))
            else:
                self.cpu.reg_write(self.arg + i, val)
        self.cpu.emu_start(self.sym[name], self.end, count=250000)
        assert self.cpu.reg_read(self.pc) == self.end, name
        assert self.cpu.mem_read(self.buf + 112, 16) == b"\xa5" * 16, name
        return self.cpu.reg_read(self.arg)


class Feature:
    def __init__(self, image):
        self.image = image

    def read(self, report_id=1):
        i = self.image
        assert i.invoke("hid_get", 0, 3, report_id, 16, i.buf) == 16
        return bytes(i.cpu.mem_read(i.buf, 16))

    def write(self, report):
        i = self.image
        i.cpu.mem_write(i.buf, report)
        assert i.invoke("hid_set", 0, 3, report[0], len(report), i.buf) == 0


class Console:
    def __init__(self, image):
        self.image, self.device = image, None
        self.rx, self.tx = bytearray(), bytearray()
        self.reading, self.writing = False, False
        for op in ("irq_update", "irq_is_pending", "irq_rx_ready", "irq_tx_ready",
                   "irq_rx_disable", "irq_rx_enable", "irq_tx_disable", "irq_tx_enable",
                   "fifo_read", "fifo_fill"):
            image.replace("cdc_acm_" + op, lambda *args, op=op: self.irq(op, *args))
        image.invoke("management_reset")
        assert self.reading and not self.writing
        assert image.read(self.device + 8) == image.sym["cdc_acm_uart_api"]

    def irq(self, op, device, data, length):
        if self.device is None:
            self.device = device
        assert self.device == device
        if op == "irq_update":
            return 1
        if op == "irq_is_pending":
            return int(self.writing or (self.reading and bool(self.rx)))
        if op == "irq_rx_ready":
            return int(self.reading and bool(self.rx))
        if op == "irq_tx_ready":
            return int(self.writing)
        if op.startswith("irq_rx_"):
            self.reading = op.endswith("enable")
        elif op.startswith("irq_tx_"):
            self.writing = op.endswith("enable")
        elif op == "fifo_read":
            assert self.reading and self.rx and length == 1
            self.image.cpu.mem_write(data, bytes([self.rx.pop(0)]))
            return 1
        else:
            assert op == "fifo_fill" and self.writing and length
            sent = min(3, length)  # Force partial writes on every response.
            self.tx.extend(self.image.cpu.mem_read(data, sent))
            return sent

    def write(self, data):
        self.rx.extend(data)
        self.image.invoke("console_irq", self.device, 0)
        assert not self.rx and self.reading and not self.writing
        return len(data)

    def read_until(self, end, limit):
        n = self.tx.index(end) + len(end)
        assert n <= limit
        reply = bytes(self.tx[:n])
        del self.tx[:n]
        return reply


def check_target_uart(i, name, clk):
    """Exercise the real WCH driver. USB line-coding readback alone can mask rejection."""
    rates = (1200, 2400, 4800, 9600, 14400, 19200, 38400, 57600,
             115200, 230400, 460800, 921600)
    i.cpu.mem_map(0x40004000, 4096)
    # USART2 on the EVTs, USART3 on LinkE. USART1 and USB stay at HCLK.
    base = 0x40004800 if i.sym.get("CONFIG_SOC_CH32V305") else 0x40004400
    uart, = [v for k, v in i.sym.items() if k.startswith("__device_dts_ord_")
             and i.read(v + 8) == i.sym["usart_wch_driver_api"] and i.read(i.read(v + 4)) == base]
    assert i.read(i.read(uart + 4) + 4) == clk
    assert i.read(0x40021004) & 0x3ff0 == 0x0400  # Only PPRE1 is divided
    for clock_id, hz in ((64 + 17, 72000000), (64 + 18, 72000000),
                         (32 + 14, 144000000), (11, 144000000), (12, 144000000)):
        assert not i.invoke("clock_control_wch_rcc_get_rate", clk, clock_id, i.buf)
        assert i.read(i.buf) == hz
    # uart_config has a 32-bit baud rate and four 8-bit enums (8N1, no flow control).
    for baud in rates:
        config = word(baud) + bytes((0, 1, 3, 0))
        i.cpu.mem_write(i.buf, config)
        assert not i.invoke("usart_wch_configure", uart, i.buf), (name, baud)
        brr = i.read(base + 8)
        assert brr == (72000000 + baud // 2) // baud and 16 <= brr <= 65535
        assert abs(72000000 / brr - baud) / baud < 0.002
        assert i.read(base + 12) == 0x200c and i.read(base + 16) == 0
        assert not i.invoke("usart_wch_config_get", uart, i.buf + 16)
        assert i.cpu.mem_read(i.buf + 16, 8) == config
    for bad in (0, 600, 4500001):
        i.cpu.mem_write(i.buf, word(bad))
        assert i.invoke("usart_wch_configure", uart, i.buf) == 0xffffffea  # -EINVAL
        assert i.read(base + 8) == brr
        assert not i.invoke("usart_wch_config_get", uart, i.buf + 16)
        assert i.cpu.mem_read(i.buf + 16, 8) == config
    print(f"PASS {name} PCLK1 72 MHz, 12 VCP rates 1200..921600, BRR and invalid rate rejection")


def check_udc(i, name):
    """Exercise the WCH UDC operations selected by each board's real device tree."""
    rcc, pfic = 0x40021000, 0xe000e000
    hs = bool(i.sym.get("CONFIG_USBD_MAX_SPEED_HIGH"))
    prefix = "udc_wch_usbhs" if hs else "udc_wch_usbfs"
    cfg = i.sym[prefix + "_config_0"]
    base, clk = i.read(cfg), i.read(cfg + 4)
    assert base == (0x40023400 if hs else 0x50000000)
    assert i.read(clk + 4) == i.sym["clock_control_wch_rcc_0_config"]
    dev, = [addr for key, addr in i.sym.items() if key.startswith("__device_dts_ord_")
            and i.read(addr + 4) == cfg]
    for address in (rcc, pfic, base & ~4095):
        i.cpu.mem_map(address, 4096)
    # Supply ready bits and skip scheduler/delay calls. Keep RCC and PFIC writes.
    i.cpu.mem_write(rcc, word((1 << 17) | (1 << 25)))
    i.cpu.mem_write(rcc + 4, word(0x700))  # PPRE1 initially /16
    i.cpu.mem_write(rcc + 36, word(2))
    for fn in ("z_impl_k_thread_create", "z_impl_k_thread_name_set", "z_impl_k_busy_wait",
               "z_impl_k_uptime_ticks"):
        if fn in i.sym:
            i.replace(fn, lambda first, *_, fn=fn: first if fn == "z_impl_k_thread_create" else 0)
    assert i.invoke("clock_control_wch_rcc_init", clk) == 0
    i.cpu.mem_write(i.read(clk + 12), b"\x00\x01")
    check_target_uart(i, name, clk)
    assert i.invoke(prefix + "_init_0", dev) == 0
    assert i.invoke(prefix + "_enable", dev) == 0
    assert i.read(pfic + 0x108) == 1 << ((85 if hs else 83) - 64)
    assert i.read(rcc + 20) & (1 << (11 if hs else 12))
    # Debug, WCH data, two CDC functions and the HID interrupt endpoint.
    for ep in (1, 0x81, 2, 0x82, 0x83, 3, 0x84, 0x85, 4, 0x86, 0x87):
        intr = ep in (0x83, 0x85, 0x87)
        mps = 16 if intr else 512 if hs else 64
        assert i.invoke("udc_ep_enable_internal", dev, ep, 3 if intr else 2, mps, int(intr)) == 0
    if hs:
        assert i.read(base + 16) == 0x001f00ff
    else:
        assert i.read(rcc + 4) & 0xc00000 == 0x800000  # PLL / 3
        assert i.read(base) == 0x00078129
        assert i.read(base + 12) == 0x0444cccc
        dma = [i.read(base + 16 + 4 * ep) for ep in range(8)]
        assert dma == [dma[0] + ep * 128 for ep in range(8)]
        assert dma[0] % 4 == 0 and 0x20000000 <= dma[0] <= i.sym["__kernel_ram_end"] - 1024
    if hs:
        for identity in (0, 1, 2, 3, 4, 0):
            i.invoke("management_switched", identity)
            assert i.invoke("udc_wch_usbhs_force_fs", dev) == int(identity in (1, 2))
            assert i.invoke("udc_wch_usbhs_force_fs", 0) == 0
        print(f"PASS {name} USBHS forces FS on RV and LinkDAP, restores HS on multi")
    print(f"PASS {name} {'USBHS' if hs else 'USBFS'} RCC, IRQ, EP0 through EP7 IN and EP4 OUT")


def check_cable(i, name):
    """Ask the actual USB initializer for its serial and the read-only EEPROM."""
    location = i.sym["probe_id"]
    original = i.read(location)
    for uid in ("ABcd12345678", "aabbccdd", "3F821234ABCDEEFF00112233"):
        i.cpu.mem_write(i.buf, uid.encode() + b"\0")
        i.cpu.mem_write(location, word(i.buf))
        addr = i.invoke("ftdi_usb_init", 0)
        serial = probe_ctl.cable_id(uid)
        assert i.cpu.mem_read(addr, 7) == serial.encode() + b"\0"
        ftdi_check.validate(i.cpu.mem_read(i.sym["eeprom"], 128), serial)
    i.cpu.mem_write(location, word(original))
    print(f"PASS {name} USB serial and 93C46 EEPROM checked by vivado-check for three board IDs")


def check_mpsse(i, name):
    """Run every data combination on the compiled CH32 GPIO path, including both sample edges."""
    a, b = 0x40010800, 0x40010c00
    linke = i.sym.get("CONFIG_SOC_CH32V305")
    clk = 14 if linke else 5 if i.sym.get("CONFIG_SOC_CH32V307") else 1
    tms, tdi, tdo = (13, 15, 14) if linke else (0, 7, 6)
    port = b if linke else a
    i.cpu.mem_map(0x40010000, 4096)
    trace = []

    def access(cpu, kind, addr, size, value, userdata):
        assert size == 4
        trace.append((addr, None if kind == UC_MEM_READ else value))

    hook = i.cpu.hook_add(UC_HOOK_MEM_WRITE | UC_HOOK_MEM_READ, access, begin=a, end=b + 31)
    for mask in range(16):
        d, m, sample, edge = (mask >> bit & 1 for bit in range(4))
        i.cpu.mem_write(port + 8, word(sample << tdo))
        trace.clear()
        assert i.invoke("wch_mpsse_cycle", d << 1 | m << 3, edge, 100) == sample
        tms_val = 1 << (tms if m else 16 + tms)
        tdi_val = 1 << (tdi if d else 16 + tdi)
        data = ([(a + 16, tms_val), (b + 16, tdi_val)] if linke else
                [(a + 16, tms_val | tdi_val)])
        lo, hi, read = (a + 16, 1 << (16 + clk)), (a + 16, 1 << clk), (port + 8, None)
        assert trace == [lo, *data, *([hi, read] if edge else [read, hi]), lo], trace
    i.cpu.hook_del(hook)
    print(f"PASS {name} MPSSE GPIO addresses and masks, TCK order, all TMS/TDI/TDO and edge cases")


def check_restore(i, feature, name):
    # Control ID 4 is read-only, including on boards which support it.
    i.cpu.mem_write(i.buf, b"\x04MP\x01\x01\x01\x01".ljust(16, b"\0"))
    assert i.invoke("hid_set", 0, 3, 4, 16, i.buf) & 0x80000000
    assert i.invoke("hid_get", 0, 3, 4, 15, i.buf) & 0x80000000
    assert i.invoke("hid_get", 0, 1, 4, 16, i.buf) & 0x80000000
    if not i.sym.get("CONFIG_PROBE_LINKE_RESTORE"):
        assert i.invoke("hid_get", 0, 3, 4, 16, i.buf) & 0x80000000
        return
    assert i.sym.get("CONFIG_BOARD_WCH_LINKE") and i.sym["ivt"] == 0x08000000
    i.cpu.mem_map(0x1ffff000, 4096)
    i.cpu.mem_map(0x40022000, 4096)
    i.cpu.mem_write(0x1ffff704, word(0x30520518))
    feature.serial = "123456781011121314151617"
    feature.ids = linke_restore.usb.MANAGED[0]
    for bits in (1, 2, 3, 0):
        i.cpu.mem_write(0x4002201c, word(bits))
        assert feature.read(4) == b"\x04MP\1RST\1" + word(0x30520518) + word(bits)
        if bits:
            try:
                linke_restore.check_running(feature)
            except ValueError as err:
                assert "protection" in str(err)
            else:
                raise AssertionError("protection ignored")
    assert linke_restore.check_running(feature) == (feature.serial, 0)
    print(f"PASS {name} self-restore Feature 4, live DEVID/OBR, protection and SET rejection")


def check(path, *, two_wire=False):
    image = Image(path)
    name = path.parent.parent.name
    two_wire = two_wire or image.sym["CONFIG_PROBE_PID"] == 0x207
    if not image.arm:
        check_udc(image, name)
    if two_wire:
        assert "wch_mpsse_cycle" not in image.sym
    elif image.sym.get("CONFIG_PROBE_FTDI_WCH_GPIO"):
        check_mpsse(image, name)
    hid, cdc = Feature(image), Console(image)
    if image.sym.get("CONFIG_PROBE_LINK_IDENTITIES"):
        image.invoke("management_link_supported", 1)
    if image.sym.get("CONFIG_PROBE_FTDI"):
        check_cable(image, name)
        image.invoke("management_vivado_supported", 1)
    check_restore(image, hid, name)
    count = 4 if two_wire else 5
    result = probe_ctl.selftest(hid, cdc)
    assert result == f"PASS HID and CDC cross-read {count} modes and restored openocd"
    assert image.invoke("management_begin") == 0
    for active in (0, 1):
        if active:
            image.invoke("management_end", active)
        for fn, dev in ((probe_ctl.control, hid), (probe_ctl.console_exchange, cdc)):
            try:
                fn(dev, "wch")
            except RuntimeError as exc:
                assert "busy" in str(exc)
            else:
                raise AssertionError("mode changed while busy")
        assert hid.read()[4:6] == bytes([0, active])
    image.invoke("management_end", 0)
    cdc.write(b"mode w")
    image.invoke("management_reset")
    cdc.write(b"ch\nstatus\r\n")
    assert cdc.read_until(b"\n", 96).startswith(b"ERR command")
    assert cdc.read_until(b"\n", 96).decode().strip() == probe_ctl.control(hid, None)
    assert not cdc.tx
    print(f"{result} on {name}, IRQ short writes, processing/active busy and reset")
    mask = 15 if image.sym.get("CONFIG_PROBE_LINK_IDENTITIES") else 9
    if image.sym.get("CONFIG_PROBE_FTDI") and not two_wire:
        mask |= 16
    assert probe_ctl.usb_request(hid) == probe_ctl.usb_request(cdc, cdc=True) == (0, 0, mask)
    if two_wire:
        assert probe_ctl.control(hid, None) == "OK mode=openocd active=idle caps=1b"
        if "management_switch" in image.sym:
            assert image.invoke("management_switch", 4) == 0
            assert image.invoke("management_requested") == 0
    current = 0
    for new in (i for i in (1, 2, 4, 3, 0) if mask & (1 << i)):
        dest = probe_ctl.IDENTITIES[new]
        assert probe_ctl.usb_request(hid if new & 1 else cdc, dest, cdc=not new & 1) == (current, new, mask)
        assert probe_ctl.usb_request(hid) == probe_ctl.usb_request(cdc, cdc=True) == (current, new, mask)
        assert image.invoke("management_begin") == 5  # Pending switches reject bulk traffic.
        image.invoke("management_switched", new)
        assert probe_ctl.usb_request(hid) == probe_ctl.usb_request(cdc, cdc=True) == (new, new, mask)
        assert probe_ctl.control(hid, None) == probe_ctl.console_exchange(cdc, None)
        if new == 3:
            assert image.invoke("management_begin") == 5
        if new == 4:
            assert probe_ctl.control(hid, None) == "OK mode=jtag active=idle caps=04"
        current = new
    print(f"PASS HID ID 2 and CDC USB changes on {name}, caps={mask:02x} and restored multi")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--two-wire", action="store_true", help="custom overlay without TDI and TDO")
    parser.add_argument("elf", type=Path, nargs="+")
    if not __debug__:
        parser.error("Python assertions must be enabled")
    args = parser.parse_args()
    for path in args.elf:
        check(path, two_wire=args.two_wire)
