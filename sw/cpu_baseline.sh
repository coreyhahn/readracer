#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
# Kraken 2 CPU baseline: classification rate of the installed oracle against the main index,
# at several thread counts, with the database and reads read from /dev/shm copies (NFS is not
# in the number). Writes runs.csv, raw logs, oracle.txt, host.txt and read_cuts.sha256 into --evd.
#
#   cpu_baseline.sh --db DIR --reads F [--paired F2] [--first-n N] [--threads "1 8 16 32"] [--reps 3]
#                   --evd DIR [--settle 60] [--quiet-load 4.0] [--settle-cap 600] [--shm-cap-gib 20]
#                   [--quiet-host-ok] [--dry-run]
#
#   --first-n N   take the first N records of each input (N pairs when --paired); a .gz input is
#                 decompressed straight into /dev/shm (zcat | head), nothing is written to NFS.
#                 A .gz input without --first-n is refused. An uncompressed input (e.g. the pinned cut
#                 data/reads/hmp_mock/hmp_mock_8000000_{1,2}.fastq of sw/fetch_data.sh) is accepted with or without
#                 --first-n: without it the whole file is copied into /dev/shm, byte for byte.
#   --settle S    minimum seconds slept before the quiet poll of each repetition (default 60), so that the
#                 previous run's own load is mostly out of the 1-minute average.
#   --quiet-load L, --settle-cap C   (rulings K-26/K-27) after the --settle sleep, poll the 1-minute load (/proc/loadavg field 1,
#                 every 5 s) until it is <= L (default 4.0), at most C seconds of polling (default 600); at the cap the
#                 repetition runs anyway. Per row: loadavg_before (the load at the start), waited_s (settle + poll), quiet
#                 (yes only if loadavg_before <= L AND `agentctl status <host>` lists no agent scope but this script's own and no other busy process:
#                 the status text is saved per repetition as agentctl_status_before_t<N>_r<R>.txt and agentctl_status_after_t<N>_r<R>.txt (both must show no other scope)). A quiet=no row is provisional;
#                 the count is printed at the end.
#   Heartbeat (K-27): while each oracle run executes, a sampler started in this script's own scope writes CLOCK_BOOTTIME
#                 (/proc/uptime, monotonic) every 100 ms to hb_t<N>_r<R>.txt (written on tmpfs, copied into --evd after the run); max_heartbeat_gap_s is the largest gap between
#                 consecutive stamps including one before and one after the run. A gap > 1 s sets frozen=yes: that repetition
#                 is INVALID and the run of this --evd is VOID: the script writes that row, prints VOID with the reason, removes the
#                 /dev/shm copies and exits 5 at once (the rest of the run is not spent); re-run whole into a new --evd; invalid rows are never selected around. The sampler is stopped by PID on every exit path.
#   quiet's second half (ruling K-29/M4): the run's own unit is the *.scope component of /proc/self/cgroup under an agents slice; every
#                 OTHER *.scope that `agentctl status <host>` lists in the agent slices counts, whatever its name; output that cannot be
#                 parsed (no "<host>: running" first line, no scope-line shape, "PAUSED" with a slice that is not frozen: ruling K-31) gives quiet=no (fail closed).
#                 Ruling K-32 (runs after 2026-12-24): the busy processes that the status lists outside the agent slices count too, except the
#                 run's own pids and STANDING_PROCS below; an "(agentctl ...)" line, which this script or km_session.py writes when agentctl
#                 is missing or fails, gives quiet=no wherever it stands. Rows of earlier runs keep the value they were written with.
#                 The status is stored with the host part of every URL replaced by <host>.
#   --parse-agentctl-status FILE [OWN_UNIT [OWN_PIDS]] (km_session.py calls it) prints "OTHERS=<n>" or "UNPARSEABLE" for a saved status file and exits.
#   --hide-url-hosts filters stdin as the stored status is filtered, and exits.
#   TEST ONLY: KM_CPU_BASELINE_TEST_ONLY_FREEZE_SAMPLER="<threads>,<rep>,<seconds>" stops the sampler for that long during that
#                 repetition (to prove the frozen path without freezing any agentctl scope). It writes test_only_freeze.txt and
#                 prints a warning; never set it for a real run.
#   TEST ONLY (final fix wave, m10 / Q-b): KM_CPU_BASELINE_TEST_ONLY_SHM_ROOT=DIR puts the working directory, the stale-directory
#                 check and the free-space check under DIR instead of /dev/shm, so that sw/test_cpu_baseline.sh never sees or
#                 refuses a real run's /dev/shm/km_cpu_baseline.*; KM_CPU_BASELINE_TEST_ONLY_LOADAVG=FILE reads the 1-minute load
#                 from FILE (first field) instead of /proc/loadavg, so that the settle poll, its cap and waited_s can be tested.
#                 Each prints a warning; never set them for a real run.
#
# The REAL run is launched by the caller (this script does not call agentctl), on labhost:
#   ssh labhost 'cd /path/to/readracer && \
#     $HOME/lab/scripts/agentctl run --group fpga --mem 44G --nice 19 -- \
#     sw/cpu_baseline.sh --db data/index_main/db \
#       --reads data/reads/hmp_mock/hmp_mock_8000000_1.fastq --paired data/reads/hmp_mock/hmp_mock_8000000_2.fastq \
#       --threads "1 8 16 32 48" --reps 3 --quiet-host-ok --settle 60 --quiet-load 4.0 --settle-cap 600 \
#       --evd evidence/gate0/cpu_baseline/quiet_$(date -u +%Y%m%dT%H%MZ)'
# (every run is at nice 19, ruling K-29; the nice value is recorded in host.txt and in the `nice` column;
# --mem 44G: the /dev/shm copy of hash.k2d, 16.0 GB, plus the oracle's own in-memory load of it,
# plus the read cuts in /dev/shm: about 37 GB.)
# Thread counts above 32 exceed the standing background-job reservation on labhost; they need the
# owner's quiet-host go-ahead and --quiet-host-ok.
#
# The oracle is found only through sw/oracle.sh; absent (or unusable) -> its message and exit
# code are passed through (3 absent, 4 no classify binary). Nothing is ever installed or downloaded.
# Exit codes: 0 ok / dry-run, 1 run failure, 2 usage / refused, 3 oracle absent, 4 shm budget refused, 5 a repetition was frozen: the run stopped there and is void,
# 6 the oracle is not the pinned one (sw/oracle.sh: ORACLE MISMATCH or NOT PINNED, ruling K-21; its message passed through).
# The cut itself is bounded (head -c on the /dev/shm byte budget that is left), so nothing written can pass the cap or the free
# space; a cut that the bound truncates fails the line-count check (exit 1). --evd is refused (exit 2, file named) when it already
# holds runs.csv data rows, run logs, host.txt, oracle.txt or read_cuts.sha256 (a header-only runs.csv is the placeholder and may be
# replaced). --dry-run prints the same "+ ..." lines as a real run (only the byte budget in `head -c` differs: a dry run computes
# it from the estimates, a real run from the bytes the earlier cuts actually took).
# A run that is killed without its trap leaves /dev/shm/km_cpu_baseline.*; the next run refuses
# to start while one exists and names it; the operator removes it.
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ORACLE="$HERE/oracle.sh"
usage() { echo "usage: $0 --db DIR --reads F [--paired F2] [--first-n N] [--threads \"1 8 16 32\"] [--reps 3] --evd DIR [--settle 60] [--quiet-load 4.0] [--settle-cap 600] [--shm-cap-gib 20] [--quiet-host-ok] [--dry-run]" >&2; exit 2; }
die() { echo "cpu_baseline: $1" >&2; exit "${2:-2}"; }

