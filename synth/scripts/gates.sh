# SPDX-License-Identifier: Apache-2.0
# Provenance: the gates of cores/hbm_sweep/synth/scripts/{launch_build,launch_rolls}.sh (the lab's own code), moved into
#   functions 2026-12-21 so that both kmer launchers use the same ones and test_gates.sh can run them on planted logs.
# gates.sh: sourced by launch_build.sh, launch_rolls.sh and test_gates.sh, with the build's out directory as the working
#   directory. Each gate appends its lines to build.log and returns 1 on failure (call it as `gate ... || exit 1`).

say() { echo "$*" | tee -a build.log; }

# the scripts that decide what a build contains and whether it passes (not the OOC and elaboration scripts of other flows)
BUILD_SCRIPTS=(synth/scripts/{create_project,build,postimpl_checks}.tcl synth/scripts/{launch_build,launch_rolls,gates,netlist_gate,netlist_record}.sh synth/scripts/ooc_top.f
               tb/netlist)
# what a build reads from the core, copied into <out>/inputs at launch
SNAPSHOT_PATHS=(rtl synth/scripts/ooc_top.f synth/constraints)

# Memory: a build with 4 synthesis jobs needs 48G; one implementation (a roll) is two Vivados, about 22-25 GB (model), and gets a
# scope of its own with 32G, so that an out-of-memory kill ends one roll only.
ROLL_GB=32
FREE_GB=128      # labhost: stays available to the FPGA work of others (lab rule)
AGENTCTL=${KM_AGENTCTL:-$HOME/lab/scripts/agentctl}
# For test_gates.sh only: KM_AGENTCTL, KM_CGROUP_FILE, KM_CGROUP_ROOT, KM_MEMINFO, KM_LOADAVG

my_cgroup() { sed -n 's/^0:://p' "${KM_CGROUP_FILE:-/proc/self/cgroup}"; }
cg_dir() { echo "${KM_CGROUP_ROOT:-/sys/fs/cgroup}$1"; }

# The owner pauses all agent work with agentctl, which reaches only jobs in its slices.
require_agentctl() {       # KM_NO_AGENTCTL=1: a host without agentctl
    [ "${KM_NO_AGENTCTL:-}" != 1 ] || return 0
    grep -qE '/agents[a-z0-9_-]*\.slice/' "${KM_CGROUP_FILE:-/proc/self/cgroup}" ||
        { echo "FATAL: not started under agentctl (this job could not be paused). A build: agentctl run --group fpga --nice 19 --mem 48G -- synth/scripts/launch_build.sh <name>. Rolls: launch_rolls.sh starts each one under agentctl itself, with ${ROLL_GB}G" >&2; return 1; }
}

# This scope's memory.max covers what will run in it. args: <GB per roll> <rolls in this scope>
require_scope_mem() {
    local max want=$(( $1 * $2 ))
    max=$(cat "$(cg_dir "$(my_cgroup)")/memory.max" 2>/dev/null || echo unreadable)
    [[ "$max" =~ ^[0-9]+$ ]] || { echo "FATAL: the scope's memory.max is '$max': $2 roll(s) need a limit of at least ${want}G" >&2; return 1; }
    [ "$max" -ge $(( want << 30 )) ] || { echo "FATAL: the scope's memory.max is $(( max >> 30 ))G: $2 roll(s) need ${want}G ($1G each)" >&2; return 1; }
}

# Running Vivado builds of any project, one line each: kmer builds and rolls by out directory (from launch to end), others by their arguments
running_builds() {
    pgrep -u "$(id -u)" -af -- '-source [^ ]*/build\.tcl|/inputs/scripts/launch_(build|rolls)\.sh ' |
        sed -nE 's#^.*[ /]synth/(out_[A-Za-z0-9_]+)/inputs/scripts/.*#\1#p;t;s#^.* (-source [^ ]*/build\.tcl.*)#\1#p' | sort -u || true
}

