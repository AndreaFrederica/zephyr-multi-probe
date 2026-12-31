#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Run the actual RISC-V LinkE init hooks with CPU emulation and RAM-backed MMIO.

Exercise RCC, USART3, USBHS and both protocol variants. Power rails, the
crystal, PFIC interrupt delivery and the USB bus are not emulated.
"""
import argparse
from pathlib import Path
import struct

from elftools.elf.elffile import ELFFile
from unicorn import Uc, UC_ARCH_RISCV, UC_MODE_RISCV32, UC_HOOK_CODE, UC_HOOK_MEM_READ, UC_HOOK_MEM_WRITE
from unicorn.riscv_const import (UC_RISCV_REG_PC, UC_RISCV_REG_RA, UC_RISCV_REG_SP,
                                 UC_RISCV_REG_A0, UC_RISCV_REG_GP, UC_RISCV_REG_A1,
                                 UC_RISCV_REG_A2, UC_RISCV_REG_A3, UC_RISCV_REG_A4,
                                 UC_RISCV_REG_A5, UC_RISCV_REG_A6)

FLASH, SRAM = 0x08000000, 0x20000000
RCC, AFIO = 0x40021000, 0x40010000
USBHS, PFIC = 0x40023400, 0xe000e000
PA, PB, PC = 0x40010800, 0x40010C00, 0x40011000
END = FLASH + 0x1fff0
RESET_MODE = 0x44444444


def word(value):
    return struct.pack("<I", value)


def run_clocks_and_usb(cpu, symbols, read, writes):
    # Use the actual device objects, initialized data and driver API pointers
    # from this build. Stub scheduling, uptime and the 10 us delay.
    cpu.mem_map(USBHS & ~4095, 4096)
    cpu.mem_map(PFIC, 4096)
    cpu.mem_map(0x40004000, 4096)
    cpu.mem_map(0x1ffff000, 4096)
    start = symbols["__data_region_start"]
    raw = cpu.mem_read(symbols["__data_region_load_start"], symbols["__data_region_end"] - start)
    cpu.mem_write(start, bytes(raw))
    cfg = symbols["udc_wch_usbhs_config_0"]
    assert read(cfg) == USBHS
    devices = [v for k, v in symbols.items() if k.startswith("__device_dts_ord_")]
    device, = [v for v in devices if read(v + 4) == cfg]
    clk = read(cfg + 4)
    assert read(clk + 4) == symbols["clock_control_wch_rcc_0_config"]
    assert symbols["CONFIG_SYS_CLOCK_HW_CYCLES_PER_SEC"] == 144000000
    # A crystal/PLL lock is an input to the test, not a result.
    cpu.mem_write(RCC, word(read(RCC) | (1 << 25)))
    cpu.mem_write(RCC + 36, word(2))  # LSI ready
    cpu.mem_write(RCC + 44, word(0x6b123456))  # old PLL fields, other bits to preserve
    waits = []
    ticks = 0

    def stub(uc, address, size, user):
        if user == "z_impl_k_busy_wait":
            waits.append(uc.reg_read(UC_RISCV_REG_A0))
        if user != "z_impl_k_thread_create":
            uc.reg_write(UC_RISCV_REG_A0, 0)
        if user == "z_impl_k_uptime_ticks":
            uc.reg_write(UC_RISCV_REG_A0, ticks & 0xffffffff)
            uc.reg_write(UC_RISCV_REG_A1, ticks >> 32)
        uc.reg_write(UC_RISCV_REG_PC, uc.reg_read(UC_RISCV_REG_RA))

    for name in ("z_impl_k_thread_create", "z_impl_k_thread_name_set", "z_impl_k_busy_wait",
                 "z_impl_k_uptime_ticks"):
        if name in symbols:
            cpu.hook_add(UC_HOOK_CODE, stub, name, symbols[name], symbols[name])

    def invoke(name, *args, expect=0):
        cpu.reg_write(UC_RISCV_REG_RA, END)
        regs = (UC_RISCV_REG_A0, UC_RISCV_REG_A1, UC_RISCV_REG_A2, UC_RISCV_REG_A3, UC_RISCV_REG_A4,
                UC_RISCV_REG_A5, UC_RISCV_REG_A6)
        assert len(args) <= len(regs)
        for reg, value in zip(regs, args):
            cpu.reg_write(reg, value)
        cpu.emu_start(symbols[name], END, count=100000)
        assert cpu.reg_read(UC_RISCV_REG_PC) == END, name
        if expect is not None:
            assert cpu.reg_read(UC_RISCV_REG_A0) == expect, (name, cpu.reg_read(UC_RISCV_REG_A0))

    if symbols.get("CONFIG_PROBE_LINKE_RESTORE"):
        def button(ms, down, parked=True, enter=False):
            nonlocal ticks
            ticks = ms * symbols["CONFIG_SYS_CLOCK_TICKS_PER_SEC"] // 1000
            cpu.mem_write(PC + 8, word(0 if down else 0x80))
            invoke("linke_restore_button", int(parked), expect=int(enter))

        button(0, True, False)
        button(4000, True)  # Already held when entering maintenance
        button(6000, True)
        button(6100, False)
        button(6200, True)
        button(7600, True)
        button(7620, False)  # Bounce resets the timer
        button(7700, True)
        button(9100, True, False)
        button(10400, True)
        button(10500, False)
        button(10600, True)
        button(12090, True)
        button(12100, True, enter=True)
        button(12110, False)
        ticks = 0
        print("PASS running LinkE S1 requires parked session, release and continuous 1500 ms hold")
    invoke("clock_control_wch_rcc_init", clk)
    # PLL from HSE, MUL code 10 = x12, AHB undivided, SYSCLK selects PLL.
    assert read(RCC + 4) & 0x3f00f3 == 0x290002, hex(read(RCC + 4))
    assert read(RCC + 4) & 0x3f00 == 0x0400  # PCLK1 = HCLK/2, PCLK2 = HCLK
    # Set initialized=1 only for devices we actually initialized here.
    cpu.mem_write(read(clk + 12), b"\x00\x01")
    for dev in devices:
        if read(dev + 8) == symbols["gpio_ch32v00x_driver_api"]:
            invoke("gpio_ch32v00x_init", dev)
            cpu.mem_write(read(dev + 12), b"\x00\x01")
    uart, = [v for v in devices if read(v + 4) == symbols["usart_wch_0_config"]]
    invoke("usart_wch_init", uart)
    assert read(0x40004808) == 625 and read(0x4000480c) == 0x200c
    assert read(PFIC + 0x104) == (1 << (55 - 32))
    assert read(PB + 4) == 0x44418944, hex(read(PB + 4))
    assert read(PB + 12) & 0x1c00 == 0x1c00
    invoke("udc_wch_usbhs_init_0", device)
    # The board only releases its own SDI after the driver init levels.
    assert read(AFIO + 4) == 0x00122345
    before = read(RCC + 24)
    invoke("linke_prepare")
    assert writes[-2:] == [(RCC + 24, before | 1), (AFIO + 4, 0x04122345)]
    native = bool(symbols.get("CONFIG_PROBE_LINK_BOOT_RV"))
    if native:
        invoke("management_switched", 1, expect=None)
    invoke("udc_wch_usbhs_enable", device)
    dap = bool(symbols.get("CONFIG_PROBE_USB_DAP"))
    hs = dap and not native
    assert dap != bool(symbols.get("CONFIG_PROBE_USB_WCH"))
    assert read(RCC + 20) & (1 << 11)
    assert [v for a, v in writes if a == RCC + 44] == [0x92123456, 0xd2123456]
    assert waits == [10]
    assert read(USBHS) == (0x271039 if hs else 0x271019), hex(read(USBHS))
    assert read(PFIC + 0x108) == (1 << (85 - 64))
    assert read(USBHS + 16) == 0x10001  # both directions of EP0
    dma = read(USBHS + 28)
    assert SRAM <= dma <= SRAM + 32768 - 64 and dma % 4 == 0
    assert read(USBHS + 0x98) == 64 and read(USBHS + 0xd8) == 0x000a0000
    mps, pairs = (512, 2 if symbols.get("CONFIG_PROBE_MANAGEMENT") else 1) if hs else (64, 2)
    for ep in range(1, pairs + 1):
        for addr in (ep, ep | 0x80):
            invoke("udc_ep_enable_internal", device, addr, 2, mps, 0)
        assert read(USBHS + 0x98 + 4 * ep) == mps
    assert read(USBHS + 16) == ((2 << pairs) - 1) * 0x10001
    print(f"PASS LinkE RCC x12, USBHS /3, IRQ 85, EP0 and {pairs} bulk pair(s) at {mps} bytes")
    if symbols.get("CONFIG_PROBE_MANAGEMENT"):
        # IF1..IF5 add CDC notifications, UART data, console data and HID IN.
        for ep, kind, size in ((0x83, 3, 16), (0x03, 2, mps), (0x84, 2, mps),
                               (0x85, 3, 16), (0x04, 2, mps), (0x86, 2, mps), (0x87, 3, 16)):
            invoke("udc_ep_enable_internal", device, ep, kind, size, 1 if kind == 3 else 0)
        assert read(USBHS + 16) == 0x001f00ff, hex(read(USBHS + 16))
        print("PASS LinkE full USBHS hardware endpoint enables through EP7 IN and EP4 OUT")
    if symbols.get("CONFIG_PROBE_FTDI"):
        for addr in (1, 2, 3, 4, 0x81, 0x82, 0x83, 0x84, 0x85, 0x86, 0x87):
            invoke("udc_ep_disable_internal", device, addr)
        assert read(USBHS + 16) == 0x10001
        invoke("management_switched", 4, expect=None)
        for addr in (0x81, 2, 0x83, 4, 0x87, 0x85, 3, 0x86):
            irq = addr in (0x87, 0x85)
            invoke("udc_ep_enable_internal", device, addr, 3 if irq else 2, 16 if irq else 512, int(irq))
        assert read(USBHS + 16) == 0x001d00eb, hex(read(USBHS + 16))
        assert all(read(USBHS + 0x98 + 4 * ep) == 512 for ep in (2, 3, 4))
        invoke("management_switched", 0, expect=None)
        print("PASS LinkE USBHS reconfigured FTDI A 02/81 B 04/83, CDC 03/86/85, HID 87")
    if symbols.get("CONFIG_PROBE_LINK_POWER"):
        for five, port, pin in ((0, PA, 5), (1, PB, 12)):
            before = [read(p + 12) for p in (PA, PB, PC)]
            for enabled in (1, 0):
                index = len(writes)
                invoke("probe_link_power", five, enabled, expect=None)
                assert writes[index:] == [(port + 16, 1 << (pin + enabled * 16))]
                assert bool(read(port + 12) & (1 << pin)) != bool(enabled)
            assert before == [read(p + 12) for p in (PA, PB, PC)]
        print("PASS LinkE active-low 3V3/5V EN# pin writes, other pads unchanged and restored off")
    else:
        assert "probe_link_power" not in symbols
    run_protocol(cpu, symbols, read, invoke, dap)


def run_protocol(cpu, symbols, read, invoke, dap):
    # Simulated host buffers sit above the linked image and below the stack.
    request = (symbols["__kernel_ram_end"] + 15) & ~15
    reply = request + 64
    assert reply + 512 + 16 <= SRAM + 32768 - symbols["CONFIG_MAIN_STACK_SIZE"]
    cpu.mem_write(reply + 512, b"\xa5" * 16)
    uid = bytes.fromhex("12345678a1b2c3d4e5f60789")
    cpu.mem_write(0x1ffff7e8, uid)
    invoke("probe_board_id", reply, 16, expect=12)
    assert bytes(cpu.mem_read(reply, 12)) == uid
    invoke("probe_ports_init")
    ports = symbols["probe_ports"]

    def exchange(query, answer):
        assert len(query) <= 64 and len(answer) <= 512
        cpu.mem_write(request, bytes(query))
        cpu.mem_write(reply, bytes(512))
        func, state = ("dap_execute", symbols["dap"]) if dap else ("wch_command", ports)
        invoke(func, state, request, len(query), reply, expect=len(answer))
        received = bytes(cpu.mem_read(reply, len(answer)))
        assert cpu.mem_read(reply + 512, 16) == b"\xa5" * 16
        assert received == bytes(answer), (query, received.hex(), bytes(answer).hex())

    def idle():
        assert read(PA + 4) == RESET_MODE and read(PB + 4) == 0x44418944
        assert read(PC + 4) == 0x44444414 and read(PC + 12) & (1 << 9)
        assert read(PA + 12) & (1 << 5) and read(PB + 12) & (1 << 12)
        assert read(PA) == 0x44144444 and read(PC) == RESET_MODE

    idle()
    if dap:
        invoke("dap_init", symbols["dap"], ports, 1, 512, expect=None)
        exchange([0, 0xf0], [0, 1, 3])
        exchange([0, 0xff], [0, 2, 0, 2])
        exchange([2, 1], [2, 1])
        assert read(PA + 4) == 0x41144444 and read(PB + 4) == 0x44418944
        assert not (read(PC + 12) & (1 << 9))
        exchange([2, 2], [2, 2])
        if symbols.get("CONFIG_PROBE_MANAGEMENT"):
            assert read(PA + 4) == RESET_MODE and read(PB + 4) == 0x44418944
            cpu.mem_write(PC + 8, word(read(PC + 8) | (1 << 8)))  # target nRESET pull-up
            exchange([0x10, 0, 4, 0, 0, 0, 0], [0x10, 0xa0])
        assert read(PA + 4) == 0x41144444 and read(PB + 4) == 0x14418944
        exchange([3], [3, 0])
        if symbols.get("CONFIG_PROBE_MANAGEMENT"):
            cpu.mem_write(request, bytes.fromhex("81 0d 01 01"))
            invoke("wch_command", ports, request, 4, reply, expect=7)
            assert bytes(cpu.mem_read(reply, 7)) == bytes.fromhex("82 0d 04 02 0c 12 00")
            assert not read(symbols["wch_port"])
            print("PASS managed LinkE DAP and WCH query in one image")
        print("PASS LinkE USART3 PB10/PB11 115200, UID, DAP SWD/JTAG pin mux and release")
    else:
        exchange([0x81, 0x0d, 1, 1], [0x82, 0x0d, 4, 2, 12, 0x12, 0])
        assert not read(symbols["wch_port"])
        print("PASS LinkE USART3 PB10/PB11 115200, UID, WCH type 0x12 and passive query")
    idle()


    if symbols.get("CONFIG_PROBE_FTDI"):
        run_cable_scan(cpu, symbols, read, invoke, request, reply)
        idle()


def run_cable_scan(cpu, symbols, read, invoke, request, reply):
    """Execute the compiled MPSSE parser and GPIO code with TDO driven at the input register."""
    parser = symbols["parser"]
    code = 0x03727093
    levels = []
    data_out = []
    ticks = 0

    def systick(uc, access, address, size, value, _):
        nonlocal ticks
        # A synthetic counter lets the portable port_half delay expire.
        # Instruction execution here does not predict physical TCK frequency.
        ticks += 12
        uc.mem_write(address, word(ticks))

    def output(uc, access, address, size, value, _):
        if value == (1 << 14):
            levels.append((read(PA + 12) >> 13) & 1)
            data_out.append((read(PB + 12) >> 15) & 1)

    def tdo(uc, access, address, size, value, _):
        n = len(levels) - 9
        bit = (code >> n) & 1 if 0 <= n < 32 else 0
        uc.mem_write(PB + 8, word(bit << 14))

    invoke("management_switched", 4, expect=None)
    invoke("mpsse_reset", parser, 11, expect=None)
    cpu.mem_map(0xe000f000, 4096)
    timer = cpu.hook_add(UC_HOOK_MEM_READ, systick, begin=0xe000f008, end=0xe000f008)
    out = cpu.hook_add(UC_HOOK_MEM_WRITE, output, begin=PA + 16, end=PA + 16)
    inp = cpu.hook_add(UC_HOOK_MEM_READ, tdo, begin=PB + 8, end=PB + 8)
    # Reset, enter Shift-DR, shift 31 data bits plus a final bit on TMS, then idle.
    command = bytes.fromhex("8a 97 8d 86 00 00 80 08 0b 85 4b 04 1f 4b 03 02 28 02 00 2a 06 6b 00 01 4b 01 01 87")
    # RV32 ABI returns a 12-byte struct via the hidden first pointer argument.
    result = reply + 32
    def send(frame, expected):
        assert len(frame) <= 64
        levels.clear()
        data_out.clear()
        cpu.mem_write(request, frame)
        invoke("mpsse_run", result, parser, request, len(frame), reply, 16, 64, expect=None)
        assert tuple(struct.unpack("<IIBB", cpu.mem_read(result, 10))) == (len(frame), expected, 1, 0)

    # The ID includes simulated revision bits. Validate both ordinary and
    # alternate VU13P IDCODEs on the actual LinkE RV32 GPIO implementation.
    for code in (0x03727093, 0x13636093, 0x13656093, 0x14b51093, 0x04b55093):
        send(command, 5)
        assert levels == [1] * 5 + [0, 1, 0, 0] + [0] * 31 + [1, 1, 0], levels
        data = cpu.mem_read(reply, 5)
        actual = int.from_bytes(data[:3], "little") | ((data[3] >> 1) << 24) | ((data[4] >> 7) << 31)
        assert actual == code, hex(actual)

    # Idle -> Shift-IR, send N-1 bits, last bit on TMS -> Update-IR -> Idle.
    # Nonuniform input catches truncation and bit-order bugs hidden by all-ones BYPASS.
    for width in (6, 12, 18, 22, 24, 38):
        vector = 0x2d6ab34a95 & ((1 << width) - 1)
        whole, tail = divmod(width - 1, 8)
        ir = bytes((0x4b, 3, 3))
        if whole:
            ir += bytes((0x19, whole - 1, 0)) + vector.to_bytes(5, "little")[:whole]
        if tail:
            ir += bytes((0x1b, tail - 1, (vector >> (8 * whole)) & 255))
        ir += bytes((0x4b, 0, 1 | ((vector >> (width - 1)) << 7), 0x4b, 1, 1, 0x87))
        send(ir, 0)
        assert levels == [1, 1, 0, 0] + [0] * (width - 1) + [1, 1, 0], levels
        assert data_out[4:4 + width] == [(vector >> i) & 1 for i in range(width)], data_out
    cpu.hook_del(out)
    cpu.hook_del(inp)
    cpu.hook_del(timer)
    if "wch_mpsse_cycle" not in symbols:
        assert ticks > 0
    assert read(PA + 4) == 0x41144444 and read(PB + 4) == 0x14418944
    assert read(PA + 12) & (1 << 5) and read(PB + 12) & (1 << 12)
    assert cpu.mem_read(reply + 512, 16) == b"\xa5" * 16
    invoke("port_release", symbols["probe_ports"], 1, expect=None)
    invoke("management_switched", 0, expect=None)
    route = "CH32" if "wch_mpsse_cycle" in symbols else "portable"
    print(f"PASS LinkE RV32 MPSSE scan ({route} GPIO), 43 TCK per ID, Z020/A200T/K410T/VU13P x2, "
          "IR 6/12/18/22/24/38, PB14 TDO and PB15 TDI, rails off and pins released")


def check_entry(symbols, data, offset):
    # Enter through either Flash mapping. All further control flow must use
    # the linked physical PC and the application's interrupt table. Capture
    # mtvec's input because the emulator implements standard RISC-V CSR bits.
    image = FLASH + offset
    assert symbols["ivt"] == image
    assert data[8] == 0x6f and len(data) + offset <= 128 * 1024
    assert all(addr == symbols["_isr_wrapper"] for addr in struct.unpack_from("<103I", data, 12))
    for entry in (offset, image):
        cpu = Uc(UC_ARCH_RISCV, UC_MODE_RISCV32)
        for base in (0, FLASH):
            cpu.mem_map(base, 128 * 1024)
            cpu.mem_write(base + offset, data)
        mtvec = []

        def step(uc, address, size, _):
            assert offset <= address < offset + len(data) or image <= address < image + len(data)
            if uc.mem_read(address, size) == word(0x30551073):  # csrw mtvec, a0
                mtvec.append((address >= FLASH, uc.reg_read(UC_RISCV_REG_A0)))

        cpu.hook_add(UC_HOOK_CODE, step)
        cpu.emu_start(entry, symbols["__initialize"], count=16)
        assert cpu.reg_read(UC_RISCV_REG_PC) == symbols["__initialize"]
        assert mtvec == [(True, offset + 15)], mtvec
    print(f"PASS LinkE entry 0x{image:08x} and zero alias, mtvec 0x{offset + 15:04x}, 103 IRQ vectors")


def boot(symbols, data, pressed, hse_ready):
    cpu = Uc(UC_ARCH_RISCV, UC_MODE_RISCV32)
    cpu.mem_map(FLASH, 128 * 1024)
    cpu.mem_map(SRAM, 32 * 1024)
    cpu.mem_map(AFIO, 0x2000)
    cpu.mem_map(RCC, 0x1000)
    cpu.mem_write(symbols["ivt"], data)
    cpu.reg_write(UC_RISCV_REG_SP, SRAM + 32 * 1024)
    cpu.reg_write(UC_RISCV_REG_GP, symbols.get("__global_pointer$", 0))
    cpu.reg_write(UC_RISCV_REG_RA, END)
    for port in (PA, PB, PC):
        cpu.mem_write(port, word(RESET_MODE) * 2)
    cpu.mem_write(PC + 8, word(0 if pressed else 1 << 7))
    cpu.mem_write(RCC, word((1 << 17) if hse_ready else 0))
    cpu.mem_write(AFIO + 4, word(0x00122345))
    writes = []
    toggles = []

    def read(address):
        return int.from_bytes(cpu.mem_read(address, 4), "little")

    def on_write(uc, access, address, size, value, user):
        assert size == 4
        writes.append((address, value))
        if address in (PA + 16, PB + 16, PC + 16):  # BSHR sets or clears output latch
            latch = (read(address - 4) | (value & 0xffff)) & ~(value >> 16)
            uc.mem_write(address - 4, word(latch))
        if address in (PA + 20, PB + 20, PC + 20):
            uc.mem_write(address - 8, word(read(address - 8) & ~value))
        if address == PC + 12:
            toggles.append(value)
            if len(toggles) == 2:
                uc.emu_stop()

    cpu.hook_add(UC_HOOK_MEM_WRITE, on_write, begin=AFIO, end=RCC + 0xfff)
    early, normal = symbols["linke_early"], symbols["linke_prepare"]
    assert symbols["__init_EARLY_start"] <= symbols["__init_linke_early"] < symbols["__init_PRE_KERNEL_1_start"]
    assert symbols["__init_linke_prepare"] >= symbols["__init_APPLICATION_start"]
    assert read(symbols["__init_linke_early"]) == early
    assert read(symbols["__init_linke_prepare"]) == normal
    cpu.emu_start(early, END, count=6000000)
    assert writes[:5] == [(RCC + 24, 0x1c), (PA + 16, 1 << 5), (PB + 16, 1 << 12),
                          (PA, 0x44144444), (PB + 4, 0x44414444)], writes[:5]
    assert read(PA + 12) == 1 << 5 and read(PB + 12) == 1 << 12
    assert read(PA + 4) == RESET_MODE and read(PB) == RESET_MODE and read(PC) == RESET_MODE
    assert read(AFIO + 4) == 0x00122345
    assert bool(read(RCC) & (1 << 16)) == (not pressed)
    if pressed or not hse_ready:
        assert toggles == [0, 1 << 9] and read(PC + 4) == 0x44444414, toggles
        assert cpu.reg_read(UC_RISCV_REG_A0) == (600000 if pressed else 100000)
        assert all(addr not in (AFIO + 4, PA + 4, PB) for addr, _ in writes)
        return
    assert not toggles and cpu.reg_read(UC_RISCV_REG_PC) == END
    assert cpu.reg_read(UC_RISCV_REG_A0) == 0 and read(PC + 4) == RESET_MODE
    run_clocks_and_usb(cpu, symbols, read, writes)


def check(elf_path):
    with elf_path.open("rb") as handle:
        elf = ELFFile(handle)
        assert elf["e_machine"] == "EM_RISCV" and elf.elfclass == 32
        symbols = {s.name: s["st_value"] for s in elf.get_section_by_name(".symtab").iter_symbols()}
    data = elf_path.with_suffix(".bin").read_bytes()
    offset = symbols["ivt"] - FLASH
    assert offset in (0, 0x2000)
    placement = "slot" if offset else "flash"
    assert f"[multi_probe wch_linke/ch32v305 {placement}]".encode() in data
    if offset:
        assert len(data) <= 119 * 1024
    check_entry(symbols, data, offset)
    for pressed, ready in ((False, True), (True, True), (True, False), (False, False)):
        boot(symbols, data, pressed, ready)
    print(f"PASS {elf_path.parent.parent.name} initializers, EN# order, S1, missing HSE, LED and SDI")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("elf", type=Path, nargs="+")
    args = parser.parse_args()
    if not __debug__:
        parser.error("Python assertions must be enabled")
    for path in args.elf:
        check(path)
