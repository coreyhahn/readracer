#!/bin/bash
# SPDX-License-Identifier: Apache-2.0
# test_gates.sh: proves that the launchers refuse, that each gate of gates.sh fails when it must (planted logs), and that both
#   launchers run from start to end and stop at the right gate (a copy of the tree with a fake `vivado`). No Vivado.
# In the public copy KM_BUILD_HOST is this host unless set; in the lab's tree run it on labhost (the launchers refuse other hosts first). Prints one line per case; exits 1 on any miss.
set -uo pipefail
S=$(cd "$(dirname "$0")" && pwd)
W=$(mktemp -d); trap 'rm -rf "$W"' EXIT
source "$S/gates.sh"; unset KM_NO_AGENTCTL; export KM_BUILD_HOST=${KM_BUILD_HOST:-$(hostname -s)}
echo '0::/user.slice/agents.slice/agents-test.slice/run-x.scope' > "$W/cg"; export KM_CGROUP_FILE=$W/cg
# the host as the launchers see it: planted, so that the cases do not depend on what runs on labhost
CG=$W/cgroot; SC=$CG/user.slice/agents.slice/agents-test.slice/run-x.scope; mkdir -p "$SC"; export KM_CGROUP_ROOT=$CG
G() { echo $(( $1 << 30 )); }
G 32 > "$SC/memory.max"; echo 'oom_kill 0' > "$SC/memory.events"
mem() { echo "MemAvailable: $(( $1 * 1048576 )) kB" > "$W/meminfo"; }; mem 400; export KM_MEMINFO=$W/meminfo
load() { echo "$1 $2 0.00 1/100 1" > "$W/loadavg"; }; load 1.00 1.00; export KM_LOADAVG=$W/loadavg
# stands in for agentctl run: notes its arguments, runs the command
cat > "$W/agentctl" <<'A'
#!/bin/bash
[ "$1" = run ] || exit 9
echo "$*" >> "$(dirname "$0")/agentctl.calls"; [ -z "${FAKE_NOSTART:-}" ] || exit 0
while [ "$1" != -- ]; do shift; done; shift; exec "$@"
A
chmod +x "$W/agentctl"; export KM_AGENTCTL=$W/agentctl
n=0; bad=0
# t <name> <ok|fail> <text the output must hold> <command...>
t() {
    local name=$1 want=$2 text=$3 out got; shift 3
    n=$((n + 1))
    if out=$("$@" 2>&1); then got=ok; else got=fail; fi
    if [ "$got" = "$want" ] && [[ "$out" == *"$text"* ]]; then echo "ok   $name"; else bad=$((bad + 1)); echo "MISS $name: got $got, output: $out"; fi
}
L=$S/launch_build.sh; R=$S/launch_rolls.sh
NO=test_gates_must_not_exist
t variant_none    fail 'always dqterm'        "$L" $NO none
t variant_rdvref  fail 'always dqterm'        "$L" $NO rdvref
t variant_as_arg  fail 'always dqterm'        "$L" $NO dqterm
t env_km_variant  fail 'dqterm only'          env KM_MIG_VARIANT=none "$L" $NO
t env_hs_variant  fail 'dqterm only'          env HS_MIG_VARIANT=dqterm_rdvref "$L" $NO
t env_dm          fail 'DM_DBI_RD only'       env OPUS_DDR4_DM=DM_NO_DBI "$L" $NO
t env_stub        fail 'KM_STUB is set'       env KM_STUB=1 "$L" $NO
t slr1            fail 'not SLR0 or SLR2'     env KM_SLR=SLR1 "$L" $NO
t bad_name        fail 'build name'           "$L" 'a b'
t synth_only_2    fail 'SYNTH_ONLY'           env SYNTH_ONLY=2 "$L" $NO
t finish_missing  fail 'not found'            "$L" --finish $NO
t rolls_variant   fail 'dqterm only'          env HS_MIG_VARIANT=none "$R" $NO Explore
t rolls_directive fail 'not a valid'          "$R" $NO Explore ExtraPostPlacementOpt
t rolls_twice     fail 'given twice'          "$R" $NO Explore Explore
t rolls_missing   fail 'not found'            "$R" $NO Explore
t no_agentctl     fail 'not started under'    env KM_CGROUP_FILE=/dev/null "$L" $NO
t rolls_five      fail 'at most 4'            "$R" $NO Explore ExtraTimingOpt SpreadLogic_high AltSpreadLogic_high ExtraNetDelay_high
t create_only_2   fail 'CREATE_ONLY'          env CREATE_ONLY=2 "$L" $NO
bash -c 'exec -a "vivado -source /planted/build.tcl" sleep 60' & OB=$!; sleep 0.3
t rolls_beside_4  fail 'at most 3 rolls'      "$R" $NO Explore ExtraTimingOpt SpreadLogic_high AltSpreadLogic_high
t rolls_beside_3  fail 'not found'            "$R" $NO Explore ExtraTimingOpt SpreadLogic_high
kill $OB; wait $OB 2>/dev/null
# N1: memory per roll, and 128 GB left on the host
t roll_gb_small   fail 'needs at least 32'    env KM_ROLL_GB=24 "$R" $NO Explore
mem 189
t rolls_mem_two   fail 'leaves 125 GB'        "$R" $NO Explore ExtraTimingOpt
t rolls_mem_one   fail 'not found'            "$R" $NO Explore
mem 223
t rolls_mem_223   fail 'leaves 127 GB'        "$R" $NO Explore ExtraTimingOpt SpreadLogic_high
mem 224
t rolls_mem_224   fail 'not found'            "$R" $NO Explore ExtraTimingOpt SpreadLogic_high
# a running roll that holds 2 of its 32 GB still counts with the other 30
bash -c 'exec -a "/p/synth/out_planted_r_Explore/inputs/scripts/launch_rolls.sh --one planted" sleep 60' & OB=$!; sleep 0.3
PC=$CG$(sed -n 's/^0:://p' /proc/$OB/cgroup); mkdir -p "$PC"; G 32 > "$PC/memory.max"; echo "anon $(G 2)" > "$PC/memory.stat"
t rolls_reserved  fail '30 GB still reserved' "$R" $NO Explore ExtraTimingOpt SpreadLogic_high
t rolls_reserved2 fail 'not found'            "$R" $NO Explore ExtraTimingOpt
mem 400
t rolls_beside_r  fail 'out_planted_r_Explore' "$R" $NO Explore ExtraTimingOpt SpreadLogic_high AltSpreadLogic_high
kill $OB; wait $OB 2>/dev/null
for m in 24 max; do
    if [ $m = max ]; then echo max > "$SC/memory.max"; else G $m > "$SC/memory.max"; fi
    t scope_mem_$m fail 'memory.max is'       require_scope_mem 32 1
