#!/bin/bash
# SPDX-License-Identifier: Apache-2.0
# Gate 2 Task 4 Step 4: proof that the random-reset runs see a missing reset. usage: make -C tb xrand_neg (mk/xrand.mk)
#   xrand_neg.sh <build jobs> <seed>...
# In a copy of rtl/ the valid bit i1_v of km_probe (it holds a pending read; it only reloads when it is empty or taken) loses
# its reset. tb_km_top (set layout, M3, NL 4) then runs with random initial state, one run per seed, and once as the
# default build. The unmodified rtl/ runs with the same seeds first and must pass them all: only then is a failure the
# missing reset's. Exit 0 when the control passes every seed and at least one seed of the edited copy
# fails a check (tb/verdict.sh: a time limit, a missing file or a coverage count is an ERROR, which fails the proof). Every call works in a new directory .scratch/xrand_neg/run_*.
set -u
CORE=$(cd "$(dirname "$0")/.." && pwd)
. "$CORE/tb/verdict.sh"
LIM=${XRN_CPU:-3600}      # CPU seconds of one simulation (they take about 60)
J=$1; shift
mkdir -p "$CORE/.scratch/xrand_neg"
W=$(mktemp -d "$CORE/.scratch/xrand_neg/run_XXXXXX") || exit 1
cp -r "$CORE/rtl" "$W/rtl" || exit 1
python3 -I - "$W/rtl/km_probe.sv" <<'E' || exit 1
import sys
t = open(sys.argv[1]).read()
a = "            i1_v  <= 1'b0;\n            fresh <= '0;"
assert t.count(a) == 1, t.count(a)
open(sys.argv[1], "w").write(t.replace(a, "            fresh <= '0;"))
E
echo "# km_probe.sv, the edit:"
diff "$CORE/rtl/km_probe.sv" "$W/rtl/km_probe.sv"
M="make -C $CORE/tb --no-print-directory JOBS=$J RTL=$W/rtl"
$M xr_build_top4 XR_DIR="$W/xr" > "$W/build_xr.out" 2>&1 || { tail -5 "$W/build_xr.out"; echo "BUILD FAILED"; exit 1; }
make -C $CORE/tb --no-print-directory JOBS=$J RTL=$CORE/rtl xr_build_top4 XR_DIR="$W/ctl" > "$W/build_ctl.out" 2>&1 || { tail -5 "$W/build_ctl.out"; echo "BUILD FAILED"; exit 1; }
$M build_top4 TOP_DIR4="$W/fast" > "$W/build_fast.out" 2>&1 || { tail -5 "$W/build_fast.out"; echo "BUILD FAILED"; exit 1; }
RUN="+gen=$CORE/tb/gen +run=set +set=layout +model=3 +seeds=2 +cases=30"
run() {   # <name> <log> <binary> <plusargs>: one line; 0 passed, 1 a check failed, 2 error
  local name=$1 log=$2 v; shift 2
  cpu_limited $LIM "$@" > "$log" 2>&1
  v=$(verdict "$log" $?)
  case "$v" in survived) echo "$name: PASS"; return 0;; KILLED:*) echo "$name: FAIL: ${v#KILLED: }"; return 1;; esac
  echo "$name: $v"; return 2
}
f=0; c=0; e=0
for n in "$@"; do
  run "unmodified rtl/, random initial state, seed $n" "$W/ctl$n.log" "$W/ctl_top4/Vtb_km_top" $RUN +verilator+rand+reset+2 +verilator+seed+"$n"
  case $? in 0) c=$((c + 1));; 2) e=$((e + 1));; esac
  run "without the reset, random initial state, seed $n" "$W/s$n.log" "$W/xr_top4/Vtb_km_top" $RUN +verilator+rand+reset+2 +verilator+seed+"$n"
  case $? in 1) f=$((f + 1));; 2) e=$((e + 1));; esac
done
run "without the reset, default build (registers start at 0)" "$W/fast.log" "$W/fast/Vtb_km_top" $RUN +verilator+seed+1
[ $? != 2 ] || e=$((e + 1))
echo "CONTROL $c of $# seeds PASS"
[ $e = 0 ] || { echo "XRAND NEGATIVE NOT PROVEN: $e runs ended in an ERROR"; exit 1; }
[ $c = $# ] || { echo "XRAND NEGATIVE NOT PROVEN: the unmodified RTL fails too"; exit 1; }
echo "XRAND NEGATIVE $f of $# seeds FAIL"
[ $f -gt 0 ]
