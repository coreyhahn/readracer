#!/bin/bash
# SPDX-License-Identifier: Apache-2.0
# run.sh <work dir>: km_hash synthesised alone (Vivado 2024.2, OOC), its funcsim netlist beside the RTL and exact arithmetic (xsim).
set -e; source /opt/Xilinx/Vivado/2024.2/settings64.sh; set -u; H=$(cd "$(dirname "$0")" && pwd); R=/path/to/readracer/rtl
mkdir "$1"; cd "$1"; sha256sum $R/km_hash.sv $R/km_mulc64.sv
vivado -mode batch -nojournal -log synth.log -source $H/s.tcl -tclargs km_hash > synth.out 2>&1
sed -E 's/\b(km_[a-z0-9_]+)\b/\1_net/g' km_hash.net.v > net.v; sha256sum net.v; echo "DSP48E2 $(grep -cE '^ *DSP48E2 ' net.v)"
xvlog -sv $R/km_pkg.sv $R/km_fifo.sv $R/km_mulc64.sv $R/km_hash.sv > x.log; xvlog net.v >> x.log; xvlog -sv -d HASH $H/tb.sv $H/tb_h2.sv >> x.log; xvlog $XILINX_VIVADO/data/verilog/src/glbl.v >> x.log
xelab -L unisims_ver tb glbl -s s1 -timescale 1ns/1ps >> x.log; xelab -L unisims_ver tbh glbl -s s2 -timescale 1ns/1ps >> x.log
xsim s1 -R > s1.log & xsim s2 -R > s2.log & wait; grep -hE 'RESULT|DIFFERS|WRONG|TIMEOUT|HASH' s1.log s2.log
