#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
# Self-test of sw/cpu_baseline.sh without the real oracle: stub kraken2 + stub agentctl, tiny fake database, in a mktemp directory
# (removed afterwards). Covers: the agentctl status scan (M4: named scope, second cpu_baseline.sh run, unparseable, paused, empty),
# processes outside the slices and a failed status (ruling K-32), host names of URLs kept out of the evidence,
# quiet = yes / no end to end, the `nice` column and host.txt, the stop-at-first-frozen path (D6, via the test-only hook), the working
# directory left clean. Final fix wave: the stub runs work under the test's own KM_CPU_BASELINE_TEST_ONLY_SHM_ROOT (m10: a real run's
# /dev/shm/km_cpu_baseline.* neither fails the test nor is refused by it), a stale directory there is refused (exit 2), an oracle whose
# classify is not the K-21 pin is refused (exit 6, oracle.sh's message), and the settle poll (Q-b) through KM_CPU_BASELINE_TEST_ONLY_LOADAVG:
# the cap reached (quiet = no, waited_s = settle + cap), the load falling below the limit during the poll (quiet = yes), and no poll at all.
# Usage: sw/test_cpu_baseline.sh [STATUS_FILE...]   (extra files are scanned and printed, e.g. the committed agentctl_status_*.txt)
set -uo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"; S="$HERE/cpu_baseline.sh"
T="$(mktemp -d)"; trap 'rm -rf "$T"' EXIT
FAIL=0; ok() { echo "PASS  $1"; }; bad() { echo "FAIL  $1"; FAIL=1; }
expect() { [ "$2" = "$3" ] && ok "$1 ($3)" || bad "$1: got '$2', expected '$3'"; }

