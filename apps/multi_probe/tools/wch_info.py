#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Query a WCH-Link RV or LinkDAP adapter version without attaching to a target."""
import argparse
import os
from pathlib import Path
import subprocess
import sys

from wch_board import adapter_serial
from probe_usb import WCH_DAP, bulk_pair, devices

REQUEST = bytes.fromhex("81 0d 01 01")
MODELS = {1: "WCH-Link", 2: "WCH-LinkE", 0x12: "WCH-LinkE", 3: "WCH-LinkS", 4: "WCH-DAPLink",
          5: "WCH-LinkW", 0x85: "WCH-LinkW"}

# The native Windows driver on this setup ships only a 32-bit user DLL.
# A short-lived x86 helper works with any Python architecture, requires no
# driver changes and exposes exactly one command on EP1, including on failure.
VERSION_PS = r"""
$ErrorActionPreference = 'Stop'
Add-Type -TypeDefinition @'
using System;
using System.Runtime.InteropServices;
[assembly: DefaultDllImportSearchPaths(DllImportSearchPath.System32)]
public static class LinkQuery {
    [DllImport("WCHLinkDll.dll")] static extern int CH375OpenDevice(uint n);
    [DllImport("WCHLinkDll.dll")] static extern void CH375CloseDevice(uint n);
    [DllImport("WCHLinkDll.dll")] static extern uint CH375SetTimeout(uint n, uint w, uint r);
    [DllImport("WCHLinkDll.dll")] static extern uint CH375WriteEndP(uint n, uint ep, byte[] b, ref uint len);
    [DllImport("WCHLinkDll.dll")] static extern uint CH375ReadEndP(uint n, uint ep, [Out]byte[] b, ref uint len);
    public static string Version() {
        if (CH375OpenDevice(0) == -1) throw new Exception("WCH driver could not open device 0");
        try {
            CH375SetTimeout(0, 1000, 1000);
            byte[] command = {0x81, 0x0d, 1, 1}, answer = new byte[64];
            uint len = 4;
            if (CH375WriteEndP(0, 1, command, ref len) == 0 || len != 4)
                throw new Exception("WCH version query failed");
            len = 7;
            if (CH375ReadEndP(0, 1, answer, ref len) == 0 || len != 7)
                throw new Exception("WCH version reply missing");
            return BitConverter.ToString(answer, 0, 7).Replace("-", "");
        } finally { CH375CloseDevice(0); }
    }
}
'@
[LinkQuery]::Version()
"""


def windows_query(expected_serial=None):
    adapter = adapter_serial()
    if expected_serial is not None and adapter.casefold() != expected_serial.casefold():
        raise ValueError("the WCH RV adapter changed before the version query")
    system = Path(os.environ["SystemRoot"]) / "SysWOW64"
    if not system.exists():
        system = Path(os.environ["SystemRoot"]) / "System32"
    if not (system / "WCHLinkDll.dll").is_file():
        raise RuntimeError("WCH x86 driver DLL is missing. For WinUSB try --libusb.")
    shell = system / "WindowsPowerShell/v1.0/powershell.exe"
    proc = subprocess.run([str(shell), "-NoProfile", "-NonInteractive", "-Command", VERSION_PS],
                          capture_output=True, timeout=20, text=True, errors="replace")
    if proc.returncode:
        raise RuntimeError(f"WCH driver query failed. For WinUSB try --libusb.\n{proc.stderr}")
    if expected_serial is None:
        print(f"USB adapter {adapter}")
    return bytes.fromhex(proc.stdout.strip())


def libusb_query(vid, pid, expected_serial=None):
    found = devices(vid, pid)
    if len(found) != 1:
        raise RuntimeError(f"need one matching WCH interface, found {len(found)}")
    import usb.util
    dev = found[0]
    try:
        if expected_serial is not None and (dev.serial_number or "").casefold() != expected_serial.casefold():
            raise ValueError("the WCH interface does not match the management serial")
        iface = dev.get_active_configuration()[(0, 0)]
        tx, rx = bulk_pair(iface, linkdap=(vid, pid) == WCH_DAP, vendor=True)
        if tx.write(REQUEST, timeout=1000) != len(REQUEST):
            raise OSError("short WCH version request")
        return bytes(rx.read(rx.wMaxPacketSize, timeout=1000))
    finally:
        usb.util.dispose_resources(dev)


def describe(reply, *, linkdap=False):
    if len(reply) != 7 or reply[:3] != b"\x82\x0d\x04" or reply[6] != int(linkdap):
        raise ValueError(f"unexpected WCH version response {reply.hex(' ')}")
    kind = reply[5]
    # LinkE reports a packed version. Keep the actual bytes visible too.
    # See ch32-rs/wlink ProbeInfo::display_version and docs/protocol.md.
    packed = 16 * reply[3] + reply[4]
    gui = f", LinkUtility V{packed >> 4}.{packed & 15}" if kind in (2, 0x12) else ""
    mode = "LinkDAP" if linkdap else "RV"
    return (f"{MODELS.get(kind, 'Unknown')} {mode} {reply[3]}.{reply[4]} "
            f"(type 0x{kind:02x}{gui}, reply {reply.hex(' ')})")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--libusb", action="store_true", help="use PyUSB instead of the Windows WCH API")
    profile = parser.add_mutually_exclusive_group()
    profile.add_argument("--full", action="store_true", help="query a full image over USB (2fe3:0206 or 0207)")
    profile.add_argument("--linkdap", action="store_true", help="query ARM-WINUSB on 02/83 (1a86:8012)")
    parser.add_argument("--vid", type=lambda v: int(v, 0), default=0x1a86, help="libusb VID")
    parser.add_argument("--pid", type=lambda v: int(v, 0), default=0x8010, help="libusb PID")
    args = parser.parse_args()
    if args.full:
        args.libusb, args.vid, args.pid = True, 0x2fe3, None
    elif args.linkdap:
        args.libusb = True
        args.vid, args.pid = WCH_DAP
    if os.name == "nt" and not args.libusb:
        if (args.vid, args.pid) != (0x1a86, 0x8010):
            parser.error("custom IDs require --libusb")
        reply = windows_query()
    else:
        reply = libusb_query(args.vid, args.pid)
    print(describe(reply, linkdap=(args.vid, args.pid) == WCH_DAP))


if __name__ == "__main__":
    try:
        main()
    except (RuntimeError, OSError, ValueError, subprocess.SubprocessError) as error:
        sys.exit(str(error))
