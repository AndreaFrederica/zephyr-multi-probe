# SPDX-License-Identifier: Apache-2.0
"""Find present USB adapters and select a local libusb backend in the Windows kit."""
import os
from dataclasses import dataclass
from pathlib import Path
import re
import struct


MANAGED = ((0x2fe3, 0x0206), (0x2fe3, 0x0207))
LEAN = (0x2fe3, 0x0204)
WCH_RV = (0x1a86, 0x8010)
WCH_DAP = (0x1a86, 0x8012)
FTDI_DUAL = (0x0403, 0x6010)
LINKE_RESTORE = (0x2fe3, 0x0208)
LABELS = {MANAGED[0]: "Multi-Probe with target UART, management CDC and HID",
          MANAGED[1]: "Multi-Probe with management CDC and HID",
          LEAN: "CMSIS-DAP without management", WCH_RV: "WCH-Link RV or Multi-Probe wch-native/-wch",
          WCH_DAP: "WCH-Link DAP or Multi-Probe linkdap (WinUSB)",
          FTDI_DUAL: "FT2232H or Multi-Probe vivado",
          LINKE_RESTORE: "Multi-Probe LinkE Restore (self only, HID)"}


def bulk_pair(iface, *, linkdap, vendor):
    """Select only the intended pipe on interface zero, before sending any bytes."""
    if iface.bInterfaceClass != 0xff or iface.bInterfaceNumber != 0 or iface.bAlternateSetting != 0:
        raise ValueError("expected vendor interface 0, alternate setting 0")
    if (linkdap or not vendor) and (iface.bInterfaceSubClass or iface.bInterfaceProtocol):
        raise ValueError("expected a CMSIS-DAP v2 interface")
    eps = {ep.bEndpointAddress: ep for ep in iface if ep.bmAttributes & 3 == 2}
    if len(eps) != iface.bNumEndpoints:
        raise ValueError("unexpected endpoint type or duplicate endpoint")
    if linkdap:
        # LinkDAP's 82 belongs to the CDC notification endpoint. The utility
        # and CMSIS-DAP share the WinUSB interface but have different pipes.
        if set(eps) != {1, 0x81, 2, 0x83}:
            raise ValueError("expected LinkDAP bulk pairs 01/81 and 02/83")
        if vendor:
            return eps[2], eps[0x83]
    elif set(eps) != {1, 0x81, 2, 0x82}:
        if not vendor and len(eps) == 2 and sum(bool(ep & 0x80) for ep in eps) == 1:
            return (next(ep for addr, ep in eps.items() if not addr & 0x80),
                    next(ep for addr, ep in eps.items() if addr & 0x80))
        raise ValueError("unexpected bulk endpoint layout on interface 0")
    return eps[1], eps[0x81]


def windows_ids():
    """Read present USB parent IDs without opening any device or starting a shell."""
    import ctypes as c
    from ctypes import wintypes as w
    cfg = c.WinDLL("cfgmgr32.dll", winmode=0x800)
    flags = 0x101  # CM_GETIDLIST_FILTER_PRESENT | CM_GETIDLIST_FILTER_ENUMERATOR
    length = cfg.CM_Get_Device_ID_List_SizeW
    length.argtypes = [c.POINTER(w.ULONG), w.LPCWSTR, w.ULONG]
    read = cfg.CM_Get_Device_ID_ListW
    read.argtypes = [w.LPCWSTR, w.LPWSTR, w.ULONG, w.ULONG]
    size = w.ULONG()
    for _ in range(3):
        if length(c.byref(size), "USB", flags) or not 1 <= size.value <= 2**22:
            raise OSError("could not obtain USB device list size")
        buf = c.create_unicode_buffer(size.value)
        code = read("USB", buf, size, flags)
        if not code:
            return buf[:].split("\0")
        if code != 0x1a:  # CR_BUFFER_SMALL, device list changed
            raise OSError(f"could not enumerate USB devices (0x{code:x})")
    raise OSError("USB device list kept changing")


@dataclass(frozen=True)
class DriverNode:
    instance: int
    parent: int
    service: str
    name: str
    status: int
    problem: int

    def summary(self):
        state = "started" if self.status & 8 else "not started"  # DN_STARTED
        if self.status & 0x400:  # DN_HAS_PROBLEM
            state = f"problem {self.problem}"
        port = re.search(r"\bCOM[0-9]+\b", self.name, re.I)
        return f"{self.service or 'no service'} ({state})" + (" " + port[0] if port else "")


