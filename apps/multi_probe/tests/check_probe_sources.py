#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Compare two independent probe dispatchers with Multi-Probe and WCH OpenOCD."""
import argparse
from hashlib import sha256
import os
from pathlib import Path
import re
import subprocess
import tempfile

import check_protocol_sources as wch
from test_wch_openocd import APP, WCH, prepare_model

# Source for these two external firmware projects is never bundled. Only
# explicitly requested, hash-checked files are used for compilation or local viewing.
INPUTS = (
    ("wch-ocd", "cjacker/wch-openocd", wch.WCH_REV, {wch.DRIVER: wch.WCH[wch.DRIVER]}),
    ("v307-re", "alwaysmy/CH32V_WCH_LINKE_RE", "acef6603332bab626d5b76f853da632d431e1607", {
        "User/cmd_parser.c": "a0722ff407959384c945599b0d55c0171ad753cbbc8419d42cdf03a516bf21bf",
        "User/flash_prog.c": "64a7bc425fd1ad87e3ad02e8aa82f162e358b4f5d73dba84b877844b96caee10",
    }),
    ("bluepill", "xenpac/Bluepill-WCHlink-clone", "2560c3b9f1b490ec1960826210e891ade7f4af2c", {
        "main.c": "d53424292cd8fe5d4272811614105d67d4263bd856c918e5226b6817449eee69",
    }),
)


def function(text, name):
    start = re.search(r"^(?:static (?:inline )?)?(?:int|void|uint32_t|unsigned char) " + name + r"\(",
                      text, re.M)
    if not start:
        raise ValueError(f"missing function {name}")
    end = text.index("\n}", start.end()) + 2
    return text[start.start():end] + "\n"


def load_sources(cache, fetch):
    from compare_sources import source_file, verified

    sources = {}
    for folder, repo, commit, files in INPUTS:
        for name, digest in files.items():
            source_file(cache, fetch, folder, repo, commit, name, digest)
            path = cache / folder / name
            sources[name] = verified(path.read_bytes(), digest, path).decode("utf8")
            print(f"PASS source {repo} {commit} {name} SHA256 {digest}", flush=True)
    return sources


def extract(sources, root):
    parser = sources["User/cmd_parser.c"]
    flash = sources["User/flash_prog.c"]
    code = [line for line in flash.splitlines() if line.startswith("#define RAMCODE_OP_")]
    code.extend(function(flash, name) for name in ("flash_prog_begin_write", "flash_prog_commit_page"))
    code.extend(function(parser, name) for name in ("read_be32", "handle_group_02", "handle_group_08"))
    code.extend(function(sources["main.c"], name) for name in
                ("get_be32", "put_be32", "exec_dmi_cmd_08", "wchlink_handle_packet"))
    (root / "probe.inc").write_text("\n".join(code), encoding="utf8")
    (root / "driver.inc").write_text("".join(function(sources[wch.DRIVER], name)
                                             for name in ("DMI_OP", "wlink_rstout")), encoding="utf8")