done
G 72 > "$SC/memory.max"
t scope_mem_3     fail 'need 96G'             require_scope_mem 32 3
G 96 > "$SC/memory.max"
t scope_mem_3ok   ok   ''                     require_scope_mem 32 3
G 32 > "$SC/memory.max"
# N5: the host's load
load 25.00 20.00
t rolls_load      fail 'host load 25 + 24'    "$R" $NO Explore ExtraTimingOpt SpreadLogic_high
load 1.00 25.00
t rolls_load5     fail 'host load 25 + 24'    "$R" $NO Explore ExtraTimingOpt SpreadLogic_high
t rolls_load_two  fail 'not found'            "$R" $NO Explore ExtraTimingOpt
t rolls_load_over fail 'not found'            env KM_MAX_LOAD=49 "$R" $NO Explore ExtraTimingOpt SpreadLogic_high
t load_not_number fail 'not a number'         env KM_MAX_LOAD=lots "$R" $NO Explore
load 1.00 1.00
# N3: the usage names the builds that can feed rolls
t usage_rolls     fail 'killed during implementation' "$R"
t usage_build     fail 'killed during implementation' "$L"
t in_snapshot     fail "launcher's own use"   env KM_CORE_DIR="$S/../.." "$L" --in-snapshot $NO
t rolls_one       fail "launcher's own use"   env KM_CORE_DIR="$S/../.." "$R" --one $NO Explore
t no_out_dir      ok   ''                     test ! -e "$S/../out_$NO"

cd "$W"
mk() { mkdir -p "proj/kmer.runs/$1"; printf '%s\n' "${2:-synth_design completed successfully}" "${3:-}" > "proj/kmer.runs/$1/runme.log"; }
K=bd_kmer_0_0_synth_1; B=bd_kbuf_0_0_synth_1
t tcl_checks      ok   'TEST_CHECKS 21/21 OK' tclsh "$S/test_checks.tcl"
t rtl_no_logs     fail 'found 0 + 0'          gate_own_rtl
mk $K
t rtl_one_log     fail 'found 1 + 0'          gate_own_rtl
mk $B
t rtl_clean       ok   'OWN_RTL_CW_OK'        gate_own_rtl
mk $B x
t rtl_cache_hit   fail 'no completed'         gate_own_rtl
mk $B '' 'CRITICAL WARNING: [Synth 8-6859] multi-driven net'
t rtl_critical    fail '8-6859'               gate_own_rtl
mk $B; mk bd_kbuf_0_1_synth_1
t rtl_two_kbuf    fail 'found 1 + 2'          gate_own_rtl
mk impl_1
t xdc_clean       ok   'XDC_CW_OK'            gate_xdc_cw proj/kmer.runs/impl_1/runme.log
mk impl_1 '' "CRITICAL WARNING: [Vivado 12-4739] set_false_path:No valid object(s) found for '-to [get_pins x]'. [/p/km_shell_cdc.xdc:15]"
t xdc_no_match    fail 'naming a km_'         gate_xdc_cw proj/kmer.runs/impl_1/runme.log
mk impl_1 '' "CRITICAL WARNING: [Common 17-55] 'set_property' expects at least one object. [/p/km_dq_term.xdc:12]"
t xdc_dq_term     fail 'naming a km_'         gate_xdc_cw proj/kmer.runs/impl_1/runme.log
mk impl_1 '' "CRITICAL WARNING: [Foo 1-2] elsewhere"
t xdc_other       ok   'TOP_CW'               gate_xdc_cw proj/kmer.runs/impl_1/runme.log
t xdc_log_missing fail 'missing'              gate_xdc_cw proj/none.log
echo 'CHECKS_OK' > c.log
t dqterm_absent   fail 'must not be used'     gate_dqterm c.log
echo 'MIG_DQTERM: FAIL 88 of 352 ports' > c.log
t dqterm_fail     fail 'must not be used'     gate_dqterm c.log
echo 'MIG_DQTERM: 4 channels 352 ports OK (x)' > c.log
t dqterm_ok       ok   ''                     gate_dqterm c.log

