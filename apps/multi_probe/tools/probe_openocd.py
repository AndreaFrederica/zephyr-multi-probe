#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Launch upstream OpenOCD or the WCH fork for a Multi-Probe or WCH-Link."""
import argparse
import copy
import os
from pathlib import Path
import re
import shutil
import struct
import subprocess
import sys

import probe_usb

BASE = Path(__file__).resolve().parents[1]
LOCAL = BASE / "openocd"
CH32 = "multi-probe-ch32"
CH32F = "multi-probe-ch32f"
LOCAL_TARGETS = {"ch32": CH32, "ch32f": CH32F}


def paths(program, scripts):
    # Works both next to tools/ in the kit and inside apps/multi_probe.
    candidates = [BASE / "dap-openocd"]
    if len(BASE.parents) >= 2:
        candidates.append(BASE.parents[1] / "build-probe-tools/dap-rebuilt")
    if not program and os.name == "nt":
        program = next((str(p / "openocd.exe") for p in candidates if (p / "openocd.exe").is_file()), None)
    program = shutil.which(program or "openocd")
    if not program:
        raise ValueError("upstream OpenOCD missing, use --openocd or the complete Windows kit")
    exe = Path(program).resolve()
    roots = [exe.parent, exe.parent / "scripts", exe.parent.parent / "share/openocd/scripts",
             exe.parent.parent / "scripts", Path("/usr/share/openocd/scripts")]
    if os.environ.get("OPENOCD_SCRIPTS"):
        roots.insert(0, Path(os.environ["OPENOCD_SCRIPTS"]))
    if scripts:
        roots = [scripts]
    root = next((p.resolve() for p in roots if (p / "target").is_dir() and
                 (p / "interface/cmsis-dap.cfg").is_file()), None)
    if not root:
        raise ValueError("use --scripts with the upstream directory containing target/ and interface/")
    if not (LOCAL / "interface/multi-probe.cfg").is_file() or not all(
            (LOCAL / f"target/{name}.cfg").is_file() for name in LOCAL_TARGETS.values()):
        raise ValueError(f"Multi-Probe adapter or target configuration missing in {LOCAL}")
    return exe, root


def targets(root):
    target = root / "target"
    return sorted(p.relative_to(target).with_suffix("").as_posix() for p in target.rglob("*.cfg")
                  if p.is_file() and p.resolve().is_relative_to(target.resolve()))


def choose(requested, available):
    name = requested.removeprefix("target/").removesuffix(".cfg")
    if name in LOCAL_TARGETS or name in LOCAL_TARGETS.values():
        return LOCAL_TARGETS.get(name, name)
    if name in available:
        return name
    matches = [t for t in available if t.split("/")[-1] == name]
    if len(matches) == 1:
        return matches[0]
    if matches:
        raise ValueError("ambiguous target, choose " + " or ".join(matches))
    raise ValueError(f"unknown target {requested!r}, use --list to see the installed scripts")


