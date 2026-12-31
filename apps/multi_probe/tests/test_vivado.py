#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Run the Vivado batch script in Tcl with local hardware manager fixtures."""
import csv
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import tkinter
import unittest


SCRIPT = Path(__file__).resolve().parents[1] / "tools" / "vivado.tcl"
CABLE = "localhost:3121/xilinx_tcf/Xilinx/ABC123A"
DEVICE = "xc7z020_1"


def example_bit(part, size=19):
    head = bytes.fromhex("00 09 0f f0 0f f0 0f f0 0f f0 00 00 01")
    for tag, value in zip("abcd", ["probe.ncd", part, "2026/01/01", "12:34:56"]):
        head += tag.encode() + struct.pack(">H", len(value) + 1) + value.encode() + b"\0"
    return head + b"e" + struct.pack(">I", size) + bytes(size)


class Vivado(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.bit = Path(folder.name) / "design 1.bit"
        self.ltx = self.bit.with_suffix(".ltx")
        self.bit.write_bytes(example_bit("7z020clg400"))
        self.ltx.write_bytes(b"fixture only")
        self.tcl = tkinter.Tcl()
        self.tcl.eval("""
            proc exit {rc} {set ::status $rc}
            proc puts {args} {lappend ::output [lindex $args end]}
            set ::calls {}
            set ::output {}
            set ::done 1
            set ::crc 0
            set ::ids {}
            set ::devices {arm_dap_0 xc7z020_1 xc7a35t_0}
            set ::spi_dev xc7a35t_0
            set ::spi_parts {w25q128-test-spi-x1_x2_x4 mt28-bpi-x16}
            set ::helper spi.bit
            set ::cores {ila_0 ila_1}
            foreach op {open_hw_manager close_hw_manager connect_hw_server disconnect_hw_server
                        current_hw_target open_hw_target close_hw_target current_hw_device
                        refresh_hw_device set_property program_hw_devices} {
                proc $op {args} {lappend ::calls [list [lindex [info level 0] 0] {*}$args]}
            }
            proc get_hw_targets {args} {return $::targets}
            proc get_hw_devices {args} {return $::devices}
            proc get_hw_ilas {args} {return $::cores}
            proc run_hw_ila {arg core} {
                if {$arg ne "-trigger_now" || $core ne "ila_1"} {error "wrong trigger"}
                lappend ::calls [list run_hw_ila $arg $core]
            }
            proc wait_on_hw_ila {arg limit core} {
                if {$arg ne "-timeout" || $limit != 0.5 || $core ne "ila_1"} {error "wrong wait"}
                lappend ::calls [list wait_on_hw_ila $core]
            }
            proc upload_hw_ila_data {core} {
                lappend ::calls [list upload_hw_ila_data $core]
                return hw_ila_data_1
            }
            proc write_hw_ila_data {arg file data} {
                if {$arg ne "-csv_file" || $data ne "hw_ila_data_1"} {error "unexpected export"}
                lappend ::calls [list write_hw_ila_data $file]
                set f [open $file {WRONLY CREAT EXCL}]
                chan puts $f "fixture,1"
                close $f
            }
            set ::fields {PROGRAM.FILES}
            set ::rawreg ""
            proc get_cfgmem_parts {flag dev} {
                if {$flag ne "-of_objects" || $dev ne $::spi_dev} {error "wrong part lookup"}
                return $::spi_parts
            }
            proc create_hw_cfgmem {option dev part} {
                if {$option ne "-hw_device" || $dev ne $::spi_dev || $part ni $::spi_parts} {
                    error "wrong cfgmem selection"
                }
                lappend ::calls [list create_hw_cfgmem $dev $part]
                return hw_cfgmem_1
            }
            proc list_property {mem} {return $::fields}
            proc create_hw_bitstream {arg dev path} {
                if {$arg ne "-hw_device" || $path ne "spi.bit" || $dev ne $::spi_dev} {error "wrong helper"}
                lappend ::calls [list create_hw_bitstream $path]
            }
            proc readback_hw_cfgmem {all fmt type arg path mem} {
                if {$all ne "-all" || $fmt ne "-format" || $type ne "bin" || $arg ne "-file" ||
                    $mem ne "hw_cfgmem_1"} {error "wrong readback"}
                lappend ::calls [list readback_hw_cfgmem $path]
                set f [open $path {WRONLY CREAT EXCL}]
                chan puts $f "mock flash"
                close $f
            }
            proc program_hw_cfgmem {mem} {
                if {$mem ne "hw_cfgmem_1"} {error "wrong flash"}
                lappend ::calls [list program_hw_cfgmem $mem]
            }
            proc get_property {args} {
                lassign [lrange $args end-1 end] key dev
                if {$key eq "PROGRAM.HW_CFGMEM_BITFILE"} {return $::helper}
                if {$key eq "IDCODE" && [dict exists $::ids $dev]} {return [dict get $::ids $dev]}
                if {$key eq "PART"} {return [lindex [split $dev _] 0]}
                if {$key eq "REGISTER.CONFIG_STATUS"} {return $::rawreg}
                if {$key eq "REGISTER.CONFIG_STATUS.BIT14_DONE_PIN"} {return $::done}
                if {$key eq "REGISTER.CONFIG_STATUS.BIT00_CRC_ERROR"} {return $::crc}
                return ""
            }
        """)
        self.tcl.setvar("targets", (CABLE, "localhost:3121/xilinx_tcf/Xilinx/DEF456A"))

    def invoke(self, *args, status=0):
        self.tcl.setvar("argv", tuple(map(str, args)))
        self.tcl.eval("set ::calls {}; set ::output {}")
        self.tcl.call("source", str(SCRIPT))
        self.assertEqual(int(self.tcl.getvar("status")), status, self.tcl.getvar("output"))
        return [str(v[0]) for v in self.tcl.getvar("calls")]

    def test_list_and_scan(self):
        self.assertNotIn("open_hw_target", self.invoke())
        calls = self.invoke("scan", "abc123")
        self.assertIn("open_hw_target", calls)
        self.assertNotIn("program_hw_devices", calls)
        self.assertEqual(calls[-3:], ["close_hw_target", "disconnect_hw_server", "close_hw_manager"])

    def test_catalog_and_offline_checks(self):
        self.assertFalse(self.invoke("parts"))
        with SCRIPT.with_name("xilinx_parts.csv").open(newline="", encoding="ascii") as f:
            parts = list(csv.DictReader(f))
        self.assertEqual(len(self.tcl.getvar("output")), len(parts) + 1)
        self.assertGreaterEqual(len(parts), 72)
        for row in parts:
            name = row["device"]
            with self.subTest(name=name):
                self.assertFalse(self.invoke("parts", name.upper()))
                self.assertIn("IR=" + row["ir_bits"] + " ", self.tcl.getvar("output")[0])
                self.bit.write_bytes(example_bit(name[2:]))
                self.assertFalse(self.invoke("check-bit", name, self.bit))
                self.assertIn("PAYLOAD_BYTES=19 ", self.tcl.getvar("output")[0])
                for code in row["idcodes"].split("|"):
                    self.tcl.call("mp::check_id", name, "0xF" + code[1:])
        self.assertFalse(self.invoke("parts", "not-an-fpga", status=1))
        self.assertFalse(self.invoke("check-bit", "A200T", self.bit, status=1))

    def test_offline_probe_ctl(self):
        def run(*args, status=0):
            p = subprocess.run([sys.executable, "-B", str(SCRIPT.with_name("probe_ctl.py")), *args],
                               capture_output=True, text=True, timeout=30)
            self.assertEqual(p.returncode, status, (p.stdout, p.stderr))
            return p.stdout + p.stderr

        self.assertIn("MODEL=xc7a200t", run("fpga-parts", "AX200T"))
        self.assertIn("MODEL=xc7k410t", run("fpga-parts", "410t"))
        self.assertIn("MODEL=xcvu13p", run("fpga-parts"))
        self.bit.write_bytes(example_bit("xcvu13p-fhgb2104-2L-e"))
        self.assertIn("IR=24", run("fpga-check", self.bit))
        self.assertIn("PAYLOAD_BYTES=19", run("fpga-check", self.bit, "--model", "VU13P"))
        self.assertIn("does not match", run("fpga-check", self.bit, "--model", "410t", status=1))
        self.assertIn("Unknown FPGA", run("fpga-parts", "xx", status=1))

    def test_multi_slr_does_not_infer_status_from_7series_register(self):
        self.tcl.setvar("devices", ("xcvu13p_0",))
        self.tcl.setvar("done", "")
        self.tcl.setvar("crc", "")
        self.tcl.setvar("rawreg", f"{1 << 14:032b}")
        self.bit.write_bytes(example_bit("xcvu13p-fhgb2104-2L-e"))
        self.invoke("program", CABLE, "vu13p", self.bit)
        self.assertIn("UNVERIFIED", self.tcl.getvar("output")[-1])
        self.tcl.setvar("crc", "1")
        self.invoke("program", CABLE, "vu13p", self.bit, status=1)

    def test_board_identifiers_are_not_part_aliases(self):
        for name in ("CW310", "vu13p_*", "ax200t-board", "410t_1", "xc7a2000t"):
            self.assertFalse(self.invoke("parts", name, status=1))
        self.tcl.setvar("devices", ("futurepart_0",))
        self.assertNotIn("program_hw_devices", self.invoke("flash-parts", CABLE, "futurepart_0", status=1))
        self.assertIn("program_hw_devices", self.invoke("program", CABLE, "futurepart_0", self.bit))

    def test_large_fpga_aliases_and_chain(self):
        cases = [("AX200T", "xc7a200t_0", "7a200tsbg484", "0x13636093"),
                 ("410t", "xc7k410t_1", "7k410tffg900", "32'h23656093"),
                 ("VU13P", "xcvu13p_2", "xcvu13p-fhgb2104-2-i", f"{0x14b51093:032b}"),
                 ("vu13p", "xcvu13p_2", "vu13p-fhgb2104", "04B55093")]
        self.tcl.setvar("devices", ("arm_dap_0", "xc7a200t_0", "xc7k410t_1", "xcvu13p_2"))
        for alias, dev, part, code in cases:
            with self.subTest(alias=alias):
                self.tcl.setvar("ids", (dev, code))
                self.bit.write_bytes(example_bit(part))
                self.assertFalse(self.invoke("check-bit", self.bit))
                self.assertIn("MODEL=" + dev.split("_")[0] + " ", self.tcl.getvar("output")[-1])
                self.assertFalse(self.invoke("check-bit", alias, self.bit))
                self.assertIn("program_hw_devices", self.invoke("program", CABLE, alias, self.bit, self.ltx))
                selected = [str(c[1]) for c in self.tcl.getvar("calls") if str(c[0]) == "program_hw_devices"]
                self.assertEqual(selected, [dev])
                self.assertNotIn("program_hw_devices", self.invoke("ila", CABLE, alias, self.ltx))
                self.tcl.setvar("ids", (dev, "0362d093"))
                self.assertNotIn("set_property", self.invoke("program", CABLE, dev, self.bit, status=1))
        self.tcl.setvar("ids", ())
        self.tcl.setvar("devices", ("xcvu13p_0", "xcvu13p_1"))
        self.assertNotIn("program_hw_devices", self.invoke("program", CABLE, "vu13p", self.bit, status=1))
        self.assertIn("program_hw_devices", self.invoke("program", CABLE, "xcvu13p_1", self.bit))

    def test_wrong_or_truncated_design_never_programs(self):
        self.tcl.setvar("devices", ("arm_dap_0", "xc7a200t_0"))
        good = example_bit("7a200tsbg484")
        for image in (example_bit("7k410tffg900"), example_bit("7a2000t"), b"wrong", good[:-1],
                      good[:17], good + b"extra", good.replace(b"b\x00", b"c\x00"), example_bit("7a200t", 0)):
            self.bit.write_bytes(image)
            self.assertNotIn("set_property", self.invoke("program", CABLE, "AX200T", self.bit, status=1))
        self.assertNotIn("set_property", self.invoke("program", CABLE, "arm_dap_0", self.bit, status=1))

    def test_dry_run_and_auto_by_bit_header(self):
        self.tcl.setvar("devices", ("arm_dap_0", "xc7k410t_0", "xcvu13p_1", "xc7a200t_2"))
        self.tcl.setvar("ids", ("xcvu13p_1", "14b51093"))
        self.bit.write_bytes(example_bit("xcvu13p-fhgb2104-2L-e"))
        for select in ("auto", "VU13P", "xcvu13p_1"):
            calls = self.invoke("target-check", CABLE, select, self.bit)
            self.assertIn("open_hw_target", calls)
            self.assertIn("PART_MATCH xcvu13p_1", self.tcl.getvar("output")[-1])
            for op in ("set_property", "program_hw_devices", "program_hw_cfgmem", "create_hw_bitstream"):
                self.assertNotIn(op, calls)
        self.assertNotIn("program_hw_devices", self.invoke("target-check", CABLE, "410t", self.bit, status=1))
        self.assertEqual(self.invoke("program", CABLE, "auto", self.bit).count("program_hw_devices"), 1)
        self.tcl.setvar("devices", ("xcvu13p_1", "xcvu13p_2"))
        for cmd in ("target-check", "program"):
            self.assertNotIn("set_property", self.invoke(cmd, CABLE, "auto", self.bit, status=1))
        self.bit.write_bytes(b"broken")
        self.assertNotIn("open_hw_target", self.invoke("target-check", CABLE, "auto", self.bit, status=1))

    def test_large_fpga_spi(self):
        first, second = (self.bit.parent / (n + " flash.mcs") for n in ("primary", "secondary"))
        for f in (first, second):
            f.write_text(":00000001FF\n", encoding="ascii")
        x4, x8 = "fixture-spi-x1_x2_x4", "fixture-spi-x1_x2_x4_x8"
        self.tcl.setvar("spi_parts", (x4, x8, "unsupported-bpi-x16"))
        for name in ("xc7a200t", "xc7k410t", "xcvu13p", "xcku115", "xcvu9p"):
            dev = name + "_0"
            self.tcl.setvar("devices", (dev,))
            self.tcl.setvar("spi_dev", dev)
            self.assertNotIn("program_hw_devices", self.invoke("flash-parts", CABLE, name))
            self.assertEqual(self.tcl.getvar("output")[-2:], ("COMPATIBLE " + x4, "COMPATIBLE " + x8))
            self.assertIn("program_hw_cfgmem", self.invoke("flash-verify", CABLE, name, x4, first))
        self.assertNotIn("program_hw_devices", self.invoke("flash-verify", CABLE, name, x4, first, second, status=1))
        self.assertNotIn("program_hw_devices", self.invoke("flash-verify", CABLE, name, x8, first, status=1))
        pair = (CABLE, name, x8, first, second)
        self.assertFalse(self.invoke("flash-program", *pair, status=1))
        self.assertFalse(self.invoke("flash-verify", CABLE, name, x8, first, first, status=1))
        for cmd, extra in [("flash-verify", ()), ("flash-program", ("ERASE-AND-PROGRAM",))]:
            self.assertIn("program_hw_cfgmem", self.invoke(cmd, *pair, *extra))
            props = {str(c[1]): c[2] for c in self.tcl.getvar("calls") if str(c[0]) == "set_property"}
            self.assertEqual([Path(str(x)) for x in props["PROGRAM.FILES"]], [first, second])
            self.assertEqual(int(props["PROGRAM.ERASE"]), int(bool(extra)))
        self.tcl.setvar("fields", ("PROGRAM.FILE",))
        self.assertNotIn("program_hw_devices", self.invoke("flash-verify", *pair, status=1))
        self.tcl.setvar("helper", "")
        self.assertNotIn("program_hw_devices", self.invoke("flash-verify", CABLE, name, x4, first, status=1))

    def test_matching(self):
        self.tcl.setvar("targets", (CABLE, "other/ABC123"))
        for sn in ("ABC123", "ABC*", "", "123", "xyz"):
            self.assertNotIn("open_hw_target", self.invoke("scan", sn, status=1))
        self.assertIn("open_hw_target", self.invoke("scan", CABLE))
        self.assertNotIn("program_hw_devices", self.invoke("program", CABLE, "xc7*", self.bit, status=1))

    def test_program_status_and_ila(self):
        args = ("program", "ABC123", DEVICE, self.bit, self.ltx)
        self.assertEqual(self.invoke(*args).count("program_hw_devices"), 1)
        self.assertNotIn("program_hw_devices", self.invoke("ila", "ABC123", DEVICE, self.ltx))
        self.tcl.setvar("done", 0)
        self.assertIn("close_hw_target", self.invoke(*args, status=1))
        self.tcl.setvar("done", 1)
        self.tcl.setvar("crc", 1)
        self.assertIn("close_hw_manager", self.invoke(*args, status=1))
        self.tcl.setvar("cores", "")
        self.assertNotIn("program_hw_devices", self.invoke("ila", CABLE, DEVICE, self.ltx, status=1))

    def test_status_values(self):
        args = ("program", "ABC123", DEVICE, self.bit)
        for done, crc, expected in (("1 (High)", "0 (Low)", 0), ("True", "False", 0),
                                     ("HIGH", "Low", 0), ("0 (Low)", "", 1), ("", "1 (High)", 1)):
            self.tcl.setvar("done", done)
            self.tcl.setvar("crc", crc)
            self.invoke(*args, status=expected)
        self.tcl.setvar("crc", "unknown")
        self.invoke(*args)
        self.assertIn("UNVERIFIED", self.tcl.getvar("output")[-1])
        self.tcl.setvar("rawreg", f"{1 << 14:032b}")
        self.invoke(*args)
        self.assertIn("Verified DONE=1", self.tcl.getvar("output")[-1])
        self.tcl.setvar("rawreg", f"{(1 << 14) | 1:032b}")
        self.invoke(*args, status=1)

    def test_capture_selects_one_core_and_keeps_existing_files(self):
        args = ("capture", "abc123", DEVICE, self.ltx)
        output = self.bit.with_suffix(".csv")
        for core in ("ila_*", "ila_2", ""):
            self.assertNotIn("run_hw_ila", self.invoke(*args, core, output, status=1))
        self.assertFalse(output.exists())
        calls = self.invoke(*args, "ila_1", output)
        self.assertNotIn("program_hw_devices", calls)
        self.assertEqual(calls[-7:-3], ["run_hw_ila", "wait_on_hw_ila", "upload_hw_ila_data", "write_hw_ila_data"])
        self.assertTrue(output.read_bytes().startswith(b"fixture,"))
        output.write_text("keep this")
        self.assertFalse(self.invoke(*args, "ila_1", output, status=1))
        self.assertEqual(output.read_text(), "keep this")
        self.assertFalse(self.invoke(*args, "ila_1", self.bit.with_suffix(".txt"), status=1))

    def test_spi_backup_and_part_selection(self):
        prefix = ("ABC123", "xc7a35t_0")
        spi = "w25q128-test-spi-x1_x2_x4"
        self.assertNotIn("program_hw_devices", self.invoke("flash-parts", *prefix))
        self.assertEqual(self.tcl.getvar("output")[-1], "COMPATIBLE " + spi)
        data = self.bit.with_suffix(".bin")
        for dev, part in ((DEVICE, spi), ("xc7a35t_0", "w25*"), ("xc7a35t_0", "mt28-bpi-x16")):
            self.assertNotIn("create_hw_cfgmem", self.invoke("flash-backup", CABLE, dev, part, data, status=1))
        self.assertFalse(data.exists())
        calls = self.invoke("flash-backup", *prefix, spi, data)
        self.assertIn("readback_hw_cfgmem", calls)
        self.assertIn("program_hw_devices", calls)
        self.assertNotIn("program_hw_cfgmem", calls)
        self.assertFalse(self.invoke("flash-backup", *prefix, spi, data, status=1))
        self.assertTrue(data.read_bytes().startswith(b"mock flash"))

    def test_spi_only_explicit_program_can_erase(self):
        path = self.bit.with_suffix(".mcs")
        path.write_text(":01000000AA55\n:00000001FF\n", encoding="ascii")
        args = ("ABC123", "xc7a35t_0", "w25q128-test-spi-x1_x2_x4", path)
        for extra in ((), ("YES",), ("ERASE-AND-PROGRAM", "extra")):
            self.assertFalse(self.invoke("flash-program", *args, *extra, status=1))
        for field in ("PROGRAM.FILES", "PROGRAM.FILE"):
            self.tcl.setvar("fields", field)
            for write in (False, True):
                call = ("flash-program", *args, "ERASE-AND-PROGRAM") if write else ("flash-verify", *args)
                calls = self.invoke(*call)
                self.assertEqual(calls.count("program_hw_cfgmem"), 1)
                self.assertLess(calls.index("program_hw_devices"), calls.index("program_hw_cfgmem"))
                props = {str(c[1]): str(c[2]) for c in self.tcl.getvar("calls") if str(c[0]) == "set_property"}
                self.assertIn(field, props)
                self.assertEqual(props["PROGRAM.ERASE"], str(int(write)))
                self.assertEqual(props["PROGRAM.CFG_PROGRAM"], str(int(write)))
                self.assertEqual(props["PROGRAM.VERIFY"], "1")
                self.assertEqual(props["PROGRAM.ADDRESS_RANGE"], "use_file")
        self.tcl.setvar("fields", "")
        self.assertNotIn("program_hw_devices", self.invoke("flash-verify", *args, status=1))

    def test_no_implicit_writes(self):
        for args in (("program",), ("program", CABLE, DEVICE, self.ltx),
                     ("program", CABLE, DEVICE, self.bit, "missing.ltx"),
                     ("scan", "ABC123", self.bit), ("erase", CABLE, DEVICE)):
            self.assertFalse(self.invoke(*args, status=1))


if __name__ == "__main__":
    unittest.main()