# The standing services of labhost, which are no competitor of a run (rulings K-31, K-32). The only list; km_session.py uses it through
# --parse-agentctl-status. Regular expressions (awk), of a scope's path and of a process's command line.
STANDING_SCOPES='^agents-dbstandby[.]slice/libpod-[0-9a-f]+[.]scope$'            # the database standby container
STANDING_PROCS='^ffmpeg .*-rtsp_transport tcp -i rtsp://'                           # the video capture

hide_url_hosts() { sed -E 's#://[^/[:space:]]+#://<host>#g'; }
if [ "${1:-}" = "--hide-url-hosts" ]; then hide_url_hosts; exit 0; fi

# agent_scan FILE OWN PIDS -> prints OTHERS=<n> or UNPARSEABLE. Format (agentctl status_local): first line "<host>: running|PAUSED ...";
# per slice "  <slice> <state> N processes M MiB" or "  <slice> no jobs"; per scope "      <relpath>.scope  <command>"; then optionally "  outside the agent slices ..."
# followed by process lines "      <pid> <%cpu> <command>". Scopes are counted between the first line and the "  outside" line (own = basename
# match), processes after it (own = PIDS, separated by blanks; ruling K-32).
# Ruling K-31: a PAUSED host counts when every agent slice reads "frozen" (its scopes run nothing; the load rule still applies); one slice in any other state
# is UNPARSEABLE. On a running host the database standby container (agents-dbstandby.slice/libpod-*.scope) is a standing service, not an agent job.
agent_scan() {
    awk -v own="$2" -v pids="${3:-}" -v scopes="$STANDING_SCOPES" -v procs="$STANDING_PROCS" '
        BEGIN { n=split(pids, a, " "); for (i=1; i<=n; i++) mine[a[i]]=1 }
        /\(agentctl (status failed|not found)/ { bad=1; next }
        NR==1 { if ($0 ~ /^[^ ]+: running/) ok=1; else if ($0 ~ /^[^ ]+: PAUSED/) { paused=1 }; next }
        /^  outside the agent slices/ { out=1; next }
        out && /^ *$/ { next }
        out { if ($1 !~ /^[0-9]+$/ || $2 !~ /^[0-9.]+$/ || NF<3) { bad=1; next }
              cmd=$0; sub(/^ *[0-9]+ +[0-9.]+ +/, "", cmd); if (!($1 in mine) && cmd !~ procs) others++; next }
        /^  [^ ]+\.slice / { slices++; if ($2 != "frozen" && $0 !~ / no jobs$/) moving++; next }
        /^      [^ ]+\.scope( |$)/ { if (paused || $1 ~ scopes) next; n=split($1, a, "/"); if (a[n] != own) others++; next }
        /^ *$/ { next }
        { bad=1 }
        END { if ((!ok && !paused) || (paused && moving) || bad || slices==0) print "UNPARSEABLE"; else print "OTHERS=" (others+0) }' "$1"
}
if [ "${1:-}" = "--parse-agentctl-status" ]; then [ $# -ge 2 ] || usage; agent_scan "$2" "${3:-}" "${4:-}"; exit 0; fi

DB=""; READS=""; PAIRED=""; THREADS="1 8 16 32"; REPS=3; EVD=""; CAP_GIB=20; DRY=0; QUIET=0; FIRSTN=""; SETTLE=60; QLOAD=4.0; SCAP=600; POLL_S=5; HB_STEP=0.1; HB_LIMIT=1
while [ $# -gt 0 ]; do
    case "$1" in
        --db) [ $# -ge 2 ] || usage; DB="$2"; shift 2;;
        --reads) [ $# -ge 2 ] || usage; READS="$2"; shift 2;;
        --paired) [ $# -ge 2 ] || usage; PAIRED="$2"; shift 2;;
        --first-n) [ $# -ge 2 ] || usage; FIRSTN="$2"; shift 2;;
        --threads) [ $# -ge 2 ] || usage; THREADS="$2"; shift 2;;
        --reps) [ $# -ge 2 ] || usage; REPS="$2"; shift 2;;
        --evd) [ $# -ge 2 ] || usage; EVD="$2"; shift 2;;
        --settle) [ $# -ge 2 ] || usage; SETTLE="$2"; shift 2;;
        --quiet-load) [ $# -ge 2 ] || usage; QLOAD="$2"; shift 2;;
        --settle-cap) [ $# -ge 2 ] || usage; SCAP="$2"; shift 2;;
        --shm-cap-gib) [ $# -ge 2 ] || usage; CAP_GIB="$2"; shift 2;;
        --quiet-host-ok) QUIET=1; shift;;
        --dry-run) DRY=1; shift;;
        -h|--help) usage;;
        *) echo "cpu_baseline: unknown argument: $1" >&2; usage;;
    esac
