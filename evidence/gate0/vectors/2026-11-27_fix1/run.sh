#!/usr/bin/env bash
# Part B fix round 1: the commands as run (labhost), each logged with date stamps in this directory.
cd /path/to/readracer && source sw/env.sh
E=evidence/gate0/vectors/2026-11-27_fix1
A=$HOME/lab/scripts/agentctl
step() { echo "$(date -u +%FT%TZ) $*" >> $E/run.log; }
PY="$UV run --project $KM_CORE --frozen python -I"
# 1. the three databases built afresh into a NEW directory (proof for I2)
for n in tiny small capped; do
  step "rebuild $n into data/synth_rebuild/$n: $A run --group fpga --mem 4G --nice 19 -- gen_synth_db.py --name $n --out data/synth_rebuild/$n --evidence $E/rebuild"
  mkdir -p $E/rebuild
  $A run --group fpga --mem 4G --nice 19 -- $PY ref/gen_synth_db.py --name $n --out data/synth_rebuild/$n --evidence $E/rebuild >> $E/rebuild/$n.stdout 2>&1; step "exit $?"
done
# 2. generation into tb/vectors (default --out, real oracle), then the full check, then the check against the REBUILT databases
step "generate: $A run --group fpga --mem 40G --nice 19 -- ref/gen_vectors.py"
$A run --group fpga --mem 40G --nice 19 -- $PY ref/gen_vectors.py > $E/generate.log 2>&1; step "exit $?"
step "check: ref/gen_vectors.py --check"
$A run --group fpga --mem 40G --nice 19 -- $PY ref/gen_vectors.py --check > $E/check.log 2>&1; step "exit $?"
step "check against rebuilt databases: ref/gen_vectors.py --check --synth-dir data/synth_rebuild"
$A run --group fpga --mem 40G --nice 19 -- $PY ref/gen_vectors.py --check --synth-dir data/synth_rebuild > $E/check_rebuilt.log 2>&1; step "exit $?"
# 3. suites with peak memory
step "standard suite under --mem 4G: /usr/bin/time -v pytest ref/tests -q -W error"
$A run --group fpga --mem 4G --nice 19 -- bash -c "/usr/bin/time -v $UV run --project $KM_CORE --frozen python -I -m pytest ref/tests -q -W error -p no:cacheprovider > $E/suite_standard.log 2> $E/suite_standard.time"; step "exit $?"
step "main_index suite under --mem 40G: /usr/bin/time -v pytest ref/tests -q -W error -m main_index"
$A run --group fpga --mem 40G --nice 19 -- bash -c "/usr/bin/time -v $UV run --project $KM_CORE --frozen python -I -m pytest ref/tests -q -W error -m main_index -p no:cacheprovider > $E/suite_main_index.log 2> $E/suite_main_index.time"; step "exit $?"
step "done"
