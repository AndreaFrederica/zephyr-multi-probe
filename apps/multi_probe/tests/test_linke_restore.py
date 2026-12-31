#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""USB host and external rescue tests. No system devices or vendor bytes."""
from contextlib import nullcontext, redirect_stderr, redirect_stdout
from dataclasses import replace
import hashlib
import io
from pathlib import Path
import struct
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import linke_restore as r  # noqa: E402
import wch_board as wch  # noqa: E402

SN = "123456781011121314151617"
UID = bytes.fromhex(SN)
BOARD = r.iap.BOARD
CHIP = 0x30520518
RAW = bytes(range(256)) * 34 + b"end of test image"
HASH = hashlib.sha256(RAW).digest()
IMAGE = r.Image(19, RAW, HASH)
TOKEN = UID + b"\x13" + HASH
TARGET = wch.Target(CHIP, "785634121312111017161514", 0, 128)


def report(phase=0, minor=0, offset=0, *, error=0, devid=CHIP, uid=UID, flags=4, digest=bytes(32)):
    return b"\5MPR\1" + struct.pack("<BBBII12sI32s", phase, error, minor, offset, devid, uid, flags, digest)


class Hid:
    serial = SN.upper()
    ids = r.usb.LINKE_RESTORE

    def __init__(self):
        self.writes = []
        self.phase = r.IDLE
        self.pos = self.reads = self.minor = 0
        self.alter = lambda reply: reply

    def read(self, number):
        assert number == 5
        self.reads += 1
        flags = 4
        if self.phase == r.READY and self.reads >= 3 or self.phase == r.WRITING and self.pos == 0 and self.reads == 1:
            flags |= 1
        if self.phase == r.VERIFIED:
            flags |= 2
        digest = HASH if self.phase in (r.READY, r.VERIFIED, r.COMPLETE) else bytes(32)
        return self.alter(report(self.phase, self.minor, self.pos, flags=flags, digest=digest))

    def write(self, data):
        self.writes.append(data)
        key, op, size, rev, pos = struct.unpack_from("<BBBBI", data)
        assert (key, rev, len(data)) == (5, 1, 64) and not any(data[8 + size:])
        assert pos == self.pos
        payload = data[8:8 + size]
        if op not in (r.CHECK_DATA, r.WRITE_DATA):
            assert payload == TOKEN
        if op == r.BEGIN:
            self.phase, self.minor = r.PREVIEW, 19
        elif op == r.ARM:
            assert self.phase == r.READY and self.reads >= 3
            self.phase, self.pos = r.WRITING, 0
        elif op in (r.CHECK_DATA, r.WRITE_DATA):
            assert self.phase == (r.PREVIEW if op == r.CHECK_DATA else r.WRITING)
            assert size == min(56, len(RAW) - pos, 256 - pos % 256) and payload == RAW[pos:pos + size]
            self.pos += size
            if self.pos == len(RAW):
                self.phase = r.READY if op == r.CHECK_DATA else r.VERIFIED
        elif op == r.FINISH:
            assert self.phase == r.VERIFIED
            self.phase = r.COMPLETE
        else:
            assert op == r.REBOOT and self.phase == r.COMPLETE
        self.reads = 0


class Running:
    serial = SN
    ids = r.usb.MANAGED[0]
    mode = pending = active = 0
    capability = b"\x04MP\1RST\1" + struct.pack("<II", CHIP, 0)

    def read(self, number=1):
        return {1: b"\1MP\1" + bytes((0, self.active, 0, 0, 31)) + bytes(7),
                2: b"\2MP\1" + bytes((self.mode, self.pending, 0, 0, 31)) + bytes(7),
                4: self.capability}[number]


