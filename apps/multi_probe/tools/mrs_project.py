# SPDX-License-Identifier: Apache-2.0
"""Debug an externally built ELF through the MounRiver Studio 3 project command.

Studio 3.2 on Windows requires project properties even in remote mode. It
recreates launch.json from the Eclipse metadata before every project launch.
Keep each action in its own project, with no local probe or build commands.
"""
import copy
import json
from pathlib import Path
import re
import struct
import subprocess
import tempfile
import xml.etree.ElementTree as ET
import zipfile

import probe_openocd


_FAMILIES = {
    "CH32V003": "CH32V00x",
    "CH32V203": "CH32V20x", "CH32V205": "CH32V205", "CH32V208": "CH32V20x",
    "CH32V303": "CH32V30x",
    "CH32V305": "CH32V30x", "CH32V307": "CH32V30x", "CH32V317": "CH32V317",
    "CH32F103": "CH32F10x", "CH32F203": "CH32F20x",
}
_RV = "ilg.gnumcueclipse.managedbuild.cross.riscv."
_ARM = "ilg.gnuarmeclipse.managedbuild.cross."
_DEBUG = "com.mounriver.debug.gdbjtag.openocd."
_JTAG = "org.eclipse.cdt.debug.gdbjtag.core."
_PART = re.compile(r"(?:CH32V003(?:F4P|F4U|A4M|J4M)6|CH32(?!V003)[VF]\d{3}[A-Z][68BC][A-Z]\d)")
BREAKPOINT_WARNING = (
    "WARNING WCH OpenOCD can rewrite target Flash for software breakpoints even in symbols-only mode. "
    "On CH32V003 and CH32V203 it can do this even for a requested hardware breakpoint. "
    "If Flash must stay unchanged, clear all breakpoints before attaching and avoid stepping over, "
    "running to a line or setting breakpoints. Remove breakpoints before disconnecting."
)


def _device_type(mcu):
    # Both Studio 3.0 and 3.2 assign this particular CH32V203 to the
    # CH32V205 programming algorithm. Its SDK folder is still CH32V203.
    return "CH32V205" if mcu.startswith("CH32V203CCT") else _FAMILIES[mcu[:8]]


# The template's Mcu Type and the JSON's type use different names for
# F10x, F20x and V00x. The numeric IDs are WCH-Link AttachChip families.
_FLASH_FAMILIES = {
    "CH32F10x": ("CH32F103", 0x04), "CH32F20x": ("CH32F203", 0x08),
    "CH32V00x": ("CH32V003", 0x09), "CH32V20x": ("CH32V20x", 0x05),
    "CH32V205": ("CH32V205", 0xce), "CH32V30x": ("CH32V30x", 0x06),
    "CH32V317": ("CH32V317", 0x86),
}


def _flash_control(archive, mcu):
    """Resolve the same per-archive override as Studio's SDK scanner."""
    descriptor = archive.parent / (mcu[:8] + "-flash.json")
    try:
        control = json.loads(descriptor.read_text(encoding="utf-8-sig"))
        # Studio strips only the ZIP extension. For CH32V203CCT6 the
        # actual archive stem is CH32V203CCT and selects algorithm 0xce.
        special = control.get("special")
        if special is not None and special.get("mcu") == archive.stem:
            control = special["corresponding"]
        family = (control["type"], control["id"])
        address = int(control["flash_address"], 0)
    except (AttributeError, KeyError, TypeError, ValueError) as exc:
        raise ValueError(f"invalid Studio flash descriptor {descriptor.name} for {mcu}") from exc
    if (family != _FLASH_FAMILIES[_device_type(mcu)] or type(family[1]) is not int
            or address != 0x08000000):
        raise ValueError(f"{descriptor.name} does not match {archive.name} for {mcu}. "
                         f"Expected {_device_type(mcu)} at 0x08000000, check the installed WCH SDK.")
    return control


def _sdk_part(archive):
    # The ZIP filename may omit the temperature grade (e.g. 6 or 7).
    # Inspect the template in memory, without extracting or running the SDK.
    try:
        with zipfile.ZipFile(archive) as z:
            entries = [f for f in z.infolist() if Path(f.filename).name == ".template"]
            if len(entries) != 1 or entries[0].file_size > 65536:
                raise ValueError(f"expected one small .template in {archive.name}")
            lines = z.read(entries[0]).decode("utf-8-sig", errors="replace").splitlines()
    except zipfile.BadZipFile as err:
        raise ValueError(f"invalid Studio SDK archive {archive.name}") from err
    fields = dict(line.split("=", 1) for line in lines if "=" in line)
    mcu = fields.get("MCU", "")
    if (not _PART.fullmatch(mcu) or mcu[:8] not in _FAMILIES or archive.stem not in (mcu, mcu[:-1])
            or archive.parent.parent.name != mcu[:8] or fields.get("Vendor") != "WCH"
            or fields.get("Series") != mcu[:8] or fields.get("Mcu Type") != _device_type(mcu)):
        raise ValueError(f"unexpected Studio part or programming algorithm in {archive.name}")
    return mcu


