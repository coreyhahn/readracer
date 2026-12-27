#!/bin/bash
# SPDX-License-Identifier: Apache-2.0
# vl_batch.sh <work dir (new)> <bd_kmer_0_0_sim_netlist.v>: builds tb_net_batch on the netlist with Verilator and prims_vl.v; run it with
#   <work dir>/obj/Vtb_net_batch +dir=<prep dir> +out=<existing dir> [plusargs]. RTL=1 (no netlist argument): km_top_ipi from rtl/ instead.
#   Both RTL and SHADOW take rtl/ of the working tree (netlist_gate.sh uses neither).
#   SHADOW=1: km_top from rtl/ drives the testbench and the netlist follows it as in top_lockstep.sh.
main() {                                    # read as a whole before it runs: the file may be edited meanwhile
set -eu
H=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd); C=$H/../..; W=$1; J=${J:-14}
V=(-Wno-fatal -Wno-lint -Wno-style -Wno-TIMESCALEMOD -Wno-UNOPTFLAT --x-assign fast --x-initial fast --timing)
mkdir -p "$W"; [ -n "${RTL:-}" ] || N=$(readlink -f "$2"); cd "$W"
if [ -n "${RTL:-}" ]; then mapfile -t SRC < <(grep '^rtl' "$C/synth/scripts/ooc_top.f" | sed "s,^,$C/,"); SRC+=("$C/rtl/km_top_ipi.v" +define+USE_RTL)
else python3 "$H/dedup.py" "$N" net.v 300; SRC=(net.v "$H/prims_vl.v"); fi
if [ -n "${SHADOW:-}" ]; then
    python3 "$H/gen_shadow.py" "$C/rtl/km_top.sv" bd_kmer_0_0 > shadow.sv
    mapfile -t R < <(grep '^rtl' "$C/synth/scripts/ooc_top.f" | sed "s,^,$C/,"); SRC=("${R[@]}" "$C/rtl/km_top_ipi.v" +define+USE_RTL shadow.sv "${SRC[@]}")
fi
/usr/bin/time -f "verilate %e s, %M KB" verilator --cc --exe --main "${V[@]}" -O3 --output-split 20000 --output-split-cfuncs 5000 --Mdir obj --top-module tb_net_batch \
    "${SRC[@]}" "$H/tb_net_batch.sv" "$H/km_table_dpi.cc" > verilate.log 2>&1 || { tail -n 5 verilate.log; exit 1; }
tail -n 1 verilate.log
/usr/bin/time -f "compile %e s, %M KB" make -C obj -f Vtb_net_batch.mk -j "$J" OPT_FAST=-O1 OPT_SLOW=-O0 > make.log 2>&1 || { grep -m5 error make.log; exit 1; }
tail -n 1 make.log
}
main "$@"; exit
