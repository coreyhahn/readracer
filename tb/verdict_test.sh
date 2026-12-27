#!/bin/bash
# SPDX-License-Identifier: Apache-2.0
# tests of tb/verdict.sh: planted logs and a run that meets its CPU limit. usage: tb/verdict_test.sh   last line "VERDICT n/n PASS"
set -u
CORE=$(cd "$(dirname "$0")/.." && pwd)
. "$CORE/tb/verdict.sh"
mkdir -p "$CORE/.scratch/verdict_test"
W=$(mktemp -d "$CORE/.scratch/verdict_test/run_XXXXXX") || exit 1
n=0; ok=0
t() {   # <name> <expected beginning> <exit code> <log text>
  n=$((n + 1)); printf '%s\n' "$4" > "$W/$n.log"
  local v; v=$(verdict "$W/$n.log" "$3")
  case "$v" in "$2"*) ok=$((ok + 1)); echo "ok   $1: $v";; *) echo "FAIL $1: $v";; esac
}
P='[100] %Fatal: tb_km_top.sv:1: Assertion failed in TOP.tb_km_top.x: '
S='[100] %Fatal: tb_km_shell.sv:1: Assertion failed in TOP.tb_km_shell.x: shell: '
t "pass" survived 0 "PASS tb_km_top x"
t "PASS line, bad exit" ERROR 1 "PASS tb_km_top x"
t "a check" KILLED 2 "${P}km_mon: batch 3: record word 5 is 1, expected 2"
t "no progress within the cycle budget" KILLED 2 "${S}no progress: batch 1 of 3"
t "coverage" ERROR 2 "${S}COVERAGE: aborts with a pwrite 0"
t "testbench error" ERROR 2 "${S}TB: plan too large"
t "missing file" ERROR 2 "${P}tb: cannot open /x/cases.txt"
t "damaged set" ERROR 2 "${P}tb: synth: 239 cases, the full set has 240"
t "empty image" ERROR 2 "[1] %Fatal: km_axi_rd_bfm.sv:1: Assertion failed in TOP.x: km_axi_rd_bfm: load_img /x: no lines"
t "coverage of tb_km_top" ERROR 2 "${P}tb: abort_random: 200 aborts, 3 closing beats, 0 after DONE"
t "push cycle moved" ERROR 2 "${P}tb: abort_push: ABORT at 2: tlast beat pushed in cycle 1380 (learnt: 1374)"
t "push after the ABORT" KILLED 2 "${P}tb: abort_push: ABORT at -4: tlast beat pushed in cycle 1374 (learnt: 1374)"
t "push missing" KILLED 2 "${P}tb: abort_push: ABORT at 2: tlast beat pushed in cycle -1 (learnt: 1374)"
t "after ABORT counters" KILLED 2 "${P}tb: after ABORT ch0 LOOKUPS 5 LINES 6, expected 5 5 (km_mon 6 ARs)"
t "wall-clock timeout" ERROR 124 "# header only"
t "crash" ERROR 139 "# header only"
t "no log" ERROR 2 ""
cpu_limited 1 bash -c 'while :; do :; done' > "$W/spin.log" 2>&1; rc=$?
n=$((n + 1)); v=$(verdict "$W/spin.log" $rc)
case "$v" in "ERROR: time limit"*) ok=$((ok + 1)); echo "ok   CPU limit: $v";; *) echo "FAIL CPU limit (exit $rc): $v";; esac
echo "VERDICT $ok/$n PASS"; [ $ok = $n ]
