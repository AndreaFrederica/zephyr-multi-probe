#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Manage the protocol and USB identity on a Multi-Probe -full or -native image."""
import argparse
import contextlib
import os
from pathlib import Path
import re
import subprocess
import sys
import time

VID = 0x2fe3
# USB PID -> (console control interface, HID interface). Never send commands
# to MI_01 of a device with a target UART, even if Windows assigns it first.
LAYOUTS = {0x0206: (3, 5), 0x0207: (1, 3)}
LINK_IDS = {(0x1a86, 0x8010): 1, (0x1a86, 0x8012): 2}
FTDI = (0x0403, 0x6010)
COMPAT_IDS = {**LINK_IDS, FTDI: 4}
USB_LAYOUTS = {(VID, pid): layout for pid, layout in LAYOUTS.items()}
USB_LAYOUTS.update({key: (3, 5) for key in LINK_IDS})
USB_LAYOUTS[FTDI] = (3, 2)
IDENTITIES = ("multi", "wch-native", "linkdap", "maintenance", "vivado")
USB_ID = 2
WIRE_ID = 3
WIRES = ("swio", "rvswd")
PAGE, USAGE = 0xff31, 1
MODES = ("openocd", "swd", "jtag", "rvswd", "wch")
REPORT_ID, LENGTH = 1, 16
HEADER = bytes([REPORT_ID]) + b"MP\x01"


def parse_status(raw):
    msg = bytes(raw)
    if (len(msg) != LENGTH or msg[:4] != HEADER or any(msg[9:]) or
            msg[4] >= len(MODES) or msg[5] >= len(MODES) or msg[6] > 2 or
            not valid_caps(msg[4], msg[5], msg[8])):
        raise ValueError(f"unrecognized Multi-Probe status report {msg.hex()}")
    return msg


def valid_caps(mode, active, flags):
    return (0 < flags <= 0x1f and flags & (1 << mode) and
            (not active or (flags & (1 << active) and mode in (0, active))))


def describe(report):
    active = MODES[report[5]] if report[5] else "idle"
    return f"OK mode={MODES[report[4]]} active={active} caps={report[8]:02x}"


def control(feature, mode):
    # Read and validate the protocol signature before issuing any SET_REPORT.
    report = parse_status(feature.read())
    if mode is not None:
        index = MODES.index(mode)
        if not report[8] & (1 << index):
            raise ValueError(f"{mode} is not available on this port")
        sequence = (report[7] + 1) & 0xff
        request = (HEADER + bytes([1, index, sequence])).ljust(LENGTH, b"\0")
        feature.write(request)
        report = parse_status(feature.read())
        if report[7] != sequence:
            raise RuntimeError("stale HID reply or concurrent control client")
        if report[6] == 1:
            raise RuntimeError("ERR busy, end the active debug session before changing modes")
        if report[6] or report[4] != index:
            raise RuntimeError("requested mode was not applied")
    return describe(report)


def exchange(port, command):
    data = (command + "\r\n").encode("ascii")
    if port.write(data) != len(data):
        raise OSError("short console write")
    line = port.read_until(b"\n", 128)
    if not line.endswith(b"\n"):
        raise TimeoutError("no complete console reply, check the management COM port")
    text = line.rstrip(b"\r\n").decode("ascii")
    if text.startswith("ERR "):
        raise RuntimeError(text)
    return text


def console_exchange(port, mode):
    def status():
        reply = exchange(port, "status")
        fields = re.fullmatch(r"OK mode=([a-z]+) active=([a-z]+) caps=([a-f0-9]{2})", reply)
        if (not fields or fields[1] not in MODES or fields[2] not in (*MODES[1:], "idle") or
                not valid_caps(MODES.index(fields[1]), 0 if fields[2] == "idle" else MODES.index(fields[2]),
                               int(fields[3], 16))):
            raise ValueError(f"unexpected control port reply {reply!r}")
        return reply

    before = status()
    if mode is None:
        return before
    if not int(before[-2:], 16) & (1 << MODES.index(mode)):
        raise ValueError(f"{mode} is not available on this port")
    if exchange(port, "mode " + mode) != "OK mode=" + mode:
        raise RuntimeError("unexpected mode acknowledgement")
    after = status()
    if not after.startswith(f"OK mode={mode} "):
        raise RuntimeError("mode changed by another client")
    return after


