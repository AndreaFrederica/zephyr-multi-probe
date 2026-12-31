#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Reproduce the host, wire and LinkE IAP source checks without a USB device.

By default all inputs are local. --fetch downloads only the public source files
listed below. No driver, SDK, firmware or vendor application is downloaded.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from pathlib import Path
import subprocess
import sys
from urllib.error import URLError
from urllib.request import urlopen

import check_flash_sources as flash
import check_iap_sources as iap
import check_probe_sources as probes
import check_protocol_sources as protocol
import check_read_sources as readback
import check_rvswd_sources as rv
import check_swio_sources as swio
import source_review

HERE = Path(__file__).resolve().parent
# Directory, GitHub project, full commit and LF-normalized SHA256 of each file.
INPUTS = (
    ("wch-ocd", "cjacker/wch-openocd", protocol.WCH_REV, protocol.WCH),
    ("tinyusb-ocd", "hathach/openocd", "4c9931aa8b03124420ab6d7352522730116a3b36", protocol.HATHACH),
    ("wlink-329e606", "ch32-rs/wlink", "329e606b8315d449b6d185d913076cabeabc1bc6", protocol.WLINK),
    ("hybridlink", "nlhans/hybridlink", "88f7e3a35534bf291ae7ff8b412c050c7e1ae1c6",
     {**rv.HYBRID, **source_review.HYBRID}),
    ("esp32-rvswd", "Nicolai-Electronics/esp32-component-rvswd",
     "889892e94885652077c50698c2222a4dd57582a1", rv.NICOLAI),
    ("ch32v003", "openwch/ch32v003", swio.REVISION, swio.FILES),
    ("ch32v205", "ch32-riscv-ug/CH32V205", "9c5f5588a6f0e79bf5792972f4303031a3919c2b", flash.V205),
    ("ch32v20x", "openwch/ch32v20x", "b375bbbc7dfe8642d6fb7c17e6d3207ee1c3c9c1", flash.V20X),
    ("ch32v307", "openwch/ch32v307", "8b3699d9e4eafc3102e382b74266a1165a2bb584", flash.V30X),
    ("ch32f20x", "openwch/ch32f20x", "d54bae0574c23504c31c40f036718d4320962950", flash.F20X),
    ("wlink-iap", "cjacker/wlink-iap", "8c36f5e06730938414e06beb09e0ec196fb127f0",
     {"src/main.c": iap.C_MAIN, "src/usb.c": iap.C_USB}),
    ("ch32rv", "ch32-riscv-ug/ch32rv", "687291412dcbd1a3d6349f7feaa096c29d9b37f1",
     {"crates/wchlink/src/iap.rs": iap.RUST, "crates/target/generated/link_firmware.csv": iap.CATALOG}),
)


def verified(data, expected, label):
    raw = data.replace(b"\r\n", b"\n")
    if sha256(raw).hexdigest() != expected:
        raise ValueError(f"source SHA256 mismatch for {label}")
    return raw


def cache_path(cache, folder, name):
    # Keep the original upstream path in the URL, shorten the local WCH EVT
    # example path for Windows volumes with a 260-character path limit.
    rel = "one-line/" + Path(name).name if name.startswith(swio.SINGLE) else name
    path = cache / folder / rel
    if not path.resolve().is_relative_to(cache):
        raise ValueError(f"source path outside the cache: {path}")
    return path


def source_file(cache, fetch, folder, repo, commit, name, digest):
    path = cache_path(cache, folder, name)
    if path.is_file():
        verified(path.read_bytes(), digest, path)
        return
    if not fetch:
        raise ValueError(f"missing {path}, use --fetch to populate the cache")
    url = f"https://raw.githubusercontent.com/{repo}/{commit}/{name}"
    try:
        with urlopen(url, timeout=45) as response:
            data = response.read(1024 * 1024)
    except (URLError, OSError) as exc:
        raise ValueError(f"cannot fetch {url}: {exc}") from exc
    raw = verified(data, digest, url)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("xb") as f:
        f.write(raw)