# ---- the snapshot gates and the bitstream's checkpoint, on planted files
D=$W/snap; mkdir -p "$D/core/rtl" "$D/core/synth/scripts" "$D/core/synth/constraints" "$D/out"
echo 'module km_a; endmodule' > "$D/core/rtl/km_a.sv"; echo rtl/km_a.sv > "$D/core/synth/scripts/ooc_top.f"
cp "$S"/../constraints/km_*.xdc "$D/core/synth/constraints/"
cd "$D/out"
t snap_none       fail 'not the list recorded'    gate_rtl_snapshot
t snap_make       ok   'files=2 from worktree'    snapshot_inputs "$D/core" worktree
t snap_ok         ok   'RTL_SNAPSHOT_OK'          gate_rtl_snapshot
echo '// live edit' >> "$D/core/rtl/km_a.sv"
t snap_live_edit  ok   'RTL_SNAPSHOT_OK'          gate_rtl_snapshot
t snap_read_only  fail ''                         test -w inputs/rtl/km_a.sv
cp -r . ../out2; cd ../out2; chmod u+w inputs/rtl/km_a.sv; echo '// edit' >> inputs/rtl/km_a.sv
t snap_edit       fail 'changed during'           gate_rtl_snapshot
( cd inputs; chmod u+w rtl.sha256; sha256sum rtl/km_a.sv ooc_top.f > rtl.sha256 )
t snap_relisted   fail 'not the list recorded'    gate_rtl_snapshot
cd ../out; touch inputs/rtl/km_new.sv
t snap_extra      fail 'km_new.sv'                gate_rtl_snapshot
P=proj/kmer.runs; mkdir -p $P/$K $P/$B $P/impl_1
pl() { echo "INFO: [Synth 8-6157] synthesizing module 'km_a' [$2/km_a.sv:1]" > "$P/$1/runme.log"; }
pl $K "$PWD/inputs/rtl"; pl $B "$PWD/inputs/rtl"
t paths_ok        ok   'RTL_PATHS_OK'             gate_rtl_paths
pl $B "$D/core/rtl"
t paths_live      fail 'outside the snapshot'     gate_rtl_paths
echo x > $P/$B/runme.log
t paths_none      fail 'names no km_'             gate_rtl_paths
I=$P/impl_1; ck() { echo "INFO: [Common 17-1381] The checkpoint '$PWD/$I/$1' has been generated." >> $I/runme.log; touch "$I/$1"; sleep 0.05; }
t ckpt_no_log     fail 'missing'                  bit_checkpoint
ck bd_wrapper_placed.dcp
t ckpt_placed     fail 'not a routed one'         bit_checkpoint
ck bd_wrapper_routed.dcp
t ckpt_routed     ok   'bd_wrapper_routed.dcp'    bit_checkpoint
ck bd_wrapper_postroute_physopt.dcp
t ckpt_physopt    ok   'postroute_physopt.dcp'    bit_checkpoint
touch $I/bd_wrapper_routed.dcp
t ckpt_newer      fail 'is newer than'            bit_checkpoint
cd "$W"

