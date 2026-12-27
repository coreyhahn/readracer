#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""dsp_extract.py <netlist.v> <module name pattern>: every DSP48E2 of the module, as one line.

For each block: its input, pipeline and output registers, what each of A and B is (a constant, or bits of a net and the cell that drives
them) and which block feeds PCIN. Reads a functional netlist (write_verilog -mode funcsim); standard library only."""
import re
import sys

text = open(sys.argv[1]).read()
body = next(m[0] for m in re.finditer(r"^module (\S+).*?^endmodule", text, re.M | re.S) if re.search(sys.argv[2], m[1]))
CELL = re.compile(r"^  ([A-Z]\w+) (?:#\((.*?)\) *\n)? *(\\\S+ |\w+)\s*\((\..*?)\);", re.M | re.S)
PIN = re.compile(r"\.(\w+)\(((?:[^()]|\([^()]*\))*)\)", re.S)


def bits(expr):
    """the operand's bits, most significant first; a[5:0] becomes a[5] .. a[0]"""
    out = []
    for t in re.findall(r"\\\S+ ?(?:\[\d+(?::\d+)?\])?|[\w']+(?:\[\d+(?::\d+)?\])?", expr):
        m = re.fullmatch(r"(.*?)\s*\[(\d+):(\d+)\]", t)
        out += [f"{m[1]}[{i}]" for i in range(int(m[2]), int(m[3]) - 1, -1)] if m else [re.sub(r"\s+", "", t)]
    return out


cells = [(m[1], dict(re.findall(r"\.(\w+)\(([^()]*)\)", m[2] or "")), m[3].strip(), dict(PIN.findall(m[4]))) for m in CELL.finditer(body)]
drv, casc = {}, {}
for kind, _, name, pins in cells:
    for p in ("Q", "O", "P"):
        for b in bits(pins.get(p, "")):
            drv[b] = (kind, name, pins)
    for b in bits(pins.get("PCOUT", "")):
        casc[b] = name


def operand(expr):
    b = bits(expr)
    if all(x in ("1'b0", "1'b1") for x in b):
        return f"constant 0x{int(''.join(x[-1] for x in b), 2):x}"
    sig = [x for x in b if x not in ("1'b0", "1'b1")]
    sig = [x for i, x in enumerate(sig) if x not in sig[:i]]
    kinds = sorted({drv[x][0] if x in drv else "port" for x in sig})
    d = sorted({drv[x][2].get("D", "").strip() for x in sig if x in drv and drv[x][0] == "FDRE"})
    return f"{len(sig)} bits {sig[0]} .. {sig[-1]} from {'/'.join(kinds)}" + (f", whose D is {d[0]} .. {d[-1]}" if d else "")


for kind, par, name, pins in cells:
    if kind == "DSP48E2":
        p = [x for x in bits(pins["PCIN"]) if x in casc]
        print(f"{name}: AREG {par['AREG']} BREG {par['BREG']} MREG {par['MREG']} PREG {par['PREG']} | A {operand(pins['A'])} | "
              f"B {operand(pins['B'])} | PCIN {casc[p[0]] if p else '-'}")
