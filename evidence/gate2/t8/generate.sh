#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
# Gate 2 Task 8 Step 5: the expected values of the six cuts, one after another, then the oracle check. On labhost:
#   $HOME/lab/scripts/agentctl run --group fpga --nice 19 --mem 40G -- bash evidence/gate2/t8/generate.sh
# A cut already published in data/expect/ is kept if load_expected accepts it (same model, layout, parameters and index,
# files intact; otherwise the script stops), so an interrupted run is simply run again. JOBS (default 12) does not change any output byte.
set -euo pipefail
cd "$(dirname "$0")/../../.."
. sw/env.sh
T8=evidence/gate2/t8
gen() {  # name, index, read-file stem, single|paired
    local r="data/reads/${3%_*}/$3" args
    args=(--fq1 "${r}_1.fastq")
    [ "$4" = paired ] && args+=(--fq2 "${r}_2.fastq")
    if [ -e "data/expect/$1" ]; then
        kmpy -c 'import sys; sys.path.insert(0, "ref"); import expect_cut as e; c = e.load_expected(sys.argv[1]).counts
print(sys.argv[1], "kept, written by expect_cut.py blob", c["expect_cut_py_blob"])' "data/expect/$1"
    else
        echo "$(date -u +%FT%TZ) $1"
        kmpy ref/expect_cut.py --db "data/index_$2/db" "${args[@]}" --out "data/expect/$1" --jobs "${JOBS:-12}" --trace
    fi
    cp "data/expect/$1/counts.json" "$T8/$1.counts.json"
}
echo "HEAD $(git rev-parse HEAD), dirty files under ref/: $(git status --porcelain -- ref | wc -l); host $(hostname -s)"
gen hmp_mock_1M_small_paired small hmp_mock_1000000 paired
gen hmp_mock_1M_main_paired main hmp_mock_1000000 paired
gen hmp_mock_1M_main_single main hmp_mock_1000000 single
gen zymo_mock_1M_main_paired main zymo_mock_1000000 paired
gen zymo_mock_1M_main_single main zymo_mock_1000000 single
gen hmp_mock_8M_main_paired main hmp_mock_8000000 paired
kmpy "$T8/check_oracle.py"
echo "$(date -u +%FT%TZ) GENERATE DONE"