# ---- whole launchers, in a throw-away repository, with a fake vivado that writes what the Tcl scripts would write
C=$W/repo/cores/kmer
mkdir -p "$C/rtl" "$C/synth" "$C/common/bcu1525_shell/synth" "$W/bin"
cp -r "$S" "$S/../constraints" "$C/synth/"
echo x > "$C/rtl/km_x.sv"
# the netlist gate's parts as stubs: GFAIL names the one that fails, GRTL is the file that gets the RTL directory they are told to use
mkdir -p "$C/tb/netlist" "$C/sw" "$C/evidence"
echo 'kmpy() { python3 "$@"; }' > "$C/sw/env.sh"
for f in rams batch; do printf 'import os, sys\nprint("%s stub")\nsys.exit(os.environ.get("GFAIL") == "%s")\n' $f $f > "$C/tb/netlist/$f.py"; done
cat > "$C/tb/netlist/buf.sh" <<'B'
[ -z "${GRTL:-}" ] || echo "${KM_RTL:-none}" > "$GRTL"
echo "buf stub"; [ "${GFAIL:-}" != buf ]
B
cat > "$C/tb/netlist/top_lockstep.sh" <<'B'
echo "top stub $*"; [ "${GFAIL:-}" != sets ] || [ "$1" = build ]
B
cat > "$C/tb/netlist/vl_batch.sh" <<'B'
mkdir -p "$1/obj"; { echo '#!/bin/bash'; echo 'echo "DONE tb_net_batch x 0 X"'; [ "${GFAIL:-}" != simexit ] || echo 'exit 1'; } > "$1/obj/Vtb_net_batch"; chmod +x "$1/obj/Vtb_net_batch"
B
printf '#!/bin/bash\necho fetched\n' > "$C/common/bcu1525_shell/synth/fetch_board_files.sh"; chmod +x "$C/common/bcu1525_shell/synth/fetch_board_files.sh"
printf 'synth/out_*/\n' > "$W/repo/.gitignore"
( cd "$W/repo" && git init -q && git add -A && git -c user.name=t -c user.email=t@t commit -qm t )
echo "PATH=$W/bin:\$PATH" > "$W/settings"
cat > "$W/bin/vivado" <<'F'
#!/bin/bash
# FAKE = the defect to plant
[ "$1" != -version ] || { echo "fake vivado"; exit 0; }
while [ $# -gt 0 ]; do case "$1" in -log) log=$2; shift 2 ;; -source) SCR=$(dirname "$2"); src=$(basename "$2"); shift 2 ;; -tclargs) shift; break ;; *) shift ;; esac; done
I=proj/kmer.runs/impl_1; RTL=$PWD/inputs/rtl; [ "${FAKE:-}" != outside ] || RTL=$LIVE
ck() { echo "INFO: [Common 17-1381] The checkpoint '$PWD/$I/$1' has been generated." >> $I/runme.log; touch $I/$1; sleep 0.1; }
TERM_OK='MIG_DQTERM: 4 channels 352 ports OK (fake)'
run() { mkdir -p "proj/kmer.runs/$1"; { echo "synthesizing module 'km_x' [$RTL/km_x.sv:1]"; echo 'synth_design completed successfully'; [ -z "${2:-}" ] || echo "CRITICAL WARNING: $2"; } > "proj/kmer.runs/$1/runme.log"; }
case "$src" in
create_project.tcl)
    [ "${FAKE:-}" != live ] || echo "// planted during the build" >> "$LIVE/km_x.sv"
    [ "${FAKE:-}" != livescripts ] || for f in gates.sh launch_build.sh build.tcl; do echo 'echo planted; exit 7' > "$LIVESCR/$f"; done
    [ "${FAKE:-}" != copy ] || { chmod u+w "$SCR/build.tcl"; echo '# planted' >> "$SCR/build.tcl"; }
    [ "${FAKE:-}" != hang ] || exec sleep 300
    [ "${FAKE:-}" != create ] || { echo 'FATAL: planted' > "$log"; exit 0; }
    mkdir -p proj; touch proj/kmer.xpr; echo dqterm > proj/MIG_VARIANT; echo "$KM_SLR" > proj/KM_SLR
    { [ "${FAKE:-}" = order ] || echo 'MIG_DQTERM_ORDER: km_dq_term.xdc last of 8'; echo CREATE_PROJECT_OK; } > "$log" ;;
build.tcl)
    [ "${FAKE:-}" != hang_build ] || exec sleep 300
    echo "$SCR" > ran_from
    if [ "${2:-}" != roll ]; then
        run bd_kmer_0_0_synth_1 "$([ "${FAKE:-}" != rtl ] || echo '[Synth 8-6859] planted')"; run bd_kbuf_0_0_synth_1; run synth_1
        for k in bd_kmer_0_0 bd_kbuf_0_0; do g=proj/kmer.gen/sources_1/bd/bd/ip/$k; mkdir -p $g; echo "netlist $k $PWD" > $g/${k}_sim_netlist.v; echo "dcp $k $PWD" > $g/$k.dcp
            cp $g/$k.dcp proj/kmer.runs/${k}_synth_1/; done
        [ "${FAKE:-}" != snap ] || { chmod u+w inputs/rtl/km_x.sv; echo '// planted' >> inputs/rtl/km_x.sv; }
    fi
    # as build.tcl's shell_gate does
    bash -c 'source "$1/gates.sh"; gates_post_synth "$2"' _ "$SCR" "${2:-}" > /dev/null || { echo 'FATAL: gates_post_synth failed' > "$log"; exit 0; }
    [ "${FAKE:-}" != postsynth ] || { echo 'FATAL: planted' > "$log"; [ "${2:-}" = synth_only ] || mkdir -p $I; [ "${2:-}" = synth_only ] || run impl_1; exit 0; }
    echo POST_SYNTH_OK > "$log"
    if [ "${2:-}" != roll ]; then
        [ "${2:-}" != synth_only ] || { echo SYNTH_OK >> "$log"; exit 0; }
    fi
    # the netlist gate ran beside place and route
    [ "${2:-}" = roll ] || [ "${FAKE:-}" = nogate ] || bash -c 'source "$1/gates.sh"; write_netlist_record . "planted"' _ "$SCR" >> gate.out 2>&1
    run impl_1 "$([ "${FAKE:-}" != xdc ] || echo 'planted [km_shell_cdc.xdc:15]')"
    ck bd_wrapper_routed.dcp; [ "${2:-}" != roll ] || ck bd_wrapper_postroute_physopt.dcp
    echo bits > $I/bd_wrapper.bit
    if [ "${FAKE:-}" = checks ]; then echo 'CHECKS_FAIL planted' > checks.log; echo 'FATAL: 1 post-route check(s) failed' >> "$log"
    else { [ "${FAKE:-}" = noterm ] || echo "$TERM_OK"; echo CHECKS_OK; } > checks.log; echo BUILD_OK >> "$log"; fi ;;
