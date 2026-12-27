#!/bin/bash
# SPDX-License-Identifier: Apache-2.0
# Provenance: derived 2026-12-16 from cores/regex100g/synth/ooc.sh. Differences: runs Vivado in the FOREGROUND (the
#   caller detaches it under agentctl, so the job is pausable), run-name argument, two-digit run number, strict
#   message gate, source/provenance files, OOC_OUT_ROOT / OOC_TOP / OOC_FLIST overrides.
# kmer — out-of-context Vivado run (synth + place + route) of one block, xcvu9p-fsgd2104-2L-e, Vivado 2024.2.
#   synth/ooc.sh <block> [period_ns=4.000] [run-name=<block>] [impl=1] [jobs=8]
# Top = km_<block> (a `# top: <module>` comment in the file list, or OOC_TOP, overrides). File list = synth/scripts/ooc_<block>.f (override OOC_FLIST), one path per line
# relative to cores/kmer, km_pkg.sv first. Output = synth/out_ooc_<run-name>_<NN>/ with the next unused NN (01, 02, ...;
# never reused; OOC_OUT_ROOT overrides the synth/ directory, e.g. for scratch runs). status.txt ends in DONE or FAILED;
# the exit code is nonzero on FAILED (any CRITICAL WARNING or ERROR, Synth 8-6859 included, or no 'OOC DONE' line).
#
# Status (first line of summary.txt and of status.txt; exit code): DONE 0 | TIMING_NOT_MET 3 | FAILED 1 (2 = bad usage,
# before any out dir exists). DONE needs clean messages, setup WNS >= 0, internal reg-to-reg hold >= 0 and WPWS >= 0; port-path
# hold is reported, not gated. Every report must be newer than launch.stamp, else FAILED. Fmax is printed only for DONE+impl=1.
# Checkpoint start (placement-directive rolls from one synth checkpoint, plan Task 12 Step 3):
#   OOC_START_DCP=<other out dir>/post_synth.dcp OOC_DIRECTIVE=Explore synth/ooc.sh <block> <period> <run-name>
# skips synthesis, writes to its own new out dir, records the checkpoint path and sha256 (start_dcp.txt). Period must match.
#
# OOC_FINALIZE=<out dir> synth/ooc.sh x  re-judges (checks: freshness of every report against launch.stamp, required reports present,
# CRITICAL WARNING/ERROR counts from the run's own vivado.log, Tcl summary status; the only exclusion is the script-raised Vivado 12-4439; rc unknown) a run whose launching shell died after Vivado finished (status stays RUNNING).
#
# Realistic clock (Gate 2 Task 6; meaning: scripts/ooc.tcl): OOC_CLK_SRC=<clock buffer site> OOC_SETUP_UNC=<ns>
#   OOC_PBLOCK=X<a>Y<b>:X<c>Y<d>. All unset = Gate 1's flow. Recorded in ooc_options.txt. With OOC_CLK_SRC set, a
#   Timing 38-242 in the log is FAILED. km_top's site: BUFG_GT_X1Y192 (clock region X5Y8, SLR1), where xdma_0_axi_aclk's
#   buffer sits in the routed BCU-1525 shell of hbm_sweep build002 (reports/clock_util.rpt).
#
# This script does NOT detach and does NOT start itself under agentctl. Launch it (every heavy job goes through agentctl):
#   ssh labhost 'cd /path/to/readracer && nohup $HOME/lab/scripts/agentctl run --group fpga --nice 19 -- synth/ooc.sh <block> [period] > /dev/null 2>&1 &'
# Then read synth/out_ooc_<run-name>_<NN>/status.txt, summary.txt and vivado.log. Reports and logs (never .dcp) are
# copied to evidence/gate1/t12/ by the task, not by this script.
set -o pipefail
CORE="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
blk=${1:?usage: synth/ooc.sh <block> [period_ns] [run-name] [impl] [jobs]}
period=${2:-4.000}
name=${3:-$blk}
impl=${4:-1}
jobs=${5:-8}
flist0=${OOC_FLIST:-synth/scripts/ooc_$blk.f}
top=${OOC_TOP:-$(sed -n 's/^# top: *\([A-Za-z0-9_]*\).*/\1/p' "$CORE/$flist0" "$flist0" 2>/dev/null | head -1)}
top=${top:-km_$blk}
start_dcp=${OOC_START_DCP:-}
directive=${OOC_DIRECTIVE:-}
subdir=${OOC_SUBDIRECTIVE:-}
cd "$CORE"
flist=${OOC_FLIST:-synth/scripts/ooc_$blk.f}
if [ -n "$start_dcp" ]; then
  [ -f "$start_dcp" ] || { echo "ooc.sh: no checkpoint $start_dcp" >&2; exit 2; }
  start_dcp=$(readlink -f "$start_dcp")
  [ "$impl" = 1 ] || { echo "ooc.sh: checkpoint start needs impl=1" >&2; exit 2; }
  # open_checkpoint resets Vivado's message counters, so the gate is the SOURCE run's own records
  sdir=$(dirname "$start_dcp")
  src_status=$(head -1 "$sdir/status.txt" 2>/dev/null | cut -c1-120)
  src_state=${src_status%% *}
  if { [ "$src_state" != DONE ] && [ "$src_state" != TIMING_NOT_MET ]; } \
     || [ -s "$sdir/critical_warnings.txt" ] || ! [ -f "$sdir/vivado.log" ] \
     || [ "$(grep -c '^CRITICAL WARNING:\|^ERROR:' "$sdir/vivado.log")" -ne 0 ]; then
    echo "FAILED: ooc.sh refuses checkpoint $start_dcp: source run status '${src_status:-missing}' is not a clean synth (DONE/TIMING_NOT_MET with 0 critical warnings and 0 errors in its log)" >&2
    exit 1
  fi
