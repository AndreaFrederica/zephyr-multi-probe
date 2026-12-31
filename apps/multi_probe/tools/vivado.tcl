# SPDX-License-Identifier: Apache-2.0
# Vivado / Vivado Lab batch entry point for the Multi-Probe FT2232H cable.
# Without arguments this lists targets and does not open a JTAG chain.
source [file join [file dirname [info script]] xilinx_parts.tcl]
namespace eval mp {
    variable target_open 0
    variable connected 0
    variable manager 0
}

proc mp::choose_target {targets selector} {
    set matches {}
    foreach target $targets {
        set tail [lindex [split $target /] end]
        if {[string equal $target $selector] ||
            ([regexp {^[[:xdigit:]]{6}$} $selector] &&
             ([string equal -nocase $tail $selector] ||
              [string equal -nocase $tail [format "%sA" $selector]]))} {
            lappend matches $target
        }
    }
    if {[llength $matches] != 1} {
        error "Expected one exact cable match for '$selector', got [llength $matches]. Use the full target from list."
    }
    return [lindex $matches 0]
}

proc mp::input {path suffix} {
    if {![string equal -nocase [file extension $path] $suffix] ||
        ![file isfile $path] || ![file readable $path] || [file size $path] == 0} {
        error "Expected a readable, nonempty $suffix file at '$path'"
    }
    return [file normalize $path]
}

proc mp::property {key dev} {
    if {[catch {get_property -quiet $key $dev} value]} {
        return ""
    }
    return $value
}

proc mp::device_id {dev} {
    set id [property IDCODE $dev]
    if {$id eq ""} {set id [property REGISTER.IDCODE $dev]}
    return $id
}

proc mp::device_model {dev} {
    set part [property PART $dev]
    set model [part_model $part]
    if {$model ne ""} {return $model}
    # Hardware Manager device names normally end in a numeric chain index.
    if {[regexp {^([a-zA-Z0-9-]+)_[0-9]+$} $dev -> name]} {return [part_model $name]}
    return ""
}

proc mp::choose_device {devices name} {
    # Always keep the exact Hardware Manager name available, including for
    # devices newer than the local catalog. A model alias must be unique.
    set model [part_alias $name]
    set matches {}
    foreach d $devices {
        if {($model ne "" && [device_model $d] eq $model) ||
            ($model eq "" && $d eq $name)} {lappend matches $d}
    }
    if {[llength $matches] != 1} {
        error "Expected one FPGA for '$name', got [llength $matches]. Use an exact device name from scan."
    }
    set d [lindex $matches 0]
    if {[regexp -nocase {^(arm_dap|dap|debug_bridge)_} $d]} {error "Select the FPGA in the scan chain"}
    check_id [device_model $d] [device_id $d]
    return $d
}

proc mp::status_bit {value} {
    set text [string toupper [string trim $value]]
    if {[regexp {^(1|TRUE|HIGH)( *\((1|TRUE|HIGH)\))?$} $text]} {return 1}
    if {[regexp {^(0|FALSE|LOW)( *\((0|FALSE|LOW)\))?$} $text]} {return 0}
    return ""
}

proc mp::config_status {dev} {
    set done [status_bit [property REGISTER.CONFIG_STATUS.BIT14_DONE_PIN $dev]]
    set crc [status_bit [property REGISTER.CONFIG_STATUS.BIT00_CRC_ERROR $dev]]
    if {$done eq ""} {set done [status_bit [property REGISTER.IR.BIT5_DONE $dev]]}
    if {$crc eq ""} {set crc [status_bit [property REGISTER.CONFIG_STATUS.BIT0_CRC_ERROR $dev]]}
    # On 7-series parts the register is displayed MSB first. Other families
    # may have different fields and should report unknown instead of guessing.
    if {($done eq "" || $crc eq "") && [regexp -nocase {^x[ca]7} [property PART $dev]]} {
        set reg [property REGISTER.CONFIG_STATUS $dev]
        if {[regexp {^[01]{32}$} $reg]} {
            if {$done eq ""} {set done [string index $reg 17]}
            if {$crc eq ""} {set crc [string index $reg 31]}
        }
    }
    return [list $done $crc]
}

proc mp::new_output {path suffix} {
    if {![string equal -nocase [file extension $path] $suffix] || [file exists $path] ||
        ![file isdirectory [file dirname $path]] || ![file writable [file dirname $path]]} {
        error "Choose a new $suffix file in a writable directory"
    }
    return [file normalize $path]
}