def list_mcus(roots, target):
    """List project templates in the local SDK, without claiming probe coverage."""
    rows = set()
    for series in _FAMILIES:
        arch, core = ("ch32", "RISC-V") if series[4] == "V" else ("ch32f", "ARM")
        if target and target != arch:
            continue
        for root in roots:
            base = root / "SDK" / "default" / core / series / "NoneOS"
            if not (base / (series + "-flash.json")).is_file():
                continue
            svd = (base / (series + "xx.svd")).is_file()
            for archive in base.glob(series + "*.zip"):
                mcu = _sdk_part(archive)
                _flash_control(archive, mcu)
                note = "two-wire V3B, fixed 256 KiB" if _device_type(mcu) == "CH32V205" else ""
                if mcu.startswith("CH32V003"):
                    note = "single-wire PD1, 16 KiB, factory LinkE or experimental SWIO"
                if mcu.startswith("CH32V203") and not note:
                    note = "breakpoints can rewrite Flash"
                if mcu.startswith("CH32V305FB"):
                    note = "128 KiB, no Erase All"
                rows.add((arch, mcu, _device_type(mcu), "yes" if svd else "no", note))
    if not rows:
        raise ValueError("no matching WCH SDK templates found, check --mrs and install the Studio SDK")
    print("Local Studio templates only. Probe and attached hardware have not been tested.")
    print("--target  --mcu         Mcu Type    SVD  Notes")
    for arch, mcu, family, svd, note in sorted(rows):
        print(f"{arch:8}  {mcu:12}  {family:10}  {svd:3}  {note}".rstrip())


def component(mcu, target, gdb):
    """Match Studio's chip family and debugger component, without guessing the part."""
    if not re.fullmatch(r"CH32[VF]\d{3}[A-Z0-9]{0,8}", mcu) or mcu[:8] not in _FAMILIES:
        raise ValueError("unknown --mcu series, supported series: " + ", ".join(_FAMILIES))
    rv = mcu.startswith("CH32V")
    if rv != (target == "ch32"):
        raise ValueError("--mcu and --target have different architectures")
    if mcu.startswith("CH32V003"):
        if not _PART.fullmatch(mcu):
            raise ValueError("use an exact CH32V003F4P6, F4U6, A4M6 or J4M6 part number")
        print("CH32V003 uses single-wire PD1. Use a factory LinkE or an experimental SWIO build.")
    if _device_type(mcu) == "CH32V205":
        print(f"{mcu} uses the CH32V205 algorithm (two-wire V3B, fixed 256 KiB). "
              "Use wch-native and a recent Studio with the matching SDK component.")
    # Studio resolves the component in its own installation, not arbitrary
    # GDB paths. Refuse to silently switch to another GDB on project import.
    candidates = [("RISC-V Embedded GCC15", "riscv32-wch-elf-gdb", "15"),
                  ("RISC-V Embedded GCC12", "riscv-wch-elf-gdb", "12")] if rv else [
                  ("arm-none-eabi-gcc", "arm-none-eabi-gdb", "arm")]
    for directory, name, version in candidates:
        if gdb.resolve().as_posix().removesuffix(".exe").endswith(f"/Toolchain/{directory}/bin/{name}"):
            return version
    raise ValueError("--mcu requires Studio's WCH GCC15, GCC12 or ARM GDB under Toolchain")


def device_files(gdb, mcu, *, download=False):
    """Use the selected Studio installation's own part templates and register map."""
    core = "RISC-V" if mcu[4] == "V" else "ARM"
    series = mcu[:8]
    root = gdb.resolve().parents[3] / "SDK" / "default" / core / series / "NoneOS"
    svd = root / (series + "xx.svd")
    # The part suffix is omitted from some Studio template names.
    archives = [root / (part + ".zip") for part in (mcu, mcu[:-1])]
    found = next((path for path in archives if path.is_file()), None)
    if found and _sdk_part(found) != mcu:
        raise ValueError("--mcu does not match the installed SDK, use --list-mcus for exact part numbers")
    descriptor = root / (series + "-flash.json")
    if not found or not descriptor.is_file():
        missing = descriptor.name if not descriptor.is_file() else "the part ZIP"
        print(f"WARNING No Studio SDK flash template found for {mcu}. Missing {missing} in {root}. "
              "The Download button needs the matching WCH SDK component.")
    elif download:
        _flash_control(found, mcu)
    return svd if svd.is_file() else None


