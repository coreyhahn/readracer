#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
# The whole-sample session: 133,229,485 read pairs of a Cotija cheese, card against Kraken 2 (MEASUREMENT.md, "A whole sample").
# This is the record of how the lab ran it: it needs the lab's cardctl, agentctl and board tools, and puts back the image that was on the card before.
#   sw/big/session.sh check                  what is missing; touches nothing, free to run at any time
#   sw/big/session.sh plan [--disk]          the commands of `run`, printed, none executed
#   sw/big/session.sh restore                step g alone, after a session that stopped (its checkout is still ours)
#   KM_SESSION_LINK=... sw/big/session.sh run [--owner-ok "HIS WORDS"] [--disk] [--max-pause MIN] [--provisional-ok] [--normal-priority]
# Run it on the card's host, detached (nohup ... > .scratch/big/session.out 2>&1 &) and OUTSIDE agentctl, or the pause would freeze it.
# The pause belongs to the owner. Without --owner-ok the script never pauses or resumes: it says when it needs the pause and waits, up to an
# hour, until `agentctl status` shows it, and says when the pause can end. With --owner-ok, his go-ahead for this very session, it does both
# itself, and resumes on every way out; a watchdog in a session of its own resumes if the script is killed, or after --max-pause minutes
# (default 90, 100 with --disk), and the script then stops at its next step. A pause that somebody else made, before or since, is never ended.
# Before its own pause it waits, up to 30 minutes, until nobody uses the desk card, which hangs on the same host.
# A busy process outside the agent slices, which no pause stops, makes every row provisional: the script then stops BEFORE the pause, unless
# --provisional-ok. One that starts later does not stop it: the rows say quiet = no, and result.py says PROVISIONAL.
# --normal-priority, his go-ahead too: Kraken 2 and the card's host programs run at nice 0 instead of 19, and a load up to 8.0 instead of 4.0
# counts as quiet, for both sides alike (MEASUREMENT.md, "A whole sample"). services.txt has what else ran on the host, of every user.
# A failure stops the session, nothing is tried again; the jobs resume, the card stays as it is, and `restore` is a decision of its own.
# KM_SAMPLE_RUN=NAME: another name than the day's date for the evidence folders (a second session on one day).
# --disk: also one run of each with the files read from the disk store, the host's cache of them dropped (about 9 minutes more).
#
# Step                                                   estimate (derived from the 8 M figures and the scale test), min
#   a  card: the vector sets; Kraken 2: index and reads to tmpfs, sha256   12    before the pause
#   P  PAUSE of this host's agent jobs
#   b  Kraken 2, 16 threads, all pairs, 3 runs            12
#   c  Kraken 2, 16 and 32 threads, 16 M pairs, 3 runs    11
#   d  km_session: staging, programming, table, 3 passes, output pass   16
#   e  card, first run as one process, 3 x; once with column 5; one later run   31
#   f  --disk                                              9
#   R  RESUME: about 70 min after P, 80 with --disk; ask for 90 (100); the checkout is for 2 h 30 min and is renewed when it runs short
#   g  the other project's image back on the card, release  2
# Memory: at most about 165 GB beside what the paused jobs hold (they keep theirs); 128 GB more must stay free: 293 GB available at the start,
# and looked at again before every step: too little stops the session.
# Disk: about 0.1 GB of evidence. Everything on tmpfs is removed on the way out.
set -uo pipefail
say() { echo "$(date '+%F %T') $*"; }
do_() { if [ $MODE = plan ]; then echo "+ $*"; else "$@"; fi; }
to() {          # file, command: its output in the file. A child that is waited for, so that a stop signal is acted on at once and reaches it
    local f=$1; shift; if [ $MODE = plan ]; then echo "+ $* > $f"; return; fi
    "$@" > "$f" 2>&1 & wait $!
}
state() { agentctl status "$HOST" 2>/dev/null | sed -n 1p; }        # reads it all: `head -1` would end agentctl with SIGPIPE
unpause() {     # ends the pause named in $FLAG, unless the host is running or the pause is another one by now. An empty $FLAG: just made
    local i all now ours; ours=$(cat "$FLAG" 2>/dev/null)
    for i in 1 2 3 4 5; do
        all=$(agentctl status "$HOST" 2>/dev/null); now=${all%%$'\n'*}         # after a resume that failed in part: "running", with a frozen slice
        if [[ $now == *": running"* && $all != *" frozen "* ]]; then say "the jobs run already"; rm -f "$FLAG"; return 0; fi
        if [ -n "$ours" ] && [[ $now == *": PAUSED"* ]] && [ "$now" != "$ours" ]; then say "NOT RESUMED: somebody else has paused since: $now"; rm -f "$FLAG"; return 0; fi
        if agentctl resume "$HOST"; then say "RESUMED"; rm -f "$FLAG"; return 0; fi
        sleep 5
    done
    say "RESUME FAILED: agentctl resume $HOST"; return 1
}
watchdog() {    # pid, seconds: resumes when the script is gone or the pause has lasted too long
    local end=$(( $(date +%s) + $2 ))
    while [ -e "$FLAG" ] && kill -0 "$1" 2>/dev/null && [ "$(date +%s)" -lt $end ]; do sleep 5; done
    [ -e "$FLAG" ] || return 0
    say "WATCHDOG: $(kill -0 "$1" 2>/dev/null && echo "the pause has lasted $2 s" || echo "the script $1 is gone")"
    until unpause; do sleep 60; done
}
main() {
cd "$(dirname "$0")/../.." || exit 1
LAB=$HOME/lab/scripts; export PATH=$LAB:$HOME/.local/bin:$PATH
FPGA=$(cd ../../.. && pwd)
B=synth/out_build002_r_Explore/kmer.bit; S=ebe251d9380461677189aa2e3069d9252d85af97e4e8415aa11555558f6c0995
OLD=$FPGA/other_project/other.bit
OLD_SHA=0000000000000000000000000000000000000000000000000000000000000000
N=133229485; SMALL=16000000; NAME=cotija_full_main_paired; D=data/reads/cotija; X=data/expect/$NAME; DB=data/index_main/db
DAY=${KM_SAMPLE_RUN:-$(date +%F)}; E=evidence/gate3/sample/$DAY; CPU=evidence/gate3/cpu_baseline/${DAY}_cotija; W=.scratch/big/session; SHMR=${KM_BIG_TEST_ONLY_SHM_ROOT:-/dev/shm}; SHM=$SHMR/km_big
PY=.venv-$(hostname -s)/bin/python; HOST=$(hostname -s); NEED_GB=293; PAUSED=0; OK=""; DISK=0; MAXP=""; PROV=0; TOUCHED=0; END=0; BASE=""; FLAG=$W/paused
NICE=19; QLOAD=4.0
MODE=${1:-}; [ $# = 0 ] || shift
if [ "$MODE" = watchdog ]; then watchdog "$@"; exit; fi
while [ $# -gt 0 ]; do case "$1" in --owner-ok) OK=${2:?his words}; shift 2;; --disk) DISK=1; shift;; --provisional-ok) PROV=1; shift;; --normal-priority) NICE=0; QLOAD=8.0; shift;;
    --max-pause) MAXP=${2:?minutes}; [[ $MAXP =~ ^[1-9][0-9]*$ ]] || { echo "--max-pause: minutes" >&2; exit 2; }; shift 2;; *) echo "unknown $1" >&2; exit 2;; esac; done
case "$MODE" in check|plan|run|restore) ;; *) sed -n '3,20p' sw/big/session.sh; exit 2;; esac
CARD=(nice -n $NICE cardctl exec pcie --project kmer --no-lock --)
MAXP=${MAXP:-$((90 + 10 * DISK))}

