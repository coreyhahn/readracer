#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
# Co-simulation through the real host files (Gate 2 Task 11): FASTQ -> km_host pack -> tb_km_shell in file mode (km_buf and
# km_top, NL 16 / NV 8 / NHM 4) -> km_check -> km_host classify --backend file: -> the oracle's lines. No card.
#
#   sw/cosim.sh [--label NAME] [--jobs 8] [--allow-dirty]        on labhost, under agentctl run --group fpga --nice 19 --mem 40G
#
# Four cases, each the first 2,000 fragments of a 1 M cut on the main index in two batches of 1,000:
#   hmp, zymo    pairs, TRACE 0        hmp_se   single-end reads (mate 1), TRACE 0        hmp_trace   the pairs of hmp, TRACE 1
# and one control, `flip`: hmp_trace on an image with one bit flipped, chosen by the model so that a CALL changes. The checker
# must name the fragments and find nothing else, and the returned TRACE must lead to the flipped channel and line (sw/cosim.py).
# Last line "COSIM 4/4 PASS" and exit 0 only if every part named in PARTS ran in this run and passed, the control included, and
# neither the sources nor the binaries changed meanwhile.
# Work directory .scratch/cosim/<label>, evidence in evidence/gate2/t11/<label>: both must not exist. Nothing is read from an
# earlier run and nothing is removed. Label: default run_<UTC time>.
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/env.sh"
cd "$KM_CORE"
die() { echo "cosim.sh: $*" >&2; exit 2; }

LABEL="run_$(date -u +%Y%m%dT%H%M%SZ)"; JOBS=8; DIRTY=0
while [ $# -gt 0 ]; do
    case "$1" in
        --label) LABEL="${2:?}"; shift 2;;
        --jobs) JOBS="${2:?}"; shift 2;;
        --allow-dirty) DIRTY=1; shift;;
        *) die "unknown option $1";;
    esac
done
[[ "$LABEL" =~ ^[A-Za-z0-9_.-]+$ ]] || die "label $LABEL"
[ "$(hostname -s)" = "${KM_BUILD_HOST:-labhost}" ] || die "runs on labhost only"
N=2000; BATCH=1000
CASES=(hmp zymo hmp_se hmp_trace)
PARTS=(build extid prep_hmp prep_zymo prep_hmp_se flip_image "${CASES[@]/#/case_}" control_flip)
W="$KM_CORE/.scratch/cosim/$LABEL"; EVD="$KM_CORE/evidence/gate2/t11/$LABEL"
SRC=(rtl tb ref sw)
DB=data/index_main/db; CMP=data/model_out/compare; SHA=evidence/gate0/model_vs_oracle/step4_2026-11-27
OBJ=obj_dir_cosim_nl16; BIN="$KM_CORE/tb/$OBJ/Vtb_km_shell"; HOST="$KM_CORE/sw/host/build/km_host"

sources() { git ls-files -z -- "${SRC[@]}" | sort -z | xargs -0 sha256sum | sha256sum | cut -c1-64; }
dirt() { git status --porcelain -- "${SRC[@]}"; }
[ -d "$DB" ] || die "no $KM_CORE/$DB (link data/ to the main tree's)"
[ "$DIRTY" = 1 ] || [ -z "$(dirt)" ] || { dirt >&2; die "uncommitted changes under ${SRC[*]}"; }
mkdir -p "$KM_CORE/.scratch/cosim" "$KM_CORE/evidence/gate2/t11"
exec 9> "$KM_CORE/.scratch/cosim/lock"
flock -n 9 || die "another cosim.sh runs in this tree"
[ ! -e "$W" ] && [ ! -e "$EVD" ] || die "$W or $EVD exists: stale output is never used, take another --label"
mkdir "$W" "$EVD" "$W/ok" "$W/log"
# the model's cache of the index's sha256 (keyed by size and mtime): a copy, so that data/ is not written
cp data/vectors_provisional/.cache.json "$W/cache.json"
export KM_VECTORS_CACHE="$W/cache.json"
SOURCES0="$(sources)"; DIRTY0="$(dirt | wc -l)"
LOG="$EVD/cosim.log"
say() { echo "$*" | tee -a "$LOG"; }
say "# $(hostname -s) $(date -Iseconds) $(verilator --version) HEAD $(git rev-parse HEAD) dirty=$DIRTY0 sources $SOURCES0"
say "# git tree of cores/kmer/rtl at HEAD: $(git rev-parse HEAD:./rtl) (a bitstream counts as covered only if it was built from this tree)"
say "# sw/cosim.sh --label $LABEL --jobs $JOBS; sim, NL 16 / NV 8 / NHM 4, memory model 3; $(free -g | awk '/^Mem/{print $7}') GB available"