def wire_request(dev, name=None, *, cdc=False):
    """Select the RISC-V electrical interface, independently of the USB identity."""
    def status():
        if cdc:
            line = exchange(dev, "wire")
            match = re.fullmatch(r"OK wire=(swio|rvswd) caps=03", line)
            if not match:
                raise ValueError(f"unexpected wire console reply {line!r}")
            return match[1], 0, 0, 0
        try:
            report = bytes(dev.read(WIRE_ID))
        except OSError as exc:
            raise ValueError("cannot read wire report, check for a switchable -swio build") from exc
        if (len(report) != LENGTH or report[:4] != b"\x03MP\x01" or any(report[9:]) or
                report[4] >= len(WIRES) or report[5] > 1 or report[6] > 2 or report[8] != 3):
            raise ValueError("missing or invalid Multi-Probe wire report, check for a -swio build")
        return WIRES[report[4]], report[5], report[6], report[7]

    if cdc:
        console_exchange(dev, None)
    else:
        parse_status(dev.read())
    current, busy, _, seq = status()
    if name is None or current == name:
        return current
    index = WIRES.index(name)
    if busy:
        raise RuntimeError("ERR busy, disconnect the active debug session before changing wires")
    if cdc:
        if exchange(dev, "wire " + name) != "OK wire=" + name:
            raise RuntimeError("unexpected wire acknowledgement")
    else:
        seq = (seq + 1) & 0xff
        dev.write((b"\x03MP\x01" + bytes([1, index, seq])).ljust(LENGTH, b"\0"))
    new, _, result, ack = status()
    if seq != ack:
        raise RuntimeError("stale wire acknowledgement")
    if result == 1:
        raise RuntimeError("ERR busy, disconnect the active debug session before changing wires")
    if result or new != name:
        raise RuntimeError("requested wire setting was not applied")
    return new


def usb_status(dev, *, cdc=False):
    """Return (current, requested, capabilities, result, sequence)."""
    if cdc:
        line = exchange(dev, "usb")
        fields = re.fullmatch(r"OK usb=([a-z-]+) next=([a-z-]+) caps=([a-f0-9]{2})", line)
        if not fields or fields[1] not in IDENTITIES or fields[2] not in IDENTITIES:
            raise ValueError(f"unexpected USB console reply {line!r}")
        current, requested = IDENTITIES.index(fields[1]), IDENTITIES.index(fields[2])
        mask, result, seq = int(fields[3], 16), 0, 0
    else:
        raw = bytes(dev.read(USB_ID))
        if len(raw) != LENGTH or raw[:4] != b"\x02MP\x01" or any(raw[9:]):
            raise ValueError("missing Multi-Probe USB identity report, check the firmware version")
        current, requested, result, seq, mask = raw[4:9]
    if (mask not in (9, 15, 31) or result > 2 or not mask & (1 << current) or
            not mask & (1 << requested)):
        raise ValueError("invalid USB identity or capability mask")
    return current, requested, mask, result, seq


def usb_request(dev, name=None, *, cdc=False):
    if not cdc:
        parse_status(dev.read())
    else:
        console_exchange(dev, None)
    current, requested, mask, _, seq = usb_status(dev, cdc=cdc)
    if name is None:
        return current, requested, mask
    index = IDENTITIES.index(name)
    if not mask & (1 << index):
        raise ValueError(f"{name} unavailable on this board or endpoint layout")
    if current != requested:
        raise RuntimeError("USB identity change already pending")
    if current == index:
        return current, current, mask
    if cdc:
        if exchange(dev, "usb " + name) != "OK next=" + name:
            raise RuntimeError("unexpected USB identity acknowledgement")
    else:
        seq = (seq + 1) & 0xff
        dev.write((b"\x02MP\x01" + bytes([1, index, seq])).ljust(LENGTH, b"\0"))
        old, new, flags, result, ack = usb_status(dev)
        if ack != seq or old != current or flags != mask:
            raise RuntimeError("stale USB identity acknowledgement")
        if result == 1:
            raise RuntimeError("ERR busy, end the active session before changing USB identity")
        if result or new != index:
            raise RuntimeError("USB identity was not accepted")
    return current, index, mask


