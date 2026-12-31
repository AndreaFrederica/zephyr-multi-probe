#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
# Default: cross-compile for the x86 WCH driver. --linux: native libusb.
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd)
src="$here/../../src"
common=(-std=c17 -Os -Wall -Wextra -Wno-sign-compare -Werror -I"$src" -include "$here/platform.h"
        "$here/linke_rv.c" "$src/dap.c" "$src/rv_dtm.c")
if [[ ${1:-} == --linux ]]; then
    shift
    pkg-config --exists --print-errors libusb-1.0
    read -ra usb_flags <<<"$(pkg-config --cflags --libs libusb-1.0)"
    "${CC:-cc}" "${common[@]}" "$here/usb_linux.c" "${usb_flags[@]}" -o "${1:-linke-rv}"
else
    i686-w64-mingw32-gcc "${common[@]}" -static-libgcc -Wl,--no-insert-timestamp -s -o "${1:-linke-rv.exe}"
fi
