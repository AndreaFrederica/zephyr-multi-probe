#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Compile both upstream LinkE IAP senders with USB replaced by memory pipes.

Read local source checkouts only. No package installation, actual USB library,
probe, or firmware distribution is required. See docs/protocol.md for revisions.
"""
import argparse
import hashlib
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import linke_iap as iap
import linke_restore as restore

C_MAIN = "08b78fc753c6ff3dfad43118ffe085ec9a4636562e3077b4ed06c1b0b5d106bd"
C_USB = "ab68aa8764fb1e47855db5a02beda6eaa991b5262ec0da6636960cc46929601b"
RUST = "c260044ac9bc53cbadb6f3bc77f3e865046370b7c74fe1b88a94c0eb1c24c84c"
CATALOG = "02cd35f8cb91acddcccdce286c24cb426c28257aa44e69c33eaf9a5515a38605"


def checked(root, rel, expected):
    path = root / rel
    if path.is_file():
        raw = path.read_bytes()
    else:
        # Some source-only checkouts omit the generated CSV from the worktree.
        raw = subprocess.check_output(["git", "-C", root, "show", "HEAD:" + rel], timeout=30)
    raw = raw.replace(b"\r\n", b"\n")
    if hashlib.sha256(raw).hexdigest() != expected:
        raise ValueError(f"unexpected SHA256 for {rel}")
    print(f"PASS source {rel} SHA256 {expected}")
    return raw.decode("utf-8")


C_PIPE = r"""
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#ifdef _WIN32
#include <io.h>
#include <fcntl.h>
#endif
#define u_int8_t uint8_t
#define usleep(usec) ((void)0)
struct libusb_device_handle { int pending; };
static int pWriteData(struct libusb_device_handle *h, int ep, unsigned char *b, unsigned *n) {
    if (ep != 2 || h->pending || *n < 4 || *n > 64) abort();
    putchar(*n);
    if (fwrite(b, 1, *n, stdout) != *n) abort();
    h->pending = b[0] != 0x83;
    return 0;
}
static int pReadData(struct libusb_device_handle *h, int ep, unsigned char *b, unsigned *n) {
    if (ep != 2 || !h->pending || *n != 2) abort();
    h->pending = b[0] = b[1] = 0;
    return 0;
}
#include "functions.inc"
int main(void) {
#ifdef _WIN32
    _setmode(_fileno(stdin), _O_BINARY);
    _setmode(_fileno(stdout), _O_BINARY);
#endif
    struct libusb_device_handle h = {0};
    static char data[131072];
    long n = (long)fread(data, 1, sizeof(data), stdin);
    return n <= 0 || erase_app_flash(&h) || flash_firmware(&h, data, n, 0x80) ||
           flash_firmware(&h, data, n, 0x82) || quit_iap_mode(&h) || h.pending;
}
"""

RUST_PIPE = r"""
#![allow(dead_code)]
use std::{io::{Read, Write}, time::Duration};
#[derive(Debug)]
enum IapError {
    EmptyImage,
    ShortWrite { written: usize, expected: usize },
    UnexpectedReply { offset: usize, reply: Vec<u8> },
}
struct Pipe { pending: std::cell::Cell<bool> }
impl Pipe {
    fn write(&self, tx: &[u8], _: Duration) -> Result<usize, IapError> {
        assert!(!self.pending.get());
        self.pending.set(tx[0] != 0x83);
        std::io::stdout().write_all(&[tx.len() as u8]).unwrap();
        std::io::stdout().write_all(tx).unwrap();
        Ok(tx.len())
    }
    fn read(&self, rx: &mut [u8], _: Duration) -> Result<usize, IapError> {
        assert!(self.pending.replace(false));
        rx[..2].fill(0);
        Ok(2)
    }
}
struct IapDevice { iface: Pipe, timeout: Duration }
include!("functions_rs.inc");
fn main() {
    assert_eq!((EP_OUT, EP_IN), (2, 0x82));
    let mut image = Vec::new();
    std::io::stdin().read_to_end(&mut image).unwrap();
    let mut dev = IapDevice { iface: Pipe { pending: false.into() }, timeout: DEFAULT_TIMEOUT };
    dev.update(&image, |_, _| {}).unwrap();
    assert!(!dev.iface.pending.get());
}
"""


def build(root, args):
    host = checked(args.wlink_iap, "src/main.c", C_MAIN)
    usb = checked(args.wlink_iap, "src/usb.c", C_USB)
    if "jtag_libusb_bulk_read(handle, endpoint|0x80" not in usb:
        raise ValueError("unexpected C read endpoint mapping")
    funcs = []
    for name in ("erase_app_flash", "flash_firmware", "quit_iap_mode"):
        match = re.search(r"^int " + name + r"\(.*?^}", host, re.MULTILINE | re.DOTALL)
        funcs.append(match[0])
    (root / "functions.inc").write_text("\n".join(funcs), encoding="utf-8")
    (root / "host.c").write_text(C_PIPE, encoding="utf-8")
    rust = checked(args.ch32rv, "crates/wchlink/src/iap.rs", RUST)
    consts = rust[rust.index("const EP_OUT:"):rust.index("const BOOTLOADER_SIZES:")]
    methods = rust[rust.index("    fn frame("):rust.index("impl Pass {")]
    (root / "functions_rs.inc").write_text(consts + "impl IapDevice {\n" + methods, encoding="utf-8")
    (root / "host.rs").write_text(RUST_PIPE, encoding="utf-8")
    catalog = checked(args.ch32rv, "crates/target/generated/link_firmware.csv", CATALOG).splitlines()
    source = (Path(__file__).resolve().parents[1] / "src/restore/transfer.c").read_text(encoding="utf-8")
    rows = re.findall(r'\{(\d+),\s*(\d+),\s*((?:"(?:\\x[0-9a-f]{2})+"\s*)+)\}', source)
    device = {int(v): (int(size), "".join(re.findall(r"\\x([0-9a-f]{2})", text)))
              for size, v, text in rows}
    if len(rows) != len(restore.RELEASES) or device != restore.RELEASES:
        raise ValueError("self-restore worker and host disagree on approved stock releases")
    for minor, (length, sha) in sorted(device.items()):
        if f"{sha},WCH-LinkE,CH32V305,,with-bootloader,{iap.FULL},{length},2.{minor}" not in catalog:
            raise ValueError(f"unexpected self-restore full release 2.{minor}")
        print(f"PASS catalog, host and RAM worker agree on complete LinkE 2.{minor}, {length} bytes, {sha}")
    for minor, (size, app, full) in iap.RELEASES.items():
        for sha, kind, name, length in [(app, "application", iap.APP, size),
                                        (full, "with-bootloader", iap.FULL, size + iap.BOOT)]:
            if f"{sha},WCH-LinkE,CH32V305,,{kind},{name},{length},2.{minor}" not in catalog:
                raise ValueError(f"unrecognized catalog entry for {name} 2.{minor}")
        print(f"PASS WCH-LinkE 2.{minor} CH32V305 both names, sizes and hashes in ch32rv catalog")
    subprocess.run([args.cc, "-std=c17", "-O2", "host.c", "-o", "host-c.exe"], cwd=root, check=True)
    subprocess.run([args.rustc, "--edition=2021", "host.rs", "-o", "host-rust.exe"], cwd=root, check=True)


def compare(root, label, data):
    frames = list(iap.frames(data))
    expected = b"".join(bytes([len(frame)]) + frame for frame in frames)
    for name in ("host-c.exe", "host-rust.exe"):
        got = subprocess.check_output([root / name], input=data, cwd=root, timeout=20)
        if got != expected:
            raise ValueError(f"{name} IAP frames differ for {label}")
    print(f"PASS C, Rust, Python identical for {label}, {len(data)} bytes, {len(frames)} frames")


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--wlink-iap", type=Path, required=True)
    p.add_argument("--ch32rv", type=Path, required=True)
    p.add_argument("--cc", default=os.environ.get("CC", "gcc"))
    p.add_argument("--rustc", default=os.environ.get("RUSTC", "rustc"))
    p.add_argument("--firmware-dir", action="append", type=Path, default=[])
    p.add_argument("--slot", type=Path)
    args = p.parse_args()
    with tempfile.TemporaryDirectory(prefix="mp-iap-") as temp:
        root = Path(temp).resolve()
        build(root, args)
        for length in (1, 60, 61, 65535, 65536, 65537, iap.LIMIT):
            compare(root, "fixture", (bytes(range(251)) * (length // 251 + 1))[:length])
        for path in args.firmware_dir:
            data, minor = iap.stock_image(path)
            full = (path / iap.FULL).read_bytes()[:iap.BOOT]
            if iap.CONFIG not in full or not any(device in full for device in iap.DEVICES):
                raise ValueError("unexpected bootloader descriptors")
            compare(root, f"stock 2.{minor} SHA256 {iap.digest(data)}", data)
        if args.slot:
            data = iap.slot_image(args.slot)
            compare(root, f"experimental slot SHA256 {iap.digest(data)}", data)
        print("LIMITS | Memory pipes only. No USB device or execution of a vendor firmware image.")


if __name__ == "__main__":
    main()
