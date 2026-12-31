#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
# Build the Windows WCH OpenOCD with i686 MinGW from Linux/WSL. The system
# WCHLinkDll.dll is loaded at runtime. Do not redistribute a driver DLL here.
# wch-winusb uses the fork's libusb path with a WinUSB probe interface.
# dap builds upstream CMSIS-DAP USB + TCP instead.
# Ubuntu dependencies: build-essential autoconf automake libtool pkg-config
#                     gcc-mingw-w64-i686 git curl bzip2 python3
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd)
commit=2b6802dde74a9560bdfb6eeecb6aff8a13cf8139
flavor=${2:-wch}
case $flavor in
    wch|wch-winusb|wch-multi|dap) ;;
    *) echo "Usage: $0 <output-dir> [wch|wch-winusb|wch-multi|dap]" >&2; exit 2;;
esac
out=$(realpath -m "${1:-build-probe-tools/wch-x86}")
cache=$(realpath -m "${WCH_SOURCE_CACHE:-$HOME/.cache/multi-probe-downloads}")
repo=${WCH_OPENOCD_SRC:-$cache/wch-openocd}
work=$(mktemp -d "${TMPDIR:-/tmp}/multi-probe-wch.XXXXXXXX")
trap 'echo "Build tree: $work"' EXIT
jobs=${JOBS:-6}
host=i686-w64-mingw32
for tool in git curl python3 aclocal autoheader autoconf automake libtoolize pkg-config make "$host-gcc" "$host-strip"; do
    command -v "$tool" >/dev/null || { echo "Missing $tool" >&2; exit 1; }
done
mkdir -p "$cache" "$work/src" "$work/dist" "$out/target"
fetch() {
    local url=$1 name=$2 digest=$3
    if ! echo "$digest  $cache/$name" | sha256sum --check --status 2>/dev/null; then
        curl -fLSs --retry 3 --connect-timeout 12 "$url" -o "$work/$name"
        echo "$digest  $work/$name" | sha256sum --check
        cp "$work/$name" "$cache/$name"
    fi
}
fetch https://github.com/libusb/libusb/releases/download/v1.0.27/libusb-1.0.27.tar.bz2 \
      libusb-1.0.27.tar.bz2 ffaa41d741a8a3bee244ac8e54a72ea05bf2879663c098c82fc5757853441575
if [[ $flavor != dap ]]; then
    fetch https://codeload.github.com/msteveb/jimtcl/tar.gz/refs/tags/0.80 \
          jim-release.tgz 9e79a960de925552eeb4df51121f0ea017e34409568117b1ac461f4c3071289e
    # Only use the pinned tree. Never bootstrap in or alter a user's checkout.
    if [[ -f $cache/wch-openocd-src.tar ]]; then
        tree=$cache/wch-openocd-src.tar
        echo "96992f621653ecf7c39acb014b7355fa4ba57b789b276c26186bf22af317d558  $tree" | sha256sum --check
        [[ $(git get-tar-commit-id < "$tree") == "$commit" ]]
        tar -xf "$tree" -C "$work/src"
    else
        if [[ ! -d $repo ]]; then
            git clone --no-checkout https://github.com/cjacker/wch-openocd.git "$repo"
        fi
        git -C "$repo" archive "$commit" | tar -xf - -C "$work/src"
    fi
    options=(--enable-wlinke --disable-ch347 --disable-linuxgpiod)
else
    # OpenOCD 0.11 WCH does not implement CMSIS-DAP TCP. Keep separate builds.
    fetch_tree() {
        local url=$1 rev=$2 archive=$3 dest=$4
        mkdir -p "$dest"
        if [[ ! -s $archive ]]; then
            curl -fLSs --retry 3 --connect-timeout 12 "$url/$rev" -o "$work/download.tgz"
            gzip -dc "$work/download.tgz" > "$work/download.tar"
            [[ $(git get-tar-commit-id < "$work/download.tar") == "$rev" ]]
            tar -xf "$work/download.tar" -C "$dest" --strip-components=1
        elif [[ $archive == *.gz ]]; then
            gzip -dc "$archive" > "$work/offline.tar"
            [[ $(git get-tar-commit-id < "$work/offline.tar") == "$rev" ]]
            tar -xf "$work/offline.tar" -C "$dest" --strip-components=1
        else
            [[ $(git get-tar-commit-id < "$archive") == "$rev" ]]
            tar -xf "$archive" -C "$dest"
        fi
    }
    fetch_tree https://codeload.github.com/openocd-org/openocd/tar.gz \
      3afb6b9124348ddcf9937990b5468fbe36e496a6 "$cache/openocd.tar.gz" "$work/src"
    fetch_tree https://codeload.github.com/msteveb/jimtcl/tar.gz \
      825be07871b84ec5a7f098b2fe7990db612a6f98 "$cache/jimtcl.tar" "$work/src/jimtcl"
    options=(--enable-internal-jimtcl --enable-remote-bitbang --enable-cmsis-dap-tcp --enable-cmsis-dap-v2)