postimpl_checks.tcl) { echo "CHECKED $1"; echo "$TERM_OK"; echo CHECKS_OK; } > "$3" ;;
esac
F
chmod +x "$W/bin/vivado"
export VIVADO_SETTINGS=$W/settings LIVE=$C/rtl LIVESCR=$C/synth/scripts
L=$C/synth/scripts/launch_build.sh; R=$C/synth/scripts/launch_rolls.sh; O=$C/synth
# the exact text of a finished build, and no bitstream.sha256 for any other
has() { test -s "$O/out_$1/kmer.bit" && grep -q 'MIG_VARIANT=dqterm' "$O/out_$1/bitstream.sha256" && grep -q "^=== DONE" "$O/out_$1/build.log"; }
hasnt() { test ! -e "$O/out_$1/bitstream.sha256" && test ! -e "$O/out_$1/kmer.bit" && ! grep -q '^=== DONE' "$O/out_$1/build.log"; }
t run_ok          ok   '=== DONE'                  "$L" ok1
t run_ok_from     ok   'out_ok1/inputs/scripts'    cat "$O/out_ok1/ran_from"
t run_ok_scripts  ok   ''                          grep -q '^# SCRIPTS_SNAPSHOT: [0-9a-f]\{64\} files=14 ' "$O/out_ok1/bitstream.sha256"
t run_ok_files    ok   ''                          has ok1
t run_again       fail 'never overwritten'         "$L" ok1
t run_slr2        ok   'KM_SLR: SLR2'              env KM_SLR=SLR2 "$L" slr2
t run_synth_only  ok   '=== SYNTH DONE'            env SYNTH_ONLY=1 "$L" so1
t run_create_only ok   '=== CREATE DONE'           env CREATE_ONLY=1 "$L" co1
t run_snap_named  ok   ''                          grep -q '^# RTL_SNAPSHOT: [0-9a-f]\{64\} ' "$O/out_ok1/bitstream.sha256"
t run_live_edit   ok   '=== DONE'                  env FAKE=live "$L" live1
t run_live_edited ok   'planted'                   cat "$C/rtl/km_x.sv"
t run_live_built  fail ''                          grep planted "$O/out_live1/inputs/rtl/km_x.sv"
( cd "$W/repo" && git checkout -q -- cores/kmer/rtl )
# N4: the live scripts are overwritten during the build: nothing changes; the copy is changed: refused
t run_livescripts ok   '=== DONE'                  env FAKE=livescripts "$L" ls1
t run_livescr_was ok   'planted'                   cat "$C/synth/scripts/gates.sh"
( cd "$W/repo" && git checkout -q -- cores/kmer/synth )
t run_copy_edit   fail 'SCRIPTS snapshot changed'  env FAKE=copy "$L" ls2
t run_copy_nobit  ok   ''                          hasnt ls2
# N5 and the free memory for a build
load 33.00 1.00
t run_load        fail 'host load 33 + 16'         "$L" ld1
t run_load_noout  fail ''                          test -e "$O/out_ld1"
load 1.00 1.00; mem 170
t run_mem_warn    ok   'WARNING: a 48G build may'  env CREATE_ONLY=1 "$L" mw1
mem 400
# N2: done, failed, running, killed without a word, stopped by a signal
st() { "$L" --status "$@"; }
rcis() { local want=$1 rc=0; shift; "$@" || rc=$?; [ $rc = "$want" ]; }
t st_done         ok   'ok1: DONE'                 rcis 0 st ok1
t st_create       ok   'co1: CREATE DONE'          rcis 0 st co1
t st_failed       ok   'ls2: FAILED: exit 1'       rcis 1 st ls2
t st_failed_why   ok   'FATAL: the SCRIPTS'        rcis 1 st ls2
t st_none         ok   'nope: UNKNOWN'             rcis 5 st nope
t st_two          ok   'ls2: FAILED'               rcis 1 st ok1 ls2
hang() { FAKE=$2 setsid "$L" "$1" > /dev/null 2>&1 & for _ in $(seq 100); do grep -q "^=== $3" "$O/out_$1/build.log" 2>/dev/null && break; sleep 0.1; done; sleep 0.5; HP=$(sed -n 's/^LAUNCHER pid=\([0-9]*\) .*/\1/p' "$O/out_$1/build.log"); }
hang k1 hang_build build
t st_running      ok   'k1: RUNNING: pid'          rcis 3 st k1
echo 'frozen 1' > "$SC/cgroup.events"
t st_paused       ok   'k1: RUNNING (paused)'      rcis 3 st k1
rm "$SC/cgroup.events"
kill -9 -- "-$HP"; sleep 0.3
t st_killed       ok   'k1: KILLED'                rcis 4 st k1
hang k2 hang create_project
echo 'oom_kill 1' > "$SC/memory.events"; kill -TERM -- "-$HP"; sleep 0.5
t st_term         ok   'k2: FAILED: exit 143'      rcis 1 st k2
t st_term_oom     ok   'kills in the scope: 1'     rcis 1 st k2
echo 'oom_kill 0' > "$SC/memory.events"
t run_synth_nobit ok   ''                          hasnt so1
for f in 'create:create_project failed' 'order:no MIG_DQTERM_ORDER' 'rtl:CRITICAL WARNINGs in our RTL' 'snap:changed during the build' 'outside:outside the snapshot' 'xdc:naming a km_' 'checks:build failed' 'noterm:must not be used'; do
    t "run_${f%%:*}" fail "${f#*:}"                env FAKE=${f%%:*} "$L" "f_${f%%:*}"
    t "run_${f%%:*}_nobit" ok ''                   hasnt "f_${f%%:*}"
