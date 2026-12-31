#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Create a new MounRiver Studio 3 folder for CH32 debugging. Defaults to symbols only."""
import argparse
import copy
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys

import mrs_project
import probe_openocd as ocd


def path_text(path, *, resolve=True):
    """Avoid variable expansion in editor tasks and quotes in GDB/MI paths."""
    value = (path.resolve() if resolve else path.absolute()).as_posix()
    if any(c in value for c in ('"', '\\', '\0', '\n', '\r', '${')):
        raise ValueError(f"unsupported path for MRS and GDB/MI {value!r}")
    return value


def find_gdb(root, target, windows):
    # The Linux 3.0 release includes GCC15 but its GDB needs a separate
    # Python 3.8 installation. GCC12's GDB ships with its runtime libraries.
    root = root.expanduser().resolve()
    rv = [("RISC-V Embedded GCC15", "riscv32-wch-elf-gdb"),
          ("RISC-V Embedded GCC12", "riscv-wch-elf-gdb")]
    if not windows:
        rv.reverse()
    rv.append(("RISC-V Embedded GCC", "riscv-none-embed-gdb"))
    for folder, name in rv if target == "ch32" else [("arm-none-eabi-gcc", "arm-none-eabi-gdb")]:
        filename = name + (".exe" if windows else "")
        matches = {p.resolve() for base in ocd.mrs_components(root)
                   for p in (base / "Toolchain" / folder / "bin" / filename,
                             base / "bin" / filename, base / filename)
                   if p.is_file() and (windows or os.access(p, os.X_OK))}
        if len(matches) == 1:
            return matches.pop()
        if matches:
            raise ValueError("multiple MRS debuggers match this target, specify --gdb")
    raise ValueError(f"no {target} GDB in {root}, select the MRS installation or supply --gdb")


def kit_record(elf, mcu=None):
    # Never infer the board just from an ELF filename. Keep these checks
    # independent of --zephyr-base, which only changes source lookup.
    if elf.parent.name != "symbols":
        return None
    file = elf.parent / "manifest.json"
    if not file.is_file():
        return None
    record = json.loads(file.read_text(encoding="utf-8")).get("images", {}).get(elf.stem)
    if not record:
        return None
    if record["elf_sha256"] != hashlib.sha256(elf.read_bytes()).hexdigest():
        raise ValueError("kit symbol file differs from the manifest, check the selected ELF")
    if mcu:
        board = record["board"].split("/", 1)[0]
        expected = {"ch32v303vct6_evt": "CH32V303VCT", "wch_linke": "CH32V305FBP",
                    "ch32v307v_evt_r1": "CH32V307VCT"}.get(board)
        if not expected or not mcu.startswith(expected):
            raise ValueError(f"kit board {board} does not match --mcu {mcu}")
    return record


def kit_sources(elf, record):
    root = elf.parent.parent / "source/zephyr"
    if record and (root / "apps/multi_probe/src/main.c").is_file():
        return root
    return None


def launch_config(target, elf, gdb, port, *, svd=None, zephyr=None, source_maps=()):
    if not 1 <= port <= 65535:
        raise ValueError("GDB port must be 1..65535")
    rv = target == "ch32"
    options = ["-nx", "-iex", "set auto-load off", "-iex", "set remotetimeout 120"]
    if rv:
        options += ["-iex", "set architecture riscv:rv32"]
    # Preserve the build machine's prefix, even if its OS differs from ours.
    # First matching rule wins, so explicit mappings precede the kit fallback.
    prefixes = set()
    for original, local in source_maps:
        original = original.replace("\\", "/")
        if (not re.match(r"^(?:[A-Za-z]:)?/", original) or original in prefixes or
                any(x in original for x in ('"', '\0', '\n', '\r', '${')) or not Path(local).is_dir()):
            raise ValueError("--source-map requires a unique absolute build prefix and a local directory")
        prefixes.add(original)
        options += ["-iex", f'set substitute-path "{original}" "{path_text(Path(local))}"']
    if zephyr:
        if not zephyr.is_dir():
            raise ValueError("--zephyr-base must name the local Zephyr source directory")
        if "/zephyr" not in prefixes:
            options += ["-iex", f'set substitute-path /zephyr "{path_text(zephyr)}"']
    if svd and not svd.is_file():
        raise ValueError("--svd must name an existing file")
    # The vendor extension accepts only 'launch'. Use a remote server and
    # explicitly omit the executable, RAM loading and all reset/run commands.
    return {
        "type": "mrs-debugger", "request": "launch", "name": f"Multi-Probe {target} (symbols only)",
        "cwd": path_text(elf.parent), "architecture": "RISC-V" if rv else "ARM",
        "svdpath": path_text(svd) if svd else "", "isDualCoreDebug": False,
        "openOCDCfg": {
            "useLocalOpenOCD": False, "host": "127.0.0.1", "port": port,
            "executable": "", "configOptions": [], "gdbport": port, "telnetport": 0, "tclport": 0,
            "skipDownloadBeforeDebug": True, "enablePageEraser": False, "enableNoZeroWaitingAreaFlash": False,
        },
        "gdbCfg": {"executable": path_text(gdb), "options": options, "commands": []},
        "startup": {
            "initCommands": {"initReset": False, "initResetType": "", "additionalCommands": [],
                             "armSemihosting": False},
            "loadedFiles": {"symbolFile": path_text(elf), "symbolFileOffset": 0,
                            "executableFile": "", "executableFileOffset": 0},
            "runCommands": {"runReset": False, "runResetType": "", "continue": False,
                            "setBreakAt": "", "setProgramCounterAt": 0, "additionalCommands": []},
            "debugInRAM": False,
        },
        "output": {"showDebugGDBTrace": True, "saveDebugOutputToFile": False,
                   "showDebugOutputTimestamps": False},
    }


