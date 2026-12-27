# SPDX-License-Identifier: Apache-2.0
# Provenance: derived 2026-12-16 from cores/regex100g/synth/scripts/ooc.tcl (same interface and flow). Added for kmer
#   Gate 1 Task 12: report_ram_utilization (post-route), hierarchical utilisation, source sha256 and git HEAD/dirty in
#   the log, Fmax = 1000/(period - WNS), set_param general.maxThreads 8 default, and a nonzero exit (OOC FAILED) on any
#   CRITICAL WARNING or ERROR, Synth 8-6859 (multi-driven net) included.
# kmer — out-of-context synthesis (+ place and route) of one block.
#   vivado -mode batch -nojournal -source ooc.tcl -tclargs <top> <file list> <period ns> <out dir> [impl 0|1] [jobs] [root] [start_dcp] [directive]
# Checkpoint-start mode (fix round 1): with [start_dcp] (a post_synth.dcp of another out dir) the sources and synthesis
#   are skipped, the checkpoint (and its sha256) is the starting point and place_design runs with -directive [directive]
#   (a name from `place_design -help` of Vivado 2024.2, e.g. Explore). The period must equal the checkpoint's.
# summary.txt line 1 is the status: DONE (messages clean, setup WNS >= 0, internal reg-to-reg hold >= 0, WPWS >= 0),
#   TIMING_NOT_MET (clean messages, one of those negative), FAILED (CRITICAL WARNING/ERROR, empty WNS, unreadable WPWS).
#   Port-path hold (zero input-delay artefact in OOC) is reported but NOT gated. Fmax only for DONE with impl=1.
# <file list>: one SystemVerilog file per line, '#' comments; relative paths are relative to <root> (default: the
#   core directory cores/kmer, two levels above this script), absolute paths are used as they are.
# Part xcvu9p-fsgd2104-2L-e. One clock `clk` at <period>, all other ports with zero input/output delay.
# Realistic-clock options (Gate 2 Task 6, carry I1), environment, all unset = Gate 1's flow unchanged:
#   OOC_CLK_SRC=<clock buffer site>  HD.CLK_SRC of port clk: insertion delay and skew are estimated from that site. Port delays
#     are then given relative to the clock pin of one register of the design (-reference_pin): a zero delay relative to the port
#     would charge every output path the whole insertion delay (seen -2.5 ns on km_buf), which no real neighbour does. Port-path
#     hold (never gated) is a false path, so the router does not spend detours on it. Timing 38-242 must not be in the log.
#   OOC_SETUP_UNC=<ns>               set_clock_uncertainty -setup, added to the tool's own jitter
#   OOC_PBLOCK=X0Y0:X5Y4             the whole design in one soft pblock of that clock-region range (soft, as km_floorplan.xdc);
#     the summary counts the cells placed outside it
# Launcher: synth/ooc.sh (which also greps the log). Figures from this run are "post-route OOC" (impl=1).
if {[llength $argv] < 4} {
  puts "usage: ooc.tcl <top> <file list> <period ns> <out dir> \[impl 0|1\] \[jobs\] \[root\]"
  exit 2
}
set top    [lindex $argv 0]
set flist  [file normalize [lindex $argv 1]]
set period [lindex $argv 2]
set out    [file normalize [lindex $argv 3]]
set impl   [expr {[llength $argv] > 4 ? [lindex $argv 4] : 1}]
set jobs   [expr {[llength $argv] > 5 ? [lindex $argv 5] : 8}]
set start_dcp  [expr {[llength $argv] > 7 ? [lindex $argv 7] : ""}]
set directive  [expr {[llength $argv] > 8 ? [lindex $argv 8] : ""}]
set subdir     [expr {[llength $argv] > 9 ? [lindex $argv 9] : ""}]
if {$start_dcp ne "" && !$impl} { puts "ERROR: OOC: checkpoint start needs impl=1"; exit 2 }
set root   [expr {[llength $argv] > 6 ? [file normalize [lindex $argv 6]] : [file normalize [file join [file dirname [info script]] .. ..]]}]
set part   xcvu9p-fsgd2104-2L-e
file mkdir $out
set_param general.maxThreads $jobs
set t_start [clock seconds]
puts "OOC START [clock format $t_start -format %Y-%m-%dT%H:%M:%S%z] top $top part $part period $period impl $impl jobs $jobs vivado [version -short]"