CAP='ffmpeg -loglevel warning -fflags +discardcorrupt -rtsp_transport tcp -i rtsp://<redacted>@192.0.2.7:554/h26'
hdr='labhost: running'; sl='  agents.slice           active    3 processes   100 MiB'
printf '%s\n%s\n      agents-fpga.slice/run-rOWN.scope  bash /x/sw/cpu_baseline.sh --db y\n  outside the agent slices, over 50 %% of a thread averaged over their life (pid, %%cpu, command):\n      46688 83.0  '"$CAP"'\n' "$hdr" "$sl" > "$T/own_only.txt"
printf '%s\n%s\n      agents-fpga.slice/run-rOWN.scope  bash /x/sw/cpu_baseline.sh\n      agents-fpga.slice/mynamed.scope  /usr/bin/make\n' "$hdr" "$sl" > "$T/named.txt"
printf '%s\n%s\n      agents-fpga.slice/run-rOWN.scope  bash /x/sw/cpu_baseline.sh --a\n      run-rTWO.scope  bash /x/sw/cpu_baseline.sh --b\n' "$hdr" "$sl" > "$T/second_run.txt"
printf 'gibberish\nnothing here\n' > "$T/garbage.txt"
printf 'labhost: PAUSED since now\n%s\n' "$sl" > "$T/paused.txt"
: > "$T/empty.txt"
printf '%s\n  agents.slice           no jobs\n' "$hdr" > "$T/nojobs.txt"
expect "scan: own scope only"            "$("$S" --parse-agentctl-status "$T/own_only.txt" run-rOWN.scope)" OTHERS=0
expect "scan: a named scope counts"      "$("$S" --parse-agentctl-status "$T/named.txt" run-rOWN.scope)" OTHERS=1
expect "scan: a second cpu_baseline.sh"  "$("$S" --parse-agentctl-status "$T/second_run.txt" run-rOWN.scope)" OTHERS=1
expect "scan: unparseable"               "$("$S" --parse-agentctl-status "$T/garbage.txt" run-rOWN.scope)" UNPARSEABLE
expect "scan: paused"                    "$("$S" --parse-agentctl-status "$T/paused.txt" run-rOWN.scope)" UNPARSEABLE
printf 'labhost: PAUSED 2026-12-23 by x\n  agents.slice           frozen  110 processes  140391 MiB\n      agents-other.slice/run-rAB.scope /usr/bin/bash x.sh\n  agents-gpu.slice       no jobs\n' > "$T/frozen.txt"
sed 's/  agents-gpu.slice       no jobs/  other.slice            active    2 processes      10 MiB/' "$T/frozen.txt" > "$T/half_frozen.txt"
printf 'labhost: running\n  agents.slice           active    3 processes  900 MiB\n      agents-dbstandby.slice/libpod-f97a2c.scope dbserver --auth\n' > "$T/db.txt"
{ cat "$T/db.txt"; echo '      agents-x.slice/libpod-f97a2c.scope dbserver --auth'; } > "$T/db_and_other.txt"
expect "scan: paused, all frozen"        "$("$S" --parse-agentctl-status "$T/frozen.txt" "")" OTHERS=0
expect "scan: paused, one slice active"  "$("$S" --parse-agentctl-status "$T/half_frozen.txt" "")" UNPARSEABLE
expect "scan: the database standby only"  "$("$S" --parse-agentctl-status "$T/db.txt" "")" OTHERS=0
expect "scan: another container counts"  "$("$S" --parse-agentctl-status "$T/db_and_other.txt" "")" OTHERS=1
expect "scan: empty output"              "$("$S" --parse-agentctl-status "$T/empty.txt" run-rOWN.scope)" UNPARSEABLE
expect "scan: no jobs"                   "$("$S" --parse-agentctl-status "$T/nojobs.txt" "")" OTHERS=0
expect "scan: own unknown counts every scope" "$("$S" --parse-agentctl-status "$T/own_only.txt" "")" OTHERS=1
# ruling K-32: busy processes outside the agent slices count, but for the run's own pids and the standing list
OUT='  outside the agent slices, over 50 % of a thread averaged over their life (pid, %cpu, command):'
printf '%s\n' 'labhost: running' '  agents.slice           no jobs' "$OUT" '      2592638 110  python3 ../../x/other_project.py w' "      34180 95.2  $CAP" > "$T/outside.txt"
{ cat "$T/frozen.txt"; tail -n 3 "$T/outside.txt"; } > "$T/frozen_outside.txt"
printf '%s\n' 'labhost: running' '  agents.slice           no jobs' "$OUT" '      77 60.5  .venv-labhost/bin/python -I sw/km_session.py' '      78 99  ffmpeg -i film.mkv out.mp4' > "$T/own_pid.txt"
printf '%s\n' 'labhost: running' '  agents.slice           no jobs' "$OUT" '      something else' > "$T/odd_outside.txt"
{ cat "$T/nojobs.txt"; echo '(agentctl status failed: rc=1)'; } > "$T/failed_plain.txt"
{ cat "$T/nojobs.txt"; echo "$OUT"; echo "      34180 95.2  $CAP"; echo '(agentctl status failed: rc=1)'; } > "$T/failed_outside.txt"
{ echo '(agentctl status failed: rc=1)'; cat "$T/nojobs.txt"; } > "$T/failed_first.txt"
expect "scan: a busy process outside the slices counts" "$("$S" --parse-agentctl-status "$T/outside.txt" "")" OTHERS=1
expect "scan: ... on a paused host too"  "$("$S" --parse-agentctl-status "$T/frozen_outside.txt" "")" OTHERS=1
expect "scan: the run's own pid does not, another ffmpeg does" "$("$S" --parse-agentctl-status "$T/own_pid.txt" "" "1 77")" OTHERS=1
expect "scan: without its pid the run counts" "$("$S" --parse-agentctl-status "$T/own_pid.txt" "" "7 770")" OTHERS=2
expect "scan: an odd line outside the slices" "$("$S" --parse-agentctl-status "$T/odd_outside.txt" "")" UNPARSEABLE
for k in plain outside first; do
  expect "scan: a failed status, $k"     "$("$S" --parse-agentctl-status "$T/failed_$k.txt" "")" UNPARSEABLE
done
for f in "$@"; do echo "INFO  $f -> $("$S" --parse-agentctl-status "$f" "")"; done

# stubs
mkdir -p "$T/bin" "$T/db"; for f in hash.k2d opts.k2d taxo.k2d; do head -c 1000 /dev/urandom > "$T/db/$f"; done
printf '@r\nACGT\n+\nIIII\n' > "$T/r1.fq"; cp "$T/r1.fq" "$T/r2.fq"
printf '#!/bin/bash\n[ "$1" = --version ] && { echo "Kraken version STUB"; exit 0; }\nsleep 1\necho "1 sequences (0.00 Mbp) processed in 0.001s (60.0 Kseq/m, 0.01 Mbp/m)." >&2\n' > "$T/bin/kraken2"; printf '#!/bin/bash\n' > "$T/bin/classify"
for k in quiet:'' busy:'      run-rXYZ.scope  /usr/bin/make' garbage:BAD; do n="${k%%:*}"; l="${k#*:}"
  if [ "$l" = BAD ]; then printf '#!/bin/bash\necho gibberish\n' > "$T/agentctl_$n"
  else printf '#!/bin/bash\necho "labhost: running"\necho "  agents.slice           active 1 processes 1 MiB"\n%s\n' "${l:+echo \"$l\"}" > "$T/agentctl_$n"; fi; done
