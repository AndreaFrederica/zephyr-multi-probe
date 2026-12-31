#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Compare local protocol definitions to pinned host sources, without USB or a network.

The archive is the unpatched input to build_wch_openocd.sh. A checkout of the
same revision is also accepted. See docs/protocol.md for the optional inputs.
"""
import argparse
from hashlib import sha256
import json
from pathlib import Path
import re
import sys
import tarfile

APP = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(APP / "tools"))
import probe_usb
import wch_info

DRIVER = "src/jtag/drivers/wlinke.c"
DMI_TARGET = "src/target/wch_riscv-013.c"
NOR = "src/flash/nor/wchriscv.c"
RISCV013 = "src/target/riscv/riscv-013.c"
ARCHIVE_SHA256 = "96992f621653ecf7c39acb014b7355fa4ba57b789b276c26186bf22af317d558"
HATHACH = {
    DRIVER: "e3b97946b6610c8a3cedbb2829162865872770ce7bda719d853c0400282c8eee",
    NOR: "bcee13dceac37b972934efdea7d6920c64872b8076f987efc61f0ca67569c132",
    RISCV013: "5e4cb8d6343bf72d2fff1146dfb85aab2610e1e65f0e1cc83aae801696af51d2",
}
WCH_REV = "2b6802dde74a9560bdfb6eeecb6aff8a13cf8139"
WCH = {
    DRIVER: "7f1a59e7f761000e33c41b6785a0c91cbc5eb9fbe2b82412b31e90af711c24d5",
    NOR: "106f7e061eb4afb7e6930e9bcaf0124ffd871170dbd45cd4cbc31aec5d15e9f8",
    "src/flash/nor/wcharm.c": "1221317804ae09320ec0b307ca2f8e771b4c78cf7af37955a0091d61be0c0dcc",
    "src/target/wch_riscv.c": "b932557772103f91f001c674061d04e633450837ffe085d390a32ce755abff35",
    DMI_TARGET: "0157b925add67e80a3028d76ef73125ef319b592f4bea1e95afe4a5d2ce9e7db",
}
WLINK = {
    "src/lib.rs": "03cf00dac34acbd81c7f4d0eb7baafd2ff98451d72f85bf4f7f786ad1b375212",
    "src/commands/control.rs": "336bb61409a8cd2828cd70e3fa3da264ea663be8b57b853525a3aebe776c445f",
    "src/commands/mod.rs": "14580a5328e6ad680bf5f499dc206d36947bdef60316b7066af51ec146c4a602",
    "src/probe.rs": "55814afc400a8d6fd18f5b4b5e1363f927f1286ede5215131af6f00e1f00742b",
}
MRS_JS = "489e9616a2826ed8acfce28708fda1c06595f3d277deea52c9a22b39fc43ce2a"
MRS_LINUX_JS = "182ba09f172ab361f06a8a106093185e0edcb3e61be31a56d8b4429798d78785"
V30X = "81e357728b111209040736dc542f828d64d6ea69f903174ce10e070b18315fb6"
# Both tested SDKs use these ten flash descriptors. Their type strings can
# differ from the project template, even for the same family (e.g. V003).
SDK = {
    "F103": ("F10X", "2a6fd091a659a8de1028423812ef7ba19f98d5f4e5214a187f05cb48f0079f21"),
    "F203": ("F20X", "b86910b4f4c1f99e34c4623f4ca5892f83cacb26883c4f4a3a117c3ab091a3cd"),
    "V003": ("V003", "1b9ba5bc011ac23aae87f05f888afee3de4ba8b871f629b4fdcb5577fb04d469"),
    "V203": ("V20X", "4f029b832328569771a3168dd4011e27abf674f9e7f85086396297e732cf776c"),
    "V205": ("V205", "ded2a069d6c278dff62db19d2a26fbef3c22493a50f36c61dd3df04d32e7c174"),
    "V208": ("V20X", "da9cdd1ecfc166a970abf441544e5324c4cd91e33ad20ab10de563272d1d6dd8"),
    "V303": ("V30X", V30X), "V305": ("V30X", V30X), "V307": ("V30X", V30X),
    "V317": ("V317", "98a1e183158d82c392dad6fc5cfa5f235e8e2249660ee5a6a3b505ef3348e47f"),
}


def check(ok, message):
    if not ok:
        raise ValueError(message)


def pinned(name, raw, digest):
    data = raw.replace(b"\r\n", b"\n")
    check(sha256(data).hexdigest() == digest, f"unexpected upstream content in {name}")
    return data.decode("latin1")  # WCH C sources mix Chinese encodings and ASCII.


def sources(path, digests):
    if path.is_dir():
        return {k: pinned(k, (path / k).read_bytes(), h) for k, h in digests.items()}
    check(digests is WCH and sha256(path.read_bytes()).hexdigest() == ARCHIVE_SHA256,
          "unexpected source archive, see tools/build_wch_openocd.sh")
    with tarfile.open(path, "r:") as archive:
        return {k: pinned(k, archive.extractfile(k).read(), h) for k, h in digests.items()}


def local(name):
    return (APP / name).read_text(encoding="utf-8")


def defines(text):
    return {name: int(n, 0) for name, n in re.findall(r"^#define\s+(\w+)\s+(0x[\da-fA-F]+|\d+)", text, re.M)}


def function(text, name):
    start = re.search(r"^(?:int|void|unsigned char)\s+" + name + r"\(", text, re.M)
    check(start, f"missing upstream function {name}")
    return text[start.start():text.index("\n}", start.end())]


def start_frame(text, name, length):
    items = re.findall(r"txbuf\[(\d+)\]\s*=\s*(0x[\da-f]+|\d+);", function(text, name), re.I)
    check([int(i) for i, _ in items[:length]] == list(range(length)), f"missing fields in {name}")
    return bytes(int(n, 0) for _, n in items[:length])


def array_length(text, name):
    start = text.index("uint8_t " + name + "[")
    body = text[text.index("{", start):text.index("};", start)]
    return len(re.findall(r"0x[0-9A-Fa-f]+", body))


def compare_wch(data):
    driver = data[DRIVER]
    cmds = defines(local("src/wch/wch.c"))
    flash = defines(local("src/wch/wch_flash.c"))
    check(f"commit={WCH_REV}" in local("tools/build_wch_openocd.sh"), "build revision changed")
    check(start_frame(driver, "wlink_init", 4) == wch_info.REQUEST, "version request mismatch")
    for fn, key, length in [("wlink_chip", "CONTROL", 1), ("wlink_speed", "SPEED", 2),
                            ("DMI_OP", "DMI", 6), ("WriteNonFullPage", "FLASH_PATCH", 5),
                            ("wlink_ready_write", "PROGRAM", 1)]:
        check(start_frame(driver, fn, 3) == bytes([0x81, cmds["CMD_" + key], length]), f"{fn} mismatch")
    speed = function(driver, "wlink_speed")
    settings = re.findall(r"case\s+(\d+):\s+txbuf\[4\]\s*=\s*(\d+);", speed)
    hz = re.search(r"hz\[\]\s*=\s*\{([^}]+)}", local("src/wch/linkdap.c"))
    check(hz and len(settings) == 3, "missing clock speeds")
    table = [int(n.strip()) for n in hz[1].split(",")]
    check(all(table[int(code)] == int(khz) * 1000 for khz, code in settings), "clock speeds disagree")
    check("txbuf[4]=0xff" in speed and "0xff ? 1 :" in local("src/wch/linkdap.c"), "default speed missing")
    check(array_length(driver, "flash_op307") == flash["ROUTINE_SIZE"], "V30x routine length")
    check(array_length(driver, "flash_op317") == 448, "WCH V317 routine length")
    print("PASS WCH 2b6802d five source files, version, attach, DMI, write, breakpoint, speed 1/2/3/ff, 512/448")


def compare_hathach(older, newer):
    driver = newer[DRIVER]
    reset = defines(local("src/wch/wch.c"))["CMD_RESET"]
    for fn, code in (("wlink_quitreset", 1), ("wlink_chip_reset", 2), ("wlink_reset", 3)):
        for tree in (older, newer):
            check(start_frame(tree[DRIVER], fn, 4) == bytes([0x81, reset, 1, code]), f"{fn} mismatch")
    print("PASS both OpenOCD drivers, reset 01 run, 02 chip and 03 halt commands")
    check(array_length(driver, "flash_opv317") == 440, "hathach V317 routine length")
    print("PASS hathach 4c9931a V317 440 bytes, EP02 last packet 56 bytes")
    family = re.search(r"WCH_V205\s*=\s*(0x[0-9a-f]+)", local("src/wch/family.h"))
    check(family and int(family[1], 0) == 0xce, "firmware V205 family")
    init = function(driver, "wlink_init")
    case = "case " + family[1] + ":"
    check(case not in function(older[DRIVER], "wlink_init") and case in init, "V205 host revision")
    attach = init.split(case, 1)[1].split("break;", 1)[0]
    check("chipiaddr = 0x08000000;" in attach and "pagesize = 256;" in attach, "V205 geometry")
    routine = function(driver, "wlink_ready_write").split(case, 1)[-1].split("break;", 1)[0]
    check("wlink_ramcodewrite(flash_op643, sizeof(flash_op643))" in routine, "V205 routine")
    for tree in (older, newer):
        check(array_length(tree[DRIVER], "flash_op643") == 512, "unexpected flash_op643 size")
        # Both unmodified probes ignore the size for family 09.  Neither
        # generic default is a valid bank declaration for a V003.
        probe = re.sub(r"\s+", "", tree[NOR].split("static int ch32vx_probe(")[-1])
        check("delfault_max_flash_size=512;" in probe and "(riscvchip!=0x09)" in probe and
              "elseflash_size_in_kb=delfault_max_flash_size;" in probe, "V003 fallback changed")
    print("PASS V205 CE attach, base 0x08000000, 256-byte page and flash_op643, both V003 512 KiB fallbacks")


def compare_rust(path):
    data = sources(path, WLINK)
    rust = data["src/commands/mod.rs"] + "\n" + data["src/commands/control.rs"]
    wire = dict(re.findall(r"impl Command for (\w+)\s*\{[^}]*?COMMAND_ID: u8 = (0x[\da-f]+)", rust))
    cmds = defines(local("src/wch/wch.c"))
    mapping = {"SetWriteMemoryRegion": "SET_WRITE_REGION", "SetReadMemoryRegion": "SET_READ_REGION",
               "Program": "PROGRAM", "ConfigChip": "PROTECT", "GetChipInfo": "CHIP_INFO", "Reset": "RESET",
               "SetSpeed": "SPEED", "DmiOp": "DMI", "GetProbeInfo": "CONTROL", "AttachChip": "CONTROL"}
    for name, key in mapping.items():
        check(int(wire[name], 0) == cmds["CMD_" + key], f"{name} differs from CMD_{key}")
    families = dict(re.findall(r"WCH_(V\w+)\s*=\s*(0x[\da-fA-F]+)", local("src/wch/family.h")))
    for name in ("V003", "V20X", "V30X", "V317", "V205"):
        value = re.search(r"CH32" + name + r" = (0x[\da-fA-F]+)", data["src/lib.rs"])
        check(value and int(value[1], 0) == int(families[name], 0), f"family {name}")
    swio = local("src/wch/wch_flash.c").split("#ifdef CONFIG_PROBE_WCH_SWIO", 1)[1].split("#else", 1)[0]
    geometry = defines(swio)
    common = "RiscvChip::CH32V003 | RiscvChip::CH641"
    for key, match in (("SWIO_PAGE", common), ("SWIO_ACK_EVERY", common + " | RiscvChip::CH32V00X")):
        entry = re.search(re.escape(match) + r" => (\d+),", data["src/lib.rs"])
        check(entry and int(entry[1]) == geometry[key], f"V003 {key}")
    ids = dict(re.findall(r"pub const (\w+): u16 = (0x[\da-f]+)", data["src/probe.rs"]))
    for suffix, pair in [("", probe_usb.WCH_RV), ("_DAP", probe_usb.WCH_DAP)]:
        check(tuple(int(ids[k + suffix], 0) for k in ("VENDOR_ID", "PRODUCT_ID")) == pair, "USB identity")
    for minor in (12, 15, 16, 19, 22, 24):
        version = 2 * 16 + minor
        expected = f"V{version >> 4}.{version & 15}"
        response = wch_info.describe(bytes([0x82, 13, 4, 2, minor, 0x12, 0]))
        check(expected in response and f"2.{minor} " in response, "LinkE display and raw version")
    print("PASS wlink 329e606 ten command IDs, five families, V003 page and ACK, RV and DAP VID/PID, six LinkE version cases")


def compare_sdk(folder):
    import mrs_project

    ids = defines(local("src/wch/linkdap.c"))
    ids.update({k: int(v, 0) for k, v in re.findall(r"WCH_(V\w+)\s*=\s*(0x[\da-fA-F]+)",
                                                   local("src/wch/family.h"))})
    parts = set()
    for part, (family, digest) in SDK.items():
        name = "CH32" + part
        path = folder / ("ARM" if part[0] == "F" else "RISC-V") / name / "NoneOS"
        data = (path / (name + "-flash.json")).read_bytes()
        check(sha256(data).hexdigest() == digest, f"unexpected {name} SDK flash descriptor")
        desc = json.loads(data)
        check(desc["id"] == ids[family] and int(desc["flash_address"], 0) == 0x08000000,
              f"{name} SDK mismatch")
        templates = list(path.glob(name + "*.zip"))
        check(templates, f"missing {name} project templates")
        for archive in templates:
            mcu = mrs_project._sdk_part(archive)
            control = mrs_project._flash_control(archive, mcu)
            special = archive.stem == "CH32V203CCT"
            check(control["id"] == (0xce if special else ids[family]), f"Studio archive ID for {mcu}")
            check(all(control[field] is True for field in ("support_program", "support_verify", "support_resetRun")),
                  f"missing Download operations for {mcu}")
            check(mcu not in parts, f"duplicate {mcu}")
            parts.add(mcu)
            template = mrs_project._template(mcu, True).splitlines()
            mode = "0" if part == "V003" else "1"
            check(f"DebugInterfaceMode={mode}" in template, f"wrong wire setting for {mcu}")
    check("CH32V203CCT6" in parts and mrs_project._device_type("CH32V203CCT6") == "CH32V205",
          "missing V203CCT6 special case")
    print(f"PASS Studio SDK ten flash IDs and {len(parts)} templates, V003 single-wire and V203CCT6 V205")
    print(f"PASS Studio SDK {len(parts)} effective ZIP controls, program, verify, reset and address")


def compare_extension(path):
    src = path.read_bytes()
    digest = sha256(src).hexdigest()
    check(digest in (MRS_JS, MRS_LINUX_JS), "unrecognized Studio extension version")
    check(b".mrsMcuFlashOperationEx(" in src, "missing Studio download path")
    pairs = re.findall(rb'"(\w+)"===\w+\.flashConfig\.clkSpeed\?(\d+)', src)
    check((b"High", b"1") in pairs and (b"Middle", b"2") in pairs, "missing speed mapping")
    if digest == MRS_JS:
        check((b"Default", b"4") in pairs and b'case"4":t.clkSpeed="Default"' in src,
              "missing Windows default speed")
        label = "Windows 3.2"
        print("PASS Studio Windows 3.2 extension Default=4, mrsMcuFlashOperationEx call site")
    else:
        check((b"Default", b"4") not in pairs and b'default:case"1":t.clkSpeed="High"' in src,
              "missing Linux speed fallback")
        label = "Linux 3.0"
        print("PASS Studio Linux 3.0 extension falls back to High=1, mrsMcuFlashOperationEx call site")
    # Both Studio versions compare the name without the ZIP suffix to
    # special.mcu. The symbols differ in the two minified builds.
    scanner = re.compile(rb'const (\w+)=(\w+)\.substring\(0,\2\.length-4\);.{0,160}?'
                         rb'(\w+)\?\.special\?\.mcu===\1\)(\w+)\.flashControl=\3\.special\.corresponding;'
                         rb'else if\(\3\)\{let (\w+)=JSON.parse\(JSON.stringify\(\3\)\);'
                         rb'\5\.special=void 0,\4\.flashControl=\5\}')
    check(len(scanner.findall(src)) == 2 and b'case"206":r="CH32V205/3CCT6"' in src,
          "Studio special.mcu selection or chip family changed")
    print(f"PASS Studio {label} two SDK scanners select special.corresponding by ZIP stem, family 206")
    for code, wire in ((b"0", b"1-wire serial"), (b"1", b"2-wires serial")):
        check(b'case"' + wire + b'":r=r.concat("DebugInterfaceMode=' + code + b'")' in src and
              b'case"' + code + b'":t.debug_interface_mode="' + wire + b'"' in src,
              "Studio debug interface encoding")
    print(f"PASS Studio {label} extension 1-wire serial=0 and 2-wires serial=1, both directions")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("wch", type=Path, help="wch-openocd-src.tar or unmodified checkout")
    parser.add_argument("--mirror", type=Path, help="compare a second WCH tree directly to the first")
    parser.add_argument("--hathach", type=Path, help="hathach/openocd 4c9931a checkout")
    parser.add_argument("--wlink", type=Path, help="ch32-rs/wlink 329e606 checkout")
    parser.add_argument("--mrs-extension", type=Path, action="append", default=[],
                        help="Studio 3.2 Windows / 3.0 Linux mrs-team.mrs-vscode/out/extension.js")
    parser.add_argument("--mrs-sdk", type=Path, action="append", default=[],
                        help="complete WCH/SDK/default directory, repeatable")
    args = parser.parse_args()
    data = sources(args.wch, WCH)
    if args.mirror:
        check(sources(args.mirror, WCH) == data, "different source files")
        print("PASS WCH tar/tree 5 of 5 identical after CRLF normalization")
    compare_wch(data)
    if args.hathach:
        compare_hathach(data, sources(args.hathach, HATHACH))
    if args.wlink:
        compare_rust(args.wlink)
    for extension in args.mrs_extension:
        compare_extension(extension)
    for sdk in args.mrs_sdk:
        compare_sdk(sdk)


if __name__ == "__main__":
    try:
        main()
    except (OSError, KeyError, ValueError, tarfile.TarError) as error:
        sys.exit(f"source comparison failed: {error}")