# ------------------------------------------------------------------------------------------------ parts
part_build() {
    kmpy -c 'import numpy; print("numpy", numpy.__version__)'      # makes this host's venv before the parts share it
    make -C sw/host -j "$JOBS"
    make -C tb build_shell SHELL_DIR16=$OBJ JOBS="$JOBS"
    sha256sum "$HOST" "$BIN" > "$W/binaries.sha256"
}

part_extid() { kmpy sw/cosim.py extid --db "$DB" --out "$W/extid"; }

prep() {  # <case> <cut> <set name> [perf_set options]: the FASTQ heads, the sparse images, the testbench's files
    local c=$1 cut=$2 set=$3 m; shift 3
    mkdir "$W/$c"
    for m in 1 2; do head -n $((4 * N)) "data/reads/$cut/${cut}_1000000_$m.fastq" > "$W/$c/$m.fastq"; done
    kmpy ref/perf_set.py --sets "${cut%_mock}" --n $N "$@" --out "$W/$c/sets" --counts-json "$W/$c/set.json"
    kmpy ref/tbprep.py "$W/$c/sets/$set" "$W/$c/gen"
    ln -s "sets/$set" "$W/$c/set"
}
part_prep_hmp()    { prep hmp hmp_mock perf_hmp; }
part_prep_zymo()   { prep zymo zymo_mock perf_zymo; }
part_prep_hmp_se() { prep hmp_se hmp_mock perf_hmp_se --single-end mate1; }

part_flip_image() { kmpy sw/cosim.py flip --set "$W/hmp/set" --gen "$W/hmp/gen" --out "$W/flip_db" --json "$EVD/flip.json"; }

run_case() {  # <name> <prepared case> <cut>_<mode> <trace> <database> [--flip F]
    local c=$1 p="$W/$2" ref=$3 t=$4 db=$5 d="$W/run_$1" cut=${3%_*} fq tr=(); shift 5
    mkdir "$d"
    fq=(--fq1 "$p/1.fastq"); [ "${ref##*_}" = single ] || fq+=(--fq2 "$p/2.fastq")
    [ "$t" = 0 ] || tr=(--trace)
    "$HOST" pack "${fq[@]}" --batch-frags $BATCH --out "$d/in.bin" --batches "$d/batches.pack" --threads 2
    kmpy sw/cosim.py input --set "$p/set" --in-bin "$d/in.bin" --batches "$d/batches.pack"
    kmpy sw/cosim.py batches --in "$d/batches.pack" --out "$d/batches" --trace "$t"
    { echo "# $(hostname -s) $(date -Iseconds) $c"
      "$BIN" "+in_bin=$d/in.bin" "+batches=$d/batches" "+db=$db" "+out_bin=$d/out.bin" "+counters=$d/counters.json" +verilator+seed+1
    } > "$EVD/$c.sim.log" 2>&1 || { tail -5 "$EVD/$c.sim.log"; return 1; }
    grep '^PASS tb_km_shell file NL16 M3 (2 batches, 2000 fragments' "$EVD/$c.sim.log"
    if grep '%Warning\|%Error\|%Fatal' "$EVD/$c.sim.log"; then return 1; fi
    cp "$d/counters.json" "$EVD/$c.counters.json"
    (cd "$d" && sha256sum in.bin batches out.bin counters.json)
    # every check runs, whatever the one before says: a finding is analysed from all of them
    local bad=0
    kmpy sw/cosim.py records --set "$p/set" --expect "data/expect/${cut}_1M_main_${ref##*_}" --db "$DB" --batches "$d/batches" \
        --out-bin "$d/out.bin" --counters "$d/counters.json" --trace "$t" "$@" || bad=1
    "$HOST" classify "${fq[@]}" --extid "$W/extid" --threads 2 --batch-frags $BATCH "${tr[@]}" --out "$d/lines" --calls "$d/calls" \
        --stamps "$d/stamps" --counters "$d/host.json" --escalate-cmd "exec '$UV' run --project '$KM_CORE' --frozen python -I sw/km_escalate.py --db $DB" \
        --model-timeout-s 600 --backend "file:$d/out.bin" || bad=1
    kmpy sw/cosim.py text --lines "$d/lines" --oracle "$CMP/${cut}_main_${ref##*_}/oracle_t1.txt" --oracle-sha "$SHA/${cut}_main_${ref##*_}.sha256" \
        --n $N --trace "$t" "$@" || bad=1
    kmpy sw/cosim.py host --calls "$d/calls" --counters "$d/host.json" --expect "data/expect/${cut}_1M_main_${ref##*_}" --db "$DB" \
        --set "$p/set" --trace "$t" "$@" || bad=1
    return $bad
}
part_case_hmp()       { run_case hmp       hmp    hmp_mock_paired  0 "$W/hmp/gen"; }
part_case_zymo()      { run_case zymo      zymo   zymo_mock_paired 0 "$W/zymo/gen"; }
part_case_hmp_se()    { run_case hmp_se    hmp_se hmp_mock_single  0 "$W/hmp_se/gen"; }
part_case_hmp_trace() { run_case hmp_trace hmp    hmp_mock_paired  1 "$W/hmp/gen"; }
part_control_flip()   { run_case flip      hmp    hmp_mock_paired  1 "$W/flip_db" --flip "$EVD/flip.json"; }

