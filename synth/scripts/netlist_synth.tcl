# SPDX-License-Identifier: Apache-2.0
# vivado -mode batch -source netlist_synth.tcl -tclargs <cores/kmer> <km_top_ipi|km_buf_ipi> <out.v> <version hex> [<rtl dir>]
# Out-of-context synthesis of the block as the build's bd_kmer_0_0 / bd_kbuf_0_0 run does it (default strategy, no clock constraint), then the
# functional netlist, module names prefixed like the build's. <rtl dir> replaces cores/kmer/rtl for the files it holds (a changed copy).
# For a check of the netlist without a card build; a build's own bd_*_sim_netlist.v is the one that counts (kmer Gate 2 Task 12b).
lassign $argv core top out ver over
set lst [expr {$top eq "km_top_ipi" ? "ooc_top.f" : "ooc_buf.f"}]
set name [expr {$top eq "km_top_ipi" ? "bd_kmer_0_0" : "bd_kbuf_0_0"}]
set f [open $core/synth/scripts/$lst]
foreach l [split [read $f] "\n"] {
    if {![regexp {^rtl/(\S+)} $l -> n]} continue
    read_verilog -sv [expr {$over ne "" && [file exists $over/$n] ? "$over/$n" : "$core/rtl/$n"}]
}
close $f
read_verilog $core/rtl/$top.v
set_param general.maxThreads 8
set gen [expr {$top eq "km_top_ipi" ? [list -generic "VERSION=32'h$ver"] : {}}]
synth_design -top $top -part xcvu9p-fsgd2104-2L-e -incremental_mode off -mode out_of_context {*}$gen
rename_ref -prefix_all ${name}_
write_verilog -force -mode funcsim $out.tmp
set i [open $out.tmp]; set t [read $i]; close $i; file delete $out.tmp
regsub -all "\\m(${name}_)?$top\\M" $t $name t
set o [open $out w]; puts -nonewline $o $t; close $o
puts "NETLIST_SYNTH OK $top $out"