def download_image(gdb, snapshot, mcu):
    """Snapshot one ELF for both the debugger and Studio's direct BIN downloader."""
    if mcu is not None and not _PART.fullmatch(mcu):
        raise ValueError("use a full --mcu part number for the Studio Download button")
    gdb = gdb.resolve()
    objcopy = gdb.with_name(gdb.stem.removesuffix("-gdb") + "-objcopy" + gdb.suffix)
    if not objcopy.is_file():
        raise ValueError(f"install the matching Studio objcopy for the Download button: {objcopy}")
    # These are upper bounds for the families supported by the two debug
    # engines. Actual ESIG, option bytes and the attached part still matter.
    # Folder launches without a selected MCU use the RV family upper bound.
    maximum = {"CH32V003": 16, "CH32V203": 256, "CH32V205": 256, "CH32V208": 256,
               "CH32F103": 64, "CH32F203": 288}.get((mcu or "")[:8], 480)
    density = mcu[9] if mcu else ""
    limit = min(maximum, {"6": 32, "8": 64, "B": 128}.get(density, maximum)) * 1024
    with tempfile.TemporaryDirectory() as where:
        src, binary = Path(where) / "image.elf", Path(where) / "image.bin"
        src.write_bytes(snapshot)
        # objcopy -O binary discards the load address. Check the exact
        # snapshot we will convert, including calls outside mrs_workspace.
        target = "ch32f" if (mcu or "").startswith("CH32F") else "ch32"
        probe_openocd.wch_elf_base(src, target, require_origin=True)
        if (mcu or "").startswith("CH32V003") and not (struct.unpack_from("<I", snapshot, 36)[0] & 8):
            raise ValueError("CH32V003 requires an RV32E ELF (EF_RISCV_RVE), e.g. -mabi=ilp32e")
        subprocess.run([str(objcopy), "-O", "binary", "--gap-fill=0xff", str(src), str(binary)],
                       timeout=30, check=True)
        if not 0 < binary.stat().st_size <= limit:
            raise ValueError(f"invalid download image size for {mcu} (limit {limit} bytes)")
        data = binary.read_bytes()
    return snapshot, data


def rv_load_elf(snapshot, binary, base):
    """Single load section for GDB. Keep the untouched ELF for DWARF and symbols.

    MRS OpenOCD rounds RV writes up to whole 256-byte pages. A multi-section
    GDB load can otherwise repeat old data in the undeclared tail. Use the
    same gap-filled bytes as Download and explicitly supply the entire page.
    A load-only view also avoids resizing the original RAM initializer sections.
    """
    ehdr = struct.Struct("<16sHHIIIIIHHHHHH")
    phdr = struct.Struct("<8I")
    shdr = struct.Struct("<10I")
    ident, kind, machine, version, entry, _, _, flags, *_ = ehdr.unpack_from(snapshot)
    if (not ident.startswith(b"\x7fELF\x01\x01\x01") or (kind, machine, version) != (2, 243, 1)
            or base not in (0, 0x08000000) or not 0 < len(binary) <= 480 * 1024):
        raise ValueError("expected a complete RV32 Flash image")
    names = b"\0.flash\0.shstrtab\0"
    table = ehdr.size + phdr.size
    strings = table + 3 * shdr.size
    offset = (strings + len(names) + 3) & ~3
    size = (len(binary) + 255) & ~255
    header = ehdr.pack(ident, kind, machine, version, entry, ehdr.size, table, flags,
                       ehdr.size, phdr.size, 1, shdr.size, 3, 2)
    segment = phdr.pack(1, offset, base, base, size, size, 5, 4)  # PT_LOAD, R-X
    flash = shdr.pack(1, 1, 6, base, offset, size, 0, 0, 4, 0)  # PROGBITS, ALLOC | EXEC
    strings_header = shdr.pack(names.index(b".shstrtab"), 3, 0, 0, strings, len(names), 0, 0, 1, 0)
    prefix = header + segment + bytes(shdr.size) + flash + strings_header + names
    return prefix.ljust(offset, b"\0") + binary.ljust(size, b"\xff")


