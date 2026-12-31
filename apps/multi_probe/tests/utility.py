#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Exercise native RV and LinkDAP on the Zephyr virtual bus, without vendor software."""
import argparse
from contextlib import contextmanager, redirect_stdout
import io
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
from types import SimpleNamespace
from unittest.mock import patch

from network import connect
from openocd_rv import Console, Feature, stop_openocd
from openocd_test import openocd
from serial_host import running
import dap_info
import probe_ctl
import probe_openocd as launch
import wch_info

# One V3B BUFLOAD page can take over 30 s on the loopback GPIO model
# when multiple native_sim tests share a host. This is a test-only deadline.
PAGE_TIMEOUT = 120
ACK = bytes.fromhex("41 01 01 04")
INVALID = bytes.fromhex("82 81 01 ff")
FAILED = bytes.fromhex("81 55 01 01")


class Utility(Feature):
    def read(self, report_id=1):
        return self.exchange(b"HID\0", bytes([report_id]))

    def expect_memory(self, addr, expected):
        self.command(3, struct.pack(">II", addr, len(expected)), bytes.fromhex("82 03 01 01"))
        self.command(2, 12)
        for off in range(0, len(expected), 64):
            part = expected[off:off + 64]
            reply = self.pipe(0x82)
            assert len(reply) == len(part)
            # WCH returns complete 32-bit words in network byte order.
            # The extension for exact-length requests keeps the final 1-3 bytes.
            end = len(reply) & ~3
            words = struct.iter_unpack(">I", reply[:end])
            memory = b"".join(struct.pack("<I", word) for word, in words) + reply[end:]
            assert memory == part, (hex(addr + off), reply.hex(), part.hex())

    def aux(self, request, expected):
        self.pipe(2, bytes.fromhex(request))
        data = self.pipe(0x83)
        assert data == bytes.fromhex(expected), (request, data.hex(), expected)

    def arm_sample(self, offset=0):
        return self.exchange(b"ARM\0", struct.pack("<IH", offset, 512))

    def arm_state(self):
        return int.from_bytes(self.exchange(b"ARMS", b"\0"), "little")

    def rv_state(self, inject=False):
        return int.from_bytes(self.exchange(b"RVST", bytes([inject])), "little")

    def power(self):
        return self.exchange(b"PWR?", b"\0")[0]

    def pipe(self, ep, payload=b"\x00"):
        assert 0 < len(payload) <= 64
        data = self.exchange(b"USB" + bytes([ep]), payload)
        assert bool(data) == bool(ep & 0x80)
        return data

    def info(self, dap=False):
        desc = self.exchange(b"DESC", b"\x00")
        assert len(desc) == 18 and struct.unpack_from("<HH", desc, 8) == (0x1a86, 0x8012 if dap else 0x8010)
        self.pipe(2 if dap else 1, bytes.fromhex("81 0d 01 01"))
        assert self.pipe(0x83 if dap else 0x81) == bytes([0x82, 13, 4, 2, 22, 18, dap])
        status = self.exchange(b"HID\0", b"\x02")
        assert status[:6] == b"\x02MP\x01" + bytes([2 if dap else 1]) * 2

    def command(self, opcode, arg, expect=None):
        payload = bytes([arg]) if isinstance(arg, int) else arg
        self.pipe(1, bytes([0x81, opcode, len(payload)]) + payload)
        data = self.pipe(0x81)
        if expect is None:
            expect = bytes([0x82, opcode, 1, arg])
        assert data == expect, (hex(opcode), payload.hex(), data.hex(), expect.hex())

    def attach(self):
        self.command(12, b"\x06\x01", bytes.fromhex("82 0c 01 01"))
        self.command(13, 2, bytes.fromhex("82 0d 05 06 30 30 05 14"))

    def sample(self, pos=0, count=512):
        # Read the model's backing store independently of the probe's read command.
        return self.exchange(b"MEM\0", struct.pack("<IH", pos, count))

    def dmi(self, reg, value=None):
        payload = struct.pack(">BIB", reg, value or 0, 1 if value is None else 2)
        self.pipe(1, b"\x81\x08\x06" + payload)
        reply = self.pipe(0x81)
        assert len(reply) == 9 and reply[:4] == b"\x82\x08\x06" + bytes([reg]) and not reply[-1]
        result = int.from_bytes(reply[4:8], "big")
        assert value is None or result == value
        return result

    def send_loader(self, size):
        self.command(2, 5)
        # Loader bytes are discarded. No opaque host-supplied algorithm is run.
        for pos in range(0, size, 64):
            self.pipe(2, bytes(min(64, size - pos)))

    def send_image(self, operation, data, failure=0, loader_size=512):
        self.command(1, struct.pack(">II", 0x08000000, len(data)), bytes.fromhex("82 01 01 01"))
        self.send_loader(loader_size)
        self.command(2, 7)
        self.command(2, operation)
        padded = data + b"\xff" * (-len(data) % 256)
        for i in range(0, len(padded), 64):
            self.pipe(2, padded[i:i+64])
        if failure:
            assert self.pipe(0x82) == ACK[:3] + bytes([failure])
            self.command(2, 8, FAILED)
        else:
            assert self.pipe(0x82) == ACK
        self.command(13, 0xff)


