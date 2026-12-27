#!/bin/bash
# SPDX-License-Identifier: Apache-2.0
# xsim_batch.sh <work dir (new)> <funcsim netlist .v> <prep dir> [plusargs...]: tb_net_batch on a netlist with AMD's own simulator and unisims.
#   NET=<top module of the netlist>, default bd_kmer_0_0. The build of a netlist is kept in <work dir>; a second run with the same directory and
#   RUN=<name> only simulates. Results in <work dir>/<RUN>.
main() {                                    # read as a whole before it runs: the file may be edited meanwhile
set -e
source /opt/Xilinx/Vivado/2024.2/settings64.sh
set -u
H=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd); W=$1; N=$(readlink -f "$2"); P=$(readlink -f "$3"); shift 3; R=${RUN:-run}; NET=${NET:-bd_kmer_0_0}
if [ ! -e "$W/built" ]; then
    mkdir -p "$W"; cd "$W"
    sed '/^`ifndef GLBL/,$d' "$N" > net.v
    xvlog net.v > xvlog_net.log; xvlog -sv -d NET="$NET" "$H/tb_net_batch.sv" > xvlog_tb.log; xvlog "$XILINX_VIVADO/data/verilog/src/glbl.v" > xvlog_glbl.log
    xsc "$H/km_table_dpi.cc" > xsc.log 2>&1
    /usr/bin/time -v xelab -mt 8 -L unisims_ver -sv_lib dpi tb_net_batch glbl -s sim -timescale 1ns/1ps > xelab.log 2>&1
    touch built
fi
cd "$W"; mkdir "$R"
args=(); for a in "+dir=$P" "+out=$PWD/$R" "$@"; do args+=(-testplusarg "${a#+}"); done
/usr/bin/time -f "%e s wall, %M KB" xsim sim -R -log "$R/xsim.log" "${args[@]}" > "$R/out.log" 2>&1
tail -4 "$R/out.log"
}
main "$@"; exit
