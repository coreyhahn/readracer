#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
# Everything the whole-sample session (sw/big/session.sh) needs and that takes no card and no quiet host. Each step is skipped when its
# result is there. About 3 to 4 hours, most of it the model; under agentctl, beside other jobs:
#   agentctl run --group fpga --nice 19 --mem 100G -- sw/big/prepare.sh [JOBS]      (JOBS model processes, default 20)
# Disk: 16.8 GB compressed reads, about 70 GB of FASTQ, about 20 GB of expected records, about 17 GB of Kraken 2 output. Memory: 45 GB.
#   1 fetch     sw/fetch_data.sh sample: size, ENA md5, record count, mate names. The first time FIRST_DOWNLOAD=1, and the four sha256 it
#               prints go into sw/fetch_data.sh
#   2 oracle    Kraken 2 on all pairs with 16 and with 8 threads: the two outputs must be the same bytes
#   3 expected  ref/expect_cut.py --trace: the model's records for every pair, and the sha256 of its lines
#   4 proof     model = Kraken 2, on every line: written to evidence/gate3/sample/oracle, to be COMMITTED before the session
#   5 cut       the first 16,000,000 pairs, for the slope of Kraken 2's line
set -euo pipefail
cd "$(dirname "$0")/../.."
JOBS="${1:-20}"; N=133229485; SMALL=16000000; NAME=cotija_full_main_paired
D=data/reads/cotija; R1=$D/cotija_${N}_1.fastq; R2=$D/cotija_${N}_2.fastq; DB=data/index_main/db; M=data/model_out/cotija; P=evidence/gate3/sample/oracle
source sw/env.sh
say() { echo "[$(date -u +%FT%TZ)] $*"; }
say "1 fetch"; sw/fetch_data.sh sample
mkdir -p "$M" "$P"
if [ ! -s "$P/oracle.sha256" ]; then
    for t in 16 8; do
        say "2 Kraken 2 with $t threads"
        sw/oracle.sh run -- --db $DB --threads $t --minimum-hit-groups 2 --output "$M/oracle_t$t.txt.part" --paired $R1 $R2 2> "$P/oracle_t$t.stderr.txt"
        mv "$M/oracle_t$t.txt.part" "$M/oracle_t$t.txt"
        (cd "$M" && sha256sum oracle_t$t.txt) > "$M/t$t.sha256"
    done
    sw/oracle.sh check > "$P/oracle.txt"
    cat "$M/t16.sha256" "$M/t8.sha256" > "$P/oracle.sha256"
fi
[ "$(cut -d' ' -f1 "$P/oracle.sha256" | sort -u | wc -l)" = 1 ] || { say "STOP: Kraken 2's two outputs differ: $P/oracle.sha256"; exit 1; }
rm -f "$M/oracle_t8.txt"
if [ ! -e data/expect/$NAME/counts.json ]; then
    say "3 the model, $JOBS processes"; kmpy ref/expect_cut.py --trace --jobs "$JOBS" --db $DB --out data/expect/$NAME --fq1 $R1 --fq2 $R2
fi
say "4 proof"
kmpy - "$P" data/expect/$NAME/counts.json $N <<'PY'
import json, sys
from pathlib import Path
p, c, n = Path(sys.argv[1]), json.loads(Path(sys.argv[2]).read_text()), int(sys.argv[3])
oracle = (p / "oracle.sha256").read_text()
if c["n"] != n or c["oracle_lines_sha256"] != oracle.split()[0]:
    sys.exit(f"STOP: MODEL != ORACLE on {c['n']} pairs: model {c['oracle_lines_sha256']}, Kraken 2 {oracle.split()[0]}. No session until this is explained")
(p / "cotija_full_main_paired.sha256").write_text(oracle + f"{c['oracle_lines_sha256']}  model.txt\n")
e = c["escalated"]
print(f"MODEL == ORACLE ({n} lines); {e} pairs escalate, {100 * e / n:.5f} %; about {e / 1e3:.0f} s of km_host's single model process at 1 ms each"
      + (": MORE THAN 1 s, SAY SO WITH THE FIGURE" if e > 1000 else ""))
PY
for m in 1 2; do
    f=$D/cotija_${SMALL}_$m.fastq
    [ -s $f ] || { say "5 cut $f"; head -n $((4 * SMALL)) $D/cotija_${N}_$m.fastq > $f.part; mv $f.part $f; }
done
say "PREPARED. Commit $P (path-scoped); then sw/big/session.sh check"