# GB that running kmer builds and rolls may still take: memory.max less what they hold (their page cache counts as available)
reserved_gb() {
    local p c max anon sum=0
    for c in $(for p in $(pgrep -u "$(id -u)" -f -- '/inputs/scripts/launch_(build|rolls)\.sh ' || true); do
                   sed -n 's/^0:://p' "/proc/$p/cgroup" 2>/dev/null; done | sort -u); do
        max=$(cat "$(cg_dir "$c")/memory.max" 2>/dev/null) || continue
        [ "$max" != max ] || max=$(( ROLL_GB << 30 ))
        anon=$(awk '$1 == "anon" {print $2}' "$(cg_dir "$c")/memory.stat" 2>/dev/null); anon=${anon:-0}
        [ "$anon" -ge "$max" ] || sum=$(( sum + max - anon ))
    done
    echo $(( (sum + (1 << 30) - 1) >> 30 ))
}
available_gb() { awk '$1 == "MemAvailable:" {print int($2 / 1048576)}' "${KM_MEMINFO:-/proc/meminfo}"; }
host_load() { awk '{x = $1 > $2 ? $1 : $2; print int(x + 0.5)}' "${KM_LOADAVG:-/proc/loadavg}"; }   # the larger of the 1 and 5 min figures

host_line() {
    local u; u=$(id -u)
    echo "HOST: load $(host_load) of 48 threads, available $(available_gb) GB, still reserved by kmer builds $(reserved_gb) GB, builds running $(running_builds | grep -c . || true)," \
         "Vivado processes $(pgrep -u "$u" -c '^vivado' || true), Verilator processes $(pgrep -u "$u" -fc '(^|/)(verilator_bin|Vtb_[^ /]*)( |$)' || true)"
}

# The host's load includes OOC runs, Verilator and everything else. args: <threads this start adds>
require_load() {
    local lim=${KM_MAX_LOAD:-48}
    [[ "$lim" =~ ^[0-9]+$ ]] || { echo "FATAL: KM_MAX_LOAD='$lim' is not a number" >&2; return 1; }
    [ $(( $(host_load) + $1 )) -le "$lim" ] ||
        { echo "FATAL: host load $(host_load) + $1 threads for this start is above $lim (KM_MAX_LOAD=<n> overrides). $(host_line)" >&2; return 1; }
}

# args: <GB this start may take>. No override: the 128 GB are the owner's rule
require_free_mem() {
    local a r; a=$(available_gb); r=$(reserved_gb)
    [ $(( a - r - $1 )) -ge "$FREE_GB" ] ||
        { echo "FATAL: $a GB available, $r GB still reserved by running kmer builds, $1 GB for this start: that leaves $(( a - r - $1 )) GB, and $FREE_GB must stay available" >&2; return 1; }
}

# ---- what became of a build: LAUNCHER at the start, one '=== ... DONE' or '=== FAILED' at the end, neither after a SIGKILL
proc_start() { sed 's/^.*) //' "/proc/$1/stat" 2>/dev/null | cut -d' ' -f20; }
mark_start() { say "LAUNCHER pid=$$ start=$(proc_start $$) host=$(hostname -s) scope=$(my_cgroup)"; trap_end; }
trap_end() { trap 'mark_failed $?' EXIT; trap 'exit 143' TERM; trap 'exit 130' INT; trap 'exit 129' HUP; }
mark_failed() {
    [ "$1" != 0 ] || return 0
    local o; o=$(awk '$1 == "oom_kill" {print $2}' "$(cg_dir "$(my_cgroup)")/memory.events" 2>/dev/null) || true   # set -e holds in the trap too
    # straight to the file first: the terminal may be gone
    echo "=== FAILED: exit $1$([ "$1" -lt 128 ] || echo ' (signal: the scope was stopped or killed)'), out-of-memory kills in the scope: ${o:-unknown}, $(date -Iseconds) ===" >> build.log
    tail -1 build.log 2>/dev/null || true
}

