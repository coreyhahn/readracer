# SPDX-License-Identifier: Apache-2.0
# Provenance: derived 2026-12-21 from cores/hbm_sweep/synth/scripts/postimpl_checks.tcl (the lab's own code). Kept: the clock
#   gate, the PCIe / GT LOC print (now asserted), the fixed-width report parser, the timing, exception, report_io and
#   methodology checks. Dropped: everything about hsport_*, hs_cdc.xdc, bus skew and the MIG variants (kmer builds are
#   dqterm only; report_bus_skew came back 2026-12-24, on the IPs' own constraints). Added: the shared procs of create_project.tcl / build.tcl / elab_ipi.tcl (source list, SLR facts,
#   constraint-set assertion, post-synthesis checks), the pblock check.
#
# Sourced with ::KM_CHECKS_LIB set: defines the procs, runs nothing.
# Standalone, read-only on a routed checkpoint (labhost; launch_build.sh --finish does this):
#   KM_SLR=<slr> vivado -mode batch -nojournal -log chk.log -source synth/scripts/postimpl_checks.tcl \
#       -tclargs <routed.dcp> <rptdir> <logfile> <inputs dir> <impl_1/runme.log>
#   Exits 1 on any failure (Vivado's exit code is unreliable: grep CHECKS_OK).
#
# km_postimpl_checks <rptdir> <logfile> <msg logs> <inputs dir> -> number of failed checks; the last line is CHECKS_OK, or
# one CHECKS_FAIL <reason> line per failure:
#   inputs   CHECK_INPUT: the launch-time snapshot of the three km_*.xdc equals the project's imported copies
#   timing   design WNS, WHS, WPWS >= 0, every clock WNS / WHS >= 0; no register without a clock; the four MIG ui clocks and xdma_0_axi_aclk timed
#            check_timing: 0 unconstrained_internal_endpoints, loops, latch_loops, multiple_clock
#   skew     BUS_SKEW: report_bus_skew names at least one constraint, and every one is met
#   loc      PCIE_LOC: one PCIE4* block at PCIE40E4_X1Y2; 8 GT channels (printed)
#   xdc_msgs no [Vivado 12-4739 / 12-180 / 12-508] and no CRITICAL WARNING naming a km_*.xdc in the implementation log
#   calib    SHELL_CDC_APPLIED: 1 - one exception to u_csr/calib_meta_reg, False Path, 4 endpoints, not ignored
#   dqterm   MIG_DQTERM: 352 ports ODT RTT_60 / EQ_LEVEL3 in the port properties and in report_io
#   pblock   KM_PBLOCK: pb_kmer holds kmer_0 with KM_SLR's range and is soft
#   cdc      CDC_OWN_CRITICAL: no Critical report_cdc entry ending in kmer_0 / kbuf_0
#   info     CDC, methodology and utilisation summaries (no pass / fail)

# a build runs a copy of these scripts from <out>/inputs/scripts; the launcher names the core in KM_CORE_DIR
set ::km_core [file normalize [expr {[info exists ::env(KM_CORE_DIR)] && $::env(KM_CORE_DIR) ne "" ? $::env(KM_CORE_DIR) : [file join [file dirname [file normalize [info script]]] .. ..]}]]

# ================================================================ shared with create_project.tcl, build.tcl, elab_ipi.tcl
proc km_read {f} { set fh [open $f r]; set t [read $fh]; close $fh; return $t }

# KM_STUB=1: port stubs instead of the RTL (block-design checks only; the project is marked, build.tcl refuses it)
proc km_stub {} { expr {[info exists ::env(KM_STUB)] && $::env(KM_STUB) eq "1"} }
# {sv files} {verilog wrappers}: km_top's sources are ooc_top.f, the one list its OOC runs use
# <inputs>: a build's snapshot (rtl/, ooc_top.f); without it, the live tree (elab_ipi.tcl)
proc km_sources {{inputs ""}} {
    set c [expr {$inputs eq "" ? $::km_core : [file normalize $inputs]}]
    set list [expr {$inputs eq "" ? "$c/synth/scripts/ooc_top.f" : "$c/ooc_top.f"}]
    set wr [list $c/rtl/km_top_ipi.v $c/rtl/km_buf_ipi.v]
    if {[km_stub]} {
        if {$inputs ne ""} { error "KM_STUB with a snapshot" }
        return [list [list $c/synth/stub/km_top.sv $c/synth/stub/km_buf.sv] $wr]
    }
    set sv {}
    foreach ln [split [km_read $list] "\n"] {
        set f [string trim $ln]
        if {$f eq "" || [string index $f 0] eq "#"} { continue }
        lappend sv [file normalize [file join $c $f]]
    }
    foreach f {km_buf_pkg km_buf_ram km_buf} { lappend sv $c/rtl/$f.sv }
    foreach f [concat $sv $wr] { if {![file exists $f]} { error "source $f missing" } }
    if {[llength [lsort -unique $sv]] != [llength $sv]} { error "duplicate source in {$sv}" }
    return [list $sv $wr]
}

