#!/bin/bash
# SPDX-License-Identifier: Apache-2.0
# agg_neg.sh <sets|directed|shell|xrand>: does the aggregate target see a run that fails after its PASS line? usage: make -C tb neg_agg (mk/agg.mk)
# The real makefiles run with a `verilator` in PATH that builds nothing: it leaves a stub V<top> in the obj_dir, which prints the PASS line and,
# for the planted item, goes wrong after it. Cases, each in a new directory below .scratch/agg_neg/:
#   control   nothing planted: exit 0, n/n
#   error     PASS line, then %Error, exit 1      status  PASS line, exit 1      nopass  exit 0 without a PASS line
#   gone      the item's binary is killed after the PASS line
#   stale     the `error` case into the directory of a passed control: the earlier run's result must not count
# Each planted case must fail and count exactly one item less. Last line "AGG_NEG <aggregate> n/n PASS".
set -u
CORE=$(cd "$(dirname "$0")/.." && pwd); A=$1
unset MAKEFLAGS MFLAGS MAKELEVEL
mkdir -p "$CORE/.scratch/agg_neg"
W=$(mktemp -d "$CORE/.scratch/agg_neg/${A}_XXXXXX") || exit 1
mkdir "$W/bin"
cat > "$W/bin/verilator" <<'V'
#!/bin/bash
[ "$1" != --version ] || { echo "stub verilator"; exit 0; }
all="$*"; while [ $# -gt 0 ]; do case "$1" in --Mdir) d=$2; shift ;; --top-module) t=$2; shift ;; esac; shift; done
mkdir -p "$d"; echo "$all" > "$d/V${t}__verFiles.dat"
cat > "$d/V$t" <<B
#!/bin/bash
T=$t
B
cat >> "$d/V$t" <<'B'
hit=0; [ -z "${AGG_ITEM:-}" ] || [[ " $* " != *"$AGG_ITEM"* ]] || hit=1
[ $hit = 1 ] && [ "$AGG_KIND" = nopass ] && exit 0
echo "PASS $T stub"
[ $hit = 1 ] || exit 0
case "$AGG_KIND" in error) echo "%Error: planted after the PASS line"; exit 1 ;; status) exit 1 ;; gone) kill -9 $$ ;; esac
B
chmod +x "$d/V$t"
V
chmod +x "$W/bin/verilator"
P=(); case "$A" in
sets)     ITEM=' +set=edge +model=2 '; N=20; L='SETS' ;;
directed) ITEM=' +dir=csr ';           N=18; L='DIRECTED' ;;
shell)    ITEM=' +run=edge ';          N=12; L='SHELL' ;;
xrand)    ITEM=' +run=edge ';          N=16; L='XRAND'; P=(XRAND_SEEDS="1 2") ;;
*) echo "usage: agg_neg.sh sets|directed|shell|xrand"; exit 2 ;;
esac
X=1; [ $A != xrand ] || X=2      # xrand: one item per seed
touch "$W/prep"; sleep 0.1; touch "$W/dir"
n=0; ok=0
t() {   # <case> <evidence dir> <kind> <item> <items expected> <exit wanted: ok|fail>
    local rc=0 got last
    AGG_KIND=$3 AGG_ITEM=$4 PATH="$W/bin:$PATH" make -C "$CORE/tb" --no-print-directory "$A" JOBS=1 EVD_ROOT="$W/$2" PREP_STAMP="$W/prep" DIR_STAMP="$W/dir" \
        TOP_DIR4="$W/o4" TOP_DIR16="$W/o16" SHELL_DIR16="$W/os" XR_DIR="$W/ox" "${P[@]}" > "$W/$1.out" 2>&1 || rc=$?
    got=fail; [ $rc != 0 ] || got=ok
    last=$(grep "^$L [0-9]*/[0-9]* PASS" "$W/$1.out" | tail -n 1)
    n=$((n + 1))
    if [ $got = "$6" ] && [ "$last" = "$L $5/$N PASS" ]; then ok=$((ok + 1)); echo "ok   $A $1: exit $rc, $last"
    else echo "MISS $A $1: exit $rc, '$last'; wanted $6, '$L $5/$N PASS' ($W/$1.out)"; fi
}
t control e0 none   ""      $N        ok
t error   e1 error  "$ITEM" $((N-X))  fail
t status  e2 status "$ITEM" $((N-X))  fail
t nopass  e3 nopass "$ITEM" $((N-X))  fail
t gone    e4 gone   "$ITEM" $((N-X))  fail
t stale   e0 error  "$ITEM" $((N-X))  fail
echo "AGG_NEG $A $ok/$n PASS"; [ $ok = $n ]