else
  [ -f "$flist" ] || { echo "ooc.sh: no file list $flist" >&2; exit 2; }
fi
if [ -n "${OOC_FINALIZE:-}" ]; then
  # re-judge a run whose launching shell died after Vivado had finished (no rc known: judged from the log and summary)
  out=$(readlink -f "$OOC_FINALIZE"); rc=0
  launchline=$(grep -m1 '^RUNNING' "$out/status.txt" || head -1 "$out/status.txt")
  impl=$(echo "$launchline" | sed -E 's/.* impl ([01]).*/\1/')
  start_dcp=""; [ -f "$out/start_dcp.txt" ] && start_dcp=$(sed -n 's/^start_dcp //p' "$out/start_dcp.txt")
  [ -f "$out/launch.stamp" ] || { echo "ooc.sh: no launch.stamp in $out" >&2; exit 2; }
  cd "$out"
else
root=${OOC_OUT_ROOT:-$CORE/synth}
  mkdir -p "$root" || exit 2
  # claim the run directory with a plain (atomic) mkdir: two simultaneous launches can never share one
  n=1
  while :; do
    nn=$(printf '%02d' "$n")
    out=$root/out_ooc_${name}_$nn
    mkdir "$out" 2>/dev/null && break
    n=$((n + 1))
    [ $n -le 99 ] || { echo "ooc.sh: out_ooc_${name}_NN exhausted" >&2; exit 2; }
  done
  touch "$out/launch.stamp"
  echo "RUNNING host $(hostname) start $(date -Iseconds) top $top period $period impl $impl jobs $jobs run out_ooc_${name}_$nn" > "$out/status.txt"
  launchline=$(cat "$out/status.txt")
  { echo "# git HEAD $(git -C "$CORE" rev-parse HEAD 2>/dev/null)"
    echo "# git status --short -- rtl synth (dirty files):"
    git -C "$CORE" status --short -- rtl synth 2>/dev/null; } > "$out/git_head.txt"
  : > "$out/sources.sha256"
  if [ -n "$start_dcp" ]; then
    sd=$(dirname "$start_dcp")
    { echo "start_dcp $start_dcp"; sha256sum "$start_dcp"; echo "directive ${directive:-none}"; echo "subdirective ${subdir:-none}"; echo "source_status $src_status"; } > "$out/start_dcp.txt"
    [ -f "$sd/files.f" ] && cp "$sd/files.f" "$out/files.f"
    [ -f "$sd/sources.sha256" ] && cp "$sd/sources.sha256" "$out/sources.sha256"
    [ -f "$out/files.f" ] || : > "$out/files.f"
  else
    cp "$flist" "$out/files.f"
    while IFS= read -r f; do
      case "$f" in ''|'#'*) continue;; esac
      case "$f" in /*) p=$f;; *) p=$CORE/$f;; esac
      sha256sum "$p" >> "$out/sources.sha256" || echo "MISSING $p" >> "$out/sources.sha256"
    done < "$out/files.f"
  fi
  echo "clk_src=${OOC_CLK_SRC:-} setup_unc=${OOC_SETUP_UNC:-} pblock=${OOC_PBLOCK:-}" > "$out/ooc_options.txt"
  cat "$out/status.txt" "$out/ooc_options.txt" "$out/git_head.txt" "$out/sources.sha256"
  source /opt/Xilinx/Vivado/2024.2/settings64.sh
  cd "$out"
  rc=0
  ${OOC_VIVADO:-vivado} -mode batch -nojournal -log "$out/vivado.log" -source "$CORE/synth/scripts/ooc.tcl" \
    -tclargs "$top" "$out/files.f" "$period" "$out" "$impl" "$jobs" "$CORE" "$start_dcp" "$directive" "$subdir" > "$out/stdout.log" 2>&1 || rc=$?
fi
c6859=$(grep -c 'CRITICAL WARNING: \[Synth 8-6859\]' "$out/vivado.log")
ncw=$(grep -c '^CRITICAL WARNING:' "$out/vivado.log")
if [ -n "${OOC_FINALIZE:-}" ]; then
  # finalize only: runs made before the 12-4439 scoping carry that script-raised message; it is excluded and counted
  n4439=$(grep -c '^CRITICAL WARNING: \[Vivado 12-4439\]' "$out/vivado.log"); ncw=$((ncw - n4439))
fi
ner=$(grep -c '^ERROR:' "$out/vivado.log")
n38242=$(grep -c '^WARNING: \[Timing 38-242\]' "$out/vivado.log")
{ echo "CRITICAL WARNING [Synth 8-6859] multi-driven: $c6859"
  grep 'CRITICAL WARNING: \[Synth 8-6859\]' "$out/vivado.log"; } > "$out/multidriven.txt"
grep '^CRITICAL WARNING:' "$out/vivado.log" > "$out/critical_warnings.txt"
grep -i 'licen' "$out/vivado.log" > "$out/licence_messages.txt"
# freshness: every report / checkpoint / summary must be newer than the launch stamp
stale=$(find "$out" -maxdepth 1 \( -name '*.rpt' -o -name '*.dcp' -o -name summary.txt \) ! -newer "$out/launch.stamp" -print)
need="summary.txt synth_timing_summary.rpt synth_utilization.rpt synth_utilization_hier.rpt synth_ram_utilization.rpt synth_methodology.rpt post_synth.dcp"
[ -n "$start_dcp" ] && need="summary.txt"
if [ "$impl" = 1 ]; then need="$need route_timing_summary.rpt route_utilization.rpt route_utilization_hier.rpt route_ram_utilization.rpt route_methodology.rpt post_route.dcp"; fi
missing=""; for f in $need; do [ -s "$out/$f" ] || missing="$missing $f"; done
tclst=$(head -1 "$out/summary.txt" 2>/dev/null | awk '{print $2}')
if [ -n "${OOC_FINALIZE:-}" ]; then
  # the Tcl verdict is the 'OOC <status>' line of the run's own log (an earlier finalize may have rewritten summary line 1)
  lg=$(grep -m1 -oE '^OOC (DONE|TIMING_NOT_MET|FAILED)' "$out/vivado.log" | awk '{print $2}')
  if [ -n "$lg" ] && [ "$lg" != "$tclst" ]; then sed -i "1s/.*/status $lg/" "$out/summary.txt"; tclst=$lg; fi
