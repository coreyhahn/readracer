# Task 12b: the synthesised netlists against the vectors (2026-12-22)

Tools: `tb/netlist/`, `synth/scripts/netlist_gate.sh`. All netlists are the builds' own `bd_*_0_0_sim_netlist.v` (Vivado 2024.2, after synthesis,
before opt/place/route), read only. build001 = the old `km_hash.sv` (its `inputs/rtl` differs from today's `rtl/` in `km_hash.sv` and `km_mulc64.sv`
only); build002 = 13030e34. Every figure is **sim** on labhost unless it says silicon.

## 1. Another synthesis difference? None found

- build002 `km_top`, netlist in lockstep with the RTL inside the unmodified `tb_km_top` (NL 16, NV 8, NHM 4), all outputs compared every cycle:
  20 of 20 finished runs without a difference, 735,698 cycles (`lockstep_build002.log`: 5 sets, 15 directed cases). The testbench judges the RTL against the model's vectors, so a run without a difference judges the netlist too.
- build002 `km_top` alone on its ports, the whole table of `index_main` behind it: all 10,000 HMP and all 10,000 Zymo pairs of the perfp sets, and 2,048
  fragments of each with random stalls, bubbles and out-of-order answers: every record, LOOKUPS and LINES as the model has them
  (`batches_verilator.log`). The directed sets long_probe and long_trace pass the same way under 90 % and 97 % back-pressure.
- build002 `km_buf`: `tb_km_buf`, 2 seeds, 1,000 aborts, 12.6 M cycles, 0 differences (`buf_build002.log`).
- Block RAM: no RAM in either netlist can reach a same-address case that UG573 leaves undefined (`rams_build002.log`): every writing port is READ_FIRST
  with one common clock (the reader gets the old word), and URAM executes port A before port B. `km_fifo` bypasses the same-slot read in logic.

## 2. Does the hash fault alone explain the card?

`first256_xsim.log`, `old_netlist_spread.log`. The build002 netlist is right on the card's batch at read latency 73 and 170 (xsim with AMD's unisims, and
Verilator). The build001 netlist is wrong, in the card's way:

| | expected | card (silicon) | old netlist, 16 memory timings, latency 150 to 185 |
|---|---|---|---|
| LOOKUPS, sum | 1,522 | 1,566 | 1,494 to 1,553 |
| LINES, sum | 1,545 | 2,086 | 1,974 to 2,059 |
| ENG_CYC | 4,531 (latency 170) | 2,766 | 2,374 to 3,274 |
| PROBE_HWM | - | 64 on all four | 64 on all four |
| CALLs with a hit group / a taxon | - | 37 / 14 | 31 to 50 / 8 to 19 |

- The card's two sums lie 0.8 % and 1.3 % above the largest of the 16 runs: near, not inside.
- "219 of 256 CALLs equal" (latency 73) is **no evidence**: 219 of the card's CALLs are the same empty record. Of the CALLs that say something, 5 to 10
  are equal in a run; shifting the fragment order gives up to 11 (latency 170). Which neighbours mix depends on the DDR timing, so no match per fragment
  can be expected.
- So the fault is sufficient for errors of this kind and size, and no second fault is needed; it is not shown that the card has no second fault. Only the
  first batch of build002 on the card can show that.

## 3. The gate

`netlist_gate.sh <build dir> <new work dir>`: parts rams, sets, batch, buf. `gate_build002.log` OK, `gate_build001.log` FAILED (sets 13 of 13 runs wrong, the
first difference 349 to 1,497 cycles in; batch wrong). Times at 13 threads beside four place-and-route runs: 18.6 min to pass (1,117 s, at ef93144c), 12 min to fail.
It uses Verilator with own primitive models (`prims_vl.v`): `prims.log`, 359,940 comparisons with AMD's unisims, 0 differ, 79 skipped (collisions on a
WRITE_FIRST writer, which no kmer netlist has). On the 256-pair batch the old and the new netlist give the same records, counters and AR stream, cycle by
cycle, as in xsim (`first256_verilator.log`).

## The Verilator-only failure during this task: a testbench artefact

`tb_net_batch` first drove the inputs with blocking assignments after `@(negedge clk)`. Verilator 5.020 then left logic behind an input stale until the next
rising edge: in a run of the **RTL alone**, `m2_rvalid` and `x_rvalid[2]` fell at cycle 2262.5 while `km_probe`'s `m_rvalid` (= `x_rvalid[2] && ab_st != AB_RST`)
fell at 2263.0, so an answer was taken twice and its tag freed twice. That is the "second read of ID" seen. With the inputs written by non-blocking
assignments, RTL, old and new netlist all behave as in xsim. Neither a netlist nor an RTL fault; why Verilator does it was not traced further.

## Not covered

- The lockstep runs of dir_long_trace, dir_long_probe and dir_abort_random had not finished after 65 minutes. ABORT at random cycles is thus not covered on the
  netlist; ABORT is by abort, abort_hold, abort_last, abort_drain and abort_push (the last sweeps -4 to +4 cycles around the tlast push).
- Anything after synthesis: opt_design, placement, phys_opt, routing, and timing.
- The rest of the shell (SmartConnect, MIG, XDMA); `km_buf` and `km_top` netlists together; `km_buf`'s pointers crossing 2^32 (the netlist starts at 0).
- X and initial-state effects: the Verilator models are two-state. The two xsim batches of build002 had no X on the outputs.

## The last three lockstep runs (13:58) and the RTL alone (14:02, sim)

- `abort_random`: OK, 200 ABORTs at random cycles, 0 differences.
- `long_trace`, `long_probe` at NL 16: both end at 8001540 in tb_km_top's `hold` condition (input stalled 363 and 2 cycles, want 3000). The RTL alone
  (58ea56a2, no netlist) ends at the same time with the same numbers (`nl16_long/`), and the lockstep compare, which stops at the first difference,
  did not fire. These two cases are written for NL 4, where the regression runs them. They are no finding against the netlist, and no
  lockstep coverage of that hold either; both sets pass port-only (above).