def enumerated_device(host, *, dap):
    """Adapt the enumerated interface to PyUSB's API, preserving endpoint addresses."""
    class Endpoint:
        def __init__(self, raw):
            assert raw[:2] == b"\x07\x05"
            self.bEndpointAddress, self.bmAttributes, self.wMaxPacketSize = struct.unpack_from("<BBH", raw, 2)

        def write(self, packet, timeout):
            assert timeout and not self.bEndpointAddress & 0x80
            host.pipe(self.bEndpointAddress, packet)
            return len(packet)

        def read(self, size, timeout):
            assert timeout and size == self.wMaxPacketSize and self.bEndpointAddress & 0x80
            return host.pipe(self.bEndpointAddress)

    class Interface(list):
        pass

    cfg = host.exchange(b"CONF", b"\0")
    assert cfg[:2] == b"\x09\x02" and int.from_bytes(cfg[2:4], "little") == len(cfg)
    assert cfg[9:11] == b"\x09\x04"
    iface = Interface(Endpoint(cfg[i:i+7]) for i in range(18, 18 + 7 * cfg[13], 7))
    (iface.bInterfaceNumber, iface.bAlternateSetting, iface.bNumEndpoints,
     iface.bInterfaceClass, iface.bInterfaceSubClass, iface.bInterfaceProtocol) = cfg[11:17]
    desc = host.exchange(b"DESC", b"\0")

    def usb_string(index):
        raw = host.exchange(b"STR" + bytes([index]), b"\0")
        assert raw[:2] == bytes((len(raw), 3))
        return raw[2:].decode("utf-16-le")

    assert usb_string(desc[14]) == "wch.cn"
    assert usb_string(desc[15]) == ("WCH-Link CMSIS-DAP" if dap else "WCH-Link")
    serial = usb_string(desc[16])
    assert serial
    if dap:
        assert usb_string(cfg[17]) == "CMSIS-DAP v2"
    else:
        assert not cfg[17]
    return SimpleNamespace(get_active_configuration=lambda: {(0, 0): iface}, serial_number=serial)


def check_info_tools(host, *, dap):
    dev = enumerated_device(host, dap=dap)
    closed = []
    util = SimpleNamespace(dispose_resources=closed.append)
    modules = {"usb": SimpleNamespace(util=util), "usb.util": util}
    with patch.dict(sys.modules, modules), redirect_stdout(io.StringIO()) as out:
        for tool in ([wch_info, dap_info] if dap else [wch_info]):
            argv = [tool.__name__, "--linkdap" if dap else "--libusb"]
            with patch.object(sys, "argv", argv), patch.object(tool, "devices", return_value=[dev]) as find:
                tool.main()
                find.assert_called_once_with(0x1a86, 0x8012 if dap else 0x8010)
    assert closed == [dev] * (2 if dap else 1)
    if dap:
        assert "LinkDAP 2.22" in out.getvalue() and "packet=64, queue=1" in out.getvalue()
        print("PASS LinkDAP wch_info on 02/83 and dap_info on 01/81 using enumerated USB descriptors")
    else:
        assert "RV 2.22" in out.getvalue()
        print("PASS native RV wch_info using data-first USB descriptors")


def check_arm(host, family, chip, routine):
    assert not host.exchange(b"CHIP", struct.pack("<IB", chip, 1))
    for speed in (1, 2, 3, 0xff):
        host.aux(f"81 0c 02 {family:02x} {speed:02x}", "82 0c 01 01")
    for speed in (0, 4, 0xfe):
        host.aux(f"81 0c 02 {12 - family:02x} {speed:02x}", INVALID.hex())
    host.aux("81 0c 02 06 ff", INVALID.hex())
    assert host.arm_state() == 0
    host.aux("81 06 01 04", "82 06 01 01")
    host.aux("81 01 08 08000000 00000100", FAILED.hex())
    host.aux("81 02 01 01", FAILED.hex())
    assert host.arm_state() == 0 and host.arm_sample() == b"\x5a" * 512
    assert not host.exchange(b"CHIP", struct.pack("<I", chip))
    host.aux(f"81 0c 02 {12 - family:02x} 01", "82 0c 01 01")
    host.aux("81 02 01 01", FAILED.hex())
    assert host.arm_state() == 0 and host.arm_sample() == b"\x5a" * 512
    # Use Windows Studio's default, including the subsequent erase and write.
    host.aux(f"81 0c 02 {family:02x} ff", "82 0c 01 01")
    host.aux(f"81 11 01 {family:02x}", f"00000040 11223344 55667788 99aabbcc {chip:08x}")
    print(f"PASS LinkDAP family {family:02x} High/Middle/Low/Default and invalid speeds")
    for addr, size in ((0x1ffff800, 256), (0x0800ff80, 256), (0x08000000, 0), (0x08000000, 0xffffffff)):
        host.aux(f"81 01 08 {addr:08x} {size:08x}", FAILED.hex())
    assert host.arm_sample() == b"\x5a" * 512
    host.aux("81 02 01 01", "82 02 01 01")
    assert host.arm_sample() == host.arm_sample(65024) == b"\xff" * 512
    host.aux("81 02 01 05", "82 02 01 05")
    for pos in range(0, routine, 64):
        host.pipe(2, bytes(min(64, routine - pos)))
    image = bytes((i * 17 + 7) & 255 for i in range(256))
    region = "81 01 08 08000000 00000100"
    host.aux(region, "82 01 01 01")
    host.aux("81 02 01 04", "82 02 01 04")
    host.aux("81 02 01 02", "82 02 01 02")
    host.pipe(1, b"\x02\x01")
    assert host.pipe(0x81) == b"\xff"
    assert host.exchange(b"CDC\0", b"usb multi\n") == b"ERR busy\r\n"
    for i in range(0, 256, 64):
        host.pipe(2, image[i:i+64])
        if i % 128:
            assert host.pipe(0x83) == (ACK if i == 192 else ACK[:3] + b"\x01")
    saved = host.arm_sample()
    assert saved == image + b"\xff" * 256
    assert host.arm_state() == 1
    host.aux(region, "82 01 01 01")
    host.aux("81 02 01 02", "82 02 01 02")
    host.pipe(2, bytes(64))
    host.aux("00" * 64, "41 01 01 03")
    assert host.arm_sample() == saved
    for wrong in (False, True):
        host.aux(region, "82 01 01 01")
        host.aux("81 02 01 03", "82 02 01 03")
        for i in range(0, 256, 64):
            packet = bytearray(image[i:i+64])
            if i == 192 and wrong:
                packet[-1] ^= 1
            host.pipe(2, packet)
            assert host.pipe(0x83) == ACK[:3] + bytes([1 if i < 192 else 5 if wrong else 4])
        assert host.arm_sample() == saved
    host.aux("81 01 08 08000003 00000061", "82 01 01 01")
    host.aux("81 02 01 06", "82 02 01 06")
    assert host.pipe(0x83) + host.pipe(0x83) == image[3:100]
    assert host.pipe(0x83) == ACK
    if family == 4:
        host.aux(region, "82 01 01 01")
        host.aux("81 02 01 06", "82 02 01 06")
        # Leave the pending EP83 read unconsumed. A subsequent clock command
        # must see its own response and the target UART must remain usable.
        assert not host.exchange(b"WAIT", b"\0")
        host.aux("81 0c 02 04 01", "82 0c 01 01")
        assert host.exchange(b"CDC\0", b"status\n").startswith(b"OK mode=openocd active=idle")
        print("PASS LinkDAP stalled EP83 read cancelled, no stale data after timeout")
    host.aux("81 0b 01 00", "82 0b 01 00")
    assert host.arm_state() == 2 and host.arm_sample() == saved
    print(f"PASS LinkDAP ARM {chip:08x} SWD mass erase, 128-byte ACKs, mismatch, readback, busy and reset")


