# SPDX-License-Identifier: Apache-2.0
# mig_margins_by_serial.tcl — cores/lz4/sw/mig_margins.tcl (read-only JTAG dump of every DDR4 MIG debug core's
# calibration status and per-nibble/per-bit margins; never programs or resets anything) with ONE change: the JTAG
# target is chosen by the card's serial, because labhost's hw_server now also sees card B's JTAG cable (lab fact
# 2026-10-20: "with two cards on one hw_server, select JTAG targets by serial, never by index"); the lz4 script's
# "exactly one target" guard aborted on 2026-11-12 06:03 UTC with "FATAL: 2 JTAG targets" before opening anything.
# Also prints every property of each hw_mig once (report_property), so the hw_mig -> ddr4_N mapping is on record.
# Run ON THE LAB HOST under the board lock, with the bitstream's .ltx:
#   board_lock.py --tool mig_margins --exec -- vivado -mode batch -nojournal -nolog -source mig_margins_by_serial.tcl \
#       -tclargs <probes.ltx> <serial>
set ltx [lindex $argv 0]
set serial [lindex $argv 1]
open_hw_manager
connect_hw_server -allow_non_jtag
set all [get_hw_targets]
puts "hw_targets ([llength $all]): $all"
set tg [get_hw_targets -filter "NAME =~ *$serial*"]
if {[llength $tg] != 1} { puts "FATAL: [llength $tg] JTAG targets match serial $serial"; exit 1 }
puts "opening $tg (serial $serial)"
open_hw_target $tg
set dev [lindex [get_hw_devices -filter {PART =~ xcvu9p*}] 0]
if {$dev eq ""} { puts "FATAL: no xcvu9p device on target $tg"; exit 1 }
puts "device $dev"
set_property PROBES.FILE $ltx $dev
set_property FULL_PROBES.FILE $ltx $dev
refresh_hw_device -update_hw_probes true $dev
set migs [get_hw_migs]
puts "hw_migs ([llength $migs]): $migs"
foreach m $migs {
  refresh_hw_mig $m
  puts "MIG $m"
  puts "MIG_PROPERTIES $m"
  report_property $m
  foreach p [lsort [list_property $m]] {
    set v [get_property $p $m]
    if {[regexp -nocase {MARGIN|CAL|STATUS|BYTE|RANK|DQS|VREF|ERR} $p]} { puts "  $p = $v" }
  }
}
close_hw_target
disconnect_hw_server
puts "MIG_DONE"