def path_ids(path):
    for (vid, pid), (_, iface) in USB_LAYOUTS.items():
        if re.match(rf"^\\\\\?\\hid#vid_{vid:04x}&pid_{pid:04x}&mi_{iface:02x}(?:&|#)", path, re.I):
            return vid, pid
    return None


def control_path(path):
    return path_ids(path) is not None


def win_hid_paths(accept=control_path):
    """Enumerate only the selected HID collection through Windows Configuration Manager."""
    import ctypes as c
    from ctypes import wintypes as w
    hid = c.WinDLL("hid.dll", winmode=0x800)
    cfg = c.WinDLL("cfgmgr32.dll", winmode=0x800)
    guid = (c.c_ubyte * 16)()
    hid.HidD_GetHidGuid.argtypes = [c.c_void_p]
    hid.HidD_GetHidGuid.restype = None
    hid.HidD_GetHidGuid(guid)
    size = w.ULONG()
    size_fn = cfg.CM_Get_Device_Interface_List_SizeW
    size_fn.argtypes = [c.POINTER(w.ULONG), c.c_void_p, w.LPCWSTR, w.ULONG]
    read = cfg.CM_Get_Device_Interface_ListW
    read.argtypes = [c.c_void_p, w.LPCWSTR, w.LPWSTR, w.ULONG, w.ULONG]
    for _ in range(3):
        if size_fn(c.byref(size), guid, None, 0) or not 1 <= size.value <= 2**22:
            raise OSError("could not enumerate present HID interfaces")
        paths = c.create_unicode_buffer(size.value)
        code = read(guid, None, paths, size, 0)
        if code == 0:
            break
        if code != 0x1A:  # CR_BUFFER_SMALL, device set changed
            raise OSError(f"HID enumeration failed (0x{code:x})")
    else:
        raise OSError("device list kept changing")
    return [p for p in paths[:].split("\0") if accept(p)]


class WinFeature:
    def __init__(self, path, *, metadata_only=False, length=LENGTH):
        self.length = length
        self.ids = path_ids(path)
        import ctypes as c
        from ctypes import wintypes as w
        self.hid = c.WinDLL("hid.dll", winmode=0x800, use_last_error=True)
        kernel = c.WinDLL("kernel32.dll", winmode=0x800, use_last_error=True)
        self.close_handle = kernel.CloseHandle
        self.close_handle.argtypes = [w.HANDLE]
        create = kernel.CreateFileW
        create.argtypes = [w.LPCWSTR, w.DWORD, w.DWORD, c.c_void_p, w.DWORD, w.DWORD, w.HANDLE]
        create.restype = w.HANDLE
        self.handle = create(path, 0 if metadata_only else 0xc0000000, 3, None, 3, 0, None)
        if self.handle == c.c_void_p(-1).value:
            raise c.WinError(c.get_last_error())
        try:
            for name in ("HidD_GetFeature", "HidD_SetFeature", "HidD_GetSerialNumberString"):
                fn = getattr(self.hid, name)
                fn.argtypes = [w.HANDLE, c.c_void_p, w.ULONG]
                fn.restype = c.c_ubyte
            serial = c.create_unicode_buffer(128)
            if not self.hid.HidD_GetSerialNumberString(self.handle, serial, c.sizeof(serial)):
                raise c.WinError(c.get_last_error())
            self.serial = serial.value
        except BaseException:
            self.close()
            raise

    def read(self, report_id=REPORT_ID):
        import ctypes as c
        data = (c.c_ubyte * self.length)(report_id)
        if not self.hid.HidD_GetFeature(self.handle, data, self.length):
            raise c.WinError(c.get_last_error())
        return bytes(data)

    def write(self, msg):
        import ctypes as c
        if len(msg) != self.length:
            raise ValueError("wrong HID report size")
        data = (c.c_ubyte * self.length).from_buffer_copy(msg)
        if not self.hid.HidD_SetFeature(self.handle, data, self.length):
            raise c.WinError(c.get_last_error())

    def close(self):
        self.close_handle(self.handle)