def check_work_area(host):
    """Load original test instructions over DMI, as a debugger would for checksum verification."""
    def register(reg, value=None, *, execute=False):
        if value is not None:
            host.dmi(4, value)
        host.dmi(0x17, 0x220000 | (value is not None) << 16 | execute << 18 | reg)
        assert not host.dmi(0x16) & 0x1700
        if value is None:
            return host.dmi(4)

    original = host.sample()
    host.dmi(0x10, 0x80000001)  # haltreq
    host.dmi(0x10, 1)
    saved = {reg: register(reg) for reg in (0x1005, 0x1008, 0x1009, 0x100a, 0x100b, 0x7b1)}
    host.dmi(0x20, 0x00942023)  # sw s1, 0(s0)
    host.dmi(0x21, 0x00100073)  # ebreak
    base = 0x20001000
    words = (0x00000297, 0x0182a583, 0x00004503, 0x00b54533, 0x00950513, 0x00100073, 0x13579bdf)
    # Read the table constant via AUIPC/LW, XOR it with flash byte 0 and add 9.
    for i, word in enumerate(words):
        register(0x1008, base + 4 * i)
        register(0x1009, word, execute=True)
    register(0x7b1, base)
    host.dmi(0x10, 0x40000001)  # resumereq
    host.dmi(0x10, 1)
    assert host.rv_state() == 1 and register(0x7b1) == base + 20
    assert register(0x100a) == (words[-1] ^ original[0]) + 9
    for reg, word in saved.items():
        register(reg, word)
    host.dmi(0x10, 0x40000001)
    host.dmi(0x10, 1)
    assert host.rv_state() == 0 and host.sample() == original
    print("PASS RV32I work area over WCH DMI, flash byte, RAM table, ebreak, restore and resume")


def check_controls(host):
    # Only OS device discovery and opening are replaced. The shipping CLI
    # executes SET/GET_REPORT and console commands through Zephyr's USB bus.
    serial = enumerated_device(host, dap=False).serial_number
    closed = []
    util = SimpleNamespace(dispose_resources=closed.append)
    modules = {"usb": SimpleNamespace(util=util), "usb.util": util}

    def devices(vid, pid):
        assert vid == 0x1a86 and pid in (0x8010, 0x8012)
        assert struct.unpack_from("<HH", host.exchange(b"DESC", b"\0"), 8) == (vid, pid)
        return [enumerated_device(host, dap=pid == 0x8012)]

    @contextmanager
    def opened(sn, cdc):
        assert sn == serial
        desc = host.exchange(b"DESC", b"\x00")
        ids = struct.unpack_from("<HH", desc, 8)
        try:
            yield Console(host.sock) if cdc else host, ids
        finally:
            assert not host.exchange(b"ENUM", b"\x00")

    with patch.object(probe_ctl, "matching_device", opened), patch.dict(sys.modules, modules), \
            patch.object(wch_info, "devices", devices), patch.object(dap_info, "devices", devices):
        probe_ctl.change_usb(serial, "multi")
        assert "mode=jtag" in probe_ctl.control(host, "jtag")
        for cdc in (False, True):
            assert probe_ctl.usb_test(serial, cdc=cdc, check_tools=True).endswith("multi and mode jtag")
            assert "mode=jtag" in probe_ctl.control(host, None)
        assert len(closed) == 6 and all(d.serial_number == serial for d in closed)
        probe_ctl.change_usb(serial, "wch-native", cdc=True)
    host.info()
    print("PASS probe_ctl usb-test via HID and CDC across actual virtual USB detach/attach, JTAG restored")