# The open project's RTL is exactly the snapshot's: every HDL file outside the project's own (generated) directory
proc km_rtl_assert {inputs} {
    set prj [file normalize [get_property DIRECTORY [current_project]]]
    set have {}
    foreach f [get_files -of_objects [get_filesets sources_1]] {
        set f [file normalize $f]
        if {[file extension $f] in {.v .sv .vh .svh .vhd} && ![string match $prj/* $f]} { lappend have $f }
    }
    set want [lsort [concat {*}[km_sources $inputs]]]
    if {[lsort $have] ne $want} {
        error "the project's RTL is not the snapshot's: extra {[lmap f $have {expr {$f in $want ? [continue] : $f}}]} missing {[lmap f $want {expr {$f in $have ? [continue] : $f}}]}"
    }
    puts "RTL_REF_OK: [llength $have] RTL files, all in [file normalize $inputs]/rtl"
}

# The engine's SLR (env KM_SLR, default SLR0): pblock range, and SLR crossings of rs_ch0..3. The MIGs are fixed by their IO
# banks: ddr4_0 SLR0, ddr4_1 and ddr4_2 SLR1, ddr4_3 SLR2.
set ::km_slr_facts {
    SLR0 {range CLOCKREGION_X0Y0:CLOCKREGION_X5Y4   crossings {0 1 1 2}}
    SLR2 {range CLOCKREGION_X0Y10:CLOCKREGION_X5Y14 crossings {2 1 1 0}}
}
proc km_slr {} {
    set s SLR0
    if {[info exists ::env(KM_SLR)] && $::env(KM_SLR) ne ""} { set s $::env(KM_SLR) }
    if {![dict exists $::km_slr_facts $s]} { error "KM_SLR '$s' is not one of {[dict keys $::km_slr_facts]}" }
    return $s
}
proc km_slr_fact {slr what} { dict get $::km_slr_facts $slr $what }
# km_floorplan.xdc's text for <slr>: the committed file is SLR0's
proc km_floorplan_text {text slr} {
    set a [km_slr_fact SLR0 range]
    set n [regsub -all -- $a $text [km_slr_fact $slr range] out]
    if {$n != 1} { error "km_floorplan.xdc: $n occurrences of $a (want 1)" }
    return $out
}

# constrs_1 is exactly these files in this order; km_dq_term.xdc last, so its ODT / EQUALIZATION are the ones applied
set ::km_constrs [list BCU1525_DIMM0.xdc BCU1525_DIMM1.xdc BCU1525_DIMM2.xdc BCU1525_DIMM3.xdc \
                       opus_pcie_clk.xdc km_shell_cdc.xdc km_floorplan.xdc km_dq_term.xdc]
proc km_constrs_assert {} {
    set names {}; set odd {}
    foreach f [get_files -of_objects [get_filesets constrs_1]] {
        lappend names [file tail $f]
        if {[get_property PROCESSING_ORDER $f] ne "NORMAL"} { lappend odd "[file tail $f] PROCESSING_ORDER [get_property PROCESSING_ORDER $f]" }
        set want [expr {[file tail $f] eq "km_floorplan.xdc" ? "implementation" : "synthesis implementation"}]
        if {[lsort [get_property USED_IN $f]] ne [lsort $want]} { lappend odd "[file tail $f] USED_IN {[get_property USED_IN $f]}" }
        if {![get_property IS_ENABLED $f]} { lappend odd "[file tail $f] disabled" }
    }
    puts "CONSTRS_1: $names"
    if {[lindex $names end] ne "km_dq_term.xdc"} { error "MIG_DQTERM_ORDER: km_dq_term.xdc is not last in constrs_1 {$names}" }
    if {$names ne $::km_constrs} { error "constrs_1 is {$names}, wanted {$::km_constrs}" }
    if {[llength $odd]} { error "constrs_1: [join $odd {; }]" }
    puts "MIG_DQTERM_ORDER: km_dq_term.xdc last of [llength $names] in constrs_1, after BCU1525_DIMM0..3.xdc"
    puts "CONSTRS_OK: [llength $names] files"
}

# Pins matched by the one set_false_path of <xdc>, evaluated on the open design with the file's own filter text
proc km_calib_pins {xdc} {
    set cmds {}
    foreach ln [split [km_read $xdc] "\n"] { if {![regexp {^\s*(#|$)} $ln]} { lappend cmds [string trim $ln] } }
    if {[llength $cmds] != 1 || ![regexp {^set_false_path -to \[get_pins -hierarchical -filter \{([^{}]+)\}\]$} [lindex $cmds 0] -> flt]} {
        error "$xdc: want exactly one 'set_false_path -to \[get_pins -hierarchical -filter {...}\]', have {$cmds}"
    }
    return [get_pins -quiet -hierarchical -filter $flt]
}
# After synthesis, before the hours of implementation (the synthesised design is open): XDC patterns against the real
# hierarchy, and the DQ-side port properties. Errors on failure.
proc km_post_synth_checks {cdc_xdc} {
    set p [km_calib_pins $cdc_xdc]
    puts "SHELL_CDC_POST_SYNTH: [llength $p] pins {$p}"
    if {[llength $p] != 4} { error "km_shell_cdc.xdc matches [llength $p] pins on the synthesised design (want 4)" }
    foreach c {bd_i/kmer_0 bd_i/kbuf_0} {
        if {[llength [get_cells -quiet $c]] != 1} { error "cell $c not found on the synthesised design" }
    }
    set bad 0
    set ports [km_dq_ports]
    foreach q $ports { if {[get_property ODT $q] ne "RTT_60" || [get_property EQUALIZATION $q] ne "EQ_LEVEL3"} { incr bad } }
    puts "MIG_DQTERM_POST_SYNTH: [llength $ports] ports, $bad not RTT_60 / EQ_LEVEL3"
    if {$bad} { error "MIG_DQTERM_POST_SYNTH: $bad of [llength $ports] DQ-side ports are not RTT_60 / EQ_LEVEL3" }
}

# Every [get_ports / get_pins / get_cells / get_nets / get_clocks ...] in the project's constraint files, evaluated on the open
# synthesised design (km_floorplan.xdc is implementation only, but names a cell): each must match something. XDC takes a bare
# name[3] literally, Tcl would run it as a command: escaped, except inside braces.
proc km_xdc_match {} {
    set tot 0
    foreach f [get_files -of_objects [get_filesets constrs_1]] {
        set ncmd 0; set nq 0; set nobj 0; set bad {}
        foreach ln [split [string map [list "\\\n" " "] [km_read $f]] "\n"] {
            if {[regexp {^\s*(#|$)} $ln]} { continue }
            incr ncmd
            set at 0
            while {[regexp -indices -start $at {\[get_(ports|pins|cells|nets|clocks)\M} $ln m]} {
                set s [lindex $m 0]; set d 0
                for {set e $s} {$e < [string length $ln]} {incr e} {
                    switch -- [string index $ln $e] { "\[" { incr d } "\]" { incr d -1 } }
                    if {$d == 0} { break }
                }
                if {$d != 0} { error "[file tail $f]: unbalanced brackets in: $ln" }
                set q [string range $ln [expr {$s + 1}] [expr {$e - 1}]]
                if {[string first "\{" $q] < 0} { set q [string map {\[ \\[ \] \\]} $q] }
                set n [llength [uplevel #0 $q]]
                incr nq; incr nobj $n
                if {$n == 0} { lappend bad [string trim $ln] }
                set at [expr {$e + 1}]
            }
        }
        puts "XDC_MATCH [file tail $f]: $ncmd commands, $nq object queries, $nobj objects, [llength $bad] unmatched"
        foreach b $bad { puts "XDC_MATCH_BAD [file tail $f]: $b" }
        incr tot [llength $bad]
    }
    if {$tot} { error "XDC_MATCH: $tot constraint queries match nothing on the synthesised design" }
}

# Figures of the synthesised design. Post-synthesis: estimated net delays, no placement; for the budget, not for closure.
proc km_post_synth_reports {rptdir} {
    report_utilization -file $rptdir/synth_utilization.rpt
    report_utilization -hierarchical -hierarchical_depth 5 -file $rptdir/synth_utilization_hier.rpt
    km_util_line "post-synth design" $rptdir/synth_utilization.rpt
    foreach o [get_cells bd_i/* -filter {!IS_PRIMITIVE}] {
        set c [file tail $o]
        report_utilization -cells $o -file $rptdir/synth_utilization_$c.rpt
        km_util_line "post-synth $c" $rptdir/synth_utilization_$c.rpt
    }
    report_timing_summary -max_paths 10 -file $rptdir/synth_timing_summary.rpt
    report_clock_interaction -file $rptdir/synth_clock_interaction.rpt
    foreach c [concat [get_clocks -quiet xdma_0_axi_aclk] [get_clocks -quiet -filter {NAME =~ mmcm_clkout0*}]] {
        set p [get_timing_paths -quiet -setup -max_paths 1 -nworst 1 -to [get_clocks $c]]
        if {[llength $p]} { puts "POST_SYNTH_TIMING $c WNS=[get_property SLACK $p] levels=[get_property LOGIC_LEVELS $p] [get_property STARTPOINT_PIN $p] -> [get_property ENDPOINT_PIN $p]" }
    }
}

# ================================================================ post-route
proc km_say {msg} {
    puts $msg
    if {[info exists ::km_chk_fh]} { puts $::km_chk_fh $msg; flush $::km_chk_fh }
}
proc km_fail {reason} {
    lappend ::km_chk_fails $reason
    km_say "CHECK_FAILED: $reason"
}

# After open_run impl_1, before the reports: the XDMA axi_aclk domain (250 MHz / 4 ns) MUST exist as a timed clock, and
# unconstrained register pins are enumerated (added after the unconstrained-pcie_refclk incident). Exits on failure.
proc postimpl_clock_gate {rptdir} {
    set clk4 [get_clocks -quiet -filter {PERIOD < 4.05 && PERIOD > 3.95}]
    if {[llength $clk4] == 0} {
        puts "FATAL: no 4ns (250MHz) clock found — XDMA clock tree unconstrained"
        exit 1
    }
    puts "CLOCK_GATE_OK: 250MHz clocks: $clk4"
    check_timing -override_defaults no_clock -file $rptdir/check_timing_noclock.rpt
    if {[regexp {There are (\d+) register/latch pins with no clock} [km_read $rptdir/check_timing_noclock.rpt] -> n] && $n > 0} {
        puts "WARNING: $n register/latch pins with no clock (see check_timing_noclock.rpt)"
    }
}

# PCIe block and GT placement (quad 226 / 227 by the board's wiring; build002's silicon-proven site)
proc km_chk_loc {} {
    set cells [get_cells -quiet -hierarchical -filter {REF_NAME =~ PCIE4*}]
    foreach c $cells { km_say "PCIE_LOC: $c -> [get_property LOC $c]" }
    set gts [lsort [get_property LOC [get_cells -quiet -hierarchical -filter {REF_NAME =~ GTYE4_CHANNEL*}]]]
    km_say "GT_LOC: $gts"
    if {[llength $cells] != 1 || [get_property LOC $cells] ne "PCIE40E4_X1Y2"} { km_fail "PCIE_LOC: want one PCIe block at PCIE40E4_X1Y2" }
    if {[llength $gts] != 8} { km_fail "GT_LOC: [llength $gts] GT channels (want 8)" }
}

# Fixed-width table of a report file: the first table whose header line starts with <first> (Position for
# report_exceptions). Column extents come from the dashed line under the header; an entry starts on a line whose first
# column slice is a number, continuation lines (wrapped cells) are appended column by column; the table ends at the
# first blank line after an entry. Returns a list of dicts {column-name text}; ::km_tbl_header(<f>) = header found.
proc km_parse_table {f {first Position}} {
    set lines [split [km_read $f] "\n"]
    set hi -1
    for {set i 0} {$i < [llength $lines]} {incr i} {
        if {[regexp "^${first}\\s" [lindex $lines $i]]} { set hi $i; break }
    }
    set ::km_tbl_header($f) [expr {$hi >= 0}]
    if {$hi < 0} { return [list] }
    set hdr  [lindex $lines $hi]
    set dash [lindex $lines [expr {$hi + 1}]]
    set ext [regexp -all -inline -indices {\-+} $dash]
    set cols {}
    for {set k 0} {$k < [llength $ext]} {incr k} {
        set s [lindex $ext $k 0]
        set e [expr {$k + 1 < [llength $ext] ? [lindex $ext [expr {$k + 1}] 0] - 1 : "end"}]
        lappend cols [list [string trim [string range $hdr $s $e]] $s $e]
    }
    set rows {}
    set cur {}
    foreach ln [lrange $lines [expr {$hi + 2}] end] {
        if {[string trim $ln] eq ""} { if {[llength $cur]} { break } else { continue } }
        set pos [string trim [string range $ln [lindex $cols 0 1] [lindex $cols 0 2]]]
        if {[regexp {^\d+$} $pos]} {
            if {[llength $cur]} { lappend rows $cur }
            set cur [dict create]
            foreach c $cols { dict set cur [lindex $c 0] [string trim [string range $ln [lindex $c 1] [lindex $c 2]]] }
        } elseif {[llength $cur]} {
            foreach c $cols {
                set piece [string trim [string range $ln [lindex $c 1] [lindex $c 2]]]
                if {$piece ne ""} { dict append cur [lindex $c 0] $piece }
            }
        }
    }
    if {[llength $cur]} { lappend rows $cur }
    return $rows
}

# check_timing's counts in a timing summary ("4. checking loops (0)", in the contents and again in the body): these must be 0
proc km_chk_check_timing {text} {
    foreach k {unconstrained_internal_endpoints loops latch_loops multiple_clock} {
        set v {}
        foreach {all x} [regexp -all -inline -line "^\\s*\\d+\\. checking $k \\((\\d+)\\)" $text] { lappend v $x }
        set v [lsort -unique $v]
        if {![llength $v]} { set v unparsed }
        km_say "CHECK_TIMING $k: $v"
        if {$v ne "0"} { km_fail "check_timing $k: $v (want 0)" }
    }
}

# report_bus_skew: the shell's IPs (SmartConnect and MIG clock crossings) always bring set_bus_skew constraints, so a report without one was not
# read. Summary: an entry starts with its Id and Position and ends, some lines later, with Corner, Requirement, Actual, Slack. The second
# part has one "Id: <n>" block with a "Slack (MET)" line for each. Every entry must be found in both parts and be met.
proc km_chk_bus_skew_text {text} {
    set p [string first "\n2. Bus Skew Report Per Constraint\n-" $text]
    set sum [string range $text 0 [expr {$p < 0 ? "end" : $p}]]
    set ids [llength [regexp -all -inline -line {^\d+\s+\d+\s+\S} $sum]]
    set slacks {}
    foreach {all s} [regexp -all -inline -line {\s(?:Slow|Fast)\s+-?[\d.]+\s+-?[\d.]+\s+(-?[\d.]+)\s*$} $sum] { lappend slacks $s }
    set blocks [expr {$p < 0 ? 0 : [llength [regexp -all -inline -line {^Id: \d+\s*$} [string range $text $p end]]]}]
    set met [llength [regexp -all -inline -line {^Slack \(MET\)} $text]]
    set worst [lindex [lsort -real $slacks] 0]
    km_say "BUS_SKEW: $ids constraints, [llength $slacks] slacks, $blocks detail blocks, $met met, worst slack $worst"
    if {$ids == 0} { km_fail "BUS_SKEW: no bus skew constraint in the report"; return }
    if {[llength $slacks] != $ids || $blocks != $ids || $met != $ids} { km_fail "BUS_SKEW: not every constraint has a slack, a detail block and is met ($ids, [llength $slacks], $blocks, $met)" }
    foreach s $slacks { if {$s < 0} { km_fail "BUS_SKEW: slack $s" } }
}
proc km_chk_bus_skew {rptdir} {
    report_bus_skew -file $rptdir/bus_skew.rpt
    km_chk_bus_skew_text [km_read $rptdir/bus_skew.rpt]
}

# A roll implements a copied synthesis: Vivado must not think that it is older than its sources
proc km_roll_fresh {v} { if {$v ne "0"} { error "ROLL_SYNTH: synth_1 NEEDS_REFRESH=$v (want 0): the copied synthesis is not the project's" } }

proc km_chk_timing {rptdir} {
    report_timing_summary -max_paths 10 -file $rptdir/timing_summary.rpt
    set rpt [km_read $rptdir/timing_summary.rpt]
    if {![regexp {WNS\(ns\)[^\n]*\n[ \t]*-[^\n]*\n[ \t]*(\S+)[ \t]+(\S+)[ \t]+\S+[ \t]+\S+[ \t]+(\S+)[ \t]+(\S+)[ \t]+\S+[ \t]+\S+[ \t]+(\S+)} \
            $rpt -> wns tns whs ths wpws]} {
        km_fail "cannot parse the Design Timing Summary of $rptdir/timing_summary.rpt"
        return
    }
    km_say "TIMING_DESIGN WNS=$wns TNS=$tns WHS=$whs THS=$ths WPWS=$wpws"
    foreach {v what} [list $wns WNS $whs WHS $wpws WPWS] {
        if {![string is double -strict $v] || $v < 0} { km_fail "design $what=$v" }
    }
    km_chk_check_timing $rpt
    array unset timed
    # clock objects as returned (Tcl list ops would turn them into names, which bracketed names break)
    foreach c [get_clocks] {
        set ps [get_timing_paths -quiet -setup -max_paths 1 -nworst 1 -to $c]
        set ph [get_timing_paths -quiet -hold  -max_paths 1 -nworst 1 -to $c]
        if {[llength $ps] == 0 && [llength $ph] == 0} { continue }
        set timed($c) 1
        set ws [expr {[llength $ps] ? [get_property SLACK $ps] : "none"}]
        set wh [expr {[llength $ph] ? [get_property SLACK $ph] : "none"}]
        km_say "TIMING $c WNS=$ws WHS=$wh period=[get_property PERIOD $c]"
        if {[string is double -strict $wh] && $wh < 0} { km_fail "clock $c WHS=$wh" }
        if {[string is double -strict $ws] && $ws < 0} {
            km_fail "clock $c WNS=$ws"
            km_say "TIMING_WORST $c [get_property STARTPOINT_PIN $ps] -> [get_property ENDPOINT_PIN $ps]\
 from=[get_property STARTPOINT_CLOCK $ps] levels=[get_property LOGIC_LEVELS $ps] datapath=[get_property DATAPATH_DELAY $ps]"
        }
    }
    set ui [get_clocks -quiet -filter {NAME =~ mmcm_clkout0* && PERIOD > 3.33 && PERIOD < 3.34}]
    set ui_t 0
    foreach c $ui { if {[info exists timed($c)]} { incr ui_t } }
    set ac [get_clocks -quiet xdma_0_axi_aclk]
    km_say "TIMING_KEY ui_clocks={[lsort $ui]} timed=$ui_t aclk={$ac} period=[expr {[llength $ac] ? [get_property PERIOD $ac] : {none}}]"
    if {[llength $ui] != 4 || $ui_t != 4} { km_fail "expected 4 timed mmcm_clkout0* 3.332 ns clocks, have {$ui} ($ui_t timed)" }
    if {[llength $ac] != 1 || ![info exists timed($ac)] || abs([get_property PERIOD $ac] - 4.0) > 0.001} {
        km_fail "xdma_0_axi_aclk missing, untimed or not 4.000 ns"
    }
    check_timing -override_defaults no_clock -file $rptdir/check_timing_noclock.rpt
    set n "unparsed"
    regexp {checking no_clock \((\d+)\)} [km_read $rptdir/check_timing_noclock.rpt] -> n
    km_say "NO_CLOCK_PINS: $n"
    if {$n ne "0"} { km_fail "register/latch pins without a clock: $n (want 0)" }
}

proc km_chk_xdc_msgs {logs} {
    if {[llength $logs] == 0} { km_fail "XDC_MSG: no log given to scan"; return }
    foreach f $logs {
        if {![file exists $f]} { km_fail "XDC_MSG: log $f missing"; continue }
        set bad 0
        foreach ln [split [km_read $f] "\n"] {
            if {[regexp {km_(shell_cdc|dq_term|floorplan)\.xdc} $ln] && [regexp {CRITICAL WARNING|\[Vivado 12-(4739|180|508)\]} $ln]} {
                incr bad
                km_say "XDC_MSG_BAD [string range $ln 0 300]"
            }
        }
        km_say "XDC_MSG $f km_xdc_lines=$bad"
        if {$bad} { km_fail "XDC_MSG: $bad message(s) naming a km_*.xdc in $f" }
    }
}

# km_shell_cdc.xdc's one exception, counted positively: 4 pins by the file's own pattern; one entry in exceptions.rpt with
# an empty status; False Path with 4 endpoints and To % > 0 at that Position in the coverage report; not ignored.
proc km_chk_calib {rptdir} {
    report_exceptions           -file $rptdir/exceptions.rpt
    report_exceptions -ignored  -file $rptdir/exceptions_ignored.rpt
    report_exceptions -coverage -file $rptdir/exceptions_coverage.rpt
    set all [km_parse_table $rptdir/exceptions.rpt]
    set cov [km_parse_table $rptdir/exceptions_coverage.rpt]
    set ign [km_parse_table $rptdir/exceptions_ignored.rpt]
    km_say "EXC_REPORT entries=[llength $all] coverage_entries=[llength $cov] ignored_entries=[llength $ign]"
    # the shell's IP constraints always contribute entries to each report: an unparsed file must not pass as "nothing there"
    if {[llength $all] == 0 || [llength $cov] == 0 || [llength $ign] == 0} { km_fail "a report_exceptions table was not parsed"; return }
    set n [llength [km_calib_pins $::km_chk_in(km_shell_cdc.xdc)]]
    set mine 0; set napp 0
    foreach r $all {
        if {![string match *u_csr/calib_meta_reg* [dict get $r To]]} { continue }
        incr mine
        set pos [dict get $r Position]
        set ctype ""; set ctp ""; set ep ""
        foreach c $cov { if {[dict get $c Position] eq $pos} { set ctype [dict get $c Type]; set ctp [dict get $c {To (%)}]; set ep [dict get $c Endpoints] } }
        km_say "SHELL_CDC_EXCEPTION position=$pos type={$ctype} status={[dict get $r Status]} endpoints=$ep to%=$ctp to={[dict get $r To]}"
        if {[dict get $r Status] eq "" && $ctype eq "False Path" && $ep eq "4" && [string is double -strict $ctp] && $ctp > 0} { incr napp }
    }
    foreach r $ign { if {[string match *calib_meta* [dict get $r To]]} { km_fail "calib false path ignored: [dict get $r Status]" } }
    km_say "SHELL_CDC_APPLIED: $napp (pins matched $n)"
    if {$n != 4 || $mine != 1 || $napp != 1} { km_fail "calib false path: $n pins (want 4), $mine entries, $napp applied with 4 endpoints (want 1 and 1)" }
}

# report_io "IO Assignments by Package Pin": {signal name -> {column -> text}}, columns named by the header row
proc km_parse_report_io {f} {
    set hdr {}
    set rows [dict create]
    foreach ln [split [km_read $f] "\n"] {
        if {![string match "|*" $ln]} { continue }
        set cells [lmap x [lrange [split $ln |] 1 end-1] {string trim $x}]
        if {[lindex $cells 0] eq "Pin Number"} { set hdr $cells; continue }
        if {$hdr eq "" || [llength $cells] != [llength $hdr]} { continue }
        set d [dict create]
        foreach h $hdr x $cells { dict set d $h $x }
        if {[dict get $d "Signal Name"] ne ""} { dict set rows [dict get $d "Signal Name"] $d }
    }
    foreach h {"Pin Number" "Signal Name" "Input Termination" "Equalization"} {
        if {[lsearch -exact $hdr $h] < 0} { error "report_io $f: no '$h' column (header {$hdr})" }
    }
    return $rows
}
# The DQ-side ports (km_dq_term.xdc's patterns), per channel 64 dq, 8 dqs_t, 8 dqs_c, 8 dm_n; errors on any other count
proc km_dq_ports {} {
    set ports [get_ports -quiet {C*_DDR4_0_dq[*] C*_DDR4_0_dqs_t[*] C*_DDR4_0_dqs_c[*] C*_DDR4_0_dm_n[*]}]
    set cnt [dict create]
    foreach p $ports {
        if {![regexp {^C([0-3])_DDR4_0_(dq|dqs_t|dqs_c|dm_n)\[\d+\]$} [get_property NAME $p] -> ch k]} { error "unexpected port [get_property NAME $p]" }
        dict incr cnt "$ch $k"
    }
    foreach ch {0 1 2 3} {
        foreach {k want} {dq 64 dqs_t 8 dqs_c 8 dm_n 8} {
            set n [expr {[dict exists $cnt "$ch $k"] ? [dict get $cnt "$ch $k"] : 0}]
            if {$n != $want} { error "channel $ch: $n $k ports (want $want)" }
        }
    }
    return $ports
}
# report_io leaves 'Input Termination' empty on the differential dqs_t / dqs_c: there the ODT property decides
proc km_chk_dqterm {rptdir} {
    report_io -file $rptdir/io.rpt
    set ports [km_dq_ports]
    set io [km_parse_report_io $rptdir/io.rpt]
    set nbad 0
    foreach p $ports {
        set n [get_property NAME $p]
        set odt [get_property ODT $p]; set eq [get_property EQUALIZATION $p]
        set it "?"; set req "?"
        if {[dict exists $io $n]} { set it [dict get $io $n "Input Termination"]; set req [dict get $io $n "Equalization"] }
        if {$odt eq "RTT_60" && $eq eq "EQ_LEVEL3" && $req eq "EQ_LEVEL3" && ($it eq "60 Ohm" || ($it eq "" && [string match *_dqs_* $n]))} { continue }
        incr nbad
        if {$nbad <= 12} { km_say "MIG_DQTERM_BAD $n: Input Termination='$it' Equalization=$req ODT=$odt EQUALIZATION=$eq" }
    }
    if {$nbad == 0} {
        km_say "MIG_DQTERM: 4 channels [llength $ports] ports OK (RTT_60 / 60 Ohm, EQ_LEVEL3; $rptdir/io.rpt)"
    } else {
        km_say "MIG_DQTERM: FAIL $nbad of [llength $ports] ports not RTT_60 / 60 Ohm / EQ_LEVEL3"
        km_fail "MIG_DQTERM: $nbad of [llength $ports] DQ-side ports wrong: this bitstream must not be used"
    }
}

proc km_chk_pblock {} {
    set slr [km_slr]
    set pb [get_pblocks -quiet pb_kmer]
    if {[llength $pb] != 1} { km_fail "KM_PBLOCK: pb_kmer not found"; return }
    set cells [get_cells -quiet -of_objects $pb]
    set gr [get_property GRID_RANGES $pb]
    km_say "KM_PBLOCK: KM_SLR=$slr cells={$cells} range={$gr} soft=[get_property -quiet IS_SOFT $pb] all_pblocks={[get_pblocks]}"
    if {![string is true -strict [get_property -quiet IS_SOFT $pb]]} { km_fail "KM_PBLOCK: IS_SOFT is '[get_property -quiet IS_SOFT $pb]', want 1" }
    if {$cells ne "bd_i/kmer_0"} { km_fail "KM_PBLOCK: cells {$cells}, want bd_i/kmer_0 alone" }
    # GRID_RANGES may be given back as CLOCKREGION_X0Y0:CLOCKREGION_X5Y4 or in the short form CLOCKREGION_X0Y0:X5Y4
    set norm [string map {CLOCKREGION_ {}} $gr]
    if {$norm ne [string map {CLOCKREGION_ {}} [km_slr_fact $slr range]]} { km_fail "KM_PBLOCK: range {$gr}, want [km_slr_fact $slr range]" }
}

proc km_util_line {tag rpt} {
    set t [km_read $rpt]
    set v {}
    foreach {k pat} {LUT {CLB LUTs\*?} FF {CLB Registers} BRAM {Block RAM Tile} URAM {URAM} DSP {DSPs}} {
        if {[regexp -line "^\\|\\s*${pat}\\s*\\|\\s*(\[0-9.\]+)\\s*\\|" $t -> n]} { lappend v "$k=$n" } else { lappend v "$k=?" }
    }
    km_say "UTIL $tag [join $v { }]"
}
# Critical entries of a report_cdc -details file whose destination matches one of <pats>. One table per clock pair; column
# extents from the dashed line under each "Row  ID" header. Errors when no row parses.
proc km_cdc_critical {f pats} {
    set lines [split [km_read $f] "\n"]
    set c {}; set rows 0; set hits {}
    for {set i 0} {$i < [llength $lines]} {incr i} {
        set ln [lindex $lines $i]
        if {[regexp {^Row\s+ID\s} $ln]} {
            set c {}
            foreach x [regexp -all -inline -indices {\-+} [lindex $lines [incr i]]] { dict set c [string trim [string range $ln {*}$x]] $x }
            foreach k {Severity "Destination (To)"} { if {![dict exists $c $k]} { error "$f: no '$k' column in: $ln" } }
            continue
        }
        if {$c eq "" || ![regexp {^\s*\d+\s+CDC-\d+\s} $ln]} { continue }
        incr rows
        if {[string trim [string range $ln {*}[dict get $c Severity]]] ne "Critical"} { continue }
        set to [string trim [string range $ln {*}[dict get $c "Destination (To)"]]]
        foreach p $pats { if {[string match $p $to]} { lappend hits [regsub -all {\s+} [string trim $ln] " "]; break } }
    }
    if {$rows == 0} { error "$f: no CDC row parsed" }
    return $hits
}
# kmer_0 and kbuf_0 are one clock domain; their one crossing (calib) is a 2-FF synchroniser, which is not Critical
proc km_chk_cdc {rptdir} {
    report_cdc -details -file $rptdir/cdc_details.rpt
    set h [km_cdc_critical $rptdir/cdc_details.rpt {bd_i/kmer_0/* bd_i/kbuf_0/*}]
    km_say "CDC_OWN_CRITICAL: [llength $h]"
    foreach x [lrange $h 0 11] { km_say "CDC_OWN_BAD $x" }
    if {[llength $h]} { km_fail "CDC: [llength $h] Critical crossings end in kmer_0 / kbuf_0" }
}
proc km_chk_info {rptdir} {
    foreach {all id sev cnt desc} [regexp -all -inline -line {^(CDC-\d+)\s+(Critical|Warning|Info)\s+(\d+)\s+(.*?)\s*$} [km_read $rptdir/cdc_details.rpt]] {
        km_say "CDC_REPORT $id $sev $cnt $desc"
    }
    report_utilization -file $rptdir/utilization.rpt
    km_util_line design $rptdir/utilization.rpt
    foreach c {kmer_0 kbuf_0 host_smc smc_ch0 smc_ch1 smc_ch2 smc_ch3} {
        set o [get_cells -quiet bd_i/$c]
        if {[llength $o] != 1} { km_fail "cell bd_i/$c not found"; continue }
        report_utilization -cells $o -file $rptdir/utilization_$c.rpt
        km_util_line $c $rptdir/utilization_$c.rpt
    }
    report_methodology -file $rptdir/methodology.rpt
    foreach {all rule sev desc n} [regexp -all -inline -line {^\|\s*([A-Za-z]+(?:-[A-Za-z]+)*-\d+)\s*\|\s*([^|]+?)\s*\|\s*([^|]+?)\s*\|\s*(\d+)\s*\|\s*$} [km_read $rptdir/methodology.rpt]] {
        km_say "METH $rule $sev $n $desc"
    }
}

# <inputs> is the snapshot launch_build.sh took of synth/constraints/km_*.xdc; the project's imported copies must equal it
# (km_floorplan.xdc: after the KM_SLR substitution).
proc km_chk_inputs {inputs} {
    array unset ::km_chk_in
    set imp [file join [file dirname [file normalize $inputs]] proj kmer.srcs constrs_1 imports inputs]
    foreach f {km_shell_cdc.xdc km_floorplan.xdc km_dq_term.xdc} {
        set p [file join $inputs $f]; set q [file join $imp $f]
        foreach x [list $p $q] { if {![file exists $x]} { km_fail "CHECK_INPUT: $x missing"; return 0 } }
        set want [km_read $p]
        if {$f eq "km_floorplan.xdc"} { set want [km_floorplan_text $want [km_slr]] }
        set same [expr {$want eq [km_read $q]}]
        km_say "CHECK_INPUT $f sha256=[lindex [exec sha256sum $p] 0] imported copy [expr {$same ? {same} : {DIFFERS}}]"
        if {!$same} { km_fail "the project's imported $f differs from the launch-time snapshot" }
        set ::km_chk_in($f) $p
    }
    return 1
}

proc km_postimpl_checks {rptdir logfile msglogs inputs} {
    file mkdir $rptdir
    set ::km_chk_fails {}
    set ::km_chk_fh [open $logfile w]
    set head  [exec git -C $::km_core rev-parse --short=8 HEAD]
    set dirty [llength [lsearch -all -inline -not [split [exec git -C $::km_core status --porcelain -- rtl synth/scripts synth/constraints] "\n"] {}]]
    km_say "# kmer postimpl_checks [clock format [clock seconds] -format %Y-%m-%dT%H:%M:%S%z] host=[info hostname]\
 [version -short] design=[get_property NAME [current_design]] HEAD=$head dirty=$dirty KM_SLR=[km_slr]"
    if {[km_chk_inputs $inputs]} {
        foreach step {{km_chk_timing $rptdir} {km_chk_bus_skew $rptdir} km_chk_loc {km_chk_xdc_msgs $msglogs} {km_chk_calib $rptdir}
                      {km_chk_dqterm $rptdir} km_chk_pblock {km_chk_cdc $rptdir} {km_chk_info $rptdir}} {
            if {[catch {eval $step} err]} { km_fail "[lindex $step 0] raised: $err" }
        }
    }
    set nf [llength $::km_chk_fails]
    if {$nf == 0} { km_say "CHECKS_OK" } else { foreach r $::km_chk_fails { km_say "CHECKS_FAIL $r" } }
    close $::km_chk_fh
    unset ::km_chk_fh
    return $nf
}

# ================================================================ standalone
if {![info exists ::KM_CHECKS_LIB]} {
    if {[llength $argv] != 5} { puts "FATAL: usage: postimpl_checks.tcl <routed.dcp> <rptdir> <logfile> <inputs dir> <impl_1/runme.log>"; exit 1 }
    open_checkpoint [lindex $argv 0]
    if {[km_postimpl_checks [file normalize [lindex $argv 1]] [lindex $argv 2] [lrange $argv 4 end] [file normalize [lindex $argv 3]]] != 0} { exit 1 }
    exit 0
}