class Host(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        self.file = self.folder / r.iap.FULL
        self.file.write_bytes(RAW)
        self.dev = Hid()
        for cm in (patch.dict(r.RELEASES, {19: (len(RAW), HASH.hex())}, clear=True),
                   redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO())):
            cm.__enter__()
            self.addCleanup(cm.__exit__, None, None, None)

    def test_exact_image_and_untrusted_names(self):
        self.assertEqual(r.read_image(self.folder), IMAGE)
        self.assertEqual(r.read_image(self.file), IMAGE)
        self.assertEqual(r.identify(RAW.ljust(128 * 1024, b"\x19")), IMAGE)
        for bad in (bytearray(RAW), RAW[8192:], RAW[:-1], RAW + b"\0", bytes(len(RAW)),
                    bytes(128 * 1024), RAW[:-1] + b"?", b"x" + RAW[1:]):
            with self.assertRaises(ValueError):
                r.identify(bad)
        self.file.write_bytes(RAW[8192:])
        with self.assertRaises(ValueError):
            r.read_image(self.file)

    def test_archive_unique_member(self):
        archive = self.folder / "stock.ZIP"
        for matches in (1, 2, 0):
            with zipfile.ZipFile(archive, "w") as z:
                z.writestr("../ignored.exe", bytes(1024))
                z.writestr("lib/" + r.iap.APP, RAW[8192:])
                for i in range(matches):
                    z.writestr(f"a/{i}\\" + r.iap.FULL.upper(), RAW)
            if matches == 1:
                self.assertEqual(r.read_image(archive), IMAGE)
                self.assertFalse((self.folder / "lib").exists())
            else:
                with self.assertRaises(ValueError):
                    r.read_image(archive)
        with zipfile.ZipFile(archive, "w") as z:
            z.writestr(r.iap.FULL, RAW + bytes(10))
        with self.assertRaises(ValueError):
            r.read_image(archive)

    def test_strict_identity_and_status(self):
        for s in (None, "", "ABCDEF", "0" * 24, "F" * 24, "39e339e3" * 3, SN + "1", "z" * 24):
            with self.assertRaises(ValueError):
                r.valid_serial(s)
        for raw in (report()[:-1], report() + b"0", report(7), report(error=9), report(uid=bytes(12)),
                    report(devid=0x30300504), report(flags=0), report(flags=12), b"xxx" + report()[3:]):
            with patch.object(self.dev, "read", return_value=raw), self.assertRaises(ValueError):
                r.status(self.dev, SN)
        self.assertEqual(r.status(self.dev, SN.upper()).flags, 4)
        self.dev.serial = "1" * 24
        with self.assertRaises(ValueError):
            r.status(self.dev, SN)

    def test_running_capability(self):
        for mode, ids in ((0, r.usb.MANAGED[0]), (1, r.usb.WCH_RV), (2, r.usb.WCH_DAP), (3, r.usb.MANAGED[0])):
            dev = Running()
            dev.ids, dev.mode, dev.pending = ids, mode, mode
            self.assertEqual(r.check_running(dev), (SN, mode))
        for field, value in (("active", 1), ("pending", 2), ("ids", r.usb.WCH_RV), ("capability", bytes(16)),
                             ("capability", Running.capability[:-4] + bytes((1, 0, 0, 0)))):
            dev = Running()
            setattr(dev, field, value)
            with self.assertRaises(ValueError):
                r.check_running(dev)

    def test_windows_hid_filter(self):
        prefix = r"\\?\hid#vid_2fe3&pid_0208"
        for suffix in ("#dev", "&mi_00#dev", "&col01#dev", "&mi_00&col01#dev"):
            self.assertTrue(r.recovery_path((prefix + suffix).upper()))
            self.assertFalse(r.ctl.control_path(prefix + suffix))
        for path in (prefix + "&mi_05#dev", prefix + "0#bad", prefix[:-1] + "6#dev", "bad" + prefix + "#"):
            self.assertFalse(r.recovery_path(path))

    def test_two_passes_and_reboot(self):
        r.transfer(self.dev, SN, IMAGE, write=True)
        ops = [b[1] for b in self.dev.writes]
        for op in (r.BEGIN, r.ARM, r.FINISH, r.REBOOT):
            self.assertEqual(ops.count(op), 1)
        self.assertEqual(ops.count(r.CHECK_DATA), ops.count(r.WRITE_DATA))
        self.assertEqual(ops[-2:], [r.FINISH, r.REBOOT])
        self.dev.writes.clear()
        with self.assertRaises(RuntimeError):
            r.transfer(self.dev, SN, IMAGE)
        self.assertFalse(self.dev.writes)
        r.transfer(self.dev, SN, IMAGE, write=True)
        self.assertEqual(self.dev.writes, [r.message(r.REBOOT, len(RAW), TOKEN)])

    def test_preview_and_timeout_do_not_arm(self):
        r.transfer(self.dev, SN, IMAGE)
        self.assertEqual({p[1] for p in self.dev.writes}, {r.BEGIN, r.CHECK_DATA})
        dev = Hid()
        with self.assertRaises(TimeoutError):
            r.transfer(dev, SN, IMAGE, write=True, timeout=0)
        self.assertFalse(any(p[1] >= r.ARM for p in dev.writes))

    def test_metadata_changed_no_io(self):
        for image in (replace(IMAGE, minor=22), replace(IMAGE, digest=bytes(32))):
            with self.assertRaises(ValueError):
                r.transfer(self.dev, SN, image, write=True)
        self.assertFalse(self.dev.writes)
        with self.assertRaises(ValueError):
            r.message(r.WRITE_DATA, 0, bytes(57))

    def test_bad_ack_stops_without_retry(self):
        for phase, offset in ((r.PREVIEW, 8), (r.PREVIEW, 7), (r.PREVIEW, 6), (r.PREVIEW, 5),
                              (r.READY, 32), (r.WRITING, 8), (r.VERIFIED, 32), (r.COMPLETE, 32),
                              (r.VERIFIED, 28), (r.COMPLETE, 28)):
            dev = Hid()

            def alter(reply):
                buf = bytearray(reply)
                if dev.phase == phase:
                    buf[offset] ^= 2 if offset == 28 else 1
                return buf

            dev.alter = alter
            with self.assertRaises(RuntimeError):
                r.transfer(dev, SN, IMAGE, write=True)
            self.assertEqual(len(dev.writes), len(set(dev.writes)))
            self.assertNotIn(r.REBOOT, [p[1] for p in dev.writes])
            if phase < r.COMPLETE:
                self.assertNotIn(r.FINISH, [p[1] for p in dev.writes])

    def test_usb_disconnect_stops(self):
        with patch.object(self.dev, "write", side_effect=OSError("USB")) as send:
            with self.assertRaises(OSError):
                r.transfer(self.dev, SN, IMAGE, write=True)
            send.assert_called_once()

    def test_cli_requires_explicit_write(self):
        with patch.object(r, "open_recovery") as opened, patch.object(r, "confirm_stock") as confirm:
            r.main([str(self.file)])
            for argv in (["--restore"], ["--restore", "--serial", SN], ["--list"], ["--preview"],
                         ["--serial", SN, "--confirm-board", BOARD], ["--rest", "--serial", SN],
                         ["--restore", "--serial", SN, "--confirm-board", BOARD, "--confirm-sha256", "ab"]):
                with self.assertRaises(SystemExit):
                    r.main([str(self.file)] + argv)
            opened.assert_not_called()
            confirm.assert_not_called()
            opened.return_value = nullcontext((self.dev, "port"))
            r.main([str(self.file), "--preview", "--serial", SN])
            confirm.assert_not_called()
            opened.return_value = nullcontext((Hid(), "port"))
            r.main([str(self.file), "--restore", "--serial", SN.upper(), "--confirm-board", BOARD,
                    "--confirm-sha256", HASH.hex().upper()])
            confirm.assert_called_once_with("port", 19)

    def test_probe_location_and_duplicates(self):
        with patch.object(r, "recovery_devices", return_value=[self.dev, Hid()]):
            with self.assertRaisesRegex(ValueError, "more than one"), r.open_recovery(SN):
                self.fail()
        with patch.object(r, "find_recovery", return_value=self.dev), patch.object(r, "locate", return_value="P"):
            with r.open_recovery(SN) as found:
                self.assertEqual(found, (self.dev, "P"))
        dev = Running()
        dev.mode = dev.pending = 3
        with patch.object(r, "find_recovery", side_effect=[None, self.dev]), \
                patch.object(r, "locate", side_effect=["A", "B"]), \
                patch.object(r.ctl, "matching_device", return_value=nullcontext((dev, dev.ids))), \
                patch.object(r.ctl, "usb_wait", return_value=31):
            with self.assertRaisesRegex(ValueError, "different USB port"), r.open_recovery(SN):
                self.fail()
        self.assertFalse(self.dev.writes)

    def test_stock_runtime_version_is_separate(self):
        with patch.object(r.iap, "wait_for_port", return_value=r.usb.WCH_RV), \
                patch.object(r.iap, "query_at", side_effect=[19, 24, ValueError("not stock")]) as query:
            r.confirm_stock("P", 19)
            query.assert_called_once_with(r.usb.WCH_RV, "P")
            for _ in range(2):
                with self.assertRaisesRegex(RuntimeError, "runtime unconfirmed"):
                    r.confirm_stock("P", 19)

    def test_external_rescue(self):
        commands = []
        saved = self.folder / "backup.bin"

        def run(work, command, **kwargs):
            commands.append(command)
            if "dump_image code.bin" in command:
                (work / "code.bin").write_bytes(b"\x97" * 131072)
            else:
                self.assertTrue(saved.is_file())
                self.assertLess(command.index("0x40022020"), command.index("flash write_image"))
                self.assertLess(command.index("verify_image code.bin"), command.index("flash write_image"))
                self.assertNotIn("unprotect", command)
                (work / "result.bin").write_bytes((work / "image.bin").read_bytes())

        ocd = SimpleNamespace(run=run, identify=lambda work: TARGET)
        for bad, raw, board in ((replace(TARGET, devid=0x30300514), RAW, BOARD),
                                (replace(TARGET, capacity=64), RAW, BOARD), (TARGET, RAW, "other"),
                                (TARGET, RAW[8192:], BOARD), (TARGET, RAW.ljust(131072, b"\0"), BOARD),
                                (replace(TARGET, obr=2), RAW, BOARD), (TARGET, RAW[:-1], BOARD)):
            with self.assertRaises(ValueError):
                wch.install(ocd, self.folder, bad, raw, saved, TARGET.uid, stock_board=board)
        self.assertFalse(commands)
        self.assertFalse(saved.exists())
        argv = ["wch_board.py", "--multi", "restore-stock", str(self.file), "--backup", str(saved),
                "--confirm-uid", TARGET.uid, "--confirm-board", BOARD]
        with patch.object(wch, "OpenOCD", return_value=ocd), patch.object(sys, "argv", argv):
            wch.main()
        self.assertEqual(len(commands), 2)
        self.assertEqual(saved.stat().st_size, 131072)


if __name__ == "__main__":
    unittest.main()