done
for f in rtl snap outside; do t "run_${f}_noimpl" fail ''  test -e "$O/out_f_$f/proj/kmer.runs/impl_1"; done
sed -i.bak 1s/./0/ "$O/out_f_checks/bitstream_unchecked.sha256"; sed -i 1s/^0/g/ "$O/out_f_checks/bitstream_unchecked.sha256"
t finish_other_bit fail 'not the bitstream recorded' "$L" --finish f_checks
mv "$O/out_f_checks/bitstream_unchecked.sha256.bak" "$O/out_f_checks/bitstream_unchecked.sha256"
echo '# x' >> "$C/synth/scripts/build.tcl"
t finish_dirty    fail 'uncommitted change'        "$L" --finish f_checks
t rolls_dirty     fail 'uncommitted change'        "$R" ok1 Explore
( cd "$W/repo" && git checkout -q -- cores/kmer/synth/scripts )
echo '# x' >> "$C/synth/scripts/ooc.tcl"
t finish_ok       ok   '(finish) ==='              "$L" --finish f_checks
t finish_files    ok   ''                          has f_checks
t finish_routed   ok   'bd_wrapper_routed.dcp'     grep CHECKED "$O/out_f_checks/checks_finish.log"
t finish_again    fail 'never overwritten'         "$L" --finish f_checks
t finish_rtl      fail 'has no OWN_RTL_CW_OK'      bash -c "touch $O/out_f_rtl/bitstream_unchecked.sha256; exec $L --finish f_rtl"
# starts the rolls, waits for their end, prints their status
rolls() { local src=$1 d n=(); "$R" "$@" || return 1; shift; for d in "$@"; do n+=("${src}_r_$d"); done
          for _ in $(seq 200); do "$L" --status "${n[@]}" > /dev/null; [ $? = 3 ] || break; sleep 0.1; done; "$L" --status "${n[@]}"; }