proc mp::flash {action dev part paths} {
    # Restrict indirect SPI to standalone FPGAs. Never use PL configuration
    # memory support as evidence that the Zynq processing-system flash works.
    set model [device_model $dev]
    if {$model eq "" || [string match xc7z* $model]} {
        error "Indirect SPI requires a cataloged standalone FPGA. Check the part and JTAG chain."
    }
    set options {}
    foreach candidate [get_cfgmem_parts -of_objects $dev] {
        if {[string match -nocase *-spi-* $candidate]} {lappend options $candidate}
    }
    if {$action eq "flash-parts"} {
        foreach candidate $options {puts "COMPATIBLE $candidate"}
        if {![llength $options]} {error "No compatible SPI configuration memory parts reported"}
        return
    }
    set matches [lsearch -all -exact -inline $options $part]
    if {[llength $matches] != 1} {error "Specify the exact SPI part from flash-parts"}
    set x8 [regexp -nocase {[-_]x8($|[-_])} $part]
    if {$action ne "flash-backup" && [llength $paths] != ($x8 ? 2 : 1)} {
        error "Use two ordered MCS files for SPI x8, one file for a single flash"
    }
    set path [lindex $paths 0]
    set mem [create_hw_cfgmem -hw_device $dev [lindex $matches 0]]
    if {[llength $mem] != 1} {error "Could not select configuration memory"}
    set write [expr {$action eq "flash-program"}]
    if {$action ne "flash-backup"} {
        set properties [list_property $mem]
        if {[lsearch -exact $properties PROGRAM.FILES] >= 0} {
            set_property PROGRAM.FILES $paths $mem
        } elseif {[llength $paths] == 1 && [lsearch -exact $properties PROGRAM.FILE] >= 0} {
            set_property PROGRAM.FILE $path $mem
        } else {
            error "Missing PROGRAM.FILES for this configuration memory and file count"
        }
        set_property PROGRAM.ADDRESS_RANGE use_file $mem
        set_property PROGRAM.BLANK_CHECK 0 $mem
        set_property PROGRAM.ERASE $write $mem
        set_property PROGRAM.CFG_PROGRAM $write $mem
        set_property PROGRAM.VERIFY 1 $mem
    } elseif {![llength [info commands ::readback_hw_cfgmem]]} {
        error "The installed Vivado does not support readback_hw_cfgmem"
    }
    set helper [get_property PROGRAM.HW_CFGMEM_BITFILE $dev]
    if {$helper eq ""} {error "No indirect programming bitstream is available for this part"}
    puts "Loading temporary SPI bridge on $dev for $part. This replaces the running design."
    create_hw_bitstream -hw_device $dev $helper
    program_hw_devices $dev
    refresh_hw_device -update_hw_probes false $dev
    if {$action eq "flash-backup"} {
        readback_hw_cfgmem -all -format bin -file $path $mem
        if {![file isfile $path] || [file size $path] == 0} {error "No data was read back"}
        puts "READBACK $path [file size $path] bytes. Compare with the actual flash capacity."
    } else {
        puts "SPI $action $paths on $dev using $part"
        program_hw_cfgmem $mem
        puts "Completed $action with verification enabled"
    }
}