# args: <out dir>. One line; returns 0 done, 1 failed, 3 running or waiting, 4 killed without a word, 5 unknown
build_status() {
    local d=$1 n=${1##*/out_} log last end pid start host scope left
    [ ! -e "$d/VOID" ] || { echo "$n: VOID: $(head -n 1 "$d/VOID")"; return 1; }
    [ -f "$d/build.log" ] || { echo "$n: UNKNOWN: no $d/build.log"; return 5; }
    # what follows the last start (a --finish is a new start)
    log=$(awk '/^LAUNCHER / {buf = ""} {buf = buf $0 "\n"} END {printf "%s", buf}' "$d/build.log")
    last=$(grep -m1 '^LAUNCHER ' <<< "$log" || true)
    end=$(grep -E '^=== (DONE|SYNTH DONE|CREATE DONE|FAILED)' <<< "$log" | tail -1 || true)
    case "$end" in
        "=== FAILED"*) echo "$n: FAILED: ${end#=== FAILED: } $(grep '^FATAL' <<< "$log" | tail -1 || true)"; return 1 ;;
        ?*) echo "$n: ${end#=== } $(grep '^TIMING:' <<< "$log" | tail -1 || true) $(grep -oE '^CHECKS_(OK|FAIL)' <<< "$log" | tail -1 || true)"; return 0 ;;
    esac
    if [ -z "$last" ]; then
        if grep -q '^ROLL_SRC ' <<< "$log"; then echo "$n: WAITING: not started yet (agent work paused?) or refused by agentctl: see $d/launch.out"; return 3; fi
        echo "$n: UNKNOWN: no end mark, and no LAUNCHER line (a build of an older launcher)"; return 5
    fi
    pid=$(sed -E 's/.* pid=([0-9]+).*/\1/' <<< "$last"); start=$(sed -E 's/.* start=([0-9]*).*/\1/' <<< "$last")
    host=$(sed -E 's/.* host=([^ ]*).*/\1/' <<< "$last"); scope=$(sed -E 's/.* scope=//' <<< "$last")
    [ "$host" = "$(hostname -s)" ] || { echo "$n: UNKNOWN: runs on $host, ask there"; return 5; }
    if [ -n "$start" ] && [ "$(proc_start "$pid")" = "$start" ]; then
        echo "$n: RUNNING$(! grep -q '^frozen 1' "$(cg_dir "$scope")/cgroup.events" 2>/dev/null || echo ' (paused)'): pid $pid, last step: $(grep '^=== ' <<< "$log" | tail -1 || true)"; return 3
    fi
    # it may have ended between the two looks
    if [ -z "${2:-}" ]; then sleep 1; build_status "$d" again; return $?; fi
    left=$(cat "$(cg_dir "$scope")/cgroup.procs" 2>/dev/null | wc -l)
    echo "$n: KILLED: the launcher (pid $pid) is gone and wrote no end mark; $left process(es) left in its scope. Look for: journalctl --user | grep -i oom"; return 4
}

