#!/bin/bash
# SPDX-License-Identifier: Apache-2.0
# buf.sh <work dir (new)> <bd_kbuf_0_0_sim_netlist.v> [seeds...]: tb_km_buf unchanged but for PTR0 (the netlist has PTR_INIT 0, so the first case does not cross 2^32), with the
# netlist bound to km_buf as a shadow (gen_shadow.py). Last line "BUF NETLIST OK ..." and exit 0 only if every seed exits 0 and passes with no difference.
# KM_RTL=<dir>: the RTL the netlist is compared with (a build's inputs/rtl), default rtl/.
main() {                                    # read as a whole before it runs: the file may be edited meanwhile
set -eu
H=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd); C=$H/../..; W=$1; N=$(readlink -f "$2"); shift 2; S=("${@:-1}"); J=${J:-8}; R=$(readlink -f "${KM_RTL:-$C/rtl}")
mkdir -p "$W"; cd "$W"
python3 "$H/dedup.py" "$N" net.v 300
python3 "$H/gen_shadow.py" "$R/km_buf.sv" bd_kbuf_0_0 > shadow.sv
sed -e "s/PTR0 = 32'hFFFF_F000/PTR0 = 32'h0/" -e "s/lx(KB_IN_WR, 32'd904, \"ptr_wrap\")/lx(KB_IN_WR, 32'd5000, \"ptr_wrap\")/" -e "s/lw(KB_IN_HEAD, 32'd0);/lw(KB_IN_HEAD, 32'd4096);/" \
    -e "s/lw(KB_IN_HEAD, 32'd904);/lw(KB_IN_HEAD, 32'd5000);/" -e '/ptr_wrap: no wrap/d' "$C/tb/tb_km_buf.sv" > tb_km_buf.sv
# ROUTED=1: awburst / arburst are the constant INCR of the block design, which place and route used; the two FIXED shapes cannot occur on the card and are left out
if [ -n "${ROUTED:-}" ]; then
    grep -qF 'for (int r = 0; r < 6; r++) begin' tb_km_buf.sv && [ "$(grep -cF 'for (int r = 0; r < 6; r++) begin' tb_km_buf.sv)" = 1 ]
    sed -i 's/for (int r = 0; r < 6; r++) begin/for (int r = 0; r < 6; r++) if (r[2:1] != 2'"'"'d1) begin/' tb_km_buf.sv
fi
verilator --binary --timing -j "$J" --unroll-count 1024 -Wno-fatal -Wno-lint -Wno-style -Wno-TIMESCALEMOD -O3 --x-assign fast --x-initial fast --output-split 20000 \
    --Mdir obj --top-module tb_km_buf "$R"/{km_buf_pkg,km_fifo,km_skid,km_buf_ram,km_buf}.sv "$C/tb/km_xdma_bfm.sv" tb_km_buf.sv shadow.sv net.v "$H/prims_vl.v" > build.log 2>&1
declare -A pid=()
for s in "${S[@]}"; do ./obj/Vtb_km_buf "+verilator+seed+$s" > "s$s.log" 2>&1 & pid[$s]=$!; done
n=0
for s in "${S[@]}"; do
    rc=0; wait "${pid[$s]}" || rc=$?
    if [ $rc = 0 ] && grep -q '^PASS tb_km_buf ' "s$s.log" && grep -q '^SHADOW km_buf: .* 0 differences' "s$s.log"; then n=$((n+1)); else echo "seed $s: exit $rc"; tail -n 4 "s$s.log"; fi
    grep '^PASS\|^SHADOW km_buf' "s$s.log" || true
done
echo "BUF NETLIST $([ $n = ${#S[@]} ] && echo OK || echo WRONG) $n/${#S[@]} seeds"; [ $n = ${#S[@]} ]
}
main "$@"; exit
