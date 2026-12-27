# SPDX-License-Identifier: Apache-2.0
# rst_check.tcl: do km_rst's reset copies (u_rst_ctl, u_rst_eng in km_top) survive as separate registers? Read-only, on a
#   synthesised or routed km_top checkpoint; run it on post_synth.dcp before any timing figure is read.
# Usage (labhost, under agentctl):
#   vivado -mode batch -nojournal -log <log> -source synth/scripts/rst_check.tcl -tclargs <dcp> [nlane=16] [nch=4] [nvr=4]
# Bit order of u_rst_eng/copy_q (km_top.sv): lanes [NLANE-1:0], probes, vote pairs, net, io. Prints one RST line per register
# (DONT_TOUCH, loads, loads per block). The loads are followed through the inverters and gating LUTs that synthesis
# puts in u_rst_* and through clock buffers. RST_CHECK_OK only if every expected register exists once, no other register is
# under u_rst_*, each lane copy drives its own lane and no other block (g_lane_r* are the valid bits synthesis adds at the
# top level beside a lane's shift registers; a register has one reset, so none is shared between copies), and no copy goes through a clock buffer; otherwise
# RST_CHECK_FAIL and exit 1.
open_checkpoint [lindex $argv 0]
foreach {v i d} {nlane 1 16 nch 2 4 nvr 3 4} { set $v [expr {[llength $argv] > $i ? [lindex $argv $i] : $d}] }
set neng [expr {$nlane + $nch + $nvr + 2}]
set bad {}
# leaf input pins driven by pin <q>; LUT1, the LUTs synthesis moved into u_rst_* and BUF* cells are looked through; their numbers go to nlut1 / nbuf
proc loads_of {q} {
  global nlut1 nbuf
  set res {}
  foreach p [get_pins -quiet -leaf -of_objects [get_nets -quiet -of_objects $q -top_net_of_hierarchical_group -segments] -filter {DIRECTION == IN}] {
    set c [get_cells -of_objects $p]
    set r [get_property REF_NAME $c]
    if {[string match "LUT*" $r] && ($r eq "LUT1" || [string match "u_rst_*/*" $c])} { incr nlut1 } elseif {[string match BUF* $r]} { incr nbuf } else { lappend res $p; continue }
    foreach x [loads_of [get_pins -of_objects $c -filter {DIRECTION == OUT}]] { lappend res $x }
  }
  return $res
}
proc one {name} {
  global bad nlut1 nbuf
  set c [get_cells -quiet $name]
  if {[llength $c] != 1} { lappend bad "$name missing"; puts "RST $name MISSING"; return {} }
  set nlut1 0; set nbuf 0
  set loads [loads_of [get_pins $name/Q]]
  if {[llength $loads] == 0} { lappend bad "$name has no load" }
  if {$nbuf} { lappend bad "$name goes through $nbuf clock buffer(s)" }
  array set blk {}
  foreach p $loads {
    set b [lindex [split $p /] 0]
    if {[info exists blk($b)]} { incr blk($b) } else { set blk($b) 1 }
  }
  set t {}
  foreach b [lsort -dictionary [array names blk]] { append t " $b:$blk($b)" }
  puts "RST $name [get_property REF_NAME $c] DONT_TOUCH=[get_property DONT_TOUCH $c] loads=[llength $loads] luts_passed=$nlut1 clock_buffers=$nbuf blocks:$t"
  return [lsort -dictionary [array names blk]]
}
one u_rst_ctl/root_q_reg
foreach i {0 1} { one "u_rst_ctl/copy_q_reg\[$i\]" }
one u_rst_eng/root_q_reg
for {set i 0} {$i < $neng} {incr i} {
  set b [one "u_rst_eng/copy_q_reg\[$i\]"]
  if {$i < $nlane} {
    set own "g_lane\[$i\].u_lane"
    foreach x $b { if {$x ne $own && ![string match "g_lane_r*" $x]} { lappend bad "lane copy $i reaches $x" } }
    if {[lsearch -exact $b $own] < 0} { lappend bad "lane copy $i does not reach its lane" }
  }
}
set all [get_cells -quiet -hierarchical -filter {NAME =~ u_rst_*/* && IS_SEQUENTIAL}]
set oth [get_cells -quiet -hierarchical -filter {NAME =~ u_rst_*/* && IS_PRIMITIVE && !IS_SEQUENTIAL}]
puts "RST registers under u_rst_*: [llength $all] (expected [expr {$neng + 4}]); other cells: [llength $oth] {[lsort -unique [get_property REF_NAME $oth]]}"
if {[llength $all] != $neng + 4} { lappend bad "[llength $all] registers under u_rst_*, expected [expr {$neng + 4}] (replicas or merges)" }
puts "RST clock buffers in the design: [llength [get_cells -quiet -hierarchical -filter {REF_NAME =~ BUFG*}]]"
if {[llength $bad]} { puts "RST_CHECK_FAIL: [join $bad {; }]"; exit 1 }
puts "RST_CHECK_OK [expr {$neng + 4}] registers: 2 roots, 2 ctl copies, $neng engine copies ($nlane lane)"
exit 0
