#!/bin/bash
# SPDX-License-Identifier: Apache-2.0
# Provenance: derived 2026-12-21 from cores/hbm_sweep/synth/scripts/launch_build.sh (the lab's own code). Kept: the refusals
#   (host, existing out directory, dirty tree), the board-file fetch, the input snapshot, Vivado's exit code recorded but never
#   trusted, --finish. Changed for kmer: no variant argument (always dqterm), KM_SLR, the gates in gates.sh.
# launch_build.sh: create and build the kmer bitstream in an isolated out directory. Run ON THE LAB HOST, under agentctl:
#   $HOME/lab/scripts/agentctl run --group fpga --nice 19 --mem 48G -- synth/scripts/launch_build.sh build001
#     -> synth/out_build001/{kmer.bit,bitstream.sha256,build.log,checks.log,VERSION}
#   KM_SLR=SLR0 (default) | SLR2   the engine's SLR
#   SYNTH_ONLY=1                   stop after synthesis and its checks (=== SYNTH DONE)
#   KM_SYNTH_JOBS=4 (default) .. 1  parallel syntheses: about 25 GB with 2
#   CREATE_ONLY=1                  stop after the project is created (=== CREATE DONE)
#   ALLOW_DIRTY=1                  build an uncommitted tree
#   KM_MAX_LOAD=48 (default)       refuse when the host's load + 16 is above this
#   The build reads RTL and constraints, and runs its scripts, from <out>/inputs only: a copy of the commit (ALLOW_DIRTY: of
#   the working tree) made at launch, hashed in build.log and checked again after synthesis and at the end. Read live: only
#   common/bcu1525_shell, while the project is created.
#   The bitstream is released (kmer.bit, bitstream.sha256) only with netlist_gate.ok in the out directory: run synth/scripts/netlist_gate.sh
#   on the build as soon as its synthesis is done, beside place and route. Without it the build ends FAILED with bitstream_unchecked.sha256 only.
#   launch_build.sh --finish <build_name>   re-run the post-route checks of a build that stopped at its checks gate or for want of that record
#   launch_build.sh --status <name>...      one line per build or roll: DONE, FAILED, RUNNING, WAITING, KILLED (exit 0, 1, 3, 3, 4)
set -euo pipefail

USAGE="usage: launch_build.sh <build_name>  |  --finish <build_name>  |  --status <build_or_roll_name>...   (no DDR4 variant argument: always dqterm)
  Which builds can feed launch_rolls.sh: a finished SYNTH_ONLY=1 build, or a full build whose Vivado returned after a good synthesis (DONE, or FAILED
  in implementation, timing or checks). NOT a full build that was killed during implementation: its synthesis is lost. To be safe, run SYNTH_ONLY=1 first."