done
[ -n "$DB" ] && [ -n "$READS" ] && [ -n "$EVD" ] || usage
[[ "$REPS" =~ ^[1-9][0-9]*$ ]] || die "--reps must be a positive integer, got '$REPS'"
[[ "$CAP_GIB" =~ ^[1-9][0-9]*$ ]] || die "--shm-cap-gib must be a positive integer"
[[ "$SETTLE" =~ ^[0-9]+$ ]] || die "--settle must be a non-negative integer (seconds), got '$SETTLE'"
[[ "$QLOAD" =~ ^[0-9]+(\.[0-9]+)?$ ]] || die "--quiet-load must be a non-negative number, got '$QLOAD'"
[[ "$SCAP" =~ ^[0-9]+$ ]] || die "--settle-cap must be a non-negative integer (seconds), got '$SCAP'"
TESTFREEZE="${KM_CPU_BASELINE_TEST_ONLY_FREEZE_SAMPLER:-}"
SHM_ROOT="${KM_CPU_BASELINE_TEST_ONLY_SHM_ROOT:-/dev/shm}"
LOADAVG_FILE="${KM_CPU_BASELINE_TEST_ONLY_LOADAVG:-/proc/loadavg}"
[ "$SHM_ROOT" = /dev/shm ] || echo "WARNING: TEST ONLY: working directory under $SHM_ROOT, not /dev/shm (KM_CPU_BASELINE_TEST_ONLY_SHM_ROOT)" >&2
[ "$LOADAVG_FILE" = /proc/loadavg ] || echo "WARNING: TEST ONLY: the 1-minute load is read from $LOADAVG_FILE, not /proc/loadavg (KM_CPU_BASELINE_TEST_ONLY_LOADAVG)" >&2
[ -z "$TESTFREEZE" ] || [[ "$TESTFREEZE" =~ ^[0-9]+,[0-9]+,[0-9]+$ ]] || die "KM_CPU_BASELINE_TEST_ONLY_FREEZE_SAMPLER must be <threads>,<rep>,<seconds>"
[ -z "$FIRSTN" ] || [[ "$FIRSTN" =~ ^[1-9][0-9]*$ ]] || die "--first-n must be a positive integer, got '$FIRSTN'"
[ -n "${THREADS// /}" ] || die "--threads is empty"
for t in $THREADS; do
    [[ "$t" =~ ^[1-9][0-9]*$ ]] || die "bad thread count '$t'"
    if [ "$t" -gt 32 ] && [ "$QUIET" -ne 1 ]; then
        die "thread count $t exceeds the 32-thread background reservation; needs the owner's quiet-host go-ahead (--quiet-host-ok)"
    fi
