#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Check WCH-LinkE images offline. Only --update-stock writes to an IAP device.

A vendor IAP device does not report the board or its serial number. First identify the
running RV adapter, then manually replug that board in the same USB port. A Multi-Probe slot is offline only.
Source references, release identifiers and limitations are in docs/protocol.md.
"""
import argparse
import configparser
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import re
import struct
import subprocess
import sys
import time

import probe_usb
import wch_info

BOARD = "WCH-LinkE-R0-1v3"
APP = "FIRMWARE_CH32V305.bin"
FULL = "WCH-LinkE-APP-IAP.bin"
BOOT = 8192
BASE = 0x08000000 + BOOT
LIMIT = 119 * 1024
TIMEOUT = 5000
IAP = (0x4348, 0x55e0)
# Match both raw descriptors from the two checked packages, not just PID 55e0.
DEVICES = {bytes.fromhex("12011001ff8055084843e055" + rev + "00000001")
           for rev in ("0001", "0102")}
CONFIG = bytes.fromhex("09022e000101008032 0904000004ff805500 "
                       "07058202400000 07050202400000 07058102400000 07050102400000")
# Raw minor version, observed sizes and SHA256 from Studio, also checked
# against ch32rv crates/target/generated/link_firmware.csv. Never fetch a blob.
RELEASES = {
    23: (99388, "acff78ad06feea305f341081c7ba166f9b4e90028dcfda0b11dde58624201e3b",
         "0574b481202829b5498d09ceb2d95790f21a731765d61bda270d6a1a56a6d535"),
    24: (102700, "5c6c9705669de051cd62b94be938353baab2a4b4b1b56259008552a1824d9634",
         "fed89da4d178dd7b3ae8f5d0a56ed999df4e2429874d023780271e1871331237"),
}


def digest(data):
    return hashlib.sha256(data).hexdigest()


def read_binary(path, limit):
    if not path.is_file() or not 512 <= path.stat().st_size <= limit:
        raise ValueError(f"missing file or invalid size for {path.name}")
    with path.open("rb") as f:
        data = f.read(limit + 1)
    if not 512 <= len(data) <= limit:
        raise ValueError(f"invalid size for {path.name}")
    return data


def stock_image(folder):
    data = read_binary(folder / APP, LIMIT)
    full = read_binary(folder / FULL, BOOT + LIMIT)
    if data != full[BOOT:]:
        raise ValueError("not a matching WCH-LinkE application and full image pair")
    key = (len(data), digest(data), digest(full))
    minor = next((k for k, v in RELEASES.items() if v == key), None)
    if minor is None:
        raise ValueError("unrecognized LinkE release or SHA256 mismatch, use an intact Studio package")
    cfg = configparser.ConfigParser(interpolation=None)
    with (folder / "wchlink.wcfg").open(encoding="utf-8-sig") as f:
        cfg.read_file(f)
    if (cfg.get("WCHLINK", "LinkName") != "Default" or
            cfg.getint("Default", "CH32V307Ver") != 20 + minor):
        raise ValueError("wchlink.wcfg does not select the matching LinkE version")
    return data, minor


def jump(insn):
    if insn & 0xfff != 0x6f:
        raise ValueError("expected jal x0 at LinkE slot entry")
    return ((insn >> 21 & 0x3ff) << 1 | (insn >> 20 & 1) << 11 |
            insn & 0xff000) - (insn >> 31 << 20)


def slot_image(path):
    if path.name != "linke-slot.bin":
        raise ValueError("select the experimental linke-slot.bin with its exported JSON")
    data = read_binary(path, LIMIT)
    record = json.loads(path.with_suffix(".json").read_text(encoding="utf-8"))
    board = "wch_linke/ch32v305"
    if (not isinstance(record, dict) or record.get("board") != board
            or record.get("mode") != "wch-native" or record.get("placement") != "slot"
            or record.get("address") != f"0x{BASE:08x}" or record.get("bytes") != len(data)
            or not isinstance(record.get("sha256"), dict)
            or record["sha256"].get(path.name) != digest(data)
            or f"[multi_probe {board} slot]".encode() not in data):
        raise ValueError("slot marker or SHA256 metadata does not match this image")
    first, nop, third, *vectors = struct.unpack_from("<106I", data)
    trampoline = 12 + 103 * 4
    start = 8 + jump(third)
    lui, jr = struct.unpack_from("<II", data, trampoline)
    target = (lui & ~4095) + (struct.unpack("<i", struct.pack("<I", jr))[0] >> 20)
    if (jump(first) != trampoline or nop != 0x13 or lui & 4095 != 0x2b7
            or jr & 0xfffff != 0x28067 or target != BASE + start
            or not trampoline + 8 <= start < len(data) - 4
            or any(v & 1 or not BASE + start <= v < BASE + len(data) for v in vectors)):
        raise ValueError("invalid slot startup instructions or interrupt vector")
    return data


def frames(data):
    """The wire offset wraps. The stream position and pass length never wrap."""
    if not isinstance(data, bytes) or not 0 < len(data) <= LIMIT:
        raise ValueError("invalid application size or type")
    yield bytes.fromhex("81020000")
    for cmd in (0x80, 0x82):
        for offset in range(0, len(data), 60):
            chunk = data[offset:offset + 60]
            yield struct.pack("<BBH", cmd, len(chunk), offset & 0xffff) + chunk
    yield bytes.fromhex("83020000")


def transfer(device, data):
    """On any error stop immediately. No retry, no END after a failed verify."""
    for number, packet in enumerate(frames(data)):
        phase = f"IAP 0x{packet[0]:02x} frame {number}"
        if device.write(packet) != len(packet):
            raise OSError(f"{phase} short write")
        if packet[0] != 0x83 and device.read() != b"\x00\x00":
            raise OSError(f"{phase} invalid acknowledgement")


def check_descriptors(device, config):
    if device not in DEVICES or config != CONFIG:
        raise ValueError("unexpected USB descriptors, refusing to start IAP")


def windows_location(instance):
    """CM_DRP_LOCATION_PATHS from the parent device. Never log a serial number."""
    import ctypes as c
    from ctypes import wintypes as w
    cfg = c.WinDLL("cfgmgr32.dll", winmode=0x800)
    ptr = c.POINTER(w.ULONG)
    locate = cfg.CM_Locate_DevNodeW
    locate.argtypes = [ptr, w.LPCWSTR, w.ULONG]
    get = cfg.CM_Get_DevNode_Registry_PropertyW
    get.argtypes = [w.ULONG, w.ULONG, ptr, c.c_void_p, ptr, w.ULONG]
    buf = c.create_unicode_buffer(4096)
    node, kind, size = w.ULONG(), w.ULONG(), w.ULONG(c.sizeof(buf))
    if (locate(c.byref(node), instance, 0) or
            get(node, 0x24, c.byref(kind), buf, c.byref(size), 0) or
            kind.value != 7 or not buf.value):
        raise OSError("cannot identify the physical USB port")
    return buf.value


def attached():
    """Count only parent devices. Other WCH probes or ISP loaders are ambiguous."""
    found = []
    if os.name == "nt":
        for path in probe_usb.windows_ids():
            match = re.fullmatch(r"USB\\VID_([a-f0-9]{4})&PID_([a-f0-9]{4})\\([^\\]+)", path, re.I)
            if match:
                ids = int(match[1], 16), int(match[2], 16)
                if ids[1] == 0x55e0 or ids in (probe_usb.WCH_RV, probe_usb.WCH_DAP):
                    found.append((ids, windows_location(path), match[3]))
    else:
        for ids in (IAP, (0x1a86, 0x55e0), probe_usb.WCH_RV, probe_usb.WCH_DAP):
            for dev in probe_usb.devices(*ids):
                if not dev.bus or not dev.port_numbers:
                    raise OSError("cannot identify the physical USB port")
                found.append((ids, (dev.bus, tuple(dev.port_numbers)), dev))
    if len(found) > 1:
        raise ValueError("disconnect other WCH probes and ISP devices before updating")
    return found[0] if found else None


def at_port(ids, port):
    entry = attached()
    if not entry or entry[:2] != (ids, port):
        raise ValueError("USB identity or port changed")
    return entry[2]


def check_linke(reply, *, dap=False):
    wch_info.describe(reply, linkdap=dap)
    if reply[5] not in (2, 0x12) or reply[3] != 2 or not 0 < reply[4] < 32:
        raise ValueError("expected a stock CH32V305 WCH-LinkE version reply")
    return reply[4]


def wait_for_port(port, expected_ids, timeout):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            entry = attached()
        except OSError:
            # A present child may outlive its parent during enumeration.
            # Only retry the read-only scan. Identity errors stay terminal.
            time.sleep(0.25)
            continue
        if entry:
            ids, location, _ = entry
            if location != port:
                raise ValueError("probe appeared on a different USB port")
            if ids in expected_ids:
                return ids
            if ids not in (probe_usb.WCH_RV, IAP):
                raise ValueError("unexpected probe or ISP mode on this USB port")
        time.sleep(0.25)
    raise TimeoutError("timed out waiting for probe re-enumeration")


def query_at(ids, port):
    """Refuse the extra management interfaces of our own compatibility builds."""
    if ids not in (probe_usb.WCH_RV, probe_usb.WCH_DAP):
        raise ValueError("expected the debug interface, not a bootloader")
    value = at_port(ids, port)
    serial = None
    if os.name == "nt":
        prefix = f"USB\\VID_{ids[0]:04X}&PID_{ids[1]:04X}&MI_"
        if any(path.upper().startswith((prefix + "03", prefix + "05"))
               for path in probe_usb.windows_ids()):
            raise ValueError("management CDC/HID present, refusing a Multi-Probe compatibility device")
        serial = value
    else:
        # Read a configuration descriptor only. Never set a configuration,
        # detach a kernel driver or claim a HID interface to identify a probe.
        cfg = value[0]
        if cfg.bNumInterfaces > 3 or any(i.bInterfaceNumber in (3, 5) for i in cfg):
            raise ValueError("management CDC/HID present, refusing a Multi-Probe compatibility device")
        serial = value.serial_number or None
    if os.name == "nt" and ids == probe_usb.WCH_RV:
        reply = wch_info.windows_query(serial)
    else:
        reply = wch_info.libusb_query(*ids, expected_serial=serial)
    after = at_port(ids, port)
    if os.name == "nt":
        changed = after.casefold() != value.casefold()
    else:
        changed = after.address != value.address or (serial and after.serial_number != serial)
    if changed:
        raise ValueError("probe changed during version query")
    return check_linke(reply, dap=ids == probe_usb.WCH_DAP)


def update_stock(data, minor):
    if (len(data), digest(data)) != RELEASES[minor][:2]:
        raise ValueError("expected a verified vendor application")
    entry = attached()
    if not entry or entry[0] != probe_usb.WCH_RV:
        raise ValueError("start with one stock LinkE in RV mode, not an unidentified IAP device")
    port = entry[1]
    current = query_at(probe_usb.WCH_RV, port)
    if current >= minor:
        raise ValueError(f"LinkE 2.{current} is already at or above 2.{minor}")
    print(f"Stock update 2.{current} -> 2.{minor}. Within 90 s, reconnect the same probe to the same port "
          "while holding its IAP button. Release on blue blink. Do not exchange probes.", flush=True)
    wait_for_port(port, (IAP,), 90)
    with (windows_iap(port) if os.name == "nt" else libusb_iap(port)) as device:
        print("Updating the stock LinkE application. Keep USB power connected.", flush=True)
        transfer(device, data)
    print("Write and verify acknowledged, END sent. Checking re-enumeration.", flush=True)
    ids = wait_for_port(port, (probe_usb.WCH_RV, probe_usb.WCH_DAP), 20)
    # The CDC interface can appear before the debug driver is ready.
    for attempt in range(4):
        try:
            version = query_at(ids, port)
            break
        except (OSError, RuntimeError, subprocess.SubprocessError):
            if attempt == 3:
                raise
            time.sleep(1)
    if version != minor:
        raise ValueError("device returned with a different firmware version")
    print(f"LinkE 2.{version} is running on the original USB port.")


class CH375:
    """WCH's system driver. No index scan or driver changes."""

    def __init__(self):
        import ctypes as c
        self.c = c
        dll = c.WinDLL("CH375DLL64.dll" if c.sizeof(c.c_void_p) == 8 else "CH375DLL.dll", winmode=0x800)
        ul, buf, size = c.c_uint32, c.c_void_p, c.POINTER(c.c_uint32)
        for name, result, params in (
                ("OpenDevice", buf, [ul]), ("CloseDevice", None, [ul]),
                ("SetTimeout", c.c_int, [ul, ul, ul]),
                ("GetDeviceDescr", c.c_int, [ul, buf, size]),
                ("GetConfigDescr", c.c_int, [ul, buf, size]),
                ("ReadEndP", c.c_int, [ul, ul, buf, size]),
                ("WriteEndP", c.c_int, [ul, ul, buf, size])):
            func = getattr(dll, "CH375" + name)
            func.restype, func.argtypes = result, params
        self.dll = dll

    def receive(self, function, *args):
        size = self.c.c_uint32(64 if args else 512)
        buf = self.c.create_string_buffer(size.value)
        if not function(0, *args, buf, self.c.byref(size)) or size.value > len(buf):
            raise OSError("CH375 USB read failed")
        return buf.raw[:size.value]

    def read(self):
        return self.receive(self.dll.CH375ReadEndP, 2)

    def write(self, data):
        size = self.c.c_uint32(len(data))
        buf = self.c.create_string_buffer(data, size.value)
        if not self.dll.CH375WriteEndP(0, 2, buf, self.c.byref(size)):
            raise OSError("CH375 USB write failed")
        return size.value


