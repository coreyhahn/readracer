#!/bin/bash
# SPDX-License-Identifier: Apache-2.0
# run.sh <new work dir>: one synthesis, then tb.sv on the RTL and on the netlist (xsim). Vivado must be on the PATH.
# Exit code 0 means that the run completed, not that the fault was found: read the SUMMARY lines.
# The tool's output, the netlist among it, stays in the work directory.
set -euo pipefail
H=$(cd "$(dirname "$0")" && pwd)
mkdir "$1"; cd "$1"; trap 'echo "run.sh failed, see the logs in the work directory" >&2' ERR
vivado -mode batch -nojournal -log synth.log -source "$H/synth.tcl" -tclargs "$H" > synth.out 2>&1
grep '^SYNTH_DONE' synth.out
grep '^DSPCELL ' synth.out > dsp.txt
xvlog "$XILINX_VIVADO/data/verilog/src/glbl.v" -work rtl > x.log
xvlog -sv -work rtl "$H"/{mul_inferred,mul_written,repro,tb}.sv >> x.log
xelab -timescale 1ns/1ps -L rtl rtl.tb rtl.glbl -s s_rtl >> x.log
xvlog -work net repro_netlist.v >> x.log                       # brings its own glbl
xvlog -sv -work net "$H/tb.sv" >> x.log
xelab -timescale 1ns/1ps -L net -L unisims_ver net.tb net.glbl -s s_net >> x.log
for s in rtl net; do
    xsim "s_$s" -R > "$s.log" 2>&1
    grep -q '^END' "$s.log"
    echo "== $s"; grep -E '^(RESULT|SUMMARY)' "$s.log"
done
python3 -I "$H/decode.py" net.log
