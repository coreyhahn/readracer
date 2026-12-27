#!/usr/bin/env bash
# Task 3 Step 4: model vs oracle, sequential (at most 8 threads at any time). Restartable: a tag whose
# verdict file exists is skipped (compare_oracle.py would refuse it anyway).
set -uo pipefail
cd /path/to/readracer
source sw/env.sh
export OMP_NUM_THREADS=1 OPENBLAS_NUM_THREADS=1
E=evidence/gate0/model_vs_oracle/step4_2026-11-27
LOG=data/model_out/step4_runs.log
S=data/index_small/db; M=data/index_main/db; D=ref/tests/data
cmp1() {  # tag db threads paired files...
  local tag=$1 db=$2 th=$3 p=$4; shift 4
  [ -e "$E/$tag.txt" ] && { echo "SKIP $tag (done)" >> $LOG; return; }
  local pf=""; [ "$p" = paired ] && pf=--paired
  echo "START $tag $(date -u +%FT%TZ) load=$(cut -d' ' -f1-3 /proc/loadavg)" >> $LOG
  out=$(kmpy ref/compare_oracle.py --db $db $pf --threads $th --reads "$@" --evd $E --tag $tag 2>&1); rc=$?
  echo "END $tag $(date -u +%FT%TZ) rc=$rc $(echo "$out" | head -1)" >> $LOG
  [ $rc -ne 0 ] && echo "$out" | head -40 >> $LOG
}
for r in "noeol_fa:single:$D/noeol.fa" "noeol_fq:single:$D/noeol.fq" "odd_fa:single:$D/odd.fa" \
         "odd_fq:single:$D/odd.fq" "badfirst_single:single:$D/badfirst.fq" "trim_single:single:$D/trim_1.fa" \
         "unequal_3_2:paired:$D/pairs_3.fa $D/pairs_2.fa" "unequal_2_3:paired:$D/pairs_2.fa $D/pairs_3.fa" \
         "mixed:paired:$D/mix_1.fa $D/mix_2.fq" "badfirst_mate1:paired:$D/badfirst.fq $D/goodpair.fq" \
         "badfirst_mate2:paired:$D/goodpair.fq $D/badfirst.fq" "trim_paired:paired:$D/trim_1.fa $D/trim_2.fa" \
         "odd_fa_paired:paired:$D/odd.fa $D/odd.fa"; do
  IFS=: read -r tag p files <<<"$r"
  cmp1 reader_$tag $S 1 $p $files
done
for ix in small main; do
  db=$S; [ $ix = main ] && db=$M
  for s in hmp_mock zymo_mock; do
    R=data/reads/$s/${s}_1000000
    cmp1 ${s}_${ix}_single $db "1 8" single ${R}_1.fastq
    cmp1 ${s}_${ix}_paired $db "1 8" paired ${R}_1.fastq ${R}_2.fastq
  done
done
R=data/reads/hmp_mock/hmp_mock_8000000
cmp1 hmp_mock_8M_main_paired $M "1 8" paired ${R}_1.fastq ${R}_2.fastq
echo "ALL DONE $(date -u +%FT%TZ)" >> $LOG