def make_command(exe, root, name, args):
    bridge = name == CH32
    transport = args.transport or ("jtag" if bridge else "swd")
    if bridge and (transport != "jtag" or args.dap_only):
        raise ValueError("ch32 uses a JTAG DTM over RVSWD and requires a bridge-enabled image")
    if name == CH32F and transport != "swd":
        raise ValueError("ch32f uses SWD, select --transport swd")
    if args.serial and (args.tcp_port or not re.fullmatch(r"[a-zA-Z0-9_.-]{1,62}", args.serial)):
        raise ValueError("--serial expects a USB serial number, without spaces or Tcl punctuation")
    if not 1 <= args.speed <= 10000 or not 1 <= args.gdb_port <= 65535:
        raise ValueError("speed must be 1..10000 kHz and GDB port 1..65535")
    if args.tcp_port is not None and not 1 <= args.tcp_port <= 65535:
        raise ValueError("TCP port must be 1..65535")
    cmd = [str(exe), "-s", str(LOCAL), "-s", str(root)]

    def tcl(s):
        cmd.extend(("-c", s))

    if args.check:
        # Configuration only, with the automatic and scripted init paths disabled.
        tcl("noinit")
        tcl('proc init {} {error "init is unavailable in --check"}')
        tcl("gdb port disabled")
    elif args.inspect:
        tcl("gdb port disabled")
    else:
        tcl(f"gdb port {args.gdb_port}")
    tcl("bindto 127.0.0.1")
    tcl("tcl port disabled")
    tcl("telnet port disabled")
    if args.tcp_port:
        tcl(f"set MP_TCP_PORT {args.tcp_port}")
    if args.serial:
        tcl(f"set MP_SERIAL {args.serial}")
    if args.dap_only:
        tcl("set MP_DAP_ONLY 1")
    if getattr(args, "stock_linke", False) and not bridge:
        tcl("set MP_LINKDAP 1")
    cmd.extend(("-f", str(LOCAL / "interface/multi-probe.cfg")))
    tcl("transport select " + transport)
    target_dir = LOCAL if name in LOCAL_TARGETS.values() else root
    cmd.extend(("-f", str(target_dir / "target" / (name + ".cfg"))))
    # Keep config checks and live startup in sync for targets with a deferred
    # declaration hook (e.g. NXP). Do not redeclare any existing CPUs.
    tcl('if {![llength [target names]] && [llength [info procs init_targets]]} {init_targets}')
    tcl(f"adapter speed {min(500, args.speed) if bridge else args.speed}")
    if args.check:
        tcl('if {![llength [target names]]} {error "no CPU targets declared by script"}')
        tcl('echo "MP_CONFIG [transport select] [join [target names] ,]"')
        # After the result, unexamined RISC-V targets in this upstream version
        # log a spurious DTM -1 diagnostic from their destructor on shutdown.
        tcl("debug_level -1")
        tcl("shutdown")
    elif name == CH32F and args.inspect:
        tcl("init")
        tcl("halt")
        tcl("set mp_failed [catch {mp_chipid; set regs [get_reg -force {pc}]} mp_reason]")
        tcl("mp_release")
        tcl("if {$mp_failed} {error $mp_reason}")
        tcl('echo "CH32F $regs"')
        tcl("echo {PASS CH32F inspect and resume}")
        tcl("shutdown")
    elif bridge:
        tcl("init")
        if args.inspect:
            tcl("set mp_failed [catch {set chip [mp_chipid]; halt; "
                "set regs [get_reg -force {pc}]; "
                "set sigaddr [expr {($chip >> 20) == 3 ? 0x1ffff7c4 : 0x1ffff704}]; "
                "set esig [lindex [read_memory $sigaddr 32 1] 0]; "
                "if {$esig != $chip} {error {DMI and memory IDs differ}}} mp_reason]")
            tcl("resume")
            tcl("if {$mp_failed} {error $mp_reason}")
            tcl('echo [format "CH32 memory ID 0x%08x, %s" $esig $regs]')
            tcl("echo {PASS CH32 inspect and resume}")
            tcl("shutdown")
        else:
            tcl("mp_chipid")
            tcl("mp_release")
    elif args.inspect:
        script = LOCAL / "inspect.cfg"
        if not script.is_file():
            raise ValueError(f"missing CPU inspection script {script}")
        cmd.extend(("-f", str(script)))
        tcl("init")
        tcl("mp_inspect_cpus")
        tcl("shutdown")
    return cmd, transport


def inspect_cpus(cmd):
    """An early shutdown or a script that only declares targets is not a probe result."""
    result = subprocess.run(cmd, cwd=LOCAL, text=True, errors="replace", stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, timeout=90)
    print(result.stdout, end="")
    records = [s for s in result.stdout.splitlines() if s.startswith(("MP_CPU ", "MP_INSPECT_DONE "))]
    cpus = re.findall(r"^MP_CPU (\S+) \S+ (?:running|halted|debug-running)$", result.stdout, re.M)
    if (result.returncode or not cpus or len(records) != len(cpus) + 1
            or records[-1] != f"MP_INSPECT_DONE {len(cpus)}" or len(set(cpus)) != len(cpus)
            or "Error:" in result.stdout or "MP_FAILED " in result.stdout):
        raise RuntimeError(f"OpenOCD CPU inspection failed ({result.returncode})")
    print(f"PASS OpenOCD inspected {len(cpus)} CPU target(s)")
    return 0


def check_config(cmd, transport, bank=None, flash_base=0x08000000):
    result = subprocess.run(cmd, cwd=LOCAL, text=True, errors="replace", stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, timeout=20)
    match = re.search(r"^MP_CONFIG (\S+) (.+)$", result.stdout, re.M)
    if result.returncode or not match or match[1] != transport or "Error:" in result.stdout:
        raise RuntimeError(f"OpenOCD config failed ({result.returncode})\n{result.stdout}")
    if bank and f"({bank}) at 0x{flash_base:08x}" not in result.stdout:
        raise RuntimeError(f"missing {bank} Flash bank at 0x{flash_base:08x}\n{result.stdout}")
    return match[2]


