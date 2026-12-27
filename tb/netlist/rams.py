# SPDX-License-Identifier: Apache-2.0
"""rams.py <funcsim netlist .v>...     (kmer Gate 2 Task 12b): every block RAM and URAM of a netlist by write mode, clocks and write enables of its
ports. Fails if a block RAM port that can write has a mode other than READ_FIRST (a read of the same address by the other port in the same cycle is
then undefined, UG573), or if the two ports have different clocks."""
import collections
import re
import sys

bad = 0
for fn in sys.argv[1:]:
    n, cur = collections.Counter(), None
    for ln in open(fn):
        if cur is None:
            m = re.match(r"  (RAMB36E2|RAMB18E2|URAM288) ", ln)
            if m:
                cur = [ln]
        else:
            cur.append(ln)
            if ln.rstrip().endswith("));"):
                t = "".join(cur)
                g = lambda p: re.search(r"\.%s\((\{[^}]*\}|[^(){}\n]*)\)" % p, t).group(1).strip()      # noqa: E731
                zero = lambda p: re.fullmatch(r"[{}, ]*(1'b0[{}, ]*)+", g(p)) is not None               # noqa: E731
                k = cur[0].split()[0]
                if k == "URAM288":
                    n[(k, "A " + ("no write" if zero("RDB_WR_A") and g("CASCADE_ORDER_A") in ('"NONE"', '"FIRST"') else "may write"), "one clock")] += 1
                else:
                    ck = "one clock" if g("CLKARDCLK") == g("CLKBWRCLK") else "TWO CLOCKS"
                    ma, mb = g("WRITE_MODE_A").strip('"'), g("WRITE_MODE_B").strip('"')
                    wa, wb = not zero("WEA"), not zero("WEBWE")
                    n[(k, f"A {ma} {'writes' if wa else 'no write'}", f"B {mb} {'writes' if wb else 'no write'}", ck)] += 1
                    bad += (wa and ma != "READ_FIRST") or (wb and mb != "READ_FIRST") or ck != "one clock"
                cur = None
    print(fn)
    for k, c in sorted(n.items()):
        print(f"  {c:4d} " + ", ".join(k))
print("RAMS " + ("OK" if not bad else f"WRONG: {bad} block RAMs with an undefined collision"))
sys.exit(bad != 0)
