#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
# Task 4 Step 3: the lookup-cost statistics runs (model, t_max unbounded), 8 runs, 4 at a time (1 thread each), then the
# per-run summaries and sizing.txt.
#   the eight runs into data/model_out/stats (git-ignored), then the summaries into JSON_DIR if one is given:
#                         agentctl run --group fpga --nice 19 --mem 40G -- sw/run_stats.sh run [JSON_DIR]
#   summaries only:       sw/run_stats.sh summarise JSON_DIR   (from the existing .npz)
# JSON_DIR is always explicit and must not hold a stats_*.json or sizing.txt yet: an existing one is refused (exit 2,
# REFUSED naming the file) before anything runs, so the committed evidence/gate0/sizing is never written over (final fix
# wave, I3). The committed files were made by the commands in evidence/gate0/sizing/README.md.
set -euo pipefail
cd "$(dirname "$0")/.."
NAMES="hmp_mock_small zymo_mock_small hmp_mock_small_se zymo_mock_small_se hmp_mock_main zymo_mock_main hmp_mock_main_se zymo_mock_main_se"

refuse_existing() {  # JSON_DIR: exit 2 if any output of summarise is already there
  local dir="$1" n
  for n in $NAMES; do
    [ ! -e "$dir/stats_$n.json" ] || { echo "REFUSED: $dir/stats_$n.json exists; summaries are written only into a new JSON_DIR" >&2; exit 2; }
  done
  [ ! -e "$dir/sizing.txt" ] || { echo "REFUSED: $dir/sizing.txt exists; summaries are written only into a new JSON_DIR" >&2; exit 2; }
}
usage() { echo "usage: $0 run [JSON_DIR] | summarise JSON_DIR   (JSON_DIR new, never evidence/gate0/sizing)" >&2; exit 2; }

MODE="${1:-run}"
case "$MODE" in
  run) [ -z "${2:-}" ] || refuse_existing "$2" ;;
  summarise) [ -n "${2:-}" ] || usage; refuse_existing "$2" ;;
  *) usage ;;
esac

source sw/env.sh
export OMP_NUM_THREADS=1 OPENBLAS_NUM_THREADS=1
O=data/model_out/stats
mkdir -p "$O"
kmy() { "$UV" run --project "$KM_CORE" --frozen python -I "$@"; }

job() {  # set index mode(pe|se)
  local set=$1 idx=$2 mode=$3 name suffix="" r="data/reads/$1/$1_1000000"
  [ "$mode" = se ] && suffix="_se"
  name="${set}_${idx}${suffix}"
  local files="${r}_1.fastq ${r}_2.fastq" flag="--paired"
  [ "$mode" = se ] && { files="${r}_1.fastq"; flag=""; }
  echo "$(date -u +%FT%TZ) start $name"
  "$UV" run --project "$KM_CORE" --frozen python -I ref/k2model.py --db data/index_$idx/db $flag --stats $O/$name.npz --out $O/$name.txt $files | tee $O/$name.log
  echo "$(date -u +%FT%TZ) done $name"
}

summarise() {  # JSON_DIR (checked new by refuse_existing)
  local dir="$1" n pe
  mkdir -p "$dir"
  for n in $NAMES; do
    pe="--paired"; case $n in *_se) pe="";; esac
    kmy ref/stats_summary.py --npz $O/$n.npz --out-txt $O/$n.txt --json "$dir/stats_$n.json" \
      --command "sw/run_stats.sh (kmpy ref/k2model.py --db data/index_<idx>/db $pe --stats $O/$n.npz ...), then kmpy ref/stats_summary.py" $pe
  done
  kmy ref/sizing.py --stats "$dir" --out "$dir/sizing.txt" > /dev/null
}

case "$MODE" in
  run)
    export -f job; export O UV KM_CORE
    printf '%s\n' "hmp_mock small pe" "zymo_mock small pe" "hmp_mock small se" "zymo_mock small se" \
      "hmp_mock main pe" "zymo_mock main pe" "hmp_mock main se" "zymo_mock main se" |
      xargs -P 4 -L 1 bash -c 'set -eo pipefail; job $0 $1 $2'
    if [ -n "${2:-}" ]; then summarise "$2"; else echo "$(date -u +%FT%TZ) statistics in $O; no JSON_DIR given, no summaries written"; fi ;;
  summarise) summarise "$2" ;;
esac