def select_transport(exe, root, name, args):
    """Test the installed script without probing pins. Only one live startup follows."""
    preview = copy.copy(args)
    preview.check, preview.inspect = True, False
    errors = []
    for wire in ("swd", "jtag"):
        preview.transport = wire
        try:
            return wire, check_config(*make_command(exe, root, name, preview))
        except RuntimeError as error:
            errors.append(f"{wire}: {error}")
    raise RuntimeError("\n".join(errors))


def check_adapter(args):
    """Do not let OpenOCD choose the first of several Windows adapters."""
    if os.name != "nt" or args.tcp_port:
        return
    ids = ((probe_usb.WCH_DAP,) if args.stock_linke else
           (probe_usb.LEAN,) if args.dap_only else probe_usb.MANAGED)
    found = [sn for ident, sn in probe_usb.adapters() if ident in ids and
             (not args.serial or args.serial.casefold() == sn.casefold())]
    if len(found) != 1:
        hint = ("select LinkDAP WinUSB for SWD/JTAG, or --target ch32 in RV mode" if args.stock_linke
                else "use --list-probes and specify --serial if several probes match")
        raise ValueError(f"expected one matching USB probe, found {len(found)}, {hint}")
    if args.serial and (ids == probe_usb.MANAGED or args.stock_linke):
        args.serial = probe_usb.managed_serials().get(found[0].casefold(), args.serial)


def wch_selection(args):
    """Select one transport explicitly. The WCH RV driver always uses index zero."""
    if args.target not in LOCAL_TARGETS or args.scripts or args.tcp_port is not None:
        raise ValueError("--backend wch requires USB, --target ch32 or ch32f and local configurations")
    if not 1 <= args.gdb_port <= 65535:
        raise ValueError("GDB port must be 1..65535")
    if args.target == "ch32f":
        if args.wch_winusb or args.transport not in (None, "swd"):
            raise ValueError("ch32f requires SWD on LinkDAP, Multi-Probe or a DAP-only image")
        if args.speed is not None and not 1 <= args.speed <= 10000:
            raise ValueError("speed must be 1..10000 kHz")
        if args.stock_linke:
            return "wch-x86", (probe_usb.WCH_DAP,)
        return "wch-multi", (probe_usb.LEAN,) if args.dap_only else probe_usb.MANAGED
    if args.dap_only or args.transport is not None:
        raise ValueError("WCH ch32 uses SDI, omit --transport and --dap-only")
    if args.speed not in (None, 400, 4000, 6000):
        raise ValueError("WCH SDI supports 400, 4000 or 6000 kHz")
    if args.stock_linke or args.wch_winusb:
        return ("wch-winusb" if args.wch_winusb else "wch-x86"), (probe_usb.WCH_RV,)
    return "wch-multi", probe_usb.MANAGED


def mrs_components(root):
    """Known MRS Windows, Linux and standalone WCH component layouts."""
    return [root / d for d in (".", "MRSResources/components/WCH", "components/WCH",
                               "resources/app/resources/linux/components/WCH",
                               "MRS-linux-x64/resources/app/resources/linux/components/WCH")]


def mrs_openocd(root, windows):
    """Locate a single WCH OpenOCD under an explicitly selected MRS installation."""
    executable = "openocd.exe" if windows else "openocd"
    root = root.expanduser().resolve()
    if root.is_file():
        if root.name.lower() != executable:
            raise ValueError(f"expected an MRS directory or {executable}")
        candidates = [root]
    else:
        # Match the installed component and the vendor's standalone archives.
        # Do not recursively search PATH, user projects or other installations.
        candidates = [root / d / executable for d in (".", "bin", "OpenOCD/bin", "toolchain/OpenOCD/bin")]
        candidates.extend(p / "OpenOCD/OpenOCD/bin" / executable for p in mrs_components(root))
    found = {p.resolve() for p in candidates if p.is_file() and
             (p.parent / "wch-riscv.cfg").is_file() and (windows or os.access(p, os.X_OK))}
    if not found:
        raise ValueError(f"no MRS {executable} next to wch-riscv.cfg in {root}. "
                         "Select the extracted OpenOCD bin folder")
    if len(found) > 1:
        raise ValueError("multiple MRS OpenOCD builds found, specify the desired bin folder")
    return found.pop()


