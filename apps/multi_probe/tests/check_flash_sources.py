#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Compare WCH EVT page writers with the probe's actual DMI stores, without USB."""
import argparse
import os
from pathlib import Path
import re
import subprocess
import tempfile

import check_swio_sources as swio
from check_protocol_sources import sources
from test_wch_openocd import APP, WCH, prepare_model

SRC = "EVT/EXAM/SRC/Peripheral/src/"
V205 = {
    SRC + "ch32v205_flash.c": "9603814cf9d9d32a5e80dd998b662379f76b48222afdcff0541a163cffb315a4",
    SRC + "ch32v205_dbgmcu.c": "3fdbf1a16d2328ea66ab1f865677cc143a299872122a6b91ca631d72933007aa",
}
V20X = {SRC + "ch32v20x_flash.c": "19c421e76984d9dcb3d9cb813814919333478fc19066787fd0d532f4d37153bd"}
V30X = {SRC + "ch32v30x_flash.c": "b3d23d60d43852aece0cc420634309c39d07e6b228172898fffe547a7159e320"}
V003 = {SRC + "ch32v00x_flash.c": swio.FILES[SRC + "ch32v00x_flash.c"]}


ARM_SRC = "EVT/EXAM/SRC/StdPeriphDriver/src/"
F20X = {
    ARM_SRC + "ch32f20x_flash.c": "0f519e6c36151b3cd62ad1430261dfb54d24a2a9d12d3fe894d39f3f08320534",
    ARM_SRC + "ch32f20x_dbgmcu.c": "66a10649d5a784d00a02a477dae4ce22b8d22b0ccb49b1cc54e581305c35de10",
}


def functions(text, names):
    found = []
    for name in names:
        match = re.search(r"^(?:static bool|void|FLASH_Status) " + name + r"\([^;]*?\).*?^}", text, re.S | re.M)
        if not match:
            raise ValueError(f"missing function {name}")
        found.append(match[0])
    return "\n".join(found)


def check_arm(root, args):
    contents = sources(args.cache / "ch32f20x", F20X)
    chip_ids = re.findall(r"CH32F\w+-0x([0-9a-fA-F]{6})x([\da-fA-F])", contents[ARM_SRC + "ch32f20x_dbgmcu.c"])
    if len(set(chip_ids)) != 12:
        raise ValueError("F20x CHIPID list changed")
    (root / "arm_ids.inc").write_text("".join(f"0x{prefix}0{n}u,\n" for prefix, n in chip_ids), encoding="ascii")
    text = contents[ARM_SRC + "ch32f20x_flash.c"]
    names = ("FLASH_Unlock", "FLASH_Lock", "FLASH_ProgramHalfWord")
    body = functions(text, names).replace("FLASH->KEYR = ", "sdk_key(")
    body = re.sub(r"sdk_key\((FLASH_KEY[12]);", r"sdk_key(\1);", body)
    body = body.replace("*( __IO uint16_t * )Address = Data;", "sdk_half(Address, Data);")
    body = body.replace("FLASH->CTLR", "sdk_control")
    if "FLASH->" in body or "__IO" in body:
        raise ValueError("F20x unhandled MMIO")
    definitions = re.findall(r"^#define\s+(\w+)[ \t]+([^\n]+)", text, re.M)
    macros = [f"#define {k} {v}" for k, v in definitions if k in set(re.findall(r"\b\w+\b", body))]
    (root / "arm_sdk.inc").write_text("\n".join(macros) + "\n" + body, encoding="utf-8")
    link = (WCH / "linkdap.c").read_text(encoding="utf-8")
    defs = link[link.index("#define DP_IDCODE"):link.index("enum phase")]
    parts = functions(link, ("put", "mem_read", "mem_write", "identify", "wait_idle", "unlock", "compare", "program"))
    (root / "arm_probe.inc").write_text(defs + parts, encoding="utf-8")
    exe = root / "halfwords.exe"
    subprocess.run([args.cc, "-std=c17", "-O2", "-Wall", "-Werror", "-I", root,
                    APP / "tests/arm_flash_sources.c", "-o", exe], check=True)
    subprocess.run([exe], check=True, timeout=20)


