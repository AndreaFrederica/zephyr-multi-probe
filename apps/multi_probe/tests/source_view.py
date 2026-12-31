# SPDX-License-Identifier: Apache-2.0
"""Build an offline source reader from the verified bytes used by source_review."""
from difflib import SequenceMatcher
from hashlib import sha256
import json
from pathlib import Path
import subprocess
import tempfile

from check_protocol_sources import APP, DMI_TARGET, DRIVER, NOR, RISCV013


def patched_host(sources, env):
    """Show just the common driver patch, before the transport-specific build edits."""
    patch = (APP / "tools/wch-write.patch").read_bytes().replace(b"\r\n", b"\n")
    with tempfile.TemporaryDirectory(prefix="probe-driver-") as tmp:
        work = Path(tmp)
        for name in (DRIVER, NOR, DMI_TARGET):
            path = work / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(sources[name])

        def apply(*args):
            return subprocess.run(["git", "-c", "core.autocrlf=false", "apply", *args, "-"],
                                  cwd=work, input=patch, stdout=subprocess.PIPE, env=env(work),
                                  timeout=20, check=True).stdout

        paths = [line.split(b"\t", 2)[2].decode() for line in apply("--numstat").splitlines()]
        if sorted(paths) != sorted(sources):
            raise ValueError("unexpected paths in wch-write.patch")
        apply("--whitespace=error")
        result = {name: (work / name).read_bytes() for name in sources}
        apply("--reverse", "--whitespace=nowarn")
        if any((work / name).read_bytes() != raw for name, raw in sources.items()):
            raise ValueError("reverse patch failed to recover the pinned driver")
        return result, sha256(patch).hexdigest()


def collect(trees, pairs, host_cache, readers, target_driver, env):
    data = {"files": {}, "views": [], "license": (APP / "src/wch/LICENSE").read_text(encoding="utf8")}

    def source(key, name, raw):
        label = {"multi-probe": "Multi-Probe", "patched": "WCH + wch-write.patch"}.get(key)
        url = ""
        if not label:
            repo, rev, pins = trees[key]
            if sha256(raw).hexdigest() != pins[name]:
                raise ValueError(f"unexpected input {key}/{name}")
            label = f"{repo} · {rev[:8]}"
            url = f"https://github.com/{repo}/blob/{rev}/{name}"
        tag = f"{key}/{name}"
        data["files"][tag] = dict(label=label, url=url, name=name, sha=sha256(raw).hexdigest(),
                                  text=raw.decode("utf8"))
        return tag

    def pair(group, name, left, right):
        a, b = (data["files"][key]["text"].splitlines(True) for key in (left, right))
        blocks = SequenceMatcher(None, a, b).get_opcodes()
        data["views"].append(dict(group=group, title=Path(name).name, a=left, b=right, blocks=blocks))

    # The cache and the device engine are different programs. Pair their
    # functions by purpose, never by similar-looking lines.
    target = "multi-probe/src/wch/rvdm.c"
    cache = source("tinyusb-ocd", RISCV013, host_cache)
    data["views"].append(dict(group="跨文件定位", title="0x22 · 读回为零", a=cache, b=target))
    read_sources = {}
    for key, name, raw, notice in readers:
        repo = trees[key][0]
        read_sources[key] = source(key, name, raw)
        data["license"] += "\n" + repo + "\n" + notice.decode("utf8")
    data["views"].append(dict(group="跨文件定位", title="0x0c · 读回字节序",
                              a=read_sources["wlink-329e606"], b="multi-probe/src/wch/wch.c",
                              second=read_sources["ch32rv"], origin="hybridlink/app/wch.c"))
    originals = {}
    for left, right, original, dest, before, after in pairs:
        group = "探针固件" if right == "multi-probe" else "OpenOCD 分支"
        pair(group, original, source(left, original, before), source(right, dest, after))
        if left == "wch-ocd":
            originals[original] = before
    originals[DMI_TARGET] = target_driver
    source("wch-ocd", DMI_TARGET, target_driver)
    patched, data["patch"] = patched_host(originals, env)
    for name, raw in patched.items():
        pair("随包公共补丁", name, "wch-ocd/" + name, source("patched", name, raw))
    def point(prefix, name, text):
        key = prefix + "/" + name
        lines = data["files"][key]["text"].splitlines()
        hits = [n for n, line in enumerate(lines, 1) if text in line]
        if len(hits) != 1:
            raise ValueError(f"unexpected DMI source marker in {key}: {text}")
        return dict(key=key, line=hits[0])

    def stage(label, file, left, right, note):
        return dict(label=label, left=point("wch-ocd", file, left),
                    right=point("patched", file, right), note=note)

    data["views"].insert(2, dict(group="跨文件定位", title="08 · DMI 错误",
                                 question="为什么少收了 5 字节，OpenOCD 仍报告成功？", steps=[
        stage("1  短回复", DRIVER, "if (pReadData(gIndex, 1, Rxbuf, &len))", "len != sizeof(rx)",
              "左侧接收前将 9 字节清零。只收到前 4 字节时，未写入的状态字节仍为 0。右侧要求收发各 9 字节，再核对包头、寄存器地址和状态。"),
        stage("2  写入失败", DMI_TARGET, "status = recvOP;", "if (!transfer(0, address,",
              "原始写分支忽略传输结果。遇到 BUSY 后，清错成功但重试丢失时可能沿用旧状态。右侧先核对每次传输，再判断设备状态。"),
        stage("3  BUSY 重试", DMI_TARGET, "transfer(0, (unsigned char\t)DM_ABSTRACTCS,",
              "if (!transfer(0, DM_ABSTRACTCS,",
              "原始分支忽略清错请求是否成功。补丁检查状态和超时，清错失败时终止。主机只有在读取成功时才更新调用者的值。"),
    ]))
    return data


def write_page(path, data):
    if path.suffix.lower() != ".html" or path.is_symlink():
        raise ValueError("choose a regular .html file for --view")
    # Embed only JSON in the data element. Render all source text using textContent.
    encoded = json.dumps(data, ensure_ascii=False, separators=(",", ":")).replace("<", r"\u003c")
    template = Path(__file__).with_suffix(".html").read_text(encoding="utf8")
    if template.count("__REVIEW_DATA__") != 1:
        raise ValueError("invalid source view template")
    page = template.replace("__REVIEW_DATA__", encoded).encode("utf8")
    if path.exists():
        if not path.is_file() or path.read_bytes() != page:
            raise ValueError(f"choose a new --view file, existing content differs at {path}")
    else:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("xb") as stream:
            stream.write(page)
    print(f"PASS source view {len(data['views'])} comparisons, {len(data['files'])} sources, "
          f"SHA256 {sha256(page).hexdigest()}", flush=True)