class HidApiFeature:
    def __init__(self, item, *, length=LENGTH):
        import hid
        self.length = length
        self.ids = item["vendor_id"], item["product_id"]
        self.serial = item.get("serial_number") or ""
        self.device = hid.device()
        self.device.open_path(item["path"])

    def read(self, report_id=REPORT_ID):
        return self.device.get_feature_report(report_id, self.length)

    def write(self, msg):
        if len(msg) != self.length:
            raise ValueError("wrong HID report size")
        if self.device.send_feature_report(msg) != len(msg):
            raise OSError("short HID write")

    def close(self):
        self.device.close()


def hid_features(stack):
    if os.name == "nt":
        ports = (WinFeature(path) for path in win_hid_paths())
    else:
        try:
            import hid
        except ImportError as exc:
            raise RuntimeError("install hidapi for HID or use --port for the CDC console") from exc
        ports = (HidApiFeature(item) for (vid, pid), (_, iface) in USB_LAYOUTS.items()
                 for item in hid.enumerate(vid, pid)
                 if item.get("interface_number", -1) in (iface, -1) and
                 ((item.get("usage_page"), item.get("usage")) == (PAGE, USAGE)
                  or (item.get("interface_number") == iface and not item.get("usage_page"))))
    found = []
    for port in ports:
        stack.enter_context(contextlib.closing(port))
        if port.ids in COMPAT_IDS:
            try:
                # No write to either interface on a stock probe, even if a
                # future firmware adds another HID collection.
                parse_status(port.read())
                if not port.serial or usb_status(port)[0] != COMPAT_IDS[port.ids]:
                    continue
            except (ValueError, OSError):
                continue
        found.append(port)
    return found


def management_port(port, verified=()):
    # pyserial emits :x.3 on Windows and :1.3 on Linux. Fail closed if a
    # backend drops interface metadata: never probe the target UART by text.
    key = port.vid, port.pid
    if key not in USB_LAYOUTS or port.interface == "Target UART":
        return False
    match = re.search(r":(?:x|[0-9]+)[.]([0-9]+)$", port.location or "")
    if key in COMPAT_IDS:
        sn = getattr(port, "serial_number", None)
        return bool(sn and match and match[1] == "3" and (key, sn.casefold()) in verified)
    return match[1] == str(USB_LAYOUTS[key][0]) if match else port.interface == "Multi-Probe Console"


def console_ports():
    try:
        from serial.tools.list_ports import comports
    except ImportError as exc:
        raise RuntimeError("CDC requires pyserial, use the Windows kit or python -m pip install pyserial") from exc
    candidates = list(comports())
    verified = set()
    if any((p.vid, p.pid) in COMPAT_IDS and re.search(r":(?:x|[0-9]+)\.3$", p.location or "")
           for p in candidates):
        with contextlib.ExitStack() as stack:
            verified = {(f.ids, f.serial.casefold()) for f in hid_features(stack) if f.ids in COMPAT_IDS}
    return [p for p in candidates if management_port(p, verified)]


