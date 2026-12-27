#!/bin/bash
# SPDX-License-Identifier: Apache-2.0
# netlist_gate.sh <build dir | kmer netlist .v> <work dir (new, not below the build)> [<kbuf netlist .v>]
# The gate between synthesis and the use of a bitstream (kmer Gate 2 Task 12b): the synthesised netlists of km_top and km_buf, simulated with
# Verilator and tb/netlist/prims_vl.v, must give the vectors' results. It exists because Vivado 2024.2 built km_hash's multiplier into a DSP
# cascade that mixes cycles (13030e34): every RTL regression passed, and every hash on the card was wrong.
#   rams    no block RAM of the netlist can meet a read/write collision that UG573 leaves undefined        (tb/netlist/rams.py)
#   buf     tb_km_buf, the km_buf netlist in lockstep with the RTL                                         (buf.sh)
#   sets    tb_km_top's sets and directed cases, the km_top netlist in lockstep with the RTL               (top_lockstep.sh)
#   batch   256 read pairs against the main index at full rate, the netlist alone on its ports, latencies 73 and 170   (vl_batch.sh, batch.py)
# Last line, and exit code:
#   NETLIST_GATE OK rams sets batch buf ...   0   all four parts on a build directory; the record <build dir>/netlist_gate.ok is written, without which no
#                                                 bitstream of this synthesis is released (gates.sh: format, check_netlist_record)
#   NETLIST_GATE PARTIAL ...                  3   what ran passed, but no record: buf left out (no km_buf netlist given), netlist files instead of a
#                                                 build directory, or ALLOW_DIRTY=1 with uncommitted changes in the scripts, rtl/ or the testbenches
#   NETLIST_GATE FAILED: <parts or reason>    1
# The lockstep compares with the RTL of the build, <build dir>/inputs/rtl (checked against its list and build.log), else with rtl/. Testbenches: tb/. Needs tb/gen (make -C tb prep gen_directed), the perfp_hmp
# set (tb/mk/perf.mk) and data/index_main. At most 14 threads; 20 GB. Run it on labhost, under agentctl, beside place and route.
main() {                                    # read as a whole before it runs: the file may be edited meanwhile
set -u
C=$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd); T=$C/tb/netlist; A=$1; W=$2; S=$SECONDS; D=
source "$C/synth/scripts/gates.sh"
local partial=() dirty h0 h1
dirty=$(git -C "$C" status --porcelain -- "${BUILD_SCRIPTS[@]}" rtl ':(glob)tb/*.sv')
if [ -n "$dirty" ]; then
    [ "${ALLOW_DIRTY:-0}" = 1 ] || { echo "NETLIST_GATE FAILED: uncommitted change (ALLOW_DIRTY=1: run, but no record): $dirty"; exit 1; }
    partial+=("uncommitted changes")
fi
if [ -d "$A" ]; then
    D=$(cd "$A" && pwd)
    refuse_void "$D" || { echo "NETLIST_GATE FAILED: $D is VOID"; exit 1; }
    [ ! -e "$D/$NETLIST_RECORD" ] || { echo "NETLIST_GATE FAILED: $D/$NETLIST_RECORD exists: never overwritten"; exit 1; }
    if [ -d "$D/inputs/rtl" ]; then
        ( cd "$D/inputs" && sha256sum --quiet -c rtl.sha256 ) > /dev/null 2>&1 && grep -q "^RTL_SNAPSHOT: $(sha256sum "$D/inputs/rtl.sha256" | cut -d' ' -f1) " "$D/build.log" ||
            { echo "NETLIST_GATE FAILED: $D/inputs/rtl is not the RTL recorded at the launch"; exit 1; }
        export KM_RTL=$D/inputs/rtl
        diff -rq "$KM_RTL" "$C/rtl" | sed 's/^/NOTE: rtl\/ is not the build'"'"'s, which is used: /'
    else partial+=("no inputs/rtl"); fi
    I=$D/$NETLIST_IP
    A=$I/bd_kmer_0_0/bd_kmer_0_0_sim_netlist.v; B=$I/bd_kbuf_0_0/bd_kbuf_0_0_sim_netlist.v