# inputs/: the RTL, its file list and the three constraint files the build uses, and no other copy of them is read after this.
# args: <core dir> <commit | worktree>. RTL and file list are read-only; rtl.sha256 lists every file, and build.log has the
# hash of that list.
snapshot_inputs() {
    local core=$1 rev=$2 f
    mkdir inputs inputs/.tree
    if [ "$rev" = worktree ]; then tar -C "$core" -cf inputs/.tree.tar "${SNAPSHOT_PATHS[@]}"
    else git -C "$core" archive --format=tar -o "$PWD/inputs/.tree.tar" "$rev" "${SNAPSHOT_PATHS[@]}"; fi || { say "FATAL: snapshot of $rev failed"; return 1; }
    tar -C inputs/.tree -xf inputs/.tree.tar || { say "FATAL: snapshot of $rev could not be unpacked"; return 1; }
    mv inputs/.tree/rtl inputs/rtl && mv inputs/.tree/synth/scripts/ooc_top.f inputs/ooc_top.f || { say "FATAL: no rtl/ or ooc_top.f in $rev"; return 1; }
    for f in km_shell_cdc km_floorplan km_dq_term; do
        mv "inputs/.tree/synth/constraints/$f.xdc" inputs/ || { say "FATAL: $f.xdc is not in $rev"; return 1; }
        say "INPUT $(sha256sum "inputs/$f.xdc" | cut -d' ' -f1)  synth/constraints/$f.xdc"
    done
    rm -r inputs/.tree inputs/.tree.tar
    ( cd inputs && find rtl ooc_top.f -type f | LC_ALL=C sort | xargs sha256sum ) > inputs/rtl.sha256
    chmod -R a-w inputs/rtl/* inputs/ooc_top.f inputs/rtl.sha256
    say "$(sed 's/^/INPUT /' inputs/rtl.sha256)"
    say "RTL_SNAPSHOT: $(sha256sum inputs/rtl.sha256 | cut -d' ' -f1) files=$(wc -l < inputs/rtl.sha256) from $rev"
}

# inputs/scripts/: the scripts of the build, run from there, so that an edit of the live ones during the hours of a build changes
# nothing. tb/netlist (the netlist gate's parts) goes to inputs/scripts/netlist as a record of its state at launch; the gate itself runs from
# the live tree and refuses uncommitted changes. args: <core dir> <commit | worktree>
snapshot_scripts() {
    local core=$1 rev=$2
    mkdir -p inputs/scripts
    if [ "$rev" = worktree ]; then tar -C "$core" --exclude=__pycache__ -cf inputs/.scripts.tar "${BUILD_SCRIPTS[@]}"
    else git -C "$core" archive --format=tar -o "$PWD/inputs/.scripts.tar" "$rev" "${BUILD_SCRIPTS[@]}"; fi || { say "FATAL: script snapshot of $rev failed"; return 1; }
    tar -C inputs/scripts --transform='s,^synth/scripts/,,;s,^tb/netlist,netlist,' -xf inputs/.scripts.tar || { say "FATAL: script snapshot of $rev could not be unpacked"; return 1; }
    rm inputs/.scripts.tar
    ( cd inputs && find scripts -type f | LC_ALL=C sort | xargs sha256sum ) > inputs/scripts.sha256
    find inputs/scripts -type f -exec chmod a-w {} +; chmod a-w inputs/scripts.sha256
    say "$(sed 's/^/INPUT /' inputs/scripts.sha256)"
    say "SCRIPTS_SNAPSHOT: $(sha256sum inputs/scripts.sha256 | cut -d' ' -f1) files=$(wc -l < inputs/scripts.sha256) from $rev"
}

# A snapshot is still what was recorded at launch: same list, same files, same contents. args: <RTL | SCRIPTS> <list> <roots...>
gate_snapshot() {
    local tag=$1 list=$2 want have out; shift 2
    want=$(sed -n "s/^${tag}_SNAPSHOT: \([0-9a-f]\{64\}\) .*/\1/p" build.log)
    have=$(sha256sum "inputs/$list" 2>/dev/null | cut -d' ' -f1)
    if [ -z "$want" ] || [ "$want" != "$have" ]; then say "FATAL: inputs/$list ('$have') is not the list recorded at launch ('$want')"; return 1; fi
    out=$(cd inputs && { sha256sum --quiet -c "$list"; diff <(sed 's/^[0-9a-f]*  //' "$list") <(find "$@" -type f | LC_ALL=C sort); } 2>&1)
    if [ -n "$out" ]; then say "FATAL: the $tag snapshot changed during the build: $out"; return 1; fi
    say "${tag}_SNAPSHOT_OK: $have $(wc -l < "inputs/$list") files unchanged since the launch"
}
gate_rtl_snapshot() { gate_snapshot RTL rtl.sha256 rtl ooc_top.f; }
gate_scripts_snapshot() { gate_snapshot SCRIPTS scripts.sha256 scripts; }

# Vivado read our RTL from the snapshot: every km_* source path in the two own-RTL synthesis logs. Not for rolls (their logs
# are copies and name the source build's directory).
gate_rtl_paths() {
    local l p odd
    shopt -s nullglob; local logs=(proj/kmer.runs/bd_kmer_0_*_synth_1/runme.log proj/kmer.runs/bd_kbuf_0_*_synth_1/runme.log); shopt -u nullglob
    [ "${#logs[@]}" -ge 1 ] || { say "FATAL: no own-RTL synthesis log"; return 1; }
    for l in "${logs[@]}"; do
        p=$(grep -oE "/[^][ :']*/km_[A-Za-z0-9_]*\.s?v" "$l" | sort -u || true)
        [ -n "$p" ] || { say "FATAL: $l names no km_* source"; return 1; }
        odd=$(grep -vF "$PWD/inputs/rtl/" <<< "$p" || true)
        [ -z "$odd" ] || { say "FATAL: $l read RTL from outside the snapshot: $odd"; return 1; }
        say "RTL_PATHS_OK: $l: $(wc -l <<< "$p") km_* sources, all in inputs/rtl"
    done
}

# Run by build.tcl straight after synthesis (before any implementation) and again by the launchers at the end. args: [roll]
gates_post_synth() {
    gate_scripts_snapshot || return 1
    gate_rtl_snapshot || return 1
    [ "${1:-}" = roll ] || gate_rtl_paths || return 1
    gate_own_rtl
}

