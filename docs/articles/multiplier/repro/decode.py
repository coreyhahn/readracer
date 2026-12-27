#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""decode.py <log>: when does each partial product reach the output? From tb.sv's PULSE lines.

a and C are cut into 17-bit limbs (the top one 13 bits): ten products a_i * C_j have weight 17(i + j) below 64. The input is
non-zero in one limb and for one cycle, so an output at latency d is the sum of the products (or of their low 17 bits "lo" and the
rest "hi", which a cascade that shifts by 17 separates) that need d cycles. All subsets are tried."""
import itertools, sys
from collections import defaultdict

C, M, L = [0xFF51AFD7ED558CCD] * 8 + [0xC4CEB9FE1A85EC53], (1 << 64) - 1, (1 << 17) - 1
pulses = defaultdict(dict)
for line in open(sys.argv[1]):
    if line.startswith("PULSE"):
        _, v, limb, a, d, y = line.split()
        pulses[int(v)].setdefault((int(limb), int(a, 16)), {})[int(d)] = int(y, 16)
for v in sorted(pulses):
    name = "written  REGS 6" if v == 7 else "inferred REGS 6, second constant" if v == 8 else f"inferred REGS {v + 1}"
    table = {}
    for (i, a), outs in sorted(pulses[v].items()):
        part = {}
        for j in range(4 - i):
            p, w = (a >> 17 * i) * (C[v] >> 17 * j & L), 17 * (i + j)
            part[f"a{i}*C{j}.lo"] = (p & L) << w & M
            if i + j < 3:                                       # weight 17 * 4 is above bit 63
                part[f"a{i}*C{j}.hi"] = (p & ~L) << w & M
        for d, y in outs.items():
            fits = [s for n in range(1, len(part) + 1) for s in itertools.combinations(part, n) if sum(part[k] for k in s) & M == y]
            table.setdefault((i, d), []).append(fits)
    at = defaultdict(set)
    bad = 0
    for (i, d), runs in table.items():
        common = set(runs[0]).intersection(*map(set, runs[1:]))
        if len(common) != 1:
            bad += 1; print(f"{name}: limb {i} latency {d}: {len(common)} explanations"); continue
        for k in common.pop():
            at[k].add(d)
    prods = defaultdict(dict)
    for k, ds in at.items():
        prods[k[:-3]][k[-2:]] = sorted(ds)
    print(name, "| latency of each product:", "  ".join(
        f"{p} {'/'.join(map(str, q.get('lo', ['-'])))}" if q.get("lo") == q.get("hi", q.get("lo")) else f"{p} lo {q.get('lo')} hi {q.get('hi')}"
        for p, q in sorted(prods.items())), "" if not bad else f"| {bad} not decoded")
