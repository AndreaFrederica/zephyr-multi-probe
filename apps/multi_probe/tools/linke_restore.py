#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Restore a WCH-LinkE R0-1v3 from Multi-Probe. An image alone checks files offline.

Use --list for USB inspection. --preview re-enumerates the probe and checks the
image on the device without programming. --restore replaces the probe's own
code, including its reset page. Disconnect the external target first.
"""
import argparse
from contextlib import ExitStack, closing, contextmanager
from dataclasses import dataclass
import hashlib
import os
from pathlib import Path, PurePosixPath
import re
import struct
import subprocess
import sys
import time
import zipfile

import linke_iap as iap
import probe_ctl as ctl
import probe_usb as usb

# CH32V305, with-bootloader entries from ch32rv link_firmware.csv. Do not
# infer a version from the compatibility protocol or an arbitrary file name.
RELEASES = {
    19: (114780, "7ccf5e9db78682b497dec83d737b91e7447944004dedf208f27e1947e11ecf82"),
    22: (117736, "62e2e3a3854dbafdfea4ed73f5a070314f5ff8174c797016ac7f91685ad3de72"),
    23: (107580, "0574b481202829b5498d09ceb2d95790f21a731765d61bda270d6a1a56a6d535"),
    24: (110892, "fed89da4d178dd7b3ae8f5d0a56ed999df4e2429874d023780271e1871331237"),
}
IDLE, PREVIEW, READY, WRITING, VERIFIED, COMPLETE, STOPPED = range(7)
BEGIN, CHECK_DATA, ARM, WRITE_DATA, FINISH, REBOOT = range(1, 7)
ERRORS = ("OK", "bad report, length, offset or phase", "chip, capacity or protection",
          "wrong UID or release", "check S1 hold/release", "SHA256 mismatch",
          "flash erase, programming or verification failed", "boot commit failed",
          "stock image written but recovery area cleanup failed")
REPORT = 5
LENGTH = 64
PAGE = 256


@dataclass(frozen=True)
class Image:
    minor: int
    data: bytes
    digest: bytes

    @property
    def version(self):
        return f"2.{self.minor} (V3.{self.minor - 16})"


def identify(raw):
    if not isinstance(raw, bytes):
        raise ValueError("expected immutable stock image bytes")
    for minor, (n, digest) in RELEASES.items():
        if len(raw) in (n, 128 * 1024) and hashlib.sha256(raw[:n]).hexdigest() == digest:
            return Image(minor, raw[:n], bytes.fromhex(digest))
    raise ValueError("unrecognized full LinkE image, need an intact WCH-LinkE-APP-IAP.bin "
                     "for 2.19, 2.22, 2.23 or 2.24 including its original 8 KiB loader")


def read_image(source):
    path = Path(source)
    if path.is_dir():
        path /= iap.FULL
    if path.suffix.lower() == ".zip":
        # Read exactly one bounded member, never extract or run vendor software.
        with zipfile.ZipFile(path) as archive:
            files = [f for f in archive.infolist() if not f.is_dir() and
                     PurePosixPath(f.filename.replace("\\", "/")).name.casefold() == iap.FULL.casefold()]
            if len(files) != 1 or files[0].file_size not in {v[0] for v in RELEASES.values()}:
                raise ValueError("need exactly one recognized full LinkE image in the ZIP")
            raw = archive.read(files[0])
    else:
        raw = iap.read_binary(path, 128 * 1024)
    image = identify(raw)
    if len(raw) != len(image.data):
        print("Recognized the exact stock prefix of a 128 KiB backup. Excluding trailing device data.")
    return image


def valid_serial(sn):
    if (not isinstance(sn, str) or not re.fullmatch(r"[a-fA-F0-9]{24}", sn)
            or sn[:16].lower() in ("0" * 16, "f" * 16, "39e339e3" * 2)):
        raise ValueError("use the full 24-hex USB serial from --list")
    return sn.lower()


def chip_check(devid):
    if devid & 0xffffff0f != 0x30520508:
        raise ValueError("expected a WCH-LinkE CH32V305FBP6")


def check_running(dev):
    current, pending, mask = ctl.usb_request(dev)
    if (current != pending or mask not in (15, 31) or
            (dev.ids not in usb.MANAGED if current in (0, 3) else ctl.LINK_IDS.get(dev.ids) != current)):
        raise ValueError("wait for a stable multi, maintenance, wch-native or linkdap identity")
    if ctl.parse_status(dev.read())[5]:
        raise ValueError("busy, disconnect all debuggers and close the target UART first")
    try:
        raw = bytes(dev.read(4))
    except (OSError, ValueError) as exc:
        raise ValueError("no LinkE self-restore capability on this firmware") from exc
    if len(raw) != 16 or raw[:8] != b"\x04MP\1RST\1":
        raise ValueError("unexpected LinkE self-restore capability")
    devid, obr = struct.unpack_from("<2I", raw, 8)
    chip_check(devid)
    if obr & 3:
        raise ValueError("read protection or option byte error, refusing restore")
    return valid_serial(dev.serial), current


def recovery_path(path):
    return bool(re.match(r"^\\\\\?\\hid#vid_2fe3&pid_0208(?:&mi_00)?(?:&col01)?#", path, re.I))


def recovery_devices(stack):
    if os.name == "nt":
        devices = (ctl.WinFeature(p, length=LENGTH) for p in ctl.win_hid_paths(recovery_path))
    else:
        try:
            import hid
        except ImportError as exc:
            raise RuntimeError("install hidapi for the LinkE restore interface") from exc
        devices = (ctl.HidApiFeature(d, length=LENGTH) for d in hid.enumerate(*usb.LINKE_RESTORE)
                   if d.get("interface_number", -1) in (0, -1) and
                   d.get("usage_page") in (None, 0, ctl.PAGE) and d.get("usage") in (None, 0, 6))
    return [stack.enter_context(closing(dev)) for dev in devices]


@dataclass(frozen=True)
class Status:
    phase: int
    error: int
    minor: int
    offset: int
    flags: int
    digest: bytes


def status(dev, serial):
    raw = bytes(dev.read(REPORT))
    if len(raw) != LENGTH or raw[:5] != b"\x05MPR\1":
        raise ValueError("missing LinkE Restore protocol v1 status")
    phase, error, minor, pos, devid, uid, flags, digest = struct.unpack_from("<BBBII12sI32s", raw, 5)
    if (uid.hex() != valid_serial(serial) or valid_serial(dev.serial) != uid.hex() or
            flags & ~7 or phase > STOPPED or error >= len(ERRORS)):
        raise ValueError("wrong recovery serial or malformed status")
    chip_check(devid)
    if not flags & 4:
        raise ValueError("check LinkE UID, 128 KiB capacity, write protection and option bytes")
    return Status(phase, error, minor, pos, flags, digest)


def message(op, offset, payload):
    if len(payload) > LENGTH - 8:
        raise ValueError("oversize HID payload")
    return (struct.pack("<BBBBI", REPORT, op, len(payload), 1, offset) + payload).ljust(LENGTH, b"\0")


def transfer(dev, serial, image, *, write=False, timeout=90):
    """Never retry a failed write. The device verifies every page before erasing it."""
    if identify(image.data) != image:
        raise ValueError("release metadata changed")
    size = len(image.data)
    token = bytes.fromhex(valid_serial(serial)) + bytes([image.minor]) + image.digest

    def expect(reply, phase, pos):
        if reply.error:
            raise RuntimeError(f"device stopped at {reply.offset}: {ERRORS[reply.error]}")
        if (reply.phase, reply.offset, reply.minor) != (phase, pos, image.minor):
            raise RuntimeError(f"unexpected phase, offset or release at {pos}")
        expected_digest = image.digest if phase in (READY, VERIFIED, COMPLETE) else bytes(32)
        if reply.digest != expected_digest:
            raise RuntimeError("device SHA256 does not match the selected image")
        if phase == VERIFIED and not reply.flags & 2 or phase == COMPLETE and reply.flags & 2:
            raise RuntimeError("unexpected recovery marker after write")
        return reply

    def send(op, pos, payload, next_phase, next_pos):
        dev.write(message(op, pos, payload))
        return expect(status(dev, serial), next_phase, next_pos)

    def stream(op, current, final):
        pos = 0
        while pos < size:
            length = min(LENGTH - 8, PAGE - pos % PAGE, size - pos)
            end = pos + length
            send(op, pos, image.data[pos:end], current if end < size else final, end)
            pos = end
            if not pos % 16384 or pos == size:
                print(f"{'Check' if op == CHECK_DATA else 'Write'} {pos}/{size}", flush=True)

    def wait_button(held, phase, pos):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            reply = expect(status(dev, serial), phase, pos)
            if bool(reply.flags & 1) == held:
                return
            time.sleep(0.1)
        raise TimeoutError("timed out waiting for S1, no new flash writes started")

    initial = status(dev, serial)
    if initial.phase == COMPLETE:
        expect(initial, COMPLETE, size)
        if not write:
            raise RuntimeError("restore already completed, unplug and replug to start stock firmware")
    else:
        print("Release S1. Checking the image on the LinkE.", flush=True)
        send(BEGIN, 0, token, PREVIEW, 0)
        stream(CHECK_DATA, PREVIEW, READY)
        print("PASS device SHA256 and complete image preflight. No new flash writes.", flush=True)
        if not write:
            return
        wait_button(False, READY, size)
        print("Hold S1 again now to authorize replacing the LinkE's own firmware.", flush=True)
        wait_button(True, READY, size)
        send(ARM, size, token, WRITING, 0)
        print("Release S1 now. Keep power connected until the probe restarts.", flush=True)
        wait_button(False, WRITING, 0)
        stream(WRITE_DATA, WRITING, VERIFIED)
        print("Body read back, committing the final reset page. Do not unplug.", flush=True)
        send(FINISH, size, token, COMPLETE, size)
    print(f"PASS verified full Flash image, SHA256 {image.digest.hex()}. Restarting.", flush=True)
    dev.write(message(REBOOT, size, token))


def locate(ids, serial):
    if os.name == "nt":
        path = rf"USB\VID_{ids[0]:04X}&PID_{ids[1]:04X}\{serial}"
        matches = [s for s in usb.windows_ids() if s.casefold() == path.casefold()]
        if len(matches) != 1:
            raise ValueError("cannot match one USB parent to the selected serial")
        return iap.windows_location(matches[0])
    matches = [d for d in usb.devices(*ids) if (d.serial_number or "").casefold() == serial]
    if len(matches) != 1 or not matches[0].bus or not matches[0].port_numbers:
        raise ValueError("cannot identify a unique USB location for this serial")
    return matches[0].bus, tuple(matches[0].port_numbers)


def find_recovery(stack, serial):
    found = [dev for dev in recovery_devices(stack) if (dev.serial or "").casefold() == serial]
    if len(found) > 1:
        raise ValueError("more than one recovery interface has this serial")
    if found:
        status(found[0], serial)
        return found[0]
    return None


@contextmanager
def open_recovery(serial, timeout=90):
    # An interrupted restore boots straight into HID. It has no Zephyr control ports.
    with ExitStack() as stack:
        dev = find_recovery(stack, serial)
        if dev:
            yield dev, locate(usb.LINKE_RESTORE, serial)
            return
    with ctl.matching_device(serial) as (managed, ids):
        sn, _ = check_running(managed)
        if sn != serial:
            raise ValueError("unexpected device, use the 24-digit serial in multi mode")
        before = locate(ids, serial)
        _, dest, mask = ctl.usb_request(managed, "maintenance")
    if ctl.usb_wait(serial, dest) != mask:
        raise ValueError("USB capabilities changed during maintenance switch")
    print("On the running LinkE, start with S1 released, then hold it for at least 1.5 s. "
          "Release it when the restore HID appears.", flush=True)
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        with ExitStack() as stack:
            try:
                dev = find_recovery(stack, serial)
                if dev:
                    port = locate(usb.LINKE_RESTORE, serial)
            except OSError:
                dev = None  # PnP may still be starting this read-only interface.
            if dev:
                if port != before:
                    raise ValueError("recovery device moved to a different USB port")
                yield dev, port
                return
        time.sleep(0.25)
    raise TimeoutError("no recovery HID on the same port, check S1 and the installed firmware")


def list_devices():
    count = 0
    with ExitStack() as stack:
        for dev in recovery_devices(stack):
            info = status(dev, dev.serial)
            print(f"{dev.serial}  LinkE Restore HID, interrupted={bool(info.flags & 2)} phase={info.phase}")
            count += 1
        for dev in ctl.hid_features(stack):
            if dev.ids == ctl.FTDI:
                print("Vivado identity detected. Close hw_server and switch to usb multi first.")
                continue
            try:
                serial, current = check_running(dev)
            except (ValueError, OSError) as exc:
                print(f"{dev.serial}  unavailable: {exc}")
                continue
            print(f"{serial}  LinkE self-restore available, mode={ctl.IDENTITIES[current]}")
            count += 1
    print(f"{count} eligible LinkE interface(s)")


def confirm_stock(port, minor):
    try:
        ids = iap.wait_for_port(port, (usb.WCH_RV, usb.WCH_DAP), 25)
        for attempt in range(5):
            try:
                version = iap.query_at(ids, port)
                break
            except (OSError, RuntimeError, subprocess.SubprocessError):
                if attempt == 4:
                    raise
                time.sleep(1)
        if version != minor:
            raise ValueError(f"expected stock 2.{minor}, got 2.{version}")
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
        raise RuntimeError("Flash verified, but stock runtime unconfirmed. Check USB and the WCH driver. "
                           f"Do not repeat the write automatically. {exc}") from exc
    print(f"PASS stock WCH-LinkE 2.{minor} reported on the same USB port.")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("image", type=Path, nargs="?", help="local WCH-LinkUtility ZIP, Firmware_Link folder or full BIN")
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--list", action="store_true", help="only read available restore capabilities")
    modes.add_argument("--preview", action="store_true", help="switch to HID and verify bytes on the probe without writing")
    modes.add_argument("--restore", action="store_true", help="replace the selected LinkE's own firmware, including boot")
    parser.add_argument("--serial", help="24 hex digits from --list")
    parser.add_argument("--confirm-board", help="confirm " + iap.BOARD + " with CH32V305FBP6")
    parser.add_argument("--confirm-sha256", help="optional extra pin for the complete approved image")
    args = parser.parse_args(argv)
    if bool(args.image) == args.list:
        parser.error("provide one firmware image or --list alone")
    if (not args.restore and (args.confirm_board or args.confirm_sha256) or
            bool(args.serial) != (args.preview or args.restore)):
        parser.error("only --restore takes confirmation options, --preview and --restore require --serial")
    if args.list:
        return list_devices()
    image = read_image(args.image)
    print(f"Stock WCH-LinkE {image.version}, {len(image.data)} bytes including IAP, SHA256 {image.digest.hex()}")
    if not (args.restore or args.preview):
        print("Offline only. No USB device opened.")
        return
    serial = valid_serial(args.serial)
    if args.restore and (args.confirm_board != iap.BOARD or
                         args.confirm_sha256 is not None and args.confirm_sha256.lower() != image.digest.hex()):
        parser.error("--restore requires --confirm-board " + iap.BOARD + " and the correct SHA256 if supplied")
    print("Disconnect the downstream target. Only the selected LinkE itself will be accessed.", flush=True)
    with open_recovery(serial) as (dev, port):
        transfer(dev, serial, image, write=args.restore)
    if args.restore:
        confirm_stock(port, image.minor)
    else:
        print("Release S1. Reconnect power to leave preview, or rerun with --restore. "
              "An interrupted write stays in recovery until completed.")


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError, zipfile.BadZipFile) as exc:
        sys.exit(f"LinkE restore stopped: {exc}")