def check_cortex_m(exe):
    # As in wch-arm.cfg, connect through the Cortex-M driver. SWD reaches
    # the model through the first bulk pair, independently of WCH 02/83.
    commands = ["gdb port disabled", "tcl port disabled", "telnet port disabled",
                "adapter driver cmsis-dap", "cmsis-dap backend tcp", "cmsis-dap tcp host 127.0.0.1",
                "cmsis-dap tcp port 4441", "transport select swd", "adapter speed 500",
                "swd newdap ch32f cpu -expected-id 0x1ba01477", "dap create ch32f.dap -chain-position ch32f.cpu",
                "target create ch32f.cpu cortex_m -dap ch32f.dap", "reset_config srst_nogate",
                "cortex_m reset_config sysresetreq", "init", "poll", "halt", "mdw 0x1ffff884 1",
                "reg pc", "reg r3 0x42ab7621", "mww 0x20000100 0xbf00bf00", "step 0x20000100",
                "load_image arm-test.bin 0x200003fc bin", "mdw 0x200003fc 3",
                "load_image arm-test.bin 0x20000ffc bin", "mdw 0x20000ffc 3",
                "reg pc", "reg r3", "resume 0x08000100", "reset halt", "targets", "reset run", "poll",
                "targets", "shutdown"]
    cmd = [str(Path(exe).resolve()) if Path(exe).is_file() else exe]
    cmd.extend(x for line in commands for x in ("-c", line))
    with tempfile.TemporaryDirectory() as tmp:
        # Exercise the same multi-word work-area upload used by the WCH
        # flash driver, including a MEM-AP auto-increment wrap boundary.
        Path(tmp, "arm-test.bin").write_bytes(bytes(range(12)))
        proc = subprocess.run(cmd, text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                              timeout=90, cwd=tmp)
    log = proc.stdout.lower()
    # The preceding LinkUtility reset has already loaded the sentinel reset vector.
    if proc.returncode or "error:" in log or not all(s in log for s in (
            "cortex-m3", "20004102", "pc (/32): 0x5a5a5a5a", "single-step", "20000102", "halted", "running")):
        raise RuntimeError(f"Cortex-M debug rc={proc.returncode}\n{proc.stdout}")
    assert log.count("42ab7621") >= 2
    assert log.count("03020100 07060504 0b0a0908") == 2, proc.stdout
    print("PASS OpenOCD LinkDAP Cortex-M3 halt, r3, SRAM Thumb NOP step, reset halt and reset run")


def local_command(exe, target, opts):
    cmd, _ = launch.make_command(exe, Path("../tests"), target, opts)
    # Windows OpenOCD under WSL resolves paths relative to the translated cwd.
    return [exe] + [arg.removeprefix(str(launch.LOCAL) + "/") for arg in cmd[5:]]


def inspect_arm(exe, identity="LinkDAP"):
    opts = SimpleNamespace(check=False, inspect=True, tcp_port=4441, serial=None, speed=500,
                           gdb_port=3333, dap_only=False, stock_linke=False, transport="swd")
    for chip in (0x20004102, 0x20310410):
        with connect(4441) as sock:
            assert not Utility(sock).exchange(b"CHIP", struct.pack("<I", chip))
        args = local_command(exe, launch.CH32F, opts)
        result = subprocess.run(args, cwd=launch.LOCAL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                timeout=55, text=True)
        assert not result.returncode and "Error:" not in result.stdout, result.stdout
        assert f"CH32F chip ID {chip:#010x}" in result.stdout, result.stdout
        assert "CH32F pc" in result.stdout and "PASS CH32F inspect and resume" in result.stdout
        with connect(4441) as sock:
            host = Utility(sock)
            assert host.arm_state() == 0 and host.arm_sample() == b"\x5a" * 512
    print(f"PASS CH32F --inspect over {identity} for F103 and F203, correct ID, PC and running core")
    for wire, fixture, dp in (("jtag", b"JTAP", "0x4ba00477"), ("swd", b"CHIP", "0x1ba01477")):
        with connect(4441) as sock:
            host = Utility(sock)
            assert not host.exchange(fixture, struct.pack("<I", 0x20004102))
            assert host.arm_state() == 0
        opts.transport = wire
        output = io.StringIO()
        try:
            with redirect_stdout(output):
                launch.inspect_cpus(local_command(exe, "inspect-model", opts))
        except RuntimeError:
            print(output.getvalue())
            raise
        log = output.getvalue()
        for marker in (dp, "MP_CPU fixture.cpu cortex_m running", "MP_SKIP fixture.ap mem_ap non-CPU",
                       "MP_SKIP fixture.off cortex_m deferred", "MP_INSPECT_DONE 1"):
            assert marker in log, log
        with connect(4441) as sock:
            host = Utility(sock)
            assert host.arm_state() == 0
            assert all(host.arm_sample(i) == b"\x5a" * 512 for i in range(0, 65536, 512))
        print(f"PASS generic --inspect {identity} {wire} {dp}, Cortex-M3 running, MEM-AP and deferred core "
              "skipped, no reset, 64 KiB unchanged")


def check_multi_arm(exe):
    for identity in ("multi", "linkdap"):
        with connect(4441) as sock:
            host = Utility(sock)
            command = ("usb " + identity + "\n").encode()
            assert host.exchange(b"CDC\0", command) == ("OK next=" + identity + "\r\n").encode()
            assert not host.exchange(b"ENUM", b"\0")
            desc = host.exchange(b"DESC", b"\0")
            ids = (0x2fe3, 0x0206) if identity == "multi" else (0x1a86, 0x8012)
            assert struct.unpack_from("<HH", desc, 8) == ids
        if identity == "multi":
            inspect_arm(exe, "multi")