def pin_download(project, config, image, load_elf):
    """Pin the download symbols and data together, even if the build is replaced."""
    snapshot, binary = image
    elf = project / "image.elf"
    with elf.open("xb") as stream:
        stream.write(snapshot)
    with (project / "image.bin").open("xb") as stream:
        stream.write(binary)
    loader = elf
    if load_elf is not None:
        loader = project / "load.elf"
        with loader.open("xb") as stream:
            stream.write(load_elf)
    config["startup"]["loadedFiles"].update(symbolFile=elf.resolve().as_posix(),
                                             executableFile=loader.resolve().as_posix())


def _xml(root):
    ET.indent(root)
    return ET.tostring(root, encoding="unicode", xml_declaration=True) + "\n"


def _description(name):
    root = ET.Element("projectDescription")
    ET.SubElement(root, "name").text = name
    ET.SubElement(root, "projects")
    ET.SubElement(root, "buildSpec")
    ET.SubElement(ET.SubElement(root, "natures"), "nature").text = "org.eclipse.cdt.core.cnature"
    return _xml(root)


def _cdt(name, version):
    # Minimal project descriptors for the Studio parser. The Zephyr build
    # stays external. No pre/post build steps or automatic compilation.
    rv = version != "arm"
    prefix = _RV if rv else _ARM
    cfg = prefix + "config.elf.debug"
    settings = "org.eclipse.cdt.core.settings"
    sub = ET.SubElement
    root = ET.Element("cproject", storage_type_id="org.eclipse.cdt.core.XmlProjectDescriptionStorage")
    cc = sub(sub(root, "storageModule", moduleId=settings), "cconfiguration", id=cfg + ".1")
    sub(cc, "storageModule", moduleId=settings, name="obj", id=cfg + ".1")
    build = sub(cc, "storageModule", moduleId="cdtBuildSystem", version="4.0.0")
    base = sub(build, "configuration", name="obj", parent=cfg, id=cfg + ".1", artifactName=name,
               buildArtefactType="org.eclipse.cdt.build.core.buildArtefactType.exe")
    folder = sub(base, "folderInfo", id=cfg + ".1.", resourcePath="", name="/")
    tc = prefix + "toolchain.elf.debug"
    chain = sub(folder, "toolChain", name="RISC-V Cross GCC" if rv else "ARM Cross GCC",
                id=tc + ".1", superClass=tc)
    # Studio only parses the options when it sees an array of them.
    for opt, value in (("target.rvGcc" if rv else "target.armGcc", version),
                       ("addtools.createflash", "false")):
        key = prefix + "option." + opt
        flag = value == "false"
        sub(chain, "option", id=key + ".1", superClass=key, value=value if flag else key + "." + value,
            valueType="boolean" if flag else "enumerated")
    for kind in ("assembler", "c.compiler", "cpp.compiler", "c.linker", "cpp.linker", "archiver",
                 "createflash", "createlisting", "printsize"):
        key = prefix + "tool." + kind
        sub(chain, "tool", id=key + ".1", superClass=key)
    sub(sub(base, "sourceEntries"), "entry", kind="sourcePath", name="", flags="VALUE_WORKSPACE_PATH|RESOLVED")
    sub(root, "storageModule", moduleId="cdtBuildSystem", version="4.0.0")
    return _xml(root)


def _template(mcu, write):
    # Studio uses the physical Flash address for raw BIN even when the ELF
    # is linked against the RISC-V boot alias. Keep V305FB on page writes.
    enable = str(write).lower()
    erase = str(write and not mcu.startswith("CH32V305FB")).lower()
    wire = "0" if mcu.startswith("CH32V003") else "1"
    return "\n".join(("Vendor=WCH", "Link=WCH-Link", "Toolchain=" + ("RISC-V" if mcu[4] == "V" else "ARM"),
                      "Series=" + mcu[:8], "MCU=" + mcu, "Mcu Type=" + _device_type(mcu),
                      "CLKSpeed=4", "DebugInterfaceMode=" + wire, "Address=0x08000000", "Program=" + enable,
                      "Verify=" + enable, "Reset=" + enable, "Erase All=" + erase, "Disable Code-Protect=false",
                      "Clear CodeFlash=false", "Clear CodeFlash By Pin NRST=false",
                      "Target Path=" + ("image.bin" if write else ""), ""))


