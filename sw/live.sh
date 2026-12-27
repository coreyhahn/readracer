#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
# Provenance: the skeleton (labels, hashes, parts, verdict) follows sw/cosim.sh of this core (Gate 2 Task 11).
# The real host tools on the simulated shell, live over a socket (Gate 2 Task 11b): km_host's rings, km_card, km_load and
# km_session's LOOPBACK and ABORT steps against km_buf and km_top (NL 16 / NV 8 / NHM 4). No card. sw/live.py lists the cases.
#
#   sw/live.sh [--label NAME] [--par 4] [--out DIR] [--allow-dirty]      on labhost, under agentctl run --group fpga --nice 19 --mem 24G
#
# Last line "LIVE 10/10 PASS, 10/10 FAULTS CAUGHT" and exit 0 only if every part ran in this run and passed, and neither the sources
# nor the binaries changed meanwhile. Work directory .scratch/live/<label>, evidence in <--out>/<label> (default evidence/gate2/t11b): both must
# not exist. Nothing is removed. km_host is always built anew: NFS file times are not trusted.
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/env.sh"
cd "$KM_CORE"
die() { echo "live.sh: $*" >&2; exit 2; }

LABEL="run_$(date -u +%Y%m%dT%H%M%SZ)"; PAR=4; DIRTY=0; OUT=evidence/gate2/t11b
while [ $# -gt 0 ]; do
    case "$1" in
        --label) LABEL="${2:?}"; shift 2;;
        --par) PAR="${2:?}"; shift 2;;                      # cases at a time, about two threads each
        --out) OUT="${2:?}"; shift 2;;                      # below cores/kmer
        --allow-dirty) DIRTY=1; shift;;
        *) die "unknown option $1";;
    esac
done
[[ "$LABEL" =~ ^[A-Za-z0-9_.-]+$ ]] || die "label $LABEL"
[ "$(hostname -s)" = "${KM_BUILD_HOST:-labhost}" ] || die "runs on labhost only"
GOOD=(full_ring starve ring_cut long card vectors full host escalate early_end)
FAULTS=(neg_host_early_doorbell neg_host_lost_doorbell neg_host_lost_count neg_host_offset_out_tail neg_host_offset_lines neg_host_offset_n_frags
        neg_card_early_doorbell neg_card_lost_doorbell neg_card_offset_l2 neg_card_offset_tax)
W="$KM_CORE/.scratch/live/$LABEL"; EVD="$KM_CORE/$OUT/$LABEL"
SRC=(rtl tb ref sw)
BINS=(sw/host/build/km_host tb/obj_dir_live_nl16/Vtb_km_live)

sources() { git ls-files -z -- "${SRC[@]}" | sort -z | xargs -0 sha256sum | sha256sum | cut -c1-64; }
dirt() { git status --porcelain -- "${SRC[@]}"; }
[ -d data/index_main/db ] || die "no data/index_main/db (link data/ to the main tree's)"
[ "$DIRTY" = 1 ] || [ -z "$(dirt)" ] || { dirt >&2; die "uncommitted changes under ${SRC[*]}"; }
mkdir -p "$KM_CORE/.scratch/live" "$KM_CORE/$OUT"
exec 9> "$KM_CORE/.scratch/live/lock"
flock -n 9 || die "another live.sh runs in this tree"
[ ! -e "$W" ] && [ ! -e "$EVD" ] || die "$W or $EVD exists: take another --label"
mkdir "$W" "$EVD" "$W/ok" "$W/run"
cp data/vectors_provisional/.cache.json "$W/cache.json"     # the model's cache of the index's sha256: data/ is not written
export KM_VECTORS_CACHE="$W/cache.json"
SOURCES0="$(sources)"
LOG="$EVD/live.log"
say() { echo "$*" | tee -a "$LOG"; }
say "# $(hostname -s) $(date -Iseconds) $(verilator --version) HEAD $(git rev-parse HEAD) dirty=$(dirt | wc -l) sources $SOURCES0"
say "# rtl tree $(git rev-parse "HEAD:./rtl") sw/host tree $(git rev-parse "HEAD:./sw/host")"
say "# sw/live.sh --label $LABEL --par $PAR --out $OUT; sim, NL 16 / NV 8 / NHM 4, memory model 3; $(free -g | awk '/^Mem/{print $7}') GB available"

# part <name> <command...>: ok/<name> exists only when the command has ended with 0
part() {
    local n=$1; shift
    if ( exec 9>&-; "$@" ) > "$EVD/$n.log" 2>&1 < /dev/null; then : > "$W/ok/$n"; fi
}
report() {  # <name>...
    local n
    for n in "$@"; do
        if [ -e "$W/ok/$n" ]; then say "PART $n ok"; else say "PART $n FAILED"; fi
        grep -E '^(OK|FAIL|PASS|TIME|BUILD OK|LINT CLEAN)|passed|failed|%Fatal|Error' "$EVD/$n.log" | sed 's/^/  /' | tee -a "$LOG" || true
    done
}
build() {
    kmpy -c 'import numpy; print("numpy", numpy.__version__)' && make -B -C sw/host -j 8 && make -C tb lint_live build_live JOBS=8 EVD_ROOT="$EVD"
}
regmap() { kmpy -m pytest sw/tests/test_reg_map.py -q -p no:cacheprovider; }
one() { timeout 3000 "$UV" run --project "$KM_CORE" --frozen python -I sw/live.py case --work "$W" --evd "$EVD" --name "$1"; }

part build build; report build
part regmap regmap; report regmap
part prep kmpy sw/live.py prep --work "$W"; report prep
[ -e "$W/ok/build" ] && [ -e "$W/ok/prep" ] || { say "LIVE FAIL (nothing to run)"; exit 1; }
sha256sum "${BINS[@]}" > "$W/binaries.sha256"
for n in "${GOOD[@]}" "${FAULTS[@]}"; do
    while [ "$(jobs -rp | wc -l)" -ge "$PAR" ]; do wait -n || true; done
    part "$n" one "$n" &
done
wait
report "${GOOD[@]}" "${FAULTS[@]}"

count() { local n k=0; for n in "$@"; do [ -e "$W/ok/$n" ] && tail -1 "$EVD/$n.log" | grep -q "^OK $n: " && k=$((k + 1)); done; echo $k; }
sed 's/^/# /' "$W/binaries.sha256" >> "$LOG"
[ "$(sources)" = "$SOURCES0" ] || { say "LIVE FAIL (a source file changed during the run)"; exit 1; }
sha256sum --quiet -c "$W/binaries.sha256" || { say "LIVE FAIL (a binary changed during the run)"; exit 1; }
g=$(count "${GOOD[@]}"); f=$(count "${FAULTS[@]}")
[ -e "$W/ok/regmap" ] && [ "$g" = ${#GOOD[@]} ] && [ "$f" = ${#FAULTS[@]} ] || { say "LIVE FAIL: $g/${#GOOD[@]} cases, $f/${#FAULTS[@]} faults caught, register map $([ -e "$W/ok/regmap" ] && echo ok || echo FAILED)"; exit 1; }
say "LIVE $g/${#GOOD[@]} PASS, $f/${#FAULTS[@]} FAULTS CAUGHT$([ -z "$(dirt)" ] || echo ' (dirty tree)')"
