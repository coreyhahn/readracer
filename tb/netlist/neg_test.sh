#!/bin/bash
# SPDX-License-Identifier: Apache-2.0
# neg_test.sh: top_lockstep.sh and buf.sh must see a simulation that fails after its PASS line, and must compare with the RTL in KM_RTL.
# Stub simulations, no Verilator, some seconds; needs rtl/ and tb/. usage: make -C tb neg_netlist (mk/agg.mk). Last line "NETLIST_NEG n/n PASS".
set -u
H=$(cd "$(dirname "$0")" && pwd); C=$(cd "$H/../.." && pwd)
mkdir -p "$C/.scratch/agg_neg"; W=$(mktemp -d "$C/.scratch/agg_neg/netlist_XXXXXX") || exit 1
mkdir "$W/bin"
# the stub simulation of <top>, <shadowed module>
sim() { cat <<B
#!/bin/bash
echo "PASS $1 stub"; echo "SHADOW $2: 10 cycles, 5 payload comparisons, \${NEG_DIFF:-0} differences"
B
cat <<'B'
case "${NEG_KIND:-}" in error) echo "%Error: planted after the PASS line"; exit 1 ;; status) exit 1 ;; gone) kill -9 $$ ;; esac
exit 0
B
}
sim tb_km_buf km_buf > "$W/sim_buf"; sim tb_km_top km_top > "$W/sim_top"
cat > "$W/bin/verilator" <<V
#!/bin/bash
echo "\$*" >> "$W/verilator.calls"; mkdir -p obj; cp "$W/sim_buf" obj/Vtb_km_buf; chmod +x obj/Vtb_km_buf
V
chmod +x "$W/bin/verilator"
printf 'module bd_kbuf_0_0 (a);\n  input a;\nendmodule\n' > "$W/net.v"
n=0; ok=0
t() {   # <name> <exit wanted: ok|fail> <text> <command...>
    local name=$1 want=$2 text=$3 out got=ok; shift 3; n=$((n + 1))
    out=$("$@" 2>&1) || got=fail
    if [ $got = "$want" ] && [[ "$out" == *"$text"* ]]; then ok=$((ok + 1)); echo "ok   $name: $(tail -n 1 <<< "$out" | cut -c1-150)"
    else echo "MISS $name: $got, $(tail -n 2 <<< "$out" | tr '\n' '|' | cut -c1-240)"; fi
}
mkdir -p "$W/top/obj"; cp "$W/sim_top" "$W/top/obj/Vtb_km_top"; chmod +x "$W/top/obj/Vtb_km_top"
top() { NEG_KIND=$1 NEG_DIFF=$2 bash "$H/top_lockstep.sh" run "$W/top" "r_$1_$2" +run=x; }
buf() { NEG_KIND=$1 NEG_DIFF=$2 PATH="$W/bin:$PATH" bash "$H/buf.sh" "$W/buf_$1_$2" "$W/net.v" 1 2; }
t top_control ok   'OK r_none_0'   top none 0
t top_diff    fail 'WRONG'         top none 3
t buf_control ok   'BUF NETLIST OK 2/2' buf none 0
t buf_diff    fail 'BUF NETLIST WRONG 0/2' buf none 3
for k in error status gone; do
    t top_$k  fail 'WRONG'         top $k 0
    t buf_$k  fail 'BUF NETLIST WRONG 0/2' buf $k 0
done
# KM_RTL: the RTL of the comparison is that directory's, not the working tree's
cp -r "$C/rtl" "$W/rtl"
export KM_RTL=$W/rtl; t buf_rtl ok 'BUF NETLIST OK' buf rtl 0; unset KM_RTL
t buf_rtl_used ok "$W/rtl/km_buf.sv" tail -n 1 "$W/verilator.calls"
echo "NETLIST_NEG $ok/$n PASS"; [ $ok = $n ]
