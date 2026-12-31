#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Run a pinned wlink ProbeSession on a native_sim vutility executable (Linux)."""
import argparse
from hashlib import sha256
import io
from pathlib import Path
import subprocess
import tarfile
import tempfile

from serial_host import running

REV = "329e606b8315d449b6d185d913076cabeabc1bc6"
INPUTS = "379b6702519f47e8fc2a24ec4a5ae5fca209560a825994809fa5d9096198dce2"


def export(repo, root):
    # Use git objects, never the user's working tree or its Cargo configuration.
    raw = subprocess.check_output([
        "git", "--no-replace-objects", "-C", repo, "archive", "--format=tar", REV,
        "Cargo.lock", "Cargo.toml", "LICENSE-MIT", "LICENSE-APACHE", "README.md", "src",
    ])
    digest = sha256()
    with tarfile.open(fileobj=io.BytesIO(raw)) as archive:
        files = {f.name: archive.extractfile(f).read() for f in archive if f.isfile()}
    for name, data in sorted(files.items()):
        digest.update(name.encode() + b"\0" + sha256(data).digest())
    if digest.hexdigest() != INPUTS:
        raise ValueError(f"unexpected wlink inputs at {REV}")
    for name, data in files.items():
        target = root / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
    print(f"PASS wlink {REV}, {len(files)} files SHA256 {INPUTS}", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--wlink", type=Path, required=True, help="local ch32-rs/wlink Git repository")
    parser.add_argument("--simulator", type=Path, required=True, help="vutility/zephyr/zephyr.exe")
    parser.add_argument("--port", type=int, default=4441, help="loopback port built into the test model")
    parser.add_argument("--offline", action="store_true", help="use the local Cargo dependency cache")
    args = parser.parse_args()
    if not args.simulator.is_file() or not 1 <= args.port <= 65535:
        parser.error("expected a vutility executable and a valid test port")
    with tempfile.TemporaryDirectory(prefix="multi-probe-wlink-") as tmp:
        root = Path(tmp)
        export(args.wlink, root)
        flags = ["--locked"] + (["--offline"] if args.offline else [])
        subprocess.run(["cargo", "test", *flags, "--all-targets"], cwd=root, check=True)
        # A second crate root permits injection into the original Rust types.
        # The upstream library and all its protocol methods remain byte exact.
        lib = (root / "src/lib.rs").read_bytes()
        backend = Path(__file__).with_name("wlink_model.rs").read_bytes()
        (root / "src/virtual_probe.rs").write_bytes(lib + b"\n" + backend)
        with (root / "Cargo.toml").open("a", encoding="utf8") as manifest:
            manifest.write('\n[[bin]]\nname="mp-host"\npath="src/virtual_probe.rs"\n')
        cmd = ["cargo", "run", *flags, "--bin", "mp-host"]
        subprocess.run(["cargo", "build", *cmd[2:]], cwd=root, check=True)
        marker = f"Virtual USB host on 127.0.0.1:{args.port}"
        with running([str(args.simulator.resolve()), "-no-color"], marker, start_timeout=140):
            subprocess.run([*cmd, "--", str(args.port)], cwd=root, check=True, timeout=1800)


if __name__ == "__main__":
    main()