# ---- provenance: git HEAD / dirty, sha256 of every source
if {![catch {exec git -C $root rev-parse HEAD} head]} {
  catch {exec git -C $root status --porcelain -- rtl synth} dirty
  set ndirty [llength [split [string trim $dirty] "\n"]]
  if {[string trim $dirty] eq ""} { set ndirty 0 }
  puts "OOC GIT HEAD $head dirty_files(rtl,synth) $ndirty"
} else {
  puts "OOC GIT HEAD unknown"
}

# synth_design and open_checkpoint reset Vivado's own counter when they start (see elab.tcl); the run's log is not reset, so
# it is counted too and the larger figure is used.
proc msg_counts {} {
  global out
  set res {}
  set txt ""
  catch { set fh [open $out/vivado.log r]; set txt [read $fh]; close $fh }
  foreach sev {{CRITICAL WARNING} ERROR} {
    lappend res [expr {max([get_msg_config -count -severity $sev], [regexp -all -line "^$sev: \\\[" $txt])}]
  }
  return $res
}
proc env_opt {name} { expr {[info exists ::env($name)] ? [string trim $::env($name)] : ""} }
set clk_src   [env_opt OOC_CLK_SRC]
set setup_unc [env_opt OOC_SETUP_UNC]
set pblock    [env_opt OOC_PBLOCK]
puts "OOC OPTIONS clk_src '$clk_src' setup_unc '$setup_unc' pblock '$pblock'"
# the options that need the synthesised netlist; run after synthesis and again on a checkpoint start (idempotent)
proc apply_clock_options {} {
  global clk_src setup_unc pblock
  set have [get_property HD.CLK_SRC [get_ports clk]]
  if {$have ne "" && $have ne $clk_src} { error "checkpoint carries HD.CLK_SRC $have, OOC_CLK_SRC is '$clk_src'" }
  if {$clk_src ne ""} {
    if {[llength [get_sites -quiet $clk_src]] != 1} { error "no site $clk_src" }
    set_property HD.CLK_SRC $clk_src [get_ports clk]
    set ffs [get_cells -quiet u_rst_ctl/root_q_reg]
    if {[llength $ffs] == 0} { set ffs [lsort [get_cells -hierarchical -filter {REF_NAME == FDRE}]] }
    set ref [get_pins [lindex $ffs 0]/C]
    set_input_delay  -clock clk -reference_pin $ref 0 [get_ports -filter {DIRECTION == IN && NAME != clk}]
    set_output_delay -clock clk -reference_pin $ref 0 [get_ports -filter {DIRECTION == OUT}]
    set_false_path -hold -from [get_ports -filter {DIRECTION == IN && NAME != clk}]
    set_false_path -hold -to   [get_ports -filter {DIRECTION == OUT}]
    puts "OOC CLK_SRC [get_property HD.CLK_SRC [get_ports clk]] region [get_clock_regions -of_objects [get_sites $clk_src]] slr [get_slrs -of_objects [get_sites $clk_src]] port delays relative to $ref"
  }
  if {$setup_unc ne ""} {
    set_clock_uncertainty -setup $setup_unc [get_clocks clk]
    puts "OOC SETUP_UNC $setup_unc"
  }
  if {$pblock ne "" && [llength [get_pblocks -quiet pb_ooc]] == 0} {
    if {![regexp {^(X\d+Y\d+):(X\d+Y\d+)$} $pblock -> a b]} { error "OOC_PBLOCK '$pblock' is not X<a>Y<b>:X<c>Y<d>" }
    create_pblock pb_ooc
    add_cells_to_pblock [get_pblocks pb_ooc] -top
    resize_pblock [get_pblocks pb_ooc] -add "CLOCKREGION_$a:CLOCKREGION_$b"
    set_property IS_SOFT TRUE [get_pblocks pb_ooc]
  }
  if {$pblock ne ""} { puts "OOC PBLOCK [get_property GRID_RANGES [get_pblocks pb_ooc]] soft [get_property IS_SOFT [get_pblocks pb_ooc]]" }
}
# summary lines of the options, read back from the design; "" when no option is set
proc clock_option_lines {} {
  global clk_src setup_unc pblock impl
  set l {}
  if {$clk_src eq "" && $setup_unc eq "" && $pblock eq ""} { return $l }
  lappend l "options clk_src [get_property HD.CLK_SRC [get_ports clk]] setup_unc $setup_unc pblock $pblock"
  set regs [all_registers -clock_pins]
  foreach {n args} [list reg2reg [list -from $regs -to [all_registers -data_pins]] \
                         port_in [list -from [get_ports -filter {DIRECTION == IN && NAME != clk}]] \
                         port_out [list -to [get_ports -filter {DIRECTION == OUT}]]] {
    lappend l "setup $n worst slack [slack_of [get_timing_paths -setup -max_paths 1 -nworst 1 {*}$args]]"
  }
  if {$impl} {
    # clock region Y0-4 = SLR0, Y5-9 = SLR1, Y10-14 = SLR2 (km_floorplan.xdc)
    set box {}
    if {$pblock ne ""} { regexp {^X(\d+)Y(\d+):X(\d+)Y(\d+)$} $pblock -> x0 y0 x1 y1; set box 1 }
    set outside 0; set nosite 0
    foreach s {0 1 2} { set bys($s) 0 }
    foreach r [get_property CLOCK_REGION [get_sites -of_objects [get_cells -hierarchical -filter {IS_PRIMITIVE && LOC != ""}]]] {
      if {![regexp {^X(\d+)Y(\d+)$} $r -> x y]} { incr nosite; continue }
      incr bys([expr {$y / 5}])
      if {$box ne "" && ($x < $x0 || $x > $x1 || $y < $y0 || $y > $y1)} { incr outside }
    }
    lappend l "sites used: SLR0 $bys(0) SLR1 $bys(1) SLR2 $bys(2) (no clock region: $nosite)"
    if {$box ne ""} { lappend l "sites used outside the pblock: $outside" }
  }
  return $l
}
# worst slack of a path list, "" when empty
proc slack_of {paths} {
  set p [lindex $paths 0]
  if {$p eq ""} { return "" }
  return [get_property SLACK $p]
}
# WPWS from report_timing_summary's design timing summary row
proc wpws {} {
  set txt [report_timing_summary -return_string -max_paths 1]
  set lines [split $txt "\n"]
  for {set i 0} {$i < [llength $lines]} {incr i} {
    if {[string first "WPWS(ns)" [lindex $lines $i]] >= 0} {
      set row [lindex $lines [expr {$i + 2}]]
      return [lindex [regexp -all -inline {\S+} $row] 8]
    }
  }
  return ""
}
proc is_num {x} { return [string is double -strict $x] }
proc write_summary {status why} {
  global out top part period impl t_start wns whs_int whs_port wpws_v ncw ner start_dcp directive subdir opt_lines
  set fh [open $out/summary.txt w]
  puts $fh "status $status"
  puts $fh "top $top part $part period $period impl $impl[expr {$start_dcp ne {} ? " start_dcp $start_dcp directive $directive subdirective $subdir" : {}}]"
  puts $fh "why: $why"
  set stage [expr {$impl ? "route (post-route OOC)" : "synth (post-synth OOC, unplaced)"}]
  puts $fh "stage $stage WNS $wns WHS_internal_reg2reg $whs_int WHS_port(not gated) $whs_port WPWS $wpws_v"
  if {$status eq "DONE" && $impl && [is_num $wns] && ($period - $wns) > 0} {
    puts $fh [format "Fmax %.1f MHz (1000/(period - WNS), post-route OOC; extrapolation, quote with WPWS >= 0)" [expr {1000.0 / ($period - $wns)}]]
  } else {
    puts $fh "Fmax n/a"
  }
  puts $fh "critical_warnings $ncw errors $ner"
  foreach l $opt_lines { puts $fh $l }
  puts $fh "started [clock format $t_start -format %Y-%m-%dT%H:%M:%S%z] finished [clock format [clock seconds] -format %Y-%m-%dT%H:%M:%S%z]"
  set rep [expr {$impl ? "route" : "synth"}]
  puts $fh "---- utilisation rows ($rep)"
  catch {
    set tfh [open $out/${rep}_utilization.rpt r]
    set txt [read $tfh]; close $tfh
    set seen {}
    foreach l [split $txt "\n"] {
      if {[regexp {^\| (CLB LUTs|CLB Registers|Block RAM Tile|URAM|DSPs) } $l] && [lsearch -exact $seen [lindex [split $l |] 1]] < 0} {
        lappend seen [lindex [split $l |] 1]; puts $fh $l
      }
    }
  }
  puts $fh "---- report_ram_utilization ($rep)"
  catch {
    set tfh [open $out/${rep}_ram_utilization.rpt r]
    set txt [read $tfh]; close $tfh
    puts $fh [string range $txt [string last "1. Summary" $txt] end]
  }
  close $fh
}
proc finish_timing {} {
  global wns whs_int whs_port wpws_v opt_lines
  set wns [slack_of [get_timing_paths -max_paths 1 -nworst 1 -setup]]
  # the reg-to-reg hold query over a large design raises Vivado 12-4439 (a performance note on the size of the collection,
  # issued as CRITICAL WARNING). It comes from this query, not from the design: demote that one id around the query only
  # and restore the default severity straight after, so every other message keeps the gate.
  set_msg_config -id {Vivado 12-4439} -severity {CRITICAL WARNING} -new_severity WARNING
  if {[catch {set whs_int [slack_of [get_timing_paths -max_paths 1 -nworst 1 -hold -from [all_registers -clock_pins] -to [all_registers -data_pins]]]}]} { set whs_int "" }
  set opt_lines [clock_option_lines]
  set_msg_config -id {Vivado 12-4439} -severity WARNING -new_severity {CRITICAL WARNING}
  set whs_port [slack_of [get_timing_paths -max_paths 1 -nworst 1 -hold]]
  set wpws_v [wpws]
}
set opt_lines {}; set wns ""; set whs_int ""; set whs_port ""; set wpws_v ""; set ncw 0; set ner 0

