#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Host control, adapter selection and framing tests. No physical devices."""
import contextlib
import hashlib
import io
import json
from pathlib import Path
import shutil
import struct
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
import xml.etree.ElementTree as ET
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import probe_ctl as ctl  # noqa: E402
import probe_openocd as launch  # noqa: E402
import mrs_workspace as mrs  # noqa: E402
import probe_usb as usb  # noqa: E402
import linke_bridge as rv  # noqa: E402
import wch_info  # noqa: E402
import dap_info  # noqa: E402

try:
    import tkinter
except ImportError:
    tkinter = None

TCL = shutil.which("jimsh") or (shutil.which("tclsh") if not tkinter else None)


def report(mode=0, active=0, error=0, seq=0, caps=31):
    return (b"\x01MP\x01" + bytes((mode, active, error, seq, caps))).ljust(16, b"\0")


class Console:
    def __init__(self, *lines):
        self.writes = []
        self.lines = iter(lines)

    def write(self, data):
        self.writes.append(data)
        return len(data)

    def read_until(self, end, limit):
        assert (end, limit) == (b"\n", 128)
        return next(self.lines)


class Interface(list):
    bInterfaceNumber = bAlternateSetting = bInterfaceSubClass = bInterfaceProtocol = 0
    bInterfaceClass = 0xff

    def __init__(self, *addresses):
        super().__init__(SimpleNamespace(bEndpointAddress=n, bmAttributes=2) for n in addresses)
        self.bNumEndpoints = len(self)


class DriverTests(unittest.TestCase):
    @staticmethod
    def node(mi, service, *, root=3, ids=usb.WCH_RV, name="", flags=8, error=0):
        parent = mi is None
        return (ids, mi, f"Probe{root}" if parent else "unrelated-child-id",
                usb.DriverNode(root if parent else 100 + mi, 0 if parent else root,
                               service, name, flags, error))

    @staticmethod
    def report(*nodes, serial=None):
        return "\n".join(usb.driver_report(nodes, ctl.USB_LAYOUTS, serial))

    def test_stock_link_does_not_imply_management(self):
        text = self.report(self.node(1, "usbser", name="USB Serial Device (COM19)"),
                           self.node(None, "usbccgp"), self.node(0, "WCHLink_A64"))
        self.assertIn("target UART: usbser (started) COM19", text)
        self.assertIn("no management pair", text)
        self.assertNotIn("management CDC", text)
        self.assertNotIn("CHECK", text)

    def test_same_vid_pid_different_parents(self):
        text = self.report(self.node(None, "usbccgp"), self.node(None, "usbccgp", root=4),
                           self.node(0, "WinUSB"), self.node(0, "WCHLink_A64", root=4),
                           self.node(1, "usbser", name="COM22", root=4),
                           self.node(3, "usbser", name="COM11"), self.node(5, "HidUsb"),
                           serial="pRoBe3")
        self.assertIn("multiple probes", text)
        self.assertIn("expect the WCH driver", text)
        self.assertIn("management CDC: usbser (started) COM11", text)
        self.assertNotIn("WCHLink_A64", text)
        self.assertNotIn("COM22", text)
        self.assertNotIn("Probe4", text)

    def test_compact_and_full_cdc_roles(self):
        for ids, cdc, hid in ((usb.MANAGED[0], 3, 5), (usb.MANAGED[1], 1, 3), (usb.WCH_DAP, 3, 5)):
            text = self.report(self.node(None, "usbccgp", ids=ids), self.node(0, "WinUSB", ids=ids),
                               self.node(cdc, "usbser", ids=ids, name="(COM11)"),
                               self.node(hid, "HidUsb", ids=ids))
            self.assertIn(f"MI_{cdc:02X}   management CDC: usbser (started) COM11", text)
            self.assertIn(f"MI_{hid:02X}   management HID: HidUsb", text)
            self.assertEqual("target UART" in text, cdc != 1)
            self.assertNotIn("CHECK", text)

    def test_ftdi_interface_drivers(self):
        def node(i, name):
            return self.node(i, name, ids=usb.FTDI_DUAL)

        pins = [node(None, "usbccgp"), node(0, "FTDIBUS"), node(1, "FTDIBUS")]
        self.assertNotIn("management HID", self.report(*pins))
        managed = self.report(*pins, node(2, "HidUsb"), node(3, "usbser"))
        for text in ("FTDI A (MPSSE)", "FTDI B (UART)", "MI_02   management HID", "MI_03   management CDC"):
            self.assertIn(text, managed)
        self.assertNotIn("CHECK", managed)
        self.assertIn("expects the FTDI driver on MI_00", self.report(*pins, node(0, "WinUSB")))

    def test_missing_driver_and_wrong_interface(self):
        ids = usb.WCH_DAP
        text = self.report(self.node(None, "WinUSB", ids=ids),
                           self.node(0, "", ids=ids, flags=0x400, error=28),
                           self.node(3, "WinUSB", ids=ids, flags=0))
        for message in ("composite parent", "problem 28", "expects WinUSB", "not started",
                        "serial driver", "management HID: not present"):
            self.assertIn(message, text)
        self.assertNotIn("no management pair", text)

    def test_missing_probe_and_simple_dap(self):
        self.assertEqual(self.report(self.node(0, "WinUSB")), "")
        self.assertEqual(self.report(self.node(None, "usbccgp"), serial="OTHER"), "")
        text = self.report(self.node(None, "WinUSB", ids=usb.LEAN))
        self.assertNotIn("CHECK", text)
        self.assertNotIn("MI_", text)

    def test_driver_command_does_not_open_interfaces(self):
        with patch.object(ctl.os, "name", "nt"), patch.object(sys, "argv", ["probe_ctl", "drivers"]), \
                patch.object(usb, "windows_driver_nodes", return_value=[]), \
                patch.object(ctl, "hid_features") as hid, patch.object(ctl, "console_ports") as cdc, \
                contextlib.redirect_stdout(io.StringIO()) as output:
            ctl.main()
        hid.assert_not_called()
        cdc.assert_not_called()
        self.assertIn("No matching USB probe", output.getvalue())


class LinkCheckTests(unittest.TestCase):
    @staticmethod
    def drivers(ids=usb.WCH_RV):
        debug = "WCHLink_A64" if ids == usb.WCH_RV else "WinUSB"
        return [DriverTests.node(i, s, ids=ids) for i, s in (
            (None, "usbccgp"), (0, debug), (1, "usbser"), (3, "usbser"), (5, "HidUsb"))]

    @staticmethod
    def pair(ids=usb.WCH_RV, *, active=0, arm_mode=0, other=None):
        idx = ctl.LINK_IDS.get(ids, 0)
        status = report(4, active, caps=16) if idx == 1 else report(arm_mode, active, caps=7)
        feature = Mock()
        feature.read.side_effect = [status, b"\x02MP\x01" + bytes([idx, idx, 0, 0, 15]) + bytes(7), status]
        line = ctl.describe(status).encode() + b"\r\n"
        name = ctl.IDENTITIES[idx]
        console = Console(line, f"OK usb={name} next={name} caps=0f\r\n".encode(), line)

        @contextlib.contextmanager
        def opened(sn, cdc):
            assert sn == "probe3"
            yield (console, other or ids) if cdc else (feature, ids)

        return opened, feature, console

    def test_windows_driver_roles_and_ambiguity(self):
        for ids, name in ((usb.WCH_RV, "WCHLink_A64"), (usb.WCH_DAP, "WinUSB")):
            nodes = self.drivers(ids)
            self.assertEqual(usb.check_link_drivers(nodes, ids, "PROBE3"), name)
            with self.assertRaisesRegex(ValueError, "exactly one"):
                usb.check_link_drivers(nodes, ids, "another")
            nodes.append(DriverTests.node(None, "usbccgp", root=4, ids=ids))
            with self.assertRaisesRegex(ValueError, "exactly one"):
                usb.check_link_drivers(nodes, ids, "probe3")

    def test_wrong_unstarted_or_missing_driver(self):
        for mi, name, flags in ((0, "WinUSB", 8), (1, "usbser", 0), (3, "usbser", 0x408),
                                (5, "WinUSB", 8), (None, "usbccgp", 0)):
            nodes = [n for n in self.drivers() if n[1] != mi]
            label = "composite parent" if mi is None else f"MI_{mi:02X}"
            for extra in ([], [DriverTests.node(mi, name, flags=flags)]):
                if mi is None and not extra:
                    with self.assertRaisesRegex(ValueError, "exactly one"):
                        usb.check_link_drivers(nodes, usb.WCH_RV, "Probe3")
                    continue
                with self.assertRaisesRegex(RuntimeError, label):
                    usb.check_link_drivers(nodes + extra, usb.WCH_RV, "Probe3")

    def test_windows_rv_reads_only_management_and_version(self):
        opened, hid, port = self.pair()
        with patch.object(ctl, "matching_device", opened), patch.object(ctl.os, "name", "nt"), \
                patch.object(usb, "windows_driver_nodes", return_value=self.drivers()), \
                patch.object(wch_info, "windows_query", return_value=bytes.fromhex("82 0d 04 02 16 12 00")) as q, \
                patch.object(wch_info, "libusb_query") as other:
            self.assertIn("WCHLink_A64, 01/81", ctl.link_check("probe3"))
            q.assert_called_once_with(expected_serial="probe3")
            other.assert_not_called()
        hid.write.assert_not_called()
        self.assertEqual(port.writes, [b"status\r\n", b"usb\r\n", b"status\r\n"])

    def test_reject_wrong_identity_busy_jtag_or_disagreement_before_bulk(self):
        for ids, options, expected, msg in (
                (usb.MANAGED[0], {}, None, "wch-native or linkdap"),
                (usb.WCH_RV, {}, 2, "identity changed"), (usb.WCH_RV, {"active": 4}, 1, "busy"),
                (usb.WCH_DAP, {"arm_mode": 2}, 2, "mode swd"),
                (usb.WCH_DAP, {"other": usb.WCH_RV}, 2, "disagree")):
            opened, hid, _ = self.pair(ids, **options)
            with patch.object(ctl, "matching_device", opened), patch.object(ctl.os, "name", "posix"), \
                    patch.object(wch_info, "libusb_query") as query:
                with self.assertRaisesRegex((RuntimeError, ValueError), msg):
                    ctl.link_check("probe3", expected)
                query.assert_not_called()
                hid.write.assert_not_called()

    def test_linkdap_checks_both_pipes_and_disposes_on_failure(self):
        for error in (None, ValueError("bad DAP")):
            opened, hid, _ = self.pair(usb.WCH_DAP)
            with patch.object(ctl, "matching_device", opened), patch.object(ctl.os, "name", "nt"), \
                    patch.object(usb, "windows_driver_nodes", return_value=self.drivers(usb.WCH_DAP)), \
                    patch.object(wch_info, "libusb_query", return_value=bytes.fromhex("82 0d 04 02 16 12 01")) as q, \
                    patch.object(dap_info, "UsbProbe") as bulk, patch.object(dap_info, "query", side_effect=error):
                if error:
                    with self.assertRaisesRegex(ValueError, "bad DAP"):
                        ctl.link_check("probe3")
                else:
                    self.assertIn("WinUSB, 02/83 and DAP 01/81", ctl.link_check("probe3"))
                q.assert_called_once_with(*usb.WCH_DAP, expected_serial="probe3")
                bulk.assert_called_once_with(*usb.WCH_DAP, "probe3")
                bulk.return_value.close.assert_called_once_with()
                hid.write.assert_not_called()

    def test_version_and_swapped_windows_adapter(self):
        with patch.object(wch_info, "adapter_serial", return_value="different"), \
                patch.object(wch_info.subprocess, "run") as run:
            with self.assertRaisesRegex(ValueError, "adapter changed"):
                wch_info.windows_query("probe3")
            run.assert_not_called()
        opened, _, _ = self.pair()
        with patch.object(ctl, "matching_device", opened), patch.object(ctl.os, "name", "posix"), \
                patch.object(wch_info, "libusb_query", return_value=bytes.fromhex("82 0d 04 02 13 12 00")):
            with self.assertRaisesRegex(ValueError, "compatibility version"):
                ctl.link_check("probe3")

    def test_wrong_libusb_serial_never_opens_bulk_pipes(self):
        dev = Mock(serial_number="wrong")
        util = Mock()
        with patch.dict(sys.modules, {"usb": SimpleNamespace(util=util), "usb.util": util}), \
                patch.object(wch_info, "devices", return_value=[dev]):
            with self.assertRaisesRegex(ValueError, "management serial"):
                wch_info.libusb_query(*usb.WCH_DAP, expected_serial="probe3")
            dev.get_active_configuration.assert_not_called()
            util.dispose_resources.assert_called_once_with(dev)

    def test_dap_identity_size_and_swd(self):
        for sn, flags, size, bad in (("pRoBe3", 1, 64, None), ("bad", 1, 64, "serial"),
                                     ("probe3", 2, 64, "SWD"), ("probe3", 3, 512, "64-byte")):
            replies = [b"Zephyr", b"Multi-Probe CMSIS-DAP", sn.encode(), b"2.1.0",
                       bytes([flags]), size.to_bytes(2, "little"), b"\x01"]
            dev = Mock()
            dev.request.side_effect = [bytes([0, len(b)]) + b for b in replies]
            with contextlib.redirect_stdout(io.StringIO()) as out:
                if bad:
                    with self.assertRaisesRegex(ValueError, bad):
                        dap_info.query(dev, expected_link_serial="probe3")
                else:
                    dap_info.query(dev, expected_link_serial="probe3")
            self.assertNotIn(sn, out.getvalue())

    def test_cycle_rejects_compact_and_restores_after_bad_link_check(self):
        def attached(sn, cdc):
            return contextlib.nullcontext(("original", usb.MANAGED[0]))

        for mask in (9, 15):
            with patch.object(ctl, "matching_device", attached), \
                    patch.object(ctl, "usb_request", return_value=(0, 0, mask)), \
                    patch.object(ctl, "control", return_value=ctl.describe(report(2))) as mode, \
                    patch.object(ctl, "usb_wait", return_value=mask), patch.object(ctl, "change_usb") as switch, \
                    patch.object(ctl, "link_check", side_effect=RuntimeError("failed query")), \
                    contextlib.redirect_stdout(io.StringIO()):
                if mask == 9:
                    with self.assertRaisesRegex(ValueError, "both WCH"):
                        ctl.usb_test("abc", check_tools=True)
                    switch.assert_not_called()
                else:
                    with self.assertRaisesRegex(RuntimeError, "failed query"):
                        ctl.usb_test("abc", check_tools=True)
                    switch.assert_called_with("abc", "multi", cdc=False)
                    mode.assert_called_with("original", "jtag")