def debug_arm(exe, gdb):
    # Program a Thumb NOP sequence on the private LinkDAP pair, then use
    # only the CMSIS-DAP pair for debug. No software patching of flash.
    code = struct.pack("<II", 0x20002800, 0x08000009) + b"\x00\xbf" * 8 + b"\xfe\xe7"
    image = code.ljust(65536, b"\xff")
    with connect(4441) as sock:
        # This packet clocks a whole 128-byte SWD write and readback in the
        # GPIO model. Match the other virtual-host programming timeouts.
        sock.settimeout(30)
        host = Utility(sock)
        assert not host.exchange(b"CHIP", struct.pack("<I", 0x20310410))
        assert host.arm_state() == 0
        host.aux("81 0c 02 08 01", "82 0c 01 01")
        host.aux("81 02 01 01", "82 02 01 01")
        host.aux("81 01 08 08000000 00000080", "82 01 01 01")
        host.aux("81 02 01 02", "82 02 01 02")
        host.pipe(2, image[:64])
        host.pipe(2, image[64:128])
        assert host.pipe(0x83) == ACK
        assert host.arm_state() == 1 and host.arm_sample() == image[:512]
    cmd = [exe, "-c", "bindto 127.0.0.1", "-c", "gdb port 3338", "-c", "tcl port 6668",
           "-c", "telnet port disabled", "-c", "set MP_TCP_PORT 4441",
           "-f", "interface/multi-probe.cfg", "-f", "target/multi-probe-ch32f.cfg",
           "-c", "adapter speed 500", "-c", "init"]
    with running(cmd, "Listening on port 6668", cwd=launch.LOCAL, check_shutdown=True, start_timeout=45):
        client = [gdb, "-nx", "-q", "-batch"]
        # The ARM GDB 8.3.1 in MRS Linux does not accept armv7-m as an
        # explicit architecture and can assert on extended-remote detach.
        # Let the target description select the architecture instead.
        for line in ("set remotetimeout 40", "target remote 127.0.0.1:3338",
                     "monitor halt", "monitor mp_chipid",
                     "set $r3=0x42ab7621", "set {unsigned int}0x20000010=0xcafe4321",
                     "x/wx 0x20000010", "set $pc=0x08000008", "hbreak *0x0800000e", "continue",
                     r'printf "STOP=%#x\n", $pc', "delete breakpoints", "stepi",
                     r'printf "FLASHSTEP=%#x\n", $pc', "break *0x08000014", "continue",
                     r'printf "PLAIN=%#x\n", $pc', "delete breakpoints",
                     "set {unsigned int}0x20000120=0xbf00bf00",
                     "set $pc=0x20000120", "x/i $pc", "stepi",
                     r'printf "PC=%#x R3=%#x\n", $pc, $r3', "detach"):
            client.extend(("-ex", line))
        try:
            result = subprocess.run(client, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                    timeout=160, text=True, errors="replace")
        finally:
            # Check the running state before OpenOCD's pre_shutdown_commands can resume it.
            stop_openocd(exe, arm=True)
        output = result.stdout.lower()
        if result.returncode or any(s not in output for s in (
                "0x20310410", "0xcafe4321", "nop", "breakpoint 1,", "stop=0x800000e",
                "flashstep=0x8000010", "breakpoint 2,", "plain=0x8000014",
                "pc=0x20000122 r3=0x42ab7621", "detached")):
            raise RuntimeError(f"incomplete ARM GDB session ({result.returncode})\n{result.stdout}")
    with connect(4441) as sock:
        host = Utility(sock)
        assert host.arm_state() == 0
        assert all(host.arm_sample(p) == image[p:p+512] for p in range(0, 65536, 512))
    print("PASS LinkDAP F203 program on 02/83, GDB hardware breakpoint and flash step on 01/81")
    print("PASS ARM GDB break at 0x08000014 used FPB, complete Flash snapshot unchanged")
    print("PASS ARM GDB LinkDAP F203, ID, RAM, R3, Thumb step, detach resumed, flash unchanged")


def exercise_management(host):
    host.info()
    check_info_tools(host, dap=False)
    check_controls(host)
    host.command(12, b"\x06\xff", bytes.fromhex("82 0c 01 01"))
    assert host.exchange(b"CDC\0", b"status\n").startswith(b"OK mode=wch active=idle")
    assert host.power() == 0
    for cmd, expected in ((9, 1), (11, 3), (10, 2), (12, 0), (9, 1)):
        host.command(13, cmd)
        assert host.power() == expected
    host.pipe(1, bytes.fromhex("81 ff 01 41"))
    host.info(dap=True)
    check_info_tools(host, dap=True)
    assert host.power() == 0
    host.aux("81 0d 01 0b", "82 0d 01 0b")
    assert host.power() == 2
    host.aux("81 0d 01 0c", "82 0d 01 0c")
    assert host.power() == 0
    assert host.exchange(b"CDC\0", b"mode jtag\n") == b"OK mode=jtag\r\n"
    host.aux("81 0c 02 04 01", INVALID.hex())
    host.aux("81 02 01 01", INVALID.hex())
    assert host.exchange(b"CDC\0", b"status\n").startswith(b"OK mode=jtag active=idle")
    assert host.exchange(b"CDC\0", b"mode openocd\n") == b"OK mode=openocd\r\n"
    for speed in (1, 2, 3, 0):
        host.pipe(2, bytes([0x81, 12, 2, 4, speed]))
        assert host.pipe(0x83) == (bytes.fromhex("82 0c 01 01") if speed else INVALID)
    for request, expected in (("81 06 01 04", "82 06 01 00"), ("81 06 01 01", "82 06 01 02"),
                              ("81 11 01 04", "00000040 11223344 55667788 99aabbcc 20004102"),
                              ("81 0b 01 00", "82 0b 01 00"), ("81 06 01 03", "82 81 01 ff")):
        host.pipe(2, bytes.fromhex(request))
        assert host.pipe(0x83) == bytes.fromhex(expected)
    print("PASS LinkDAP CH32F103 ESIG, protection queries and AIRCR reset over SWD")
    for _ in range(2):
        assert not host.exchange(b"POL\x81", struct.pack("<H", 10))
    host.pipe(1, bytes.fromhex("00 ff"))
    assert host.exchange(b"POL\x81", struct.pack("<H", 100)) == bytes.fromhex("00 02 40 00")
    print("PASS LinkDAP empty IN flush, transfer cancellation and first CMSIS-DAP request")
    for request, response in (("02 01", "02 01"), ("05 00 01 02", "05 01 01 77 14 a0 1b"),
                              ("03", "03 00")):
        host.pipe(1, bytes.fromhex(request))
        assert host.pipe(0x81) == bytes.fromhex(response)
    print("PASS physical SWD IDCODE from the GPIO model on the LinkDAP bulk interface")