def selftest(feature, port):
    """Cross-check the two management interfaces without opening the debug port."""
    initial = parse_status(feature.read())
    original = MODES[initial[4]]
    if initial[5]:
        raise RuntimeError("ERR busy, end the debug session before selftest")
    if console_exchange(port, None) != describe(initial):
        raise RuntimeError("HID and CDC disagree before selftest")
    modes = [name for i, name in enumerate(MODES) if initial[8] & (1 << i)]
    try:
        for setter, writer, getter, reader in ((control, feature, console_exchange, port),
                                               (console_exchange, port, control, feature)):
            for name in modes:
                expected = f"OK mode={name} active=idle caps={initial[8]:02x}"
                if setter(writer, name) != expected or getter(reader, None) != expected:
                    raise RuntimeError(f"HID/CDC mismatch for {name}")
    finally:
        # Restore the previous policy even on timeout, interruption or a bad reply.
        try:
            restored = control(feature, original)
        except (OSError, ValueError, RuntimeError):
            restored = console_exchange(port, original)
        if restored != describe(initial) or console_exchange(port, None) != restored:
            raise RuntimeError(f"could not confirm restoration of {original}, check status")
    return f"PASS HID and CDC cross-read {len(modes)} modes and restored {original}"


def paired_console(feature, requested):
    if not feature.serial:
        raise ValueError("selftest requires a unique USB serial number on the probe")
    ports = [p for p in console_ports()
             if (p.serial_number or "").casefold() == feature.serial.casefold()
             and (requested in (None, "auto") or p.device.casefold() == requested.casefold())]
    if len(ports) != 1:
        raise ValueError(f"expected one management CDC with the same serial number, found {len(ports)}")
    return ports[0].device


def cable_id(sn):
    """Six-character Xilinx EEPROM ID derived from the full probe serial."""
    value = 2166136261
    for c in sn.lower().encode("ascii"):
        value = ((value ^ c) * 16777619) & 0xffffffff
    return f"{value & 0xffffff:06X}"


def serial_matches(dev, sn, cdc=False):
    actual = (dev.serial_number if cdc else dev.serial) or ""
    if not sn or not actual:
        return False
    if actual.casefold() == sn.casefold():
        return True
    ids = (dev.vid, dev.pid) if cdc else dev.ids
    # Only map the compact ID across an FTDI transition. Ambiguous matches
    # are rejected by the caller before any SET_REPORT or CDC write.
    if ids == FTDI:
        return actual.upper() == cable_id(sn)
    return bool(re.fullmatch(r"[0-9a-fA-F]{6}", sn) and cable_id(actual) == sn.upper())


@contextlib.contextmanager
def matching_device(sn, cdc=False):
    with contextlib.ExitStack() as stack:
        devices = console_ports() if cdc else hid_features(stack)
        found = [dev for dev in devices if serial_matches(dev, sn, cdc)]
        if len(found) != 1:
            raise ValueError(f"expected one control port with matching serial, found {len(found)}")
        if cdc:
            import serial
            port = found[0]
            yield stack.enter_context(serial.Serial(port.device, 115200, timeout=1, write_timeout=1)), \
                (port.vid, port.pid)
        else:
            yield found[0], found[0].ids


def usb_wait(sn, expected, *, cdc=False, timeout=15):
    """Wait for the same probe. None accepts any stable, matching identity for recovery."""
    deadline = time.monotonic() + timeout
    reason = "not present"
    while time.monotonic() < deadline:
        time.sleep(0.2)
        try:
            with matching_device(sn, cdc) as (dev, ids):
                current, requested, mask = usb_request(dev, cdc=cdc)
                matched = (COMPAT_IDS.get(ids) == current if current in COMPAT_IDS.values()
                           else ids in USB_LAYOUTS and ids[0] == VID)
                if matched and current == requested and expected in (None, current):
                    return mask
                reason = f"still seeing {IDENTITIES[current]}"
        except (OSError, ValueError, RuntimeError) as exc:
            reason = str(exc)
    target = IDENTITIES[expected] if expected is not None else "a stable USB identity"
    raise TimeoutError(f"could not confirm {target} after re-enumeration ({reason})")


def change_usb(sn, name, *, cdc=False):
    if not sn:
        raise ValueError("USB changes require a unique serial number to find the same probe again")
    with matching_device(sn, cdc) as (dev, ids):
        old, new, mask = usb_request(dev, name, cdc=cdc)
    if old != new:
        if usb_wait(sn, new, cdc=cdc) != mask:
            raise RuntimeError("USB capabilities changed after re-enumeration")
    return new