SCRIPT_DIR=$(cd "$(dirname "$0")" && pwd)
source "$SCRIPT_DIR/gates.sh"
if [ "${1:-}" = --status ]; then
    shift; [ $# -ge 1 ] || { echo "FATAL: $USAGE" >&2; exit 2; }
    worst=0
    for b in "$@"; do rc=0; build_status "$(cd "$SCRIPT_DIR/../.." && pwd)/synth/out_$b" || rc=$?; [ $rc -le $worst ] || worst=$rc; done
    exit $worst
fi
# second stage: this file's copy in <out>/inputs/scripts, started by the first stage below
STAGE2=0
if [ "${1:-}" = --in-snapshot ]; then STAGE2=1; shift; fi
FINISH=0
if [ "${1:-}" = --finish ]; then FINISH=1; shift; fi
[ $# -eq 1 ] || { echo "FATAL: $USAGE" >&2; exit 2; }
BUILD_NAME=$1
[[ "$BUILD_NAME" =~ ^[A-Za-z0-9_]+$ ]] || { echo "FATAL: build name '$BUILD_NAME' must be [A-Za-z0-9_]+" >&2; exit 2; }
if [ "$STAGE2" = 1 ]; then CORE_DIR=${KM_CORE_DIR:?}; else CORE_DIR=$(cd "$SCRIPT_DIR/../.." && pwd); fi
OUT_DIR="$CORE_DIR/synth/out_${BUILD_NAME}"
refuse_variants || exit 2
export KM_SLR=${KM_SLR:-SLR0}
case "$KM_SLR" in SLR0|SLR2) ;; *) echo "FATAL: KM_SLR='$KM_SLR' is not SLR0 or SLR2" >&2; exit 2 ;; esac
case "${CREATE_ONLY:-0}" in 0|1) ;; *) echo "FATAL: CREATE_ONLY='$CREATE_ONLY' is not 0 or 1" >&2; exit 2 ;; esac
case "${SYNTH_ONLY:-0}" in 0|1) ;; *) echo "FATAL: SYNTH_ONLY='$SYNTH_ONLY' is not 0 or 1" >&2; exit 2 ;; esac
[ "$(hostname -s)" = "${KM_BUILD_HOST:-labhost}" ] || { echo "FATAL: Vivado runs on labhost only (this is $(hostname -s))" >&2; exit 2; }
require_agentctl || exit 2
export KM_CORE_DIR=$CORE_DIR
vivado_env() { set +u; source "${VIVADO_SETTINGS:-/opt/Xilinx/Vivado/2024.2/settings64.sh}"; set -u; }

if [ "$FINISH" = 1 ]; then
    [ -d "$OUT_DIR" ] || { echo "FATAL: $OUT_DIR not found" >&2; exit 1; }
    cd "$OUT_DIR"
    for f in VERSION build.log proj/MIG_VARIANT proj/KM_SLR inputs/km_shell_cdc.xdc inputs/rtl.sha256 bitstream_unchecked.sha256; do
        [ -e "$f" ] || { echo "FATAL: $OUT_DIR/$f missing (--finish needs a build of this launcher)" >&2; exit 1; }
    done
    for f in bitstream.sha256 reports_finish checks_finish.log; do
        [ ! -e "$f" ] || { echo "FATAL: $OUT_DIR/$f exists: never overwritten" >&2; exit 1; }
    done
    for g in OWN_RTL_CW_OK XDC_CW_OK; do
        grep -q "^$g" build.log || { echo "FATAL: build.log has no $g: the build did not reach its checks gate" >&2; exit 1; }
    done
    DIRTY_LIST=$(git -C "$CORE_DIR" status --porcelain -- "${BUILD_SCRIPTS[@]}")
    [ -z "$DIRTY_LIST" ] || { echo "FATAL: uncommitted change in the build scripts: $DIRTY_LIST" >&2; exit 1; }
    refuse_void "$OUT_DIR" || exit 1
    gate_netlist || exit 1          # before Vivado: a failed --finish cannot be repeated once checks_finish.log exists
    DCP=$(bit_checkpoint) || exit 1
    BIT_SRC=$(ls proj/kmer.runs/impl_1/*.bit)
    [ "$(sha256sum "$BIT_SRC" | cut -d' ' -f1)" = "$(head -1 bitstream_unchecked.sha256 | cut -d' ' -f1)" ] ||
        { echo "FATAL: $BIT_SRC is not the bitstream recorded in bitstream_unchecked.sha256" >&2; exit 1; }
    [ "$BIT_SRC" -nt "$DCP" ] || { echo "FATAL: $BIT_SRC is not newer than $DCP" >&2; exit 1; }
    export KM_SLR=$(cat proj/KM_SLR)
    vivado_env
    mark_start
    echo "WARNING: --finish runs the live synth/scripts: do not edit them until it ends" >&2
    say "=== finish $(date -Iseconds) HEAD $(git -C "$CORE_DIR" rev-parse --short=8 HEAD): checks re-run on $DCP (sha256 $(sha256sum "$DCP" | cut -d' ' -f1)) KM_SLR=$KM_SLR ==="
    gate_rtl_snapshot || exit 1
    rc=0
    vivado -mode batch -nojournal -log finish_run.log -source "$SCRIPT_DIR/postimpl_checks.tcl" \
        -tclargs "$OUT_DIR/$DCP" "$OUT_DIR/reports_finish" "$OUT_DIR/checks_finish.log" "$OUT_DIR/inputs" \
        "$OUT_DIR/proj/kmer.runs/impl_1/runme.log" > finish_run.out 2>&1 || rc=$?
    echo "finish vivado exit $rc (not trusted; checks_finish.log parsed)" >> build.log
    [ -f checks_finish.log ] || { say "FATAL: no checks_finish.log (see $OUT_DIR/finish_run.log)"; exit 1; }
    { echo "=== checks_finish.log ==="; cat checks_finish.log; } >> build.log
    grep -q '^CHECKS_OK' checks_finish.log || { say "FATAL: post-route checks failed again (see $OUT_DIR/checks_finish.log)"; exit 1; }
    gate_dqterm checks_finish.log || exit 1
    say "BUILD_OK (finish: checks re-run on ${DCP##*/}, the bitstream's checkpoint)"
    write_bitstream_sha "$(grep -m1 '^BUILD_SRC ' build.log | sed 's/^BUILD_SRC //') build=$BUILD_NAME checks=checks_finish.log" || exit 1
    say "=== DONE: $OUT_DIR (finish) ==="
    exit 0
