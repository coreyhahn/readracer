#!/bin/bash
# SPDX-License-Identifier: Apache-2.0
# netlist_record.sh <committed log of netlist_gate.sh> <out dir>...
# Writes <out dir>/netlist_gate.ok (format: gates.sh) from the log of a gate that ran elsewhere on the same synthesis: for finished rolls of a gated
# build, and for a synthesis whose gate ran before the gate wrote records (build002, 2026-12-22).
# A directory gets a record only if
#   - the log is committed and unchanged, and its one verdict is NETLIST_GATE OK with all four parts;
#   - its two *_sim_netlist.v have the sha256 the log names;
#   - its inputs/rtl is the rtl/ of the commit the log names (that gate compared with the working tree);
#   - its two OOC checkpoints are the synthesis runs' own files, older than the log, and have the sha256 the log names. A log of before 2026-12-24 names
#     none: the record then says so.
# Otherwise nothing is written: run netlist_gate.sh on the synthesis.
main() {
set -euo pipefail
S=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd); C=$(cd "$S/../.." && pwd); source "$S/gates.sh"
[ $# -ge 2 ] || { echo "usage: netlist_record.sh <committed gate log> <out dir>..." >&2; exit 2; }
local log d k f want have t head n note
log=$(readlink -f "$1"); shift
no() { echo "FATAL: $*: no record written" >&2; exit 1; }
git -C "$C" ls-files --error-unmatch -- "$log" > /dev/null 2>&1 && git -C "$C" diff --quiet HEAD -- "$log" || no "$log is not committed as it is"
[ "$(grep -c '^NETLIST_GATE ' "$log")" = 1 ] && grep -q "^NETLIST_GATE OK $NETLIST_PARTS " "$log" && ! grep -q 'FAILED\|WRONG' "$log" || no "$log has no NETLIST_GATE OK $NETLIST_PARTS"
t=$(sed -n '1s/^# [^ ]* \([^ ]*\) .*/\1/p' "$log"); head=$(sed -n '1s/.* HEAD \([0-9a-f]*\).*/\1/p' "$log")
[ -n "$t" ] && [ -n "$head" ] || no "$log has no header line"
for d in "$@"; do
    d=$(cd "$d" && pwd); refuse_void "$d" || exit 1
    [ ! -e "$d/$NETLIST_RECORD" ] || no "$d/$NETLIST_RECORD exists: never overwritten"
    note="which names the sha256 of all four files"
    for k in bd_kmer_0_0 bd_kbuf_0_0; do
        f=$d/$NETLIST_IP/$k/${k}_sim_netlist.v
        want=$(awk -v f="/${k}_sim_netlist.v" 'length($1) == 64 && substr($2, length($2) - length(f) + 1) == f {print $1}' "$log"); have=$(sha256sum "$f" | cut -d' ' -f1)
        [ -n "$want" ] && [ "$want" = "$have" ] || no "$f ($have) is not the netlist of the log (${want:-none})"
        f=$d/$NETLIST_IP/$k/$k.dcp
        cmp -s "$f" "$d/proj/kmer.runs/${k}_synth_1/$k.dcp" || no "$f is not the checkpoint of ${k}_synth_1"
        want=$(awk -v f="/$k.dcp" 'length($1) == 64 && substr($2, length($2) - length(f) + 1) == f {print $1}' "$log"); have=$(sha256sum "$f" | cut -d' ' -f1)
        if [ -z "$want" ]; then note="which names the sha256 of the two netlists only; the two checkpoints were hashed when this record was written, and are the synthesis runs' own files, older than the gate"
        else [ "$want" = "$have" ] || no "$f ($have) is not the checkpoint of the log ($want)"; fi
        [ "$(stat -c %Y "$f")" -lt "$(date -d "$t" +%s)" ] || no "$f is newer than the gate ($t)"
    done
    ( cd "$d/inputs" && sha256sum --quiet -c rtl.sha256 ) || no "$d/inputs/rtl is not the RTL of the launch"
    n=0
    for f in "$d"/inputs/rtl/*; do
        n=$((n + 1)); git -C "$C" show "$head:./rtl/${f##*/}" 2>/dev/null | cmp -s - "$f" || no "$f is not rtl/${f##*/} of $head, the RTL of the gate"
    done
    [ $n = "$(git -C "$C" ls-tree --name-only "$head" ./rtl/ | wc -l)" ] || no "$d/inputs/rtl and rtl/ of $head have not the same files"
    write_netlist_record "$d" "committed evidence ${log#"$C"/} (sha256 $(sha256sum "$log" | cut -d' ' -f1)), gate of $t at $head, $note"
    check_netlist_record "$d" || no "the record of $d does not fit"
    echo "RECORDED $d/$NETLIST_RECORD"
done
}
main "$@"; exit
