<!-- SPDX-License-Identifier: Apache-2.0 -->
# Two findings of the multiplier hunt (2026-12-22)

The files behind two statements of the article [`docs/articles/multiplier`](../../../../docs/articles/multiplier/README.md). They were copied here on 2026-12-25 from
the working directory of 2026-12-22; the extracts were made from its netlists on 2026-12-25, with no new Vivado run. The netlists are Vivado's output and are not in the repository; their sha256 is in the
extracts.

## 1. The first streaming testbench called every variant wrong (sim, netlists in xsim)

`variants.sv` has the 64-bit constant multiply three times: as the core had it (`orig`, six registers), with the operand registered first (`areg`), and with a single register (`nopipe`).

| Testbench | Log | Stream |
|---|---|---|
| `tb_first.sv`: changes the input just after the rising edge, expects one fixed latency for each | `first_testbench.log` | all three variants wrong 2,999 times of 2,999 |
| `tb_rewritten.sv`: drives and samples at the falling edge, accepts any latency from 1 to 10 | `rewritten_testbench.log` | `nopipe` right 2,979 times of 2,979; the other two never, at no latency |

With held inputs the first testbench found no error in any of them (0 wrong of 3,000). It called the single-register variant wrong on a stream, which the second shows to be right, so it could not tell the good variant from the bad ones. Why it failed the good one was not looked into.

## 2. The routed netlist has the extra register too (read from the netlist)

`dsp_routed.txt`: the ten DSP blocks of the second multiply (`m2_reg*`, `__1`, `__2`) of one hash unit, lane 0's, in the routed design of build001_r_ExtraNetDelay_high, the build that ran on the card in session
`../../t13/2026-12-22_p1b`. `dsp_synthesised.txt` is the same unit after synthesis: line for line the same, so placing and routing changed nothing here. `dsp_extract.py` writes both.

Registers from the input of `k2` to each block's output, along the cascade that forms the upper part of the product (**derived** from the extract; an A or B input fed
by `xs33_return` holds `k2` in its own first register):

| Block | Product (17-bit limbs) | Its own registers | In the output P after | The sum it is added to is there after |
|---|---|---|---:|---:|
| `m2_reg[0]` | `a0*C3` | A, P | 2 clocks | – |
| `m2_reg[1]` | `a1*C2` | A, M, P | 3 | 2 |
| `m2_reg[2]` | `a2*C1` | A, A, M, P | 4 | 3 |
| **`__1`** | `a3*C0` (`k2[63:51]` × `0x1ec53`) | `k2`, a fabric register, B, B, M, P | **6** | **4** |

Each block adds its product to the sum of the block before, one clock later. `__1` should therefore have its product in P after 5 clocks; it takes 6. Counted from `k2`, that is five registers where four
are needed: the fault of the small reproducer, in the same place. The other blocks of the second multiply are consistent. The first multiply's block for `a3*C0` is not
inside this cell, so nothing is said about it.

The [reproducer](../../../../docs/articles/multiplier/repro/README.md) measures the arrival directly.
