<!-- SPDX-License-Identifier: Apache-2.0 -->
# The multiplier that was right only when nothing moved

The first 256 read pairs came back from the card, and 508 result records were wrong.

The design is ReadRacer, a k-mer classifier for DNA reads on a VU9P, clocked at 250 MHz. It had passed its full simulation
regression, 189 parts out of 189. The routed build met timing (WNS +0.027 ns, WHS +0.010 ns) and passed every build check
we had. On the card, register access worked, loopback worked, and a 16 GB table went into DDR4 and read back correctly
three times. Then the lookup counts of the first real batch were off: 421, 376, 397 and 372 on the four memory
channels, where the model wanted 390, 363, 367 and 402.

The cause was one register, inside a multiplier we had written in a single line.

## The hunt

**Memory was the easy suspect.** This card had a history of read errors on two of its DDR4 channels, and our checker
printed a reminder of it beside the first wrong record. But the same tool located the first wrong lookup of 100 bad fragments, and
they lay on all four channels: 23, 21, 24 and 32. The table had just read back clean, too. A fault in how addresses
are made would fit better.

An address starts as a hash of the k-mer, MurmurHash3's 64-bit finaliser: shift, XOR, multiply by a constant, twice
over. Our unit test had pushed 10,000,016 keys through the RTL of that block. So the RTL was not the place to look. We
synthesised the hash alone, wrote out the functional netlist and ran it beside the RTL with the same keys:

| Input pattern (netlist simulation) | Wrong hashes |
|---|---|
| Stream of random keys, valid in about 3 of 4 cycles | 20,000 of 20,000 |
| New key every cycle, one in 30 valid | 497 of 497 |
| Key held for 20 cycles on either side | 0 of 500 |

The RTL made no error. The last row is the clue: arithmetic that is right for a held input and wrong for a moving one is
mixing clock cycles.

**Our own testbenches misled us twice.** The first streaming test of the bare multiplier called every variant wrong, even
one with a single register. We rewrote it to drive and sample on the falling edge and to look for the right answer at any
latency; the single-register variant was then right every time, and the six-register one never
([both testbenches and logs](../../../evidence/gate2/t12b/dbg_p1/)).
Later, a Verilator run of the whole core showed a memory answer being taken twice. The RTL alone did the same: the
testbench drove its inputs with blocking assignments. Non-blocking ones cured it.

**One piece of evidence was worthless.** To check that the hash explained the card's errors, we simulated the
old core netlist on the card's batch, and 219 of 256 results equalled the card's. It looked like proof until we saw that those 219
were all the same empty record. What does hold: over 16 memory timings, the old netlist went wrong in the card's manner,
with 1,974 to 2,059 lines read (card 2,086, correct 1,545).

## The line that triggers it

```systemverilog
(* use_dsp = "yes" *) logic [63:0] m [6];
always_ff @(posedge clk) begin
    m[0] <= a * 64'hff51afd7ed558ccd;
    for (int i = 1; i < 6; i++) m[i] <= m[i-1];
end
assign y = m[5];
```

It is a common idiom: write the product, add spare registers, and let the tool pull them into the DSP blocks. A 64-bit
product needs several DSP48E2s. Vivado 2024.2 cuts both operands into 17-bit limbs, the top one 13 bits, and builds ten
partial products, added along the DSP cascade. Most steps down the cascade cost a clock, so each product must be
delayed to meet the running sum at the right edge.

To see which products met which sum, we made one limb non-zero for one cycle and recorded when each product came
out. Nine of the ten arrive after 6 clocks. The tenth, the top limb of `a` times the bottom limb of `C`, arrives after 7.

![Nine partial products of key n and one of key n-1 are added; the late one passes one register too many](cascade.svg)

The netlist shows why. That product passes one fabric register, two input registers, M and P: five. Its place in the cascade
needs four. Every output is therefore nine products of its own key plus one of the key before. Hold the key still and
both keys are the same, so the answer is right.

The [reproducer](repro/) has this in one small out-of-context synthesis for a VU9P with default options, followed
by netlist simulation:

| Version | Right on a stream | Right when held |
|---|---|---|
| Inferred, 1, 2, 3, 4, 5 or 7 registers | 2,980 of 2,980 each | 500 of 500 |
| **Inferred, 6 registers** | **0 of 2,980** | 500 of 500 |
| Inferred, 6 registers, the hash's second constant | 0 of 2,980 | 500 of 500 |
| Partial products written out, 6 registers | 2,980 of 2,980 | 500 of 500 |

We had picked six. The synthesis gave no critical warning. The routed netlist of the build that ran on the card has the
same extra register in the second multiply of the hash ([its DSP blocks, read from the netlist](../../../evidence/gate2/t12b/dbg_p1/README.md)).

**What we do not know.** The wrong netlist is shown; why Vivado builds it is not. A slip in its register balancing
fits, but that is our inference. The reproducer fails in the same way in all four versions we
tried, 2020.1, 2024.2, 2025.2 and 2026.1: the same product, one clock late. We tested one part and default options, and claim nothing about others.
Nor have we proved that this was the only fault in that build. We know that the fault is enough to cause errors of
this kind and size, and that the rebuilt core has matched the model on the card.

## Why nothing caught it

RTL simulation runs the source, and the source is right. Timing analysis asks whether data gets from one
register to the next in time, not whether a path has the right number of registers. Our build checks covered
constraints, clocks and critical warnings. None compared the circuit with the source.

## What we do now

We wrote the multiplier out: [eight explicit partial products](../../../rtl/km_mulc64.sv), two registers each,
then an adder tree in fabric. The latency is the same, and it takes eight DSPs instead of ten. That leaves the
tool no cascade to balance.

We also put a [gate](../../../synth/scripts/netlist_gate.sh) between synthesis and the bitstream:

- The synthesised netlist of the core runs in Verilator **in lockstep with the RTL**, all outputs compared every cycle, through five vector
  sets and eight directed cases.
- The netlist alone also processes the 256 pairs that failed on the card, at full rate and at two memory latencies.
- Verilator needs models of the DSP, RAM and other primitives. We wrote our own and compared them with AMD's: 359,940 comparisons, no
  difference.
- No bitstream is released without the gate's record, which holds hashes of the netlists it tested.

The good build passes in about 19 minutes. The bad one fails in 12, with the first difference 349 to 1,497 cycles into
the runs. Placing and routing it had taken about four hours.

## What to do in your own flow

1. **Simulate the synthesised netlist**, at least of every block with inferred wide arithmetic. `write_verilog -mode
   funcsim` and a testbench you already have are enough to start. Ours took minutes.
2. **Stream random data, a new value every cycle.** Also change the data while valid is low. A test that sets an input,
   waits and reads the output passes on this fault.
3. **Test the block with the parameters you ship.** Five and seven registers were right here; six was not.
4. **Repeat it after every synthesis.** A good netlist says nothing about the next one. Another inferred multiply in our core
   came out right, and it goes through the gate each time all the same.
5. **Consider writing wide multiplies out**, with a register count you can read in the source.
6. **When silicon and simulation disagree, simulate what you programmed** before you blame the memory.

We reported the fault to AMD on 2026-12-26 as support case 00963797 ([the report](amd_report.md)); there is no answer yet. Vivado 2026.2 is not tested.

The evidence is in the repository: the [failed session](../../../evidence/gate2/t13/2026-12-22_p1b/), the
[hash netlist test](../../../evidence/gate2/t12b/hash_netlist/) and the [whole-core runs](../../../evidence/gate2/t12b/netlist/).
