# SPDX-License-Identifier: Apache-2.0
# vivado -mode batch -source synth.tcl -tclargs <source dir>: out-of-context synthesis with default options.
set src [lindex $argv 0]
set_param general.maxThreads 4
read_verilog -sv [list $src/mul_inferred.sv $src/mul_written.sv $src/repro.sv]
synth_design -top repro -part xcvu9p-fsgd2104-2L-e -mode out_of_context
write_verilog -force -mode funcsim repro_netlist.v
# what drives bit 0 of a DSP input: a register or shift register in fabric, a constant, or the port a itself
proc src {pin} {
    set d [get_cells -quiet -of_objects [get_pins -quiet -leaf -of_objects [get_nets -quiet -of_objects [get_pins $pin] -segments] -filter {DIRECTION == OUT}]]
    if {$d eq ""} { return port }
    return [get_property REF_NAME [lindex $d 0]]
}
foreach c [lsort [get_cells -hierarchical -filter {REF_NAME == DSP48E2}]] {
    puts "DSPCELL $c A=[get_property AREG $c] M=[get_property MREG $c] P=[get_property PREG $c] A0<-[src $c/A[0]] B0<-[src $c/B[0]]"
}
puts "SYNTH_DONE [version -short] critical warnings: [get_msg_config -severity {CRITICAL WARNING} -count]"