fi

if [ "$STAGE2" = 0 ]; then
[ ! -e "$OUT_DIR" ] || { echo "FATAL: $OUT_DIR already exists: builds are never overwritten" >&2; exit 1; }
HEAD_FULL=$(git -C "$CORE_DIR" rev-parse HEAD)
VERSION=${HEAD_FULL:0:8}
RTL_HASH=$(git -C "$CORE_DIR" log -1 --format=%h "$HEAD_FULL" -- rtl)
DIRTY_LIST=$(git -C "$CORE_DIR" status --porcelain -- rtl synth/constraints "${BUILD_SCRIPTS[@]}" common/bcu1525_shell)
DIRTY=$(printf '%s' "$DIRTY_LIST" | grep -c . || true)
if [ "$DIRTY" != 0 ] && [ "${ALLOW_DIRTY:-0}" != 1 ]; then
    { echo "FATAL: $DIRTY uncommitted change(s): VERSION $VERSION would not name the tree (ALLOW_DIRTY=1 overrides):"; echo "$DIRTY_LIST"; } >&2
    exit 1
fi
require_load 16 || exit 2
mkdir "$OUT_DIR"
cd "$OUT_DIR"
say "# $(hostname -s) $(date -Iseconds) kmer launch_build.sh $BUILD_NAME"
mark_start
say "BUILD_SRC HEAD=$HEAD_FULL VERSION=$VERSION RTL_HASH=$RTL_HASH dirty=$DIRTY SYNTH_ONLY=${SYNTH_ONLY:-0} CREATE_ONLY=${CREATE_ONLY:-0}"
[ -z "$DIRTY_LIST" ] || say "$(echo "$DIRTY_LIST" | sed 's/^/BUILD_SRC dirty: /')"
say "MIG_VARIANT: dqterm   KM_SLR: $KM_SLR"
echo "$VERSION" > VERSION
say "$(host_line)"
[ $(( $(available_gb) - $(reserved_gb) - 48 )) -ge "$FREE_GB" ] || say "WARNING: a 48G build may leave less than $FREE_GB GB available on this host"
# from here on RTL, constraints and scripts come from inputs/, not from the live tree
REV=$HEAD_FULL; [ "$DIRTY" = 0 ] || REV=worktree
snapshot_inputs "$CORE_DIR" "$REV" || exit 1
snapshot_scripts "$CORE_DIR" "$REV" || exit 1
exec "$OUT_DIR/inputs/scripts/launch_build.sh" --in-snapshot "$BUILD_NAME"
fi

