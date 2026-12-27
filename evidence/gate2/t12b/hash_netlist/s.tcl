lassign $argv top part
set K /path/to/readracer
read_verilog -sv [list $K/rtl/km_pkg.sv $K/rtl/km_fifo.sv $K/rtl/km_skid.sv $K/rtl/km_mulc64.sv $K/rtl/$top.sv]
synth_design -top $top -part xcvu9p-fsgd2104-2L-e -mode out_of_context
write_verilog -force -mode funcsim $top.net.v
puts SYNTH_DONE