done
[ -d "$DB" ] || die "--db is not a directory: $DB"
for f in hash.k2d opts.k2d taxo.k2d; do [ -f "$DB/$f" ] || die "missing $DB/$f"; done
[ -f "$READS" ] || die "--reads not a file: $READS"
[ -z "$PAIRED" ] || [ -f "$PAIRED" ] || die "--paired not a file: $PAIRED"
[ -z "$PAIRED" ] || [ "$(basename "$READS")" != "$(basename "$PAIRED")" ] || die "--reads and --paired have the same file name; they would collide in /dev/shm"
INPUTS=("$READS"); [ -z "$PAIRED" ] || INPUTS+=("$PAIRED")
for f in "${INPUTS[@]}"; do
    case "$f" in *.gz) [ -n "$FIRSTN" ] || die "$f is compressed: give --first-n N (the cut is decompressed into /dev/shm)";; esac
done

# --- evidence directory is never overwritten
# (a header-only runs.csv, the not-run placeholder, may be replaced; one with data rows may not)
if [ -f "$EVD/runs.csv" ] && [ "$(wc -l < "$EVD/runs.csv")" -ge 2 ]; then
    die "$EVD/runs.csv already holds data rows; evidence is never overwritten (use a new --evd)"
fi
for f in "$EVD"/run_t*_r*.log; do
    if [ -s "$f" ]; then die "$f exists and is not empty; evidence is never overwritten (use a new --evd)"; fi
done
# a failed earlier run may have left these behind: they would be overwritten silently, so refuse (exit 2, file named)
for f in host.txt oracle.txt read_cuts.sha256; do
    if [ -e "$EVD/$f" ]; then die "$EVD/$f exists; evidence is never overwritten (use a new --evd)"; fi
done
# --- stale /dev/shm directories from a killed run
STALE="$(ls -d "$SHM_ROOT"/km_cpu_baseline.* 2>/dev/null || true)"
[ -z "$STALE" ] || die "stale directory in /dev/shm (a previous run was killed; remove it by hand): $(echo "$STALE" | tr '\n' ' ')"

# --- oracle gate (rc and message passed through)
set +e; ORACLE_LINE="$("$ORACLE" check 2>&1)"; ORC=$?; set -e
if [ "$DRY" -eq 0 ] && [ "$ORC" -ne 0 ]; then echo "$ORACLE_LINE"; exit "$ORC"; fi