[ "$SCRIPT_DIR" = "$OUT_DIR/inputs/scripts" ] || { echo "FATAL: --in-snapshot is for the launcher's own use" >&2; exit 2; }
cd "$OUT_DIR"
trap_end
gate_scripts_snapshot || exit 1
VERSION=$(cat VERSION)
SRC_LINE=$(grep -m1 '^BUILD_SRC ' build.log)
T_START=$(date +%s)
"$CORE_DIR/common/bcu1525_shell/synth/fetch_board_files.sh" | tee board_files.log
vivado_env
say "VIVADO: $(vivado -version 2>/dev/null | head -1)"

say "=== create_project $(date -Iseconds) ==="
rc=0
vivado -mode batch -nojournal -log create.log -source "$SCRIPT_DIR/create_project.tcl" -tclargs "$OUT_DIR" "$VERSION" > create.out 2>&1 || rc=$?
echo "create_project exit $rc (not trusted; create.log parsed)" >> build.log
grep -E '^(FATAL|CONSTRS_1|CONSTRS_OK|MIG_DQTERM_ORDER|KM_SLR|KM_READ_THREADS|RTL_SOURCES|RTL_REF_OK|RS_MODE|ADDRESS_MAP_OK|BD41_1354|CLOCK_OK|PORT_META_OK)' create.log | tee -a build.log || true
grep -q '^CREATE_PROJECT_OK' create.log || { say "FATAL: create_project failed (see $OUT_DIR/create.log)"; exit 1; }
grep -q '^MIG_DQTERM_ORDER: km_dq_term.xdc last' create.log || { say "FATAL: create.log has no MIG_DQTERM_ORDER line"; exit 1; }
if [ "${CREATE_ONLY:-0}" = 1 ]; then gate_rtl_snapshot || exit 1; say "=== CREATE DONE: $OUT_DIR ==="; exit 0; fi

say "=== build $(date -Iseconds) ==="
MODE=(); [ "${SYNTH_ONLY:-0}" = 0 ] || MODE=(synth_only)
rc=0
vivado -mode batch -nojournal -log build_run.log -source "$SCRIPT_DIR/build.tcl" -tclargs "$OUT_DIR" "${MODE[@]}" > build_run.out 2>&1 || rc=$?
echo "build exit $rc (not trusted; build_run.log parsed) $(date -Iseconds)" >> build.log
grep -E '^(FATAL|SHELL_CDC_POST_SYNTH|MIG_DQTERM_POST_SYNTH|XDC_MATCH|POST_SYNTH|TIMING:|CLOCK_GATE_OK|BITSTREAM:)' build_run.log | tee -a build.log || true

gates_post_synth || exit 1
if [ "${SYNTH_ONLY:-0}" = 1 ]; then
    gate_xdc_cw proj/kmer.runs/synth_1/runme.log || exit 1
    grep -q '^SYNTH_OK' build_run.log || { say "FATAL: synth-only build failed (see $OUT_DIR/build_run.log)"; exit 1; }
    say "=== SYNTH DONE: $OUT_DIR ==="
    exit 0
fi
gate_xdc_cw proj/kmer.runs/synth_1/runme.log proj/kmer.runs/impl_1/runme.log || exit 1
write_unchecked_sha
if [ -f checks.log ]; then { echo "=== checks.log ==="; cat checks.log; } >> build.log; fi
grep -q '^BUILD_OK' build_run.log || { say "FATAL: build failed (see $OUT_DIR/build_run.log, checks.log; if only the checks failed and the reason is understood: launch_build.sh --finish $BUILD_NAME)"; exit 1; }
gate_dqterm checks.log || exit 1
say "BUILD_OK"
write_bitstream_sha "${SRC_LINE#BUILD_SRC } build=$BUILD_NAME" || exit 1
say "WALL: $(( $(date +%s) - T_START )) s"
say "=== DONE: $OUT_DIR ==="
