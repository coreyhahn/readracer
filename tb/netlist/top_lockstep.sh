#!/bin/bash
# SPDX-License-Identifier: Apache-2.0
# top_lockstep.sh build <work dir (new)> <bd_kmer_0_0 funcsim netlist .v>     tb_km_top at NL 16 / NV 8 / NHM 4, unchanged, with the netlist bound
#                                                                      to km_top as a shadow (gen_shadow.py), prims_vl.v, Verilator
# top_lockstep.sh run <work dir> <name> <tb_km_top plusargs...>          one simulation, log <work dir>/<name>.log; exit 0 only if it exits 0, tb_km_top passes
#                                                                      and the shadow counts 0 differences
# KM_RTL=<dir>: the RTL the netlist is compared with (a build's inputs/rtl), default rtl/. File list <dir>/../ooc_top.f, or synth/scripts/ooc_top.f.
main() {                                    # read as a whole before it runs: the file may be edited meanwhile
set -eu
H=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd); C=$(readlink -f "$H/../.."); J=${J:-14}; R=$(readlink -f "${KM_RTL:-$C/rtl}"); cmd=$1; W=$2; shift 2
if [ "$cmd" = run ]; then
    n=$1; shift; cd "$W"; rc=0
    ./obj/Vtb_km_top "+gen=$C/tb/gen" "$@" > "$n.log" 2>&1 || rc=$?
    if [ $rc = 0 ] && grep -q '^PASS tb_km_top ' "$n.log" && grep -q '^SHADOW km_top: .* 0 differences' "$n.log"; then echo "OK $n: $(grep '^PASS' "$n.log" | tail -n 1) | $(grep '^SHADOW km_top' "$n.log")"
    else echo "WRONG $n: exit $rc, $(grep -m3 'SHADOW\|Fatal\|Error' "$n.log" | tr '\n' '|')"; exit 1; fi
    exit 0
fi
N=$(readlink -f "$1"); mkdir -p "$W"; cd "$W"
python3 "$H/dedup.py" "$N" net.v 300
python3 "$H/gen_shadow.py" "$R/km_top.sv" bd_kmer_0_0 > shadow.sv
L=$R/../ooc_top.f; [ -f "$L" ] || L=$C/synth/scripts/ooc_top.f
mapfile -t SRC < <(grep '^rtl/' "$L" | sed "s,^rtl/,$R/,"); echo "RTL $R (${#SRC[@]} files)"
/usr/bin/time -f "verilate %e s, %M KB" verilator --cc --exe --main --timing --unroll-count 1024 -Wno-fatal -Wno-lint -Wno-style -Wno-TIMESCALEMOD -Wno-UNOPTFLAT -O3 \
    --x-assign fast --x-initial fast --output-split 20000 --output-split-cfuncs 5000 -GNLANE=16 -GNVOTE=8 -GNHM=4 --Mdir obj --top-module tb_km_top \
    "${SRC[@]}" "$C/tb/km_axi_rd_bfm.sv" "$C/tb/km_mon.sv" "$C/tb/tb_km_top.sv" shadow.sv net.v "$H/prims_vl.v" > verilate.log 2>&1 || { tail -n 5 verilate.log; exit 1; }
tail -n 1 verilate.log
/usr/bin/time -f "compile %e s, %M KB" make -C obj -f Vtb_km_top.mk -j "$J" OPT_FAST=-O1 OPT_SLOW=-O0 > make.log 2>&1 || { grep -m5 error make.log; exit 1; }
tail -n 1 make.log
}
main "$@"; exit