t rolls_ok        ok   'ok1_r_ExtraNetDelay_high: DONE' rolls ok1 Explore ExtraNetDelay_high
t rolls_files     ok   ''                          has ok1_r_Explore
t rolls_files2    ok   ''                          has ok1_r_ExtraNetDelay_high
t rolls_scopes    ok   '2'                         grep -c -- '^run --group fpga --nice 19 --mem 32G -- .*/out_ok1_r_[A-Za-z_]*/inputs/scripts/launch_rolls.sh --one ok1 ' "$W/agentctl.calls"
t rolls_from      ok   'out_ok1_r_Explore/inputs/scripts' cat "$O/out_ok1_r_Explore/ran_from"
t rolls_again     fail 'never overwritten'         "$R" ok1 Explore
t rolls_no_actl   fail 'not started under'         env KM_CGROUP_FILE=/dev/null "$BASH" -c "$(declare -f rolls); R=$R L=$L; rolls ok1 SpreadLogic_low"
G 24 > "$SC/memory.max"
t rolls_scope_24  fail 'memory.max is 24G'         rolls ok1 SpreadLogic_medium
G 32 > "$SC/memory.max"
t rolls_scope_nov fail ''                          test -e "$O/out_ok1_r_SpreadLogic_medium/build_run.log"
t rolls_nostart   ok   'WAITING: not started'      env FAKE_NOSTART=1 "$R" ok1 AltSpreadLogic_low
t rolls_checks    fail 'FAILED: exit 1'            env FAKE=checks "$BASH" -c "$(declare -f rolls); R=$R L=$L; rolls ok1 Default"
t rolls_nobit     ok   ''                          hasnt ok1_r_Default
t roll_finish     ok   '(finish) ==='              "$L" --finish ok1_r_Default
t roll_finish_dcp ok   'bd_wrapper_postroute_physopt.dcp' grep CHECKED "$O/out_ok1_r_Default/checks_finish.log"
t roll_finish_st  ok   'ok1_r_Default: DONE'       rcis 0 st ok1_r_Default
# ---- the netlist gate's record: no bitstream.sha256 without it
NG=$C/synth/scripts/netlist_gate.sh; NR=$C/synth/scripts/netlist_record.sh; IP=proj/kmer.gen/sources_1/bd/bd/ip
t run_nogate      fail 'is not released'           env FAKE=nogate "$L" ng1
t run_nogate_unch ok   ''                          test -s "$O/out_ng1/bitstream_unchecked.sha256"
t run_nogate_bit  ok   ''                          hasnt ng1
t finish_nogate   fail 'is not released'           "$L" --finish ng1
t finish_nogate_v fail ''                          test -e "$O/out_ng1/checks_finish.log"
t rolls_so_nogate fail 'is not released'           rolls so1 Explore
t rolls_so_nobit  ok   ''                          hasnt so1_r_Explore
t gate_part_buf   fail 'NETLIST_GATE FAILED: buf'  env GFAIL=buf bash "$NG" "$O/out_so1" "$W/g_buf"
t gate_part_sets  fail 'NETLIST_GATE FAILED: sets' env GFAIL=sets bash "$NG" "$O/out_so1" "$W/g_sets"
t gate_part_rams  fail 'NETLIST_GATE FAILED: rams' env GFAIL=rams bash "$NG" "$O/out_so1" "$W/g_rams"
t gate_sim_exit   fail 'NETLIST_GATE FAILED: batch' env GFAIL=simexit bash "$NG" "$O/out_so1" "$W/g_exit"
t gate_partial    fail 'NETLIST_GATE PARTIAL'      bash "$NG" "$O/out_so1/$IP/bd_kmer_0_0/bd_kmer_0_0_sim_netlist.v" "$W/g_part"
partial_ok() { ! bash "$NG" "$O/out_so1/$IP/bd_kmer_0_0/bd_kmer_0_0_sim_netlist.v" "$W/g_part2" | grep 'NETLIST_GATE OK'; }
t gate_partial_ok ok   ''                          partial_ok
echo '# x' >> "$C/tb/netlist/rams.py"
t gate_dirty      fail 'uncommitted change'        bash "$NG" "$O/out_so1" "$W/g_dirty"
t gate_dirty_part fail 'NETLIST_GATE PARTIAL'      env ALLOW_DIRTY=1 bash "$NG" "$O/out_so1" "$W/g_dirty2"
t rolls_net_dirty fail 'uncommitted change'        "$R" ok1 ExtraTimingOpt
( cd "$W/repo" && git checkout -q -- cores/kmer/tb )
t gate_no_record  fail ''                          test -e "$O/out_so1/netlist_gate.ok"
t gate_ok         ok   'NETLIST_GATE OK rams sets batch buf' env GRTL="$W/grtl" bash "$NG" "$O/out_so1" "$W/g_ok"
t gate_rtl        ok   'out_so1/inputs/rtl'        cat "$W/grtl"
t gate_record     ok   'NETLIST_GATE OK'           head -n 1 "$O/out_so1/netlist_gate.ok"
t gate_again      fail 'never overwritten'         bash "$NG" "$O/out_so1" "$W/g_again"
t finish_gated    ok   '(finish) ==='              "$L" --finish so1_r_Explore
t rolls_so_files  ok   ''                          has so1_r_Explore
t rolls_from_so   ok   'so1_r_ExtraTimingOpt: DONE' rolls so1 ExtraTimingOpt
t rolls_so_files2 ok   ''                          has so1_r_ExtraTimingOpt
t bit_names_gate  ok   ''                          grep -q "^# NETLIST_GATE: $(sha256sum < "$O/out_so1/netlist_gate.ok" 2>/dev/null | cut -d' ' -f1) " "$O/out_so1_r_ExtraTimingOpt/bitstream.sha256"
t gate_snap_edit  fail 'is not the RTL'            bash -c 'cp -r "$1" "$2" && cd "$2" && { [ ! -e netlist_gate.ok ] || mv netlist_gate.ok x.ok; } && chmod u+w inputs/rtl/km_x.sv && echo z >> inputs/rtl/km_x.sv && bash "$3" "$2" "$4"' _ "$O/out_so1" "$W/so1_edit" "$NG" "$W/g_edit"
# the record against the files of the directory
rec() { cp -r "$O/out_so1" "$W/rec_$1"; cd "$W/rec_$1" || return 9; eval "$2"; local rc=0; check_netlist_record . || rc=$?; cd "$W"; return $rc; }
t rec_ok          ok   ''                          rec ok ''
t rec_none        fail 'no netlist_gate.ok'        rec none 'mv netlist_gate.ok x'
for f in bd_kmer_0_0/bd_kmer_0_0_sim_netlist.v bd_kbuf_0_0/bd_kbuf_0_0_sim_netlist.v bd_kmer_0_0/bd_kmer_0_0.dcp bd_kbuf_0_0/bd_kbuf_0_0.dcp; do
    t "rec_${f##*/}" fail "$f"                     rec "${f##*/}" "echo changed >> $IP/$f"
    t "rec_no_${f##*/}" fail 'does not name'       rec "no_${f##*/}" "chmod u+w netlist_gate.ok; sed -i '\\,/${f##*/}\$,d' netlist_gate.ok"
