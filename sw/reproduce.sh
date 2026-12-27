#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
# reproduce.sh: re-check what kmer's README says, stage by stage. No stage but `card` touches an FPGA card.
#
#   sw/reproduce.sh [--evd DIR] <stage> [<stage> ...]
#   sw/reproduce.sh [--evd DIR] quick      figures tools sim          nothing downloaded but two Python packages
#   sw/reproduce.sh [--evd DIR] all        figures tools sim fetch model
#
# Stages (each re-runnable; each prints CHECK OK or CHECK MISMATCH per check and fails on any mismatch):
#   figures  km_report.py --check: every published rate, ratio and cold run again from the committed CSVs and stamps, the main ones as the READMEs quote them, and the README's images against the same data (no browser needed)
#   tools    builds sw/host (km_host, g++ with C++17) and runs its tests, the tests of the session driver, checker, loader and card layer on
#            simulated cards, and the scripts' self-tests; no card is opened (sw/tests/conftest.py stops any test that would)
#   sim      Verilator 5.020: lint; the 702 committed vector cases, bit-exact, on the engine (SETS 20/20, and with all 16 lanes), the directed
#            cases (DIRECTED 18/18), and the engine behind the PCIe shell's model (SHELL 12/12). The PASS lines, cycle counts
#            included, must equal those of the committed logs                                                             **sim**
#   fetch    sw/fetch_data.sh all: two Kraken 2 indexes and two public read sets, 38.7 GB, every file against its sha256 pin.
#            KM_LINK_DATA=DIR links another checkout's data/ first; then nothing is downloaded, and everything is still checked
#   model    needs `fetch` and Kraken 2 tag 2.17.2 (sw/oracle.sh; see below): the test databases, the lookup statistics, the model's tests, the
#            model against Kraken 2 on 1,000,000 pairs (byte-identical output), and all vector sets regenerated            **model**
# Not in `all`:
#   expect   needs `fetch`: what the card must return for every fragment of the six read cuts, from the model into data/expect/ (1.4 GB),
#            equal to the committed evidence/gate2/t8/*.counts.json, which hold their sha256; Kraken 2's output of the 1 M cuts, and
#            km_host's output against it. `long` and `card` need this stage                                                   **model**
#   long     needs `expect`: Verilator from random initial states (XRAND 40/40), and the host tools on the simulated card (sw/live.sh)  **sim**
#   card     ONLY with --card: the vector session and the two measurement sessions on a BCU-1525. See "The card stage"
#   card_check   the card stage's conditions alone; nothing is programmed and no device is opened
#
# Options:   --evd DIR           logs and results (default data/reproduce/<UTC time>); never an existing, non-empty directory
#            --card              allow the card stage; --bit FILE --expect-sha256 H name the bitstream
# Environment: JOBS (threads, default 16), KM_LINK_DATA, KM_KRAKEN2_DIR, UV_OFFLINE=1 (uv then uses its cache only)
# Needs:     an x86-64 CPU with AVX2 (sw/host), bash, git, python3 >= 3.12, uv, g++ >= 13, make, Verilator 5.020 (another version may give other warnings);
#            fetch: curl and 65 GB of disk; model: 40 GB of memory and 17 GB of disk. Run it from a git checkout: the log headers name HEAD.
# In the lab: start it under agentctl (`agentctl run --group fpga --nice 19 --mem 60G -- sw/reproduce.sh all`); it starts no scope itself.
# Kraken 2 is not downloaded or built here. Once per host:
#            git clone --branch 2.17.2 --depth 1 https://github.com/DerrickWood/kraken2 kraken2-src
#            (cd kraken2-src && ./install_kraken2.sh ~/opt/kraken2-2.17.2)
#            Another compiler gives another sha256 of `classify`; sw/oracle.sh then says how to accept yours by name.
# Writes:    --evd, data/, tb/gen, tb/obj_dir_*, sw/host/build, the venv: all git-ignored (but an --evd elsewhere).
#
# The card stage. It programs an FPGA card over JTAG (volatile; never its flash) and does DMA. A wrong step can hang the host. Conditions:
#   1. The card is yours for the whole time: in the lab a live `cardctl checkout pcie --project kmer`. This script takes none and asks
#      `cardctl may-use` before every session. The owner's go-ahead for each programming is yours to have.
#   2. The bitstream fits its build: listed in bitstream.sha256, with a netlist gate record (synth/scripts/netlist_gate.sh) that fits, and no
#      VOID mark. km_session.py checks that and refuses. Bitstreams are not committed; a rebuilt one has another sha256.
#   3. Programming is remove from PCIe -> JTAG -> rescan in one hold of the board lock, by KM_PROGRAM_FPGA; no DMA before all four DDR4
#      controllers report calibration; plain pread / pwrite only on /dev/xdma*. km_session.py keeps to these.
#   4. The vector session comes first. Measuring with a bitstream that did not pass it is refused.
#   5. Rates need a quiet host (MEASUREMENT.md, "Quiet host"). Other passes are kept and marked, and are no published figure.
#   6. Never stop a session with SIGKILL. What was on the card before is not put back: that, and the release, are yours.
#   Outside the lab three helpers are not in this repository, and you must supply your own: `cardctl` (may-use, exec), board_lock.py
#   (KM_BOARD_LOCK_DIR) and the programming script and its root helper (KM_PROGRAM_FPGA, KM_PCIE_HELPER). README.md, "On a card".
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."
CORE=$PWD
JOBS=${JOBS:-16}
EVD=""; CARD=0; BIT=""; SHA=""; STAGES=()
usage() { sed -n '3,51p' "$CORE/sw/reproduce.sh" | sed 's/^# \{0,1\}//'; }
while [ $# -gt 0 ]; do
    case "$1" in
        --evd|--bit|--expect-sha256) [ $# -ge 2 ] || { echo "$1 needs a value" >&2; exit 2; }
            case "$1" in --evd) EVD=$2 ;; --bit) BIT=$2 ;; *) SHA=$2 ;; esac; shift 2 ;;
        --card) CARD=1; shift ;;
        -h|--help) usage; exit 0 ;;
        quick) STAGES+=(figures tools sim); shift ;;
        all) STAGES+=(figures tools sim fetch model); shift ;;
        figures|tools|sim|fetch|model|expect|long|card|card_check) STAGES+=("$1"); shift ;;
        *) echo "unknown argument $1 (sw/reproduce.sh --help)" >&2; exit 2 ;;
    esac