def link_check(sn, expected=None):
    """Query both management interfaces and the vendor pipes without connecting a target."""
    import dap_info
    import probe_usb
    import wch_info

    if not sn:
        raise ValueError("link-check requires a unique USB serial number")
    with matching_device(sn, False) as (hid, ids):
        current, pending, mask = usb_request(hid)
        if current != pending or expected not in (None, current):
            raise RuntimeError("USB identity changed, wait for re-enumeration")
        if LINK_IDS.get(ids) != current or mask & 15 != 15:
            raise ValueError("link-check needs wch-native or linkdap on a full Multi-Probe image")
        status = control(hid, None)
        if " active=idle " not in status:
            raise RuntimeError("ERR busy, close the debugger or WCH-LinkUtility before link-check")
        arm = ids == probe_usb.WCH_DAP
        if arm and " mode=jtag " in status:
            raise ValueError("select mode openocd or mode swd before using CH32F in WCH-LinkUtility")
    driver = "libusb"
    if os.name == "nt":
        driver = probe_usb.check_link_drivers(probe_usb.windows_driver_nodes(), ids, sn)
    with matching_device(sn, True) as (port, other):
        if (ids != other or usb_request(port, cdc=True) != (current, current, mask) or
                console_exchange(port, None) != status):
            raise RuntimeError("HID and management CDC disagree, check USB identity and status")
    if os.name == "nt" and not arm:
        reply = wch_info.windows_query(expected_serial=sn)
    else:
        reply = wch_info.libusb_query(*ids, expected_serial=sn)
    version = wch_info.describe(reply, linkdap=arm)
    if reply[3:6] != bytes((2, 22, 0x12)):
        raise ValueError(f"unexpected Multi-Probe compatibility version ({version})")
    if arm:
        with contextlib.closing(dap_info.UsbProbe(*ids, sn)) as dap:
            dap_info.query(dap, expected_link_serial=sn)
    pipes = "02/83 and DAP 01/81" if arm else "01/81"
    return f"PASS {IDENTITIES[current]} HID + CDC, {driver}, {pipes}, {version}"


def vivado_check(sn, *, release=False):
    """Verify the management identity before opening the FTDI driver on channel A."""
    import ftdi_check

    with matching_device(sn, False) as (hid, ids):
        if ids != FTDI or usb_request(hid) != (4, 4, 31):
            raise ValueError("switch to usb vivado and wait for re-enumeration")
        status = control(hid, None)
        idle = "OK mode=jtag active=idle caps=04"
        if status != idle and not (release and status == "OK mode=jtag active=jtag caps=04"):
            raise RuntimeError("ERR busy, close the JTAG application before vivado-check")
        result = ftdi_check.check(hid.serial, release=release)
        if not release:
            return result + " Run vivado.tcl scan to check the JTAG chain."
        deadline = time.monotonic() + 2
        while control(hid, None) != idle:
            if time.monotonic() > deadline:
                raise RuntimeError("channel A is still active, close hw_server and check status")
            time.sleep(0.025)
        return result + " Channel A is idle. Use usb multi to return to OpenOCD."


def usb_test(sn, *, cdc=False, check_tools=False):
    if not sn:
        raise ValueError("usb-test requires a unique USB serial number")
    with matching_device(sn, cdc) as (dev, ids):
        original, requested, mask = usb_request(dev, cdc=cdc)
        status = console_exchange(dev, None) if cdc else control(dev, None)
        if original != requested or " active=idle " not in status:
            raise RuntimeError("ERR busy, end the active session before usb-test")
        original_mode = status.split()[1].partition("=")[2]
    if check_tools and mask & 15 != 15:
        raise ValueError("--check-tools requires a board supporting both WCH identities")
    if check_tools and original in LINK_IDS.values():
        print(link_check(sn, original))
    order = [i for i in (1, 2, 4, 3, 0) if i != original and mask & (1 << i)]
    try:
        for index in order:
            change_usb(sn, IDENTITIES[index], cdc=cdc)
            print(f"PASS USB {IDENTITIES[index]}")
            if check_tools and index in LINK_IDS.values():
                # The second interface can appear later than the one used to switch.
                usb_wait(sn, index, cdc=not cdc)
                print(link_check(sn, index))
    finally:
        # A disconnect can happen between SET and GET_REPORT. Rediscover the
        # same serial before restoring it, without replaying the failed SET.
        if usb_wait(sn, None, cdc=cdc) != mask:
            raise RuntimeError("USB capabilities changed, cannot safely restore this probe")
        change_usb(sn, IDENTITIES[original], cdc=cdc)
        with matching_device(sn, cdc) as (dev, ids):
            restored = console_exchange(dev, original_mode) if cdc else control(dev, original_mode)
            if restored != status:
                raise RuntimeError("could not confirm restoration of the original mode")
    return f"PASS USB restored {IDENTITIES[original]} and mode {original_mode}"