def run(script, *args):
    subprocess.run([sys.executable, "-B", HERE / script, *args], check=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cache", required=True, type=Path, help="folder for pinned public sources")
    parser.add_argument("--fetch", action="store_true", help="fetch missing files after explicit opt-in")
    parser.add_argument("--image", type=Path, help="run the full compiled checks using a local LinkE BIN")
    parser.add_argument("--archive", type=Path, help="also compare a local wch-openocd-src.tar")
    parser.add_argument("--review", type=Path, help="export checked source diffs. Omit --image to skip all compiled tests")
    report = parser.add_mutually_exclusive_group()
    report.add_argument("--view", type=Path, help="side-by-side sources with a shared ancestor")
    report.add_argument("--all-sources", type=Path, metavar="REPORT.html",
                        help="one offline audit of the host, probe dispatchers, SDK and local implementation")
    args = parser.parse_args()
    if args.all_sources:
        args.view = args.all_sources
    if args.image is None and args.review is None and args.view is None:
        parser.error("specify --all-sources, --review, --view or --image")
    if args.view and args.review and args.view.resolve().is_relative_to(args.review.resolve()):
        parser.error("--view must be outside the --review directory")
    if args.image is not None and not args.image.is_file():
        parser.error("--image needs an existing LinkE build")
    inputs = []
    # The shared OpenOCD driver is already pinned by INPUTS.
    extras = probes.INPUTS[1:] if args.all_sources else ()
    for key, repo, rev, files in INPUTS + extras:
        if args.image is None and not args.all_sources:
            # A plain diff needs only common ancestors. The HTML reader also
            # includes the host functions for the two cross-file examples.
            if key in ("wch-ocd", "tinyusb-ocd"):
                names = [protocol.DRIVER, protocol.NOR]
                if args.view and key == "tinyusb-ocd":
                    names.append(protocol.RISCV013)
                if args.view and key == "wch-ocd":
                    names.append(protocol.DMI_TARGET)
                files = {name: files[name] for name in names}
            elif args.view and key in readback.METHODS:
                files = {}
            elif key != "hybridlink":
                continue
        if key in readback.METHODS:
            path, digest = readback.METHODS[key]
            files = {**files, path: digest}
            if args.view:
                files.update([readback.LICENSES[key]])
        inputs.append((key, repo, rev, files))
    cache = args.cache.resolve()
    with ThreadPoolExecutor(max_workers=4) as pool:
        jobs = [pool.submit(source_file, cache, args.fetch, folder, repo, commit, name, digest)
                for folder, repo, commit, files in inputs for name, digest in files.items()]
        for job in jobs:
            job.result()
    for _, repo, commit, files in inputs:
        print(f"PASS source {repo} {commit}, {len(files)} files", flush=True)
    wch = cache / "wch-ocd"
    if args.image is None and args.archive:
        original = protocol.sources(args.archive, protocol.WCH)
        names = list(protocol.WCH) if args.all_sources else [protocol.DRIVER, protocol.NOR]
        if args.view and not args.all_sources:
            names.append(protocol.DMI_TARGET)
        for name in names:
            if original[name] != protocol.pinned(name, (wch / name).read_bytes(), protocol.WCH[name]):
                raise ValueError(f"archive differs from the pinned source at {name}")
        print(f"PASS {len(names)} OpenOCD review files match the WCH archive")
    source_review.compare(cache, inputs, args.review, args.view, combined=bool(args.all_sources))
    if args.image is None:
        print(f"PASS {len(jobs)} upstream files, source review only, no build or USB")
        return
    alt = cache / "tinyusb-ocd"
    ref = [args.archive, "--mirror", wch] if args.archive else [wch]
    run("check_protocol_sources.py", *ref, "--wlink", cache / "wlink-329e606", "--hathach", alt)
    run("test_wch_openocd.py", wch, args.image, "--hathach", alt)
    run("check_dmi_sources.py", wch)
    run("check_read_sources.py", cache)
    run("check_rvswd_sources.py", cache / "hybridlink", cache / "esp32-rvswd")
    run("check_swio_sources.py", cache / "ch32v003")
    run("check_flash_sources.py", cache)
    run("check_iap_sources.py", "--wlink-iap", cache / "wlink-iap", "--ch32rv", cache / "ch32rv")
    checks = 8
    if args.all_sources:
        run("check_probe_sources.py", "--cache", cache)
        checks += 1
    print(f"PASS {len(jobs)} files from {len(inputs)} source trees, {checks} source checks, no USB")


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, subprocess.CalledProcessError) as exc:
        sys.exit(f"source comparison failed: {exc}")
