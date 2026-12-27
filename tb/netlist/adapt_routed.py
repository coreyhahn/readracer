# SPDX-License-Identifier: Apache-2.0
"""adapt_routed.py <in.v> <out.v> <top> [<input>=<expr of aresetn>...] [<output>:=<~ | constant>...]     (kmer Gate 2 Task 12b)

A cell's functional netlist out of a ROUTED checkpoint, made usable for netlist_gate.sh. opt_design may move the reset inverter across the cell's
boundary and add input pins (`lopt`), so the pins no longer mean what the RTL's do. What drives each changed pin must be read from the checkpoint
(get_pins -leaf on its net) and is given here, e.g. aresetn=~aresetn lopt=aresetn. Outputs likewise: `s_axil_awready:=~` when the inverter now sits outside, `m0_rready:=1'b1` when a
constant is tied off outside and the pin has no net. The top is renamed and wrapped with the RTL's ports. All-zero
block RAM contents (INIT_xx, INITP_xx: the models have none) are removed; any other content is refused.

LIMIT: the mapping is made by hand. This script checks that every `lopt` pin has a driver and that every pin named exists; it does not read the
checkpoint, so it cannot tell a wrong expression from a right one, nor a changed pin that nobody listed. A wrong mapping normally makes the
lockstep fail, but one that hides a real difference is possible (e.g. `:=~` on an output that is inverted by mistake). The logic outside the cell that
took over an inverter or a constant is not simulated. A passing routed netlist is therefore worth as much as the pin list beside it
(evidence/gate2/t12b/routed_explore/pins.txt), and it is no part of the netlist gate, which uses the synthesised netlists as they are."""
import re
import sys

src, dst, top, pins = sys.argv[1], sys.argv[2], sys.argv[3], dict(a.split("=", 1) for a in sys.argv[4:] if ":=" not in a)
outs = dict(a.split(":=", 1) for a in sys.argv[4:] if ":=" in a)
s = open(src).read()
bad = [m[0] for m in re.finditer(r"\.INITP?_[0-9A-F]{2}\(([^)]*)\)", s) if not re.fullmatch(r"\d+'h0+", m[1])]
if bad:
    sys.exit(f"{src}: block RAM contents that are not zero: {bad[0][:80]} ({len(bad)})")
s, n = re.subn(r"[ \t]*\.INITP?_[0-9A-F]{2}\(\d+'h0+\),?[ \t]*\n", "", s)
s = re.sub(r",(\s*\)\s*\n)", r"\1", s) if n else s
i = s.index(f"module {top}\n")
head = s[i:s.index("endmodule", i)]
ports = re.findall(r"^\s*(?:\(\*.*\*\)\s*)?(input|output)\s*(\[[^\]]*\])?\s*(\w+);", head, re.M)
extra = [p for _, _, p in ports if p not in pins and p in ("lopt",)] + [p for p in [*pins, *outs] if p not in {q for _, _, q in ports}]
if extra or len(ports) < 20:
    sys.exit(f"{src}: pins without a driver given, or unknown: {extra}; {len(ports)} ports")
s = s.replace(f"module {top}\n", f"module {top}_routed\n", 1)
w = [f"module {top} (", ",\n".join(f"    {d} wire {r} {p}" for d, r, p in ports if p != "lopt"), ");", *(f"    wire {r} u_{p}; assign {p} = {'~u_' + p if outs[p] == '~' else outs[p]};" for _, r, p in ports if p in outs), f"    {top}_routed u (" +
     ", ".join(f".{p}({'u_' + p if p in outs else pins.get(p, p)})" for _, _, p in ports) + ");", "endmodule", ""]
j = s.find("`ifndef GLBL")
s = s[:j] + "\n".join(w) + s[j:] if j >= 0 else s + "\n".join(w)
open(dst, "w").write(s)
print(f"ADAPTED {top}: {len(ports)} ports, {n} zero INIT lines removed, pins {pins} {outs}")