def fpga_offline(action, model, bitfile=None):
    """Use the same Tcl parser as Hardware Manager without opening USB or a GUI."""
    try:
        import tkinter
    except ImportError as exc:
        raise RuntimeError("Install Python's tkinter/Tcl support or run tools/vivado.tcl with tclsh") from exc
    try:
        interp = tkinter.Tcl()
        interp.call("source", str(Path(__file__).resolve().with_name("xilinx_parts.tcl")))
        part = str(interp.call("mp::part_alias", model)) if model is not None else ""
        if model is not None and not part:
            raise ValueError(f"Unknown FPGA {model!r}, see fpga-parts")
        if action == "fpga-parts":
            if part:
                return interp.call("mp::part_info", part)
            names = interp.splitlist(interp.call("dict", "keys", interp.call("mp::catalog")))
            return "\n".join([interp.call("mp::part_info", name) for name in names] +
                             [f"{len(names)} FPGA models. Catalog only, no hardware accessed."])
        path = Path(bitfile).resolve(strict=True)
        if path.suffix.lower() != ".bit" or not path.is_file():
            raise ValueError("Expected a .bit file")
        return interp.call("mp::inspect_bit", str(path), part)
    except tkinter.TclError as exc:
        raise ValueError(f"FPGA check failed - {exc}") from exc


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", help="use management CDC instead of HID, e.g. COM16 or auto")
    parser.add_argument("--serial", help="USB serial number, required when multiple probes match")
    actions = parser.add_subparsers(dest="action", required=True)
    actions.add_parser("drivers", help="inspect Windows USB drivers and COM roles without opening devices")
    actions.add_parser("list", help="list probes without sending target commands")
    actions.add_parser("status", help="read current mode and active transport")
    actions.add_parser("selftest", help="check HID and management CDC in both directions, then restore the mode")
    actions.add_parser("vivado-check", help="verify the Vivado identity and read the FTDI EEPROM")
    actions.add_parser("vivado-release", help="reset channel A bit mode after closing the JTAG application")
    actions.add_parser("fpga-parts", help="offline Xilinx catalog, no probe required").add_argument(
        "model", nargs="?", help="e.g. VU13P, AX200T, 410T")
    bit = actions.add_parser("fpga-check", help="inspect Xilinx .bit metadata offline without programming")
    bit.add_argument("bitfile")
    bit.add_argument("--model", help="require a matching FPGA, e.g. VU13P, A200T, K410T")
    actions.add_parser("link-check", help="check current WCH identity, drivers, HID, management CDC "
                       "and vendor version without a target")
    actions.add_parser("mode", help="select the protocol until reset").add_argument("mode", choices=MODES)
    actions.add_parser("wire", help="-swio builds only, select V003 single-wire or RVSWD while idle").add_argument(
        "wire", nargs="?", choices=WIRES)
    actions.add_parser("usb", help="show or change USB identity, then verify re-enumeration").add_argument(
        "identity", nargs="?", choices=IDENTITIES)
    cycle = actions.add_parser("usb-test", help="cycle USB identities and restore the original mode. "
                               "Disconnect target power outputs first")
    cycle.add_argument("--check-tools", action="store_true", help="also run link-check on both WCH identities")
    args = parser.parse_args()
    if args.action in ("fpga-parts", "fpga-check"):
        if args.port or args.serial:
            parser.error("offline FPGA checks do not select a USB probe")
        print(fpga_offline(args.action, args.model, getattr(args, "bitfile", None)))
        return
    if args.action == "drivers":
        if os.name != "nt":
            parser.error("drivers requires Windows Configuration Manager")
        if args.port:
            parser.error("drivers uses USB parent IDs, specify --serial instead of --port")
        from probe_usb import driver_report, windows_driver_nodes
        lines = list(driver_report(windows_driver_nodes(), USB_LAYOUTS, args.serial))
        print("\n".join(lines) if lines else "No matching USB probe found")
        return
    with contextlib.ExitStack() as stack:
        use_port = args.port and args.action != "selftest"
        devices = list(console_ports()) if use_port else hid_features(stack)
        found = []
        for dev in devices:
            serial_number = dev.serial_number if use_port else dev.serial
            if args.serial and not serial_matches(dev, args.serial, bool(use_port)):
                continue
            if use_port and args.port != "auto" and dev.device.casefold() != args.port.casefold():
                continue
            found.append(dev)
            if args.action == "list":
                print(f"{dev.device if use_port else 'HID'}  serial={serial_number}")
        if args.action == "list":
            print(f"{len(found)} Multi-Probe control interface(s)")
            return
        if len(found) != 1:
            hint = ("connect a -full or -native image, stock WCH-LinkE has no Multi-Probe control interface"
                    if not found else "use --serial to select a single probe")
            raise ValueError(f"expected one Multi-Probe management interface, "
                             f"found {len(found)}, {hint}")
        mode = getattr(args, "mode", None)
        if args.action == "wire":
            dev = found[0]
            if use_port:
                import serial
                dev = stack.enter_context(serial.Serial(dev.device, 115200, timeout=1, write_timeout=1))
            print("OK wire=" + wire_request(dev, args.wire, cdc=bool(use_port)))
        elif args.action in ("usb", "usb-test", "link-check", "vivado-check", "vivado-release"):
            sn = found[0].serial_number if use_port else found[0].serial
            if args.action == "usb" and args.identity is None:
                if use_port:
                    import serial
                    with serial.Serial(found[0].device, 115200, timeout=1, write_timeout=1) as dev:
                        current, new, flags = usb_request(dev, cdc=True)
                else:
                    current, new, flags = usb_request(found[0])
                print(f"OK usb={IDENTITIES[current]} next={IDENTITIES[new]} caps={flags:02x}")
                return
            stack.close()  # Release all old handles before the device disappears.
            if args.action == "link-check":
                print(link_check(sn))
            elif args.action in ("vivado-check", "vivado-release"):
                print(vivado_check(sn, release=args.action == "vivado-release"))
            elif args.action == "usb-test":
                print(usb_test(sn, cdc=bool(use_port), check_tools=args.check_tools))
            else:
                index = change_usb(sn, args.identity, cdc=bool(use_port))
                print(f"OK usb={IDENTITIES[index]} confirmed")
                if index == COMPAT_IDS[FTDI]:
                    with matching_device(sn, False) as (feature, ids):
                        if ids != FTDI:
                            raise RuntimeError("expected the Vivado USB identity")
                        print(f"Vivado cable serial={feature.serial}")
        elif args.action == "selftest":
            name = paired_console(found[0], args.port)
            import serial

            with serial.Serial(name, 115200, timeout=1, write_timeout=1) as port:
                print(selftest(found[0], port))
        elif args.port:
            import serial
            with serial.Serial(found[0].device, 115200, timeout=1, write_timeout=1) as port:
                print(console_exchange(port, mode))
        else:
            print(control(found[0], mode))


if __name__ == "__main__":
    try:
        main()
    except (ValueError, RuntimeError, OSError, ImportError, subprocess.SubprocessError) as exc:
        sys.exit(str(exc))
