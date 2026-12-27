<!-- SPDX-License-Identifier: Apache-2.0 -->
# Report to AMD, support case 00963797

Submitted 2026-12-26. This text went with the case as an attachment, with `repro/`; the case's own description is a shorter version. It added that we have not tested Vivado 2026.2, and that this does not look like
AMD's records 000041037 and 000041039: those give wrong values for a fixed input and are fixed in 2026.1, where this one still fails. No answer yet.

**Title:** Vivado synthesis builds a functionally wrong netlist for a pipelined 64-bit constant multiply (DSP48E2): one partial product is one clock late

**Severity as we see it:** silent wrong results. There is no error or critical warning, and timing is met.

## Summary

For a 64 x 64 -> 64 bit multiply by a constant, followed by five more registers (six in total) under `use_dsp = "yes"`, `synth_design` infers
a chain of ten DSP48E2 partial products in which one, `a[63:51] * C[16:0]`, passes one pipeline register too many. In every clock cycle the
result adds nine products of the current input and one of the previous input. The post-synthesis functional netlist therefore disagrees with
the RTL whenever the input changes from cycle to cycle, and agrees when the input is held.

## Versions and results

Out-of-context synthesis with default options, part `xcvu9p-fsgd2104-2L-e`, Linux; post-synthesis functional simulation with xsim of the same version.
Each instance gets 2,980 checked random inputs, a new one every cycle, and 500 held inputs. The RTL is right in every case.

| Vivado | Critical warnings | First constant, changing input | Second constant, changing input | Both, held input |
|---|---|---|---|---|
| 2020.1 | 0 | 0 of 2,980 right | 0 of 2,980 right | 500 of 500 and 500 of 500 right |
| 2024.2 | 0 | 0 of 2,980 right | 0 of 2,980 right | 500 of 500 and 500 of 500 right |
| 2025.2 | 0 | 2 of 2,980 right | 2 of 2,980 right | 500 of 500 and 500 of 500 right |
| 2026.1 | 0 | 2 of 2,980 right | 2 of 2,980 right | 500 of 500 and 500 of 500 right |

The two right answers in the newer versions are a coincidence one can expect now and then: the late product adds only `a[63:51] * C[16:0]` mod 2^13 to the top bits, so a result is right when two consecutive inputs agree in `a[63:51]` (1 in 8,192). Their simulators draw another random sequence, and both constants get the same inputs.

With 1, 2, 3, 4, 5 and 7 registers the netlist is right in every version tested. The constants tested are `64'hff51afd7ed558ccd` and
`64'hc4ceb9fe1a85ec53`. The same product written out as partial products with an adder tree in fabric is right.

## The RTL

```systemverilog
module mul_inferred #(
    parameter logic [63:0] C    = 64'hff51afd7ed558ccd,
    parameter int          REGS = 6
) (
    input  wire         clk,
    input  wire  [63:0] a,
    output wire  [63:0] y
);
    (* use_dsp = "yes" *) logic [63:0] m [REGS];
    always_ff @(posedge clk) begin
        m[0] <= a * C;
        for (int i = 1; i < REGS; i++) m[i] <= m[i-1];
    end
    assign y = m[REGS-1];
endmodule
```

## Steps to reproduce

1. Unpack the attached `repro/` directory and source the `settings64.sh` of the Vivado version.
2. Run `./run.sh /path/to/new/work_dir`. It runs one synthesis (`synth.tcl`) and simulates the RTL and the netlist with the same testbench (`tb.sv`). It needs Python 3 for the last step.
3. Read the lines `SUMMARY`: 0 of 9 instances wrong under `== rtl`, 2 of 9 wrong under `== net`.

**Expected:** the netlist gives the RTL's result, `y = (a * C) mod 2^64`, six clock edges after `a`.
**Actual:** wrong for a changing input at that latency and at every other latency from 1 to 12.

## What we see in the netlist

- With one 17-bit limb of `a` non-zero for a single cycle, nine of the ten partial products reach the output after 6 clocks and `a[63:51] * C[16:0]` after 7 (`decode.py`).
- That product's DSP block is `g_inf[6].u/p_0_out` in the 2024.2 netlist. Its input comes from a fabric register (FDRE), and the block has two input registers, MREG and PREG: five registers, where its place in the cascade needs four.

We have not looked for the cause inside the tool. A slip in the register balancing of the cascade would fit, but that is our guess.

## How we met it

The multiply is part of a 64-bit hash in a k-mer lookup design on a VU9P at 250 MHz, built with 2024.2. RTL simulation passed, timing was met, and the hashes on the card were
wrong. The routed netlist of that build has the same extra register in one of the hash's two multiplies.

## Workaround

We write the partial products out by hand and simulate the synthesised netlist against the RTL before each bitstream.

## Questions

1. Is this known, and is there an Answer Record?
2. Which versions, families and multiplier shapes are affected?
3. Is there a synthesis setting that avoids it reliably, short of not inferring the multiply?
