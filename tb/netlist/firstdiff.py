# SPDX-License-Identifier: Apache-2.0
"""firstdiff.py <w.vcd> [n]     (kmer Gate 2 Task 12b)

A dump of the RTL and its netlist shadow (both below u_dut): every flip-flop `<path>/<name>_reg[<i>]` of the netlist whose RTL signal survives by
name (a vector or a bit; structs are left out) is compared with it at every time step. Prints the registers in the order of their first difference."""
import re
import sys

net, rtl, scope = {}, {}, []
ids = {}
f = open(sys.argv[1])
for ln in f:
    t = ln.split()
    if not t:
        continue
    if t[0] == "$scope":
        scope.append(t[2])
    elif t[0] == "$upscope":
        scope.pop()
    elif t[0] == "$var":
        w, i, name = int(t[2]), t[3], t[4]
        path = ".".join(scope).replace("\\", "")
        if ".u_net." in path + ".":
            if name == "q" and "_reg" in scope[-1]:
                p = path.split(".u_net.", 1)[1]
                p = p.split("u_top.", 1)[1]
                net[p] = i
        else:
            r = re.match(r"\[(\d+):(\d+)\]", t[5]) if len(t) > 6 else None
            p = path.split("u_top.", 1)[1] + "." + name if "u_top." in path + "." and not path.endswith("u_top") else name
            rtl[p] = (i, w, int(r.group(2)) if r else 0)
    elif t[0] == "$enddefinitions":
        break
pairs, by = [], {}
for p, i in net.items():
    m = re.match(r"(.*)_reg((?:\[\d+\])*)$", p)
    if not m:
        continue
    idx = [int(x) for x in re.findall(r"\d+", m.group(2))]
    r = rtl.get(m.group(1))
    if r is None and len(idx) == 2:
        r, idx = rtl.get(f"{m.group(1)}[{idx[0]}]"), idx[1:]
    if r is None or len(idx) > 1 or (not idx and r[1] != 1):
        continue
    b = idx[0] - r[2] if idx else 0
    if 0 <= b < r[1]:
        k = len(pairs)
        pairs.append((p, i, r[0], b))
        by.setdefault(i, []).append(k)
        by.setdefault(r[0], []).append(k)
print(f"{len(net)} netlist registers, {len(pairs)} matched by name")
val, first, touched, now = {}, {}, set(), 0


def bit(i, b):
    v = val.get(i, "0")
    return v[-1 - b] if b < len(v) else "0"


def check():
    for k in touched:
        p, a, r, b = pairs[k]
        if k not in first and bit(a, 0) != bit(r, b):
            first[k] = now
    touched.clear()


for ln in f:
    c = ln[0]
    if c == "#":
        check()
        now = int(ln[1:])
    elif c in "01xz":
        i = ln[1:].strip()
        if i in by:
            val[i] = c
            touched.update(by[i])
    elif c == "b":
        v, i = ln[1:].split()
        if i in by:
            val[i] = v
            touched.update(by[i])
check()
for k in sorted(first, key=lambda k: (first[k], pairs[k][0]))[:int(sys.argv[2]) if len(sys.argv) > 2 else 60]:
    print(first[k], pairs[k][0])
print(f"{len(first)} registers differ at some time")