if {$start_dcp eq ""} {
# ---- sources
set files {}
set fh [open $flist r]
foreach line [split [read $fh] "\n"] {
  set f [string trim $line]
  if {$f eq "" || [string index $f 0] eq "#"} continue
  if {[file pathtype $f] ne "absolute"} { set f [file normalize [file join $root $f]] }
  lappend files $f
}
close $fh
if {[llength $files] == 0} { puts "ERROR: OOC: empty file list $flist"; exit 2 }
foreach f $files {
  if {![file exists $f]} { puts "ERROR: OOC: missing source $f"; exit 2 }
  if {[catch {exec sha256sum $f} sha]} { set sha "sha256sum failed: $sha" }
  puts "OOC SHA256 $sha"
  puts "read_verilog -sv $f"
  read_verilog -sv $f
}

# ---- clock (read before synthesis so it is timing-driven)
set xdc $out/ooc_clk.xdc
set fh [open $xdc w]
puts $fh "create_clock -period $period -name clk \[get_ports clk\]"
puts $fh "set_input_delay -clock clk 0 \[get_ports -filter {DIRECTION == IN && NAME != clk}\]"
puts $fh "set_output_delay -clock clk 0 \[get_ports -filter {DIRECTION == OUT}\]"
if {$clk_src ne ""}   { puts $fh "set_property HD.CLK_SRC $clk_src \[get_ports clk\]" }
if {$setup_unc ne ""} { puts $fh "set_clock_uncertainty -setup $setup_unc \[get_clocks clk\]" }
close $fh
read_xdc -mode out_of_context $xdc


# ---- synthesis
synth_design -mode out_of_context -part $part -top $top -flatten_hierarchy rebuilt
apply_clock_options
write_checkpoint -force $out/post_synth.dcp
report_timing_summary -max_paths 20 -file $out/synth_timing_summary.rpt
report_utilization -file $out/synth_utilization.rpt
report_utilization -hierarchical -file $out/synth_utilization_hier.rpt
report_ram_utilization -file $out/synth_ram_utilization.rpt
report_methodology -file $out/synth_methodology.rpt
lassign [msg_counts] ncw ner
puts "OOC MSGS after synth: critical_warnings=$ncw errors=$ner"
if {$ncw != 0 || $ner != 0} {
  finish_timing
  write_summary FAILED "synthesis issued $ncw CRITICAL WARNING and $ner ERROR messages (Synth 8-6859 = multi-driven net); implementation skipped"
  puts "OOC FAILED $top: synthesis messages"
  puts "ERROR: OOC FAILED: synthesis has $ncw CRITICAL WARNING / $ner ERROR messages (see vivado.log)"
  exit 1
}

} else {
  # checkpoint start: sources and synthesis are skipped
  if {[catch {exec sha256sum $start_dcp} sha]} { set sha "sha256sum failed: $sha" }
  puts "OOC START_DCP $sha"
  open_checkpoint $start_dcp
  lassign [msg_counts] ncw ner
  # the period of the request must equal the checkpoint's clk period (policy: refuse, never silently re-time)
  set ckper [get_property PERIOD [get_clocks clk]]
  puts "OOC CKPT_CLK_PERIOD $ckper requested $period"
  if {$ckper eq "" || abs($ckper - $period) > 1e-6} {
    write_summary FAILED "period mismatch: checkpoint clk period '$ckper' ns, requested $period ns (checkpoint start never re-times)"
    puts "ERROR: OOC FAILED: period mismatch checkpoint $ckper vs requested $period"
    exit 1
  }
  apply_clock_options
}