# The checkpoint the bitstream was written from: the last one impl_1 generated. Rolls end with post-route phys_opt, so theirs is
# bd_wrapper_postroute_physopt.dcp, not bd_wrapper_routed.dcp. Prints its path.
bit_checkpoint() {
    local d=proj/kmer.runs/impl_1 n p
    [ -f $d/runme.log ] || { echo "FATAL: $d/runme.log missing" >&2; return 1; }
    n=$(sed -n "s/.*The checkpoint '\([^']*\)' has been generated.*/\1/p" $d/runme.log | tail -1); n=${n##*/}
    case "$n" in bd_wrapper_routed.dcp|bd_wrapper_postroute_physopt.dcp) ;; *) echo "FATAL: the last checkpoint of impl_1 is '$n', not a routed one" >&2; return 1 ;; esac
    [ -f "$d/$n" ] || { echo "FATAL: $d/$n missing" >&2; return 1; }
    for p in $d/bd_wrapper_routed.dcp $d/bd_wrapper_postroute_physopt.dcp; do
        [ ! "$p" -nt "$d/$n" ] || { echo "FATAL: $p is newer than $d/$n, the last checkpoint in the run's log" >&2; return 1; }
    done
    echo "$d/$n"
}

# kmer builds have one DDR4 variant (dqterm, owner's policy of 2026-11-14) and read DBI: refuse anything that asks for another
refuse_variants() {
    local v
    for v in "${KM_MIG_VARIANT:-}" "${HS_MIG_VARIANT:-}"; do
        [ -z "$v" ] || [ "$v" = dqterm ] || { echo "FATAL: DDR4 variant '$v' in the environment: kmer builds are dqterm only" >&2; return 1; }
    done
    [ "${OPUS_DDR4_DM:-DM_DBI_RD}" = DM_DBI_RD ] || { echo "FATAL: OPUS_DDR4_DM=$OPUS_DDR4_DM: kmer builds are DM_DBI_RD only" >&2; return 1; }
    [ -z "${KM_STUB:-}" ] || { echo "FATAL: KM_STUB is set: port stubs are for block-design checks, never for a build" >&2; return 1; }
}

# Synthesis of our own RTL: exactly 2 logs (kmer_0, kbuf_0), each a finished synth_design, with 0 CRITICAL WARNING. A multi-driven
# register (Synth 8-6859 / 8-6858) is silently tied to one driver: Verilator simulates the RTL, the bitstream does
# something else (lz4 build_003, Gate 2 2026-10-21).
gate_own_rtl() {
    local logs k b cw
    shopt -s nullglob
    k=(proj/kmer.runs/bd_kmer_0_*_synth_1/runme.log)
    b=(proj/kmer.runs/bd_kbuf_0_*_synth_1/runme.log)
    shopt -u nullglob
    logs=("${k[@]}" "${b[@]}")
    say "OWN_RTL_LOGS: ${logs[*]}"
    if [ "${#k[@]}" != 1 ] || [ "${#b[@]}" != 1 ]; then
        say "FATAL: expected 1 bd_kmer_0_*_synth_1 and 1 bd_kbuf_0_*_synth_1 runme.log, found ${#k[@]} + ${#b[@]}"; return 1
    fi
    for cw in "${logs[@]}"; do
        grep -q 'synth_design completed successfully' "$cw" || { say "FATAL: $cw has no completed synth_design (failed run or IP-cache hit)"; return 1; }
    done
    cw=$(grep -h 'CRITICAL WARNING' "${logs[@]}" | sort -u || true)
    if [ -n "$cw" ]; then
        say "FATAL: synthesis CRITICAL WARNINGs in our RTL:"; say "$(echo "$cw" | head -20)"; return 1
    fi
    say "OWN_RTL_CW_OK: no synthesis CRITICAL WARNING in kmer_0 / kbuf_0 (2 logs)"
}

# No CRITICAL WARNING naming one of our constraint files in the given run logs (a pattern that matches nothing drops the exception)
gate_xdc_cw() {
    local f cw
    for f in "$@"; do [ -f "$f" ] || { say "FATAL: run log $f missing"; return 1; }; done
    cw=$(grep -h 'CRITICAL WARNING' "$@" | sort | uniq -c || true)
    [ -z "$cw" ] || say "$(echo "$cw" | sed 's/^/TOP_CW: /')"
    if grep -qE 'km_(shell_cdc|floorplan|dq_term)\.xdc' <<< "$cw"; then
        say "FATAL: CRITICAL WARNING naming a km_*.xdc (see TOP_CW lines)"; return 1
    fi
    say "XDC_CW_OK: no CRITICAL WARNING naming km_shell_cdc / km_floorplan / km_dq_term.xdc in $*"
}

