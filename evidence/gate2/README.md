<!-- SPDX-License-Identifier: Apache-2.0 -->
# kmer Gate 2: evidence index (Task 17, 2026-12-24)

Gate 2 (CHARTER "Gate 2, silicon"; plan `cores/kmer/PLAN_GATE2.md`): `km_top` and the ring adapter `km_buf` in the
XDMA + four-MIG shell on the **PCIe card (`CARD0`)** in labhost, the main table in DDR4. **State: closed
2026-12-24.** What the gate established, and its deviations: `PLAN_GATE2.md`, "What Gate 2 established".

Labels: **silicon** (sessions P3, P4, P5), **silicon, bring-up** (every other card session: correctness counts, **rates are
not for quoting**), **lab** (Kraken 2 on labhost's CPU), **sim** (Verilator 5.020, or xsim where named), **post-route** /
**post-synthesis** (the whole shell, Vivado 2024.2), **post-route OOC** (one block alone), **model**, **derived**. The
only publishable rates are those of `figures/figures.md`.

All paths are relative to this directory unless they start with `sw/`, `synth/`, `tb/` or `docs/` (the core). Commands run on
labhost from the core directory, with `A="$HOME/lab/scripts/agentctl run --group fpga --nice 19"`.

## Figures

| Path | Content | Reproduce |
|---|---|---|
| `figures/figures.md`, `figures.csv` | every published figure of Gate 2, from the CSVs of P4, P5 and the paused CPU baseline | `.venv-labhost/bin/python -I sw/km_report.py --check` → `FIGURES OK` |

## Card sessions (PCIe card (`CARD0`))

| Directory | Command | Bitstream | Programmed (UTC) | Result | Label |
|---|---|---|---|---|---|
| `t13/2026-12-22_p1` | `bringup` | build001_r_ExtraNetDelay_high `c6234ede…0083` | 2026-12-22T17:14:05 | **VOID** (check `host`): VERSION, clock and CALIB 0xF read, then the MIG calibration readout failed on a relative `--bit` path (a tool bug, fixed with a test failing first). No batch run. `mig_calibration_retry.log`: the readout by itself, four MIGs calibrated | silicon, bring-up |
| `t13/2026-12-22_p1b` | `bringup --no-program` | the same programming | the same | **VOID** (checks `call`, `counts`): access, LOOPBACK one and both ways, table load and 3 readbacks passed; the first 256-pair batch was wrong: 508 records differ, `LOOKUPS` 421 / 376 / 397 / 372 against 390 / 363 / 367 / 402, `LINES` 554 / 489 / 543 / 500 against 395 / 371 / 373 / 406. This session found the hash fault (below). Two uncommitted tool files, listed in `session.json` `git_dirty` | silicon, bring-up |
| `t13/2026-12-22_p2` | `bringup` | build002_r_Explore `ebe251d9…0995` | 2026-12-23T00:32:57 | valid, 24 / 24 rows, 0 wrong calls; first 256 pairs bit-exact with TRACE; ten 100,000-pair passes per read set; load average 35–46 | silicon, bring-up |
| `t15/2026-12-22_p2r` | `rates --no-program` | build002_r_Explore | P2's | valid, 15 / 15 rows; host link by chunk size; small index 0.309–0.312 lines per cycle and channel against the 0.3056 target; main index starved of input for 37–62 % of the window; load average 35–49 | silicon, bring-up |
| `t14/2026-12-22_p3` | `vectors` | build002_r_Explore | 2026-12-23T06:10:12 | valid: **5 / 5 sets × 2 runs without reprogramming, 702 cases**, TRACE on and off, every record and counter as the model; 3 directed fragments (16,368 symbols, OVERSIZE, MALFORMED). CHARTER rule (c) | silicon |
| `t15/2026-12-22_p3a` | `abort --no-program` | build002_r_Explore | P3's | valid: ABORT 70 / 70 recovered in 71 draws, the next batch right after each | silicon, bring-up |
| `t14/2026-12-23_p4_main` | `measure` | build002_r_Explore | 2026-12-24T04:14:36 | valid, **13 / 13 rows valid and quiet**, 0 wrong calls; main index: four configurations × 3 passes and the TRACE output pass, equal to the oracle's output | silicon |
| `t14/2026-12-23_p5_small` | `measure` | build002_r_Explore | 2026-12-24T04:45:49 | valid, **4 / 4 rows valid and quiet**, 0 wrong calls; small index: 3 passes and the output pass | silicon |
| `t17/2026-12-24_restore` | `program_fpga.sh` | the image found on the card, another project's image (`sha256 removed`) | 2026-12-24 | `PROGRAM_OK`, rescan OK; that project's own ident check was not run; card released | silicon |
| `t14/2026-12-25_p6_main_1m` | `measure` | build002_r_Explore | 2026-12-25T16:18:29 | **Gate 3's session P6, after this gate was closed**; it lies here because `measure` looks for the vector session beside it. 1 MiB transfers, cut at the input ring's end. Valid, 13 / 13 rows, 0 wrong calls, **11 / 13 quiet**: passes 1 and 3 of single-end `zymo_mock` are not. Figures: `../gate3/figures/`; index: `../gate3/README.md` | silicon |

Full sha256 of the measured bitstream: `ebe251d9380461677189aa2e3069d9252d85af97e4e8415aa11555558f6c0995`, `VERSION`
0x13030e34 (commit 13030e34). Session directories hold `session.json`, `session.log`, `runs.csv` and `rows/` (raw
counters, `agentctl` samples, heartbeats, km_host logs), except where a session stopped earlier.

- **Session names against the plan's.** The plan's P3 (measure, main), P4 (measure, small) and P5 (restore) are here `p4_main`,
  `p5_small` and `t17/`: the vector session took a programming of its own.
- **P4 and P5 lie under `t14/`, not `t16/`:** `km_session.py measure` looks for the passed vector session beside `--evd`. The first
  call, with `--evd` under `t16/`, was refused before any programming (`t16/2026-12-23_cpu_baseline_paused/window.log`).
- **Command form** (under a `cardctl` checkout; every programming needs the owner's go-ahead):
  `cardctl exec pcie --project kmer --no-lock -- <python> sw/km_session.py <command> --bit synth/out_build002_r_Explore/kmer.bit
  --expect-sha256 <sha256> --evd evidence/gate2/<task>/<UTC date>_<name> [--threads 32] [--no-program]`.
  `bringup`, `vectors` and `measure` program the card; bitstreams are not committed, so a rebuild has another sha256 and needs its
  own vector session.
- The card runs were started outside `agentctl`, with the owner's approval: a frozen DMA would be repeated or cut short.

### What the host tool does before t0

The end-to-end clock starts at t0, immediately before the FASTQ is opened (`MEASUREMENT.md`, "End-to-end clock"). Before t0, so
**outside** every end-to-end figure:

1. the card is programmed, CALIB reads 0xF, the table is loaded and read back, and the layout CSRs are written;
2. the model's index is open and the model process for ESCALATE fragments is started;
3. the card is opened and its registers are checked;
4. the output files are opened;
5. the threads are started and idle;
6. the host ring and the DMA buffers are mapped and touched;
7. the external taxon ids (`extid`) are loaded.

The session has loaded the table before that: 46.416 s of preparation (`prepare_s`; `km_load.load_full` reads the table twice) and 7.580 s of load
on the main index (`t14/2026-12-23_p4_main/session.json`). A cold run on the 8 M cut is thus about 54.4 s (**derived**) plus the host tool's start-up.

No byte of the FASTQ is read before t0. The reads lie in `/dev/shm`, as they do for Kraken 2.

## Kraken 2 on labhost's CPU (lab)

| Directory | Result | Use |
|---|---|---|
| `t16/2026-12-23_cpu_baseline` | 15 repetitions, **0 / 15 quiet**: other projects' jobs started during the first settle | **provisional**, never a denominator; no card session was run on it |
| `t16/2026-12-23_cpu_baseline_paused` | 15 repetitions, **15 / 15 quiet** (ruling K-31), agent slices frozen by the owner's leave; `window.log` is the log of the whole window, P4 and P5 included | the comparison of `figures/` |

Reproduce: `sw/cpu_baseline.sh` as in its header, `--threads "1 8 16 32 48" --reps 3 --quiet-host-ok`, a new `--evd`.

**The paused window was not fully idle.** The quiet rule counts load and agent scopes. A `other_project.py` process ran outside
those scopes: `job_o` at 107 % of a thread in `agentctl_status_after_t8_r1.txt` and 110 % in `…_after_t16_r3.txt`,
`job_q` at 106 % in `…_before_t32_r2.txt` and in the samples of P4's output pass (no rate comes from that pass). Two rows
end at a high load: 1 thread rep 3 (`loadavg_after` 13.35) and 8 threads rep 2 (8.82). The cause of the two is not established.
Every row meets the rule as written. See `MEASUREMENT.md`, "Quiet host", dated note.
`…_after_t16_r3.txt` belongs to the slowest of the three 16-thread repetitions (8.558 s; the others 7.010 and 7.351 s). For the ratio of the card to
Kraken 2 that bias can only favour the card: with repetition 3 as fast as repetition 1 the 20.0 × would be 19.1 × (**derived**).
A standing video capture (`ffmpeg`, about 95 % of a thread) is in every sample of the baseline, of P4 and of P5, so on both sides. From ruling K-32 on (runs after
2026-12-24) a process like `other_project.py` makes a row not quiet; these rows keep the value they were recorded with.

## Builds and placement rolls (whole shell, 4.000 ns, Vivado 2024.2)

| Build or roll | RTL | WNS ns | WHS ns | Checks | Bitstream | Evidence |
|---|---|---:|---:|---|---|---|
| `out_t5synth01`, synthesis only | before the fix | +0.267 (post-synthesis) | | gates passed; 301,787 LUT, 256.5 BRAM36, 160 URAM, 728 DSP | none | `t5/synth_t5synth01/` |
| `out_build001`, synthesis only | c6e8be54 | +0.267 (post-synthesis) | | `SYNTH DONE` | none | `t12/build001/` |
| `out_build001_r_Default` | c6e8be54 | +0.004 | +0.004 | `CHECKS_OK` | `f1f216ea…6508`, never programmed | `t12/build001_r_Default/` |
| `out_build001_r_ExtraNetDelay_high` | c6e8be54 | +0.027 | +0.010 | `CHECKS_OK`; 288,628 LUT, 319,517 FF, 256.5 BRAM36, 160 URAM, 728 DSP | `c6234ede…0083`, **wrong hash, do not use** (directory VOID) | `t12/build001_r_ExtraNetDelay_high/` |
| `out_build002`, synthesis only | 13030e34 | | | source of the four rolls | none | `t12b/build002/README.md` |
| **`out_build002_r_Explore`** | 13030e34 | **+0.021** (a MIG clock; engine clock +0.026) | +0.009 | `CHECKS_OK`; 294,778 LUT, 331,841 FF, 256.5 BRAM36, 160 URAM, 600 DSP | **`ebe251d9…0995`, measured** | `t12b/build002/r_Explore/` |
| `out_build002_r_ExtraNetDelay_high` | 13030e34 | +0.019 | +0.007 | `CHECKS_OK` | `a1b67710…`, never programmed | `t12b/build002/r_ExtraNetDelay_high/` |
| `out_build002_r_AltSpreadLogic_high` | 13030e34 | +0.015 | +0.004 | `CHECKS_OK` | never programmed | `t12b/build002/r_AltSpreadLogic_high/` |
| `out_build002_r_Default` | 13030e34 | **-0.415** | | **`CHECKS_FAIL`** | none | `t12b/build002/r_Default/` |

Rows without another mark are **post-route**. `t12b/build002/r_Explore/` has the measured build's
`utilization.rpt` and the first 420 lines of its `timing_summary.rpt`. Both bitstreams
of build001 carry the hash fault although they pass every timing and constraint check.

Reproduce: `SYNTH_ONLY=1 $A --mem 48G -- synth/scripts/launch_build.sh <new name>`, then `synth/scripts/launch_rolls.sh
<name> Default Explore ExtraNetDelay_high AltSpreadLogic_high` (it starts its own scopes) and the netlist gate below on `<name>`; without the
gate's record no roll is released (`launch_build.sh --finish <roll>` after a gate that ended later).

**Blocks alone (post-route OOC, `t6/README.md`), with a real clock source and 0.20 ns extra uncertainty:**

| Run | WNS ns | Result |
|---|---:|---|
| `topg2_ExtraNetDelay_high_01` | +0.013 | met (the gate) |
| `topg2_01` (default), `topg2_Explore_02` | -0.067 | not met, 96 failing endpoints |
| `topg2_Explore_01`, `topg2_AltSpreadLogic_high_01`, `_02` | | stopped, no result |
| `bufg2_01` (`km_buf`) | +0.188 | met |
| `t3/ooc/` (`km_buf`, ideal clock) | +0.165 | met |

Reproduce: `OOC_CLK_SRC=BUFG_GT_X1Y192 OOC_SETUP_UNC=0.20 OOC_PBLOCK=X0Y0:X5Y4 $A -- synth/ooc.sh top 4.000 <new tag>`.

## The hash fault and the netlist gate (`t12b/`)

Vivado 2024.2 built `km_hash`'s inferred 64-bit constant multiply (`m[0] <= k * C` and five registers) into a DSP cascade that
adds partial products of different cycles.

- **Shown (sim):** the synthesised netlist of the old `km_hash` gives 20,000 / 20,000 wrong hashes on a stream and 0 / 500 with held
  inputs; the RTL gives none (`hash_netlist/`). In the core's simulation the old netlist gives errors of the card's kind and size
  (`netlist/old_netlist_spread.log`).
- **Fix:** `rtl/km_mulc64.sv`, written-out partial products, the same latency of 15 cycles (13030e34).
- **Shown (silicon):** the fixed build is right in every session from P2 on.
- **Inferred, not shown:** that this was the only fault in build001. An earlier remark that 219 of 256 CALLs were identical to the
  card's is no evidence (those records are empty) and is withdrawn (`netlist/README.md`).

| Path | Result | Label | Reproduce |
|---|---|---|---|
| `t12b/hash_netlist/` | old netlist wrong, new netlist right | sim (xsim) | `run.sh` there |
| `t12b/netlist/` | build002's netlists of `km_top` and `km_buf` equal the RTL and the vectors; `gate_build002.log` `NETLIST_GATE OK`, `gate_build001.log` `FAILED` as it must | sim | `$A --mem 28G -- synth/scripts/netlist_gate.sh synth/out_<build> <new work dir>` |
| `t12b/routed_explore/` | the routed circuit of build002_r_Explore equals the RTL | sim | its README |
| `t12b/t3/`, `t12b/t9/` | unit logs of `km_hash` and lint of `km_lane` after the fix | sim | `make -C tb hash` |

**Since 2026-12-24 the gate is enforced** (`t17/2026-12-24_fixwave/`, below). It is still started by hand, but a build or roll gets no `kmer.bit` and no
`bitstream.sha256` without the gate's record `netlist_gate.ok`, whose hashes must fit the directory's own netlists and checkpoints
(`synth/scripts/gates.sh`). `km_session.py` asks the same shell function before it programs and refuses without a fitting record; it also refuses a
bitstream that `bitstream.sha256` does not list, and a directory with a `VOID*` file. **All three build001 directories are marked VOID**
(`out_build001`, `_r_Default`, `_r_ExtraNetDelay_high`). The sessions listed above ran before these checks existed.
**Limit:** ABORT at random cycles is not in the gate's vector list (it has `abort_hold` and `abort_drain`). For build002's netlist one separate lockstep run covers it
(200 ABORTs, 0 differences, **sim**, `netlist/README.md`); the gate of another synthesis would not.

### Fix wave of 2026-12-24 (`t17/2026-12-24_fixwave/`)

| Path | Result | Label | Reproduce |
|---|---|---|---|
| `negative_before/`, `negative_after/` | planted faults in the aggregates, the netlist scripts, the launchers' gates and the post-route checks: missed before, caught after; `test_gates` 213 / 213 | tests | `make -C tb neg_agg`; `synth/scripts/test_gates.sh` |
| `regress.log`, `regress/` | sets, directed, shell and random reset again with the corrected aggregates, fresh builds from a clean worktree of ebc728c4: **145 / 145 runs with a success stamp** (`SETS 20/20`, `DIRECTED 18/18`, `SHELL 12/12`, `XRAND 40/40`) | sim | `make -C tb sets directed shell xrand` |
| `gate_build002.log` | the netlist gate with the new scripts on build002's synthesis: `NETLIST_GATE OK rams sets batch buf` | sim | `synth/scripts/netlist_gate.sh`, as above |
| `checks_r_Explore/` | bus skew and `check_timing` on the measured build's routed checkpoint: `CHECKS_OK`, 60 constraints met, worst slack +2.268 ns | post-route | `synth/scripts/postimpl_checks.tcl` |
| `records/`, `records.log`, `void.log` | copies of the gate records of build002 and its three released rolls, and of the VOID marks | | `synth/scripts/netlist_record.sh` |

**The old aggregates could pass on a failing run.** `sets`, `directed`, `shell` and `xrand` counted a run by its `PASS` line, so a run that printed the line and
then ended with an error was counted. They now count a run only if it exits 0. The older logs of Gates 1 and 2 were scanned for a testbench `PASS` line
beside a sign of failure: no uncaught failing run was found (702 logs with such a line among 2,192; the hits are planted faults, a card error that a case
provokes, and `t4/trial/xrand_seed1_before_c6e8be54.log`, recorded as 1 / 8 at the time). A log without its exit status cannot show more than that; the rerun does.

## Simulation

| Path | Result (all **sim**) | Reproduce |
|---|---|---|
| `t2/`, `t2_fix1/` | the RTL wave: `SETS 20/20`, `DIRECTED 17/17`, then 18/18 after fix round 1. `red_build_gate1_rtl.log`: the new cases do not build on Gate 1's RTL | `make -C tb sets directed top16 top16_abort JOBS=16` |
| `t3/`, `t3/fix1/` | `km_buf`: 12 cases, then 14, × 4 seeds with 500 aborts; mutants 63 / 63 + 1 equivalent | `make -C tb lint_buf buf JOBS=16` |
| `t4/` (`full_run.txt`, `regress/`, `xrand/`, `mutants/`, `trial/`) | full regression **189 / 189** on 2d6a65f3 (the RTL of build001); random reset 40 / 40; mutants 51 / 51 + 4 equivalent; t8 unit mutants 11 / 11 | `evidence/gate2/t4/full_run.py`, header, in a clean worktree |
| `t12b/regress/` | full regression on 13030e34: **FAILED, 186 / 189**. A stale count of lint lines (28, now 29), a coverage counter in `tb_km_shell` that missed a read ending exactly at the ring's end, and the sum that depends on it. No data mismatch (`failed/`, `seed3/`) | as above |
| `t12b/regress2/` | after the testbench fix, fresh and whole: **189 / 189** on 58ea56a2, whose RTL is 13030e34's (build002); `hmp_mock` 49.79 M, `zymo_mock` 33.29 M pairs/s (250 MHz assumed, host path excluded) | as above |
| `t11/` | co-simulation through the real host files: `COSIM 4/4`, 10 negatives. Quote `final_fix2/`; the claim in `final/` that the checker names channel 2 is withdrawn (`t11/README.md`) | `$A --mem 40G -- sw/cosim.sh --label <new>` |
| `t11b/` | the live host tools on the simulated shell: `LIVE 9/9`, `10/10` planted faults (`master_final/`, on 33d7c144); `final/`, `fix1/`, `fix2/`, `master01/` are earlier rounds | `$A --mem 24G -- sw/live.sh --label <new>` |
| `single_end/` | NV 8 against NV 16 on single-end reads: no gain, NV 8 kept (ruling G2-6, branch NV-A) | its README |
| `smc_threads/` | SmartConnect read threads: the planned `smc_ch<c>` does not stall the ARs up to 64 outstanding (branch ID-A) | its README |

## Host tools and expected values (no card)

| Path | Result | Label |
|---|---|---|
| `t5/`, `t5/fix1/`, `t5/fix2/`, `t5/must_fail/` | block design created, constraints and build gates; each planted defect stops the flow; `test_gates.log` | Vivado logs, `t5/README.md` |
| `t7/` | card layer, fake card and loader: tests and mutants of three fix rounds | tests |
| `t8/` | expected records and counts of six cuts, 13,000,000 fragments, equal to the oracle's output on 6 / 6 (`check_oracle.log`); `MUTANTS 11/11` | model |
| `t9/` | session driver and checker, nine fix rounds; last run of `sw/tests` 808 passed (`fix9_pytest_sw.log`) | tests |
| `t10/` | `km_host`: tests at -O3, ASan + UBSan and TSan, mutants. `bench.log` is **provisional** (no card, `file:` back end, load 52–56); the quiet rerun is owed | tests; lab, provisional |
| `t13_expect/` | expected values of the 100,000-pair cuts of the bring-up, a prefix check against `t8/` | model |

`kmpy -m pytest sw/tests -q` repeats the tool tests. Do not put `timeout` in front of them: `km_session.py`'s own handler takes
the SIGTERM and one test fails for no reason.

## Not here

- **The resident engine rate** (`MEASUREMENT.md` figure 2) and `OTHER_LINES[c]`: resident mode was not built (Task 18 skipped).
- **The standby pipelining of `km_home`:** branch `kmer-g2-home` (d8fc7041, 3a164680), post-route OOC only, not merged.
- **A quiet rerun of `t10/bench.sh`.**
- **The final whole-branch review.**