class ControlTests(unittest.TestCase):
    @staticmethod
    def wire_report(value=0, busy=0, result=0, seq=0, mask=3):
        return b"\x03MP\x01" + bytes([value, busy, result, seq, mask]) + bytes(7)

    def test_wire_hid_set_read_wrap_and_idempotence(self):
        dev = Mock()
        dev.read.side_effect = [report(), self.wire_report(seq=255), self.wire_report(1),
                                report(), self.wire_report(1, busy=1)]
        self.assertEqual(ctl.wire_request(dev, "rvswd"), "rvswd")
        self.assertEqual(ctl.wire_request(dev, "rvswd"), "rvswd")
        dev.write.assert_called_once_with(b"\x03MP\x01\x01\x01\x00" + bytes(9))
        self.assertEqual([c.args for c in dev.read.call_args_list], [(), (3,), (3,), (), (3,)])

    def test_wire_rejects_old_malformed_or_busy_before_set(self):
        for raw in (OSError("no report"), b"", report(), self.wire_report(mask=7),
                    self.wire_report(2), self.wire_report(busy=2), self.wire_report(result=3),
                    self.wire_report()[:-1] + b"\x01", self.wire_report(busy=1)):
            dev = Mock()
            dev.read.side_effect = [report(), raw]
            with self.subTest(raw=raw), self.assertRaises((ValueError, RuntimeError)):
                ctl.wire_request(dev, "rvswd")
            dev.write.assert_not_called()

    def test_wire_rejects_concurrent_or_unacknowledged_set(self):
        for raw, message in ((self.wire_report(1), "stale"), (self.wire_report(0, 1, 1, 1), "busy"),
                             (self.wire_report(1, 0, 2, 1), "not applied"), (self.wire_report(seq=1), "not applied")):
            dev = Mock()
            dev.read.side_effect = [report(), self.wire_report(), raw]
            with self.subTest(raw=raw), self.assertRaisesRegex(RuntimeError, message):
                ctl.wire_request(dev, "rvswd")

    def test_wire_console_validates_query_ack_and_readback(self):
        start = b"OK mode=wch active=idle caps=10\n"
        single, dual = b"OK wire=swio caps=03\n", b"OK wire=rvswd caps=03\n"
        good = Console(start, dual, b"OK wire=swio\n", single)
        self.assertEqual(ctl.wire_request(good, "swio", cdc=True), "swio")
        self.assertEqual(good.writes, [b"status\r\n", b"wire\r\n", b"wire swio\r\n", b"wire\r\n"])
        for lines in ((b"ERR command\n",), (b"OK wire=jtag caps=03\n",), (dual, b"ERR busy\n"),
                      (dual, b"OK wire=rvswd\n"), (dual, b"OK wire=swio\n", dual)):
            with self.subTest(lines=lines), self.assertRaises((ValueError, RuntimeError)):
                ctl.wire_request(Console(start, *lines), "swio", cdc=True)

    def test_version_reply_checks_identity(self):
        rv_info = bytes.fromhex("82 0d 04 02 13 12 00")
        dap = bytes.fromhex("82 0d 04 02 16 12 01")
        self.assertIn("WCH-LinkE RV 2.19", wch_info.describe(rv_info))
        self.assertIn("LinkUtility V3.3", wch_info.describe(rv_info))
        self.assertIn("WCH-LinkE LinkDAP 2.22", wch_info.describe(dap, linkdap=True))
        self.assertIn("LinkUtility V3.6", wch_info.describe(dap, linkdap=True))
        for major, minor, label in ((2, 15, "2.15"), (2, 16, "3.0"), (2, 24, "3.8"), (3, 8, "3.8")):
            raw = bytes((0x82, 13, 4, major, minor, 0x12, 0))
            self.assertIn(f"LinkUtility V{label}", wch_info.describe(raw))
        self.assertNotIn("LinkUtility", wch_info.describe(bytes.fromhex("82 0d 04 02 0c 01 00")))
        self.assertIn("WCH-DAPLink", wch_info.describe(bytes.fromhex("82 0d 04 02 0c 04 01"), linkdap=True))
        for packet, arm in ((rv_info, True), (dap, False), (rv_info[:-1], False), (bytes(7), False)):
            with self.assertRaises(ValueError):
                wch_info.describe(packet, linkdap=arm)

    def test_bulk_pairs_by_usb_identity(self):
        dap = Interface(1, 0x81, 2, 0x83)
        self.assertEqual(usb.bulk_pair(dap, linkdap=True, vendor=True), tuple(dap[2:]))
        self.assertEqual(usb.bulk_pair(dap, linkdap=True, vendor=False), tuple(dap[:2]))
        normal = Interface(1, 0x81, 2, 0x82)
        for vendor in (True, False):
            self.assertEqual(usb.bulk_pair(normal, linkdap=False, vendor=vendor), tuple(normal[:2]))
        rv = Interface(0x82, 2, 0x81, 1)
        rv.bInterfaceSubClass, rv.bInterfaceProtocol = 0x80, 0x55
        self.assertEqual(usb.bulk_pair(rv, linkdap=False, vendor=True), (rv[3], rv[2]))
        lean = Interface(0x82, 1)
        self.assertEqual(usb.bulk_pair(lean, linkdap=False, vendor=False), (lean[1], lean[0]))

    def test_wrong_usb_layout_fails_before_io(self):
        for iface in (Interface(1, 0x81, 2, 0x82), Interface(1, 0x81), Interface(1, 0x81, 2, 2)):
            with self.assertRaises(ValueError):
                usb.bulk_pair(iface, linkdap=True, vendor=True)
        for field, value in (("bInterfaceSubClass", 128), ("bInterfaceProtocol", 85),
                             ("bInterfaceNumber", 3), ("bInterfaceClass", 2), ("bAlternateSetting", 1)):
            iface = Interface(1, 0x81, 2, 0x83)
            setattr(iface, field, value)
            with self.assertRaises(ValueError):
                usb.bulk_pair(iface, linkdap=True, vendor=False)
        iface = Interface(1, 0x81, 2, 0x83)
        iface[3].bmAttributes = 3
        with self.assertRaises(ValueError):
            usb.bulk_pair(iface, linkdap=True, vendor=True)

    def test_stock_ports_are_excluded(self):
        for pid in (0x8010, 0x8012):
            p = SimpleNamespace(vid=0x1a86, pid=pid, interface=None, location="3-2:x.1",
                                serial_number="ABCD")
            mapped = {((0x1a86, pid), "abcd")}
            self.assertFalse(ctl.management_port(p, mapped))
            p.location = "3-2:x.3"
            self.assertFalse(ctl.management_port(p))
            self.assertTrue(ctl.management_port(p, mapped))
            p.serial_number = "DIFFERENT"
            self.assertFalse(ctl.management_port(p, mapped))
            p.location = None
            p.interface = "Multi-Probe Console"
            self.assertFalse(ctl.management_port(p, mapped))
            path = rf"\\?\hid#vid_1a86&pid_{pid:04x}&mi_05#00"
            self.assertTrue(ctl.control_path(path))
            self.assertFalse(ctl.control_path(path.replace("05#", "01#")))

    def test_identity_frames(self):
        feature = Mock()
        before = b"\x02MP\x01\x00\x00\x00\xff\x0f" + bytes(7)
        after = b"\x02MP\x01\x00\x01\x00\x00\x0f" + bytes(7)
        feature.read.side_effect = [report(), before, after]
        self.assertEqual(ctl.usb_request(feature, "wch-native"), (0, 1, 15))
        self.assertEqual(feature.read.call_count, 3)
        feature.write.assert_called_once_with(b"\x02MP\x01\x01\x01\x00" + bytes(9))
        for bad in (report(), before[:-1], before[:-1] + b"1", before[:4] + b"\x01" + before[5:8] +
                    b"\x09" + bytes(7), before[:4] + b"\xfd" + before[5:]):
            feature.reset_mock()
            feature.read.side_effect = [report(), bad]
            with self.assertRaises(ValueError):
                ctl.usb_request(feature, "linkdap")
            feature.write.assert_not_called()

    def test_vivado_hid_and_cdc(self):
        feature = Mock()
        before = b"\x02MP\x01" + bytes(4) + b"\x1f" + bytes(7)
        after = b"\x02MP\x01\x00\x04\x00\x01\x1f" + bytes(7)
        feature.read.side_effect = [report(), before, after]
        self.assertEqual(ctl.usb_request(feature, "vivado"), (0, 4, 31))
        feature.write.assert_called_once_with(b"\x02MP\x01\x01\x04\x01" + bytes(9))
        c = Console(b"OK mode=jtag active=idle caps=04\n", b"OK usb=vivado next=vivado caps=1f\n",
                    b"OK next=multi\n")
        self.assertEqual(ctl.usb_request(c, "multi", cdc=True), (4, 0, 31))
        c = Console(b"OK mode=openocd active=idle caps=1f\n", b"OK usb=multi next=multi caps=0f\n")
        with self.assertRaisesRegex(ValueError, "unavailable"):
            ctl.usb_request(c, "vivado", cdc=True)
        self.assertEqual(len(c.writes), 2)

    def test_vivado_identity_filter(self):
        uid = "ABcd12345678"
        short = ctl.cable_id(uid)
        self.assertEqual(short, ctl.cable_id(uid.lower()))
        normal = SimpleNamespace(ids=usb.MANAGED[0], serial=uid)
        ft = SimpleNamespace(ids=ctl.FTDI, serial=short)
        self.assertTrue(ctl.serial_matches(normal, short))
        self.assertTrue(ctl.serial_matches(ft, uid))
        self.assertFalse(ctl.serial_matches(ft, uid + "0"))
        self.assertTrue(ctl.control_path(r"\\?\hid#vid_0403&pid_6010&mi_02#00"))
        self.assertFalse(ctl.control_path(r"\\?\hid#vid_0403&pid_6010&mi_01#00"))
        mapped = {(ctl.FTDI, short.lower())}
        port = SimpleNamespace(vid=0x0403, pid=0x6010, interface=None, location="1-2:x.3",
                               serial_number=short)
        self.assertFalse(ctl.management_port(port))
        self.assertTrue(ctl.management_port(port, mapped))
        port.location = "1-2:x.1"
        self.assertFalse(ctl.management_port(port, mapped))

    def test_identity_rejects_busy_stale_and_compact(self):
        for code, seq, error in ((1, 1, "busy"), (2, 1, "not accepted"), (0, 0, "stale")):
            f = Mock()
            before = b"\x02MP\x01" + bytes(4) + b"\x0f" + bytes(7)
            f.read.side_effect = [report(), before, before[:6] + bytes([code, seq]) + before[8:]]
            with self.assertRaisesRegex(RuntimeError, error):
                ctl.usb_request(f, "wch-native")
        c = Console(b"OK mode=openocd active=idle caps=1b\n", b"OK usb=multi next=multi caps=09\n")
        with self.assertRaisesRegex(ValueError, "unavailable"):
            ctl.usb_request(c, "wch-native", cdc=True)
        self.assertEqual(c.writes, [b"status\r\n", b"usb\r\n"])

    def test_identity_console_switch(self):
        c = Console(b"OK mode=wch active=idle caps=10\n", b"OK usb=wch-native next=wch-native caps=0f\n",
                    b"OK next=linkdap\n")
        self.assertEqual(ctl.usb_request(c, "linkdap", cdc=True), (1, 2, 15))
        self.assertEqual(c.writes[-1], b"usb linkdap\r\n")

    def test_reenumeration_checks_report_and_usb_ids(self):
        answers = iter([((0x1a86, 0x8010), 2), ((0x1a86, 0x8012), 2)])

        @contextlib.contextmanager
        def connect(sn, cdc):
            self.assertEqual(sn, "only-this-one")
            ids, current = next(answers)
            yield current, ids

        with patch.object(ctl, "matching_device", side_effect=connect), patch.object(ctl.time, "sleep"), \
                patch.object(ctl, "usb_request", side_effect=lambda i, **_: (i, i, 15)) as query:
            self.assertEqual(ctl.usb_wait("only-this-one", 2), 15)
            self.assertEqual(query.call_count, 2)
        with self.assertRaisesRegex(ValueError, "unique serial"):
            ctl.change_usb("", "linkdap")

    def test_recovery_waits_out_disconnect_and_pending_identity(self):
        states = iter([None, (0, 1), (1, 1)])

        @contextlib.contextmanager
        def reconnect(sn, cdc):
            state = next(states)
            if state is None:
                raise OSError("gone")
            yield state, (0x1a86, 0x8010) if state[0] else (0x2fe3, 0x0206)

        with patch.object(ctl, "matching_device", side_effect=reconnect), patch.object(ctl.time, "sleep"), \
                patch.object(ctl, "usb_request", side_effect=lambda pair, **_: (*pair, 15)) as query:
            self.assertEqual(ctl.usb_wait("original", None), 15)
            self.assertEqual(query.call_count, 2)

    def test_failed_usb_cycle_restores_identity_and_protocol(self):
        @contextlib.contextmanager
        def attached(sn, cdc):
            yield "original", (0x2fe3, 0x0206)

        with patch.object(ctl, "matching_device", side_effect=attached), \
                patch.object(ctl, "usb_request", return_value=(0, 0, 15)), \
                patch.object(ctl, "control", return_value=ctl.describe(report(2))) as mode, \
                patch.object(ctl, "usb_wait", return_value=15) as wait, \
                patch.object(ctl, "change_usb", side_effect=[OSError("gone"), 0]) as change:
            with self.assertRaisesRegex(OSError, "gone"):
                ctl.usb_test("abc")
            wait.assert_called_once_with("abc", None, cdc=False)
            self.assertEqual(change.call_count, 2)
            change.assert_called_with("abc", "multi", cdc=False)
            mode.assert_called_with("original", "jtag")

    def test_missing_pyserial(self):
        with patch.dict(sys.modules, {"serial.tools.list_ports": None}):
            with self.assertRaisesRegex(RuntimeError, "pip install pyserial"):
                ctl.console_ports()

    def test_id_and_interface(self):
        path = r"\\?\HID#VID_2FE3&PID_0206&MI_05#7&01&0&0000#{0000}"
        self.assertTrue(ctl.control_path(path))
        self.assertTrue(ctl.control_path(path.lower().replace("05#", "05&col01#")))
        for bad in (path.replace("05#", "050#"), path.replace("05#", "01#"),
                    path.replace("0206", "0204"), path.replace("2FE3", "1A86")):
            self.assertFalse(ctl.control_path(bad))

    def test_cdc_selects_console_only(self):
        p = SimpleNamespace(vid=0x2fe3, pid=0x0206, interface=None)
        for key in ("2-3:x.3", "1-2.4:1.3"):
            p.location = key
            self.assertTrue(ctl.management_port(p))
        for key in ("2-3:x.1", "2-3:1.1", "1-1:1.30", None, "3-1"):
            p.location = key
            self.assertFalse(ctl.management_port(p))
        p.interface = "Multi-Probe Console"
        self.assertTrue(ctl.management_port(p))
        p.location = "2-3:x.1"
        self.assertFalse(ctl.management_port(p))
        p.location, p.interface = "1-2:x.3", "Target UART"
        self.assertFalse(ctl.management_port(p))
        p.vid, p.pid, p.interface = 0x1a86, 0x8010, "Multi-Probe Console"
        self.assertFalse(ctl.management_port(p))

    def test_two_wire_console(self):
        path = r"\\?\HID#VID_2FE3&PID_0207&MI_03#7&01&0&0000#{0000}"
        self.assertTrue(ctl.control_path(path))
        self.assertFalse(ctl.control_path(path.replace("MI_03", "MI_05")))
        p = SimpleNamespace(vid=0x2fe3, pid=0x0207, location="3-2:x.1", interface=None)
        self.assertTrue(ctl.management_port(p))
        p.location = "3-2:1.3"
        self.assertFalse(ctl.management_port(p))
        dev = Mock()
        dev.read.return_value = report(active=3, caps=0x1b)
        self.assertIn("active=rvswd", ctl.control(dev, None))
        with self.assertRaisesRegex(ValueError, "not available"):
            ctl.control(dev, "jtag")
        dev.write.assert_not_called()
        self.assertIn("caps=1b", ctl.console_exchange(Console(b"OK mode=rvswd active=idle caps=1b\n"), None))

    def test_selftest_pairs_same_probe(self):
        hid = Mock(serial="1A2B")
        a = SimpleNamespace(device="COM5", serial_number="1a2b")
        b = SimpleNamespace(device="COM6", serial_number="CDEF")
        with patch.object(ctl, "console_ports", return_value=[a, b]):
            self.assertEqual(ctl.paired_console(hid, None), "COM5")
            self.assertEqual(ctl.paired_console(hid, "auto"), "COM5")
            self.assertEqual(ctl.paired_console(hid, "com5"), "COM5")
            with self.assertRaisesRegex(ValueError, "found 0"):
                ctl.paired_console(hid, "com6")
            b.serial_number = "1A2B"
            with self.assertRaisesRegex(ValueError, "found 2"):
                ctl.paired_console(hid, "auto")
        with self.assertRaisesRegex(ValueError, "unique USB serial"):
            ctl.paired_console(Mock(serial=""), None)

    def test_selftest_busy_or_error(self):
        feature = Mock()
        feature.read.return_value = report(0, 1)
        with self.assertRaisesRegex(RuntimeError, "busy"):
            ctl.selftest(feature, Console())
        feature.write.assert_not_called()
        feature.read.return_value = report(1)
        original = ctl.describe(report(1))
        with patch.object(ctl, "control", side_effect=[ctl.describe(report()), original]) as control:
            with patch.object(ctl, "console_exchange", side_effect=[original, TimeoutError(), original]):
                with self.assertRaises(TimeoutError):
                    ctl.selftest(feature, Console())
                control.assert_called_with(feature, "swd")

    def test_hid_rejects_before_set(self):
        for bad in (report()[:-1], b"I" + report()[1:], report()[:3] + b"\x02" + report()[4:],
                    report()[:-1] + b"\x01", report(5), report(0, 5), report(error=3), report(caps=0),
                    report(caps=32), report(mode=1, active=2), report(active=2, caps=1), report(caps=27)):
            dev = Mock()
            dev.read.return_value = bad
            with self.assertRaises(ValueError):
                ctl.control(dev, "jtag")
            dev.write.assert_not_called()

    def test_hid_frame_and_sequence_wrap(self):
        dev = Mock()
        dev.read.side_effect = [report(0, 0, 0, 255), report(3, 0, 0, 0)]
        self.assertEqual(ctl.control(dev, "rvswd"), "OK mode=rvswd active=idle caps=1f")
        dev.write.assert_called_once_with(bytes.fromhex("01 4d 50 01 01 03 00") + bytes(9))
        self.assertEqual(dev.read.call_count, 2)

    def test_hid_ack_errors(self):
        for reply, reason in ((report(0, 1, 1, 1), "busy"), (report(2), "stale"),
                              (report(0, 0, 2, 1), "not applied"), (report(3, 0, 0, 1), "not applied")):
            dev = Mock()
            dev.read.side_effect = [report(), reply]
            with self.assertRaisesRegex(RuntimeError, reason):
                ctl.control(dev, "jtag")

    def test_hid_serial_selection(self):
        a, b = Mock(serial="A"), Mock(serial="B")
        b.read.return_value = report(active=4)
        with patch.object(ctl, "hid_features", return_value=[a, b]), contextlib.redirect_stdout(io.StringIO()) as out:
            with patch.object(sys, "argv", ["ctl", "mode", "swd"]), self.assertRaisesRegex(ValueError, "found 2"):
                ctl.main()
            with patch.object(sys, "argv", ["ctl", "--serial", "B", "status"]):
                ctl.main()
            self.assertIn("active=wch", out.getvalue())
            a.read.assert_not_called()
            a.write.assert_not_called()
            b.write.assert_not_called()

    def test_cdc_positive(self):
        c = Console(b"OK mode=openocd active=idle caps=1f\r\n", b"OK mode=jtag\r\n",
                    b"OK mode=jtag active=idle caps=1f\r\n")
        self.assertIn("mode=jtag", ctl.console_exchange(c, "jtag"))
        self.assertEqual(c.writes, [b"status\r\n", b"mode jtag\r\n", b"status\r\n"])

    def test_cdc_unexpected_input(self):
        for reply in (b"garbage\r\n", b"OK mode=unknown active=idle caps=1f\r\n",
                      b"OK mode=openocd active=idle caps=1b\r\n", b"OK mode=swd active=jtag caps=1f\n",
                      b"OK mode=swd active=idle caps=ff\n", b"partial"):
            c = Console(reply)
            with self.assertRaises((ValueError, TimeoutError)):
                ctl.console_exchange(c, "jtag")
            self.assertEqual(c.writes, [b"status\r\n"])

    def test_cdc_ack_and_recheck(self):
        status = b"OK mode=openocd active=idle caps=1f\r\n"
        for lines in ((b"ERR busy\n",), (b"OK mode=swd\n", status), (b"OK mode=wch\n",)):
            with self.assertRaises(RuntimeError):
                ctl.console_exchange(Console(status, *lines), "swd")