# ---- implementation (OOC place and route: a realistic Fmax for the block)
if {$impl} {
  opt_design
  set pd {}
  if {$directive ne ""} { lappend pd -directive $directive }
  if {$subdir ne ""} { lappend pd -subdirective $subdir }
  puts "OOC place_design $pd"
  place_design {*}$pd
  phys_opt_design
  route_design
  # optional post-route physical optimisation when timing is not met (env OOC_POST_PHYSOPT=<phys_opt directive>)
  if {[info exists ::env(OOC_POST_PHYSOPT)] && $::env(OOC_POST_PHYSOPT) ne ""} {
    set w0 [slack_of [get_timing_paths -max_paths 1 -nworst 1 -setup]]
    puts "OOC post-route WNS before phys_opt: $w0"
    if {[is_num $w0] && $w0 < 0} {
      phys_opt_design -directive $::env(OOC_POST_PHYSOPT)
      puts "OOC post-route phys_opt_design -directive $::env(OOC_POST_PHYSOPT) done"
    }
  }
  write_checkpoint -force $out/post_route.dcp
  report_timing_summary -max_paths 20 -file $out/route_timing_summary.rpt
  report_utilization -file $out/route_utilization.rpt
  report_utilization -hierarchical -file $out/route_utilization_hier.rpt
  report_ram_utilization -file $out/route_ram_utilization.rpt
  report_methodology -file $out/route_methodology.rpt
}
lassign [msg_counts] ncw ner
finish_timing
# With OOC_CLK_SRC the clock net itself stays unrouted and its delays are estimates. The gated figures are those of this
# session, whose estimate the placer and router optimised for (km_top: source clock delay 3.8-4.1 ns). A reopened
# checkpoint is estimated differently: km_buf keeps 3.3-3.9 ns with other per-region values (WNS +0.208 against +0.115),
# km_top falls to 0.02-0.03 ns, an ideal clock in effect. So the reopened line is printed for the record only, with
# the worst path's source clock delay, and a post_route.dcp opened later does not show the gated figures.
if {$impl && $clk_src ne ""} {
  close_design
  open_checkpoint $out/post_route.dcp
  report_timing_summary -max_paths 20 -file $out/route_reopened_timing_summary.rpt
  set fh [open $out/route_reopened_timing_summary.rpt r]; set lines [split [read $fh] "\n"]; close $fh
  set scd [get_property STARTPOINT_CLOCK_DELAY [get_timing_paths -setup -max_paths 1]]
  for {set i 0} {$i < [llength $lines]} {incr i} {
    if {[string first "WPWS(ns)" [lindex $lines $i]] >= 0} {
      lassign [regexp -all -inline {\S+} [lindex $lines [expr {$i + 2}]]] a b c d e f g h k
      lappend opt_lines "reopened checkpoint (not gated): WNS $a TNS $b setup-failing $c WHS $e THS $f hold-failing $g WPWS $k; worst path source clock delay $scd"
      break
    }
  }
}