done
[ ${#STAGES[@]} -gt 0 ] || { usage; exit 2; }
for s in "${STAGES[@]}"; do
    [ "$s" != card ] || [ $CARD = 1 ] || { echo "REFUSED: the stage card programs an FPGA card; it needs --card (sw/reproduce.sh --help, \"The card stage\")" >&2; exit 2; }
done
EVD=$(realpath -m "${EVD:-data/reproduce/$(date -u +%Y%m%dT%H%M%SZ)}")
[ ! -e "$EVD" ] || [ -z "$(ls -A "$EVD")" ] || { echo "REFUSED: $EVD is not empty" >&2; exit 2; }
mkdir -p "$EVD"
source sw/env.sh

NBAD=0
ok()  { echo "CHECK OK       $*"; }
bad() { echo "CHECK MISMATCH $*"; NBAD=$((NBAD + 1)); }
same() { if [ "$2" = "$3" ]; then ok "$1: $3"; else bad "$1: expected $2, got $3"; fi; }     # <what> <expected> <got>
# run <log name> <command...>: output into the log, its last line shown; the exit status is a check
run() {
    local log=$EVD/$1.log rc=0; shift
    echo "\$ $*"
    { echo "\$ $*"; "$@"; } > "$log" 2>&1 || rc=$?
    if [ $rc = 0 ]; then ok "exit 0: $(tail -1 "$log")"; else tail -15 "$log" | sed 's/^/   | /'; bad "exit $rc: $log"; fi
    return 0
}
has() { if grep -qE -- "$2" "$EVD/$1.log"; then ok "$1: $(grep -m1 -E -- "$2" "$EVD/$1.log")"; else bad "$1.log has no line /$2/"; fi; }

stage_figures() {
    run figures kmpy sw/km_report.py --check
    same "km_report.py" "FIGURES OK" "$(tail -1 "$EVD/figures.log")"
    local g
    for g in speed/make_chart race/make_race breakeven/breakeven architecture/make_figure; do run "image_${g%/*}" kmpy "docs/media/$g.py" --check; done
    run image_sample kmpy docs/media/sample/composition.py --check
}

pytest_file() {  # one test file of sw/tests; called in parallel
    local n; n=$(basename "$1" .py)
    kmpy -m pytest "$1" -q -rs -p no:cacheprovider > "$EVD/tools/$n.log" 2>&1 && : > "$EVD/tools/$n.ok"
    echo "$n: $(tail -1 "$EVD/tools/$n.log")"
}
stage_tools() {
    mkdir -p "$EVD/tools"
    run km_host_build make -C sw/host all -j "$JOBS"
    sha256sum sw/host/build/km_host | tee "$EVD/km_host.sha256"
    kmpy -c 'import numpy, pytest; print("numpy", numpy.__version__, "pytest", pytest.__version__)'        # makes the venv before the tests share it
    local f pids=() files=(sw/tests/test_*.py)
    for f in "${files[@]}"; do
        while [ "$(jobs -rp | wc -l)" -ge $((JOBS / 2 > 0 ? JOBS / 2 : 1)) ]; do wait -n || true; done
        pytest_file "$f" & pids+=($!)
    done
    wait "${pids[@]}" || true       # by pid: a bare `wait` also waits for the tee that writes this stage's log, for ever
    same "files of sw/tests passed" ${#files[@]} "$(find "$EVD/tools" -name '*.ok' | wc -l)"
    grep -h '^SKIPPED' "$EVD"/tools/*.log | sed 's/^/not run here: /' || true
    for f in oracle fetch_data cpu_baseline reproduce; do run "test_$f" "sw/test_$f.sh"; done
}

# the PASS lines of our run and of the committed one, cycle counts included
pass_lines() { (cd "$1" && grep -h '^PASS ' -r . --include='sim_*.log' | sort); }
same_pass() {  # <what> <our directory> <committed directory>
    diff <(pass_lines "$2") <(pass_lines "$3") > "$EVD/$1_pass.diff" || true
    if [ -s "$EVD/$1_pass.diff" ]; then bad "$1: PASS lines differ from $3 ($EVD/$1_pass.diff)"; else ok "$1: $(pass_lines "$2" | wc -l) PASS lines equal those of $3"; fi
}
stage_sim() {
    local ref=evidence/gate3/vectors_ncbi22/regress s=$EVD/sim
    local mk=(make -C tb "JOBS=$JOBS" "TOP_PAR=$JOBS" "SHELL_PAR=$JOBS" "EVD_ROOT=$s" "BUF_EVD=$s/buf")
    verilator --version
    run lint "${mk[@]}" lint
    same "lint targets clean" "$(grep -c '^LINT CLEAN' "$EVD/lint.log")" "$(find "$s" -name 'lint_*.log' | wc -l)"
    run sets "${mk[@]}" sets;         has sets '^SETS 20/20 PASS'
    run directed "${mk[@]}" directed; has directed '^DIRECTED 18/18 PASS'
    same_pass t10 "$s/t10" "$ref/t10"
    run top16 "${mk[@]}" top16;       has top16 '^PASS tb_km_top NL16 702 cases'
    run shell "${mk[@]}" shell;       has shell '^SHELL 12/12 PASS'
    same_pass shell "$s/shell" "$ref/shell"
}

stage_fetch() {
    [ -z "${KM_LINK_DATA:-}" ] || run fetch_link sw/fetch_data.sh link "$KM_LINK_DATA"
    run fetch env ALLOW_SHA_CHANGE=0 sw/fetch_data.sh all
}

stage_model() {
    local n f a b R=data/reads/hmp_mock/hmp_mock_1000000 m=data/reproduce/model.$$
    sw/oracle.sh check | tee "$EVD/oracle.log" || { bad "Kraken 2 not found or not the pinned build (header, \"Kraken 2 is not downloaded\")"; return 0; }
    for n in tiny small capped; do
        run "synth_$n" kmpy ref/gen_synth_db.py --name "$n" --out "data/synth/$n" --evidence "$m/synth_db"
        for f in hash.k2d taxo.k2d; do
            a=$(grep " $f\$" "$m/synth_db/$n.k2d.sha256" | cut -d' ' -f1 || true); b=$(grep " $f\$" "evidence/gate0/synth_db/2026-11-27_partb/$n.k2d.sha256" | cut -d' ' -f1)
            same "$n/$f sha256" "$b" "$a"
        done
    done
    run run_stats sw/run_stats.sh run
    # the two test files of the stage tools that skip what needs data
    run data_tests kmpy -m pytest sw/tests/test_km_load.py sw/tests/test_km_host.py -q -rs -k "km_load or pack_1M_cuts" -p no:cacheprovider
    has data_tests '^[0-9]+ passed'
    run model_tests kmpy -m pytest ref/tests -q -W error -p no:cacheprovider
    run model_tests_main kmpy -m pytest ref/tests sw/tests -q -m main_index -p no:cacheprovider
    run compare kmpy ref/compare_oracle.py --db data/index_main/db --paired --reads "${R}_1.fastq" "${R}_2.fastq" --evd "$m/oracle" --work "$m/oracle_work" --tag hmp_mock_main_paired
    has compare '^MODEL == ORACLE \(1000000 lines, sha256 4c0c2932'
    [ -s data/index_ncbi22/db/hash.k2d ] || run index_ncbi22 kmpy ref/gen_ncbi_db.py
    run vectors kmpy ref/gen_vectors.py --check
    has vectors '^VECTORS OK \(702 cases\)'
}

check_expect() {  # <data/expect/cut> <committed counts.json>
    kmpy -c 'import json, sys; sys.path.insert(0, "ref"); import expect_cut as e
c, want = e.load_expected(sys.argv[1]).counts, json.load(open(sys.argv[2]))
drop = {"expect_cut_py_blob"}      # names the version of the writing script, not a result
bad = [k for k in sorted(set(c) | set(want)) if k not in drop and c.get(k) != want.get(k)]
sys.exit(f"DIFFERENT: {bad}") if bad else print("EQUAL to", sys.argv[2], "calls", c["calls_sha256"][:16])' "$@"
}
stage_expect() {
    local n db paired c reads
    for n in hmp_mock_1M_small_paired hmp_mock_1M_main_paired hmp_mock_1M_main_single zymo_mock_1M_main_paired zymo_mock_1M_main_single hmp_mock_8M_main_paired; do
        c=${n%%_mock*}_mock; db=main; paired=1; reads=data/reads/$c/${c}_1000000
        case "$n" in *_small_*) db=small ;; esac
        case "$n" in *_single) paired=0 ;; esac
        case "$n" in *_8M_*) reads=data/reads/$c/${c}_8000000 ;; esac
        if [ -e "data/expect/$n" ]; then echo "data/expect/$n is there: compared, not made again"
        elif [ $paired = 1 ]; then run "expect_$n" kmpy ref/expect_cut.py --db "data/index_$db/db" --fq1 "${reads}_1.fastq" --fq2 "${reads}_2.fastq" --out "data/expect/$n" --jobs "$JOBS" --trace
        else run "expect_$n" kmpy ref/expect_cut.py --db "data/index_$db/db" --fq1 "${reads}_1.fastq" --out "data/expect/$n" --jobs "$JOBS" --trace; fi
        # load_expected checks the files against the sha256 in their own counts.json, and that model and index are the current ones
        run "check_$n" check_expect "data/expect/$n" "evidence/gate2/t8/$n.counts.json"
        has "check_$n" '^EQUAL to'
    done
    # Kraken 2's own output of the four 1 M cuts on the main index, which the host tool's tests and sw/live.py read
    local t f sha
    for t in hmp_mock_main_paired:4c0c2932 hmp_mock_main_single:764b2372 zymo_mock_main_paired:f3c81d8d zymo_mock_main_single:8df98091; do
        sha=${t#*:}; t=${t%:*}; c=${t%%_main*}; f=data/reads/$c/${c}_1000000
        if [ ! -s "data/model_out/compare/$t/oracle_t1.txt" ]; then
            case "$t" in *_paired) reads="--paired --reads ${f}_1.fastq ${f}_2.fastq" ;; *) reads="--reads ${f}_1.fastq" ;; esac
            # shellcheck disable=SC2086
            run "oracle_$t" kmpy ref/compare_oracle.py --db data/index_main/db $reads --evd "data/reproduce/oracle.$$" --work "data/model_out/compare/$t" --tag "$t"
            has "oracle_$t" "^MODEL == ORACLE \(1000000 lines, sha256 $sha"
        fi
        same "sha256 of Kraken 2's output, $t" "$sha" "$(sha256sum "data/model_out/compare/$t/oracle_t1.txt" | cut -c1-8)"
    done
    run host_tests kmpy -m pytest sw/tests/test_km_host.py -q -rs -m main_index -p no:cacheprovider
    has host_tests '^6 passed'
}

stage_long() {
    [ -s data/model_out/compare/zymo_mock_main_single/oracle_t1.txt ] || { bad "expected values are missing: run the stages fetch and expect first"; return 0; }
    run xrand make -C tb xrand "JOBS=$JOBS" "XRAND_PAR=$JOBS" "EVD_ROOT=$EVD/sim" "BUF_EVD=$EVD/sim/buf"
    has xrand '^XRAND 40/40 PASS'
    run live sw/live.sh --out data/reproduce/live --label "r$(date -u +%Y%m%dT%H%M%SZ)" --par $((JOBS / 2 > 0 ? JOBS / 2 : 1))
    has live 'LIVE [0-9]+/[0-9]+ PASS'
}

card_conditions() {  # everything that can be known without touching the card
    local d
    [ -n "$BIT" ] && [ -n "$SHA" ] || { bad "the card stage needs --bit FILE and --expect-sha256 H"; return 0; }
    [ -f "$BIT" ] || { bad "no bitstream at $BIT (none is committed: README.md, \"On a card\")"; return 0; }
    same "sha256 of $BIT" "$SHA" "$(sha256sum < "$BIT" | cut -c1-64)"
    d=$(dirname "$BIT")
    if compgen -G "$d/VOID*" > /dev/null; then bad "$d is marked VOID"; else ok "no VOID mark"; fi
    if [ -f "$d/netlist_gate.ok" ]; then ok "netlist gate record present (km_session.py checks that it fits)"; else bad "no netlist gate record $d/netlist_gate.ok"; fi
    if [ -x sw/host/build/km_host ] && make -q -C sw/host all; then ok "km_host is up to date"; else bad "km_host is missing or out of date (make -C sw/host)"; fi
    [ -x "$UV_PROJECT_ENVIRONMENT/bin/python" ] && ok "Python environment present" || bad "no $UV_PROJECT_ENVIRONMENT (run the stage tools first)"
    for d in hmp_mock_8M_main_paired zymo_mock_1M_main_paired hmp_mock_1M_main_single zymo_mock_1M_main_single hmp_mock_1M_small_paired; do
        [ -d "data/expect/$d" ] && ok "expected values $d" || bad "no expected values data/expect/$d (stages fetch and expect)"
    done
    if ! command -v cardctl > /dev/null; then bad "no cardctl in PATH (README.md, \"On a card\")"
    elif cardctl may-use pcie --project kmer; then ok "the card is checked out to kmer"; else bad "the card is not checked out to kmer: no checkout, no card"; fi
}
card_session() {  # <directory> <km_session arguments...>
    local d=$1; shift
    cardctl may-use pcie --project kmer || { bad "$d: the card is no longer ours"; return 1; }
    # no shell, uv or timeout between cardctl and Python: a stop signal must reach the session itself
    run "card_$d" nice -n 19 cardctl exec pcie --project kmer --no-lock -- "$UV_PROJECT_ENVIRONMENT/bin/python" -I sw/km_session.py "$@" \
        --bit "$BIT" --expect-sha256 "$SHA" --evd "$EVD/card/$d"
    has "card_$d" 'SESSION [a-z]+ PASS'
    [ $NBAD = 0 ]
}
stage_card() {
    card_conditions
    [ $NBAD = 0 ] || { echo "REFUSED: nothing was programmed"; return 0; }
    mkdir -p "$EVD/card"
    # one after the other; a failure stops the stage, since what is on the card is then to be looked at first
    card_session vectors vectors &&
    card_session measure_main measure --threads 32 --chunk 1048576 --ring-cut on --prep-cache verify &&
    card_session measure_small measure --threads 32 --chunk 1048576 --ring-cut on --prep-cache verify --config hmp_mock_1M_small_paired || return 0
    echo "The card still carries this bitstream. Put back what was on it, then: cardctl release pcie --project kmer --left \"...\""
    echo "Figures: kmpy sw/km_report.py --session $EVD/card/measure_main --cpu <a baseline of sw/cpu_baseline.sh on your host> --out DIR"
}
stage_card_check() { card_conditions; }

{ echo "# kmer sw/reproduce.sh ${STAGES[*]}; $(date -u +%FT%TZ); HEAD $(git rev-parse HEAD) ($(git status --porcelain -- . | wc -l) changed or new paths in the core)"
  echo "# host $(uname -sr), $(nproc) threads, $(awk '/MemTotal/{printf "%d GB", $2 / 1e6}' /proc/meminfo); JOBS=$JOBS"; } | tee "$EVD/summary.txt"
TOTAL=0
for s in "${STAGES[@]}"; do
    echo; echo "== $s"; NBAD=0; t0=$SECONDS
    exec {out}> >(tee "$EVD/stage_$s.log"); tee_pid=$!
    "stage_$s" >&"$out" 2>&1
    exec {out}>&-; wait "$tee_pid" || true
    TOTAL=$((TOTAL + NBAD))
    echo "$s $([ $NBAD = 0 ] && echo PASS || echo "FAIL ($NBAD)") $(grep -c '^CHECK OK' "$EVD/stage_$s.log" || true) checks ok, $((SECONDS - t0)) s" | tee -a "$EVD/summary.txt"
done
echo "REPRODUCE $([ $TOTAL = 0 ] && echo PASS || echo FAIL): ${STAGES[*]}; $EVD" | tee -a "$EVD/summary.txt"
[ $TOTAL = 0 ]