proc mp::run {args} {
    variable target_open
    variable connected
    variable manager
    if {![llength $args]} {set args {list}}
    lassign $args action selector name file probes output
    set n [llength $args]
    if {$action eq "parts" && $n in {1 2}} {list_parts $selector; return}
    if {$action eq "check-bit" && $n == 2} {puts [inspect_bit [input $selector .bit]]; return}
    if {$action eq "check-bit" && $n == 3} {
        set model [part_alias $selector]
        if {$model eq ""} {error "Unknown FPGA '$selector'. Use parts for the local catalog."}
        puts [inspect_bit [input $name .bit] $model]
        return
    }
    if {!(($action eq "list" && $n == 1) || ($action eq "scan" && $n == 2) ||
          ($action eq "program" && ($n == 4 || $n == 5)) || ($action eq "target-check" && $n == 4) ||
          ($action eq "ila" && $n == 4) ||
          ($action eq "capture" && $n == 6) || ($action eq "flash-parts" && $n == 3) ||
          ($action eq "flash-backup" && $n == 5) || ($action eq "flash-verify" && $n in {5 6}) ||
          ($action eq "flash-program" && $n in {6 7} && [lindex $args end] eq "ERASE-AND-PROGRAM"))} {
        error "Use parts ?MODEL? | check-bit ?MODEL? image.bit | list | scan CABLE | target-check CABLE DEVICE|auto image.bit | program CABLE DEVICE|auto image.bit ?debug.ltx? | ila CABLE DEVICE debug.ltx | capture CABLE DEVICE debug.ltx CORE output.csv | flash-parts CABLE DEVICE | flash-backup CABLE DEVICE PART new.bin | flash-verify CABLE DEVICE PART image.mcs ?second.mcs? | flash-program CABLE DEVICE PART image.mcs ?second.mcs? ERASE-AND-PROGRAM"
    }
    set paths {}
    if {$action eq "flash-backup"} {lappend paths [new_output $probes .bin]}
    if {$action in {flash-program flash-verify}} {
        set last [expr {$action eq "flash-program" ? $n - 2 : $n - 1}]
        foreach f [lrange $args 4 $last] {
            set path [input $f .mcs]
            if {$path in $paths} {error "Expected distinct primary and secondary MCS files"}
            lappend paths $path
        }
    }
    if {$action in {program target-check}} {
        set bit [input $file .bit]
        set header [read_bit $bit]
        if {$name eq "auto"} {set name [match_bit $header]}
    }
    if {$action eq "capture"} {
        set core_name $probes
        set output [new_output $output .csv]
    }
    if {$action eq "ila" || $action eq "capture"} {set ltx [input $file .ltx]}
    if {$action eq "program" && $n == 5} {set ltx [input $probes .ltx]}
    if {[llength [info commands ::open_hw_manager]]} {
        open_hw_manager
    } else {
        open_hw
    }
    set manager 1
    connect_hw_server -url localhost:3121
    set connected 1
    set targets [get_hw_targets -quiet]
    foreach t $targets {puts "CABLE $t"}
    if {![llength $targets]} {error "hw_server found no cable. Check USB mode and the FTDI driver."}
    if {$action eq "list"} {return}
    set selected [choose_target $targets $selector]
    current_hw_target $selected
    open_hw_target
    set target_open 1
    set devices [get_hw_devices -quiet]
    if {![llength $devices]} {error "No devices on '$selected'. Check VREF and JTAG wiring."}
    foreach d $devices {
        set model [device_model $d]
        set info ""
        if {$model ne ""} {set info " [part_info $model]"}
        puts "DEVICE $d PART=[property PART $d] IDCODE=[device_id $d]$info"
    }
    if {$action eq "scan"} {return}
    set dev [choose_device $devices $name]
    set model [device_model $dev]
    if {[info exists header]} {
        if {$model ne ""} {
            puts [describe_bit $header $model]
            puts "SELECTED $dev on $selected. Check board, package and pin assignments."
        } elseif {$action eq "target-check"} {
            error "No model check available for $dev. Check in Hardware Manager."
        } else {
            puts "UNVERIFIED part for $dev outside the local catalog. Vivado will check compatibility."
        }
        if {$action eq "target-check"} {
            puts "PART_MATCH $dev. No programming requested."
            return
        }
    }
    current_hw_device $dev
    if {[string match flash-* $action]} {
        flash $action $dev $file $paths
        return
    }
    if {[info exists ltx]} {set_property PROBES.FILE $ltx $dev}
    if {$action eq "program"} {
        set_property PROGRAM.FILE $bit $dev
        puts "Programming $dev on $selected with $bit"
        program_hw_devices $dev
    }
    refresh_hw_device $dev
    lassign [config_status $dev] done crc
    puts "STATUS DONE=$done CRC_ERROR=$crc"
    if {$action eq "program"} {
        if {$done eq "0"} {
            error "DONE did not assert"
        }
        if {$crc eq "1"} {
            error "Device reports a configuration CRC error"
        }
        if {$done eq "" || $crc eq ""} {
            puts "UNVERIFIED status fields. Verify configuration in Hardware Manager."
        } else {
            puts "Verified DONE=1 CRC_ERROR=0"
        }
    }
    if {[info exists ltx]} {
        set cores [get_hw_ilas -quiet -of_objects $dev]
        if {![llength $cores]} {error "No ILA on $dev. Check that the LTX matches the running bitstream."}
        foreach core $cores {puts "ILA $core"}
        if {$action eq "capture"} {
            set matches [lsearch -all -exact -inline $cores $core_name]
            if {[llength $matches] != 1} {error "Use an exact ILA name from ila, got '$core_name'"}
            set core [lindex $matches 0]
            run_hw_ila -trigger_now $core
            # Vivado expresses this timeout in minutes.
            wait_on_hw_ila -timeout 0.5 $core
            set samples [upload_hw_ila_data $core]
            if {[llength $samples] != 1} {error "Expected one uploaded ILA data object"}
            write_hw_ila_data -csv_file $output $samples
            if {![file isfile $output] || [file size $output] == 0} {error "No CSV data was exported"}
            puts "CAPTURED $core $output"
        }
    }
}

proc mp::close_all {} {
    variable target_open
    variable connected
    variable manager
    if {$target_open} {catch {close_hw_target}}
    if {$connected} {catch {disconnect_hw_server}}
    if {$manager} {
        if {[llength [info commands ::close_hw_manager]]} {
            catch {close_hw_manager}
        } else {
            catch {close_hw}
        }
    }
    set target_open 0
    set connected 0
    set manager 0
}

set rc [catch {mp::run {*}$argv} message]
mp::close_all
if {$rc} {
    puts stderr "Multi-Probe Vivado error - $message"
    exit 1
} else {
    exit 0
}
