# SPDX-License-Identifier: Apache-2.0
"""One local OpenOCD connection through the WCH RV driver or Linux libusb."""
from contextlib import closing
import os
from pathlib import Path
import select
import shutil
import socket
import struct
import subprocess
import sys
import time

from wch_board import adapter_serial

HEADER = struct.Struct("<4sHBB")


def exact(reader, size, eof=False):
    data = bytearray()
    while len(data) < size:
        more = reader(size - len(data))
        if not more:
            if not data and eof:
                return None
            raise OSError("truncated CMSIS-DAP packet")
        data.extend(more)
    return data


def packet(reader, kind):
    header = exact(reader, HEADER.size, eof=kind == 1)
    if header is None:
        return None
    tag, length, direction, reserved = HEADER.unpack(header)
    if (tag, direction, reserved) != (b"DAP\0", kind, 0) or not 1 <= length <= 512:
        raise ValueError("invalid CMSIS-DAP header")
    return header + exact(reader, length)


def exchange(conn, worker):
    conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
    # A blocking Winsock recv can defer Python's Ctrl+C indefinitely while
    # GDB is idle. Leave idle sessions open, but check for signals regularly.
    conn.settimeout(10)
    while True:
        if not select.select([conn], [], [], 0.25)[0]:
            continue
        query = packet(conn.recv, 1)
        if query is None:
            return
        worker.stdin.write(query)
        worker.stdin.flush()
        conn.sendall(packet(worker.stdout.read, 2))


def find_worker(tools, platform):
    if platform not in ("win32", "linux"):
        raise ValueError("--wch-link with ch32 requires Windows or Linux")
    windows = platform == "win32"
    name = "linke-rv.exe" if windows else "linke-rv"
    candidates = [tools / "win32" / name if windows else tools / name]
    if len(tools.parents) > 2 and tools.parent.name == "multi_probe":
        candidates.append(tools.parents[2] / "build-probe-tools" / name)
    for path in candidates:
        if path.is_file() and (windows or os.access(path, os.X_OK)):
            return path
    if windows:
        raise ValueError("missing linke-rv.exe, see tools/linke_rv/build.sh or use the Windows kit")
    path = shutil.which(name)
    if path:
        return Path(path).resolve()
    raise ValueError("missing executable linke-rv, run bash tools/linke_rv/build.sh --linux tools/linke-rv "
                     "in the application source or install linke-rv on PATH")


def run(build_command, cwd):
    worker = find_worker(Path(__file__).resolve().parent, sys.platform)
    if os.name == "nt":
        adapter_serial()  # The WCH driver opens index zero. Linux checks in libusb.
        group = {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP}
    else:
        group = {"start_new_session": True}
    with closing(socket.socket()) as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen(1)
        listener.settimeout(0.25)
        cmd = build_command(listener.getsockname()[1])
        with subprocess.Popen(cmd, cwd=cwd) as ocd:
            try:
                deadline = time.monotonic() + 15
                while True:
                    if ocd.poll() is not None:
                        raise RuntimeError(f"OpenOCD exited before connecting ({ocd.returncode})")
                    if time.monotonic() > deadline:
                        raise TimeoutError("OpenOCD did not connect to the local WCH-LinkE bridge")
                    try:
                        conn, _ = listener.accept()
                        break
                    except socket.timeout:
                        continue
                listener.close()
                with conn, subprocess.Popen([str(worker), "--stdio"], stdin=subprocess.PIPE,
                                            stdout=subprocess.PIPE, **group) as helper:
                    try:
                        exchange(conn, helper)
                    finally:
                        # Closing the pipe also runs DAP_Disconnect after a host crash.
                        helper.stdin.close()
                        try:
                            rc = helper.wait(timeout=10)
                        except subprocess.TimeoutExpired:
                            helper.kill()
                            raise RuntimeError("WCH driver did not close, check the target state") from None
                if rc:
                    raise RuntimeError(f"WCH-LinkE bridge failed ({rc})")
                return ocd.wait(timeout=10)
            finally:
                if ocd.poll() is None:
                    ocd.terminate()