fi
if [ -n "$missing" ] && ! grep -q '^status FAILED' "$out/summary.txt" 2>/dev/null; then st=FAILED; why="required report(s) missing or empty:$missing"
elif [ -n "$stale" ]; then st=FAILED; why="stale report(s) not newer than launch.stamp: $stale"
elif [ $rc -ne 0 ] || [ "$ncw" -ne 0 ] || [ "$ner" -ne 0 ]; then st=FAILED; why="rc $rc critical_warnings $ncw errors $ner multidriven_8-6859 $c6859"
elif [ "$n38242" -ne 0 ] && grep -q '^clk_src=[^ ]' "$out/ooc_options.txt" 2>/dev/null; then st=FAILED; why="$n38242 Timing 38-242 although OOC_CLK_SRC is set"
elif [ "$tclst" = DONE ] || [ "$tclst" = TIMING_NOT_MET ]; then st=$tclst; why="freshness OK (all reports newer than launch.stamp)${OOC_FINALIZE:+ [finalized by OOC_FINALIZE, vivado rc unknown, ${n4439:-0} script-raised Vivado 12-4439 excluded]}"
else st=FAILED; why="no valid summary status ('$tclst')"; fi
if [ "$st" = FAILED ] && [ ! -s "$out/summary.txt" ]; then
  # the Tcl never wrote a summary: say why (first Vivado ERROR line), e.g. an invalid placement directive
  e1=$(grep -m1 '^ERROR:' "$out/vivado.log" | cut -c1-200); [ -n "$e1" ] && why="$why; first log error: $e1"
fi
if [ "$st" = FAILED ] && [ -f "$out/summary.txt" ] && [ "$tclst" != FAILED ]; then
  sed -i "1s/.*/status FAILED/" "$out/summary.txt"
fi
{ echo "$st $(date -Iseconds) $why"; echo "$launchline"; [ -f "$out/start_dcp.txt" ] && cat "$out/start_dcp.txt"; } > "$out/status.txt"
echo "$out: $(head -1 "$out/status.txt")"
[ -f "$out/summary.txt" ] && head -5 "$out/summary.txt"
case $st in DONE) exit 0;; TIMING_NOT_MET) exit 3;; *) exit 1;; esac
