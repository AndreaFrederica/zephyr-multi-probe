# SPDX-License-Identifier: Apache-2.0
# Xilinx device identification and .bit metadata. Standard Tcl only, also
# usable without Vivado for checking files. The CSV lists devices, not boards.
namespace eval mp {
    variable parts_file [file join [file dirname [info script]] xilinx_parts.csv]
    variable parts {}
    variable aliases {ax200t xc7a200t 410t xc7k410t}
}

proc mp::catalog {} {
    variable parts
    variable parts_file
    if {[dict size $parts]} {return $parts}
    set f [open $parts_file r]
    set data [read $f]
    close $f
    set lines [split [string trim $data] "\n"]
    if {[lindex $lines 0] ne "device,family,ir_bits,idcodes"} {error "Invalid Xilinx catalog"}
    set table {}
    foreach row [lrange $lines 1 end] {
        lassign [split $row ,] model family width ids
        if {![regexp {^xc[a-z0-9]+$} $model] || [dict exists $table $model] ||
            ![regexp {^[a-zA-Z0-9+-]+$} $family] || $width ni {6 12 18 22 24 38} ||
            ![regexp {^0[0-9A-F]{7}(\|0[0-9A-F]{7})*$} $ids]} {error "Bad Xilinx entry: $row"}
        dict set table $model [list $family $width [split $ids |]]
    }
    set parts $table
    return $parts
}

# Match a part name or a bitstream's device + package, never a substring of
# a board name. Vivado may omit the xc prefix in the .bit header.
proc mp::part_model {text} {
    set tok [string tolower [string trim $text]]
    if {![regexp {^(?:xc)?(7(?:[aks]|v[xh]?|z)[0-9]+[ts]?|[akv]u[0-9]+p?)(?:-?[a-z]{2,6}[0-9]{2,5})?(?:-[a-z0-9-]+)?$} $tok -> part]} {
        return ""
    }
    if {[dict exists [catalog] xc$part]} {return xc$part}
    return ""
}

proc mp::part_alias {key} {
    variable aliases
    set key [string tolower $key]
    if {[dict exists $aliases $key]} {return [dict get $aliases $key]}
    if {[regexp {^[aksvz][0-9]+[ts]?$} $key]} {set key 7$key}
    if {![string match xc* $key]} {set key xc$key}
    if {[dict exists [catalog] $key]} {return $key}
    return ""
}

proc mp::part_info {model} {
    lassign [dict get [catalog] $model] family width ids
    return "MODEL=$model FAMILY=$family IR=$width IDCODE_MASKED=[join $ids ,]"
}

proc mp::list_parts {key} {
    if {$key ne ""} {
        set model [part_alias $key]
        if {$model eq ""} {error "Unknown part '$key'. Use parts for the local catalog."}
        puts [part_info $model]
        return
    }
    dict for {model entry} [catalog] {puts [part_info $model]}
    puts "[dict size [catalog]] catalog models. Hardware support depends on Vivado and the board."
}

# A given ID may have multiple names. Use PART to select; ID is a cross-check
# only. Mask the silicon revision, retaining all 28 manufacturer/device bits.
proc mp::check_id {model raw} {
    if {$model eq ""} {return}
    set raw [string trim $raw]
    if {[regexp -nocase {^(?:32'b|0b)?([01]{32})$} $raw -> digits]} {
        scan $digits %b id
    } elseif {[regexp -nocase {^(?:32'h|0x)?([0-9a-f]{7,8})$} $raw -> digits]} {
        scan $digits %x id
    } else {
        puts "No readable IDCODE for $model. Using the Vivado PART and device name."
        return
    }
    set masked [format %08X [expr {$id & 0x0fffffff}]]
    if {$masked ni [lindex [dict get [catalog] $model] 2]} {
        error "Device IDCODE $raw does not match $model. Check the selected chain and silicon variant."
    }
}

proc mp::bit_read {fd count} {
    set v [read $fd $count]
    if {[string length $v] != $count} {error "Truncated Xilinx .bit header"}
    return $v
}

proc mp::bit_header {fd bytes} {
    # Xilinx .bit container: preamble, a..d NUL-terminated strings and the
    # payload length. Do not buffer large VU designs or inspect design data.
    binary scan [bit_read $fd 13] H* magic
    if {$magic ne "00090ff00ff00ff00ff0000001"} {error "Invalid Xilinx .bit preamble"}
    foreach tag {a b c d} {
        if {[bit_read $fd 1] ne $tag} {error "Missing .bit field $tag"}
        binary scan [bit_read $fd 2] Su n
        if {$n < 1} {error "Empty .bit field $tag"}
        set val [bit_read $fd $n]
        if {[string index $val end] ne "\x00"} {error "Unterminated .bit field $tag"}
        if {$tag eq "b"} {set part [string range $val 0 end-1]}
    }
    if {[bit_read $fd 1] ne "e"} {error "Missing .bit payload"}
    binary scan [bit_read $fd 4] Iu size
    if {!$size || $size != $bytes - [tell $fd]} {error "Mismatch in .bit payload length"}
    return [list $part $size]
}

proc mp::read_bit {path} {
    set fd [open $path rb]
    set rc [catch {bit_header $fd [file size $path]} result]
    close $fd
    if {$rc} {error $result}
    return $result
}

proc mp::match_bit {header {model ""}} {
    lassign $header token bytes
    set detected [part_model $token]
    if {$detected eq ""} {error "Unknown .bit part '$token'. Check in Hardware Manager."}
    if {$model ne "" && $detected ne $model} {
        error "Bitstream part '$token' does not match '$model'. Check the board and selected device."
    }
    return $detected
}

proc mp::describe_bit {header {model ""}} {
    lassign $header token bytes
    return "BIT_HEADER PART=$token PAYLOAD_BYTES=$bytes [part_info [match_bit $header $model]]"
}

proc mp::inspect_bit {path {model ""}} {
    return [describe_bit [read_bit $path] $model]
}
