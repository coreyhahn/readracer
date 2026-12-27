#!/bin/bash
# SPDX-License-Identifier: Apache-2.0
# Provenance: derived 2026-12-21 from cores/hbm_sweep/synth/scripts/launch_rolls.sh (the lab's own code). Kept: the full-recipe
#   re-implementation of a synthesised project, one fresh out directory per directive, in parallel; rsync, not cp. Changed for
#   kmer: dqterm only, the source build's input snapshot is copied with its project, the gates in gates.sh.
# launch_rolls.sh <src_build> <directive>...   e.g.  launch_rolls.sh build001 Explore ExtraNetDelay_high AltSpreadLogic_high
#   -> synth/out_<src_build>_<TAG>_<directive>/ (TAG default r). Run ON THE LAB HOST, without agentctl: it starts every roll under agentctl in
#   a scope of its own (group fpga, nice 19, 32G: an out-of-memory kill ends one roll) and returns.
#   Status: launch_build.sh --status <src_build>_<TAG>_<directive>...
#   Refused: more than 4 rolls and builds together (8 threads each); less than 128 GB available on the host after 32G per roll and
#   what running kmer builds may still take; host load + 8 per roll above KM_MAX_LOAD (default 48).
#   KM_ROLL_GB=32 (default) or more. The SLR, the RTL snapshot and the constraints are the source build's: KM_SLR needs a new build.
#   A roll is released only with the netlist gate's record of its synthesis (gates.sh): run netlist_gate.sh on <src_build> beside the rolls;
#   each roll copies <src_build>'s record at its end. A roll that ends before it: launch_build.sh --finish <roll>.
#   The scripts are those of HEAD, copied into each roll's inputs/scripts and run from there.
set -euo pipefail
ONE=0
if [ "${1:-}" = --one ]; then ONE=1; shift; fi     # one roll, inside its scope: this script's own use
[ $# -ge 2 ] || { echo "FATAL: usage: [TAG=r] [KM_ROLL_GB=32] launch_rolls.sh <src_build> <directive>...   (on labhost, without agentctl)
  <src_build>: a finished SYNTH_ONLY=1 build, or a full build whose Vivado returned after a good synthesis (DONE, or FAILED in implementation,
  timing or checks). NOT a full build that was killed during implementation: its build.log lacks the synthesis gates' lines." >&2; exit 2; }
SRC_NAME=$1; shift
TAG=${TAG:-r}
[[ "$TAG" =~ ^[A-Za-z0-9]+$ ]] || { echo "FATAL: TAG '$TAG' must be alphanumeric" >&2; exit 2; }
SCRIPT_DIR=$(cd "$(dirname "$0")" && pwd)
if [ "$ONE" = 1 ]; then CORE_DIR=${KM_CORE_DIR:?}; else CORE_DIR=$(cd "$SCRIPT_DIR/../.." && pwd); fi
SYNTH_DIR="$CORE_DIR/synth"
SRC_DIR="$SYNTH_DIR/out_${SRC_NAME}"
source "$SCRIPT_DIR/gates.sh"
refuse_variants || exit 2
export TAG KM_CORE_DIR=$CORE_DIR

# runs in the roll's out directory; every step's failure ends it (set -e is off inside an `||` caller)
one_roll() {
    local D=$1 rc=0
    vivado -mode batch -nojournal -log build_run.log -source "$SCRIPT_DIR/build.tcl" -tclargs "$PWD" roll "$D" > build_run.out 2>&1 || rc=$?
    echo "roll vivado exit $rc (not trusted; build_run.log parsed) $(date -Iseconds)" >> build.log
    grep -E '^(FATAL|ROLL_SYNTH|FULL_IMPL_CFG|SHELL_CDC_POST_SYNTH|MIG_DQTERM_POST_SYNTH|XDC_MATCH|POST_SYNTH|TIMING:|CLOCK_GATE_OK|BITSTREAM:)' build_run.log >> build.log || true
    gates_post_synth roll || return 1
    gate_xdc_cw proj/kmer.runs/impl_1/runme.log || return 1
    write_unchecked_sha
    if [ -f checks.log ]; then { echo "=== checks.log ==="; cat checks.log; } >> build.log; fi
    grep -q '^BUILD_OK' build_run.log || { say "FATAL: roll $D failed (see $PWD/build_run.log, checks.log)"; return 1; }
    gate_dqterm checks.log || return 1
    say "BUILD_OK"
    write_bitstream_sha "roll=${TAG}_$D roll_$(grep -m1 -o "HEAD=[0-9a-f]*" <<< "$(grep -m1 "^ROLL_SRC " build.log)") synthesis of $SRC_NAME: ${SRC_LINE#BUILD_SRC }" || return 1
    say "=== DONE: $PWD ==="
}

if [ "$ONE" = 1 ]; then
    D=$1; OUT="$SYNTH_DIR/out_${SRC_NAME}_${TAG}_${D}"
    [ "$SCRIPT_DIR" = "$OUT/inputs/scripts" ] || { echo "FATAL: --one is for the launcher's own use" >&2; exit 2; }
    cd "$OUT"
    mark_start
    MSG=$( { require_agentctl && require_scope_mem "$ROLL_GB" 1; } 2>&1) || { say "$MSG"; exit 2; }
    gate_scripts_snapshot || exit 1
    SRC_LINE=$(grep -m1 '^BUILD_SRC ' build.log)
    # rsync, NOT `cp -a`: copy_file_range on this NFS mount can hang
    rsync -a --exclude 'proj/kmer.runs/impl_1/' --exclude 'inputs/scripts/' --exclude 'inputs/scripts.sha256' "$SRC_DIR/VERSION" "$SRC_DIR/inputs" "$SRC_DIR/proj" "$OUT/" ||
        { say "FATAL: copying $SRC_DIR failed"; exit 1; }
    set +u; source "${VIVADO_SETTINGS:-/opt/Xilinx/Vivado/2024.2/settings64.sh}"; set -u
    one_roll "$D" || exit 1
    exit 0
fi

VALID=" Default Explore ExtraTimingOpt SpreadLogic_high SpreadLogic_medium SpreadLogic_low AltSpreadLogic_high AltSpreadLogic_medium AltSpreadLogic_low ExtraNetDelay_high ExtraNetDelay_medium ExtraNetDelay_low SSI_SpreadSLLs_high SSI_HighUtilSLRs SSI_ExtraTimingOpt SSI_BalanceSLRs "
declare -A SEEN=()
for D in "$@"; do
    [[ "$VALID" == *" $D "* ]] || { echo "FATAL: '$D' is not a valid Vivado 2024.2 placement directive ($VALID)" >&2; exit 2; }
    [ -z "${SEEN[$D]:-}" ] || { echo "FATAL: directive $D given twice" >&2; exit 2; }
    SEEN[$D]=1
    [ ! -e "$SYNTH_DIR/out_${SRC_NAME}_${TAG}_${D}" ] || { echo "FATAL: out_${SRC_NAME}_${TAG}_${D} exists: never overwritten" >&2; exit 1; }
done
[ $# -le 4 ] || { echo "FATAL: $# rolls at 8 threads each: at most 4 (32 threads on labhost)" >&2; exit 2; }
[ "$(hostname -s)" = "${KM_BUILD_HOST:-labhost}" ] || { echo "FATAL: Vivado runs on labhost only (this is $(hostname -s))" >&2; exit 2; }
ROLL_MEM=${KM_ROLL_GB:-$ROLL_GB}
[[ "$ROLL_MEM" =~ ^[0-9]+$ ]] && [ "$ROLL_MEM" -ge "$ROLL_GB" ] || { echo "FATAL: KM_ROLL_GB='$ROLL_MEM': a roll needs at least $ROLL_GB (GB)" >&2; exit 2; }
RUNNING=$(running_builds)
NRUN=$(grep -c . <<< "$RUNNING" || true)
[ $(( $# + NRUN )) -le 4 ] || { echo "FATAL: $NRUN build(s) or roll(s) running: at most $(( NRUN < 4 ? 4 - NRUN : 0 )) rolls beside them:"$'\n'"$RUNNING" >&2; exit 2; }
echo "$(host_line)"
require_load $(( 8 * $# )) || exit 2
require_free_mem $(( ROLL_MEM * $# )) || exit 2
[ -x "$AGENTCTL" ] || { echo "FATAL: $AGENTCTL not found" >&2; exit 2; }
for f in proj/kmer.xpr VERSION build.log inputs/km_shell_cdc.xdc inputs/rtl.sha256 proj/KM_SLR proj/MIG_VARIANT; do
    [ -e "$SRC_DIR/$f" ] || { echo "FATAL: $SRC_DIR/$f not found" >&2; exit 1; }
done
refuse_void "$SRC_DIR" || exit 1
[ "$(cat "$SRC_DIR/proj/MIG_VARIANT")" = dqterm ] || { echo "FATAL: $SRC_DIR is not a dqterm build" >&2; exit 1; }
for g in RTL_SNAPSHOT_OK OWN_RTL_CW_OK POST_SYNTH_OK XDC_CW_OK; do
    grep -q "^$g" "$SRC_DIR/build.log" || { echo "FATAL: $SRC_DIR/build.log has no $g: its synthesis did not pass every gate" >&2; exit 1; }
done
[ -z "$(git -C "$CORE_DIR" status --porcelain -- "${BUILD_SCRIPTS[@]}")" ] || { echo "FATAL: uncommitted change in the build scripts" >&2; exit 1; }
HEAD_FULL=$(git -C "$CORE_DIR" rev-parse HEAD)
SRC_LINE=$(grep -m1 '^BUILD_SRC ' "$SRC_DIR/build.log")
SNAP_LINE=$(grep -m1 '^RTL_SNAPSHOT: ' "$SRC_DIR/build.log")

NAMES=()
for D in "$@"; do
    NAME="${SRC_NAME}_${TAG}_${D}"; OUT="$SYNTH_DIR/out_$NAME"
    mkdir "$OUT"
    (
        cd "$OUT"
        {
            echo "# $(hostname -s) $(date -Iseconds) kmer launch_rolls.sh $SRC_NAME ${TAG}_$D"
            echo "ROLL_SRC $SRC_DIR roll_HEAD=$HEAD_FULL"
            echo "$SRC_LINE"
            echo "$SNAP_LINE"
            echo "MIG_VARIANT: dqterm   KM_SLR: $(cat "$SRC_DIR/proj/KM_SLR")"
        } > build.log
        snapshot_scripts "$CORE_DIR" "$HEAD_FULL" > /dev/null
    ) || { echo "FATAL: $OUT could not be prepared (see its build.log)" >&2; exit 1; }
    setsid nohup "$AGENTCTL" run --group fpga --nice 19 --mem "${ROLL_MEM}G" -- \
        "$OUT/inputs/scripts/launch_rolls.sh" --one "$SRC_NAME" "$D" > "$OUT/launch.out" 2>&1 < /dev/null &
    NAMES+=("$NAME")
done
for _ in $(seq 20); do
    n=0; for NAME in "${NAMES[@]}"; do ! grep -q '^LAUNCHER ' "$SYNTH_DIR/out_$NAME/build.log" || n=$((n + 1)); done
    [ $n -lt ${#NAMES[@]} ] || break
    sleep 1
done
"$SCRIPT_DIR/launch_build.sh" --status "${NAMES[@]}" || true
echo "=== rolls of $SRC_NAME started, ${ROLL_MEM}G each. Status: $SCRIPT_DIR/launch_build.sh --status ${NAMES[*]}"