@contextmanager
def windows_iap(location):
    at_port(IAP, location)
    port = CH375()
    handle = port.dll.CH375OpenDevice(0)
    if handle in (None, 0, port.c.c_void_p(-1).value, 0xffffffff):
        raise OSError("CH375 cannot open device 0, check the installed WCH driver")
    try:
        if not port.dll.CH375SetTimeout(0, TIMEOUT, TIMEOUT):
            raise OSError("cannot set the CH375 timeout")
        check_descriptors(port.receive(port.dll.CH375GetDeviceDescr),
                          port.receive(port.dll.CH375GetConfigDescr))
        at_port(IAP, location)
        yield port
    finally:
        port.dll.CH375CloseDevice(0)


class LibUSB:
    def __init__(self, dev):
        self.dev = dev

    def write(self, data):
        return self.dev.write(2, data, timeout=TIMEOUT)

    def read(self):
        return bytes(self.dev.read(0x82, 64, timeout=TIMEOUT))


@contextmanager
def libusb_iap(location):
    dev = at_port(IAP, location)
    import usb.util
    try:
        # GET_DESCRIPTOR only. Never detach a kernel driver or change configuration.
        check_descriptors(bytes(dev.ctrl_transfer(0x80, 6, 0x100, 0, 18, timeout=TIMEOUT)),
                          bytes(dev.ctrl_transfer(0x80, 6, 0x200, 0, 255, timeout=TIMEOUT)))
        if dev.get_active_configuration().bConfigurationValue != 1:
            raise ValueError("IAP configuration 1 is not active")
        usb.util.claim_interface(dev, 0)
        at_port(IAP, location)
        yield LibUSB(dev)
    finally:
        usb.util.dispose_resources(dev)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    image = parser.add_mutually_exclusive_group(required=True)
    image.add_argument("--firmware-dir", type=Path, help="stock Firmware_Link directory, read-only by default")
    image.add_argument("--slot", type=Path, help="check exported linke-slot.bin offline, never written")
    parser.add_argument("--update-stock", action="store_true", help="overwrite the stock probe application via USB IAP")
    parser.add_argument("--confirm-board", help="confirm the silkscreen and CH32V305FBP6, expected " + BOARD)
    parser.add_argument("--confirm-sha256", help="full application SHA256 from the offline check")
    args = parser.parse_args(argv)
    if args.update_stock and args.slot:
        parser.error("linke-slot is an offline experiment, no stock bootloader compatibility established")
    if not args.update_stock and (args.confirm_board or args.confirm_sha256):
        parser.error("confirmation options require --update-stock")
    if args.slot:
        data = slot_image(args.slot)
        print("Experimental LinkE slot, bootloader handoff untested, offline only")
    else:
        data, minor = stock_image(args.firmware_dir)
        print(f"Stock WCH-LinkE CH32V305 2.{minor} (V3.{minor - 16}), matching {BOOT} byte prefix in full image")
    count = sum(1 for _ in frames(data))
    print(f"0x{BASE:08x}, {len(data)} application bytes, SHA256 {digest(data)}")
    print(f"IAP plan {count} frames including {(count - 2) // 2} writes and as many verifies")
    if not args.update_stock:
        print("Offline only. No USB device opened.")
        return
    if args.confirm_board != BOARD or args.confirm_sha256 != digest(data):
        parser.error("stock update requires exact --confirm-board and --confirm-sha256")
    update_stock(data, minor)


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, RuntimeError, configparser.Error, AttributeError, subprocess.SubprocessError) as err:
        sys.exit(f"LinkE IAP stopped: {err}")
