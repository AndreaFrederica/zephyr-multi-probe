#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Exercise cable selection, EEPROM checks and recovery without accessing USB."""
from pathlib import Path
import struct
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import ftdi_check as ft  # noqa: E402
import probe_ctl as ctl  # noqa: E402
import probe_usb as usb  # noqa: E402

SN = "4861D5"


def eeprom():
    data = bytearray(128)
    struct.pack_into("<6H", data, 0, 0x801, 0x403, 0x6010, 0x700, 0x3280, 8)
    data[24] = 0x46
    for n, (offset, value) in enumerate(((26, "Xilinx"), (40, "rev1a_22"), (58, SN))):
        size = len(value) * 2 + 2
        data[14 + 2*n:16 + 2*n] = bytes([128 + offset, size])
        data[offset:offset + size] = bytes([size, 3]) + value.encode("utf-16-le")
    data[72:74] = b"\x02\x03"
    data[76:91] = b"\x03\x00JXZephyr\x00MPZ\x00"
    return update_checksum(data)


def update_checksum(data):
    value = 0xaaaa
    for word, in struct.iter_unpack("<H", data[:-2]):
        value ^= word
        value = (value * 2) % 65536 + (value >= 32768)
    data[-2:] = value.to_bytes(2, "little")
    return bytes(data)


class Driver:
    def __init__(self):
        self.names = [b"ELSE01A", (SN + "B").encode(), (SN + "A").encode()]
        self.flags = 0
        self.kind = 6
        self.fail = -1
        self.data = eeprom()
        self.ops = []

    def FT_CreateDeviceInfoList(self, total):
        total._obj.value = len(self.names)
        return 0

    def FT_GetDeviceInfoDetail(self, idx, flags, kind, ident, loc, sn, desc, current):
        sn.value = self.names[idx]
        flags._obj.value = self.flags
        kind._obj.value = self.kind
        ident._obj.value = 0x04036010
        return 0

    def FT_OpenEx(self, sn, option, dev):
        self.ops.append((sn.value, option))
        dev._obj.value = 0x5678
        return 0

    def FT_ReadEE(self, dev, i, word):
        self.ops.append((dev.value, i))
        word._obj.value = struct.unpack_from("<H", self.data, i * 2)[0]
        return 4 if self.fail == i else 0

    def FT_SetBitMode(self, dev, mask, mode):
        self.ops.append((dev.value, mask, mode))
        return 0

    def FT_Close(self, dev):
        self.ops.append((dev.value, "closed"))
        return 0


class Config(dict):
    bNumInterfaces = 5


class Bulk(list):
    bInterfaceClass = bInterfaceSubClass = bInterfaceProtocol = 255


class CableTests(unittest.TestCase):
    def test_archive(self):
        data = eeprom()
        self.assertEqual(ctl.cable_id("ABcd12345678"), SN)
        self.assertEqual(ft.validate(data, SN.lower()), int.from_bytes(data[-2:], "little"))
        for bad, sn in ((data, "000000"), (data[:-1], SN), (bytes(128), SN), (data[:-2] + b"ZZ", SN)):
            with self.assertRaises(ValueError):
                ft.validate(bad, sn)
        for index in (0, 2, 4, 6, 14, 15, 24, 26, 47, 78, 86):
            bad = bytearray(data)
            bad[index] ^= 1
            with self.assertRaises(ValueError):
                ft.validate(update_checksum(bad), SN)
        with self.assertRaises(ValueError):
            ft.check("ABC")

    def test_windows(self):
        for release in (True, False):
            api = Driver()
            self.assertEqual(ft.read_d2xx(SN, api, release=release), eeprom())
            self.assertEqual(api.ops, [(b"4861D5A", 1)] + [(0x5678, i) for i in range(64)] +
                             ([(0x5678, 0, 0)] if release else []) + [(0x5678, "closed")])

    def test_windows_reject(self):
        for key, val in (("names", []), ("names", [b"4861D5A"] * 2), ("flags", 1), ("kind", 8),
                         ("fail", 42), ("data", bytes(128))):
            api = Driver()
            setattr(api, key, val)
            with self.assertRaises((ValueError, OSError)):
                ft.read_d2xx(SN, api, release=True)
            if key in ("data", "fail"):
                self.assertEqual(api.ops[-1], (0x5678, "closed"))
                self.assertNotIn((0x5678, 0, 0), api.ops)
            else:
                self.assertFalse(api.ops)

    def test_libusb(self):
        for release, mps in ((False, 64), (True, 512)):
            dev = Mock(bcdDevice=0x700, serial_number=SN)
            cfg = Config({(i, 0): Bulk(SimpleNamespace(bmAttributes=2, bEndpointAddress=ep, wMaxPacketSize=mps)
                                       for ep in (0x81 + 2*i, 2 + 2*i)) for i in range(2)})
            dev.get_active_configuration.return_value = cfg
            data = eeprom()
            dev.ctrl_transfer.side_effect = [data[i:i+2] for i in range(0, 128, 2)] + ([0] if release else [])
            fake = Mock()
            with patch.dict(sys.modules, {"usb": fake, "usb.util": fake.util}), \
                    patch.object(usb, "devices", return_value=[dev]) as get:
                self.assertEqual(ft.read_usb(SN, release=release), data)
                self.assertEqual([c.args for c in dev.ctrl_transfer.call_args_list],
                                 [(0xc0, 0x90, 0, i, 2) for i in range(64)] +
                                 ([(0x40, 0x0b, 0, 1, b"")] if release else []))
                self.assertEqual(fake.util.claim_interface.call_count, int(release))
                fake.util.dispose_resources.assert_called_once_with(dev)
                if release:
                    fake.util.claim_interface.assert_called_once_with(dev, 0)
                cfg[(1, 0)][1].bEndpointAddress = 1
                with self.assertRaisesRegex(ValueError, "endpoints"):
                    ft.read_usb(SN)
                get.return_value = [dev, dev]
                with self.assertRaisesRegex(ValueError, "found 2"):
                    ft.read_usb(SN)

    def test_management_guard(self):
        idle = b"\x01MP\x01\x02\x00\x00\x00\x04" + bytes(7)
        active = idle[:5] + b"\x02" + idle[6:]
        identity = b"\x02MP\x01\x04\x04\x00\x00\x1f" + bytes(7)
        dev = Mock(ids=ctl.FTDI, serial=SN)
        with patch.object(ctl, "hid_features", return_value=[dev]) as devices, \
                patch.object(ft, "check", return_value="PASS") as check:
            dev.read.side_effect = [idle, identity, idle]
            self.assertIn("scan", ctl.vivado_check(SN))
            check.assert_called_once_with(SN, release=False)
            check.reset_mock()
            dev.read.side_effect = [active, identity, active]
            with self.assertRaisesRegex(RuntimeError, "busy"):
                ctl.vivado_check(SN)
            devices.return_value = [dev, dev]
            with self.assertRaisesRegex(ValueError, "found 2"):
                ctl.vivado_check(SN, release=True)
            devices.return_value = [SimpleNamespace(ids=usb.MANAGED[0], serial="ABcd12345678")]
            with self.assertRaisesRegex(ValueError, "usb vivado"):
                ctl.vivado_check(SN, release=True)
            check.assert_not_called()
            devices.return_value = [dev]
            dev.read.side_effect = [active, identity, active, idle]
            self.assertIn("idle", ctl.vivado_check(SN, release=True))
            check.assert_called_once_with(SN, release=True)
            dev.write.assert_not_called()


if __name__ == "__main__":
    unittest.main()