check() {
    local bad=0 p; no() { say "MISSING: $*"; bad=1; }
    for p in $D/cotija_{${N},${SMALL}}_{1,2}.fastq $X/{counts.json,calls.bin,trace.bin,trace_off.npy,chan_mask.npy} $DB/{hash,opts,taxo}.k2d $B "$OLD" $PY; do [ -s "$p" ] || no "$p"; done
    p=evidence/gate3/sample/oracle/$NAME.sha256
    git ls-files --error-unmatch $p > /dev/null 2>&1 && git diff --quiet HEAD -- $p || no "the committed proof $p (sw/big/prepare.sh, then commit)"
    [ "$(sha256sum "$B" 2>/dev/null | cut -d' ' -f1)" = $S ] || no "$B with sha256 $S"
    [ "$(sha256sum "$OLD" 2>/dev/null | cut -d' ' -f1)" = $OLD_SHA ] || no "the image to put back, sha256 $OLD_SHA"
    ls evidence/gate3/sample/*/vectors/session.json > /dev/null 2>&1 || say "note: a vectors session is part of the run (3 min, before the pause)"
    make -q -C sw/host build/km_host || no "an up-to-date km_host: make -C sw/host"
    p=$(ls -d "$SHMR"/km_session.* "$SHMR"/km_cpu_baseline.* "$SHM" 2>/dev/null); [ -z "$p" ] || no "a clean $SHMR: $p is there"
    for p in "$E" "$CPU" "${CPU}_16M"; do [ ! -e "$p" ] || no "new evidence folders: $p exists (KM_SAMPLE_RUN=NAME gives others)"; done
    p=$(awk '/MemAvailable/{print int($2 / 1e6)}' /proc/meminfo); [ "$p" -ge $NEED_GB ] || no "$NEED_GB GB of available memory; there are $p"
    p=$(df -B1000000000 --output=avail "$SHMR" | tail -1); [ "$p" -ge 170 ] || no "170 GB in $SHMR; there are $p"
    p=$(cardctl status pcie); echo "$p"; [[ $p == "PCIe card (CARD0): FREE"* ]] || no "the PCIe card, free"
    p=$(others outside); [ "$p" = OTHERS=0 ] || say "note: busy outside the agent slices, no pause stops it: $p, see $W/status.txt"
    [ $bad = 0 ] && say "CHECK OK" || say "CHECK FAILED"; return $bad
}

others() {      # OTHERS=<n> or UNPARSEABLE, by the rule of the runs themselves. outside: without the agents' own jobs, which a pause stops
    mkdir -p $W; agentctl status "$HOST" 2>&1 | awk -v o="${1:-}" '/^  outside /{p = 1} o != "" && !p && /^      /{next} 1' > $W/status.txt
    bash sw/cpu_baseline.sh --parse-agentctl-status $W/status.txt ""
}
alone() {       # others()'s argument, seconds: waits for a host without competitors
    local end=$(( $(date +%s) + $2 )) o
    until o=$(others $1); [ "$o" = OTHERS=0 ]; do
        [ "$(date +%s)" -lt $end ] || { say "NOT ALONE: $o"; sed -n '/^  outside/,$p' $W/status.txt; [ $PROV = 1 ] && [ "$o" != UNPARSEABLE ]; return; }
        sleep 10
    done
}
desk_idle() {   # the desk card hangs on this host too: a pause could stop another project's programming halfway. Idle: lock free, no job running
    local t; t=$(cardctl status desk 2>&1) || return 1
    grep -q '^  lock       free' <<< "$t" && ! grep -E '^  job ' <<< "$t" | grep -qvE '^  job +[^ ]+ pid [0-9]+: gone '
}
pause() {
    if [ $MODE = plan ]; then echo "+ [the pause: by the script with --owner-ok, otherwise by the owner; at most $MAXP minutes]"; return; fi
    alone outside 600 || stop "a busy process that no pause stops: every row would be provisional (--provisional-ok goes on). Nothing was paused"
    if [ -n "$OK" ]; then
        [[ $(state) != *": PAUSED"* ]] || stop "somebody else has paused the host: his work goes first, and his pause is not ours to end"
        local end=$(( $(date +%s) + 1800 )); desk_idle || say "waiting: the desk card (CARD1) is in use, or its state cannot be read"
        until desk_idle; do [ "$(date +%s)" -lt $end ] || stop "the desk card (CARD1) was in use for 30 minutes. Nothing was paused"; renew; sleep 10; done
        say "PAUSE on the owner's word: $OK"; : > "$FLAG"; PAUSED=1
        setsid "$PWD/sw/big/session.sh" watchdog $$ $((60 * MAXP)) > $W/watchdog.log 2>&1 < /dev/null 9>&- & disown
        agentctl pause "$HOST" || stop pause
        state > "$FLAG"
    else
        say "NEEDS THE PAUSE NOW (owner): agentctl pause $HOST     about $((70 + 10 * DISK)) minutes"
        local end=$(( $(date +%s) + 3600 )); until [[ $(state) == *": PAUSED"* ]]; do [ "$(date +%s)" -lt $end ] || stop "no pause within an hour"; renew; sleep 5; done
        PAUSED=2
    fi
    alone "" 30 || stop "the pause did not leave a quiet host"
    say PAUSED; kill -CONT "$BASE"
}
still() {       # before every step: GB that it takes. The pause must still be there, and the memory
    [ $MODE = plan ] && return; local a
    [[ $(state) != *": running"* ]] || stop "the pause has ended (after $MAXP minutes by the watchdog, or by the owner)"
    a=$(awk '/MemAvailable/{print int($2 / 1e6)}' /proc/meminfo); [ "$a" -ge $(($1 + 128)) ] || stop "$a GB of memory available; the next step takes $1, and 128 must stay free"
}
renew() {       # the heartbeat, and always an hour ahead
    local t=$(( $(date +%s) + 3600 )); [ $END -ge $t ] || END=$t
    do_ cardctl renew pcie --project kmer --until "$(date -u -d @$END +%FT%TZ)"
}
resume() {
    case $PAUSED in 1) PAUSED=0; [ ! -e "$FLAG" ] || unpause;; 2) PAUSED=0; say "THE PAUSE CAN END NOW (owner): agentctl resume $HOST";; esac
}
leave() {       # the jobs first: a child can take minutes to end
    local r=$? p; trap '' INT TERM HUP; resume
    for p in $(jobs -p); do kill -TERM "$p" 2>/dev/null; kill -CONT "$p" 2>/dev/null; wait "$p"; done; rm -rf "$SHM"
    p=$(ls -d "$SHMR"/km_session.* "$SHMR"/km_cpu_baseline.* 2>/dev/null); [ -z "$p" ] || say "LEFT IN MEMORY, remove by hand once nothing uses it: $p"
    [ $r = 0 ] || say "ENDED with $r. $([ $TOUCHED = 0 ] && echo "The card was not touched" || echo "The card may still hold kmer, checked out to us: read why it stopped, cardctl status pcie; then sw/big/session.sh restore")"
}
stop() { say "STOPPED: $*"; exit 1; }
quiet() {   # the settle rule (K-27) for the runs that no tool settles
    [ $MODE = plan ] && return; sleep 60; local end=$(( $(date +%s) + 600 ))
    until awk '{exit !($1 <= '$QLOAD')}' /proc/loadavg; do [ "$(date +%s)" -lt $end ] || { say "not quiet, going on"; return; }; sleep 5; done
}
services() {    # every 15 s: what of any user takes over 5 % of a thread (user, nice, %cpu, name); `agentctl status` lists this user's only
    [ $MODE = plan ] || { top -b -d 15 -w 200 | awk '$1 == "top" {print} $1 ~ /^[0-9]+$/ && $9 >= 5 {print "   ", $2, $4, $9, $12; fflush()}' > "$E/services.txt" & }
}
forget() { do_ $PY -I -c 'import os, sys
for p in sys.argv[1:]:
    f = os.open(p, os.O_RDONLY); os.posix_fadvise(f, 0, 0, os.POSIX_FADV_DONTNEED); os.close(f)' "$@"; }

baseline() {    # folder, thread counts, mate 1, mate 2: sw/cpu_baseline.sh in the background, up to its first settling
    local d=$1 t=$2; shift 2
    local cmd=(nice -n $NICE sw/cpu_baseline.sh --db $DB --reads "$1" --paired "$2" --threads "$t" --reps 3 --settle 60 --quiet-load $QLOAD --settle-cap 600 --shm-cap-gib 100 --evd "$d")
    if [ $MODE = plan ]; then echo "+ ${cmd[*]} &   # [wait until its reads are hashed]"; return; fi
    BOUT=$W/$(basename "$d").out; "${cmd[@]}" > "$BOUT" 2>&1 & BASE=$!
    until [ "$(wc -l 2>/dev/null < "$d/read_cuts.sha256" || echo 0)" = 2 ]; do kill -0 $BASE 2>/dev/null || stop "$d: $(tail -3 "$BOUT")"; sleep 2; done
}
finish() {
    [ $MODE = plan ] && return; local t=$(( $(date +%s) + 600 ))
    while kill -0 $BASE 2>/dev/null; do [ "$(date +%s)" -lt $t ] || { renew; t=$((t + 600)); }; sleep 2; done
    wait $BASE || stop "Kraken 2: $(tail -3 "$BOUT")"; say "$1 done"
}
one() {         # name, cache, folder of the index, folder of the reads, more options: sw/big/first_run.py, checked by itself
    local name=$1 cache=$2 db=$3 reads=$4; shift 4; still 80; renew; quiet
    to "$E/first_run/$name.log" "${CARD[@]}" $PY -I sw/big/first_run.py --fq1 "$reads/cotija_${N}_1.fastq" --fq2 "$reads/cotija_${N}_2.fastq" --db "$db" --expect $X \
        --cache "$SHM/$cache" --work "$SHM/work" --out "$E/first_run/$name.json" --threads 32 --quiet-load $QLOAD "$@" || stop "first run $name: $(tail -3 "$E/first_run/$name.log")"
    do_ rm -rf $SHM/work; say "first run $name done"
}
restore() {
    local log; log=$E/restore_$(date +%H%M%S).log; renew || stop "no checkout of ours: nothing programmed"
    to "$log" cardctl exec pcie --project kmer --no-lock -- "${KM_PROGRAM_FPGA:-$FPGA/board_tools/sw/program_fpga.sh}" "$OLD" --expect-sha256 $OLD_SHA || stop "the other project's image is NOT back: $log"
    [ $MODE = plan ] || { grep -q '^PROGRAM_OK:' "$log" && grep -q '^rescan OK' "$log"; } || stop "the other project's image is NOT back: $log"
    do_ cardctl release pcie --project kmer --left "another project's image (sha256 $OLD_SHA), JTAG volatile, by kmer: PROGRAM_OK, rescan OK. Flash not written. Nothing read back by us" || stop release
}
one_only() { exec 9> "$SHMR/km_big.lock"; flock -n 9 || { echo "refused: a session or a restore is running" >&2; exit 2; }; }

if [ $MODE = check ]; then check; exit; fi
if [ $MODE = restore ]; then one_only; mkdir -p "$E"; restore; exit; fi
if [ $MODE = run ]; then
    [ -n "${KM_SESSION_LINK:-}" ] || { echo "KM_SESSION_LINK: the session link that the checkout record needs" >&2; exit 2; }
    grep -q agents /proc/self/cgroup && { echo "refused: under agentctl the pause would freeze this script" >&2; exit 2; }
    [ $NICE = 19 ] || [ "$(nice)" = 0 ] || { echo "refused: --normal-priority from a shell at nice $(nice)" >&2; exit 2; }
    one_only; [[ $(state) != *": PAUSED"* ]] || { echo "refused: the host is paused, and not for this session" >&2; exit 2; }
    check || exit 1
    mkdir -p $W "$E/first_run" "$(dirname "$CPU")"; rm -f "$FLAG"; trap leave EXIT; trap 'exit 130' INT TERM HUP
fi
do_ cardctl checkout pcie --project kmer --purpose "whole-sample measurement, 133 M pairs" --until +2h30m --session "${KM_SESSION_LINK:-LINK}" \
    --image "kmer build002_r_Explore ${S:0:8}" --restore "another project's image, sha256 $OLD_SHA" || stop checkout
TOUCHED=1; END=$(( $(date +%s) + 9000 ))
# the vector sets first (their own programming; no quiet host needed): km_session measures only beside a passed session of this bitstream
to "$W/vectors.out" "${CARD[@]}" $PY -I sw/km_session.py vectors --bit $B --expect-sha256 $S --evd "$E/vectors" || stop "vectors: $(tail -2 $W/vectors.out)"
say "a: Kraken 2's files to tmpfs"; baseline "$CPU" 16 $D/cotija_${N}_1.fastq $D/cotija_${N}_2.fastq
[ $MODE = plan ] || kill -STOP "$BASE"      # it settles; the pause may take the owner an hour, and its settling has a cap
renew; pause; services
say "b: Kraken 2, all pairs"; finish b; renew; still 45
say "c: Kraken 2, 16 M pairs"; baseline "${CPU}_16M" "16 32" $D/cotija_${SMALL}_1.fastq $D/cotija_${SMALL}_2.fastq; finish c
say "d: the measured session"; renew; still 166
to "$W/measure.out" "${CARD[@]}" $PY -I sw/km_session.py measure --bit $B --expect-sha256 $S --config $NAME --threads 32 --chunk 1048576 --ring-cut on --prep-cache verify --quiet-load $QLOAD \
    --evd "$E/measure" || stop "measure: $(tail -2 $W/measure.out)"
say "e: first runs"; still 166
do_ mkdir -p $SHM/db && do_ cp $DB/hash.k2d $DB/opts.k2d $DB/taxo.k2d $SHM/db/ && do_ cp $D/cotija_${N}_1.fastq $D/cotija_${N}_2.fastq $SHM/ || stop "copies to $SHM"
for i in 1 2 3; do one first_$i cache$i $SHM/db $SHM; done
one first_columns_1_to_5 cache4 $SHM/db $SHM --trace
one later cache1 $SHM/db $SHM
if [ $DISK = 1 ]; then
    say "f: from the disk store"; do_ rm -rf $SHM/db $SHM/cotija_*
    forget $DB/*.k2d $D/cotija_${N}_{1,2}.fastq; one disk_first cache5 $DB $D
    forget $DB/*.k2d $D/cotija_${N}_{1,2}.fastq; quiet
    to "$E/first_run/disk_kraken2.txt" bash -c "time nice -n $NICE sw/oracle.sh run -- --db $DB --threads 16 --minimum-hit-groups 2 --output /dev/null --paired $D/cotija_${N}_1.fastq $D/cotija_${N}_2.fastq" || stop "Kraken 2 from disk"
fi
resume
say "g: restore"; restore
say "SESSION DONE: $E, $CPU, ${CPU}_16M. Next: sw/big/result.py $E $CPU ${CPU}_16M; the chart (docs/media/sample/README.md); commit"
}
main "$@"; exit
