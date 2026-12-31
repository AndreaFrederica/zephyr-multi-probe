#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Compare the SWIO encoder with WCH's F103 reference for CH32V003 targets.

Uses an existing, unmodified openwch/ch32v003 checkout. No network or USB.
Only the two word encoders and interface initialization are compiled, with
in-memory timing sinks. This is not a measurement of the physical waveform.
"""
import argparse
import hashlib
import os
from pathlib import Path
import re
import subprocess
import tempfile

REVISION = "4e1b7437ada5d3ae8831a6f4b811a6320e4e23c7"
SINGLE = ("CH32V003_1Line_Base_on_CH32F103/CH32V003_1Line_SDIO_Program_Base_on_CH32F103/"
          "CH32V003_1Line/CH32V003_1Line/CH32V003_1Line/components/")
HAL = "EVT/EXAM/SRC/Peripheral/src/"
FILES = {
    SINGLE + "singleline.c": "3a193aa2608bf6d7c3b424b6eee84fbf42d712d49de5a19353cfc100f24556f7",
    SINGLE + "singleline.h": "a38d7ce5bb83cca521c80b06d10cc27f138977c88b1cd16dbac5674bc3820933",
    HAL + "ch32v00x_flash.c": "ace32d4c1230a289cf99df42dc628ed42f945b90249fe70c4edefadaa8880640",
    HAL + "ch32v00x_dbgmcu.c": "f11ed3f51c4ec4b6455f1388bed713cea083b67bb46c19ac2caf25eed2f345d5",
}


def checked(root, rel, digest):
    path = root / rel
    if rel.startswith(SINGLE) and (root / "one-line" / path.name).is_file():
        path = root / "one-line" / path.name  # Short path for Windows.
    if path.is_file():
        raw = path.read_bytes()
    else:
        raw = subprocess.check_output(["git", "-C", root, "show", REVISION + ":" + rel], timeout=45)
    raw = raw.replace(b"\r\n", b"\n")
    if hashlib.sha256(raw).hexdigest() != digest:
        raise ValueError(f"unexpected SHA256 for {rel}")
    print(f"PASS source {path.name} SHA256 {digest}", flush=True)
    return raw.decode("latin-1")


def function(source, name):
    found = re.search(r"^uint8_t\s+" + name + r"\s*\([^;]+?\)\s*\{.*?^\}", source, re.M | re.S)
    if not found:
        raise ValueError(f"missing function {name}")
    return found.group()


CAPTURE = r"""
#include <assert.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
static uint8_t sent[41], expected[41];
static unsigned n, reference, stop, init;
static uint32_t stimulus, remaining;
static uint8_t DataBitSend(uint8_t *bytes, uint16_t size) {
    assert(size == 9 || size == 41);
    reference = size;
    for (unsigned i = 0; i < size; ++i) {
        assert(bytes[2*i] == tD0_L || bytes[2*i] == tD1_L);
        expected[i] = bytes[2*i] == tD1_L;
        assert(bytes[2*i+1] == (expected[i] ? tD1_H : tD0_H));
    }
    if (init) {
        uint32_t header = 0, data = 0;
        for (unsigned i = 0; i < 9; ++i) header = header * 2 + expected[i];
        for (unsigned i = 9; i < size; ++i) data = data * 2 + expected[i];
        assert(init <= 3 && (size == 9) == (init == 3));
        unsigned addr = init == 1 ? SWIO_SHADOW : init == 2 ? SWIO_CONFIG : SWIO_CAPABILITY;
        assert(header == (256u | (addr << 1) | (init != 3)));
        assert(init == 3 || data == SWIO_OUTPUT);
        init++;
    }
    return 0;
}
static uint32_t DataBitRecv(uint8_t lo, uint8_t hi, uint8_t rd) {
    assert(reference == 9 && lo == tD1_L && hi == tD1_H && rd == tRD_H);
    return stimulus;
}
static void ResetDeviceSWD(void) { init = 1; }
static uint8_t StopBit(void) { ++stop; return 0; }
#define debug_log(...) ((void)0)
"""

ENCODER = r"""
#include <assert.h>
#include <stdint.h>
#include <stdbool.h>
static bool swio_send(bool one, unsigned gap);
static int swio_receive(unsigned gap);
#include "swio_frame.h"
"""

MAIN = r"""
static bool swio_send(bool one, unsigned gap) {
    assert(gap == 52 && n < sizeof(sent));
    sent[n++] = one;
    return true;
}
static int swio_receive(unsigned gap) {
    assert(n == 9 && remaining && gap == 52);
    return (stimulus >> --remaining) & 1U;
}
int main(void) {
    stimulus = SWIO_V003_CAP;
    assert(SingleLineDebugIint() == 0 && init == 4 && stop == 3);
    stimulus ^= 1;
    assert(SingleLineDebugIint() != 0 && init == 4 && stop == 6);
    init = 0;
    uint32_t num = 0, rnd = 0x63b9261;
    for (unsigned a = 0; a < 128; a++) {
        for (unsigned j = 0; j < 36; j++) {
            rnd = rnd * 1664525u + 1013904223u;
            stimulus = j == 0 ? 0 : j == 1 ? UINT32_MAX : j == 2 ? 0xaaaaaaaa :
                       j == 3 ? 0x55555555 : rnd;
            uint32_t data = stimulus, ref;
            n = stop = remaining = 0;
            assert(!DWordTransm(a << 1, stimulus));
            assert(swio_word(a, true, &data, 52) && data == stimulus);
            assert(stop == 1 && n == 41 && reference == n && !memcmp(sent, expected, n));
            n = stop = 0;
            remaining = 32;
            data = ~stimulus;
            assert(!DWordRecv(a << 1, &ref));
            assert(swio_word(a, false, &data, 52) && ref == stimulus && data == ref);
            assert(stop == 1 && n == 9 && reference == n && !memcmp(sent, expected, n) && !remaining);
            num += 2;
        }
    }
    n = 0;
    assert(!swio_word(128, false, &rnd, 52) && !n);
    assert(!swio_word(255, true, &rnd, 52) && !n);
    printf("PASS WCH F103 DWordTransm/DWordRecv vs SWIO, %u frames, 128 DMI addresses, CPBR and init order\n", num);
    return 0;
}
"""


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("ch32v003", type=Path)
    p.add_argument("--cc", default=os.environ.get("CC", "gcc"))
    args = p.parse_args()
    source, header, flash, debug = [checked(args.ch32v003, f, h) for f, h in FILES.items()]
    # WCH's 64-byte fast page load uses sixteen explicit BUFLOAD pulses.
    seq = ("CR_BUF_RST", "size = 16", "CR_BUF_LOAD", "StartAddr += 4", "FLASH->ADDR = adr",
           "CR_STRT_Set", "adr += 64")
    flash = flash[flash.index("FLASH_ROM_WRITE("):]
    for token in seq:
        flash = flash[flash.index(token) + len(token):]
    if "0x1FFFF7C4" not in debug or any(f"0x003{i}05x0" not in debug for i in range(4)):
        raise ValueError("unexpected V003 ESIG layout")
    print("PASS official V003 FLASH_ROM_WRITE sequence, 64-byte page, four ESIG IDs", flush=True)
    timing = source[source.index("#define S2D1_L"):source.index("uint8_t DatBuf[42][2];") + len("uint8_t DatBuf[42][2];")]
    regs = "\n".join(re.findall(r"^#define\s+ONLINE_.+$", header, re.M))
    upstream = "\n".join(function(source, name) for name in ("DWordTransm", "DWordRecv", "SingleLineDebugIint"))
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder)
        unit = root / "words.c"
        exe = root / ("words.exe" if os.name == "nt" else "words")
        unit.write_text("\n".join((ENCODER, timing, regs, CAPTURE, upstream, MAIN)), encoding="utf-8")
        include = Path(__file__).resolve().parents[1] / "src/wch"
        subprocess.run([args.cc, "-std=c11", "-O2", "-I", include, unit, "-o", exe], check=True, timeout=60)
        subprocess.run([exe], check=True, timeout=30)


if __name__ == "__main__":
    main()
