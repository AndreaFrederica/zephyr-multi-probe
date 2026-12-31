#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Line-by-line review of code with a common origin. Used by compare_sources.py."""
from difflib import diff_bytes, unified_diff
from hashlib import sha256
import os
from pathlib import Path
import subprocess
import tempfile

from check_protocol_sources import DMI_TARGET, DRIVER, NOR, RISCV013

APP = Path(__file__).resolve().parents[1]
# rvswd.c and rvswd.h are already pinned by check_rvswd_sources.py.
HYBRID = {
    "app/rvdm.c": "4e9a127ceb956138e91829c1b9247a09272d0acd64c6a43ec865581aab0f14e6",
    "app/rvdm.h": "6f8ce1b57a5625c6ad0c7261f13ae531ffe43a9e5e8abdbeedafd63cfea07c08",
    "app/wch.c": "43b6672c4e0c024d71973a72ce6f98005a4c64d388ec48b6241ead1422963cf5",
    "app/wch.h": "298da956a67c4182e596aeffc585582ee7b668497c5d9544b2e583cb3c268c86",
    "app/wch_flash.c": "5dc4d50228c4b718702f3629e59a9bf1fe1223e1b3714d608ee878eb278be95b",
    "app/wch_flash.h": "ac2a9f04d3715393566414b0a103ca61f711a41fc25ae4fdbe90b904d080b76e",
}


def git_env(work):
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env["GIT_CEILING_DIRECTORIES"] = str(work.parent)
    return env


def checked_diff(work, path, before, after):
    # Use a common path in the patch header so that a normal git apply in a
    # temporary directory can check every hunk. Never modify either tree.
    name = path.encode("ascii")
    diff = b"".join(diff_bytes(unified_diff, before.splitlines(True), after.splitlines(True),
                               fromfile=b"a/" + name, tofile=b"b/" + name))
    if not diff:
        return diff, 0, 0
    test_file = work / path
    test_file.parent.mkdir(parents=True, exist_ok=True)
    test_file.write_bytes(before)
    env = git_env(work)
    for direction, expected in (([], after), (["--reverse"], before)):
        subprocess.run(["git", "-c", "core.autocrlf=false", "apply", "--whitespace=nowarn", *direction, "-"],
                       input=diff, check=True, cwd=work, env=env, timeout=20)
        if test_file.read_bytes() != expected:
            raise ValueError(f"source diff failed to reproduce {path}")
    lines = diff.splitlines()[2:]
    return diff, sum(s.startswith(b"+") for s in lines), sum(s.startswith(b"-") for s in lines)


def save(directory, files):
    # A repeat run may reuse an identical report. Never overwrite earlier
    # evidence, sources or a symlink supplied as an output path.
    if directory.is_symlink():
        raise ValueError("the review directory must not be a symlink")
    directory.mkdir(parents=True, exist_ok=True)
    for old in directory.iterdir():
        if old.is_symlink() or old.name not in files or not old.is_file() or old.read_bytes() != files[old.name]:
            raise ValueError(f"choose a new --review directory, existing content differs at {old}")
    for name, data in files.items():
        dest = directory / name
        if not dest.exists():
            with dest.open("xb") as stream:
                stream.write(data)


def compare(cache, inputs, output, view=None, *, combined=False):
    trees = {folder: (repo, commit, files) for folder, repo, commit, files in inputs}
    rows = ["# Source comparison", "",
            "Each diff runs from the left source to the right. SHA-256 values use LF line endings. "
            "Each nonempty diff is applied and reversed in a temporary tree before export.", "",
            "The firmware comparison covers the eight files derived from MIT-licensed hybridlink. "
            "The host comparison covers two OpenOCD branches before the local wch-write.patch. "
            "Neither tree is the factory WCH-LinkE firmware.", "",
            "| Diff | Left | Right | Added | Removed |", "| --- | --- | --- | ---: | ---: |"]
    sums, report, pairs = [], {}, []

    def source(key, name):
        local = key == "multi-probe"
        file = APP / name if local else cache / key / name
        data = file.read_bytes().replace(b"\r\n", b"\n")
        digest = sha256(data).hexdigest()
        sums.append(f"{digest}  {key}/{name}")
        if local:
            return data, f"Multi-Probe {name}"
        repo, rev, pins = trees[key]
        if digest != pins[name]:
            raise ValueError(f"unexpected {repo} source at {name}")
        return data, f"[{repo} {rev[:8]} {name}](https://github.com/{repo}/blob/{rev}/{name})"

    with tempfile.TemporaryDirectory(prefix="multi-probe-review-") as tmp:
        for left, right, names in (("hybridlink", "multi-probe", sorted(trees["hybridlink"][2])),
                                   ("wch-ocd", "tinyusb-ocd", (DRIVER, NOR))):
            for name in names:
                base = Path(name).name
                dest = "src/wch/" + base if right == "multi-probe" else name
                before, old = source(left, name)
                after, new = source(right, dest)
                pairs.append((left, right, name, dest, before, after))
                if combined and not output:
                    continue  # Only exported patch files need a round trip through Git.
                diff, adds, deletes = checked_diff(Path(tmp), dest, before, after)
                key = base + ".diff"
                report[key] = diff
                rows.append(f"| [{base}]({key}) | {old} | {new} | {adds} | {deletes} |")
            if not combined or output:
                print(f"PASS source diff {left} -> {right}, {len(names)} files, apply and reverse", flush=True)
    if output:
        report["README.md"] = ("\n".join(rows) + "\n").encode()
        report["inputs.sha256"] = ("\n".join(sums) + "\n").encode()
        save(output, report)
    if view:
        import check_read_sources as readback
        import source_view
        host_cache, _ = source("tinyusb-ocd", RISCV013)
        target_driver, _ = source("wch-ocd", DMI_TARGET)
        readers = []
        for key, (name, _) in readback.METHODS.items():
            raw, _ = source(key, name)
            license_name = readback.LICENSES[key][0]
            notice, _ = source(key, license_name)
            readers.append((key, name, raw, notice))
        data = source_view.collect(trees, pairs, host_cache, readers, target_driver, git_env)
        if combined:
            import source_index
            source_index.extend(data, cache, trees)
        source_view.write_page(view, data)