# ------------------------------------------------------------------------------------------------ the run
# run_parts <part>...: all at once. A part passes when its subshell, under set -e, reaches its end; only then ok/<part> exists.
FAILED=0
run_parts() {
    local p
    for p in "$@"; do
        ( set -euo pipefail; exec 9>&-; "part_$p"; : > "$W/ok/$p" ) > "$W/log/$p.log" 2>&1 < /dev/null &
    done
    wait
    for p in "$@"; do
        if [ -e "$W/ok/$p" ]; then say "PART $p ok"; else say "PART $p FAILED"; FAILED=1; fi
        # km_host's rate (KM_HOST) is no figure here: records from a file, a shared host
        grep -E '^(OK|FAIL|MISMATCH|PASS|PACK|TBPREP|BUILD OK)|%Fatal|Error|error:|km_host:|cosim' "$W/log/$p.log" | sed "s/^/  /" | tee -a "$LOG" || true
        cp "$W/log/$p.log" "$EVD/$p.log"
    done
    [ $FAILED = 0 ] || { say "COSIM FAIL (parts not run are failures: $(for p in "${PARTS[@]}"; do [ -e "$W/ok/$p" ] || echo -n "$p "; done))"; exit 1; }
}
run_parts build
run_parts extid prep_hmp prep_zymo prep_hmp_se
run_parts flip_image
run_parts "${CASES[@]/#/case_}" control_flip

# ------------------------------------------------------------------------------------------------ the verdict
ok=0
for p in "${PARTS[@]}"; do [ -e "$W/ok/$p" ] || { say "COSIM FAIL (part $p did not run)"; exit 1; }; done
for c in "${CASES[@]}"; do
    [ "$(grep -c '^OK \(input\|batches\|records\|text\|host\): ' "$W/log/case_$c.log")" = 5 ] && ok=$((ok + 1)) || say "case $c: not every check reported"
done
[ "$(grep -c '^OK \(input\|batches\|records\|text\|host\): ' "$W/log/control_flip.log")" = 5 ] || { say "COSIM FAIL (control flip: not every check reported)"; exit 1; }
[ "$(sources)" = "$SOURCES0" ] || { say "COSIM FAIL (a source file changed during the run)"; exit 1; }
sha256sum --quiet -c "$W/binaries.sha256" || { say "COSIM FAIL (a binary changed during the run)"; exit 1; }
sed "s|$KM_CORE/||" "$W/binaries.sha256" | sed 's/^/# /' >> "$LOG"
say "CONTROL flip found: $(grep '^OK records' "$W/log/control_flip.log" | cut -d: -f2-)"
[ $ok = ${#CASES[@]} ] || { say "COSIM $ok/${#CASES[@]} FAIL"; exit 1; }
[ "$DIRTY0" = 0 ] || { say "COSIM $ok/${#CASES[@]} PASS (dirty tree)"; exit 0; }
say "COSIM $ok/${#CASES[@]} PASS"