fi
cd "$work"
export PKG_CONFIG_LIBDIR="$work/dist/lib/pkgconfig"
unset PKG_CONFIG_PATH
tar -xf "$cache/libusb-1.0.27.tar.bz2"
( cd libusb-1.0.27
  ./configure --host="$host" --prefix="$work/dist" --disable-shared --enable-static
  make -j"$jobs"
  make install )
cd src
if [[ $flavor != dap ]]; then
    # The fork includes Jim Tcl but its .gitignore omitted these templates.
    tar -xzf "$cache/jim-release.tgz" -C jimtcl --strip-components=1 \
        jimtcl-0.80/{configure,Makefile.in,tests/Makefile.in,examples.api/Makefile.in,jimtcl.pc.in,build-jim-ext.in}
fi
python3 - "$flavor" "$here/wch-write.patch" <<'PY'
from datetime import datetime, timezone
import os
from pathlib import Path
import subprocess
import sys
for path in Path('.').rglob('*'):
    if path.is_file() and not path.is_symlink():
        data = path.read_bytes()
        if b'\0' not in data and b'\r\n' in data:
            path.write_bytes(data.replace(b'\r\n', b'\n'))
path = Path('src/jtag/drivers/wlinke.c')
if sys.argv[1] == 'dap':
    raise SystemExit(0)
# The upstream DAP build already understands SOURCE_DATE_EPOCH. Give
# the older WCH fork the same UTC version stamp on reproducible builds.
if 'SOURCE_DATE_EPOCH' in os.environ:
    stamp = datetime.fromtimestamp(int(os.environ['SOURCE_DATE_EPOCH']), timezone.utc)
    makefile = Path('src/Makefile.am')
    rule = makefile.read_bytes()
    assert rule.count(b'`date +%F-%R`') == 1
    makefile.write_bytes(rule.replace(b'`date +%F-%R`', stamp.strftime('%Y-%m-%d-%H:%M').encode()))