def wch_elf_base(path, target, *, require_origin=False):
    """Select the RV boot alias or physical Flash window from ELF32 LMAs only."""
    header = struct.Struct("<16sHHIIIIIHHHHHH")
    segment = struct.Struct("<8I")
    expected = {"ch32": 243, "ch32f": 40}[target]  # EM_RISCV, EM_ARM
    with path.open("rb") as f:
        size = os.fstat(f.fileno()).st_size
        raw = f.read(header.size)
        if len(raw) != header.size or not raw.startswith(b"\x7fELF\x01\x01\x01"):
            raise ValueError("expected a little-endian ELF32 executable")
        _, kind, machine, version, _, offset, _, _, hsize, stride, count, *_ = header.unpack(raw)
        if kind != 2 or version != 1 or machine != expected:
            raise ValueError(f"expected an executable ELF for {target}")
        if (hsize != header.size or offset < hsize or stride != segment.size or not 0 < count < 0xffff
                or offset + stride * count > size):
            raise ValueError("invalid ELF program header table")
        f.seek(offset)
        bases = set()
        first = 0xffffffff
        code = False
        for _ in range(count):
            raw = f.read(stride)
            if len(raw) != stride:
                raise ValueError("truncated ELF program header")
            typ, pos, _, lma, length, memsz, flags, _ = segment.unpack(raw)
            if typ != 1 or not length:  # PT_LOAD with file contents, including RAM initializers
                continue
            if length > memsz or pos + length > size:
                raise ValueError("invalid ELF load segment")
            # This selects a mapping, never the writable size of the actual chip.
            for base in (0, 0x08000000):
                if base <= lma and lma + length <= base + 0x100000:
                    bases.add(base)
                    first = min(first, lma)
                    code |= bool(flags & 1)  # PF_X
                    break
            else:
                raise ValueError(f"unsupported ELF load address 0x{lma:08x}, expected CH32 Flash")
    if not code or len(bases) != 1:
        raise ValueError("expected executable code in one CH32 Flash mapping")
    base = bases.pop()
    if not base and target != "ch32":
        raise ValueError("ch32f requires Flash at 0x08000000")
    if require_origin and first != base:
        # WCH OpenOCD can mass erase even for an offset image. Some ARM
        # versions also start their programming algorithm at the bank base.
        raise ValueError(f"MRS download requires a complete image starting at 0x{base:08x}")
    return base


def wch_command(exe, ids, args, flash_base=0x08000000):
    arm = args.target == "ch32f"
    rv_cfg = "wch-riscv-zephyr.cfg" if flash_base else "wch-riscv-alias.cfg"
    cfg = LOCAL / ("wch-arm.cfg" if arm else rv_cfg)
    wire = "swd" if arm else "sdi"
    cmd = [str(exe)]

    def tcl(statement):
        cmd.extend(("-c", statement))

    if args.check:
        tcl("noinit")
        tcl('proc init {} {error "init is unavailable in --check"}')
    cmd.extend(("-f", str(cfg)))
    if arm:
        tcl("cmsis_dap_vid_pid " + " ".join(f"0x{vid:04x} 0x{pid:04x}" for vid, pid in ids))
        tcl("cmsis_dap_usb interface 0")
    if args.speed is not None:
        tcl(f"adapter speed {args.speed}")
    tcl("gdb_port disabled" if args.check or args.inspect else f"gdb_port {args.gdb_port}")
    if args.check:
        tcl("flash banks")
        tcl('echo "MP_CONFIG [transport select] [join [target names] ,]"')
        tcl("shutdown")
    elif args.inspect:
        tcl("init")
        tcl("halt")
        read_id = "set chip [lindex [read_memory 0x1ffff704 32 1] 0]"
        if arm:
            read_id = ("set chip [lindex [read_memory 0x1ffff884 32 1] 0]; "
                       "if {$chip != 0x20004102 && $chip != 0x2000410f} {" + read_id + "}")
        else:
            # WCH registers riscv dmi_read in wch_riscv.c. It prints a hex
            # word. Keep older servers on their original ESIG address when
            # the command is unavailable. V003 stores its ID at a different offset.
            read_id = ("set sigaddr 0x1ffff704; "
                       "if {![catch {set raw [string trim [capture {riscv dmi_read 0x7f}]]; "
                       "set family [expr {$raw >> 20}]}] && $family == 3} {set sigaddr 0x1ffff7c4}; "
                       "set chip [lindex [read_memory $sigaddr 32 1] 0]; "
                       "if {$sigaddr == 0x1ffff7c4 && $chip != $raw} {error {V003 ID mismatch}}")
        tcl("set mp_failed [catch {" + read_id + "; "
            "if {$chip == 0 || $chip == 0xffffffff} {error {invalid target ID}}; "
            "set regs [get_reg -force {pc}]} mp_reason]")
        tcl("resume")
        tcl("if {$mp_failed} {error $mp_reason}")
        tcl('echo [format "WCH memory ID 0x%08x, %s" $chip $regs]')
        tcl("echo {PASS WCH inspect and resume}")
        tcl("shutdown")
    return cmd, wire