def guide(sources):
    """Locally pair the exact input files by operation, without redistributing them."""

    driver, parser = wch.DRIVER, "User/cmd_parser.c"
    blue, program = "main.c", "User/flash_prog.c"
    adapter, proto = "src/wch/adapter.c", "src/wch/wch.c"
    flash, test = "src/wch/wch_flash.c", "tests/probe_sources.c"
    files = {}
    for _, repo, commit, pins in INPUTS:
        for name, digest in pins.items():
            files[name] = dict(name=name, label=f"{repo} · {commit[:8]}", text=sources[name],
                               sha=digest, url=f"https://github.com/{repo}/blob/{commit}/{name}")
    for name in (adapter, proto, flash, test):
        raw = (APP / name).read_bytes().replace(b"\r\n", b"\n")
        files[name] = dict(name=name, label="Multi-Probe", text=raw.decode("utf8"),
                           sha=sha256(raw).hexdigest(), url="")

    def spot(key, needle):
        hits = [n for n, line in enumerate(files[key]["text"].splitlines(), 1) if needle in line]
        if len(hits) != 1:
            raise ValueError(f"expected one source anchor {key} {needle!r}, found {hits}")
        return dict(key=key, line=hits[0])

    def step(label, left, right, note):
        return dict(label=label, left=spot(*left), right=spot(*right), note=note)

    def topic(title, question, *steps):
        return dict(group="探针命令处理", title=title, question=question, steps=steps)

    views = [
        topic("08 · DMI 帧长", "OpenOCD 一次发送几条 DMI？",
              step("1  主机发包", (driver, "pWriteData(gIndex, 1, Txbuf, &len)"),
                   (adapter, "q[1] == 8 && q[2] == 6"),
                   "WCH OpenOCD 的 DMI_OP 发 9 字节，再读 9 字节。Multi-Probe 核对 3 字节头和 6 字节载荷，寄存器地址小于 128。"),
              step("2  V307", (parser, "op      = buf[8]"), (proto, "switch (p[5])"),
                   "V307 参考实现从帧首计数，Multi-Probe 从载荷计数。两处读取的是同一个操作字节，均只处理第一条请求。"),
              step("3  Bluepill", (blue, "offset += 9;"), (adapter, "size_t n = wch_execute(q,"),
                   "Bluepill 每次前进 9 字节，在 64 字节内最多回复 7 条。Multi-Probe 只执行首次声明的长度，避免尾部填充触发寄存器写入。"),
              step("4  运行断言", (test, "assert(reply_len == 9 * replies)"),
                   (test, "packet[17] = DMI_OP_WRITE;"),
                   "测试分别送入 1 至 7 条读请求并核对应答。另将第二条换成写请求，确保 64 字节包的尾部无法改写模拟 DATA0。")),
        topic("08 · NOP 与状态", "空操作会写寄存器吗？目标错误怎样返回？",
              step("1  空操作", (parser, "dmi_write_retry(reg, payload, &dmistat);"),
                   (proto, "case DMI_OP_WRITE: st = rvdm_write"),
                   "V307 在非读分支调用写函数。Multi-Probe 只在操作码为 2 时写入，操作码 0 是空操作。"),
              step("2  DATA0", (blue, "if (op == 2)"), (test, "payload, DMI_OP_NOP,"),
                   "给空操作传入 0x50607080。Bluepill 与 Multi-Probe 保留 DATA0 的 0x11223344，V307 参考实现调用写函数，记录器的值改变。"),
              step("3  状态字节", (driver, "*oOP = Rxbuf[8];"), (proto, "out[5] = st;"),
                   "DMI_OP 返回 true 表示 USB 收发完成。调用方需要另查 oOP。Multi-Probe 在第 9 字节返回实际操作状态。"),
              step("4  错误注入", (parser, "cmd_buf[8] = dmistat;"), (test, "re_status = 3;"),
                   "给 V307 的重试函数替身设置状态 3，给本项目的双线模型注入状态 2。主机收到相应状态，失败的写请求均未改变 DATA0。")),
        topic("02 · F11 校验", "独立校验和编程后校验共用哪段代码？",
              step("1  命令分派", (parser, "flash_prog_begin_write(g_sess.chip_family, 1u)"),
                   (proto, "sub == 3 ? WCH_COMPARE"),
                   "WCH-LinkUtility 的 F11 使用 02 03。V307 参考实现把它与 02 04 送入同一路径。Multi-Probe 为它单独选择只读比较。"),
              step("2  页操作", (program, "op_mask = RAMCODE_OP_UNLOCK | RAMCODE_OP_PROGRAM;"),
                   (flash, "if (!failed && operation == WCH_COMPARE)"),
                   "V307 这条路径会请求编程，未整片擦除时还请求页擦除。测试只记录操作位。Multi-Probe 的比较分支直接读取页内容。"),
              step("3  状态与原页", (flash, "ack[3] = !failed ?"),
                   (test, "assert(flash[255] =="),
                   "改错第 256 个字节。F11 返回 41 01 01 05 且整页不变，02 04 才更新该字节并返回 41 01 01 04。下一页首字节始终不动。")),
    ]
    return dict(guide=True, views=views, files=files, license=(WCH / "LICENSE").read_text(encoding="utf8"))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cache", required=True, type=Path)
    parser.add_argument("--fetch", action="store_true", help="download missing pinned files")
    parser.add_argument("--cc", default=os.environ.get("CC", "gcc"))
    parser.add_argument("--view", type=Path, help="create an offline HTML guide for local review")
    parser.add_argument("--view-only", action="store_true", help="skip compilation, requires --view")
    args = parser.parse_args()
    if args.view_only and not args.view:
        parser.error("--view-only requires --view")
    if not __debug__:
        parser.error("Python assertions must be enabled")
    sources = load_sources(args.cache.resolve(), args.fetch)
    if args.view:
        from source_view import write_page
        write_page(args.view, guide(sources))
    if args.view_only:
        return
    with tempfile.TemporaryDirectory(prefix="probe-dispatch-") as tmp:
        root = Path(tmp)
        extract(sources, root)
        prepare_model(root)
        # adapter.h expects the port API from probe.h, not a Zephyr board.
        (root / "probe.h").write_text('#include "probe_test_port.h"\n', encoding="ascii")
        tests = APP / "tests"
        exe = root / "dispatch.exe"
        subprocess.run([args.cc, "-std=c17", "-O2", "-DCONFIG_PROBE_TEST_LINK_USB=1",
                        "-I", str(root), "-I", str(WCH), "-I", str(tests),
                        tests / "probe_sources.c", WCH / "adapter.c", WCH / "rvdm.c",
                        WCH / "wch.c", WCH / "wch_flash.c", "-o", exe], check=True)
        subprocess.run([exe], check=True, timeout=30)


if __name__ == "__main__":
    main()
