# SPDX-License-Identifier: Apache-2.0
# Provenance: derived 2026-12-21 from cores/hbm_sweep/synth/scripts/elab_ipi.tcl (the lab's own code).
# elab_ipi.tcl: Vivado RTL elaboration of the two IP Integrator wrappers over the sources create_project.tcl uses.
#   Catches SystemVerilog that Verilator accepts and Vivado rejects, and a wrapper that no longer fits its module: an
#   unknown port is an ERROR; a width mismatch (Synth 8-689) and a missing connection (8-7071 / 8-7023) are only
#   WARNINGs for Vivado, and fail here.
# The messages are counted in this run's own log: get_msg_config -count returned 0 for Synth messages issued by
#   synth_design -rtl, CRITICAL WARNINGs included (Vivado 2024.2, seen 2026-12-21, cores/kmer/evidence/gate2/t5/).
# Usage (labhost): [KM_STUB=1] vivado -mode batch -nojournal -log <log> -source synth/scripts/elab_ipi.tcl -tclargs <log>
# Prints ELAB_WRAPPER <top> OK per wrapper, and ELAB_OK only with 0 ERROR, 0 CRITICAL WARNING and 0 port warnings.
if {[llength $argv] != 1} { puts "ERROR: ELAB_FAIL usage: -log <log> ... -tclargs <log>"; exit 1 }
set mark "ELAB_RUN [pid] [clock microseconds]"
puts $mark
set ::KM_CHECKS_LIB 1
source -notrace [file join [file dirname [file normalize [info script]]] postimpl_checks.tcl]
set part xcvu9p-fsgd2104-2L-e
set_part $part
if {[catch {km_sources} src]} { puts "ERROR: $src"; puts "ERROR: ELAB_FAIL"; exit 1 }
lassign $src sv wr
puts "ELAB_HEAD [exec git -C $::km_core rev-parse HEAD]"
foreach f [concat $sv $wr] { puts "ELAB_SRC [exec sha256sum $f]" }
foreach f $sv { read_verilog -sv $f }
foreach f $wr { read_verilog $f }
puts "ELAB_SOURCES [llength $sv] sv + [llength $wr] wrappers stub=[km_stub]"
set fail 0
foreach top {km_top_ipi km_buf_ipi} {
    if {[catch {synth_design -rtl -top $top -part $part} msg]} {
        puts "ERROR: ELAB_WRAPPER $top failed: $msg"
        set fail 1
        continue
    }
    puts "ELAB_WRAPPER $top OK cells=[llength [get_cells -hierarchical]] ports=[llength [get_ports]]"
    close_design
}
set log [km_read [lindex $argv 0]]
if {[string first $mark $log] < 0} { puts "ERROR: ELAB_FAIL [lindex $argv 0] is not this run's log"; exit 1 }
set log [string range $log [string first $mark $log] end]
foreach {v re} {ner {^ERROR: \[} ncw {^CRITICAL WARNING: \[} nport {^[A-Z ]*WARNING: \[Synth 8-(?:689|7071|7023)\]}} {
    set $v [regexp -all -line $re $log]
}
# the log must be complete up to here: the last wrapper's own line is in it
if {!$fail && [string first "ELAB_WRAPPER km_buf_ipi OK" $log] < 0} { puts "ERROR: ELAB_FAIL the log is not complete"; exit 1 }
puts "ELAB_MSGS critical_warnings=$ncw errors=$ner port_warnings=$nport"
if {$fail || $ncw != 0 || $ner != 0 || $nport != 0} { puts "ERROR: ELAB_FAIL"; exit 1 }
puts "ELAB_OK"
exit 0