def check_gdb(config):
    debugger = config["gdbCfg"]
    elf = config["startup"]["loadedFiles"]["symbolFile"]
    cmd = [debugger["executable"], "-q", "-batch", *debugger["options"], "--symbols", elf,
           "-ex", "show architecture", "-ex", "info files"]
    proc = subprocess.run(cmd, cwd=config["cwd"], env=dict(os.environ, LC_ALL="C"), timeout=30,
                          text=True, errors="replace", stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    arch = "riscv" if config["architecture"] == "RISC-V" else "arm"
    if (proc.returncode or "Symbols from " not in proc.stdout or
            not re.search(rf"(?im)^The target architecture .*\b{arch}\b", proc.stdout)):
        raise RuntimeError(f"GDB could not load the {arch} symbols. Check --gdb and its libraries.\n{proc.stdout}")
    print(f"PASS offline GDB {arch} symbols, no target connection")


def download_config(config):
    """An explicitly requested second launch for the vendor's GDB load path."""
    download = copy.deepcopy(config)
    download["name"] = config["name"].removesuffix(" (symbols only)") + " (ERASE FLASH and download ELF)"
    download["openOCDCfg"]["skipDownloadBeforeDebug"] = False
    startup = download["startup"]
    files = startup["loadedFiles"]
    files["executableFile"] = files["symbolFile"]
    # Start the debugger at the reset vector after loading. Leave it halted
    # for inspection, with no hard-coded PC or assumed main() symbol.
    startup["runCommands"].update(runReset=True, runResetType="halt")
    return download


def write_folder(folder, configs, task, image=None, load_elf=None):
    # Keep existing workspaces untouched. No preLaunchTask and no compound
    # launch, so opening this folder never starts OpenOCD automatically.
    files = {"launch.json": {"version": "0.2.0", "configurations": configs}}
    if task:
        files["tasks.json"] = task
    folder.mkdir(parents=True, exist_ok=False)
    # Studio 3 reads its folder configuration from .mrs, even though its
    # debug API and launch format are based on VS Code.
    out = folder / ".mrs"
    out.mkdir()
    if image is not None:
        mrs_project.pin_download(folder, configs[1], image, load_elf)
    if configs[0]["architecture"] == "RISC-V":
        (folder / "BREAKPOINTS.txt").write_text(mrs_project.BREAKPOINT_WARNING + "\n", encoding="utf-8")
    for name, data in files.items():
        with (out / name).open("x", encoding="utf-8", newline="\n") as f:
            json.dump(data, f, indent=2, ensure_ascii=False)
            f.write("\n")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--target", choices=("ch32", "ch32f"))
    parser.add_argument("--mcu", type=str.upper,
                        help="downstream part, e.g. CH32V303VCT6. Generate Studio projects (use on Windows 3.2)")
    parser.add_argument("--elf", type=Path, help="CH32 ELF, match the running image for symbols only")
    parser.add_argument("--mrs", type=Path, help="Studio 3 root or WCH component folder, adds a manual OpenOCD task")
    parser.add_argument("--gdb", type=Path, help="override GDB, also works with an independently started server")
    parser.add_argument("--svd", type=Path, help="optional device register description")
    parser.add_argument("--zephyr-base", type=Path, help="map /zephyr to this source tree, automatic for kit ELF")
    parser.add_argument("--source-map", nargs=2, action="append", default=[], metavar=("FROM", "TO"),
                        help="map a DWARF source prefix to a local directory, repeatable")
    parser.add_argument("--gdb-port", type=int, default=3333)
    parser.add_argument("--add-download", action="store_true",
                        help="add an ERASE FLASH launch. With --mcu also enable the Studio Download button")
    op = parser.add_mutually_exclusive_group(required=True)
    op.add_argument("--output", type=Path, help="create a new folder with .mrs/launch.json")
    op.add_argument("--check", action="store_true", help="check paths and tools only, do not create a folder")
    op.add_argument("--list-mcus", action="store_true", help="list matching part numbers from the local Studio SDK")
    args = parser.parse_args()
    if args.list_mcus:
        if (not args.mrs or args.add_download or args.elf or args.mcu or args.gdb or args.svd
                or args.source_map or args.zephyr_base or args.gdb_port != 3333):
            parser.error("--list-mcus requires --mrs and accepts an optional --target filter")
        return mrs_project.list_mcus(ocd.mrs_components(args.mrs.expanduser().resolve()), args.target)
    if not args.target or not args.elf:
        parser.error("--target and --elf are required for --check or --output")
    if not args.mrs and not args.gdb:
        parser.error("use --mrs or --gdb")
    if args.add_download and not args.mrs:
        parser.error("--add-download needs --mrs to check the WCH Flash bank")
    if args.mrs:
        args.mrs = args.mrs.expanduser()
    if args.output:
        path_text(args.output)
        if args.output.exists():
            raise ValueError("--output must be a new folder, existing workspaces are not modified")
    elf = args.elf.resolve(strict=True)
    snapshot = elf.read_bytes() if args.add_download else None
    base = ocd.wch_elf_base(elf, args.target, require_origin=args.add_download)
    gdb = args.gdb or find_gdb(args.mrs, args.target, os.name == "nt")
    version = mrs_project.component(args.mcu, args.target, gdb) if args.mcu is not None else None
    record = kit_record(elf, args.mcu)
    installed_svd = mrs_project.device_files(gdb, args.mcu, download=args.add_download) if version else None
    svd = args.svd or installed_svd
    config = launch_config(args.target, elf, gdb, args.gdb_port, svd=svd,
                           zephyr=args.zephyr_base or kit_sources(elf, record), source_maps=args.source_map)
    check_gdb(config)
    configs = [config]
    image = load_elf = None
    if args.add_download:
        configs.append(download_config(config))
        if version or args.target == "ch32":
            image = mrs_project.download_image(gdb, snapshot, args.mcu)
            checksum = hashlib.sha256(image[1]).hexdigest()
            if record and checksum != record["bin_sha256"]:
                raise ValueError("Studio Download image differs from the kit BIN manifest")
            print(f"Studio Download image {len(image[1])} bytes at 0x08000000, SHA256 {checksum}")
            if args.target == "ch32":
                load_elf = mrs_project.rv_load_elf(*image, base)
                print(f"GDB load.elf uses {(len(image[1]) + 255) & ~255} bytes at 0x{base:08x}. "
                      "The final 256-byte page is padded with FF. Regenerate after rebuilding.")
    task = None
    if args.mrs:
        # A venv's interpreter may be a symlink. Resolving it would drop
        # the environment (including PyUSB) when the task starts.
        server = [path_text(Path(sys.executable), resolve=False), "-B", path_text(Path(ocd.__file__)),
                  "--mrs", path_text(args.mrs), "--target", args.target, "--elf", path_text(elf),
                  "--gdb-port", str(args.gdb_port)]
        subprocess.run([*server, "--check"], check=True, timeout=45)
        task = {"version": "2.0.0", "tasks": [{
            "label": "Multi-Probe | Start MRS OpenOCD", "type": "process",
            "command": server[0], "args": server[1:], "problemMatcher": [],
        }]}
    if snapshot is not None and snapshot != elf.read_bytes():
        raise ValueError("ELF changed during workspace creation, finish the build and try again")
    print(f"PASS MRS symbols-only configuration, Flash 0x{base:08x}, GDB 127.0.0.1:{args.gdb_port}")
    if args.target == "ch32":
        print(mrs_project.BREAKPOINT_WARNING)
    if version:
        print(f"Studio project for {args.mcu}, external ELF. Turn off Build Before Debug in Studio.")
    elif os.name == "nt":
        print("WARNING Studio 3.2 on Windows needs project metadata. Use --mcu for its Start Debug command.")
    if args.add_download:
        print("WARNING The second launch uses GDB load and can erase the ENTIRE target Flash. "
              "Check the attached chip, image, capacity and backup before each launch. No UID guard.")
        if version:
            print("The ERASE-FLASH project also enables Studio Download (program, verify, reset and run). "
                  "Close OpenOCD before using that button. Regenerate after changing the ELF.")
    if args.output:
        if version:
            mrs_project.write_projects(args.output, configs, task, args.mcu, version, image, load_elf)
        else:
            write_folder(args.output, configs, task, image, load_elf)
            print(f"Open folder {args.output.resolve()} in MounRiver Studio 3.")
        if task:
            print("Start the MRS OpenOCD task manually for one WCH-LinkRV or LinkDAP probe.")
        print("Start debugging only after the server is ready. Attaching can halt the CPU.")


if __name__ == "__main__":
    try:
        main()
    except (KeyError, ValueError, OSError, RuntimeError, subprocess.SubprocessError) as error:
        sys.exit(str(error))
