# SPDX-License-Identifier: Apache-2.0
# kmer Gate 2 Task 4: what a simulation log says about an edited RTL. Sourced by tb/xrand_neg.sh and the mutant scripts
# (evidence/gate2/t4/mutants/run_mut.sh, t8/mutants.sh). Checked by tb/verdict_test.sh.
#
#   cpu_limited <CPU seconds> <command ...>   the command under a limit of CPU time, not of wall time: `agentctl pause` can
#                                             freeze a job for hours. A hung DUT does not need it: every wait of the testbenches
#                                             has a cycle budget that ends in $fatal.
#   verdict <log> <exit code> [<more output>] prints one of
#     survived              exit 0 and the PASS line
#     KILLED: <file:line: message>    a $fatal of a check: the only thing that counts as seeing the edit
#     ERROR: <reason>       everything else: a time limit, a crash, a missing or damaged input, a $fatal in which the testbench
#                           speaks about itself (its coverage counts, its set-up, its timing assumptions)
# The testbenches of Gate 1 have no common prefix for the last kind, so their messages are listed here. tb_km_shell uses
# "COVERAGE:" and "TB:".
NOT_A_CHECK='COVERAGE:|TB:|cannot (open|write)|bad case line|the full set has|no lines$|parse error|not hex:|\+(gen|set|dir|run|seed)|cases\.txt line|csr\.txt|parent\.txt|frag_hex|call_hex'
# tb_km_top: loader and set-up
NOT_A_CHECK+='|more than [0-9]+ (databases|fragments)|tb: (batch|fragment words|trace records|lookups) beyond|of another database in the batch|gen_directed wrote|cases, expected|read_index of a case|the last trace record is not END|fields for [0-9]+ lookups|perf set:'
# tb_km_top: did the run reach the state it is about
NOT_A_CHECK+='|never counted|never 8 reads outstanding|no back-pressure on the head|the slice never filled|trace FIFO never filled|hold: input stalled|hold: only|offsets seen|abort_last: (offset|ABORT in step)|learnt push cycle|too late for cycle|abort_push: cycle [0-9]+ not reached|abort_push: ab_req in cycle|first offered in cycle|both must occur|expected 4 and 5|the second ABORT came after|SLVERR batch reads no line|abort_random: [0-9]+ aborts|cut stream not sent|not draining at the next GO'
# ... an ABORT after the tlast beat's push, and the push came in another cycle than learnt (-1, no push, is a check)
NOT_A_CHECK+='|ABORT at [1-9][0-9]*: tlast beat pushed in cycle [0-9]'
# tb_km_replay: loader and coverage
NOT_A_CHECK+='|(events|hash|probe|tokens) line [0-9]|hash row|tally row|FEND events|rows left over|no MAH in|missing \+gen|never reached'

cpu_limited() { ( ulimit -t "$1"; shift; "$@" ); }

verdict() {
  local f
  if [ "$2" = 0 ] && grep -qs '^PASS ' "$1" && ! grep -qs '%Fatal' "$1"; then echo "survived"; return; fi
  if grep -qs 'CPU time limit exceeded' "$1" ${3:+"$3"} || [ "$2" = 152 ] || [ "$2" = 124 ] || [ "$2" = 137 ]; then echo "ERROR: time limit or killed from outside (exit $2)"; return; fi
  f=$(grep -m1 '%Fatal' "$1" 2>/dev/null | sed 's/Assertion failed in TOP\.//; s/^.*%Fatal: //' | cut -c1-240)
  if [ -z "$f" ]; then echo "ERROR: exit $2 without a \$fatal: $(tail -n 1 "$1" 2>/dev/null | cut -c1-160)"
  elif grep -qE "$NOT_A_CHECK" <<< "$f"; then echo "ERROR: not a check: $f"
  else echo "KILLED: $f"; fi
}