done
t rec_partial     fail 'first line'                rec partial "chmod u+w netlist_gate.ok; sed -i '1s/OK/PARTIAL/' netlist_gate.ok"
t rec_no_buf      fail 'parts'                     rec no_buf "chmod u+w netlist_gate.ok; sed -i 's/^parts: .*/parts: rams sets batch/' netlist_gate.ok"
t rec_other_rtl   fail 'inputs/rtl.sha256'         rec other_rtl "chmod u+w inputs/rtl.sha256; echo x >> inputs/rtl.sha256"
t rec_other_build fail 'bd_kmer_0_0_sim_netlist.v' rec other_build 'chmod u+w netlist_gate.ok; cat "$O/out_ok1/netlist_gate.ok" > netlist_gate.ok'
# a record from committed evidence (netlist_record.sh)
for b in so2 so3; do env SYNTH_ONLY=1 "$L" $b > /dev/null 2>&1; done
ev() { { echo "# labhost 2099-01-01T00:00:00+00:00 Verilator HEAD $(git -C "$C" rev-parse --short=8 HEAD)"; ( cd "$C" && sha256sum synth/out_so2/$IP/bd_k*_0_0/*_sim_netlist.v | sed "$2" ); echo "NETLIST_GATE ${3:-OK rams sets batch buf} 5 s"; echo 'exit 0'; } > "$C/evidence/$1"; }
ev good.log ''; ev hash.log 's/^......../deadbeef/'; ev partial.log '' 'PARTIAL rams sets batch'; ev failed.log '' 'FAILED: sets'
( cd "$W/repo" && git add -A && git -c user.name=t -c user.email=t@t commit -qm e )
ev loose.log ''
ev dcp.log ''; ( cd "$O/out_so2" && sha256sum $IP/bd_k*_0_0/*.dcp ) >> "$C/evidence/dcp.log"; ( cd "$W/repo" && git add cores/kmer/evidence/dcp.log && git -c user.name=t -c user.email=t@t commit -qm d )
cp -r "$O/out_so2" "$W/so2_same"; cp -r "$O/out_so2" "$W/so2_dcp"; for f in $IP/bd_kbuf_0_0/bd_kbuf_0_0.dcp proj/kmer.runs/bd_kbuf_0_0_synth_1/bd_kbuf_0_0.dcp; do echo x >> "$W/so2_dcp/$f"; done
t evrec_dcp       fail 'is not the checkpoint of the log' bash "$NR" "$C/evidence/dcp.log" "$W/so2_dcp"
t evrec_dcp_ok    ok   'RECORDED'                  bash "$NR" "$C/evidence/dcp.log" "$W/so2_same"
t evrec_dcp_note  ok   ''                          grep -q '^basis: .*all four files' "$W/so2_same/netlist_gate.ok"
t evrec_loose     fail 'not committed'             bash "$NR" "$C/evidence/loose.log" "$O/out_so2"
t evrec_hash      fail 'is not the netlist'        bash "$NR" "$C/evidence/hash.log" "$O/out_so2"
t evrec_partial   fail 'no NETLIST_GATE OK'        bash "$NR" "$C/evidence/partial.log" "$O/out_so2"
t evrec_failed    fail 'no NETLIST_GATE OK'        bash "$NR" "$C/evidence/failed.log" "$O/out_so2"
t evrec_other     fail 'is not the netlist'        bash "$NR" "$C/evidence/good.log" "$O/out_so3"
t evrec_none_yet  fail ''                          test -e "$O/out_so2/netlist_gate.ok"
t evrec_ok        ok   'RECORDED'                  bash "$NR" "$C/evidence/good.log" "$O/out_so2"
t evrec_valid     ok   ''                          bash -c 'source "$1"; check_netlist_record "$2"' _ "$C/synth/scripts/gates.sh" "$O/out_so2"
t evrec_again     fail 'never overwritten'         bash "$NR" "$C/evidence/good.log" "$O/out_so2"
# ---- a VOID build directory
env SYNTH_ONLY=1 "$L" vd1 > /dev/null 2>&1; bash "$NG" "$O/out_vd1" "$W/g_vd1" > /dev/null 2>&1; echo 'wrong hash (planted)' > "$O/out_vd1/VOID"
t void_rolls      fail 'is VOID: wrong hash'       "$R" vd1 Explore
t void_status     ok   'vd1: VOID: wrong hash'     rcis 1 st vd1
t void_gate       fail 'is VOID'                   bash "$NG" "$O/out_vd1" "$W/g_vd2"
echo 'wrong hash (planted)' > "$O/out_ng1/VOID"; cat "$O/out_ok1/netlist_gate.ok" > "$O/out_ng1/netlist_gate.ok"
t void_finish     fail 'is VOID'                   "$L" --finish ng1
mkdir -p "$W/void_src_roll"; echo "ROLL_SRC $O/out_ng1 planted" > "$W/void_src_roll/build.log"; cat "$O/out_ok1/netlist_gate.ok" > "$W/void_src_roll/netlist_gate.ok"
t void_source     fail 'out_ng1 is VOID'           bash -c 'source "$1"; cd "$2"; gate_netlist' _ "$C/synth/scripts/gates.sh" "$W/void_src_roll"
t void_bit        fail 'is VOID'                   bash -c 'source "$1"; cd "$2"; write_bitstream_sha x' _ "$C/synth/scripts/gates.sh" "$O/out_ng1"
t void_nobit      ok   ''                          hasnt ng1
t rolls_from_chk  ok   'f_checks_r_Explore: DONE'  rolls f_checks Explore
t rolls_src_kill  fail 'no RTL_SNAPSHOT_OK'        "$R" k1 Explore
t rolls_src_xdc   fail 'no XDC_CW_OK'              "$R" f_xdc Explore
t run_postsynth   fail 'synth-only build failed'   env FAKE=postsynth SYNTH_ONLY=1 "$L" ps1
t rolls_src_ps    fail 'no POST_SYNTH_OK'          "$R" ps1 Explore
t rolls_bad_src   fail 'no OWN_RTL_CW_OK'          "$R" f_rtl Explore
echo y >> "$C/rtl/km_x.sv"
t run_dirty       fail 'uncommitted'               "$L" d1
t run_dirty_ok    ok   'dirty=1'                   env ALLOW_DIRTY=1 "$L" d2
echo "test_gates: $((n - bad)) of $n ok"
[ "$bad" = 0 ]