def check_v205(host):
    """CH32V203CCT belongs to the V205 family and uses the V3B page buffer."""
    capacity = 256 * 1024
    chip = 0x20540510
    block = bytes((j * 59 + 1) & 255 for j in range(271))
    wire_ok, wire_fail = (bytes.fromhex("82 0d 01 " + v) for v in ("00", "ff"))

    def wire(mode, expected):
        host.command(13, bytes([0xee, mode]), expected)

    def select(identifier=chip, protected=False, signature=None):
        payload = struct.pack("<IB", identifier, protected)
        if signature is not None:
            payload += struct.pack("<IH", *signature)
        assert not host.exchange(b"RVCP", payload)
        # A legacy speed hint must not decide the programming algorithm.
        host.command(12, b"\x05\x01", bytes.fromhex("82 0c 01 01"))
        host.command(13, 2, bytes.fromhex("82 0d 05 ce") + identifier.to_bytes(4, "big"))

    # MRS CommunicationLib confirms two-wire mode before it reattaches.
    wire(3, wire_fail)
    wire(4, INVALID)
    for identifier in (0x20500510, 0x20510510, 0x20520520, chip):
        wire(2, wire_ok)
        select(identifier)
        wire(2, wire_fail)
        wire(3, wire_ok)
        assert host.rv_state() == 1
        host.command(12, b"\xce\x01", bytes.fromhex("82 0c 01 01"))
        host.command(13, 2, bytes.fromhex("82 0d 05 ce") + identifier.to_bytes(4, "big"))
        host.command(0x11, 0xce, bytes.fromhex("00000100 12345678 90abcdef 77665544") +
                     identifier.to_bytes(4, "big"))
        host.command(13, 0x17, FAILED)  # fixed memory layout
        host.command(1, struct.pack(">II", 0x08000000 + capacity - 256, 257), bytes.fromhex("82 01 01 01"))
        host.command(2, 4, FAILED)
        assert host.sample(capacity - 256, 256) == b"\x5a" * 256
        host.command(13, 0xff)
    select()
    host.command(12, b"\x06\x01", bytes.fromhex("82 0c 01 01"))
    host.send_image(4, block)
    saved = host.sample()
    assert saved == block.ljust(512, b"\x5a") and host.rv_state() == 0
    for mismatch in (False, True):
        host.command(13, 2, bytes.fromhex("82 0d 05 ce 20 54 05 10"))
        host.send_image(3, block[:-1] + bytes([block[-1] ^ mismatch]), failure=5 if mismatch else 0)
        assert host.sample() == saved and host.rv_state() == 0
    select()
    host.command(2, 1)
    assert host.sample(capacity - 256, 512) == bytes([255]) * 256 + b"\x5a" * 256
    # The host can use address zero. The controller requires 0x08000000.
    host.command(1, struct.pack(">II", capacity - 256, 256), bytes.fromhex("82 01 01 01"))
    host.command(2, 7)
    for i in range(0, 256, 64):
        host.pipe(2, block[i:i+64])
    assert host.pipe(0x82) == ACK
    host.command(13, 0xff)
    assert host.sample(capacity - 256, 512) == block[:256] + b"\x5a" * 256
    print("PASS V205 family CE, four IDs, 256 KiB bound, V3B BUFLOAD, alias, preservation and compare")
    for protection, signature in ((True, None), (False, (chip, 128)), (False, (0x20510510, 256))):
        select(protected=protection, signature=signature)
        host.command(2, 1, FAILED)
        host.command(1, struct.pack(">II", 0x08000000, 256), bytes.fromhex("82 01 01 01"))
        host.command(2, 4, FAILED)
        host.command(13, 0xff)
        assert host.sample() == b"\x5a" * 512
    assert not host.exchange(b"RVCP", struct.pack("<I", 0x20530510))
    host.command(12, b"\xce\x01", bytes.fromhex("82 0c 01 01"))
    host.command(13, 2, FAILED)
    host.command(2, 1, FAILED)
    host.command(13, 0xff)
    assert host.sample() == b"\x5a" * 512
    print("PASS V205 refused protection, mismatched signature, invalid capacity and unknown model")
    select()
    assert host.rv_state(inject=True) == 1
    host.send_image(4, block, failure=3)
    assert host.rv_state() == 1 and host.sample() == b"\x5a" * 512
    for identity in ((0x20510510, 0, 256), (chip, 1, 256), (chip, 0, 128)):
        select()
        host.command(1, struct.pack(">II", 0, 256), bytes.fromhex("82 01 01 01"))
        host.command(2, 4)
        wire(3, wire_fail)
        # A second device, changed protection or a bad ESIG after setup
        # must not receive the previously authorised page.
        assert not host.exchange(b"RVCH", struct.pack("<IBH", *identity))
        for i in range(0, 256, 64):
            host.pipe(2, block[i:i+64])
        assert host.pipe(0x82) == ACK[:3] + b"\x03"
        host.command(2, 8, FAILED)
        host.command(13, 0xff)
        assert host.sample() == b"\x5a" * 512 and not (host.rv_state() & 6)
    print("PASS V205 two-wire handshake, page failure and changed target before EP02 data")