# the routed IO report's verdict on the DDR4 termination, on its own line of the build log. args: <checks log>
gate_dqterm() {
    grep -q '^MIG_DQTERM: 4 channels 352 ports OK' "$1" || { say "FATAL: no passing MIG_DQTERM line in $1: this bitstream must not be used"; return 1; }
}

# ---- a VOID build directory: its file VOID holds the reason. Nothing is started from it, checked again or released.
# args: <out dir>
refuse_void() {
    [ ! -e "$1/VOID" ] || { echo "FATAL: $1 is VOID: $(head -n 1 "$1/VOID")" >&2; return 1; }
}

# ---- the netlist gate's record (Vivado 2024.2 once built a multiplier that mixes cycles: every RTL regression passed, every hash on the
# card was wrong). <out dir>/netlist_gate.ok, written by netlist_gate.sh when every part passed, or by netlist_record.sh from committed
# evidence. Format 1, one item a line:
#   NETLIST_GATE OK
#   format: 1
#   <sha256>  <path below the out dir>          the four files of NETLIST_FILES, as `sha256sum` prints them
#   parts: rams sets batch buf
#   rtl_snapshot: <sha256 of inputs/rtl.sha256>
#   build: / written: / scripts: / basis:       for the reader; not checked
# A roll carries a copy of its source build's record; the hashes are checked against the roll's own files, which are the ones it implemented.
NETLIST_RECORD=netlist_gate.ok
NETLIST_PARTS="rams sets batch buf"
NETLIST_IP=proj/kmer.gen/sources_1/bd/bd/ip
NETLIST_FILES=($NETLIST_IP/bd_{kmer,kbuf}_0_0/bd_{kmer,kbuf}_0_0{_sim_netlist.v,.dcp})
NETLIST_FILES=($(printf '%s\n' "${NETLIST_FILES[@]}" | grep -E '/(bd_[a-z]*_0_0)/\1[_.]'))

# args: <out dir> <basis words>. The hashes are those of now: the caller has shown that they are what was simulated
write_netlist_record() {
    local d=$1 core t; shift
    core=${KM_CORE_DIR:-$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)}
    [ ! -e "$d/$NETLIST_RECORD" ] || { echo "FATAL: $d/$NETLIST_RECORD exists: never overwritten" >&2; return 1; }
    t="NETLIST_GATE OK