def _launch(name, config):
    root = ET.Element("launchConfiguration", type=_DEBUG + "launchConfigurationType")

    def put(key, value):
        kind = {int: "int", bool: "boolean", str: "string"}[type(value)]
        value = str(value).lower() if kind == "boolean" else str(value)
        ET.SubElement(root, kind + "Attribute", key=key, value=value)

    server = config["openOCDCfg"]
    gdb = config["gdbCfg"]
    files = config["startup"]["loadedFiles"]
    write = bool(files["executableFile"])
    put(_DEBUG + "doStartGdbServer", False)
    put(_DEBUG + "doStartGdbCLient", True)
    put(_DEBUG + "doDebugInRam", False)
    put(_DEBUG + "doContinue", False)
    put(_DEBUG + "doFirstReset", False)
    put(_DEBUG + "doSecondReset", write)
    put(_DEBUG + "secondResetType", "halt" if write else "")
    put(_DEBUG + "gdbServerOther", "" if write else "-c noload")
    put(_DEBUG + "gdbServerExecutable", "${eclipse_home}toolchain/OpenOCD/bin/openocd")
    put(_DEBUG + "gdbServerGdbPortNumber", server["port"])
    put(_JTAG + "portNumber", server["port"])
    put(_JTAG + "ipAddress", server["host"])
    put(_JTAG + "loadSymbols", True)
    put(_JTAG + "useFileForSymbols", True)
    put(_JTAG + "useProjBinaryForSymbols", False)
    put(_JTAG + "symbolsFileName", files["symbolFile"])
    put(_JTAG + "loadImage", write)
    put(_JTAG + "useFileForImage", write)
    put(_JTAG + "useProjBinaryForImage", False)
    put(_JTAG + "imageFileName", files["executableFile"])
    put("org.eclipse.cdt.dsf.gdb.DEBUG_NAME", gdb["executable"])
    # The Eclipse importer splits options at whitespace, including inside
    # quotes. Send each multi-word GDB command on its own XML-escaped line.
    options = gdb["options"]
    if options[0] != "-nx" or len(options) % 2 != 1 or any(x != "-iex" for x in options[1::2]):
        raise ValueError("unsupported Studio project GDB options")
    put(_DEBUG + "gdbClientOtherOptions", options[0])
    put(_DEBUG + "gdbClientOtherCommands", "\n".join(options[2::2]))
    put("com.mounriver.debug.gdbjtag.svdPath", config["svdpath"])
    put("org.eclipse.cdt.launch.ATTR_BUILD_BEFORE_LAUNCH_ATTR", 0)
    put("org.eclipse.cdt.launch.PROJECT_ATTR", name)
    put("org.eclipse.cdt.launch.PROGRAM_NAME", files["symbolFile"])
    return _xml(root)


def write_projects(folder, configs, task, mcu, version, image, load_elf):
    """Called only for new folders. Never merge a download launch into an attach project."""
    folder.mkdir(parents=True, exist_ok=False)
    for config in configs:
        write = bool(config["startup"]["loadedFiles"]["executableFile"])
        name = "EraseFlash" if write else "MultiProbe"
        project = folder / ("ERASE-FLASH" if write else "symbols-only")
        mrs = project / ".mrs"
        mrs.mkdir(parents=True)
        local_task = copy.deepcopy(task)
        if write:
            config = copy.deepcopy(config)
            config["cwd"] = project.resolve().as_posix()
            pin_download(project, config, image, load_elf)
            args = local_task["tasks"][0]["args"]
            args[args.index("--elf") + 1] = config["startup"]["loadedFiles"]["symbolFile"]
        workspace = {"folders": [{"path": "."}, {"name": name, "path": project.resolve().as_posix()}],
                     "settings": {"mrs.workspace.type": "project", "mrs.init.arg": ""}}
        launch = {"version": "0.2.0", "configurations": [config]}
        files = {project / ".project": _description(name), project / ".cproject": _cdt(name, version),
                 project / ".template": _template(mcu, write), project / (name + ".wvproj"): "",
                 project / (name + ".launch"): _launch(name, config), mrs / "launch.json": launch,
                 mrs / (name + ".mrs-workspace"): workspace}
        if mcu.startswith("CH32V"):
            files[project / "BREAKPOINTS.txt"] = BREAKPOINT_WARNING + "\n"
        if local_task:
            files[mrs / "tasks.json"] = local_task
        for path, data in files.items():
            if isinstance(data, dict):
                data = json.dumps(data, indent=2, ensure_ascii=False) + "\n"
            with path.open("x", encoding="utf-8", newline="\n") as stream:
                stream.write(data)
        print(f"{'ERASE FLASH' if write else 'Symbols only'} project: {mrs / (name + '.mrs-workspace')}")