else B=${3:-}; partial+=("no build directory"); fi
[ -n "$B" ] || partial+=("no buf")
for f in "$A" ${B:+"$B"}; do [ -s "$f" ] || { echo "NETLIST_GATE FAILED: no netlist $f"; exit 1; }; done
mkdir "$W" || { echo "NETLIST_GATE FAILED: $W exists"; exit 1; }
W=$(cd "$W" && pwd); A=$(readlink -f "$A"); [ -n "$B" ] && B=$(readlink -f "$B")
source "$C/sw/env.sh"
echo "# $(hostname) $(date -Iseconds) $(verilator --version) HEAD $(git -C "$C" rev-parse --short=8 HEAD)"
echo "RTL ${KM_RTL:-$C/rtl}"
[ -z "$D" ] || h0=$(cd "$D" && sha256sum "${NETLIST_FILES[@]}") || { echo "NETLIST_GATE FAILED: not all netlists and checkpoints are in $D"; exit 1; }
if [ -n "$D" ]; then echo "$h0"; else sha256sum "$A" ${B:+"$B"}; fi          # netlist_record.sh reads these lines
local bad=()
python3 "$T/rams.py" "$A" ${B:+"$B"} > "$W/rams.log" 2>&1 || bad+=(rams); tail -n 1 "$W/rams.log"

p_buf() { J=2 bash "$T/buf.sh" "$W/buf" "$B" 1; }
p_sets() {
    J=6 bash "$T/top_lockstep.sh" build "$W/top" "$A" || return 1
    { echo "edge_m0 +run=set +set=edge +model=0 +seeds=1 +cases=70"; echo "paired_m3 +run=set +set=paired +model=3 +seeds=1 +cases=62"
      echo "layout_m2 +run=set +set=layout +model=2 +seeds=1 +cases=30"; echo "real_m3 +run=set +set=real +model=3 +seeds=1 +cases=300"
      echo "synth_m1 +run=set +set=synth +model=1 +seeds=1 +cases=240"
      for d in malformed_mix probe_overrun taxon_err depth_err two_batches csr abort_hold abort_drain; do echo "dir_$d +run=dir +dir=$d"; done
    } | xargs -P 6 -L 1 bash "$T/top_lockstep.sh" run "$W/top"
}
p_batch() {
    kmpy "$T/batch.py" prep --set "$C/tb/gen/perfp_hmp" --first 256 --k2d "$C/data/index_main/db" --out "$W/first256" || return 1
    J=5 bash "$T/vl_batch.sh" "$W/batch" "$A" || return 1
    local r=0 l; local -A sim
    for l in 73 170; do
        mkdir "$W/lat$l"; "$W/batch/obj/Vtb_net_batch" "+dir=$W/first256" "+out=$W/lat$l" "+lat=$l" > "$W/lat$l/out.log" 2>&1 & sim[$l]=$!
    done
    for l in 73 170; do
        wait "${sim[$l]}" || { echo "latency $l: the simulation exits $?"; r=1; }
        grep -m1 'Fatal' "$W/lat$l/out.log" && r=1
        grep -q '^DONE tb_net_batch .* 0 X' "$W/lat$l/out.log" || r=1
        kmpy "$T/batch.py" judge --dir "$W/first256" --run "$W/lat$l" || r=1
    done
    return $r
}
parts=(sets batch); [ -n "$B" ] && parts+=(buf)
local -A pid
for p in "${parts[@]}"; do ( p_$p ) > "$W/$p.log" 2>&1 & pid[$p]=$!; done
for p in "${parts[@]}"; do if wait "${pid[$p]}"; then echo "OK $p"; else echo "FAILED $p"; bad+=("$p"); fi; sed 's/^/    /' "$W/$p.log" | cut -c1-230; done
if [ ${#bad[@]} != 0 ]; then echo "NETLIST_GATE FAILED: ${bad[*]} $((SECONDS - S)) s"; exit 1; fi
if [ ${#partial[@]} != 0 ]; then echo "NETLIST_GATE PARTIAL ($(printf '%s; ' "${partial[@]}" | sed 's/; $//')): rams ${parts[*]} passed, no record $((SECONDS - S)) s"; exit 3; fi
h1=$(cd "$D" && sha256sum "${NETLIST_FILES[@]}")
[ "$h0" = "$h1" ] || { echo "NETLIST_GATE FAILED: the netlists or checkpoints changed during the gate"; exit 1; }
write_netlist_record "$D" "netlist_gate.sh, work directory $W" || { echo "NETLIST_GATE FAILED: the record could not be written"; exit 1; }
echo "RECORD $D/$NETLIST_RECORD"
echo "NETLIST_GATE OK rams ${parts[*]} $((SECONDS - S)) s"
}
main "$@"; exit