def windows_driver_nodes():
    """Read PnP metadata only. Composite children have different instance strings."""
    import ctypes as c
    from ctypes import wintypes as w
    cfg = c.WinDLL("cfgmgr32.dll", winmode=0x800)
    ptr = c.POINTER(w.ULONG)
    locate = cfg.CM_Locate_DevNodeW
    locate.argtypes = [ptr, w.LPCWSTR, w.ULONG]
    get_parent = cfg.CM_Get_Parent
    get_parent.argtypes = [ptr, w.ULONG, w.ULONG]
    get_status = cfg.CM_Get_DevNode_Status
    get_status.argtypes = [ptr, ptr, w.ULONG, w.ULONG]
    get_prop = cfg.CM_Get_DevNode_Registry_PropertyW
    get_prop.argtypes = [w.ULONG, w.ULONG, ptr, c.c_void_p, ptr, w.ULONG]

    def prop(node, key):
        buf = c.create_unicode_buffer(512)
        size, kind = w.ULONG(c.sizeof(buf)), w.ULONG()
        if not get_prop(node, key, c.byref(kind), buf, c.byref(size), 0) and kind.value == 1:
            return buf.value  # REG_SZ
        return ""

    for path in windows_ids():
        match = re.fullmatch(r"USB\\VID_([a-f0-9]{4})&PID_([a-f0-9]{4})(?:&MI_([a-f0-9]{2}))?\\([^\\]+)",
                             path, re.I)
        if not match:
            continue
        ids = int(match[1], 16), int(match[2], 16)
        if ids not in LABELS:
            continue
        node, parent, flags, error = (w.ULONG() for _ in range(4))
        if (locate(c.byref(node), path, 0) or get_parent(c.byref(parent), node, 0) or
                get_status(c.byref(flags), c.byref(error), node, 0)):
            continue  # It may have disconnected while the list was being read.
        interface = int(match[3], 16) if match[3] else None
        yield ids, interface, match[4], DriverNode(node.value, parent.value, prop(node, 5),
                                                prop(node, 13), flags.value, error.value)


def driver_report(nodes, layouts, serial=None):
    """Use the PnP parent, never a COM number, to pair interfaces with a probe."""
    nodes = list(nodes)
    parents = [(ids, sn, node) for ids, mi, sn, node in nodes if mi is None]
    for ids, sn, root in parents:
        if serial and sn.casefold() != serial.casefold():
            continue
        children = {mi: dev for key, mi, _, dev in nodes if key == ids and mi is not None
                    and dev.parent == root.instance}
        yield f"{ids[0]:04x}:{ids[1]:04x}  serial={sn}  {LABELS[ids]}"
        yield "  USB     " + root.summary()
        if ids == LINKE_RESTORE:
            if root.service.casefold() != "hidusb" or children:
                yield "  CHECK   LinkE Restore expects one HidUsb device, no driver changes needed"
            continue
        if ids in (WCH_RV, WCH_DAP) and sum(key == ids for key, _, _ in parents) > 1:
            yield "  CHECK   multiple probes with this ID, vendor tools may select another unit"
        if ids == LEAN and not children:
            if root.service.casefold() != "winusb":
                yield "  CHECK   single-interface CMSIS-DAP expects WinUSB"
            continue
        roles = {0: "debug", 1: "target UART"}
        if ids == FTDI_DUAL:
            roles = {0: "FTDI A (MPSSE)", 1: "FTDI B (UART)"}
        managed = ids in MANAGED
        if ids in layouts:
            cdc, hid = layouts[ids]
            managed |= cdc in children or hid in children
            if managed:
                roles.update({cdc: "management CDC", hid: "management HID"})
        if ids == LEAN:
            roles = {0: "debug", **{mi: "target UART" for mi in children if mi % 2}}
        if root.service.casefold() != "usbccgp":
            yield "  CHECK   expected USB composite parent (usbccgp), do not bind the entire device to WinUSB"
        for mi in sorted(set(roles) | children.keys()):
            role = roles.get(mi, "other")
            dev = children.get(mi)
            yield f"  MI_{mi:02X}   {role}: " + (dev.summary() if dev else "not present")
            if not dev:
                continue
            service = dev.service.casefold()
            if ids == FTDI_DUAL and mi in (0, 1):
                if service != "ftdibus":
                    yield f"  CHECK   Vivado on Windows expects the FTDI driver on MI_{mi:02X}"
            elif mi == 0 and ids == WCH_RV:
                if service == "winusb":
                    yield "  CHECK   WinUSB suits -wch, Windows WCH-LinkRV tools expect the WCH driver on MI_00"
                elif not service.startswith("wchlink"):
                    yield "  CHECK   confirm WCH-LinkRV driver on MI_00 for Windows vendor tools"
            elif mi == 0 and service != "winusb":
                yield "  CHECK   CMSIS-DAP expects WinUSB on MI_00"
            elif role == "management HID" and service != "hidusb":
                yield "  CHECK   management HID expects HidUsb"
            elif role in ("target UART", "management CDC") and service != "usbser":
                yield "  CHECK   confirm the serial driver, USB CDC normally uses usbser"
        if not managed and ids in (WCH_RV, WCH_DAP):
            yield "  INFO    no management pair detected, expected for stock WCH-Link or -wch"
        elif managed:
            yield "  INFO    interface roles inferred from layout, use probe_ctl.py usb to confirm firmware"


