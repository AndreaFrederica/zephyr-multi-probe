#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Compile three unmodified two-wire drivers against in-memory GPIOs. No USB."""
import argparse
from hashlib import sha256
import os
from pathlib import Path
import subprocess
import tempfile


HERE = Path(__file__).resolve().parent
HYBRID = {
    "app/rvswd.c": "47705ac9983de1ff3a1147b61aa82827afdfe1a6893ddf455ec903167dce2d34",
    "app/rvswd.h": "47b3134b09426647c84d9875c9ab21506eb668ed178a7e3bd23a0705ce9c7cfd",
}
NICOLAI = {
    "src/rvswd.c": "3c9a8e694275f9f3ec8259bddf32e586b490da5430d577e25b99bfe549f0d3d1",
    "include/rvswd.h": "11f921db8f51f47e90697b262520d5915d419acdf79e4c62e4eea3546f44e253",
}

PINS = r"""
#pragma once
#include <stdbool.h>
#include <stdint.h>
void tick(bool high);
void drive(bool high);
void output(bool enable);
bool sample(void);
"""
PORT = r"""
#include "pins.h"
struct pins { int dio; };
struct probe_port { bool driving, error; struct pins *pins; };
#define port_half(p) ((void)(p))
#define port_check(p) ((p)->error)
#define port_clk(p, x) ((void)(p), tick(x))
#define port_dio(p, x) ((void)(p), drive(x))
#define port_get(p, pin) ((void)(p), (void)(pin), sample())
#define port_direction(p, en) output((p)->driving = (en))
"""
HY_PINS = r"""
#include "pins.h"
#define swd_io_delay(n) ((void)(n))
#define swd_io_clk_lo() tick(false)
#define swd_io_clk_hi() tick(true)
#define swd_io_dio_set(v) drive((v) & 1u)
#define swd_io_dio_output() output(true)
#define swd_io_dio_input() output(false)
#define swd_io_dio_get() sample()
"""
ESP_PINS = r"""
#include "pins.h"
typedef int gpio_num_t, esp_err_t;
typedef struct { uint64_t pin_bit_mask; int mode, pull_up_en, pull_down_en, intr_type; } gpio_config_t;
#define BIT64(n) (UINT64_C(1) << (n))
#define GPIO_MODE_INPUT_OUTPUT_OD 1
#define GPIO_MODE_OUTPUT 2
#define GPIO_INTR_DISABLE 0
#define ESP_OK 0
#define gpio_config(c) ((void)(c), ESP_OK)
#define gpio_set_level(pin, v) ((pin) == 0 ? drive(v) : tick(v))
#define gpio_get_level(pin) ((void)(pin), sample())
"""


def checked_copy(source, dest, pins):
    for name, expected in pins.items():
        raw = (source / name).read_bytes().replace(b"\r\n", b"\n")
        if sha256(raw).hexdigest() != expected:
            raise ValueError(f"unexpected upstream content in {name}")
        (dest / Path(name).name).write_bytes(raw)
        print("PASS source", name, "SHA256", expected, flush=True)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("hybridlink", type=Path, help="nlhans/hybridlink at 88f7e3a")
    p.add_argument("esp32", type=Path, help="Nicolai-Electronics/esp32-component-rvswd at 889892e")
    p.add_argument("--cc", default=os.environ.get("CC", "gcc"))
    args = p.parse_args()
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        for path, data in {
            "pins.h": PINS, "local/adapter.h": PORT, "hy/swd_io.h": HY_PINS,
            "hy/led.h": "#define led_transfer(ok) ((void)(ok))\n",
            "esp/driver/gpio.h": ESP_PINS, "esp/freertos/FreeRTOS.h": "",
            "esp/rom/ets_sys.h": "#define ets_delay_us(n) ((void)(n))\n",
        }.items():
            target = root / path
            target.parent.mkdir(exist_ok=True, parents=True)
            target.write_text(data, encoding="ascii")
        checked_copy(args.hybridlink, root / "hy", HYBRID)
        checked_copy(args.esp32, root / "esp", NICOLAI)
        for name in ("rvswd.c", "rvswd.h", "swd_io.h"):
            (root / "local" / name).write_bytes((HERE.parent / "src/wch" / name).read_bytes())
        # Let each driver's original headers resolve in its own directory.
        # Only rename symbols to link the ESP-IDF and HybridLink functions together.
        (root / "esp_names.h").write_text("".join(
            f"#define rvswd_{fn} esp_{fn}\n" for fn in ("init", "reset", "write", "read")
        ), encoding="ascii")
        (root / "esp.c").write_text('#include "esp_names.h"\n#include "esp/rvswd.c"\n', encoding="ascii")
        exe = root / ("compare.exe" if os.name == "nt" else "compare")
        subprocess.run([args.cc, "-std=c11", "-Wall", "-Wextra", "-O2", "-I", root,
                        root / "local/rvswd.c", root / "hy/rvswd.c", root / "esp.c",
                        HERE / "rvswd_sources.c", "-o", exe], check=True, timeout=60)
        subprocess.run([exe], check=True, timeout=30)


if __name__ == "__main__":
    main()
