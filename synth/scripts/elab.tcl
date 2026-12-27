# SPDX-License-Identifier: Apache-2.0
# Provenance: pattern from cores/hbm_sweep/synth/scripts/elab_ipi.tcl (written 2026-11-10 for hbm_sweep Gate 1 Task 11).
# kmer elab.tcl: Vivado RTL elaboration (synth_design -rtl) of one top over a file list. Catches SystemVerilog that
#   Verilator accepts and Vivado rejects.
# Usage (on labhost, under agentctl):
#   vivado -mode batch -nojournal -log <log> -source synth/scripts/elab.tcl -tclargs <top> <file list> <log> [root]
# <file list> as for ooc.tcl (relative paths relative to <root>, default cores/kmer). Prints ELAB_OK only with 0 ERROR
# and 0 CRITICAL WARNING messages; otherwise ELAB_FAIL and exit 1.
# The messages are counted in this run's own log (<log>, the same path as -log), not with get_msg_config -count: every
#   synth_design resets that counter to 0 when it starts, so a message issued before it is lost (Vivado 2024.2; shown in
#   evidence/gate2/t6/elab_counter/; the counter's value is still printed). A log that is not this run's, or is
#   incomplete, is ELAB_FAIL.
if {[llength $argv] < 3} { puts "ERROR: ELAB_FAIL usage: -log <log> ... -tclargs <top> <file list> <log> \[root\]"; exit 2 }
set top   [lindex $argv 0]
set flist [file normalize [lindex $argv 1]]
set root  [expr {[llength $argv] > 3 ? [file normalize [lindex $argv 3]] : [file normalize [file join [file dirname [info script]] .. ..]]}]
set part  xcvu9p-fsgd2104-2L-e
set mark "ELAB_RUN [pid] [clock microseconds]"
puts $mark
set_part $part
set fh [open $flist r]
foreach line [split [read $fh] "\n"] {
  set f [string trim $line]
  if {$f eq "" || [string index $f 0] eq "#"} continue
  if {[file pathtype $f] ne "absolute"} { set f [file normalize [file join $root $f]] }
  puts "read_verilog -sv $f"
  read_verilog -sv $f
}
close $fh
set fail 0
if {[catch {synth_design -rtl -top $top -part $part} msg]} {
  puts "ERROR: ELAB $top failed: $msg"
  set fail 1
} else {
  puts "ELAB_TOP $top OK design=[current_design] cells=[llength [get_cells -hierarchical]] ports=[llength [get_ports]]"
}
set tail "ELAB_LOG_END [clock microseconds]"
puts $tail
if {[catch {set fh [open [lindex $argv 2] r]; set log [read $fh]; close $fh} msg]} { puts "ERROR: ELAB_FAIL cannot read the log: $msg"; exit 1 }
set i [string first "\n$mark" $log]
set j [string first "\n$tail" $log]
if {$i < 0 || $j < $i} { puts "ERROR: ELAB_FAIL [lindex $argv 2] is not this run's complete log"; exit 1 }
set log [string range $log 0 $j]
set ncw [regexp -all -line {^CRITICAL WARNING: \[} $log]
set ner [regexp -all -line {^ERROR: \[} $log]
puts "ELAB_MSGS critical_warnings=$ncw errors=$ner (Vivado's own counter: [get_msg_config -count -severity {CRITICAL WARNING}] / [get_msg_config -count -severity {ERROR}])"
if {$fail || $ncw != 0 || $ner != 0} {
  puts "ERROR: ELAB_FAIL"
  exit 1
}
puts "ELAB_NOTE elaboration only: Synth 8-6859 multi-driven is NOT checked here; synth/ooc.sh (OOC synthesis) is that gate"
puts "ELAB_OK"
exit 0