def check_flash_breakpoints(host):
    """Exercise both handshakes of WriteNonFullPage on the V203 GPIO target."""
    chip = 0x20310510
    base = 0x08000000
    ebreak = bytes.fromhex("73 00 10 00")
    compressed = bytes.fromhex("02 90")

    def select(protected=False):
        assert not host.exchange(b"RVCP", struct.pack("<IB", chip, protected))
        # Replacing a stopped target must not inherit the previous halt.
        assert host.rv_state() == 0
        host.command(13, 2, bytes.fromhex("82 0d 05 05 20 31 05 10"))
        assert host.rv_state() == 1

    def start(addr, length):
        host.command(10, struct.pack(">IB", addr, length), bytes.fromhex("82 0a 01 01"))

    def patch(addr, data, ok=True, declared=None):
        start(addr, len(data) if declared is None else declared)
        host.pipe(2, data)
        assert host.pipe(0x82) == ACK[:3] + bytes([2 if ok else 3])

    def read_reg(reg):
        host.dmi(0x17, 0x220000 | reg)
        assert not host.dmi(0x16) & 0x1700
        return host.dmi(4)

    host.command(10, struct.pack(">IB", base, 4), INVALID)  # no attached target
    select()
    code = bytes((j * 37 + 7) & 255 for j in range(512))
    host.send_image(4, code)
    host.command(13, 2, bytes.fromhex("82 0d 05 05 20 31 05 10"))
    assert host.sample() == code
    saved = [read_reg(r) for r in (0x1008, 0x1009, 0x7b1)]
    progbuf = [0xabcde000 + i for i in range(7)]
    for i, value in enumerate(progbuf):
        host.dmi(0x20 + i, value)
    host.dmi(4, 0x6235beef)
    for addr, trap in ((base + 6, compressed), (8, ebreak), (base + 254, ebreak)):
        offset = addr & 0xffff
        original = code[offset:offset + len(trap)]
        patch(addr, trap)
        assert host.sample() == code[:offset] + trap + code[offset + len(trap):]
        assert host.rv_state() == 1
        patch(addr, original)
        assert host.sample() == code and host.rv_state() == 1
        assert host.dmi(4) == 0x6235beef
        assert [host.dmi(0x20 + i) for i in range(7)] == progbuf
    assert [read_reg(r) for r in (0x1008, 0x1009, 0x7b1)] == saved
    print("PASS V203 EBREAK and C.EBREAK insert/remove, alias, two-page boundary, PC, s0/s1, DATA0 and PROGBUF")
    for addr in (base + 1, base + 65534, 0x1ffff800, 0x20000000, 0xfffffffe):
        patch(addr, ebreak, False)
    patch(base, b"\x11\x22", False)
    patch(base, ebreak, False, 2)
    patch(base, ebreak[:3], False)
    patch(base, ebreak, False, 0)
    host.dmi(0x18, 1)
    patch(base, ebreak, False)
    assert host.dmi(0x18) == 1
    host.dmi(0x18, 0)
    start(base, 4)
    host.command(2, 1, FAILED)  # no erase or nested patch while EP2 is owned
    host.command(10, struct.pack(">IB", base, 4), FAILED)
    host.command(13, 0xff)
    assert host.sample() == code and host.rv_state() == 1
    assert host.sample(65536 - 256, 512) == b"\x5a" * 512
    print("PASS V203 invalid patch, code bounds, odd address, conflicting request, autoexec and missing payload")
    select(True)
    patch(base, ebreak, False)
    host.command(13, 0xff)
    assert host.sample() == b"\x5a" * 512 and host.rv_state() == 1
    select()
    assert read_reg(0x7b1) == 0x08000100
    print("PASS replacing a halted virtual target resets hart and Flash controller state")
    host.dmi(0x10, 0x40000001)  # resumereq, without a detach or reset
    host.dmi(0x10, 1)
    assert host.rv_state() == 0
    patch(base, compressed, False)
    assert host.sample() == b"\x5a" * 512 and host.rv_state() == 0
    host.command(11, 2)
    assert host.rv_state(inject=True) == 1
    patch(base, compressed, False)
    host.command(13, 0xff)
    assert host.sample() == b"\x5a" * 512 and host.rv_state() == 1
    print("PASS V203 protected, running and injected page failure all returned 41 01 01 03, flash unchanged")


