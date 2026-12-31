#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Exercise the pinned WCH OpenOCD write functions against Multi-Probe in memory.

Use the verified input to build_wch_openocd.sh or a matching source tree.
No USB library, driver, physical adapter or running OpenOCD server is involved.
"""
import argparse
from hashlib import sha256
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

from check_protocol_sources import DMI_TARGET, DRIVER, HATHACH, NOR, RISCV013, WCH as WCH_DIGESTS, sources

APP = Path(__file__).resolve().parents[1]
WCH = APP / "src/wch"


def driver_parts(text, routines, names):
    # Compile the actual array and host functions. Keep unused families as
    # declaration-only stand-ins. The mock never runs an uploaded routine.
    parts = []
    for routine in routines:
        start = text.index("uint8_t " + routine + "[")
        parts.append(text[start:text.index("};", start) + 2])
    for name in names:
        match = re.search(r"^(?:static )?(?:int|void|unsigned char) " + name + r"\([^;]*?\).*?^}",
                          text, re.MULTILINE | re.DOTALL)
        if match is None:
            raise ValueError(f"missing host function {name}")
        parts.append(match[0])
    declarations = set(re.findall(r"wlink_ramcodewrite\((flash_op\w+),", "\n".join(parts)))
    for name in sorted(declarations - set(routines)):
        parts.insert(0, f"static uint8_t {name}[1];")
    return "\n".join(parts)


def flash_parts(flash, names):
    for name in names:
        # riscv-013.c also has forward declarations. Match only a body.
        match = re.search(r"^static (?:int|bool) " + name + r"\([^;{]*?\)\s*\{.*?^}",
                          flash, re.MULTILINE | re.DOTALL)
        if match is None:
            raise ValueError(f"missing host function {name}")
        yield match[0]


def hathach_driver(tree, root):
    data = sources(tree, HATHACH)
    cache = flash_parts(data[RISCV013], ("riscv013_write_progbuf", "riscv013_invalidate_cached_progbuf"))
    (root / "progbuf.inc").write_text("\n".join(cache), encoding="latin1")
    driver = driver_parts(data[DRIVER], ("flash_op003", "flash_opv317", "flash_op643"),
                          ("wlink_ramcodewrite", "wlink_ready_write", "wlink_endprogram", "wlink_fastprogram",
                           "wlink_write"))
    nor = flash_parts(data[NOR], ("ch32vx_is_wlink_protect_family", "ch32vx_get_flash_size"))
    return "\n".join([driver, *nor])


def extract_host(path, root):
    tree = sources(path, WCH_DIGESTS)
    driver, nor = DRIVER, NOR
    riscv = tree["src/target/wch_riscv.c"]
    for name in (driver, nor, DMI_TARGET):
        file = root / name
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_bytes(tree[name].encode("latin1"))
    subprocess.run(["git", "-c", "core.autocrlf=false", "apply", "--whitespace=error", str(APP / "tools/wch-write.patch")],
                   cwd=root, check=True)
    dm = (root / DMI_TARGET).read_bytes().decode("latin1")
    text = (root / driver).read_bytes().decode("latin1")
    names = ("wlink_ramcodewrite", "DMI_OP", "wlink_exchange", "wlink_attach", "wlink_clock",
             "wlink_chip", "wlink_clean", "wlink_output", "wlink_sdi", "wlink_chip_reset", "wlnik_protect_check",
             "wlink_flash_command", "wlink_ready_write", "wlink_endprogram", "wlink_fastprogram",
             "wlink_erase", "wlink_speed", "wlink_write", "WriteNonFullPage")
    active = re.sub(r"//[^\n]*|/\*.*?\*/", "", text, flags=re.S)
    if re.search(r"p(?:Read|Write)Data\(\s*0\s*,", active):
        raise ValueError("endpoint access bypasses wlink_set_index")
    init = active[active.index("int wlink_init(void)"):active.index("void wlink_disabledebug(void)")]
    if not (init.index("wlink_output(") < init.index("wlink_attach(") < init.index("wlink_sdi(")):
        raise ValueError("standalone I/O must precede attach, SDI requires an attached target")
    parts = [driver_parts(text, ("flash_op003", "flash_op307", "flash_op317", "flash_op643"), names)]
    # Do not emulate the family-specific address fixups. Run the real
    # target -> debug module -> USB driver code for Flash breakpoints.
    parts.append(driver_parts(dm, (), ("write_flash_data",)))
    parts.append(driver_parts(riscv, (), ("wch_riscv_write_by_any_size",)))
    flash = (root / nor).read_bytes().decode("latin1")
    parts.extend(flash_parts(flash, ("ch32vx_fixed_size", "ch32vx_check_protection", "ch32vx_erase",
                                     "ch32vx_write")))
    return "\n".join(parts)


def prepare_model(root):
    # Reuse native_sim target logic and the real firmware debug module.
    model = (APP / "tests/rv_target.c").read_text(encoding="utf-8")
    model = model[model.index("static uint32_t dm["):model.index("static uint64_t response(")]
    (root / "zephyr").mkdir()
    (root / "zephyr/kernel.h").write_text(
        "#define IS_ENABLED(k) 1\n#define k_uptime_get_32() 0U\n#define k_msleep(ms) ((void)(ms))\n",
        encoding="ascii")
    (root / "model.inc").write_text(model, encoding="utf-8")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path, help="verified wch-openocd-src.tar or WCH 2b6802d source tree")
    parser.add_argument("images", type=Path, nargs="+", help="one or more linke*.bin images")
    parser.add_argument("--cc", default=os.environ.get("CC", "gcc"))
    parser.add_argument("--hathach", type=Path, help="also compile the NOR, writer and progbuf code from hathach/openocd")
    parser.add_argument("--stock-image", type=Path, action="append", default=[],
                        help="also test a known full local LinkE release against the same in-memory chip")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="mp-wch-") as tmp:
        root = Path(tmp)
        host = extract_host(args.archive, root)
        if args.hathach:
            # The two drivers have colliding globals. Run their writers in
            # the same fixture under distinct symbols, without editing a tree.
            extra = hathach_driver(args.hathach, root)
            # The upstream wlink_write allocates one block without freeing
            # it. Give the test ownership of that allocation between calls.
            host += "\n#define HAVE_HATHACH 1\nstatic void *alt_allocation;\n"
            host += "#define malloc(n) (assert(!alt_allocation), alt_allocation = malloc(n))\n"
            host += re.sub(r"\b(wlink_|flash_op|ch32vx_)", r"alt_\1", extra) + "\n#undef malloc\n"
        prepare_model(root)
        (root / "host.inc").write_text(host, encoding="latin1")
        exe = root / "wch-test.exe"
        common = [args.cc, "-std=c17", "-O2", "-I", str(root), "-I", str(WCH),
                  str(APP / "tests/wch_openocd.c"), str(WCH / "rvdm.c"),
                  str(WCH / "wch.c"), str(WCH / "wch_flash.c")]
        single = root / "wch-v003.exe"
        subprocess.run([*common, "-DCONFIG_PROBE_WCH_SWIO=1", "-DCONFIG_PROBE_TEST_LINK_USB=1",
                        "-o", str(single)], check=True)
        subprocess.run([str(single)], timeout=30, check=True)
        subprocess.run([*common, "-DCONFIG_PROBE_TEST_LINK_USB=1", "-o", str(exe)], check=True)
        for path in args.images:
            data = path.read_bytes()
            if not 512 <= len(data) <= 131072 or b"[multi_probe wch_linke/ch32v305 flash]" not in data:
                raise ValueError(f"expected a LinkE BIN for {path}")
            subprocess.run([str(exe), str(path)], timeout=30, check=True)
            print(f"PASS {path.name} WCH OpenOCD write, SHA256 {sha256(data).hexdigest()}", flush=True)
        if args.stock_image:
            sys.path.insert(0, str(APP / "tools"))
            import linke_restore
            for path in args.stock_image:
                stock = linke_restore.read_image(path)
                data = stock.data + b"\xff" * (-len(stock.data) % 1024)
                dest = root / "stock-padded.bin"
                dest.write_bytes(data)
                subprocess.run([str(exe), str(dest)], timeout=30, check=True)
                print(f"PASS external test model, LinkE 2.{stock.minor}, {len(data)} bytes with padding, "
                      f"original SHA256 {stock.digest.hex()}", flush=True)


if __name__ == "__main__":
    main()
