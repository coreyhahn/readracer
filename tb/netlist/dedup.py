# SPDX-License-Identifier: Apache-2.0
"""dedup.py <funcsim netlist .v> <out.v> [N]     (kmer Gate 2 Task 12b)

A funcsim netlist holds one module per instance (16 copies of km_scan, ...), alike but for the names of nets, ports and cells. Every module
is rewritten with its own names numbered in the order of their first appearance (n0, n1, ...; primitives, their pins and parameters untouched, the
connections to a module below follow that module's new port names); modules that then have the same text are the same circuit, and one is kept.
Bottom-up, so that the modules above can be the same too. No logic is altered. The top keeps its names. The trailing glbl is cut.
Modules longer than N lines (default 0: none) that are used more than once get no_inline_module: Verilator then compiles their code once."""
import collections
import re
import sys

KEY = {"module", "endmodule", "input", "output", "inout", "wire", "assign", "reg"}
TOK = re.compile(r"""\(\*.*?\*\)\s*|"[^"]*"|\d*'[sS]?[bBhHdDoO][0-9a-fA-FxXzZ_]+|\d+|\\\S+\s|[A-Za-z_$][\w$]*|[ \t]+|\n|//[^\n]*|`[^\n]*|.""")
# Modules whose vector wires are split into bits: Vivado feeds bits of one vector from logic that reads other bits of it, which Verilator sees as a
# combinational loop and evaluates by change detection ([hybrid] triggers). Splitting is for speed only; results are the same either way.
SPLIT = re.compile(r"_km_home(_\d+)?$")
WORD = re.compile(r"[A-Za-z_$]|\\")


def modules(path):
    cur = None
    for ln in open(path):
        if ln.startswith("`ifndef GLBL"):
            break
        if cur is None:
            if ln.startswith("module "):
                name, cur = ln.split()[1], [ln]
        else:
            cur.append(ln)
            if ln.startswith("endmodule"):
                yield name, "".join(cur)
                cur = None
    assert cur is None


def canon(text, ports_of, rep, top, split):
    """-> (canonical text, {port: canonical port}, children)"""
    ren, out, kids = {}, [], []
    head, start, inst, dot = True, True, None, False       # in the port list; at the start of a statement; module being instantiated; after '.'
    ports = None
    n_tok = 0
    vec = False                                             # in the declaration of a vector wire
    for t in TOK.findall(text):
        c = t[0]
        if c in " \t\n(" and (t.startswith("(*") or t.isspace()):
            if not t.startswith("(*"):
                out.append(t)
            continue
        if t.startswith("//") or c == "`":
            continue
        n_tok += 1
        if n_tok <= 2:                                      # module <name>
            out.append("module" if n_tok == 1 else "@")
            continue
        if WORD.match(c):
            w = t[1:].rstrip() if c == "\\" else t
            if start and w in KEY:
                inst = None
                out.append(w)
                start = False
                continue
            if start and not head:                          # an instance: the module's or the primitive's name
                inst = rep.get(w, w)
                if w in rep:
                    kids.append(inst)
                out.append(inst)
                start = False
                pm = ports_of.get(w)
                continue
            start = False
            if dot:
                dot = False
                out.append(pm[w] if pm is not None else w)
                continue
            if w not in ren:
                ren[w] = (t if top else f"n{len(ren)}") if head or not top else f"n{len(ren)}_"
            out.append(ren[w] + (" " if ren[w][0] == "\\" else ""))
            continue
        if c == ".":
            dot = True
        elif c == "[" and out[-1].isspace() and out[-2] == "wire":
            vec = True
        elif c == ";":
            if head:
                head, ports = False, dict(ren)
            start = True
            if vec and split and not head:
                out.append(" /*verilator split_var*/")
            vec = False
        out.append(t)
    return "".join(out), ports, kids


def main():
    noinl = int(sys.argv[3]) if len(sys.argv) > 3 else 0
    text = dict(modules(sys.argv[1]))
    pat = re.compile(r"^ +(\S+) ", re.M)
    uses = {n: {w for w in pat.findall(t) if w in text} for n, t in text.items()}
    top = (set(text) - set().union(*uses.values()))
    assert len(top) == 1, top
    top = top.pop()
    rep, ports_of, by, body, kids, done = {}, {}, {}, {}, {}, set()
    while len(done) < len(text):
        ready = [n for n in text if n not in done and uses[n] <= done]
        assert ready
        for n in ready:
            t, p, k = canon(text[n], ports_of, rep, n == top, SPLIT.search(n) is not None)
            r = by.setdefault(t, n)
            rep[n] = r
            if r == n:
                ports_of[n], body[n], kids[n] = p, t, k
            else:
                # the same text: the same ports in the same order under the same new names
                assert list(p.values()) == list(ports_of[r].values())
            ports_of.setdefault(n, p)
            done.add(n)
    cnt = collections.Counter(k for n in body for k in kids[n])
    with open(sys.argv[2], "w") as f:
        f.write("`timescale 1 ps / 1 ps\n")
        for n, t in body.items():
            t = t.replace("module @", "module " + n, 1)
            if noinl and cnt[n] > 1 and t.count("\n") > noinl:
                i = t.index(";") + 1
                t = t[:i] + " /*verilator no_inline_module*/" + t[i:]
            f.write(t + "\n")
    print(f"DEDUP {len(text)} modules -> {len(body)}, {sum(t.count(chr(10)) for t in text.values())} lines -> {sum(t.count(chr(10)) for t in body.values())}")


main()