# Reject failed transfers before resetting the target. Use the same patch
# for the DLL, WinUSB and Multi-Probe transports and the host-side tests.
subprocess.run(['git', 'apply', '--whitespace=error', sys.argv[2]], check=True)
code = path.read_bytes().replace(b'#include "hidapi.h"', b'')
if sys.argv[1] in ('wch-winusb', 'wch-multi'):
    # Use the fork's non-DLL transport in this file only. Preserve the
    # composite configuration and claim only interface 0, never the VCP.
    assert code.count(b'#ifdef _WIN32') == 5
    code = code.replace(b'#include <sys/ioctl.h>', b'')
    code = code.replace(b'#ifdef _WIN32', b'#if 0 /* use libusb */')
    start = code.index(b'struct jtag_libusb_device_handle *wfd')
    end = code.index(b'#endif', start)
    code = code[:start] + b'''static struct libusb_device_handle *wfd;
static int pWriteData(int dev, int ep, unsigned char *buf, unsigned long *length)
{
    int sent = 0;
    (void)dev;
    if (!wfd || *length > 64 || jtag_libusb_bulk_write(wfd, ep, (char *)buf,
            *length, 5000, &sent) != ERROR_OK || sent != (int)*length) {
        LOG_ERROR("WCH WinUSB EP%d write failed", ep);
        return 0;
    }
    return 1;
}
static int pReadData(int dev, int ep, unsigned char *buf, unsigned long *length)
{
    int got = 0;
    unsigned char packet[64];
    (void)dev;
    if (!wfd || jtag_libusb_bulk_read(wfd, ep | 0x80, (char *)packet, sizeof(packet),
            5000, &got) != ERROR_OK || got <= 0 || (unsigned long)got > *length) {
        LOG_ERROR("WCH WinUSB EP%d read failed", ep);
        return 0;
    }
    memcpy(buf, packet, got);
    *length = got;
    return 1;
}
''' + code[end:]
    code = code.replace(b'jtag_libusb_set_configuration(wfd, 0);',
                        b'LOG_INFO("WCH WinUSB transport, interface 0");')
    code = code.replace(b'jtag_libusb_close(wfd);',
                        b'if (wfd) { libusb_release_interface(wfd, 0); jtag_libusb_close(wfd); wfd = NULL; }')
    if sys.argv[1] == 'wch-multi':
        # Bind only our composite device. Never fall back to an attached
        # factory adapter. HS bulk reads reserve a complete 512-byte packet
        # but the WCH records (including data packets) are still <=64 bytes.
        for old, new in [(b'wlink_vids[] = {0x1a86, 0}', b'wlink_vids[] = {0x2fe3, 0x2fe3, 0}'),
                         (b'wlink_pids[] = {0x8010, 0}', b'wlink_pids[] = {0x0206, 0x0207, 0}'),
                         (b'unsigned char packet[64];', b'unsigned char packet[512];'),
                         (b'got <= 0 || (unsigned long)got', b'got <= 0 || got > 64 || (unsigned long)got'),
                         (b'WCH WinUSB transport, interface 0', b'Multi-Probe 2fe3:0206/0207 WinUSB, interface 0')]:
            assert code.count(old) == 1, old
            code = code.replace(old, new)
    path.write_bytes(code)
    raise SystemExit(0)
load = b'hModule = LoadLibrary("WCHLinkDll.dll");'
assert code.count(load) == 1
code = code.replace(load, load + b'''
        if (!hModule) {
            LOG_ERROR("Cannot load matching WCHLinkDll.dll (Win32 status %lu)", GetLastError());
            return ERROR_FAIL;
        }''')
path.write_bytes(code)
PY
chmod +x jimtcl/configure jimtcl/autosetup/{autosetup,autosetup-find-tclsh,autosetup-test-tclsh}
aclocal
libtoolize --automake --copy
autoconf
autoheader
automake --gnu --add-missing --copy
# The MinGW executable uses the relative path from bin to share/openocd.
# Only the libusb staging install needs the temporary directory as prefix.
./configure --host="$host" --prefix=/usr/local "${options[@]}" \
    --disable-werror --disable-internal-libjaylink --disable-jlink \
    --disable-shared --enable-static CFLAGS='-O2 -g -fcommon' LDFLAGS='-static -static-libgcc -Wl,--no-insert-timestamp'
# Old Jim autosetup can keep the native compiler and unresolved make flags.
sed -i -e 's/@AS_CFLAGS@/-I./g' -e 's/@AS_CPPFLAGS@//g' \
    -e 's/^AS_CFLAGS +=.*$/AS_CFLAGS += -I./' \
    -e "s/^CC = .*$/CC = $host-gcc/;s/^RANLIB = .*$/RANLIB = $host-ranlib/;s/^AR = .*$/AR = $host-ar/" \
    jimtcl/Makefile
make -j"$jobs"
"$host-strip" -o "$out/openocd.exe" src/openocd.exe
if LC_ALL=C grep -aFq -- "$work/" "$out/openocd.exe"; then
    echo 'Temporary build prefix found in the Windows executable' >&2
    exit 1
fi
if [[ $flavor != dap ]]; then
    cp tcl/target/wch-riscv.cfg "$out/target/"
else
    cp -R tcl/. "$out/"
fi
cp COPYING "$out/COPYING.OpenOCD"
cp -R LICENSES "$out/"
cp jimtcl/LICENSE "$out/LICENSE.jimtcl"
cp "$work/libusb-1.0.27/COPYING" "$out/COPYING.libusb"
"$host-objdump" -p "$out/openocd.exe" | grep 'DLL Name'
sha256sum "$out/openocd.exe"