format: 1
$(cd "$d" && sha256sum "${NETLIST_FILES[@]}")
parts: $NETLIST_PARTS
rtl_snapshot: $(sha256sum "$d/inputs/rtl.sha256" | cut -d' ' -f1)
build: $(basename "$d")
written: $(date -Iseconds) $(hostname -s)
scripts: $(git -C "$core" rev-parse HEAD 2>/dev/null || echo unknown)
basis: $*"
    [ "$(grep -cE '^[0-9a-f]{64}  proj/' <<< "$t")" = ${#NETLIST_FILES[@]} ] || { echo "FATAL: not all of ${NETLIST_FILES[*]} are in $d" >&2; return 1; }
    ( set -C; echo "$t" > "$d/$NETLIST_RECORD" ) && chmod a-w "$d/$NETLIST_RECORD"
}

# args: <out dir>. Returns 0, or prints why the directory has no valid record and returns 1
check_netlist_record() {
    local r=$1/$NETLIST_RECORD f want have
    [ -s "$r" ] || { echo "no $NETLIST_RECORD in $1"; return 1; }
    [ "$(head -n 1 "$r")" = "NETLIST_GATE OK" ] || { echo "$r: the first line is not 'NETLIST_GATE OK'"; return 1; }
    grep -qx 'format: 1' "$r" || { echo "$r: not format 1"; return 1; }
    grep -qx "parts: $NETLIST_PARTS" "$r" || { echo "$r: parts are not '$NETLIST_PARTS'"; return 1; }
    have=$(sha256sum "$1/inputs/rtl.sha256" 2>/dev/null | cut -d' ' -f1)
    grep -qx "rtl_snapshot: ${have:-none}" "$r" || { echo "$r: inputs/rtl.sha256 (${have:-missing}) is not the RTL of the gate"; return 1; }
    for f in "${NETLIST_FILES[@]}"; do
        want=$(awk -v f="$f" 'length($1) == 64 && $2 == f {print $1}' "$r")
        [ -n "$want" ] || { echo "$r does not name $f"; return 1; }
        have=$(sha256sum "$1/$f" 2>/dev/null | cut -d' ' -f1)
        [ "$want" = "$have" ] || { echo "$1/$f (${have:-missing}) is not the file of the gate ($want)"; return 1; }
    done
}

# In the out directory: a roll without a record takes its source build's; then the record must fit this directory's own files
gate_netlist() {
    local src why
    src=$(sed -n 's/^ROLL_SRC \([^ ]*\) .*/\1/p' build.log | head -n 1)
    [ -z "$src" ] || why=$(refuse_void "$src" 2>&1) || { say "$why (this roll's source build)"; return 1; }
    if [ ! -e $NETLIST_RECORD ] && [ -n "$src" ] && [ -f "$src/$NETLIST_RECORD" ]; then
        cat "$src/$NETLIST_RECORD" > $NETLIST_RECORD; chmod a-w $NETLIST_RECORD
        say "NETLIST_GATE: record taken from $src"
    fi
    why=$(check_netlist_record "$PWD") || {
        say "FATAL: $why: this bitstream is not released. Run synth/scripts/netlist_gate.sh ${src:-$PWD} <new work dir>, then launch_build.sh --finish $(basename "$PWD" | sed 's/^out_//')"; return 1; }
    say "NETLIST_GATE_OK: $(sha256sum $NETLIST_RECORD | cut -d' ' -f1) $NETLIST_RECORD fits the netlists and checkpoints of kmer_0 and kbuf_0"
}

# the .bit's hash as soon as it exists, before the checks gate
write_unchecked_sha() {
    local bits
    shopt -s nullglob; bits=(proj/kmer.runs/impl_1/*.bit); shopt -u nullglob
    [ "${#bits[@]}" = 1 ] || return 0
    { echo "$(sha256sum "${bits[0]}" | cut -d' ' -f1)  $PWD/${bits[0]}"
      echo "# UNCHECKED: written before the post-route checks gate; program only a bit listed in bitstream.sha256"; } > bitstream_unchecked.sha256
    say "$(sed 's/^/BITSTREAM_SHA256_UNCHECKED: /' bitstream_unchecked.sha256)"
}

# kmer.bit and bitstream.sha256: only with the netlist gate's record. args: <provenance words>
write_bitstream_sha() {
    local src a b
    a=$(refuse_void "$PWD" 2>&1) || { say "$a"; return 1; }
    gate_netlist || return 1
    src=$(ls proj/kmer.runs/impl_1/*.bit)
    # rsync, NOT cp: copy_file_range on this NFS mount can hang (lz4 launch_rolls.sh)
    rsync -a "$src" kmer.bit
    a=$(sha256sum "$src" | cut -d' ' -f1)
    b=$(sha256sum kmer.bit | cut -d' ' -f1)
    [ "$a" = "$b" ] || { say "FATAL: bitstream copy differs ($a vs $b)"; return 1; }
    {
        echo "$b  $PWD/kmer.bit"
        echo "# copy of $PWD/$src ($(stat -c %s kmer.bit) bytes, $(date -r "$src" -Iseconds))"
        echo "# VERSION=$(cat VERSION) (kmer_0 VERSION register) $*"
        echo "# MIG_VARIANT=$(cat proj/MIG_VARIANT) KM_SLR=$(cat proj/KM_SLR)"
        echo "# $(grep -m1 '^RTL_SNAPSHOT: ' build.log) (sha256 of inputs/rtl.sha256)"
        echo "# $(grep -m1 '^SCRIPTS_SNAPSHOT: ' build.log) (sha256 of inputs/scripts.sha256)"
        echo "# NETLIST_GATE: $(sha256sum $NETLIST_RECORD | cut -d' ' -f1) (sha256 of $NETLIST_RECORD)"
    } > bitstream.sha256
    say "$(sed 's/^/BITSTREAM_SHA256: /' bitstream.sha256)"
}