def run_wch(args):
    import wch_board

    if args.list is not None:
        for name in LOCAL_TARGETS:
            if args.list.casefold() in name:
                print(name)
        return 0
    flavor, ids = wch_selection(args)
    elf = getattr(args, "elf", None)
    flash_base = wch_elf_base(elf, args.target) if elf else 0x08000000
    if elf:
        print(f"ELF selects Flash bank 0x{flash_base:08x}. No automatic download.", flush=True)
    exe = (shutil.which(args.openocd) if args.openocd else
           wch_board.DEFAULT.parent.parent / flavor / "openocd.exe")
    if not exe or not Path(exe).is_file():
        raise ValueError(f"missing {flavor}, supply a matching WCH OpenOCD with --openocd")
    exe = Path(exe).resolve()
    label = "MRS" if getattr(args, "mrs", None) is not None else flavor
    # The original MRS ARM backend issues a private EP2 query even on other
    # VID/PIDs. Its RV backend can open the first factory Link instead of
    # the selected Multi-Probe. Only our build explicitly targets 2fe3.
    if (flavor == "wch-multi" and args.openocd and
            b"Multi-Probe 2fe3:0206/0207 WinUSB" not in exe.read_bytes()):
        raise ValueError("use the wch-multi build for a 2fe3 probe. Original WCH OpenOCD requires "
                         "--wch-link and the wch-native (RV) or linkdap (ARM) USB identity")
    cmd, wire = wch_command(exe, ids, args, flash_base)
    if args.check:
        bank = "wch_arm" if wire == "swd" else "wch_riscv"
        cpu = check_config(cmd, wire, bank=bank, flash_base=flash_base)
        print(f"PASS config only WCH {args.target} {label} {wire} {cpu} {bank} at 0x{flash_base:08x}")
        return 0
    devices = [sn for ident, sn in probe_usb.adapters() if ident in ids]
    if len(devices) != 1 or (args.serial and devices[0].casefold() != args.serial.casefold()):
        expected = " or ".join(f"{v:04x}:{p:04x}" for v, p in ids)
        raise ValueError(f"need exactly one {expected} with the requested identity, found {len(devices)}. "
                         "The WCH backend cannot select between multiple probes")
    if not args.inspect:
        print(f"WCH {label} {wire}, GDB 127.0.0.1:{args.gdb_port}. GDB load can erase Flash.", flush=True)
    env = os.environ.copy()
    if os.name == "nt" and flavor == "wch-x86" and wire == "sdi":
        env["PATH"] = str(Path(os.environ["SystemRoot"]) / "SysWOW64") + os.pathsep + env["PATH"]
    return subprocess.call(cmd, cwd=LOCAL, env=env)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--list", nargs="?", const="", metavar="FILTER", help="list installed target scripts")
    action.add_argument("--list-probes", action="store_true", help="list matching USB devices without attaching")
    action.add_argument("--target", help="ch32 (RV), ch32f (ARM), st/stm32f4x, nordic/nrf52, or another installed target")
    parser.add_argument("--transport", choices=("swd", "jtag"), help="default: try config with SWD then JTAG before connecting")
    parser.add_argument("--serial", help="USB probe serial number")
    parser.add_argument("--speed", type=int, help="clock ceiling in kHz (default 500, WCH SDI 400)")
    parser.add_argument("--backend", choices=("upstream", "wch"),
                        help="default upstream. wch enables the CH32 Flash bank for GDB load, no automatic download")
    parser.add_argument("--gdb-port", type=int, default=3333, help="local GDB port, default 3333")
    link = parser.add_mutually_exclusive_group()
    link.add_argument("--tcp-port", type=int, help="localhost CMSIS-DAP TCP port instead of USB")
    link.add_argument("--dap-only", action="store_true", help="use the lean 2fe3:0204 USB profile")
    link.add_argument("--wch-link", "--stock-linke", dest="stock_linke", action="store_true",
                      help="WCH USB IDs (stock or Multi-Probe): RV for ch32 on Windows/Linux, LinkDAP for SWD/JTAG")
    link.add_argument("--wch-winusb", action="store_true",
                      help="--backend wch with the standalone -wch RV image on WinUSB")
    binary = parser.add_mutually_exclusive_group()
    binary.add_argument("--openocd", help="path to OpenOCD for the selected backend and USB identity")
    binary.add_argument("--mrs", type=Path, metavar="DIR",
                        help="use MounRiver Studio's OpenOCD for ch32/ch32f, implies --backend wch --wch-link")
    parser.add_argument("--elf", type=Path, metavar="FILE",
                        help="select the WCH Flash bank from an ELF (RV zero alias or 0x08000000), no download")
    parser.add_argument("--scripts", type=Path, help="OpenOCD scripts directory containing target/")
    operation = parser.add_mutually_exclusive_group()
    operation.add_argument("--check", action="store_true", help="parse configuration only and exit before init")
    operation.add_argument("--inspect", action="store_true",
                           help="init, poll CPU states and exit. ch32/ch32f halt, read PC and ID, then resume")
    args = parser.parse_args()
    if (args.inspect or args.check) and args.target is None:
        parser.error("--inspect and --check require --target")
    if args.mrs is not None:
        if (args.backend == "upstream" or args.target not in LOCAL_TARGETS or args.dap_only
                or args.tcp_port is not None or args.wch_winusb or args.scripts is not None):
            parser.error("--mrs needs --target ch32 or ch32f and a WCH RV or LinkDAP USB identity")
        args.openocd = str(mrs_openocd(args.mrs, os.name == "nt"))
        args.backend, args.stock_linke = "wch", True
        print(f"MounRiver OpenOCD {args.openocd}", flush=True)
    if args.elf is not None and (args.backend != "wch" or args.target not in LOCAL_TARGETS):
        parser.error("--elf requires --mrs or --backend wch with --target ch32 or ch32f")
    if args.list_probes:
        found = list(probe_usb.adapters(with_hid=True))
        for ident, sn in found:
            print(f"{ident[0]:04x}:{ident[1]:04x}  {probe_usb.LABELS[ident]}  serial={sn or '?'}")
        print(f"{len(found)} matching USB probe(s)")
        return 0
    if args.backend == "wch":
        return run_wch(args)
    if args.wch_winusb:
        parser.error("--wch-winusb requires --backend wch")
    if args.speed is None:
        args.speed = 500
    exe, root = paths(args.openocd, args.scripts)
    available = targets(root)
    if args.list is not None:
        for name in [*LOCAL_TARGETS, *available]:
            if args.list.casefold() in name.casefold():
                print(name)
        return 0
    name = choose(args.target, available)
    stock_rv = args.stock_linke and name == CH32
    if stock_rv:
        args.tcp_port = 4441  # placeholder for the config-only path
        args.speed = 400
    parsed = None
    if not args.transport and name not in LOCAL_TARGETS.values():
        args.transport, parsed = select_transport(exe, root, name, args)
    if not args.check:
        check_adapter(args)
    cmd, transport = make_command(exe, root, name, args)
    if args.check:
        print(f"PASS config only {name} {transport} {parsed or check_config(cmd, transport)}")
        return 0
    if args.inspect and name not in LOCAL_TARGETS.values():
        print(f"Multi-Probe {name}, {transport}, initialize and poll CPU states", flush=True)
        return inspect_cpus(cmd)
    action = "inspect and resume" if args.inspect else f"GDB 127.0.0.1:{args.gdb_port}"
    print(f"Multi-Probe {name}, {transport}, {action}", flush=True)
    if stock_rv:
        import linke_bridge

        def build(port):
            args.tcp_port = port
            return make_command(exe, root, name, args)[0]

        return linke_bridge.run(build, LOCAL)
    return subprocess.call(cmd, cwd=LOCAL)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (ValueError, OSError, RuntimeError, subprocess.SubprocessError) as error:
        sys.exit(str(error))
    except KeyboardInterrupt:
        sys.exit(130)