def exercise_utility(host):
    host.info(dap=True)
    check_arm(host, 4, 0x20004102, 628)
    check_arm(host, 8, 0x20310410, 476)
    host.pipe(2, bytes.fromhex("81 ff 01 52"))
    host.info()
    print("PASS two-way RV / LinkDAP switch, live USB descriptors, CMSIS-DAP and HID")
    host.attach()
    host.command(13, 9, bytes.fromhex("82 0d 01 ff"))
    assert host.power() == 0
    print("PASS LinkE simulated power commands, separate rails, disconnect shutdown and busy rejection")
    host.command(6, 4, bytes.fromhex("82 06 01 00"))
    host.command(0x11, 6, bytes.fromhex("00000100 12345678 90abcdef 77665544 30300514"))
    host.command(13, 0x17, bytes.fromhex("82 0d 01 05"))
    host.command(13, 4, bytes.fromhex("82 0d 01 02"))
    host.command(6, 1, bytes.fromhex("82 06 01 02"))
    host.command(6, 2, INVALID)
    host.command(6, bytes.fromhex("03 bf ff ff ff ff ff ff"), INVALID)
    host.command(10, 1, INVALID)
    assert host.sample() == b"\x5a" * 512
    check_work_area(host)
    prefix = bytes(range(239))
    host.send_image(4, prefix)
    assert host.sample() == prefix + b"\x5a" * (512 - len(prefix))
    print("PASS 239-byte RV write preserves all 17 non-erased trailing bytes and the next page")
    # The May 2023 vendor OpenOCD sends 4 KiB even when the region is
    # shorter. Its newer counterpart reads the ACK immediately instead.
    # Mix both hosts on the same connection. No discard buffer from the
    # preceding transfer can be allowed to swallow the next payload.
    for pad in (0, 3840, 64, 0):
        host.attach()
        host.command(1, struct.pack(">II", 0x08000000, 256), bytes.fromhex("82 01 01 01"))
        host.command(2, 7)
        block = bytes((pad // 64 + i) & 255 for i in range(256))
        for i in range(0, 256, 64):
            host.pipe(2, block[i:i+64])
        for _ in range(pad // 64):
            host.pipe(2, b"\xa6" * 64)
        assert host.pipe(0x82) == ACK
        host.command(2, 8)
        host.command(13, 0xff)
        assert host.sample() == block + b"\x5a" * 256
        assert host.sample(4096 - 512) == b"\x5a" * 512 and host.rv_state() == 0
    print("PASS WCH OpenOCD optional final 4 KiB padding, early ACK, partial padding and immediate reuse")
    host.attach()
    host.command(2, 1)
    assert host.sample() == host.sample(480 * 1024 - 512) == b"\xff" * 512
    print("PASS CH32V303 ID and ESIG, blocked option writes and IAP, simulated full erase")
    host.command(13, 2, bytes.fromhex("82 0d 05 06 30 30 05 14"))
    image = bytes((i * 17 + 3) & 255 for i in range(239))
    host.send_image(4, image)
    saved = host.sample()
    assert saved == image + b"\xff" * (512 - len(image))
    host.attach()
    host.send_image(3, image)
    assert host.sample() == saved
    host.attach()
    host.send_image(3, image[:-1] + bytes([image[-1] ^ 1]), failure=5)
    assert host.sample() == saved and host.rv_state() == 0
    print("PASS program and verify, separate read-only verify, last-byte mismatch and unchanged flash")
    host.attach()
    assert host.rv_state(inject=True) == 1
    host.send_image(4, bytes(512), failure=3)
    assert host.sample() == saved and host.rv_state() == 1
    print("PASS RV page failure drained the burst, returned error, locked flash, restored clock, kept core halted")
    host.attach()
    host.command(1, struct.pack(">II", 0x08000000, 512), bytes.fromhex("82 01 01 01"))
    host.command(2, 4)
    for i in range(0, 256, 64):
        host.pipe(2, saved[i:i+64])
    assert not host.exchange(b"WAIT", b"\x01")
    assert host.exchange(b"CDC\0", b"status\n").startswith(b"OK mode=wch active=idle")
    assert host.sample() == saved and host.rv_state() == 1
    print("PASS RV stalled EP2 transfer timed out, released pins and restored the controller")
    host.attach()
    host.expect_memory(0x08000000, image[:132])
    host.expect_memory(0x08000003, image[3:100])
    print("PASS RV ReadMemory big-endian words, aligned and unaligned, 64-byte boundary")
    host.command(2, 8)
    host.command(11, 1)
    host.command(13, 0xff)
    assert host.exchange(b"CDC\0", b"usb\n") in (
        b"OK usb=wch-native next=wch-native caps=0f\r\n",
        b"OK usb=wch-native next=wch-native caps=1f\r\n")
    for chip, family, kib in ((0x20310510, 5, 64), (0x2081051c, 5, 128), (0x30520518, 6, 128),
                              (0x30700518, 6, 480), (0x3170b518, 0x86, 480)):
        assert not host.exchange(b"RVCP", struct.pack("<I", chip))
        expected = bytes([0x82, 13, 5, family]) + chip.to_bytes(4, "big")
        host.command(13, 2, expected)
        host.command(1, struct.pack(">II", 0x08000000 + kib * 1024 - 256, 257),
                     bytes.fromhex("82 01 01 01"))
        host.command(2, 4, FAILED)
        if family == 0x86:
            # Early end of the V317 routine must still check the address range.
            host.command(2, 5)
            for _ in range(7):
                host.pipe(2, bytes(64))
            host.command(2, 7, FAILED)
        assert host.sample(kib * 1024 - 256, 256) == b"\x5a" * 256
        host.send_image(4, image)
        assert host.sample() == image + b"\x5a" * (512 - len(image))
        print(f"PASS {chip:08x} RV family, {kib} KiB boundary, program and verify with preserved tail")
    # A speed hint cannot make a V307 eligible for a V317 routine. Reject
    # neighbouring lengths too, including a short transfer then an overrun.
    bad_uploads = [(0x30700518, 6, n) for n in (440, 448)]
    bad_uploads += [(0x3170b518, 0x86, n) for n in (384, 439, 441, 447, 449, 511)]
    for chip, family, length in bad_uploads:
        assert not host.exchange(b"RVCP", struct.pack("<I", chip))
        host.command(13, 2, bytes([0x82, 13, 5, family]) + chip.to_bytes(4, "big"))
        host.command(12, b"\x86\x01", bytes.fromhex("82 0c 01 01"))
        host.command(1, struct.pack(">II", 0x08000000, 256), bytes.fromhex("82 01 01 01"))
        host.send_loader(length)
        if length == 511:
            host.pipe(2, bytes(2))
        host.command(2, 7, FAILED)
        assert host.sample() == b"\x5a" * 512
        host.command(13, 0xff)
    for length in (440, 448):
        for operation in (4, 3):
            host.command(13, 2, bytes.fromhex("82 0d 05 86 31 70 b5 18"))
            host.command(13, 0x17, bytes.fromhex("82 0d 01 00"))
            host.send_image(operation, image, loader_size=length)
            assert host.sample() == image + b"\x5a" * (512 - len(image))
    print("PASS V317 440/448/512-byte loader, verify, wrong chip, truncated loader and bounds rejection")
    check_v205(host)
    check_flash_breakpoints(host)
    print("PASS native utility protocol, unaligned read, reset, detach and console")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("executable", type=Path)
    parser.add_argument("--openocd", default="openocd")
    parser.add_argument("--arm-gdb")
    parser.add_argument("--wires-only", action="store_true")
    args = parser.parse_args()
    if not __debug__:
        parser.error("Python assertions must be enabled")
    with running([str(args.executable.resolve()), "-no-color"], "Virtual USB host on", start_timeout=140) as log:
        assert "PASS native RV cold start" in log
        print("PASS native RV cold start, passive query and HID recovery to multi")
        with connect(4441) as sock:
            sock.settimeout(30)
            exercise_management(Utility(sock))
        if not args.wires_only:
            openocd(args.openocd, "cmsis-dap", "swd", dpidr=0x1ba01477)
            print("PASS upstream OpenOCD on LinkDAP virtual USB, SWD DPIDR and MEM-AP RAM round trip")
            check_cortex_m(args.openocd)
            with connect(4441) as sock:
                host = Utility(sock)
                # One reset from the preceding GUI protocol test, two by OpenOCD.
                assert host.arm_state() == 6 and host.arm_sample() == b"\x5a" * 512
            inspect_arm(args.openocd)
            check_multi_arm(args.openocd)
            if args.arm_gdb:
                debug_arm(args.openocd, args.arm_gdb)
        with connect(4441) as sock:
            sock.settimeout(PAGE_TIMEOUT)
            exercise_utility(Utility(sock))


if __name__ == "__main__":
    main()
