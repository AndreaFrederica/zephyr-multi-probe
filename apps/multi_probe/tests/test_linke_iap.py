#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Offline LinkE IAP tests. Never open a USB device, even on failure."""
import contextlib
import ctypes
import io
import json
from pathlib import Path
import struct
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import linke_iap as iap

RV = iap.probe_usb.WCH_RV
DAP = iap.probe_usb.WCH_DAP
IAP = iap.IAP
OK = bytes(2)
START = b"\x81\x02\0\0"
END = b"\x83\x02\0\0"


class Peer:
    """Independent receiver with a running address and mandatory intervening ACKs."""

    def __init__(self, expected):
        self.expected = expected
        self.flash = bytearray()
        self.verified = 0
        self.pending = self.ended = self.started = False
        self.packets = []

    def write(self, packet):
        if self.pending or self.ended:
            raise ValueError("unexpected packet")
        self.packets.append(packet)
        if packet == START and not self.started:
            self.started = True
        elif packet == END and self.verified == len(self.expected):
            self.ended = True
            return len(packet)
        else:
            verify = len(self.flash) == len(self.expected)
            pos = self.verified if verify else len(self.flash)
            count = min(len(self.expected) - pos, 60)
            header = bytes([0x82 if verify else 0x80, count, pos % 256, (pos // 256) % 256])
            if not self.started or not count or packet != header + self.expected[pos:pos + count]:
                raise ValueError(f"invalid stream at {pos}")
            if verify:
                if packet[4:] != self.flash[pos:pos + count]:
                    raise ValueError("verify mismatch")
                self.verified += count
            else:
                self.flash.extend(packet[4:])
        self.pending = True
        return len(packet)

    def read(self):
        if not self.pending:
            raise ValueError("unexpected read")
        self.pending = False
        return OK


class TransferTests(unittest.TestCase):
    def test_boundaries(self):
        for size in (1, 59, 60, 61, 65535, 65536, 65537, 99388, 102700, iap.LIMIT):
            with self.subTest(size=size):
                data = (bytes(range(251)) * (size // 251 + 1))[:size]
                receiver = Peer(data)
                iap.transfer(receiver, data)
                self.assertTrue(receiver.ended)
                self.assertFalse(receiver.pending)
                self.assertEqual(receiver.flash, data)
                self.assertEqual(receiver.verified, size)
                self.assertEqual(len(receiver.packets), 2 + 2 * ((size + 59) // 60))
                if size >= 99388:
                    self.assertEqual(receiver.packets[1094][:4], bytes.fromhex("803c2c00"))

    def test_bad_length_or_mutable_buffer(self):
        dev = Mock()
        for data in (b"", bytes(iap.LIMIT + 1), bytearray(512)):
            with self.assertRaises(ValueError):
                iap.transfer(dev, data)
        dev.write.assert_not_called()

    def test_strict_reply_and_no_end(self):
        for count in range(5):  # start, two writes and two verifies
            for bad in (b"", b"\0", bytes(3), b"\1\0", b"\0\1", TimeoutError()):
                dev = Mock(write=Mock(side_effect=len), read=Mock(side_effect=[OK] * count + [bad]))
                with self.assertRaises(OSError):
                    iap.transfer(dev, bytes(61))
                self.assertEqual(dev.write.call_count, count + 1)
                self.assertNotIn(END, [call.args[0] for call in dev.write.call_args_list])

    def test_short_writes_are_never_retried(self):
        for count in range(4):
            dev = Mock(write=Mock(side_effect=[4, 5, 5][:count] + [0]), read=Mock(return_value=OK))
            with self.assertRaisesRegex(OSError, "short write"):
                iap.transfer(dev, b"x")
            self.assertEqual((dev.write.call_count, dev.read.call_count), (count + 1, count))

    def test_invalid_stream_order(self):
        peer = Peer(b"abc")
        peer.write(START)
        with self.assertRaises(ValueError):
            peer.write(START)
        peer.read()
        for packet in (END, b"\x82\3\0\0abc", b"\x80\3\1\0abc", b"\x80\3\0\0ab"):
            with self.assertRaises(ValueError):
                peer.write(packet)


class SelectionTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)
        self.data = bytes(range(251)) * 10
        self.full = b"\xff" * 8192 + self.data
        self.key = iap.digest(self.data)
        self.files = {iap.APP: self.data, iap.FULL: self.full,
                      "wchlink.wcfg": b"[WCHLINK]\nLinkName=Default\n[Default]\nCH32V307Ver=44\n"}
        for name, contents in self.files.items():
            (self.folder / name).write_bytes(contents)
        # Synthetic data is accepted only inside this test, with a mocked USB layer.
        self.enterContext(patch.dict(iap.RELEASES, {24: (len(self.data), self.key, iap.digest(self.full))}, clear=True))
        self.scan = self.enterContext(patch.object(iap, "attached", return_value=(RV, 7, "sample")))
        self.query = self.enterContext(patch.object(iap, "query_at", side_effect=[19, 24]))
        self.wait = self.enterContext(patch.object(iap, "wait_for_port", side_effect=[IAP, RV]))
        self.peer = Peer(self.data)
        self.opener = Mock(return_value=contextlib.nullcontext(self.peer))
        for name in ("windows_iap", "libusb_iap"):
            self.enterContext(patch.object(iap, name, self.opener))
        self.out = self.enterContext(contextlib.redirect_stdout(io.StringIO()))
        self.enterContext(contextlib.redirect_stderr(io.StringIO()))
        self.offline = ["--firmware-dir", str(self.folder)]
        self.write = ["--update-stock", "--confirm-board", iap.BOARD, "--confirm-sha256", self.key]

    def test_default_is_offline(self):
        iap.main(self.offline)
        self.assertIn(self.key, self.out.getvalue())
        self.scan.assert_not_called()
        self.opener.assert_not_called()

    def test_confirmation_and_directory_required(self):
        for flags in ([], self.write, self.offline + self.write[:1], self.offline + ["--update"],
                      self.offline + self.write[:-1] + ["0" * 64],
                      self.offline + self.write[:2] + ["WCH-LinkS"] + self.write[3:],
                      ["--slot", "linke-slot.bin"] + self.write):
            with self.assertRaises(SystemExit):
                iap.main(flags)
        self.scan.assert_not_called()
        self.opener.assert_not_called()

    def test_reject_full_raw_wrong_release_or_modified_pair(self):
        for delta in ({iap.APP: self.full}, {iap.FULL: self.data},
                      {iap.FULL: bytes(8192) + self.data}, {iap.APP: bytes(12)},
                      {iap.APP: self.data + b"x", iap.FULL: self.full + b"x"},
                      {"wchlink.wcfg": self.files["wchlink.wcfg"].replace(b"44", b"43")}):
            for name, data in delta.items():
                (self.folder / name).write_bytes(data)
            with self.assertRaises(ValueError):
                iap.main(self.offline + self.write)
            for name in delta:
                (self.folder / name).write_bytes(self.files[name])
        self.scan.assert_not_called()
        self.opener.assert_not_called()

    def test_exact_stock_only(self):
        iap.main(self.offline + self.write)
        self.assertTrue(self.peer.ended)
        self.assertEqual(self.peer.flash, self.data)
        self.assertNotEqual(self.peer.flash, self.full)
        self.opener.assert_called_once_with(7)
        self.assertEqual([c.args for c in self.query.call_args_list], [(RV, 7), (RV, 7)])
        self.assertIn("2.24 is running", self.out.getvalue())

    def test_unidentified_or_newer_device(self):
        for ids in (None, IAP, DAP, (0x1a86, 0x55e0)):
            self.scan.return_value = (ids, 7, "") if ids else None
            with self.assertRaises(ValueError):
                iap.main(self.offline + self.write)
        self.scan.return_value = (RV, 7, "")
        self.query.side_effect = [24, 25]
        for _ in range(2):
            with self.assertRaises(ValueError):
                iap.main(self.offline + self.write)
        self.wait.assert_not_called()
        self.opener.assert_not_called()

    def test_reenumeration_failure_no_repeat_write(self):
        self.query.side_effect = [19, 23]
        with self.assertRaisesRegex(ValueError, "different firmware"):
            iap.main(self.offline + self.write)
        self.assertEqual(self.peer.packets.count(START), 1)
        self.assertEqual(self.peer.packets.count(END), 1)

    def test_slot_header_sidecar_and_interrupts(self):
        path = self.folder / "linke-slot.bin"
        data = bytearray(1500)
        data[:12] = bytes.fromhex("6f00801a130000006f00c01a")
        struct.pack_into("<103I", data, 12, *([iap.BASE + 452] * 103))
        data[424:432] = bytes.fromhex("b72200086780421b")
        data.extend(b"[multi_probe wch_linke/ch32v305 slot]")
        meta = {"board": "wch_linke/ch32v305", "placement": "slot", "mode": "wch-native",
                "address": "0x08002000", "bytes": len(data)}

        def save(payload):
            path.write_bytes(payload)
            meta["sha256"] = {path.name: iap.digest(payload)}
            path.with_suffix(".json").write_text(json.dumps(meta), encoding="utf-8")

        save(data)
        iap.main(["--slot", str(path)])
        path.write_bytes(bytes(len(data)))
        with self.assertRaises(ValueError):
            iap.slot_image(path)
        for pos in (0, 4, 8, 12, 420, 424, 428, len(data) - 1):
            broken = data.copy()
            broken[pos] ^= 1
            save(broken)
            with self.assertRaises(ValueError):
                iap.slot_image(path)
        meta["address"] = "0x08000000"
        save(data)
        with self.assertRaises(ValueError):
            iap.slot_image(path)
        self.scan.assert_not_called()


class PortTests(unittest.TestCase):
    def test_only_linke_versions(self):
        for model in (1, 2, 3, 4, 5, 0x12, 0x85):
            raw = bytes([0x82, 0x0d, 4, 2, 19, model, 0])
            if model in (2, 0x12):
                self.assertEqual(iap.check_linke(raw), 19)
            else:
                with self.assertRaises(ValueError):
                    iap.check_linke(raw)
            for bad in (raw + b"x", raw[1:], raw[:6] + b"\1"):
                with self.assertRaises(ValueError):
                    iap.check_linke(bad)

    def test_matching_location_and_timeout(self):
        with patch.object(iap.time, "sleep"), patch.object(iap, "attached") as scan:
            scan.side_effect = [(RV, 2, ""), None, (IAP, 2, ""), (IAP, 3, ""), (IAP, 3, "")]
            self.assertEqual(iap.wait_for_port(2, (IAP,), 2), IAP)
            with self.assertRaises(ValueError):
                iap.wait_for_port(2, (IAP,), 2)
            with self.assertRaises(ValueError):
                iap.at_port(IAP, 2)
            with self.assertRaises(TimeoutError):
                iap.wait_for_port(2, (IAP,), 0)

    def test_windows_query_refuses_compatibility_and_serial_change(self):
        raw = bytes.fromhex("82 0d 04 02 13 12 00")
        with patch.object(iap, "os", SimpleNamespace(name="nt")), \
                patch.object(iap.probe_usb, "windows_ids") as nodes, \
                patch.object(iap, "at_port", return_value="example") as port, \
                patch.object(iap.wch_info, "windows_query", return_value=raw) as query:
            for mi in ("03", "05"):
                nodes.return_value = [rf"USB\VID_1a86&PID_8010&MI_{mi}\child"]
                with self.assertRaisesRegex(ValueError, "Multi-Probe"):
                    iap.query_at(RV, 7)
            query.assert_not_called()
            nodes.return_value = [r"USB\VID_1a86&PID_8010&MI_01\child"]
            self.assertEqual(iap.query_at(RV, 7), 19)
            query.assert_called_once_with("example")
            port.side_effect = ["example", "changed"]
            with self.assertRaisesRegex(ValueError, "changed during"):
                iap.query_at(RV, 7)

    def test_libusb_query_checks_management_and_address(self):
        class Config(list):
            bNumInterfaces = 3

        cfg = Config([SimpleNamespace(bInterfaceNumber=i) for i in range(3)])

        class Probe:
            address, serial_number = 7, "sample"

            def __getitem__(self, index):
                assert index == 0
                return cfg

        raw = bytes.fromhex("82 0d 04 02 18 12 01")
        with patch.object(iap, "os", SimpleNamespace(name="posix")), \
                patch.object(iap, "at_port", return_value=Probe()) as port, \
                patch.object(iap.wch_info, "libusb_query", return_value=raw) as query:
            cfg.bNumInterfaces = 6
            with self.assertRaisesRegex(ValueError, "Multi-Probe"):
                iap.query_at(RV, 7)
            query.assert_not_called()
            cfg.bNumInterfaces = 3
            self.assertEqual(iap.query_at(DAP, 7), 24)
            query.assert_called_once_with(*DAP, expected_serial="sample")
            port.side_effect = [Probe(), SimpleNamespace(address=9, serial_number="sample")]
            with self.assertRaisesRegex(ValueError, "changed during"):
                iap.query_at(DAP, 7)
            with self.assertRaisesRegex(ValueError, "bootloader"):
                iap.query_at(IAP, 7)

    def test_only_transient_enumeration_errors_retry(self):
        with patch.object(iap.time, "sleep"), patch.object(iap, "attached") as scan:
            scan.side_effect = [OSError("port unavailable"), None, (IAP, 4, ""), ValueError("ambiguous")]
            self.assertEqual(iap.wait_for_port(4, (IAP,), 3), IAP)
            with self.assertRaisesRegex(ValueError, "ambiguous"):
                iap.wait_for_port(4, (IAP,), 3)

    def test_windows_parent_only(self):
        parent = r"USB\VID_4348&PID_55E0\test"
        child = r"USB\VID_4348&PID_55E0&MI_00\test"
        with patch.object(iap, "os", SimpleNamespace(name="nt")), \
                patch.object(iap.probe_usb, "windows_ids") as scan, \
                patch.object(iap, "windows_location", return_value="port"):
            scan.return_value = [parent, child]
            self.assertEqual(iap.attached(), (IAP, "port", "test"))
            for extra in (parent + "2", parent.replace("4348", "1a86"), r"USB\VID_1A86&PID_8010\id"):
                scan.return_value = [parent, extra]
                with self.assertRaises(ValueError):
                    iap.attached()

    def test_linux_multiple_probes(self):
        with patch.object(iap, "os", SimpleNamespace(name="posix")), \
                patch.object(iap.probe_usb, "devices") as scan:
            dev = SimpleNamespace(bus=1, port_numbers=(2, 3))
            scan.side_effect = [[dev], [], [], [], [dev], [], [dev], []]
            self.assertEqual(iap.attached(), (IAP, (1, (2, 3)), dev))
            with self.assertRaises(ValueError):
                iap.attached()

    def test_libusb_endpoint_and_release(self):
        dev = Mock()
        dev.ctrl_transfer.side_effect = [next(iter(iap.DEVICES)), iap.CONFIG]
        dev.get_active_configuration.return_value.bConfigurationValue = 1
        dev.write.return_value = 4
        dev.read.return_value = OK
        fake = SimpleNamespace(util=Mock())
        with patch.dict(sys.modules, {"usb": fake, "usb.util": fake.util}), \
                patch.object(iap, "at_port", return_value=dev):
            with iap.libusb_iap(7) as obj:
                self.assertEqual(obj.write(START), 4)
                self.assertEqual(obj.read(), OK)
            dev.write.assert_called_once_with(2, START, timeout=iap.TIMEOUT)
            dev.read.assert_called_once_with(0x82, 64, timeout=iap.TIMEOUT)
            fake.util.claim_interface.assert_called_once_with(dev, 0)
            fake.util.dispose_resources.assert_called_once_with(dev)

    def test_ch375_lengths_and_close(self):
        dll = Mock()
        dll.CH375OpenDevice.return_value = 7

        def reply(data):
            def cb(index, *args):
                buf, length = args[-2:]
                self.assertEqual(index, 0)
                self.assertGreaterEqual(length._obj.value, len(data))
                ctypes.memmove(buf, data, len(data))
                length._obj.value = len(data)
                return 1
            return cb

        def send(index, ep, buf, size):
            self.assertEqual((index, ep, buf.raw[:size._obj.value]), (0, 2, START))
            return 1

        dll.CH375GetDeviceDescr.side_effect = reply(next(iter(iap.DEVICES)))
        dll.CH375GetConfigDescr.side_effect = reply(iap.CONFIG)
        dll.CH375ReadEndP.side_effect = reply(OK)
        dll.CH375WriteEndP.side_effect = send
        with patch.object(ctypes, "WinDLL", create=True, return_value=dll), patch.object(iap, "at_port"):
            with iap.windows_iap(7) as obj:
                self.assertEqual(obj.write(START), 4)
                self.assertEqual(obj.read(), OK)
            self.assertEqual(dll.CH375ReadEndP.call_args.args[:2], (0, 2))
            dll.CH375SetTimeout.assert_called_once_with(0, iap.TIMEOUT, iap.TIMEOUT)
            dll.CH375GetConfigDescr.side_effect = reply(iap.CONFIG[:-1])
            with self.assertRaisesRegex(ValueError, "USB descriptors"), iap.windows_iap(7):
                self.fail("bad config must never be opened")
            self.assertEqual(dll.CH375CloseDevice.call_count, 2)
            self.assertEqual(dll.CH375WriteEndP.call_count, 1)

    def test_reject_isp_and_wrong_endpoints(self):
        for device in iap.DEVICES:
            iap.check_descriptors(device, iap.CONFIG)
            for dev, config in ((device.replace(b"\x48\x43", b"\x86\x1a"), iap.CONFIG),
                                (device, iap.CONFIG.replace(b"\x82", b"\x83")),
                                (device, iap.CONFIG[:-1]), (device, iap.CONFIG + b"\0")):
                with self.assertRaises(ValueError):
                    iap.check_descriptors(dev, config)


if __name__ == "__main__":
    unittest.main()