# --- /dev/shm budget, checked before anything is copied or decompressed
bytes() { stat -c %s "$@" | awk '{s+=$1} END{print s+0}'; }
sample_bytes() {  # bytes of the first 100,000 records of $1 (decompressed if .gz)
    local f="$1"
    ( set +o pipefail
      case "$f" in *.gz) gzip -dc "$f";; *) cat "$f";; esac | head -n 400000 | wc -c )
}
est_reads() {  # estimated bytes of the cut (or whole file) $1, 2 % margin
    local f="$1" s
    if [ -z "$FIRSTN" ]; then stat -c %s "$f"; return; fi
    s="$(sample_bytes "$f")"
    awk -v s="$s" -v n="$FIRSTN" 'BEGIN{printf "%d", s * n / 100000 * 1.02 + 1}'
}
DB_FILES=("$DB/hash.k2d" "$DB/opts.k2d" "$DB/taxo.k2d")
DBB="$(bytes "${DB_FILES[@]}")"
EST=(); RDB=0; for f in "${INPUTS[@]}"; do e="$(est_reads "$f")"; EST+=("$e"); RDB=$(( RDB + e )); done
NEED=$(( DBB + RDB ))
CAP=$(( CAP_GIB * 1024 * 1024 * 1024 ))
AVAIL=$(( $(df -B1 --output=avail "$SHM_ROOT" | tail -1) ))
echo "shm budget: database $DBB B + reads (estimated) $RDB B = $NEED B ($(( NEED / 1048576 )) MiB); cap $CAP B (${CAP_GIB} GiB); /dev/shm free $AVAIL B"
[ "$NEED" -le "$CAP" ] || die "needs $NEED B, over the ${CAP_GIB} GiB cap; nothing copied" 4
[ "$NEED" -le "$AVAIL" ] || die "needs $NEED B, /dev/shm has only $AVAIL B free; nothing copied" 4
LIMIT=$(( CAP < AVAIL ? CAP : AVAIL ))   # no byte written to /dev/shm may take the total past this

# run: print the command and, unless --dry-run, execute it. run_sh: the same for one shell string (pipelines, redirections).
# Both modes print the same "+ ..." lines.
if [ "$DRY" -eq 1 ]; then
    SHM="$SHM_ROOT/km_cpu_baseline.XXXXXX"
    echo "DRY RUN: nothing below is executed or created. Oracle check (rc=$ORC): ${ORACLE_LINE}"
    run() { echo "+ $*"; }
    run_sh() { echo "+ $1"; }
else
    SHM="$(mktemp -d "$SHM_ROOT"/km_cpu_baseline.XXXXXX)"
    HB_PID=""
    cleanup() { [ -z "$HB_PID" ] || { kill "$HB_PID" 2>/dev/null || true; wait "$HB_PID" 2>/dev/null || true; HB_PID=""; }; rm -rf "$SHM"; }
    trap cleanup EXIT
    trap 'exit 130' INT TERM HUP
    run() { echo "+ $*"; "$@"; }
    run_sh() { echo "+ $1"; bash -c "$1"; }
fi
LOADAVG() { cut -d' ' -f1 "$LOADAVG_FILE"; }
CSV="$EVD/runs.csv"

run mkdir -p "$EVD"
run mkdir -p "$SHM/db"
run cp "${DB_FILES[@]}" "$SHM/db/"

