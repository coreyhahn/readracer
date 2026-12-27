#!/usr/bin/env bash
# the main_index step of run.sh again, after test_check_passes_on_committed's expected case count was corrected 695 -> 702
cd /path/to/readracer && source sw/env.sh
E=evidence/gate0/vectors/2026-11-27_fix1
echo "$(date -u +%FT%TZ) rerun main_index suite under --mem 40G" >> $E/run.log
$HOME/lab/scripts/agentctl run --group fpga --mem 40G --nice 19 -- bash -c "/usr/bin/time -v $UV run --project $KM_CORE --frozen python -I -m pytest ref/tests -q -W error -m main_index -p no:cacheprovider > $E/suite_main_index.log 2> $E/suite_main_index.time"; echo "$(date -u +%FT%TZ) exit $?" >> $E/run.log
