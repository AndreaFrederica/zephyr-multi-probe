#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Compile the pinned Rust ReadMemory methods and run them against Multi-Probe C."""
import argparse
from hashlib import sha256
import os
from pathlib import Path
import shutil
import subprocess
import tempfile

from test_wch_openocd import APP, WCH, prepare_model

# These are also the two source pairs shown in the optional offline reader.
WLINK = "wlink-329e606"
CH32RV = "ch32rv"
METHODS = {
    WLINK: ("src/operations.rs", "1f0bffb6f1d11d81043b2ed59932d476ad9de218a9533c0916833124bf4c253f"),
    CH32RV: ("crates/wchlink/src/probe.rs", "05ec6cbb74caa44cd3e6831ab0a05b627dbdb909e1aa791892dd0130a616d621"),
}
LICENSES = {
    WLINK: ("LICENSE-MIT", "ad1d6e3fdf2f945202f09e9b7d418a25e73b0966f2a05bdbeba2ec25490c2227"),
    CH32RV: ("LICENSE", "2f0b97f4a5e049673f18a629cdd9fe45d4f97579d0b6dc27c20865a901dcf5b0"),
}


def method(cache, tree, receiver, signature):
    name, digest = METHODS[tree]
    data = (cache / tree / name).read_bytes().replace(b"\r\n", b"\n")
    if sha256(data).hexdigest() != digest:
        raise ValueError(f"unexpected SHA256 for {tree}/{name}")
    text = data.decode("utf8")
    start = text.index(f"    pub fn {signature}(")
    end = text.index("\n    }\n", start) + len("\n    }\n")
    print(f"PASS source {tree}/{name} SHA256 {digest}", flush=True)
    return f"impl {receiver}<'_> {{\n" + text[start:end] + "}\n"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("cache", type=Path)
    parser.add_argument("--cc", default=os.environ.get("CC", "gcc"))
    parser.add_argument("--rustc", default=os.environ.get("RUSTC", "rustc"))
    args = parser.parse_args()
    readers = (method(args.cache, WLINK, "Wlink", "read_memory") +
               method(args.cache, CH32RV, "Ch32rv", "read_mem"))
    with tempfile.TemporaryDirectory(prefix="mp-read-") as tmp:
        root = Path(tmp)
        prepare_model(root)
        (root / "readers.inc").write_text(readers, encoding="utf8")
        shutil.copyfile(APP / "tests/wch_read.rs", root / "host.rs")
        device = root / "device.exe"
        host = root / "host.exe"
        subprocess.run([args.cc, "-std=c17", "-O2", "-DCONFIG_PROBE_TEST_LINK_USB=1",
                        "-I", str(root), "-I", str(WCH), APP / "tests/wch_read.c", WCH / "rvdm.c",
                        WCH / "wch.c", WCH / "wch_flash.c", "-o", device], check=True)
        subprocess.run([args.rustc, "--edition=2021", root / "host.rs", "-o", host], check=True)
        subprocess.run([host, device], check=True, timeout=60)


if __name__ == "__main__":
    main()