class WchLauncherTests(unittest.TestCase):
    @staticmethod
    def elf(*lmas, machine=243):
        ident = b"\x7fELF\x01\x01\x01".ljust(16, b"\0")
        header = struct.pack("<16sHHIIIIIHHHHHH", ident, 2, machine, 1, lmas[0], 52, 0,
                             0, 52, 32, len(lmas), 0, 0, 0)
        start = 52 + 32 * len(lmas)
        parts = [struct.pack("<8I", 1, start + i * 4, 0x20000000 if i else a, a, 4, 4,
                             6 if i else 5, 4) for i, a in enumerate(lmas)]
        return header + b"".join(parts) + bytes(len(lmas) * 4)

    def test_elf_load_mapping(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "example.elf"
            for address in (0, 0x800, 0x08000000, 0x08004000):
                p.write_bytes(self.elf(address, address + 8))
                self.assertEqual(launch.wch_elf_base(p, "ch32"), address & 0x08000000)
            p.write_bytes(self.elf(0x08000000, 0x08003000, machine=40))
            self.assertEqual(launch.wch_elf_base(p, "ch32f"), 0x08000000)

    def test_invalid_elf_never_opens_usb(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(usb, "adapters") as scan, \
                patch.object(launch.subprocess, "call") as server:
            self.opts.elf = Path(tmp) / "bad.elf"
            self.opts.stock_linke = True
            for raw in [b"bad", self.elf(0)[:63], self.elf(0)[:-1], self.elf(0, 0x08000100),
                        self.elf(0x07fff000, 0x08000000),
                        self.elf(0x20000000), self.elf(0xfffffff0), self.elf(0x08000000, machine=40)]:
                self.opts.elf.write_bytes(raw)
                with self.assertRaises(ValueError):
                    launch.run_wch(self.opts)
            self.opts.target = "ch32f"
            self.opts.elf.write_bytes(self.elf(0, machine=40))
            with self.assertRaisesRegex(ValueError, "0x08000000"):
                launch.run_wch(self.opts)
            scan.assert_not_called()
            server.assert_not_called()

    def test_mrs_elf_bank_without_load(self):
        with tempfile.TemporaryDirectory() as tmp, contextlib.redirect_stdout(io.StringIO()), \
                patch.object(launch, "mrs_openocd", return_value=Path(sys.executable)), \
                patch.object(usb, "adapters", return_value=[(usb.WCH_RV, "test")]), \
                patch.object(launch.subprocess, "call", return_value=0) as run:
            p = Path(tmp) / "WCH Project.elf"
            for base, name in ((0, "wch-riscv-alias.cfg"), (0x08000000, "wch-riscv-zephyr.cfg")):
                p.write_bytes(self.elf(base, base + 0x100))
                argv = ["probe_openocd.py", "--mrs", tmp, "--target", "ch32", "--elf", str(p)]
                with patch.object(sys, "argv", argv):
                    self.assertEqual(launch.main(), 0)
                cmd = run.call_args.args[0]
                self.assertIn(str(launch.LOCAL / name), cmd)
                self.assertNotIn(str(p), cmd)
                self.assertFalse(any(s.startswith(("load", "program", "flash write", "init")) for s in cmd))

    def test_elf_rejects_non_wch_backend(self):
        for options in (["--target", "ch32"], ["--backend", "wch", "--list"]):
            with patch.object(sys, "argv", ["probe_openocd.py", *options, "--elf", "demo.elf"]), \
                    contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                launch.main()

    def setUp(self):
        self.opts = SimpleNamespace(target="ch32", stock_linke=False, wch_winusb=False, dap_only=False,
                                    tcp_port=None, gdb_port=3333, scripts=None, transport=None,
                                    speed=None, check=False, inspect=False, serial=None,
                                    openocd=sys.executable, list=None)

    def test_mrs_component_paths(self):
        for windows, directory, name in (
                (False, "OpenOCD/OpenOCD/bin", "openocd"),
                (False, "MRS-linux-x64/resources/app/resources/linux/components/WCH/OpenOCD/OpenOCD/bin", "openocd"),
                (True, "MRSResources/components/WCH/OpenOCD/OpenOCD/bin", "openocd.exe"),
                (True, "toolchain/OpenOCD/bin", "openocd.exe")):
            with self.subTest(directory=directory), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp) / "MRS Test"
                folder = root / directory
                folder.mkdir(parents=True)
                exe = folder / name
                exe.touch(mode=0o755)
                with self.assertRaisesRegex(ValueError, "wch-riscv.cfg"):
                    launch.mrs_openocd(root, windows)
                (folder / "wch-riscv.cfg").touch()
                for where in (root, folder, folder.parent, exe):
                    self.assertEqual(launch.mrs_openocd(where, windows), exe.resolve())
                (root / "bin").mkdir()
                (root / "bin" / name).touch(mode=0o755)
                (root / "bin/wch-riscv.cfg").touch()
                with self.assertRaisesRegex(ValueError, "multiple MRS"):
                    launch.mrs_openocd(root, windows)
                with self.assertRaisesRegex(ValueError, "expected an MRS directory"):
                    launch.mrs_openocd(root / "bin/wch-riscv.cfg", windows)

    def test_mrs_cli_selects_wch_and_no_auto_download(self):
        for target, wire, ids in (("ch32", "sdi", (usb.WCH_RV,)), ("ch32f", "swd", (usb.WCH_DAP,))):
            args = ["probe_openocd.py", "--mrs", "MRS Toolchain", "--target", target, "--check"]
            with patch.object(sys, "argv", args), patch.object(launch, "mrs_openocd", return_value=Path(sys.executable)), \
                    patch.object(launch, "check_config", return_value="cpu") as check, \
                    patch.object(usb, "adapters") as scan, contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(launch.main(), 0)
                scan.assert_not_called()
                cmd = check.call_args.args[0]
                self.assertEqual(check.call_args.args[1], wire)
                self.assertIn("noinit", cmd)
                self.assertNotIn("init", cmd)
                self.assertNotIn("halt", cmd)
                if wire == "swd":
                    self.assertIn("cmsis_dap_vid_pid 0x1a86 0x8012", cmd)
                self.assertFalse(any("write_image" in arg or "program " in arg for arg in cmd))
            with patch.object(sys, "argv", args[:-1] + ["--inspect"]), \
                    patch.object(launch, "mrs_openocd", return_value=Path(sys.executable)), \
                    patch.object(usb, "adapters", return_value=[(ids[0], "MP")]), \
                    patch.object(launch.subprocess, "call", return_value=0) as run, \
                    contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(launch.main(), 0)
                self.assertIn("resume", run.call_args.args[0])

    def test_mrs_conflicting_modes(self):
        for invalid in (("--tcp-port", "4441"), ("--dap-only",), ("--wch-winusb",),
                        ("--backend", "upstream"), ("--scripts", "."), ("--openocd", "test")):
            with patch.object(sys, "argv", ["probe_openocd.py", "--target", "ch32", "--mrs", ".", *invalid]), \
                    patch.object(launch, "mrs_openocd") as resolve, contextlib.redirect_stderr(io.StringIO()), \
                    self.assertRaises(SystemExit):
                try:
                    launch.main()
                finally:
                    resolve.assert_not_called()

    def test_wch_usb_routes(self):
        for target, option, flavor, ids in (
                ("ch32", None, "wch-multi", usb.MANAGED),
                ("ch32", "stock_linke", "wch-x86", (usb.WCH_RV,)),
                ("ch32", "wch_winusb", "wch-winusb", (usb.WCH_RV,)),
                ("ch32f", None, "wch-multi", usb.MANAGED),
                ("ch32f", "stock_linke", "wch-x86", (usb.WCH_DAP,)),
                ("ch32f", "dap_only", "wch-multi", (usb.LEAN,))):
            opts = SimpleNamespace(**vars(self.opts))
            opts.target = target
            if option:
                setattr(opts, option, True)
            self.assertEqual(launch.wch_selection(opts), (flavor, ids))
            cmd, wire = launch.wch_command("openocd", ids, opts)
            self.assertIn("gdb_port 3333", cmd)
            self.assertNotIn("halt", cmd)
            self.assertFalse(any("write_image" in s or "program " in s for s in cmd))
            if target == "ch32f":
                self.assertEqual(wire, "swd")
                self.assertIn("cmsis_dap_usb interface 0", cmd)
                self.assertIn("cmsis_dap_vid_pid " + " ".join(f"0x{v:04x} 0x{p:04x}" for v, p in ids), cmd)
            else:
                self.assertEqual(wire, "sdi")
                self.assertIn(str(launch.LOCAL / "wch-riscv-zephyr.cfg"), cmd)

    def test_check_never_attaches(self):
        self.opts.check = self.opts.stock_linke = True
        result = SimpleNamespace(returncode=0, stdout="#0 : rv (wch_riscv) at 0x08000000\nMP_CONFIG sdi cpu\n")
        with patch.object(usb, "adapters") as scan, patch.object(launch.subprocess, "run", return_value=result) as run:
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(launch.run_wch(self.opts), 0)
            cmd = run.call_args.args[0]
            self.assertIn("noinit", cmd)
            self.assertNotIn("init", cmd)
            self.assertIn("gdb_port disabled", cmd)
            self.assertEqual(cmd[-1], "shutdown")
            result.stdout = result.stdout.replace("0x08000000", "0x00000000")
            with self.assertRaisesRegex(RuntimeError, "Flash bank"):
                launch.run_wch(self.opts)
            scan.assert_not_called()

    def test_inspect_and_identity_checks(self):
        self.opts.stock_linke = self.opts.inspect = True
        self.opts.serial = "probe1"
        with patch.object(usb, "adapters") as scan, patch.object(launch.subprocess, "call", return_value=0) as run:
            for probes in ([], [(usb.WCH_DAP, "PROBE1")], [(usb.WCH_RV, "other")],
                           [(usb.WCH_RV, "PROBE1"), (usb.WCH_RV, "other")]):
                scan.return_value = probes
                with self.assertRaisesRegex(ValueError, "exactly one"):
                    launch.run_wch(self.opts)
            run.assert_not_called()
            scan.return_value = [(usb.WCH_RV, "PROBE1"), (usb.MANAGED[0], "other")]
            self.assertEqual(launch.run_wch(self.opts), 0)
            cmd = run.call_args.args[0]
            self.assertLess(cmd.index("halt"), cmd.index("resume"))
            self.assertEqual(cmd[-1], "shutdown")
            self.assertFalse(any("flash write" in arg or "erase" in arg for arg in cmd))

    def test_incompatible_wch_modes(self):
        for key, value in (("target", "stm32f4x"), ("gdb_port", 65536), ("speed", 500),
                           ("transport", "jtag"), ("tcp_port", 4441), ("dap_only", True)):
            with patch.object(self.opts, key, value), self.assertRaises(ValueError):
                launch.wch_selection(self.opts)
        self.opts.target = "ch32f"
        for key, value in (("speed", 0), ("wch_winusb", True), ("transport", "jtag")):
            with patch.object(self.opts, key, value), self.assertRaises(ValueError):
                launch.wch_selection(self.opts)

    def test_external_vendor_exe_never_auto_selects_multi(self):
        with patch.object(usb, "adapters") as scan, patch.object(Path, "read_bytes", return_value=b"WCH"):
            for target in ("ch32", "ch32f"):
                self.opts.target = target
                with self.assertRaisesRegex(ValueError, "--wch-link"):
                    launch.run_wch(self.opts)
            scan.assert_not_called()


class MrsWorkspaceTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.elf = self.root / "GPIO Demo.elf"
        self.elf.write_bytes(WchLauncherTests.elf(0, 0x100))
        self.output = self.root / "MRS debug"
        self.gdb = self.root / "tool chain" / "gdb"

    def cli(self, *args, target="ch32"):
        argv = ["mrs_workspace.py", "--target", target, "--elf", str(self.elf), "--gdb", str(self.gdb)]
        with patch.object(sys, "argv", argv + list(map(str, args))), contextlib.redirect_stdout(io.StringIO()):
            mrs.main()

    def configs(self):
        return json.loads((self.output / ".mrs/launch.json").read_bytes())["configurations"]

    def test_symbols_only_by_default(self):
        with patch.object(mrs, "check_gdb"), patch.object(mrs.subprocess, "run") as run:
            self.cli("--output", self.output)
            run.assert_not_called()
        config, = self.configs()
        self.assertEqual(config["type"], "mrs-debugger")
        self.assertNotIn("preLaunchTask", config)
        self.assertFalse((self.output / ".mrs/tasks.json").exists())
        self.assertFalse((self.output / ".vscode").exists())
        warning = (self.output / "BREAKPOINTS.txt").read_text(encoding="utf-8")
        for text in ("rewrite target Flash", "CH32V003", "CH32V203", "hardware breakpoint"):
            self.assertIn(text, warning)
        self.assertTrue(config["openOCDCfg"]["skipDownloadBeforeDebug"])
        self.assertFalse(config["openOCDCfg"]["useLocalOpenOCD"])
        self.assertEqual(config["openOCDCfg"]["host"], "127.0.0.1")
        self.assertEqual(config["gdbCfg"]["commands"], [])
        self.assertIn("set architecture riscv:rv32", config["gdbCfg"]["options"])
        start = config["startup"]
        self.assertFalse(start["initCommands"]["initReset"] or start["debugInRAM"])
        self.assertFalse(any(start["runCommands"].values()))
        self.assertEqual(start["loadedFiles"]["symbolFile"], self.elf.as_posix())
        self.assertEqual(start["loadedFiles"]["executableFile"], "")

    def test_mrs_task_matches_offline_check(self):
        self.elf.write_bytes(WchLauncherTests.elf(0x08000000, machine=40))
        base = self.root / "MRS 3"
        svd = self.root / "test.svd"
        svd.touch()
        with patch.object(mrs, "check_gdb"), patch.object(mrs.subprocess, "run") as run:
            self.cli("--mrs", base, "--svd", svd, "--gdb-port", 3137, "--output", self.output, target="ch32f")
        config, = self.configs()
        self.assertEqual(config["architecture"], "ARM")
        self.assertFalse((self.output / "BREAKPOINTS.txt").exists())
        self.assertEqual(config["svdpath"], svd.as_posix())
        self.assertFalse(any("riscv" in op for op in config["gdbCfg"]["options"]))
        self.assertEqual(config["openOCDCfg"]["port"], 3137)
        task, = json.loads((self.output / ".mrs/tasks.json").read_bytes())["tasks"]
        self.assertEqual(task["type"], "process")
        self.assertEqual(task["command"], Path(sys.executable).absolute().as_posix())
        self.assertEqual(task["args"], ["-B", Path(launch.__file__).resolve().as_posix(), "--mrs",
                                        base.as_posix(), "--target", "ch32f", "--elf", self.elf.as_posix(),
                                        "--gdb-port", "3137"])
        run.assert_called_once_with([task["command"], *task["args"], "--check"], check=True, timeout=45)

    def test_opt_in_program_is_separate_and_halts(self):
        with patch.object(mrs, "check_gdb"), patch.object(mrs.subprocess, "run") as run, \
                patch.object(mrs.mrs_project, "download_image", return_value=(self.elf.read_bytes(), b"BIN")):
            self.cli("--mrs", self.root, "--add-download", "--output", self.output)
        self.assertEqual(run.call_args.args[0][-1], "--check")
        attach, flash = self.configs()
        self.assertIn("ERASE FLASH", flash["name"])
        self.assertTrue(attach["openOCDCfg"]["skipDownloadBeforeDebug"])
        self.assertFalse(attach["startup"]["loadedFiles"]["executableFile"])
        self.assertFalse(attach["startup"]["runCommands"]["runReset"])
        self.assertFalse(flash["openOCDCfg"]["skipDownloadBeforeDebug"])
        self.assertEqual(attach["startup"]["loadedFiles"]["symbolFile"], self.elf.as_posix())
        self.assertEqual(flash["startup"]["loadedFiles"]["symbolFile"], (self.output / "image.elf").as_posix())
        self.assertEqual(flash["startup"]["loadedFiles"]["executableFile"], (self.output / "load.elf").as_posix())
        self.assertEqual(launch.wch_elf_base(self.output / "load.elf", "ch32", require_origin=True), 0)
        cmds = flash["startup"]["runCommands"]
        self.assertTrue(cmds["runReset"])
        self.assertEqual(cmds["runResetType"], "halt")
        self.assertFalse(cmds["continue"])

    def test_studio_rv_load_elf_covers_whole_pages_and_preserves_entry(self):
        for base in (0, 0x08000000):
            header = bytearray(WchLauncherTests.elf(base, base + 0x400))
            struct.pack_into("<I", header, 24, base + 0x1ac)
            struct.pack_into("<I", header, 36, 5)
            for length in (436, 512, 4097, 77640, 480 * 1024):
                payload = (bytes(range(256)) * ((length + 255) // 256))[:length]
                data = mrs.mrs_project.rv_load_elf(header, payload, base)
                path = self.root / "load.elf"
                path.write_bytes(data)
                self.assertEqual(launch.wch_elf_base(path, "ch32", require_origin=True), base)
                self.assertEqual(data[:28], header[:28])
                self.assertEqual(struct.unpack_from("<I", data, 36)[0], 5)
                pt, pos, vma, lma, size, mem, flags, align = struct.unpack_from("<8I", data, 52)
                self.assertEqual((pt, vma, lma, mem, flags, align), (1, base, base, size, 5, 4))
                self.assertEqual(size, (length + 255) & ~255)
                self.assertEqual(data[pos:], payload.ljust(size, b"\xff"))
                table = struct.unpack_from("<I", data, 32)[0]
                self.assertEqual(struct.unpack_from("<10I", data, table + 40),
                                 (1, 1, 6, base, pos, size, 0, 0, 4, 0))
        with self.assertRaises(ValueError):
            mrs.mrs_project.rv_load_elf(WchLauncherTests.elf(0x08000000, machine=40), b"test", 0x08000000)

    def test_download_rejects_offset_image_or_no_bank(self):
        with patch.object(mrs.subprocess, "run") as run:
            for target, machine, address in (("ch32", 243, 0x800), ("ch32", 243, 0x08001000),
                                             ("ch32", 243, 0x08002000), ("ch32", 243, 0x2000),
                                             ("ch32f", 40, 0x08001000)):
                self.elf.write_bytes(WchLauncherTests.elf(address, machine=machine))
                with self.assertRaisesRegex(ValueError, "complete image"):
                    self.cli("--add-download", "--mrs", self.root, "--output", self.output, target=target)
            with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                self.cli("--add-download", "--check")
            run.assert_not_called()
        self.assertFalse(self.output.exists())

    def test_existing_folder_and_invalid_paths(self):
        self.output.mkdir()
        saved = self.output / "old.json"
        saved.write_bytes(b"preserve")
        with patch.object(mrs.subprocess, "run") as run:
            with self.assertRaisesRegex(ValueError, "new folder"):
                self.cli("--output", self.output)
            self.assertEqual(saved.read_bytes(), b"preserve")
            for field, value in (("--svd", self.root), ("--zephyr-base", self.elf),
                                 ("--gdb-port", 0), ("--gdb-port", 65536)):
                with self.assertRaises(ValueError):
                    self.cli(field, value, "--check")
            with self.assertRaisesRegex(ValueError, "unsupported path"):
                self.cli("--output", self.root / ("$" + "{workspaceFolder}"))
            with self.assertRaisesRegex(ValueError, "ELF"):
                self.cli("--output", self.root / "wrong", target="ch32f")
            run.assert_not_called()

    def test_kit_path_mapping_binds_to_elf_hash(self):
        elf = self.root / "symbols/demo.elf"
        elf.parent.mkdir()
        elf.write_bytes(self.elf.read_bytes())
        tree = self.root / "source/zephyr"
        main = tree / "apps/multi_probe/src/main.c"
        main.parent.mkdir(parents=True)
        main.touch()
        self.assertIsNone(mrs.kit_sources(elf, mrs.kit_record(elf)))
        entry = {"elf_sha256": hashlib.sha256(elf.read_bytes()).hexdigest()}
        (elf.parent / "manifest.json").write_text(json.dumps({"images": {"demo": entry}}))
        self.assertEqual(mrs.kit_sources(elf, mrs.kit_record(elf)), tree)
        cfg = mrs.launch_config("ch32", elf, self.gdb, 3333, zephyr=tree)
        self.assertIn(f'set substitute-path /zephyr "{tree.as_posix()}"', cfg["gdbCfg"]["options"])
        elf.write_bytes(elf.read_bytes() + b"changed")
        with self.assertRaisesRegex(ValueError, "manifest"):
            mrs.kit_record(elf)

    def test_gdb_architecture_and_no_online_commands(self):
        with patch.object(mrs.subprocess, "run") as run:
            run.return_value = SimpleNamespace(returncode=0, stdout='The target architecture is set to "arm".\n'
                                               'Symbols from "demo.elf".\n')
            with self.assertRaisesRegex(RuntimeError, "riscv symbols"):
                self.cli("--check")
            run.return_value.stdout = 'The target architecture is set to "riscv:rv32".\nSymbols from "demo.elf".'
            self.cli("--check")
            cmd = run.call_args.args[0]
            self.assertIn("-nx", cmd)
            self.assertIn("set auto-load off", cmd)
            self.assertIn("--symbols", cmd)
            self.assertFalse(any(s.startswith(("target ", "load", "monitor ")) for s in cmd))
            self.assertFalse(self.output.exists())

    def project(self, *, arm=False, download=False):
        if arm:
            self.elf.write_bytes(WchLauncherTests.elf(0x08000000, machine=40))
            self.gdb = self.root / "Toolchain/arm-none-eabi-gcc/bin/arm-none-eabi-gdb"
        else:
            self.gdb = self.root / "Toolchain/RISC-V Embedded GCC15/bin/riscv32-wch-elf-gdb.exe"
        flags = ["--mrs", self.root, "--add-download"] if download else []
        with patch.object(mrs, "check_gdb"), patch.object(mrs.subprocess, "run"), \
                patch.object(mrs.mrs_project, "download_image", return_value=(self.elf.read_bytes(), b"BIN")):
            self.cli("--output", self.output, "--mcu", "CH32F203C8T6" if arm else "ch32v303vct6",
                     "--gdb-port", "3367", "--zephyr-base", self.root, *flags, target="ch32f" if arm else "ch32")

    def project_files(self, write=False):
        base = self.output / ("ERASE-FLASH" if write else "symbols-only")
        name = "EraseFlash" if write else "MultiProbe"
        workspace = json.loads((base / ".mrs" / (name + ".mrs-workspace")).read_bytes())
        self.assertEqual(workspace["settings"]["mrs.workspace.type"], "project")
        self.assertEqual(workspace["folders"][-1]["path"], base.as_posix())
        self.assertTrue((base / (name + ".wvproj")).is_file())
        self.assertEqual(ET.parse(base / ".project").findtext("name"), name)
        self.assertIsNone(ET.parse(base / ".project").find(".//buildCommand"))
        opts = ET.parse(base / ".cproject").findall(".//option")
        attrs = {x.get("key").split(".")[-1]: x.get("value") for x in ET.parse(base / (name + ".launch")).getroot()}
        self.assertEqual(attrs["doStartGdbServer"], "false")
        self.assertEqual(attrs["doContinue"], "false")
        self.assertEqual(attrs["doFirstReset"], "false")
        self.assertEqual(attrs["loadSymbols"], "true")
        self.assertEqual(attrs["ipAddress"], "127.0.0.1")
        self.assertEqual(attrs["portNumber"], "3367")
        self.assertEqual(attrs["symbolsFileName"], ((base / "image.elf") if write else self.elf).as_posix())
        self.assertEqual(attrs["DEBUG_NAME"], self.gdb.as_posix())
        self.assertIn(f'set substitute-path /zephyr "{self.root.as_posix()}"', attrs["gdbClientOtherCommands"])
        config, = json.loads((base / ".mrs/launch.json").read_bytes())["configurations"]
        self.assertNotIn("preLaunchTask", config)
        self.assertEqual(config["startup"]["loadedFiles"]["executableFile"], attrs["imageFileName"])
        flash = (base / ".template").read_text()
        self.assertNotIn("Disable Code-Protect=true", flash)
        self.assertNotIn("Clear CodeFlash=true", flash)
        if not write:
            self.assertNotIn("=true", flash)
            self.assertFalse((base / "image.bin").exists())
            self.assertFalse((base / "image.elf").exists())
        return base, attrs, opts, flash

    def test_studio_project_rv(self):
        self.project()
        base, attr, opts, flash = self.project_files()
        self.assertIn("Mcu Type=CH32V30x", flash)
        self.assertIn("MCU=CH32V303VCT6", flash)
        self.assertIn("Address=0x08000000", flash)
        self.assertTrue(opts[0].get("value").endswith("rvGcc.15"))
        self.assertEqual(attr["gdbServerOther"], "-c noload")
        self.assertEqual(attr["loadImage"], "false")
        self.assertEqual(attr["imageFileName"], "")
        self.assertFalse((base / ".mrs/tasks.json").exists())
        self.assertEqual(list(self.output.iterdir()), [base])

    def test_studio_project_arm(self):
        self.project(arm=True)
        _, attr, opts, flash = self.project_files()
        self.assertIn("Mcu Type=CH32F20x", flash)
        self.assertIn("Address=0x08000000", flash)
        self.assertTrue(opts[0].get("value").endswith("armGcc.arm"))
        self.assertNotIn("riscv", attr["gdbClientOtherCommands"])
        self.assertEqual(attr["loadImage"], "false")
        self.assertEqual(attr["useFileForImage"], "false")
        self.assertEqual(attr["imageFileName"], "")

    def test_studio_isolated_write_project(self):
        self.project(download=True)
        original = self.elf.read_bytes()
        self.elf.write_bytes(b"newer build")
        for writing in (False, True):
            folder, attr, _, flash = self.project_files(writing)
            self.assertEqual(attr["loadImage"], str(writing).lower())
            self.assertEqual(attr["doSecondReset"], str(writing).lower())
            self.assertEqual(attr["imageFileName"], (folder / "load.elf").as_posix() if writing else "")
            self.assertEqual(attr["secondResetType"], "halt" if writing else "")
            task, = json.loads((folder / ".mrs/tasks.json").read_bytes())["tasks"]
            self.assertNotIn("runOptions", task)
            self.assertEqual(task["args"][-2:], ["--gdb-port", "3367"])
            self.assertEqual(task["args"][task["args"].index("--elf") + 1], attr["symbolsFileName"])
            if writing:
                self.assertEqual((folder / "image.elf").read_bytes(), original)
                self.assertEqual((folder / "image.bin").read_bytes(), b"BIN")
                self.assertTrue((folder / "load.elf").read_bytes().endswith(b"BIN" + b"\xff" * 253))
                for key in ("Program", "Verify", "Reset", "Erase All"):
                    self.assertIn(key + "=true", flash)
                self.assertIn("Target Path=image.bin", flash)

    def test_studio_download_uses_matching_objcopy(self):
        gdb = self.root / "arm-none-eabi-gdb.exe"
        objcopy = self.root / "arm-none-eabi-objcopy.exe"
        self.elf.write_bytes(WchLauncherTests.elf(0x08000000, machine=40))
        raw = self.elf.read_bytes()
        with self.assertRaisesRegex(ValueError, "full --mcu"):
            mrs.mrs_project.download_image(gdb, raw, "CH32F203")
        with self.assertRaisesRegex(ValueError, "objcopy"):
            mrs.mrs_project.download_image(gdb, raw, "CH32F203C8T6")
        objcopy.touch()

        def run(args, **kwargs):
            self.assertEqual(args[:4], [str(objcopy), "-O", "binary", "--gap-fill=0xff"])
            self.assertTrue(kwargs["check"])
            self.assertEqual(Path(args[-2]).read_bytes(), self.elf.read_bytes())
            Path(args[-1]).write_bytes(b"image content")

        with patch.object(mrs.subprocess, "run", side_effect=run):
            self.assertEqual(mrs.mrs_project.download_image(gdb, raw, "CH32F203C8T6"), (raw, b"image content"))

    def test_studio_rejects_linke_slot_before_objcopy(self):
        (self.root / "rv-objcopy").touch()
        with patch.object(mrs.subprocess, "run") as run:
            for address in (0x2000, 0x08002000):
                for part in (None, "CH32V305FBP6"):
                    with self.assertRaisesRegex(ValueError, "complete image"):
                        mrs.mrs_project.download_image(self.root / "rv-gdb", WchLauncherTests.elf(address), part)
            run.assert_not_called()

    def test_studio_linke_page_program_and_capacity_guard(self):
        settings = mrs.mrs_project._template("CH32V305FBP6", True)
        self.assertIn("Erase All=false", settings)
        self.assertIn("Program=true", settings)
        self.assertIn("Verify=true", settings)
        (self.root / "rv-objcopy").touch()
        for length in (0, 128 * 1024 + 1):
            with patch.object(mrs.subprocess, "run", side_effect=lambda args, **kw: Path(args[-1]).write_bytes(bytes(length))), \
                    self.assertRaisesRegex(ValueError, "size"):
                mrs.mrs_project.download_image(self.root / "rv-gdb", self.elf.read_bytes(), "CH32V305FBP6")

    def test_studio_image_family_limits(self):
        (self.root / "rv-objcopy").touch()
        for mcu, kib in (("CH32V203F6P6", 32), ("CH32F203C8T6", 64), ("CH32V303RBT6", 128),
                         ("CH32V203CCT6", 256), ("CH32V205RCT6", 256),
                         ("CH32F203VCT6", 288), ("CH32V307VCT6", 480)):
            for extra in (0, 1):
                buf = bytes(kib * 1024 + extra)
                with self.subTest(mcu=mcu, extra=extra), patch.object(
                        mrs.subprocess, "run", side_effect=lambda cmd, **kw: Path(cmd[-1]).write_bytes(buf)):
                    snapshot = WchLauncherTests.elf(0x08000000, machine=40 if mcu.startswith("CH32F") else 243)
                    args = self.root / "rv-gdb", snapshot, mcu
                    if extra:
                        with self.assertRaisesRegex(ValueError, "size"):
                            mrs.mrs_project.download_image(*args)
                    else:
                        self.assertEqual(mrs.mrs_project.download_image(*args)[1], buf)

    def test_studio_rejects_rebuild_during_generation(self):
        def rebuild(_):
            self.elf.write_bytes(WchLauncherTests.elf(0x08000000))

        original = self.elf.read_bytes()
        self.gdb = self.root / "Toolchain/RISC-V Embedded GCC15/bin/riscv32-wch-elf-gdb.exe"
        with patch.object(mrs, "check_gdb", side_effect=rebuild), patch.object(mrs.subprocess, "run"), \
                patch.object(mrs.mrs_project, "download_image", return_value=(original, b"BIN")) as convert, \
                self.assertRaisesRegex(ValueError, "ELF changed"):
            self.cli("--mrs", self.root, "--mcu", "CH32V303VCT6", "--add-download", "--output", self.output)
        self.assertEqual(convert.call_args.args[1], original)
        self.assertFalse(self.output.exists())

    def test_studio_kit_board_and_binary_checks_survive_source_override(self):
        data = self.elf.read_bytes()
        self.elf = self.root / "symbols/303-native.elf"
        self.elf.parent.mkdir()
        self.elf.write_bytes(data)
        entry = {"board": "ch32v303vct6_evt/ch32v303", "elf_sha256": hashlib.sha256(data).hexdigest(),
                 "bin_sha256": hashlib.sha256(b"BIN").hexdigest()}
        (self.elf.parent / "manifest.json").write_text(json.dumps({"images": {self.elf.stem: entry}}))
        self.gdb = self.root / "Toolchain/RISC-V Embedded GCC15/bin/riscv32-wch-elf-gdb.exe"
        flags = ["--mrs", self.root, "--zephyr-base", self.root, "--output", self.output, "--add-download"]
        with patch.object(mrs, "check_gdb"), patch.object(mrs.subprocess, "run"), \
                patch.object(mrs.mrs_project, "download_image", return_value=(data, b"different")) as convert:
            with self.assertRaisesRegex(ValueError, "kit board"):
                self.cli("--mcu", "CH32V305FBP6", *flags)
            convert.assert_not_called()
            with self.assertRaisesRegex(ValueError, "kit BIN"):
                self.cli("--mcu", "CH32V303VCT6", *flags)
            self.assertFalse(self.output.exists())
            convert.return_value = (data, b"BIN")
            self.cli("--mcu", "CH32V303VCT6", *flags)
            self.assertEqual((self.output / "ERASE-FLASH/image.bin").read_bytes(), b"BIN")

    def test_studio_sdk_registers_and_template(self):
        gdb = self.root / "Toolchain/RISC-V Embedded GCC12/bin/riscv-wch-elf-gdb"
        sdk = self.root / "SDK/default/RISC-V/CH32V317/NoneOS"
        sdk.mkdir(parents=True)
        svd = sdk / "CH32V317xx.svd"
        svd.touch()
        with zipfile.ZipFile(sdk / "CH32V317VCT.zip", "w") as archive:
            archive.writestr("test/.template", mrs.mrs_project._template("CH32V317VCT6", False))
        (sdk / "CH32V317-flash.json").touch()
        with contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertEqual(mrs.mrs_project.device_files(gdb, "CH32V317VCT6"), svd)
        self.assertNotIn("WARNING", output.getvalue())
        self.assertIn("Mcu Type=CH32V317", mrs.mrs_project._template("CH32V317VCT6", False))
        with self.assertRaisesRegex(ValueError, "exact part"):
            mrs.mrs_project.device_files(gdb, "CH32V317VCT7")

    def test_studio_list_mcus_offline(self):
        for mcu in ("CH32V203K8U7", "CH32V203CCT6", "CH32V305FBP6", "CH32F203C8T6"):
            core = "ARM" if mcu[4] == "F" else "RISC-V"
            root = self.root / "SDK/default" / core / mcu[:8] / "NoneOS"
            root.mkdir(parents=True, exist_ok=True)
            family, code = {"CH32V203": ("CH32V20x", 5), "CH32V305": ("CH32V30x", 6),
                            "CH32F203": ("CH32F203", 8)}[mcu[:8]]
            desc = {"type": family, "id": code, "flash_address": "0x08000000"}
            if mcu.startswith("CH32V203"):
                desc["special"] = {"mcu": "CH32V203CCT", "corresponding": dict(desc, type="CH32V205", id=206)}
            (root / (mcu[:8] + "-flash.json")).write_text(json.dumps(desc))
            with zipfile.ZipFile(root / (mcu[:-1] + ".zip"), "w") as z:
                z.writestr(".template", mrs.mrs_project._template(mcu, False))
        argv = ["mrs_workspace.py", "--mrs", str(self.root), "--list-mcus"]
        for flags in ([], ["--target", "ch32"]):
            with patch.object(sys, "argv", argv + flags), contextlib.redirect_stdout(io.StringIO()) as out, \
                    patch.object(mrs.subprocess, "run") as run, patch.object(usb, "adapters") as scan:
                mrs.main()
                run.assert_not_called()
                scan.assert_not_called()
            self.assertEqual("CH32F203C8T6" in out.getvalue(), not flags)
            for msg in ("CH32V203K8U7", "CH32V205", "two-wire V3B, fixed 256 KiB", "no Erase All"):
                self.assertIn(msg, out.getvalue())
            self.assertNotIn("CH32V205RCT6", out.getvalue())  # no matching archive

    def test_studio_part_override_uses_the_installed_zip_stem(self):
        gdb = self.root / "Toolchain/RISC-V Embedded GCC15/bin/riscv32-wch-elf-gdb.exe"
        root = self.root / "SDK/default/RISC-V/CH32V203/NoneOS"
        root.mkdir(parents=True)
        normal = {"type": "CH32V20x", "id": 5, "flash_address": "0x08000000"}
        alternate = {"type": "CH32V205", "id": 206, "flash_address": "0x08000000"}
        config = dict(normal, special={"mcu": "CH32V203CCT", "corresponding": alternate})
        descriptor = root / "CH32V203-flash.json"
        descriptor.write_text(json.dumps(config), encoding="utf-8-sig")
        for mcu, family in [("CH32V203CCT6", 206), ("CH32V203C8T6", 5)]:
            archive = root / (mcu[:-1] + ".zip")
            with zipfile.ZipFile(archive, "w") as z:
                z.writestr(".template", mrs.mrs_project._template(mcu, False))
            self.assertEqual(mrs.mrs_project._flash_control(archive, mcu)["id"], family)
            mrs.mrs_project.device_files(gdb, mcu, download=True)
        # The MCU is unchanged, but Studio resolves special.mcu against the
        # ZIP name. Using the full part in the override would select 0x05.
        config["special"]["mcu"] = "CH32V203CCT6"
        descriptor.write_text(json.dumps(config))
        with self.assertRaisesRegex(ValueError, "CH32V203CCT.zip.*CH32V205"):
            mrs.mrs_project.device_files(gdb, "CH32V203CCT6", download=True)
        self.assertIsNone(mrs.mrs_project.device_files(gdb, "CH32V203CCT6"))

    def test_studio_invalid_flash_control(self):
        mcu = "CH32V205VCT6"
        archive = self.root / "CH32V205VCT.zip"
        path = self.root / "CH32V205-flash.json"
        normal = {"type": "CH32V205", "id": 206, "flash_address": "0x08000000"}
        for record in [None, [], {}, dict(normal, id=5), dict(normal, id=206.0),
                       dict(normal, type="CH32V20x"), dict(normal, flash_address="0"),
                       dict(normal, special={"mcu": archive.stem}), dict(normal, special=17)]:
            with self.subTest(record=record), self.assertRaisesRegex(ValueError, "CH32V205-flash.json"):
                path.write_text(json.dumps(record))
                mrs.mrs_project._flash_control(archive, mcu)
        path.write_text("{invalid")
        with self.assertRaisesRegex(ValueError, "invalid Studio flash descriptor"):
            mrs.mrs_project._flash_control(archive, mcu)

    def test_studio_missing_descriptor_names_the_file_without_accessing_usb(self):
        gdb = self.root / "Toolchain/RISC-V Embedded GCC15/bin/riscv32-wch-elf-gdb.exe"
        root = self.root / "SDK/default/RISC-V/CH32V205/NoneOS"
        root.mkdir(parents=True)
        with zipfile.ZipFile(root / "CH32V205VCT.zip", "w") as z:
            z.writestr(".template", mrs.mrs_project._template("CH32V205VCT6", True))
        with contextlib.redirect_stdout(io.StringIO()) as output, patch.object(usb, "adapters") as scan:
            self.assertIsNone(mrs.mrs_project.device_files(gdb, "CH32V205VCT6", download=True))
            scan.assert_not_called()
        self.assertIn("Missing CH32V205-flash.json", output.getvalue())

    def test_studio_sdk_rejects_wrong_algorithm_and_invalid_archive(self):
        folder = self.root / "SDK/default/RISC-V/CH32V203/NoneOS"
        folder.mkdir(parents=True)
        (folder / "CH32V203-flash.json").touch()
        archive = folder / "CH32V203CCT.zip"
        archive.touch()
        with self.assertRaisesRegex(ValueError, "invalid Studio"):
            mrs.mrs_project.list_mcus([self.root], None)
        with zipfile.ZipFile(archive, "w") as z:
            tpl = mrs.mrs_project._template("CH32V203CCT6", False)
            z.writestr(".template", tpl.replace("CH32V205", "CH32V20x"))
        with self.assertRaisesRegex(ValueError, "programming algorithm"):
            mrs.mrs_project.list_mcus([self.root], None)
        with self.assertRaisesRegex(ValueError, "no matching"):
            mrs.mrs_project.list_mcus([self.root], "ch32f")

    def test_studio_v003_selects_single_wire_and_exact_part(self):
        gdb = self.root / "Toolchain/RISC-V Embedded GCC15/bin/riscv32-wch-elf-gdb.exe"
        for suffix in ("F4P6", "F4U6", "A4M6", "J4M6"):
            chip = "CH32V003" + suffix
            with contextlib.redirect_stdout(io.StringIO()) as out:
                self.assertEqual(mrs.mrs_project.component(chip, "ch32", gdb), "15")
            self.assertIn("single-wire", out.getvalue())
            for write in (True, False):
                tpl = mrs.mrs_project._template(chip, write)
                self.assertIn("DebugInterfaceMode=0\n", tpl)
                self.assertIn("Mcu Type=CH32V00x\n", tpl)
                self.assertIn(f"Program={str(write).lower()}\n", tpl)
        for suffix in ("", "C8T6", "F4P7", "Q4U6"):
            with self.assertRaisesRegex(ValueError, "exact CH32V003"):
                mrs.mrs_project.component("CH32V003" + suffix, "ch32", gdb)
        self.assertIn("DebugInterfaceMode=1\n", mrs.mrs_project._template("CH32V203C8T6", True))

    def test_studio_v003_requires_rve_and_respects_16k_boundary(self):
        (self.root / "rv-objcopy").touch()
        gdb, part = self.root / "rv-gdb", "CH32V003F4P6"
        raw = WchLauncherTests.elf(0x08000000)
        with patch.object(mrs.subprocess, "run") as run:
            with self.assertRaisesRegex(ValueError, "EF_RISCV_RVE"):
                mrs.mrs_project.download_image(gdb, raw, part)
            run.assert_not_called()
        rve = raw[:36] + struct.pack("<I", 9) + raw[40:]  # RVC and RVE
        for length in (16384, 16385):
            data = bytes(length)
            with self.subTest(length=length), patch.object(
                    mrs.subprocess, "run", side_effect=lambda cmd, **kw: Path(cmd[-1]).write_bytes(data)):
                if length == 16384:
                    self.assertEqual(mrs.mrs_project.download_image(gdb, rve, part), (rve, data))
                    load = mrs.mrs_project.rv_load_elf(rve, data, 0x08000000)
                    self.assertEqual(struct.unpack_from("<I", load, 36)[0], 9)
                else:
                    with self.assertRaisesRegex(ValueError, "limit 16384"):
                        mrs.mrs_project.download_image(gdb, rve, part)

    def test_studio_v203_distinguishes_newer_sdk_variant(self):
        gdb = self.root / "Toolchain/RISC-V Embedded GCC12/bin/riscv-wch-elf-gdb"
        with contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(mrs.mrs_project.component("CH32V203CCT6", "ch32", gdb), "12")
        self.assertIn("CH32V205", out.getvalue())
        self.assertIn("wch-native", out.getvalue())
        self.assertIn("Mcu Type=CH32V205", mrs.mrs_project._template("CH32V205RCT6", True))
        self.assertIn("Mcu Type=CH32V205", mrs.mrs_project._template("CH32V203CCT6", False))
        self.assertIn("Mcu Type=CH32V20x", mrs.mrs_project._template("CH32V203C8T6", True))
        for name in ("CH32V203CCT", "CH32V203AAA6", "CH32V203123456"):
            with self.assertRaisesRegex(ValueError, "full --mcu"):
                mrs.mrs_project.download_image(gdb, self.elf.read_bytes(), name)

    def test_studio_rejects_wrong_target_and_tool(self):
        with patch.object(mrs, "check_gdb") as check:
            for part in ("CH32F203", "CH32V003", "CH32V303\nReset=true", "", "CH32V303"):
                with self.assertRaises(ValueError):
                    self.cli("--mcu", part, "--output", self.output)
            check.assert_not_called()
        self.assertFalse(self.output.exists())

    def test_source_map_cross_host_and_quotes(self):
        src = self.root / "folder & sources"
        src.mkdir()
        with patch.object(mrs, "check_gdb"):
            self.cli("--source-map", r"C:\src tree", src, "--source-map", "/zephyr", self.root,
                     "--zephyr-base", src, "--output", self.output)
        config, = self.configs()
        opts = config["gdbCfg"]["options"]
        self.assertIn(f'set substitute-path "C:/src tree" "{src.as_posix()}"', opts)
        self.assertIn(f'set substitute-path "/zephyr" "{self.root.as_posix()}"', opts)
        self.assertFalse(any(s.startswith("set substitute-path /zephyr ") for s in opts))

    def test_source_map_rejects_unsafe_or_missing(self):
        with patch.object(mrs, "check_gdb") as check:
            for prefix in ("relative", '/a"', "/a\rload", "/a\nload", "/a\0b", "/$" + "{workspaceFolder}"):
                with self.assertRaises(ValueError):
                    self.cli("--source-map", prefix, self.root, "--check")
            with self.assertRaises(ValueError):
                self.cli("--source-map", "/x", self.output, "--check")
            with self.assertRaises(ValueError):
                self.cli("--source-map", "/x", self.root, "--source-map", "/x", self.root, "--check")
            check.assert_not_called()

    def test_debugger_discovery_and_ambiguous_layout(self):
        for windows, folder, suffix in ((True, "MRSResources/components/WCH", ".exe"),
                                        (False, "resources/app/resources/linux/components/WCH", "")):
            root = self.root / str(windows)
            for name, binary in (("RISC-V Embedded GCC15", "riscv32-wch-elf-gdb"),
                                 ("RISC-V Embedded GCC12", "riscv-wch-elf-gdb"),
                                 ("arm-none-eabi-gcc", "arm-none-eabi-gdb")):
                exe = root / folder / "Toolchain" / name / "bin" / (binary + suffix)
                exe.parent.mkdir(parents=True)
                exe.touch(mode=0o755)
            self.assertEqual(mrs.find_gdb(root, "ch32f", windows), exe)
            rv = mrs.find_gdb(root, "ch32", windows)
            self.assertEqual(rv.parent.parent.name, "RISC-V Embedded GCC15" if windows else "RISC-V Embedded GCC12")
            (root / rv.name).touch(mode=0o755)
            with self.assertRaisesRegex(ValueError, "multiple MRS"):
                mrs.find_gdb(root, "ch32", windows)


class OpenOcdTests(unittest.TestCase):
    def test_generic_inspection_uses_one_init_and_no_run_control(self):
        for wire in ("swd", "jtag"):
            args = SimpleNamespace(transport=wire, dap_only=False, serial=None, tcp_port=4441,
                                   speed=100, check=False, gdb_port=3333, inspect=True)
            root = Path("upstream")
            cmd, actual = launch.make_command("openocd", root, "st/stm32f4x", args)
            self.assertEqual(wire, actual)
            self.assertEqual(cmd.count("init"), 1)
            self.assertLess(cmd.index("transport select " + wire), cmd.index(str(root / "target/st/stm32f4x.cfg")))
            self.assertEqual(cmd[-8:], ["-f", str(launch.LOCAL / "inspect.cfg"), "-c", "init",
                                        "-c", "mp_inspect_cpus", "-c", "shutdown"])
            for part in ("gdb port disabled", "tcl port disabled", "telnet port disabled", "set MP_TCP_PORT 4441"):
                self.assertIn(part, cmd)
            for part in ("halt", "reset", "resume", "noinit", "mp_chipid"):
                self.assertNotIn(part, cmd)

    def test_inspection_requires_all_results_and_a_final_count(self):
        first = "MP_CPU a cortex_m halted\n"
        both = first + "MP_SKIP c aarch64 deferred\nMP_CPU b riscv running\n"
        one, two = "MP_INSPECT_DONE 1\n", "MP_INSPECT_DONE 2\n"
        with patch.object(launch.subprocess, "run") as run, contextlib.redirect_stdout(io.StringIO()) as out:
            run.return_value = subprocess.CompletedProcess([], 0, both + two + "shutdown command invoked\n")
            self.assertEqual(launch.inspect_cpus(["ocd"]), 0)
            self.assertIn("PASS OpenOCD inspected 2 CPU", out.getvalue())
            for text in ("", "MP_CONFIG swd a\n", "MP_INSPECT_DONE 0\n", first, both + one, one + first,
                         first + first + two, first + one + one, "MP_CPU a cortex_m unknown\n" + one,
                         first + "MP_FAILED b riscv not examined\n" + one, "a.cfg:1: Error: x\n" + first + one):
                run.return_value = subprocess.CompletedProcess([], 0, text)
                with self.subTest(text=text), self.assertRaises(RuntimeError):
                    launch.inspect_cpus(["ocd"])
            run.return_value = subprocess.CompletedProcess([], 1, first + one)
            with self.assertRaises(RuntimeError):
                launch.inspect_cpus(["ocd"])
            run.side_effect = subprocess.TimeoutExpired("ocd", 90)
            with self.assertRaises(subprocess.TimeoutExpired):
                launch.inspect_cpus(["ocd"])
            self.assertEqual(run.call_args.kwargs["timeout"], 90)

    def test_inspection_cli_no_usb_fallback(self):
        args = ["probe_openocd.py", "--target", "st/stm32f1x", "--tcp-port", "4441", "--inspect"]
        with patch.object(sys, "argv", args), patch.object(launch, "paths", return_value=("ocd", Path("scripts"))), \
                patch.object(launch, "targets", return_value=["st/stm32f1x"]), patch.object(usb, "adapters") as usbdev, \
                patch.object(launch, "check_config", side_effect=[RuntimeError("no SWD"), "a"]) as preview, \
                patch.object(launch, "inspect_cpus", return_value=0) as live, contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(launch.main(), 0)
            self.assertEqual([c.args[1] for c in preview.call_args_list], ["swd", "jtag"])
            self.assertTrue(all("noinit" in c.args[0] and "init" not in c.args[0] for c in preview.call_args_list))
            usbdev.assert_not_called()
            live.assert_called_once()
            self.assertIn("transport select jtag", live.call_args.args[0])
            self.assertIn("set MP_TCP_PORT 4441", live.call_args.args[0])

    def test_inspection_and_check_need_target(self):
        for action in ("--list", "--list-probes"):
            for op in ("--inspect", "--check"):
                with patch.object(sys, "argv", ["probe_openocd.py", action, op]), \
                        contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as err:
                    launch.main()
                self.assertEqual(err.exception.code, 2)

    @unittest.skipUnless(tkinter or TCL, "Tcl interpreter required for CPU poll tests")
    def test_inspection_tcl_multicore_failures_and_retry(self):
        script = (launch.LOCAL / "inspect.cfg").read_text(encoding="ascii") + r'''
            proc target {op} {return $::cpus}
            proc echo {msg} {append ::log $msg "\n"}
            proc sleep {n} {if {$n != 15} {error "bad wait"}}
            proc query {name op args} {
                switch $op {
                    cget {if {$name eq "ap"} {return mem_ap}; return cortex_m}
                    was_examined {return [expr {$name ni {late missing}}]}
                    examine_deferred {return [expr {$name eq "late"}]}
                    arp_poll {
                        incr ::polls
                        if {$name eq "bad"} {error "bus"}
                        if {$name in {ap late missing}} {error "unexpected poll"}
                    }
                    curstate {
                        if {$name eq "idle"} {return halted}
                        if {$name eq "stuck"} {return unknown}
                        if {$::polls == 1} {return reset}
                        if {$::polls == 2} {return unknown}
                        return running
                    }
                    default {error "unexpected command"}
                }
            }
            foreach n {ap late idle live missing bad stuck} {
                proc $n {op args} "query $n \$op"
            }
            set log ""
            foreach cpus {{live idle ap late} {ap late} {idle missing} {bad} {stuck}} {
                set polls 0
                set rc [catch mp_inspect_cpus]
                echo "result $rc $polls"
            }
        '''
        if TCL:
            with tempfile.TemporaryDirectory() as tmp:
                path = Path(tmp) / "inspect.tcl"
                path.write_text(script + "\nputs $log\n", encoding="ascii")
                result = subprocess.run([TCL, str(path)], capture_output=True, text=True, timeout=10)
                self.assertEqual(result.returncode, 0, result.stderr)
                log = result.stdout
        else:
            log = tkinter.Tcl().eval(script + "\nset log")
        self.assertEqual(log.strip().splitlines(), [
            "MP_CPU live cortex_m running", "MP_CPU idle cortex_m halted", "MP_SKIP ap mem_ap non-CPU",
            "MP_SKIP late cortex_m deferred", "MP_INSPECT_DONE 2", "result 0 4",
            "MP_SKIP ap mem_ap non-CPU", "MP_SKIP late cortex_m deferred", "result 1 0",
            "MP_CPU idle cortex_m halted", "MP_FAILED missing cortex_m not examined", "result 1 1",
            "MP_FAILED bad cortex_m poll failed bus", "result 1 1", "MP_FAILED stuck cortex_m unknown", "result 1 3"])

    def test_windows_serial_case(self):
        args = SimpleNamespace(stock_linke=False, tcp_port=None, serial="ABCD", dap_only=False)
        with patch.object(usb.os, "name", "nt"), patch.object(usb, "windows_ids") as ids, \
                patch.object(ctl, "win_hid_paths", return_value=["p1", "p2"]), \
                patch.object(ctl, "WinFeature", side_effect=[OSError(), Mock(serial="aBcD")]) as feature:
            ids.return_value = [r"USB\VID_2FE3&PID_0206\ABCD", r"USB\VID_2FE3&PID_0207\EFGH"]
            launch.check_adapter(args)
            self.assertEqual(args.serial, "aBcD")
            feature.assert_called_with("p2", metadata_only=True)

    def test_native_serial_case_after_switch(self):
        args = SimpleNamespace(stock_linke=True, tcp_port=None, serial="ABC", dap_only=False)
        with patch.object(usb.os, "name", "nt"), patch.object(usb, "windows_ids") as ids, \
                patch.object(usb, "managed_serials", return_value={"abc": "aBc"}):
            ids.return_value = [r"USB\VID_1A86&PID_8012\ABC", r"USB\VID_1A86&PID_8010\DEF"]
            self.assertEqual(list(usb.adapters(with_hid=True)), [(usb.WCH_DAP, "aBc"), (usb.WCH_RV, "DEF")])
            launch.check_adapter(args)
            self.assertEqual(args.serial, "aBc")

    def test_stock_dap_uses_bulk_and_only_its_own_pid(self):
        args = SimpleNamespace(transport="swd", dap_only=False, serial=None, tcp_port=None,
                               speed=500, check=True, gdb_port=3333, inspect=False, stock_linke=True)
        cmd, wire = launch.make_command("openocd", Path("scripts"), "st/stm32f4x", args)
        self.assertEqual(wire, "swd")
        self.assertIn("set MP_LINKDAP 1", cmd)
        self.assertNotIn("set MP_DAP_ONLY 1", cmd)
        self.assertNotIn("init", cmd)
        with patch.object(usb.os, "name", "nt"), patch.object(usb, "windows_ids") as ids, \
                patch.object(usb, "managed_serials", return_value={}):
            ids.return_value = [r"USB\VID_1A86&PID_8010\STOCK", r"USB\VID_2FE3&PID_0206\MP"]
            with self.assertRaisesRegex(ValueError, "LinkDAP"):
                launch.check_adapter(args)
            ids.return_value.append(r"USB\VID_1A86&PID_8012\DAP")
            launch.check_adapter(args)

    def test_choose_usb_before_init(self):
        args = SimpleNamespace(stock_linke=False, tcp_port=None, serial=None, dap_only=False)
        with patch.object(usb.os, "name", "nt"), patch.object(usb, "windows_ids") as ids, \
                patch.object(usb, "managed_serials", return_value={}):
            ids.return_value = [r"USB\VID_2FE3&PID_0206\A", r"USB\VID_2FE3&PID_0206&MI_05\C",
                                r"USB\VID_2FE3&PID_0207\B", r"USB\VID_2FE3&PID_0204\L"]
            with self.assertRaisesRegex(ValueError, "found 2"):
                launch.check_adapter(args)
            args.serial = "b"
            launch.check_adapter(args)
            args.dap_only = True
            with self.assertRaisesRegex(ValueError, "found 0"):
                launch.check_adapter(args)
            args.serial = None
            launch.check_adapter(args)
            args.tcp_port = 4441
            ids.reset_mock()
            launch.check_adapter(args)
            ids.assert_not_called()

    def test_targets(self):
        available = ["st/stm32f4x", "x/y", "z/y"]
        for value in ("stm32f4x", "target/st/stm32f4x.cfg", "st/stm32f4x"):
            self.assertEqual(launch.choose(value, available), "st/stm32f4x")
        self.assertEqual(launch.choose("ch32", available), launch.CH32)
        for name in ("ch32f", "target/multi-probe-ch32f.cfg"):
            self.assertEqual(launch.choose(name, available), launch.CH32F)
        for invalid in ("y", "../st/stm32f4x", "x/y;shutdown", "C:/other"):
            with self.assertRaises(ValueError):
                launch.choose(invalid, available)

    def test_command(self):
        args = SimpleNamespace(transport=None, dap_only=False, serial="abc123", tcp_port=None,
                               speed=1000, check=True, gdb_port=3333, inspect=False)
        cmd, transport = launch.make_command("openocd", Path("scripts"), launch.CH32, args)
        self.assertEqual(transport, "jtag")
        self.assertIn("adapter speed 500", cmd)
        self.assertIn("set MP_SERIAL abc123", cmd)
        self.assertIn("noinit", cmd)
        self.assertNotIn("init", cmd)
        self.assertEqual(cmd[-1], "shutdown")
        with patch.object(args, "check", False):
            live, _ = launch.make_command("openocd", Path("scripts"), "nxp/test", args)
            self.assertTrue(any("init_targets" in arg for arg in live))
            self.assertNotIn("noinit", live)
        for field, bad in (("transport", "swd"), ("tcp_port", 4441), ("serial", "a;init"),
                           ("speed", 0), ("gdb_port", 65536), ("dap_only", True)):
            with patch.object(args, field, bad), self.assertRaises(ValueError):
                launch.make_command("openocd", Path("scripts"), launch.CH32, args)

    def test_ch32f_debug_on_linkdap_and_multi(self):
        args = SimpleNamespace(transport=None, dap_only=False, serial=None, tcp_port=None,
                               speed=500, check=False, gdb_port=3333, inspect=True, stock_linke=True)
        cmd, mode = launch.make_command("openocd", Path("upstream"), launch.CH32F, args)
        self.assertEqual(mode, "swd")
        self.assertIn("set MP_LINKDAP 1", cmd)
        self.assertIn(str(launch.LOCAL / "target/multi-probe-ch32f.cfg"), cmd)
        self.assertIn("halt", cmd)
        self.assertIn("mp_release", cmd)
        self.assertNotIn("set MP_TCP_PORT 4441", cmd)
        with patch.object(args, "transport", "jtag"), self.assertRaisesRegex(ValueError, "SWD"):
            launch.make_command("openocd", Path("upstream"), launch.CH32F, args)
        args.stock_linke, args.inspect, args.check = False, False, True
        check, _ = launch.make_command("openocd", Path("upstream"), launch.CH32F, args)
        self.assertIn("noinit", check)
        self.assertNotIn("set MP_LINKDAP 1", check)
        self.assertNotIn("halt", check)
        self.assertNotIn("mp_release", check)

    def test_bridge_helpers_for_kit_and_source(self):
        with tempfile.TemporaryDirectory() as d, patch.object(rv.shutil, "which", return_value=None):
            base = Path(d)
            tools = base / "apps/multi_probe/tools"
            tools.mkdir(parents=True)
            alongside = base / "build-probe-tools"
            alongside.mkdir()
            for platform, filename in (("win32", "linke-rv.exe"), ("linux", "linke-rv")):
                with self.assertRaisesRegex(ValueError, "missing"):
                    rv.find_worker(tools, platform)
                built = alongside / filename
                built.touch(mode=0o755)
                local = tools / "win32" / filename if platform == "win32" else tools / filename
                local.parent.mkdir(exist_ok=True)
                self.assertEqual(rv.find_worker(tools, platform), built)
                local.touch(mode=0o755)
                self.assertEqual(rv.find_worker(tools, platform), local)
                with self.assertRaisesRegex(ValueError, "missing"):
                    rv.find_worker(base / "kit/subdir/tools", platform)

    def test_bridge_path_linux_only(self):
        with tempfile.TemporaryDirectory() as d:
            tools = Path(d) / "tools"
            with patch.object(rv.shutil, "which", return_value=str(tools.parent / "linke-rv")) as which:
                self.assertEqual(rv.find_worker(tools, "linux"), (tools.parent / "linke-rv").resolve())
                with self.assertRaisesRegex(ValueError, "missing linke-rv.exe"):
                    rv.find_worker(tools, "win32")
                with self.assertRaisesRegex(ValueError, "Windows or Linux"):
                    rv.find_worker(tools, "unknown")
                which.assert_called_once_with("linke-rv")

    def test_worker_frames(self):
        good = rv.HEADER.pack(b"DAP\0", 2, 1, 0) + b"\x00\xf0"
        source = io.BytesIO(good)
        self.assertEqual(rv.packet(lambda n: source.read(1), 1), good)
        self.assertIsNone(rv.packet(source.read, 1))
        for header in (b"invalid", good[:-1], good[:4] + b"\x01\x02\x01\0", good[:6] + b"\x02\x00",
                       good[:7] + b"\x01", good[:4] + b"\x00\x00\x01\0"):
            with self.assertRaises((ValueError, OSError)):
                rv.packet(io.BytesIO(header).read, 1)


if __name__ == "__main__":
    unittest.main()