# --- reads: copy, or cut the first N records straight into /dev/shm. The cut is bounded by the byte budget that is left
# (limit - database - what earlier cuts hold - the estimates of the cuts still to come), so it cannot pass the cap or the free space
# even if the estimate was low: a cut that the bound truncates then fails the line count below, loudly.
CUTS=(); USED=0
for i in "${!INPUTS[@]}"; do
    f="${INPUTS[$i]}"
    base="$(basename "$f")"; base="${base%.gz}"
    out="$SHM/$base"; CUTS+=("$out")
    if [ -z "$FIRSTN" ]; then
        run cp "$f" "$out"
        [ "$DRY" -eq 1 ] && USED=$(( USED + EST[i] )) || USED=$(( USED + $(stat -c %s "$out") ))
    else
        LATER=0; for ((j = i + 1; j < ${#INPUTS[@]}; j++)); do LATER=$(( LATER + EST[j] )); done
        BUDGET=$(( LIMIT - DBB - USED - LATER ))
        [ "$BUDGET" -gt 0 ] || die "no /dev/shm budget left for the cut of $f ($BUDGET B); nothing more copied" 4
        case "$f" in *.gz) rd="gzip -dc $(printf %q "$f")";; *) rd="cat $(printf %q "$f")";; esac
        run_sh "( set +o pipefail; $rd | head -n $((4 * FIRSTN)) | head -c $BUDGET > $(printf %q "$out") )"
        echo "+ check: wc -l < $out = $((4 * FIRSTN))   # first $FIRSTN records, decompressed into /dev/shm; fewer lines = truncated by the budget or a short input"
        if [ "$DRY" -eq 0 ]; then
            got="$(wc -l < "$out")"
            [ "$got" -eq $((4 * FIRSTN)) ] || die "cut $out has $got lines, expected $((4 * FIRSTN)) (input shorter than --first-n, or the /dev/shm budget of $BUDGET B was reached)" 1
            USED=$(( USED + $(stat -c %s "$out") ))
        else
            USED=$(( USED + EST[i] ))
        fi
    fi
done
echo "+ re-check: bytes of db + cuts in $SHM <= cap and <= /dev/shm free (exit 4 otherwise)"
if [ "$DRY" -eq 0 ]; then
    REAL=$(( $(bytes "$SHM"/db/*) + $(bytes "${CUTS[@]}") ))
    echo "shm actual: $REAL B"
    [ "$REAL" -le "$LIMIT" ] || die "after the cut /dev/shm holds $REAL B, over the cap or the free space" 4
fi

NICE="$(ps -o ni= -p $$ | tr -d ' ')"
OWN_UNIT="$(awk -F/ '/^0::/ { agents=0; for (i=1;i<=NF;i++) { if ($i ~ /^agents/) agents=1; if (agents && $i ~ /\.scope$/) u=$i } } END { print u }' /proc/self/cgroup)"
# --- evidence files
BASES=(); for c in "${CUTS[@]}"; do BASES+=("$(basename "$c")"); done
run_sh "( cd $(printf %q "$SHM") && sha256sum ${BASES[*]} ) > $(printf %q "$EVD/read_cuts.sha256")"
run_sh "echo $(printf %q "$ORACLE_LINE") > $(printf %q "$EVD/oracle.txt")"
echo "+ host.txt <- hostname, uname -r, nice, lscpu 'Model name' and NUMA nodes, nproc, the PCIe card's NUMA node, this process's CPU affinity, date -u, $(dirname "$DB")/k2d.sha256 (not re-hashed), $EVD/read_cuts.sha256"
if [ "$DRY" -eq 0 ]; then
    {
        echo "hostname: $(hostname)"
        echo "kernel: $(uname -r)"
        echo "cpu: $(lscpu | sed -n 's/^Model name: *//p' | head -1)"
        echo "nproc: $(nproc)"
        echo "nice: $NICE (this process; the oracle runs inherit it)"
        lscpu | grep -E '^NUMA node[0-9]+ CPU' || true
        echo "numa node of the PCIe card: $(cat /sys/bus/pci/devices/0000:82:00.0/numa_node 2>/dev/null || echo unknown) (0000:82:00.0; this run does not use it)"
        echo "cpu affinity: $(sed -n 's/^Cpus_allowed_list:[[:space:]]*//p' /proc/self/status) (inherited by the oracle; nothing is pinned here)"
        echo "agentctl own unit: ${OWN_UNIT:-none}"
        echo "started: $(date -u +%FT%TZ)"
        echo "db: $DB  (sha256 below as recorded by the download task, not re-hashed)"
        [ -f "$(dirname "$DB")/k2d.sha256" ] && cat "$(dirname "$DB")/k2d.sha256" || echo "(no $(dirname "$DB")/k2d.sha256)"
        echo "read cuts: first-n=${FIRSTN:-all}"; cat "$EVD/read_cuts.sha256"
    } > "$EVD/host.txt"
fi

# --- is the database memory-resident (tmpfs: yes by construction; see README)
CACHE="no"
echo "+ fincore --bytes --noheadings -o RES $SHM/db/hash.k2d   # db_in_page_cache = yes if RES >= file size"
if [ "$DRY" -eq 0 ]; then
    if res="$(fincore --bytes --noheadings -o RES "$SHM/db/hash.k2d" 2>/dev/null)" && [ -n "$res" ] \
       && [ "$res" -ge "$(stat -c %s "$SHM/db/hash.k2d")" ]; then CACHE="yes"
    # no fincore (util-linux < 2.30): tmpfs pages are memory-resident by construction
    elif ! command -v fincore >/dev/null 2>&1 && [ "$(stat -f -c %T "$SHM/db")" = "tmpfs" ]; then CACHE="yes"; fi
fi

HEADER="threads,rep,sequences,mbp,oracle_s,wall_s,kseq_per_min,mbp_per_min,loadavg_before,loadavg_after,db_in_page_cache,waited_s,quiet,max_heartbeat_gap_s,frozen,nice"
run_sh "echo $HEADER > $(printf %q "$CSV")"   # mbp = Mbp as the oracle prints it; oracle_s = its 'processed in' time; wall_s = wall clock around the whole process

PAIR_ARG=""; [ -z "$PAIRED" ] || PAIR_ARG="--paired"
R1="${CUTS[0]}"; R2=""; [ -z "$PAIRED" ] || R2="${CUTS[1]}"
AGENTCTL="${AGENTCTL:-$HOME/lab/scripts/agentctl}"
HOST="$(hostname -s)"
# STATUS FILE: the agentctl status, or what went wrong with it, in FILE
STATUS() {
    if [ -x "$AGENTCTL" ]; then timeout 30 "$AGENTCTL" status "$HOST" 2>&1 | hide_url_hosts > "$1" || echo "(agentctl status failed: rc=$?)" >> "$1"
    else echo "(agentctl not found at $AGENTCTL)" > "$1"; fi
}
UPTIME_NOW() { read -r up _ < /proc/uptime; echo "$up"; }
LOAD_OK() { awk -v l="$1" -v q="$QLOAD" 'BEGIN{exit !(l <= q)}'; }
hb_loop() { local up; while :; do read -r up _ < /proc/uptime; echo "$up" >> "$1"; sleep "$HB_STEP"; done; }
NPROV=0; NFROZEN=0
for t in $THREADS; do
    for rep in $(seq 1 "$REPS"); do
        LOG="$EVD/run_t${t}_r${rep}.log"; HB="$EVD/hb_t${t}_r${rep}.txt"; AST="$EVD/agentctl_status_before_t${t}_r${rep}.txt"; AST2="$EVD/agentctl_status_after_t${t}_r${rep}.txt"
        CMD=("$ORACLE" run -- --db "$SHM/db" --threads "$t" $PAIR_ARG --output /dev/null "$R1" ${R2:+"$R2"})
        # the same lines are printed in both modes
        echo "+ sleep $SETTLE   # minimum settle"
        echo "+ poll: until the 1-minute load (/proc/loadavg field 1) <= $QLOAD, every ${POLL_S} s, at most $SCAP s of polling (then run anyway); waited_s = settle + poll"
        echo "+ before=\$(cut -d' ' -f1 /proc/loadavg); $AGENTCTL status $HOST > $AST (BEFORE sample); quiet needs before <= $QLOAD and every scope in the before AND the after sample ($AST2) to be this run's own unit (from /proc/self/cgroup), and every busy process outside the slices this run's own or a standing one (K-32); an unparseable sample = not quiet"
        echo "+ start heartbeat sampler (own scope, every ${HB_STEP} s) -> $SHM/hb_t${t}_r${rep}.txt (tmpfs; NFS appends stall it), copied to $HB after the run; t0=\$(date +%s.%N)"
        echo "+ ${CMD[*]} > $LOG 2>&1"
        echo "+ t1=\$(date +%s.%N); after=\$(cut -d' ' -f1 /proc/loadavg); stop sampler by PID (also by trap); max_heartbeat_gap_s = largest gap in $HB; frozen = yes if > $HB_LIMIT s: write the row, print VOID, remove /dev/shm copies, exit 5 at once"
        echo "+ parse '<N> sequences (<X> Mbp) processed in <S>s (<K> Kseq/m, <M> Mbp/m)' from $LOG; append threads=$t rep=$rep, oracle_s, wall_s=t1-t0, loadavg before/after, db_in_page_cache, waited_s, quiet, max_heartbeat_gap_s, frozen, nice (of this process: $NICE) to $CSV"
        [ "$DRY" -eq 0 ] || continue
        w0="$(date +%s)"
        sleep "$SETTLE"
        polled=0
        while :; do
            before="$(LOADAVG)"
            if LOAD_OK "$before" || [ "$polled" -ge "$SCAP" ]; then break; fi
            echo "poll: load $before > $QLOAD (polled ${polled}s of ${SCAP}s)"
            sleep "$POLL_S"; polled=$(( polled + POLL_S ))
        done
        waited=$(( $(date +%s) - w0 ))
        STATUS "$AST"
        SCAN="$(agent_scan "$AST" "$OWN_UNIT" "$$")"; quiet="no"
        if LOAD_OK "$before" && [ -x "$AGENTCTL" ] && [ "$SCAN" = "OTHERS=0" ]; then quiet="yes"; fi   # decided after the AFTER sample below
        echo "start: load $before, waited ${waited}s, own unit '${OWN_UNIT:-none}', agentctl before-scan $SCAN (quiet so far: $quiet), nice $NICE"
        # the sampler writes to tmpfs: appending to a file on NFS (the evidence directory) stalled it for ~1 s per run in the first tiny run
        HBT="$SHM/hb_t${t}_r${rep}.txt"; : > "$HBT"
        hb_loop "$HBT" & HB_PID=$!
        t0="$(date +%s.%N)"
        TESTPID=""
        if [ -n "$TESTFREEZE" ] && [ "$TESTFREEZE" = "$t,$rep,${TESTFREEZE##*,}" ]; then
            tsec="${TESTFREEZE##*,}"
            echo "WARNING: TEST-ONLY sampler stop of ${tsec}s in t=$t rep=$rep (KM_CPU_BASELINE_TEST_ONLY_FREEZE_SAMPLER); not a real run" | tee -a "$EVD/test_only_freeze.txt"
            ( sleep 0.3; kill -STOP "$HB_PID"; sleep "$tsec"; kill -CONT "$HB_PID" ) & TESTPID=$!
        fi
        rc=0; "${CMD[@]}" > "$LOG" 2>&1 || rc=$?
        [ -z "$TESTPID" ] || wait "$TESTPID" || true
        t1="$(date +%s.%N)"; after="$(LOADAVG)"
        # AFTER sample: a competitor that started during the repetition is invisible to the before sample
        STATUS "$AST2"
        SCAN2="$(agent_scan "$AST2" "$OWN_UNIT" "$$ $HB_PID")"
        [ "$SCAN2" = "OTHERS=0" ] || quiet="no"
        echo "end: agentctl after-scan $SCAN2 -> quiet=$quiet"
        kill "$HB_PID" 2>/dev/null || true; wait "$HB_PID" 2>/dev/null || true; HB_PID=""
        up_end="$(UPTIME_NOW)"; echo "$up_end" >> "$HBT"; cp "$HBT" "$HB"
        [ "$rc" -eq 0 ] || { echo "cpu_baseline: oracle failed (t=$t rep=$rep); see $LOG" >&2; exit 1; }
        gap="$(awk 'NR>1{d=$1-p; if(d>m)m=d} {p=$1} END{printf "%.2f", m+0}' "$HB")"
        frozen="no"; if awk -v g="$gap" -v l="$HB_LIMIT" 'BEGIN{exit !(g > l)}'; then frozen="yes"; NFROZEN=$((NFROZEN+1)); fi
        wall="$(awk -v a="$t0" -v b="$t1" 'BEGIN{printf "%.3f", b-a}')"
        line="$(grep -E '[0-9]+ sequences \([0-9.]+ Mbp\) processed in [0-9.]+s' "$LOG" | tail -1 || true)"
        [ -n "$line" ] || { echo "cpu_baseline: no timing line in $LOG" >&2; exit 1; }
        parsed="$(echo "$line" | sed -E 's/^[^0-9]*([0-9]+) sequences \(([0-9.]+) Mbp\) processed in ([0-9.]+)s \(([0-9.]+) Kseq\/m, ([0-9.]+) Mbp\/m\).*/\1,\2,\3,\4,\5/')"
        [[ "$parsed" =~ ^[0-9]+,[0-9.]+,[0-9.]+,[0-9.]+,[0-9.]+$ ]] || { echo "cpu_baseline: cannot parse '$line'" >&2; exit 1; }
        IFS=, read -r nseq mbp osec kseq mbpm <<< "$parsed"
        [ "$quiet" = "yes" ] || NPROV=$((NPROV+1))
        echo "$t,$rep,$nseq,$mbp,$osec,$wall,$kseq,$mbpm,$before,$after,$CACHE,$waited,$quiet,$gap,$frozen,$NICE" >> "$CSV"
        echo "row: t=$t rep=$rep oracle_s=$osec quiet=$quiet max_heartbeat_gap_s=$gap frozen=$frozen nice=$NICE"
        if [ "$frozen" = "yes" ]; then
            echo "VOID: repetition t=$t rep=$rep had a heartbeat gap of ${gap}s > ${HB_LIMIT}s (the run's scope was frozen or the host stalled); this run is void, stopped here, /dev/shm copies removed; re-run the whole command into a new --evd" >&2
            exit 5
        fi
    done
done
run rm -rf "$SHM"
if [ "$DRY" -eq 1 ]; then echo "DRY RUN done (exit 0)"; exit 0; fi
echo "done: $CSV"
echo "provisional rows (quiet=no): $NPROV of $(( $(wc -l < "$CSV") - 1 ))"
