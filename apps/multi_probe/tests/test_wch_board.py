#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Installation guard tests. No USB access or OpenOCD process."""
import contextlib
import io
import json
from pathlib import Path
import shutil
import struct
from subprocess import run as run_tcl
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

try:
    import tkinter
except ImportError:
    tkinter = None

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import wch_board as wch  # noqa: E402
import linke_restore  # noqa: E402

UID = "123456781234567812345678"
V303 = wch.Target(0x30300514, UID, 0x03fffefc, 288)
LINKE = wch.Target(0x30520518, UID, 0, 128)
TCL = shutil.which("jimsh") or (shutil.which("tclsh") if not tkinter else None)


def image(target, ram=False):
    base = wch.SRAM if ram else wch.FLASH
    data = bytearray(999)
    first = (0x1ac0006f, 0x13) if ram else (0x080002b7, 0x00828067)
    struct.pack_into("<4I", data, 0, *first, 0x1a40006f, base + 440)
    marker = f"[multi_probe {target.chip.board} {'ram' if ram else 'flash'}]".encode()
    data[512:512 + len(marker)] = marker
    return bytes(data)


class FakeProgrammer:
    def __init__(self, broken=False, original=b"\x55"):
        self.commands = []
        self.broken = broken
        self.original = original

    def run(self, work, commands, **kwargs):
        self.commands.append(commands)
        if "dump_image code.bin" in commands:
            (work / "code.bin").write_bytes(self.original * (128 * 1024 // len(self.original)))
        elif "flash write_image" in commands:
            data = (work / "image.bin").read_bytes()
            (work / "result.bin").write_bytes(bytes(len(data)) if self.broken else data)


class Checks(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.work = Path(tmp.name)
        self.dest = self.work / "original.bin"
        self.file = self.work / "probe.bin"
        redirect = contextlib.redirect_stdout(io.StringIO())
        redirect.__enter__()
        self.addCleanup(redirect.__exit__, None, None, None)

    def test_chips(self):
        V303.check()
        LINKE.check()
        self.assertEqual(LINKE.chip.model, "CH32V305FBP6")
        for target in [wch.Target(0x305b0508, UID, 0, 128), wch.Target(0x30520508, UID, 2, 128),
                       wch.Target(0x30520508, UID, 0, 288), wch.Target(0x30520508, '0' * 24, 0, 128)]:
            with self.assertRaises(ValueError):
                target.check()

    def test_wrong_chip_or_placement(self):
        for target, ram in ((V303, True), (V303, False), (LINKE, False)):
            data = image(target, ram)
            self.file.write_bytes(data)
            self.assertEqual(wch.read_image(self.file, target, ram), data)
            with self.assertRaises(ValueError):
                wch.read_image(self.file, target, not ram)
            with self.assertRaises(ValueError):
                wch.read_image(self.file, LINKE if target == V303 else V303, ram)
        for bad in (data[32:], bytes(512), data + bytes(128 * 1024)):
            self.file.write_bytes(bad)
            with self.assertRaises(ValueError):
                wch.read_image(self.file, LINKE)

    def test_multiple_probes_rejected(self):
        text = "USB\\VID_1A86&PID_8010\\A\nUSB\\VID_1A86&PID_8010&MI_01\\A\n"
        with patch.object(wch.os, "name", "nt"), patch.object(wch.probe_usb, "windows_ids") as check:
            check.return_value = text.splitlines()
            self.assertEqual(wch.adapter_serial(), "A")
            for value in ("", text + text.replace("\\A", "\\B")):
                check.return_value = value.splitlines()
                with self.assertRaises(RuntimeError):
                    wch.adapter_serial()

    def test_full_adapter_cannot_select_factory_link(self):
        original = "USB\\VID_1A86&PID_8010\\A\n"
        full = "USB\\VID_2FE3&PID_0206\\B\nUSB\\VID_2FE3&PID_0206&MI_05\\C\n"
        with patch.object(wch.os, "name", "nt"), patch.object(wch.probe_usb, "windows_ids") as check:
            check.return_value = original.splitlines()
            with self.assertRaisesRegex(RuntimeError, "2FE3:0206"):
                wch.adapter_serial(True)
            check.return_value = (original + full).splitlines()
            self.assertEqual(wch.adapter_serial(True), "B")
            self.assertEqual(wch.adapter_serial(False), "A")
            compact = "USB\\VID_2FE3&PID_0207\\E\n"
            check.return_value = (original + compact).splitlines()
            self.assertEqual(wch.adapter_serial(True), "E")
            check.return_value = (full + compact).splitlines()
            with self.assertRaisesRegex(RuntimeError, "found 2"):
                wch.adapter_serial(True)
            check.return_value = (full + full.replace("\\B", "\\D")).splitlines()
            with self.assertRaisesRegex(RuntimeError, "found 2"):
                wch.adapter_serial(True)

    def test_only_target_vcp_with_matching_parent(self):
        def port(name, ids, location, sn="ProbeA"):
            return SimpleNamespace(device=name, vid=ids[0], pid=ids[1], location=location,
                                   serial_number=sn)

        for multi, ids in ((False, wch.probe_usb.WCH_RV), (True, wch.probe_usb.MANAGED[0])):
            ocd = SimpleNamespace(multi=multi, adapter="PROBEa")
            wrong = [port("COM9", ids, "1-1:x.3"), port("COM10", ids, None),
                     port("COM11", ids, "1-2:x.1", "other"), port("COM12", ids, "1-2:x.1", ""),
                     port("COM14", wch.probe_usb.MANAGED[1], "1-1:x.1"),
                     port("COM15", wch.probe_usb.WCH_DAP, "1-1:x.1")]
            self.assertFalse(wch.target_vcps(ocd, wrong))
            self.assertEqual(wch.target_vcps(ocd, wrong + [port("COM16", ids, "1-2.1:x.1")]),
                             ["COM16"])
            self.assertEqual(wch.target_vcps(ocd, [port("ttyACM0", ids, "2-1:1.1")]), ["ttyACM0"])

    def test_exported_image_corruption(self):
        raw = image(LINKE)
        record = {"board": LINKE.chip.board, "placement": "flash", "address": "0x08000000",
                  "bytes": len(raw), "sha256": {self.file.name: wch.sha(raw)}}
        self.file.with_suffix(".json").write_text(json.dumps(record), encoding="utf-8")
        self.file.write_bytes(raw)
        self.assertEqual(wch.read_image(self.file, LINKE), raw)
        self.file.write_bytes(raw[:-1] + b"X")
        with self.assertRaisesRegex(ValueError, "does not match"):
            wch.read_image(self.file, LINKE)

    def test_backup_required_before_write(self):
        fake = FakeProgrammer()
        with self.assertRaises(ValueError):
            wch.install(fake, self.work, LINKE, image(LINKE), self.dest, "another-target")
        self.dest.write_bytes(b"previous backup")
        with self.assertRaises(FileExistsError):
            wch.install(fake, self.work, LINKE, image(LINKE), self.dest, UID)
        self.assertFalse(fake.commands)
        self.assertEqual(self.dest.read_bytes(), b"previous backup")

    def test_option_error_prevents_install(self):
        fake = FakeProgrammer()
        bad = wch.Target(LINKE.devid, UID, 1, LINKE.capacity)
        with self.assertRaisesRegex(ValueError, "OPTERR"):
            wch.install(fake, self.work, bad, image(LINKE), self.dest, UID)
        self.assertFalse(fake.commands)
        self.assertFalse(self.dest.exists())

    def test_readback(self):
        fake = FakeProgrammer()
        raw = image(LINKE)
        wch.install(fake, self.work, LINKE, raw, self.dest, UID)
        self.assertEqual(len(self.dest.read_bytes()), 128 * 1024)
        self.assertEqual((self.work / "image.bin").read_bytes(), raw + b"\xff" * 25)
        self.assertIn("dump_image code.bin", fake.commands[0])
        self.assertIn("flash write_image erase", fake.commands[1])
        self.assertLess(fake.commands[1].index("verify_image code.bin 0x08000000"),
                        fake.commands[1].index("flash write_image erase"))
        self.assertLess(fake.commands[1].index("verify_image image.bin 0x08000000"),
                        fake.commands[1].index("dump_image result.bin"))
        for cmd in fake.commands:
            self.assertIn(LINKE.guard(), cmd)
            self.assertNotIn("unprotect", cmd)
        with self.assertRaisesRegex(RuntimeError, "readback mismatch"):
            wch.install(FakeProgrammer(True), self.work, LINKE, raw, self.work / "copy.bin", UID)

    def test_incomplete_or_unreadable_backup(self):
        for i, pattern in enumerate((b"\xff", b"\x00", bytes.fromhex("39e339e3"), b"short")):
            fake = FakeProgrammer(original=pattern)
            with self.assertRaisesRegex((ValueError, RuntimeError), "unreadable|incomplete"):
                wch.install(fake, self.work, LINKE, image(LINKE), self.work / f"bad-{i}.bin", UID)
            self.assertEqual(len(fake.commands), 1)
            self.assertIn("dump_image code.bin", fake.commands[0])

    def test_entire_openocd_sector_is_verified(self):
        for n in (1024, 1025, 1280, 1536, 2047, 77084):
            fake = FakeProgrammer()
            payload = image(LINKE).ljust(n, b"\x31")
            wch.install(fake, self.work, LINKE, payload, self.work / f"before-{n}.bin", UID)
            expected = payload + b"\xff" * (-n % 1024)
            self.assertEqual((self.work / "image.bin").read_bytes(), expected)
            self.assertIn(f"dump_image result.bin 0x08000000 {len(expected)}", fake.commands[1])
            if n == 77084:
                self.assertEqual(len(expected), 77824)

    def test_wrong_identity_rejected_before_file_access(self):
        for target in (wch.Target(0x305b0508, UID, 0, 128), wch.Target(0x30520508, UID, 2, 128),
                       wch.Target(0x30520508, "not-a-uid", 0, 128)):
            with self.assertRaises(ValueError):
                wch.read_image(self.file, target)

    @unittest.skipUnless(tkinter or TCL, "Tcl interpreter required for the script branch test")
    def test_tcl_verification_gates(self):
        # Execute the actual generated Tcl control flow in a host interpreter.
        # Every OpenOCD command is replaced by a local recording procedure.
        fake = FakeProgrammer()
        wch.install(fake, self.work, LINKE, image(LINKE), self.dest, UID)
        raw = bytes(range(256)) * 40
        with patch.dict(linke_restore.RELEASES, {19: (len(raw), wch.sha(raw))}, clear=True):
            wch.install(fake, self.work, LINKE, raw, self.work / "saved.bin", UID,
                        stock_board=linke_restore.iap.BOARD)
        self.assertNotIn("0x40022020", fake.commands[1])
        self.assertIn("0x40022020", fake.commands[3])
        ocd = object.__new__(wch.OpenOCD)
        ocd.adapter = "mock"
        ocd.exe, ocd.cfg = self.work / "none", self.work / "none.cfg"
        stubs = '''
            proc init {} {}
            proc shutdown {} {}
            proc echo {line} {append ::log $line "\\n"}
            proc read_memory {addr width n} {
                switch $addr {
                    0x1ffff704 {return $::chip}
                    0x1ffff7e8 {return $::uid_words}
                    0x4002201c {return $::opts}
                    0x40022020 {return $::wpr}
                    0x1ffff7e0 {return $::capacity}
                    default {error "unexpected read"}
                }
            }
            proc halt {} {lappend ::steps halt}
            proc resume {} {lappend ::steps resume}
            proc reset {what} {lappend ::steps reset}
            proc verify_image {file addr type} {
                if {$addr != 0x08000000 || $type ne "bin"} {error "address or type"}
                lappend ::steps $file
                if {$file eq $::failure} {error "mismatch"}
            }
            proc flash {args} {lappend ::steps program}
            proc dump_image {args} {lappend ::steps dump}
        '''

        def execute(*args, **kwargs):
            script = stubs + setup + (self.work / "probe.tcl").read_text(encoding="ascii")
            if TCL:
                test = self.work / "dry-run.tcl"
                test.write_text(script + '\nputs $log\nputs $steps\n', encoding="ascii")
                proc = run_tcl([TCL, str(test)], capture_output=True, text=True, timeout=10)
                self.assertEqual(proc.returncode, 0, proc.stderr)
                log, steps = proc.stdout.rstrip().rsplit("\n", 1)
            else:
                interpreter = tkinter.Tcl()
                interpreter.eval(script)
                log = interpreter.eval("set log")
                steps = interpreter.eval("set steps")
            self.assertEqual(steps, expected)
            return wch.subprocess.CompletedProcess([], 0, log)

        for problem, expected in [("chip", "halt halt"), ("uid_words", "halt halt"),
                                  ("opts", "halt halt"), ("capacity", "halt halt"), ("wpr", "halt halt"),
                                  ("code.bin", "halt code.bin halt"),
                                  ("image.bin", "halt code.bin program halt image.bin halt"),
                                  ("", "halt code.bin program halt image.bin dump reset resume")]:
            setup = '''set log {}; set steps {}; set chip 0x30520518; set opts 0; set wpr 0xffffffff
                set uid_words {0x12345678 0x12345678 0x12345678}; set capacity 128
                ''' + f"set failure {{{problem}}}\n"
            if problem and not problem.endswith(".bin"):
                setup += f"set {problem} 2\n"
            with self.subTest(problem=problem), patch.object(wch, "adapter_serial", return_value="mock"), \
                    patch.dict(wch.os.environ, {"SystemRoot": str(self.work)}), \
                    patch.object(wch.subprocess, "run", side_effect=execute) as process:
                commands = (fake.commands[3],) if problem == "wpr" else (fake.commands[1], fake.commands[3])
                for command in commands:
                    with self.assertRaises(RuntimeError) if problem else contextlib.nullcontext():
                        ocd.run(self.work, command, on_error="halt", after="reset halt\nresume")
                self.assertEqual(process.call_count, len(commands))


if __name__ == "__main__":
    unittest.main()
