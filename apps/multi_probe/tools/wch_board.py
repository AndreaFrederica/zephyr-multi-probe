#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Inspect, back up or program an external board via a separate RV probe.

The external chip, never the USB adapter, is the target. Only install and
restore-stock write flash. Both need an exact target UID and a new backup path.
For self-restore on a running LinkE use linke_restore.py instead.
"""
import argparse
import hashlib
import json
import os
import re
import struct
import subprocess
import sys
import tempfile
import time
import zipfile
from dataclasses import dataclass
from pathlib import Path

import probe_usb

FLASH = 0x08000000
SRAM = 0x20000000
ROOT = Path(__file__).resolve().parent
DEFAULT = ROOT.parent / "wch-x86/openocd.exe"
if not DEFAULT.is_file() and len(ROOT.parents) >= 3:
    DEFAULT = ROOT.parents[2] / "build-probe-tools/wch-x86/openocd.exe"


@dataclass(frozen=True)
class Chip:
    board: str
    model: str
    code_kib: int
    ram_kib: int


# Ignore only the silicon revision nibble. See ch32-rs/wlink src/chips.rs.
# Back up the entire mapped code region, not only the zero-wait portion.
CHIPS = {
    0x30300504: Chip("ch32v303vct6_evt/ch32v303", "CH32V303VCT6", 480, 32),
    0x30520508: Chip("wch_linke/ch32v305", "CH32V305FBP6", 128, 32),
}


@dataclass(frozen=True)
class Target:
    devid: int
    uid: str
    obr: int
    capacity: int

    @property
    def chip(self):
        return CHIPS.get(self.devid & 0xFFFFFF0F)

    def check(self):
        if not self.chip:
            raise ValueError(f"unsupported external target 0x{self.devid:08x}")
        if self.obr & 2:
            raise ValueError("target read protection is enabled, no changes made")
        if (not re.fullmatch("[0-9a-f]{24}", self.uid)
                or self.uid[:16] in ("0" * 16, "f" * 16, "e339e339" * 2)):
            raise ValueError("unusable target UID")
        if not 0 < self.capacity <= self.chip.code_kib:
            raise ValueError(f"unexpected ESIG capacity {self.capacity} KiB")

    def guard(self):
        # Recheck the live target in the actual OpenOCD session doing I/O.
        return (IDENTIFY + f'\nif {{$id != 0x{self.devid:08x} || $uid ne "{self.uid}" || '
                f'$obr != 0x{self.obr:08x} || $capacity != {self.capacity}}} '
                '{error "external chip or options changed"}\n')


IDENTIFY = '''
set id [lindex [read_memory 0x1ffff704 32 1] 0]
set uid [format "%08x%08x%08x" {*}[read_memory 0x1ffff7e8 32 3]]
set obr [lindex [read_memory 0x4002201c 32 1] 0]
set capacity [expr {[lindex [read_memory 0x1ffff7e0 32 1] 0] & 0xffff}]
echo [format "MP-ID %08x %s %08x %d" $id $uid $obr $capacity]
'''


def adapter_serial(multi=False):
    # This fork opens DLL device zero. Never choose between multiple probes.
    if os.name != "nt":
        raise RuntimeError("this helper requires Windows and the WCH RV driver")
    allowed = probe_usb.MANAGED if multi else (probe_usb.WCH_RV,)
    devices = [sn for ident, sn in probe_usb.adapters() if ident in allowed]
    if len(devices) != 1:
        label = " or ".join(f"{vid:04X}:{pid:04X}" for vid, pid in allowed)
        raise RuntimeError(f"need exactly one {label} probe, found {len(devices)}")
    return devices[0]


class OpenOCD:
    multi = False

    def __init__(self, exe, cfg, multi=False):
        self.multi = multi
        self.exe = exe.resolve(strict=True)
        if cfg is None:
            cfg = self.exe.parent / "target/wch-riscv.cfg"
            if not cfg.is_file():
                cfg = self.exe.parent / "wch-riscv.cfg"
        self.cfg = cfg.resolve(strict=True)
        self.adapter = adapter_serial(self.multi)

    def run(self, directory, commands, on_error="resume", after="resume"):
        if self.adapter != adapter_serial(self.multi):
            raise RuntimeError("USB adapter changed")
        # All file names sent to Tcl are fixed. No user paths or commands.
        script = "init\nhalt\nif {[catch {\n" + commands + "\n" + after + '''
} reason]} {
    echo "MP-ERROR $reason"
    catch {''' + on_error + '''}
} else {
    echo MP-OK
}
shutdown
'''
        (directory / "probe.tcl").write_text(script, encoding="ascii")
        cmd = [str(self.exe), "-c", "gdb_port disabled", "-c", "tcl_port disabled",
               "-c", "telnet_port disabled", "-f", str(self.cfg), "-f", "probe.tcl"]
        env = os.environ.copy()
        env["PATH"] = str(Path(os.environ["SystemRoot"]) / "SysWOW64") + os.pathsep + env["PATH"]
        proc = subprocess.run(cmd, cwd=directory, env=env, stdout=subprocess.PIPE,
                              stderr=subprocess.STDOUT, text=True, errors="replace", timeout=1800)
        if (proc.returncode or "MP-OK" not in proc.stdout or "MP-ERROR" in proc.stdout
                or re.search(r"^Error\s*:", proc.stdout, re.M)):
            raise RuntimeError(f"OpenOCD failed (exit {proc.returncode})\n{proc.stdout}")
        return proc.stdout

    def identify(self, work):
        log = self.run(work, IDENTIFY)
        match = re.search(r"MP-ID ([0-9a-f]{8}) ([0-9a-f]{24}) ([0-9a-f]{8}) (\d+)", log)
        if not match:
            raise RuntimeError(f"cannot read external target identity\n{log}")
        dev, uid, obr, capacity = match.groups()
        target = Target(int(dev, 16), uid, int(obr, 16), int(capacity))
        link = re.search(r"Info\s*:\s*(WCH-Link[^\n]+)", log)
        print(f"USB adapter {self.adapter}  {link[1] if link else ''}")
        print(f"External target 0x{dev} {target.chip.model if target.chip else 'unknown'}  "
              f"UID {uid}  ESIG {capacity} KiB  OBR 0x{obr}", flush=True)
        return target


def sha(data):
    return hashlib.sha256(data).hexdigest()


def read_image(path, target, ram=False):
    target.check()
    if path.suffix.lower() != ".bin":
        raise ValueError("choose the raw zephyr.bin produced by the matching Multi-Probe build")
    data = path.read_bytes()
    chip = target.chip
    kind = "ram" if ram else "flash"
    marker = f"[multi_probe {chip.board} {kind}]".encode()
    limit = (chip.ram_kib if ram else min(chip.code_kib, target.capacity)) * 1024
    if not 512 <= len(data) <= limit or marker not in data:
        raise ValueError(f"wrong board, size or placement, expected {marker.decode()}")
    base = SRAM if ram else FLASH
    metadata = path.with_suffix(".json")
    if metadata.is_file():
        # Exported presets include a sidecar. Catch a damaged or mixed-up kit
        # while still accepting a raw zephyr.bin from a normal west build.
        record = json.loads(metadata.read_text(encoding="utf-8"))
        if (not isinstance(record, dict) or record.get("board") != chip.board
                or record.get("placement") != kind or record.get("address") != f"0x{base:08x}"
                or record.get("bytes") != len(data) or not isinstance(record.get("sha256"), dict)
                or record["sha256"].get(path.name) != sha(data)):
            raise ValueError(f"image does not match {metadata.name}")
    first, second, jump, vector = struct.unpack_from("<4I", data)
    if (jump & 0xfff) != 0x6f or not base < vector < base + len(data):
        raise ValueError("invalid QingKe vector table")
    if ram:
        if first & 0xfff != 0x6f or second != 0x13 or chip.model != "CH32V303VCT6":
            raise ValueError("RAM tests require the dedicated V303 SRAM build")
    elif (first, second) != (0x080002B7, 0x00828067):
        raise ValueError("unexpected flash start vector")
    print(f"Checked {path.name}  {chip.board} {kind}  {len(data)} bytes  SHA256 {sha(data)}")
    return data


def backup(ocd, work, target, path):
    if path.exists():
        raise FileExistsError(f"refusing to replace {path}")
    size = target.chip.code_kib * 1024
    print(f"Reading {size} bytes of code flash. The target is halted during the read.", flush=True)
    ocd.run(work, target.guard() + f"dump_image code.bin 0x08000000 {size}")
    data = (work / "code.bin").read_bytes()
    if len(data) != size:
        raise RuntimeError("incomplete code flash backup")
    with path.open("xb") as out:
        out.write(data)
        out.flush()
        os.fsync(out.fileno())
    if path.read_bytes() != data:
        raise RuntimeError("backup file verification failed")
    print(f"Code backup {path}  SHA256 {sha(data)}", flush=True)
    return data


def install(ocd, work, target, data, path, confirmation, *, stock_board=None):
    target.check()
    if target.obr & 1:
        raise ValueError("option byte error (OBR.OPTERR), refusing to install")
    if confirmation.lower() != target.uid:
        raise ValueError("--confirm-uid must match the external target printed by identify")
    protection = ""
    if stock_board is not None:
        # Only a full, recognized LinkE release. Recheck even when invoked
        # directly, before creating a backup or sending any programming command.
        import linke_restore
        if (stock_board != linke_restore.iap.BOARD or target.chip.model != "CH32V305FBP6"
                or target.capacity != 128):
            raise ValueError("restore-stock requires WCH-LinkE-R0-1v3, CH32V305FBP6, 128 KiB")
        image = linke_restore.identify(data)
        if image.data != data:
            raise ValueError("unexpected trailing bytes after the stock image")
        print(f"Checked external LinkE stock {image.version} including IAP, SHA256 {sha(data)}")
        protection = ('if {([lindex [read_memory 0x40022020 32 1] 0] & 0xffffffff) != 0xffffffff} '
                      '{error "write protection enabled"}\n')
    old = backup(ocd, work, target, path)
    if old[:4096] in (bytes.fromhex("39e339e3") * 1024, bytes(4096), b"\xff" * 4096):
        raise ValueError("unreadable or empty first page, cannot confirm a recoverable backup")
    # The wire uses 256-byte pages but the WCH OpenOCD flash bank declares
    # 1 KiB sectors. write_image erase extends a partial final sector. Make
    # that padding explicit so verify_image AND the host compare cover it.
    padded = data + b"\xff" * (-len(data) % 1024)
    (work / "image.bin").write_bytes(padded)
    print(f"Installing {len(padded)} bytes including padding to the EXTERNAL target. "
          "Keep S1 held on a LinkE target.", flush=True)
    # WCH OpenOCD maps bank 0 at address zero and adds the device base itself.
    # The erase may clear the entire code bank. Never attempt unprotect.
    # Check the saved bytes against the still-halted target in the actual
    # write session. A mismatched backup must abort before the erase command.
    cmd = (target.guard() + protection + "verify_image code.bin 0x08000000 bin\n"
           "flash write_image erase image.bin 0 bin\nhalt\n"
           "verify_image image.bin 0x08000000 bin\n"
           f"dump_image result.bin 0x08000000 {len(padded)}")
    try:
        # Verify in the halted session before asking the chip to boot. Also
        # compare the independently read bytes on the host, including padding.
        ocd.run(work, cmd, on_error="halt", after="reset halt\nresume")
        if (work / "result.bin").read_bytes() != padded:
            raise RuntimeError("readback mismatch")
    except (RuntimeError, OSError, subprocess.SubprocessError) as error:
        raise RuntimeError(f"Install not confirmed. Keep {path} for recovery. The chip may "
                           f"have resumed on disconnect.\n{error}") from error
    print(f"PASS installed {len(data)} bytes, read back {len(padded)} bytes including padding")


def target_vcps(ocd, ports):
    # The RV identity can also have a management CDC on MI_03. On 0207
    # even MI_01 is a console. Only accept a positively identified target.
    ids = probe_usb.MANAGED[0] if ocd.multi else probe_usb.WCH_RV
    return [p.device for p in ports if (p.vid, p.pid) == ids and ocd.adapter
            and (p.serial_number or "").casefold() == ocd.adapter.casefold()
            and re.search(r":(?:x|[0-9]+)[.]1$", p.location or "")]


def ram_test(ocd, work, target, data, port, listen=None, once=False):
    import serial
    import serial.tools.list_ports
    from dap_serial import Probe, frame, serve

    linked = target_vcps(ocd, serial.tools.list_ports.comports())
    if linked != [port]:
        raise ValueError(f"expected the selected RV adapter's VCP {linked}, got {port}")
    (work / "image.bin").write_bytes(data)
    print("Resetting the external V303 and loading the temporary image to SRAM", flush=True)
    restore = "reset halt\nresume"
    with serial.Serial(port, 115200, timeout=0.08, write_timeout=1) as uart:
        try:
            command = (target.guard() + "reset halt\nload_image image.bin 0x20000000 bin\n"
                       "verify_image image.bin 0x20000000 bin")
            ocd.run(work, command, on_error=restore, after="resume 0x20000000")
            time.sleep(0.15)
            uart.reset_input_buffer()
            probe = Probe(uart, 0)
            info = probe.exchange(b"\x00\x02")
            if info[2:] != b"Multi-Probe CMSIS-DAP\0":
                raise RuntimeError(f"unexpected DAP product {info!r}")
            serial_id = probe.exchange(b"\x00\x03")[2:].rstrip(b"\0").decode()
            expected = b"".join(bytes.fromhex(target.uid[i:i+8])[::-1]
                                for i in range(0, 24, 8)).hex()
            if serial_id.lower() != expected:
                raise RuntimeError("DAP serial did not match the external target UID")
            bad = frame(0, 1, b"\x00\x02")
            bad[3] ^= 1
            uart.write(bad)
            if uart.read(1):
                raise RuntimeError("reply to a corrupted frame")
            for _ in range(256):
                if probe.exchange(b"\x00\xff" + b"\x7e\x7d" * 63) != b"\x00\x02\x80\x00":
                    raise RuntimeError("DAP packet size mismatch")
            if probe.exchange(b"\x00\xf0") != bytes([0, 1, 3]):
                raise RuntimeError("unexpected DAP capabilities")
            print("PASS V303 SRAM DAP identity, UID, CRC rejection, 256 escaped full requests")
            if listen is not None:
                # Reopening the WCH debug interface can disrupt its VCP. Do
                # not do that while the UART is still serving the host.
                print("Press Ctrl+C to exit the bridge and reset to flash.", flush=True)
                try:
                    serve(probe, listen, once)
                except KeyboardInterrupt:
                    pass
            # Re-attach for an independent measurement. This WCH fork can
            # return pre-resume register values in the same debug session.
            log = ocd.run(work, target.guard() + "echo [get_reg -force {pc mtvec}]")
            print(log, flush=True)
            if not re.search(r"pc 0x2000[0-7][0-9a-fA-F]{3} mtvec 0x2000000f", log):
                raise RuntimeError("SRAM program or interrupt table was not active")
        finally:
            ocd.run(work, target.guard() + "reset halt")
            log = ocd.run(work, target.guard() + "echo [get_reg -force {pc mtvec}]")
            print(log, flush=True)
            if not re.search(r"pc 0x08[0-9a-fA-F]{6} mtvec 0x0000000f", log):
                raise RuntimeError("could not confirm return to flash")
            print("PASS original flash program resumed")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    engine = parser.add_mutually_exclusive_group()
    engine.add_argument("--openocd", type=Path, default=DEFAULT)
    engine.add_argument("--winusb", action="store_true",
                        help="use wch-winusb for a Multi-Probe WCH adapter bound to WinUSB")
    engine.add_argument("--multi", action="store_true",
                        help="use wch-multi for a full image (2fe3:0206 or 0207), interface 0 only")
    parser.add_argument("--cfg", type=Path)
    commands = parser.add_subparsers(dest="action", required=True)
    commands.add_parser("identify", help="halt, inspect the external chip, then resume")
    dump = commands.add_parser("backup", help="read the external chip's code flash")
    dump.add_argument("path", type=Path)
    for name in ("check", "install", "ram-test", "restore-stock"):
        sub = commands.add_parser(name)
        sub.add_argument("image", type=Path)
        if name in ("install", "restore-stock"):
            sub.add_argument("--backup", type=Path, required=True)
            sub.add_argument("--confirm-uid", required=True)
        if name == "restore-stock":
            sub.add_argument("--confirm-board", required=True, choices=("WCH-LinkE-R0-1v3",))
        if name == "ram-test":
            sub.add_argument("--port", required=True, help="VCP of the attached RV probe")
            sub.add_argument("--listen", type=int, help="serve CMSIS-DAP on localhost after the test")
            sub.add_argument("--once", action="store_true", help="restore after one TCP session")
    args = parser.parse_args()
    if args.action == "restore-stock":
        import linke_restore
        stock = linke_restore.read_image(args.image)
    if args.multi:
        args.openocd = DEFAULT.parent.parent / "wch-multi/openocd.exe"
    if args.winusb:
        args.openocd = DEFAULT.parent.parent / "wch-winusb/openocd.exe"
    with tempfile.TemporaryDirectory(prefix="multi-probe-") as temp:
        work = Path(temp)
        ocd = OpenOCD(args.openocd, args.cfg, args.multi)
        target = ocd.identify(work)
        if args.action == "identify":
            return
        target.check()
        if args.action == "backup":
            backup(ocd, work, target, args.path)
            return
        if args.action == "restore-stock":
            install(ocd, work, target, stock.data, args.backup, args.confirm_uid,
                    stock_board=args.confirm_board)
            return
        data = read_image(args.image, target, args.action == "ram-test")
        if args.action == "install":
            install(ocd, work, target, data, args.backup, args.confirm_uid)
        elif args.action == "ram-test":
            ram_test(ocd, work, target, data, args.port, args.listen, args.once)


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError, zipfile.BadZipFile) as error:
        sys.exit(str(error))