# ---- status
set why "clean messages, WNS $wns, internal WHS $whs_int, WPWS $wpws_v"
if {![is_num $whs_int]} { append why " (internal hold n/a: no reg-to-reg paths, allowed by OOC_NO_REG2REG_OK=1)" }
if {$ncw != 0 || $ner != 0} {
  set status FAILED; set why "$ncw CRITICAL WARNING and $ner ERROR messages (Synth 8-6859 = multi-driven net)"
} elseif {![is_num $wns]} {
  set status FAILED; set why "no setup timing result (WNS empty)"
} elseif {![is_num $whs_int] && !([info exists ::env(OOC_NO_REG2REG_OK)] && $::env(OOC_NO_REG2REG_OK) eq "1")} {
  set status FAILED; set why "no internal reg-to-reg hold result ('$whs_int'); if the design has no reg-to-reg paths set OOC_NO_REG2REG_OK=1"
} elseif {![is_num $wpws_v]} {
  set status FAILED; set why "WPWS unreadable ($wpws_v)"
} elseif {$wns < 0 || ([is_num $whs_int] && $whs_int < 0) || $wpws_v < 0} {
  set status TIMING_NOT_MET; set why "WNS $wns, internal reg2reg WHS $whs_int, WPWS $wpws_v (any negative)"
} else {
  set status DONE
}
write_summary $status $why
puts "OOC $status $top WNS $wns WHS_int $whs_int WHS_port $whs_port WPWS $wpws_v critical_warnings $ncw errors $ner"
if {$status eq "FAILED"} { puts "ERROR: OOC FAILED: $why"; exit 1 }
if {$status eq "DONE"} { puts "OOC DONE" } else { puts "OOC TIMING_NOT_MET" }
exit 0