# a competitor that appears during the repetition: the first status call is clean, later ones list another scope
printf '#!/bin/bash\nc="%s/flip.count"; n=$(cat "$c" 2>/dev/null || echo 0); echo $((n+1)) > "$c"\necho "labhost: running"\necho "  agents.slice           active 1 processes 1 MiB"\n[ "$n" -ge 1 ] && echo "      run-rLATE.scope  /usr/bin/make"\nexit 0\n' "$T" > "$T/agentctl_flip"
printf '#!/bin/bash\ncat "%s"\n' "$T/outside.txt" > "$T/agentctl_outside"
printf '#!/bin/bash\ncat "%s"\n' "$T/standing.txt" > "$T/agentctl_standing"; grep -v other_project "$T/outside.txt" > "$T/standing.txt"
printf '#!/bin/bash\ncat "%s"\nexit 7\n' "$T/standing.txt" > "$T/agentctl_fails"
chmod +x "$T"/bin/* "$T"/agentctl_*
mkdir -p "$T/shm"; STUB_SHA="$(sha256sum "$T/bin/classify" | cut -d' ' -f1)"   # the stub classify is not the K-21 pin: accepted by its hash
OPTS=(--settle 0 --quiet-load 1000)
run() { # name agentctl threads [env...]   (settle options from OPTS)
  local n="$1" a="$2" th="$3"; shift 3
  env KM_ACCEPT_ORACLE_SHA256="$STUB_SHA" KM_CPU_BASELINE_TEST_ONLY_SHM_ROOT="$T/shm" "$@" AGENTCTL="$T/agentctl_$a" KM_KRAKEN2_DIR="$T/bin" "$S" --db "$T/db" --reads "$T/r1.fq" --paired "$T/r2.fq" --threads "$th" --reps 1 "${OPTS[@]}" --evd "$T/evd_$n" > "$T/out_$n.txt" 2>&1; echo $?; }
col() { awk -F, -v c="$2" 'NR==1{for(i=1;i<=NF;i++)if($i==c)k=i} NR==2{print $k}' "$T/evd_$1/runs.csv"; }
rc=$(run q quiet 1 A=1); expect "run: quiet stub status -> exit" "$rc" 0; expect "run: quiet = yes" "$(col q quiet)" yes
expect "run: nice column = the process's nice" "$(col q nice)" "$(ps -o ni= -p $$ | tr -d ' ')"
grep -q '^nice: ' "$T/evd_q/host.txt" && ok "host.txt has nice" || bad "host.txt has no nice"
rc=$(run fl flip 1 A=1); expect "run: competitor appearing mid-repetition (after-sample) -> quiet = no" "$(col fl quiet)" no
[ -s "$T/evd_fl/agentctl_status_before_t1_r1.txt" ] && [ -s "$T/evd_fl/agentctl_status_after_t1_r1.txt" ] && ok "before and after status files saved" || bad "status files missing"
rc=$(run b busy 1 A=1); expect "run: busy stub -> quiet = no" "$(col b quiet)" no
rc=$(run g garbage 1 A=1); expect "run: unparseable status -> quiet = no" "$(col g quiet)" no
rc=$(run o outside 1 A=1); expect "run: a busy process outside the slices -> quiet = no" "$(col o quiet)" no
rc=$(run s standing 1 A=1); expect "run: the standing video capture alone -> quiet = yes" "$(col s quiet)" yes
grep -q '10\.9\.8\.7' -r "$T/evd_s" "$T/evd_o" && bad "a host name of a URL is in the evidence" || ok "no host name of a URL in the evidence"
expect "the rest of that line is kept" "$(grep -c 'rtsp://<host>/h26$' "$T/evd_s/agentctl_status_before_t1_r1.txt")" 1
rc=$(run x fails 1 A=1); expect "run: agentctl fails after a clean text -> quiet = no" "$(col x quiet)" no
expect "run: its exit status is in the file" "$(tail -n 1 "$T/evd_x/agentctl_status_after_t1_r1.txt")" "(agentctl status failed: rc=7)"
grep -Eq '^cpu affinity: [0-9]' "$T/evd_q/host.txt" && grep -Eq '^numa node of the PCIe card: (-?[0-9]+|unknown)' "$T/evd_q/host.txt" && ok "host.txt has the NUMA node and the affinity" || bad "host.txt lacks the NUMA node or the affinity"
rc=$(run f quiet "1 2" KM_CPU_BASELINE_TEST_ONLY_FREEZE_SAMPLER=1,1,2); expect "frozen: exit 5" "$rc" 5
expect "frozen: stopped at the first frozen row (1 data row)" "$(( $(wc -l < "$T/evd_f/runs.csv") - 1 ))" 1
expect "frozen: row says frozen" "$(col f frozen)" yes
grep -q '^VOID' "$T/out_f.txt" && ok "frozen: VOID printed" || bad "frozen: no VOID line"
[ -z "$(ls -d "$T"/shm/km_cpu_baseline.* 2>/dev/null)" ] && ok "working directory (test shm root) clean after the frozen exit" || bad "test shm root not clean"
real_runs="$(ls -d /dev/shm/km_cpu_baseline.* 2>/dev/null || true)"
[ -z "$real_runs" ] || echo "INFO  a real baseline run's directory exists ($real_runs): not this test's, left alone"
# the oracle pin (ruling K-21): without the accepted hash the stub oracle is refused and the rc passed through
rc=$(run nopin quiet 1 KM_ACCEPT_ORACLE_SHA256=); expect "oracle not the pin: exit" "$rc" 6
grep -q 'ORACLE MISMATCH' "$T/out_nopin.txt" && ok "oracle not the pin: oracle.sh's message printed" || bad "oracle not the pin: no MISMATCH line"
[ ! -e "$T/evd_nopin" ] && ok "oracle not the pin: nothing written" || bad "oracle not the pin: evidence directory created"
# a stale directory under the shm root is refused before anything is copied
mkdir "$T/shm/km_cpu_baseline.stale1"
rc=$(run stale quiet 1 A=1); expect "stale working directory: exit" "$rc" 2
grep -q 'stale directory' "$T/out_stale.txt" && ok "stale working directory: named" || bad "stale working directory: no message"
rmdir "$T/shm/km_cpu_baseline.stale1"
# the settle poll (Q-b): load from a file; every 5 s; the cap counts the polling only
echo "9.00 9.00 9.00 1/1 1" > "$T/load_hi"
OPTS=(--settle 1 --quiet-load 4.0 --settle-cap 5)
rc=$(run cap quiet 1 KM_CPU_BASELINE_TEST_ONLY_LOADAVG="$T/load_hi"); expect "settle cap: exit" "$rc" 0
expect "settle cap: quiet = no (load above the limit at the cap)" "$(col cap quiet)" no
expect "settle cap: loadavg_before is the polled value" "$(col cap loadavg_before)" 9.00
w="$(col cap waited_s)"; [ "$w" -ge 6 ] && [ "$w" -le 8 ] && ok "settle cap: waited_s = settle 1 + cap 5 ($w)" || bad "settle cap: waited_s $w, expected 6..8"
expect "settle cap: poll lines (at 0 s; the cap at 5 s ends the poll)" "$(grep -c '^poll: load 9.00 > 4.0' "$T/out_cap.txt")" 1
echo "9.00 9.00 9.00 1/1 1" > "$T/load_fall"; ( sleep 3; echo "0.50 0.50 0.50 1/1 1" > "$T/load_fall" ) &
OPTS=(--settle 1 --quiet-load 4.0 --settle-cap 30)
rc=$(run fall quiet 1 KM_CPU_BASELINE_TEST_ONLY_LOADAVG="$T/load_fall"); wait
expect "settle fall: exit" "$rc" 0
expect "settle fall: quiet = yes once the load is below the limit" "$(col fall quiet)" yes
expect "settle fall: loadavg_before" "$(col fall loadavg_before)" 0.50
w="$(col fall waited_s)"; [ "$w" -ge 6 ] && [ "$w" -le 8 ] && ok "settle fall: waited_s = settle 1 + one 5 s poll ($w)" || bad "settle fall: waited_s $w, expected 6..8"
echo "0.50 0.50 0.50 1/1 1" > "$T/load_lo"
OPTS=(--settle 2 --quiet-load 4.0 --settle-cap 30)
rc=$(run lo quiet 1 KM_CPU_BASELINE_TEST_ONLY_LOADAVG="$T/load_lo"); expect "settle quiet at once: exit" "$rc" 0
w="$(col lo waited_s)"; [ "$w" -ge 2 ] && [ "$w" -le 3 ] && ok "settle quiet at once: waited_s = the settle sleep ($w)" || bad "settle quiet at once: waited_s $w, expected 2..3"
expect "settle quiet at once: no poll line" "$(grep -c '^poll:' "$T/out_lo.txt")" 0
echo "---- stub runs: runs.csv of the quiet case, host.txt, VOID output"; cat "$T/evd_q/runs.csv" "$T/evd_q/host.txt"; grep -h 'start:\|row:\|VOID\|WARNING' "$T"/out_*.txt
[ "$FAIL" -eq 0 ] && echo "ALL PASS" || echo "FAILED"; exit "$FAIL"