def sdk_file(text, name):
    # Preserve the vendor control flow, busy loops, page count, word arithmetic
    # and masks. Redirect only MMIO. No vendor source is checked into this app.
    names = ("FLASH_Unlock_Fast", "FLASH_ErasePage_Fast", "FLASH_ROM_WRITE")
    body = re.sub(r"^(?=void |FLASH_Status )", "static ", functions(text, names), flags=re.M)
    definitions = re.findall(r"^#define\s+(\w+)[ \t]+([^\n]+)", text, re.M)
    symbols = set(re.findall(r"\b\w+\b", body))
    macros = [f"#define {k} {v}" for k, v in definitions if k in symbols]
    if name == "v20x":
        # The SDK differentiates D6 and D8. Keep that choice intact.
        block = re.search(r"^#if defined\(CH32V20x_D8\).*?^#endif", text, re.M | re.S)
        if not block:
            raise ValueError("missing V20x capacity selection")
        macros = [s for s in macros if not s.startswith("#define ValidAddrEnd ")] + [block[0]]
    body, count = re.subn(r"\*\((?:__IO )?uint32_t \*\)\(?StartAddr\)? = \*\(uint32_t \*\)pbuf;",
                          "sdk_store(StartAddr, *pbuf);", body)
    if count != 1:
        raise ValueError(f"{name} unexpected page buffer I/O")
    # Keep read-modify-write operations, including V205's erase bit reset.
    body = re.sub(r"FLASH->(KEYR|MODEKEYR|CTLR|ADDR) ([|&]?=) ([^;]+);",
                  r"sdk.\1 \2 \3; sdk.\1 = sdk_reg(REG_\1, sdk.\1);", body)
    body = body.replace("FLASH->STATR & ", "sdk_status() & ")
    if "FLASH->" in body or "*(" in body:
        raise ValueError(f"{name} unhandled MMIO")
    return ('#include "flash_sdk.h"\n' + "\n".join(macros) + "\n" + body +
            f"\nvoid {name}(uint32_t addr, uint32_t *p, uint32_t size)\n" + "{\n"
            "    sdk.CTLR = 0;\n    FLASH_Unlock_Fast();\n    FLASH_ErasePage_Fast(addr);\n"
            "    assert(FLASH_ROM_WRITE(addr, p, size) == FLASH_COMPLETE);\n}\n")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("cache", type=Path, help="source cache populated by compare_sources.py")
    parser.add_argument("--cc", default=os.environ.get("CC", "gcc"))
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="mp-flash-") as tmp:
        root = Path(tmp)
        prepare_model(root)
        code = []
        for name, folder, files in (("v003", "ch32v003", V003), ("v205", "ch32v205", V205),
                                    ("v20x", "ch32v20x", V20X), ("v30x", "ch32v307", V30X)):
            contents = sources(args.cache / folder, files)
            text = contents[next(iter(files))]
            source = root / (name + ".c")
            source.write_text(sdk_file(text, name), encoding="utf-8")
            code.append(source)
            if name == "v205":
                ids = re.findall(r"(CH32V\d{3}\w{3})-0x([\da-fA-F]{6})x0", contents[SRC + "ch32v205_dbgmcu.c"])
                if len(ids) != 4 or not any(part == "CH32V203CCT" for part, _ in ids):
                    raise ValueError("missing V205 silicon IDs")
                (root / "chip_ids.inc").write_text("".join(f"0x{n}00u,\n" for _, n in ids), encoding="ascii")
        exe = root / "pages.exe"
        subprocess.run([args.cc, "-std=c17", "-O2", "-Wall", "-Werror", "-Wno-unused-variable",
                        "-I", root, "-I", APP / "tests", "-I", WCH, "-DCONFIG_PROBE_WCH_SWIO=1",
                        "-DCONFIG_PROBE_TEST_LINK_USB=1", "-DCONFIG_PROBE_MANAGEMENT=1",
                        *code, APP / "tests/flash_sources.c", WCH / "rvdm.c", WCH / "wch.c",
                        WCH / "wch_flash.c", "-o", exe], check=True)
        subprocess.run([exe], check=True, timeout=20)
        check_arm(root, args)


if __name__ == "__main__":
    main()