def managed_serials():
    """Recover the original case for OpenOCD's case-sensitive USB match."""
    from probe_ctl import WinFeature, win_hid_paths
    from contextlib import closing

    result = {}
    try:
        for path in win_hid_paths():
            try:
                with closing(WinFeature(path, metadata_only=True)) as dev:
                    result[dev.serial.casefold()] = dev.serial
            except OSError:
                continue  # The parent remains visible even without HID access.
    except OSError:
        pass
    return result


def check_link_drivers(nodes, ids, serial):
    """Check the Windows bindings of one managed Link before a vendor query."""
    nodes = [n for n in nodes if n[0] == ids]
    roots = [(sn, dev) for _, mi, sn, dev in nodes if mi is None]
    if len(roots) != 1 or not serial or roots[0][0].casefold() != serial.casefold():
        raise ValueError("vendor tools need exactly one probe of this USB identity and the selected serial")
    root = roots[0][1]
    devices = {mi: dev for _, mi, _, dev in nodes if dev.parent == root.instance}
    devices[None] = root
    expected = {None: "usbccgp", 0: "WCHLink" if ids == WCH_RV else "WinUSB",
                1: "usbser", 3: "usbser", 5: "HidUsb"}
    for mi, service in expected.items():
        node = devices.get(mi)
        name = "composite parent" if mi is None else f"MI_{mi:02X}"
        bound = node.service.casefold() if node else ""
        matches = bound.startswith("wchlink") if service == "WCHLink" else bound == service.casefold()
        if not node or not node.status & 8 or node.status & 0x400 or not matches:
            actual = node.summary() if node else "missing"
            raise RuntimeError(f"{name} needs {service}, found {actual}. Check probe_ctl.py drivers")
    return devices[0].service


def adapters(*, with_hid=False):
    if os.name == "nt":
        serials = None
        for dev in windows_ids():
            match = re.fullmatch(r"USB\\VID_([a-f0-9]{4})&PID_([a-f0-9]{4})\\([^\\]+)", dev, re.I)
            if match:
                ident = (int(match[1], 16), int(match[2], 16))
                if with_hid and ident in (*MANAGED, WCH_DAP, WCH_RV):
                    if serials is None:
                        serials = managed_serials()
                    yield ident, serials.get(match[3].casefold(), match[3])
                elif ident in LABELS:
                    yield ident, match[3]
    else:
        for ident in LABELS:
            for dev in devices(*ident):
                try:
                    yield ident, dev.serial_number or ""
                except (OSError, ValueError):
                    yield ident, ""


def devices(vid, pid):
    """Use pid=None only for the two managed Multi-Probe layouts."""
    try:
        import usb.backend.libusb1
        import usb.core
    except ImportError as error:
        raise RuntimeError("USB queries need PyUSB and a libusb backend") from error
    dll = Path(__file__).resolve().parent / "win64/libusb-1.0.dll"
    backend = None
    if os.name == "nt" and struct.calcsize("P") == 8 and dll.is_file():
        backend = usb.backend.libusb1.get_backend(find_library=lambda _: str(dll))
        if backend is None:
            raise RuntimeError(f"could not load {dll}")
    try:
        pids = (pid,) if pid is not None else [p for v, p in MANAGED if v == vid]
        return [d for ident in pids for d in usb.core.find(find_all=True, idVendor=vid,
                                                           idProduct=ident, backend=backend)]
    except usb.core.NoBackendError as error:
        raise RuntimeError("libusb backend missing, use the Windows x64 kit or install libusb") from error
