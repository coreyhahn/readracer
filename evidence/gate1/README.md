<!-- SPDX-License-Identifier: Apache-2.0 -->
# kmer Gate 1: evidence index and close (Task 14, 2026-12-17)

Gate 1 (CHARTER.md:143-145, :182-184; plan `cores/kmer/PLAN_GATE1.md`, Tasks 1-14): the minimizer, hash and LCA-vote
pipeline in SystemVerilog, bit-exact in Verilator on all 702 committed vector cases, `-Wall` clean, and
out-of-context (OOC) synthesised for `xcvu9p-fsgd2104-2L-e` with Fmax and LUT / FF / BRAM / URAM / DSP from fresh
reports. No card, no `cardctl`, no DMA was used in Gate 1.

**No figure on this page is silicon.** Labels: every Verilator figure is **sim** (Verilator 5.020 on labhost); every
Vivado figure is **post-route OOC** or **post-synth OOC** (Vivado 2024.2 on labhost, `xcvu9p-fsgd2104-2L-e`, clock `clk`,
zero port delays, ideal clock network, one SLR; carry I1) with its report's timestamp; ratios and per-second rates computed from them are **derived**;
estimates not run are **prediction**. Every throughput figure is at an assumed 250 MHz engine clock, host path
excluded.

**Close HEAD for the simulation logs: `ef486aa9`, dirty=0.** The final regression (Task 14a, second pass) regenerated
every log a make target writes in `t1/`–`t13/` from `make -C tb clean`, in a worktree pinned at `ef486aa9`; each first
line reads `HEAD ef486aa9 dirty=0` (the Makefile counts uncommitted paths of the core outside `evidence/`); evidence
commit `93311b4a`; 71 logs, all PASS, every PASS line identical to `t12/fix4/`. Its RTL is that of `c2854a3b` (timing fix 4; `git diff c2854a3b ef486aa9 -- rtl tb ref` is
empty), which also carries Task 14b's comment-only rewording in `rtl/km_parent_ram.sv`. **The final HEAD differs from
`ef486aa9` only by a comment:** Task 14b round 2 (`95caf1c8`) added a header comment on `m1` / `c1` to
`rtl/km_home.sv` (no logic; `verilator --lint-only -Wall` clean). The fix-4 regression of the
same RTL at `5230af98` is kept in `t12/fix4/`; the first clean regression (Task 14a at `b3bcc9b5`, commit `ca899560`,
RTL of timing fix 3) is superseded and stays in git history.

**km_top timing: closed at 4.000 ns, post-route OOC.** After timing fix 4 km_top NL 16 / NV 8 / NHM 4 meets 4.000 ns in
all six runs: the default flow `t12/out_ooc_top_07` WNS **+0.037 ns** (Fmax 252.3 MHz, report 2026-12-17 13:20:21),
the best placement roll `t12/out_ooc_top07_ExtraNetDelay_high_01` **+0.089 ns** (255.7 MHz); internal WHS +0.010 to
+0.011, WPWS 1.300. The margin is thin ("Margin", below).

## How the logs were made

- Shared make system: `tb/Makefile` + `tb/mk/<tb>.mk` (one per testbench, ruling G1-13 / ledger P-1). Each log's first
  line is `# <host> <date> <verilator --version> HEAD <sha8> dirty=<n>`.
- Host: labhost only, every job of more than a minute under `$HOME/lab/scripts/agentctl run --group fpga
  --nice 19`.
- Vectors: the five committed sets (`tb/vectors/<set>/MANIFEST.sha256`; 702 cases) flattened by `ref/tbprep.py`
  (`make -C tb prep`) and cut into stage files by `ref/dump_stages.py` (`make -C tb stages`), all into the
  git-ignored `tb/gen/`. The model files `ref/kmer/*.py` were never edited (ruling G1-12); `model_identity` is
  `0fe48014b544be9d94cbeb983069966dfa16498019b8eff29610ffa94037c589`.
- Memory models of `tb_km_top` (`tb/tb_km_top.sv:8`): **M0** in order, latency 20; **M1** in order, latency 50-400;
  **M2** M1 + ID reordering; **M3** M2 + AR and R gaps 12.5 %. Each set run: 2 seeds (output back-pressure 0 / 30 %)
  × 4 batchings (one batch TRACE 1, one batch TRACE 0, 3 shuffled sub-batches TRACE 0, 3 shuffled sub-batches TRACE 1).
- What a PASS means (ruling K-18, arch §10.4): every CALL / TRACE / END record exact in all bits and in fragment
  order, the per-fragment lookup multiset `(channel, home cell, cells_probed)`, `LOOKUPS[c]` / `LINES[c]` equal to
  the multiset sums, every counter and STATUS.

## Index of every log, by task directory

Status column: **close** = regenerated at `ef486aa9` dirty=0 by the final regression (`93311b4a`); **kept** = a record of an earlier step, at
the HEAD named in its own first line (or its directory's `git_head.txt`), not a make target.

| dir | files | what | status |
|---|---|---|---|
| `t1/` | `lint_km_{pkg,fifo,skid}.log`, `prep.log`, `pytest_tbprep.log`, `sim_tb_km_fifo.log` | foundation: km_pkg, km_fifo / km_skid, tbprep | close |
| `t2/` | `dump.log` (= make's `tb/gen/stages.log`), `pytest_dump_stages.log`, `pytest_full.log`, `stages.sha256` | stage vectors; the full Python suite | close (`stages.sha256` is Task 2's reference list) |
| `t3/` | `lint_km_{hash,home,home_w16}.log`, `gen_home_tests.log`, `sim_tb_km_{hash,home}.log` | km_hash, km_home | close |
| `t4/` | `lint_km_probe.log`, `sim_tb_km_{bfm,probe}.log` | km_probe, the read BFM | close |
| `t4/` | `mutants.log` | 9 km_probe mutants (m1-m9), all killed | kept: product of a scratch script (`.scratch/t4/mut`, not committed), fa4425c6 content, 2026-12-16 |
| `t5/` | `lint_km_{parent_ram,vote}.log`, `gen_vote.log`, `sim_tb_km_vote.log` (P 4), `sim_tb_km_vote_p5.log` (P 5) | km_vote, km_parent_ram | close |
| `t5/` | `gen_vote_manifest.sha256` | hashes of the generated vote phases | kept (content unchanged) |
| `t5/` | `red_stub.log` | TDD RED of Task 5 | kept |
| `t5/fix3/` | `t5/`, `t10/` lint and vote logs, `ooc_vote_02/` (reports, `uram_cascade.txt`, `timing_from_uram.rpt`, `timing_to_uram_addr.rpt`) | timing fix 3 (ruling T12-fix3) at `155661c3`: vote OOC, cascade check | kept |
| `t5/ooc_synth_check/` | `README.txt`, `timing_km_vote.rpt`, `util_km_{vote,parent_ram}.rpt` | Task 5's own post-synth OOC sanity check (not Task 12's run) | kept |
| `t6/` | `lint_km_{unpack,dispatch,lbuf}.log`, `gen_unpack.log`, `sim_tb_km_unpack.log` | km_unpack, km_dispatch, km_lbuf | close |
| `t6/` | `mutants.log` | 26 mutants, all killed, at `aa8d58ce` (timing fix 2) | kept: scratch script `.scratch/t6/mut.sh`, not committed |
| `t7/` | `lint_km_{scan,events}.log`, `gen_scan_tests.log`, `sim_tb_km_scan.log` | km_scan, km_events | close |
| `t7/` | `mutants.log` | `MUTANTS 14 / 14 killed`, HEAD `8fb13a13` dirty=0 | kept: scratch script, not a make target |
| `t7/ooc_scratch/` | `out_ooc_t7scan_01/`, `out_ooc_t7events_02/` | Task 7's own OOC check, before the final RTL | kept |
| `t8/` | `lint_km_{tokq,replay}.log`, `sim_tb_km_replay_seed{1..4}.log` | km_tokq, km_replay | close |
| `t8/` | `mutants.log` | 11 mutants, all killed, HEAD `0a8a53ff` dirty=21 | kept: scratch script `.scratch/t8/mutants.sh`; **before fix 4**, which touched km_replay (`et_q`); not re-run |
| `t9/` | `lint_km_{lane,net,net_n4h1}.log`, `sim_tb_km_lane_h1_nv4.log`, `sim_tb_km_lane_h4_nv8.log` | km_lane, km_net | close |
| `t9/` | `mutants.log`, `mutants.py` | `MUTANTS 14 / 15 killed` + `lane_slot1_alone` equivalent, HEAD `ef486aa9` dirty=0 | close (re-run by the final regression; `mutants.py` is committed but is not a make target) |
| `t10/` | `lint_km_{rec,csr,top,top_nl4,top_nv4}.log`, `gen_directed.log`, `stages_check.log`, `pytest_tbprep.log`, `sets.log` + 20 `sim_top_<set>_m<0-3>.log`, `directed.log` + 12 `sim_top_dir_<case>.log`, `sim_top_nl16.log` (NV 8, as built), `sim_top_nl16_nv4.log`, `sim_top16_dir_abort.log` | km_rec, km_csr, km_top, the full-chain regression | close |
| `t10/` | `red_build.log` (TDD RED, `afa783ac`), `fix1_worktree.log` (working-tree state of Task 10's fix round) | | kept |
| `t10/fix_lbuf/` | sets + directed + NL 16 logs at `e583e504` (RTL `0526ffeb`, timing fix 1), `sim_top_nl16_control_rtl_60de02fe.log` | regression of timing fix 1 | kept |
| `t10/fix2/` | sets + directed + NL 16 (NV 4 and 8) + lint logs at `aa8d58ce` (timing fix 2), `sim_tb_km_vote_p3_control.log` | regression of timing fix 2 | kept |
| `t11/mutants/` | `make_mut.py`, `run_mut.sh`, `summary.txt`, `results/<name>.txt` (22 files) | full-chain mutant campaign | close (`run_mut.sh` unchanged) |
| `t12/` | `out_ooc_{lane_01,lane_02,home_01,vote_01,net_01,rec_01,probe_01,probe_3p332_01}/` (reports, `vivado.log`, `summary.txt`, `status.txt`, `git_head.txt`, `sources.sha256` / `files.f`; never `.dcp`) | block OOC runs | kept (Task 12's) |
| `t12/` | `out_ooc_top_01` … `out_ooc_top_07`, `out_ooc_top05_*` (7), `out_ooc_top06_*` (6), `out_ooc_top07_*` (5) | every km_top run and placement roll (history table below) | kept (Task 12's; report copies, no `.dcp`) |
| `t12/fix4/` | `t1`–`t10`, `t13` logs (lint 24, home, replay × 4, lane × 2, sets, directed, top16, topnv4, top16_abort, perf NV 8) and `mutants/` at `5230af98` dirty=0 | the regression of timing fix 4 (ruling T12-fix4) | kept |
| `t12/` | `elab_km_top.log`, `elab_km_top_nv8.log`, `elab_km_top_fix3.log` | `synth_design -rtl` of km_top (first RTL, NV 8, fix 3): `ELAB_OK` | kept |
| `t12/smoke/`, `t12/failed_path_tests/` | script smoke runs (Task 12a) and the deliberately failing runs (no reg-to-reg paths, a missing report) | proof that `ooc.sh` fails when it should | kept |
| `t13/` | `perf_gen.log`, `perf_counts.json`, `perf_sets.sha256`, `prep.log`, `sim_perf_nv{4,8}_{hmp,zymo}.log` (P 4) | throughput simulation | close |
| `t13/p4/` | `sim_perf_nv{4,8}_{hmp,zymo}.log` at `464be4f1` | the first P 4 run (RTL of timing fix 2) | kept |
| `t13/default_path/` | 11 `sim_top_dir_<case>.log` | Task 13's check that its testbench edits leave the default build passing | kept |
| `t13/` | `sim_perf_nv4_hmp_latency_check.log` (hand-written header), `README.md` | latency monitor check; Task 13's write-up | kept |

The P 3 perf logs (before timing fix 2) are in git history at `ead2fb48` / `e159ae26` (`git show
ead2fb48:cores/kmer/evidence/gate1/t13/sim_perf_nv4_hmp.log`); the top-level `t13/sim_perf_*.log` hold the close
(fix 4, P 4) runs. Removed by Task 14a because no target writes them any more: `t10/sim_top_nl16_nv8.log`,
`t10/lint_km_top_nv8.log` (NV 8 is now `top16` / `lint_km_top`), `t5/sim_tb_km_vote_p4.log` (`vote` is P 4); copies at
`aa8d58ce` stay in `t10/fix2/`.

## Lint per module (`make -C tb lint`, 24 targets, **close**)

Every log ends `LINT CLEAN (-Wall)` (`verilator --lint-only -Wall --timing`; a `%Warning` fails the target).

| module | parameters | log |
|---|---|---|
| km_pkg | | `t1/lint_km_pkg.log` |
| km_fifo, km_skid | | `t1/lint_km_fifo.log`, `t1/lint_km_skid.log` |
| km_hash | | `t3/lint_km_hash.log` |
| km_home | default; XW 16 / CW 8 (exhaustive-test variant) | `t3/lint_km_home.log`, `t3/lint_km_home_w16.log` |
| km_probe | | `t4/lint_km_probe.log` |
| km_parent_ram, km_vote | P 4 | `t5/lint_km_parent_ram.log`, `t5/lint_km_vote.log` |
| km_unpack, km_dispatch, km_lbuf | | `t6/lint_km_unpack.log`, `t6/lint_km_dispatch.log`, `t6/lint_km_lbuf.log` |
| km_scan, km_events | | `t7/lint_km_scan.log`, `t7/lint_km_events.log` |
| km_tokq, km_replay | | `t8/lint_km_tokq.log`, `t8/lint_km_replay.log` |
| km_lane | | `t9/lint_km_lane.log` |
| km_net | NL 16 / NHM 4; NL 4 / NHM 1 | `t9/lint_km_net.log`, `t9/lint_km_net_n4h1.log` |
| km_rec, km_csr | | `t10/lint_km_rec.log`, `t10/lint_km_csr.log` |
| km_top | km_pkg defaults NL 16 / NV 8 / NHM 4 (as built); NL 4 / NV 2 / NHM 1; NL 16 / NV 4 / NHM 4 | `t10/lint_km_top.log`, `t10/lint_km_top_nl4.log`, `t10/lint_km_top_nv4.log` |

## Unit testbenches (**sim**, **close**)

| target | result line (abridged) | log |
|---|---|---|
| `prep_evidence` | `PREP OK 5 sets 702 cases` | `t1/prep.log` |
| `stages` | `STAGES OK 5 sets 702 cases`; `STAGES SHA256 40/40 UNCHANGED` against `t2/stages.sha256` | `t2/dump.log`, `t10/stages_check.log` |
| pytest | `test_tbprep` 18 passed; `test_dump_stages` 33 passed; full `ref/tests -q` 381 passed, 10 deselected (`main_index`) | `t1/pytest_tbprep.log`, `t10/pytest_tbprep.log`, `t2/pytest_dump_stages.log`, `t2/pytest_full.log` |
| `fifo` | `PASS tb_km_fifo 3 depths + km_skid, 100000 cycles each, 117115 words` | `t1/sim_tb_km_fifo.log` |
| `hash` | `PASS tb_km_hash 10000016 keys (16 known answers + 10000000 random), latency 15 cycles, full rate` | `t3/sim_tb_km_hash.log`, `t3/gen_home_tests.log` |
| `home` | `PASS tb_km_home 26730754 cases, correction fired 9049191 (part 2: 1405), stage rows 16482, latency 15 cycles` | `t3/sim_tb_km_home.log` |
| `bfm` | `PASS tb_km_bfm loader 463 lines round trip x3 models, unloaded read flagged, reorder + interleave + R gaps seen, SLVERR injected` | `t4/sim_tb_km_bfm.log` |
| `probe` | `PASS tb_km_probe 137145 lookups, 4 models x 2 seeds, overrun directed` | `t4/sim_tb_km_probe.log` |
| `vote` (P 4, as built) | `PASS tb_km_vote 1001456 tallies, mean 48.004 cycles (… random 900000 mean 48.024 max 242; real 300 mean 23.993 max 86)` | `t5/sim_tb_km_vote.log`, `t5/gen_vote.log` |
| `vote_p5` | `PASS tb_km_vote 1001456 tallies, mean 53.658 cycles (… real 300 mean 27.773 max 95)` (km_parent_ram's NPB > 1 path) | `t5/sim_tb_km_vote_p5.log` |
| `unpack` | `PASS tb_km_unpack 702 cases + 1404 directed (x4 alignments; 4244 fragments, 30 batches, 31178 beats, …, 2 GOs during a drain, 153604 cycles)` | `t6/sim_tb_km_unpack.log`, `t6/gen_unpack.log` |
| `scan` | `PASS tb_km_scan 702 cases + 100000 random (2588009 events, 1048257 items; 3.903 symbols/cycle canonical; latency 5 / 7 cycles)` | `t7/sim_tb_km_scan.log`, `t7/gen_scan_tests.log` |
| `replay` (seeds 1-4) | `PASS tb_km_replay 702 cases + 11 directed, 784 fragments, 21455 tokens, 17668 lookups (max 32 out), 9396 trace records`; 150437 / 150342 / 150349 / 149871 cycles | `t8/sim_tb_km_replay_seed{1..4}.log` |
| `lane` | `PASS tb_km_lane 702 cases x 2 latency models` at NHM 1 / 4 lanes per vote engine and NHM 4 / 2 lanes per vote engine (16482 lookups, 32021 events, 9314 trace records per model) | `t9/sim_tb_km_lane_h1_nv4.log`, `t9/sim_tb_km_lane_h4_nv8.log` |

## Full chain: sets × memory models (`make -C tb sets`, **sim**, **close**)

`SETS 20/20 PASS` (`t10/sets.log`). km_top at NL 4 / NV 2 / NHM 1 (the iteration build); per set and model 2 seeds × 4
batchings; engine cycles = `ENG_CYC` summed over the run's batches.

| set (cases) | fragments / record words / lookups per model | M0 cycles | M1 | M2 | M3 | logs |
|---|---|---:|---:|---:|---:|---|
| `synth` (240) | 1,920 / 16,464 / 75,560 | 79,100 | 346,424 | 295,440 | 293,608 | `t10/sim_top_synth_m{0..3}.log` |
| `edge` (70; two databases) | 560 / 3,288 / 9,008 | 14,317 | 46,404 | 45,143 | 46,996 | `t10/sim_top_edge_m{0..3}.log` |
| `layout` (30) | 240 / 848 / 6,712 | 9,450 | 47,065 | 38,690 | 39,768 | `t10/sim_top_layout_m{0..3}.log` |
| `paired` (62) | 496 / 5,224 / 22,504 | 25,379 | 106,937 | 92,166 | 94,074 | `t10/sim_top_paired_m{0..3}.log` |
| `real` (300; main index) | 2,400 / 22,664 / 18,072 | 46,933 | 229,854 | 194,119 | 196,608 | `t10/sim_top_real_m{0..3}.log` |

(Cycle figures from the fix-4 regression `t12/fix4/t10/` at `5230af98`, the close RTL; the close logs regenerate them.
Against timing fix 3 they move by −1.96 % (edge M1) to +1.48 % (layout M1): fix 4's lane output skids add a cycle
between a lane's FIFOs and km_rec. Fragment, record and lookup counts are unchanged.)

At NL 16 (km_net's 16-lane return arbiter), all 702 cases, 2 seeds × 4 batchings (96 batches, 5,616 fragments,
48,488 record words, 131,856 lookups):

| target | build | model | engine cycles | log |
|---|---|---|---:|---|
| `top16` | NL 16 / **NV 8** / NHM 4 (km_pkg defaults, as built) | M3 | 270,932 (fix 3: 273,721) | `t10/sim_top_nl16.log` |
| `topnv4` | NL 16 / NV 4 / NHM 4 | M2 | 278,926 (fix 3: 273,116) | `t10/sim_top_nl16_nv4.log` |

Cycle counts are not throughput figures (the memory models are latency / ordering stress models, not rate models);
throughput is the perf table below.

## Directed (`make -C tb directed`, **sim**, **close**)

`DIRECTED 12/12 PASS` (`t10/directed.log`), NL 4; the generated cases run TRACE 1 under M3 with 30 % back-pressure and
TRACE 0 under M1. Expected records of the generated cases come from `ref/gen_directed.py` (the model; the §10.2 table
for MALFORMED / OVERSIZE).

| case | what it shows | log |
|---|---|---|
| `malformed_mix` | 31 fragments: between good fragments, reserved header bits (n 40; n 0 with 0xFF), reserved symbols (9 mid-fragment, 15 last), two `5`s, one `5` then a symbol 8 (MALFORMED, no PAIRED), reserved bits with n = 16,369 (MALFORMED, not OVERSIZE) | `t10/sim_top_dir_malformed_mix.log` |
| `oversize` | 18 fragments: n = 16,369 alone and with one `5` (OVERSIZE alone, no PAIRED), n = 16,376 between good fragments, and a good n = 16,368 (`FRAG_MAX_SYM`) fragment buffered and classified (ruling G1-2) | `t10/sim_top_dir_oversize.log` |
| `probe_overrun` | 30 fragments on the layout db with `S_c` lowered by OV: PROBE_OVERRUN records exact | `t10/sim_top_dir_probe_overrun.log` |
| `taxon_err` | 240 fragments, a tally key ≥ `NODE_COUNT`: STATUS `TAXON_ERR`, escalated, no hang | `t10/sim_top_dir_taxon_err.log` |
| `depth_err` | 240 fragments, a parent chain deeper than 31: STATUS `DEPTH_ERR`, escalated, no hang | `t10/sim_top_dir_depth_err.log` |
| `long_trace` | 721 fragments; head fragment of 16,368 symbols with 1,394 TRACE records; output held until the input stalled ≥ 3,000 cycles, the head lane's 1,024-entry trace FIFO full, back-pressure 1,004 cycles; no deadlock | `t10/sim_top_dir_long_trace.log` |
| `long_probe` | 601 fragments; 13 probes of 39 cells (the layout set's 38-cell run) incl. the head fragment's; output held, no deadlock | `t10/sim_top_dir_long_probe.log` |
| `two_batches` | GO twice: batch 1 with an early `tlast`, an SLVERR line and 22 writes refused while BUSY; batch 2 STATUS DONE only, its own counters, `read_index` from 0, GO_COUNT 2, shell registers kept | `t10/sim_top_dir_two_batches.log` |
| `empty_batch` | 2 × `N_FRAGS` = 0: DONE at once, counters 0, no beat taken in 2,000 cycles with a beat offered | `t10/sim_top_dir_empty_batch.log` |
| `csr` | MAGIC / VERSION / SCRATCH strobes, 8 unmapped reads, UPTIME, `NODE_COUNT` / `S_c` refused (`CFG_ERR`), `TAX_ADDR` auto-increment; AXI-Lite AW / W skew, B / R back-pressure | `t10/sim_top_dir_csr.log` |
| `late_tlast` | batch 1 ends with `tlast` 0: `FRAMING_ERR` and drain; GO 2 during the drain; `ENG_CYC` / `IN_STARVE` / `OUT_STALL` equal to the monitor's window | `t10/sim_top_dir_late_tlast.log` |
| `abort` | (1) a stream cut short reaches the stuck state (11,333 cycles after the last beat), GO refused, `ABORT` → idle with counters frozen; (2) `ABORT` mid-batch with 76 reads outstanding; each followed by a clean 240-fragment batch | `t10/sim_top_dir_abort.log` |

`top16_abort` (`t10/sim_top16_dir_abort.log`): the abort case at NL 16 / NV 8: stuck state 5,947 cycles after the last
beat, then `ABORT` with 244 reads outstanding; PASS. (`abort`, `top16_abort` and `long_trace` report timing-dependent
figures, which fix 4 moved by one cycle or a few reads; the other nine PASS lines are identical to fix 3's.)

## Mutants

### Full chain (`t11/mutants/`, **close**: re-run at `ef486aa9` by the final regression, the final testbench with 12 directed cases)

tb_km_top at NL 4 / NV 2 / NHM 1; per mutant 22 runs (5 sets × M0 / M3 + 12 directed); a mutant is killed when any run
lacks its PASS line. **`KILLED 19/19` (+ 2 equivalent, not counted); `CONTROL PASS 22/22`** (`summary.txt`).

| mutant | runs that killed it | first |
|---|---:|---|
| m01 window 5 → 4 | 22 | set_synth_m0 |
| m02 ambiguous 34 → 35 | 15 | set_synth_m0 |
| m03 REP across the mate border | 6 | set_edge_m0 |
| m05 skip `<=` | 2 | set_edge_m0 |
| m06 Barrett without correction | 22 | set_synth_m0 |
| m07 keyfield mask off by one | 22 | set_synth_m0 |
| m08 cells off by one | 20 | set_synth_m0 |
| m09 continuation bit kept | 20 | set_synth_m0 |
| m10 TRACE runs merged across the mate | 6 | set_edge_m0 |
| m11 ambiguous merged as taxon 0 | 12 | set_synth_m0 |
| m12 tie → max | 2 | set_edge_m0 |
| m13 LCA one level deep | 2 | set_edge_m0 |
| m14 hit groups 1 | 16 | set_synth_m0 |
| m15 T_MAX 9 | 4 | set_edge_m0 |
| m16 END count + 1 | 22 | set_synth_m0 |
| m17 overrun `>` | 1 | dir_probe_overrun |
| m18 OVERSIZE limit off by one | 2 | dir_oversize |
| m19 order-FIFO lane id + 1 | 22 | set_synth_m0 |
| m20 GO clears UPTIME | 16 | set_synth_m0 |

Equivalence arguments (`summary.txt`):
- **m00 canonical `<` → `<=`**: `l` = 31 is odd, so no 31-mer equals its reverse complement (the middle base would
  have to be its own complement); `f == r` never holds and `<` / `<=` pick the same l-mer (rtl.md §9.4: equivalent by
  design).
- **m04 `last_taxon` reset at MATE**: equivalent at chain level (ruling T8-c). km_events clears the last minimizer at
  the MATE border, so mate 2's first clean item is always a GROUP, never a REP, and every GROUP's LOOKUP rewrites
  `last_taxon` before any REP can read it. It is killed at unit level by tb_km_replay's directed `rep_across_mate`
  (`t8/mutants.log`: `last_reset_at_mate KILLED`).

(Kill counts of the close campaign; identical to fix 3's except m20, 15 → 16 runs, as in the fix-4 campaign
`t12/fix4/mutants/` at `5230af98`.)

Task 11 review notes (deferred, ledger): m05, m12, m13, m17, m18 rest on one or two runs; m20 is killed only by the
monotonic-UPTIME check.

### Unit campaigns (products of scripts, not make targets; each at the HEAD named)

| task | module(s) | result | log |
|---|---|---|---|
| 4 | km_probe | m1-m9 killed (9 / 9); kept, module untouched since | `t4/mutants.log` |
| 6 | km_unpack, km_dispatch, km_lbuf | 26 / 26 killed (at `aa8d58ce`); kept, modules untouched since | `t6/mutants.log` |
| 7 | km_scan, km_events | `MUTANTS 14 / 14 killed`; kept, modules untouched since | `t7/mutants.log` |
| 8 | km_tokq, km_replay | 11 / 11 killed at `0a8a53ff`; kept, **before fix 4** (km_replay's `et_q`), not re-run | `t8/mutants.log` |
| 9 | km_lane, km_net | 14 / 15 killed + 1 equivalent; **close**, re-run at `ef486aa9` | `t9/mutants.log`, `t9/mutants.py` |

Task 9's equivalent, `lane_slot1_alone` (`tq_in_valid = {b_v, a_v}`): both hash units have the same fixed latency (15)
and events enter in order, so unit `!cp` can never hold an output while unit `cp` has none; the testbench still
checks that slot 1 never comes without slot 0.

## OOC timing and resources (Task 12, `synth/ooc.sh`)

Part `xcvu9p-fsgd2104-2L-e`, Vivado 2024.2, clock `clk`, zero port delays, ideal clock network (no `HD.CLK_SRC`, Timing 38-242; placed in SLR0), **post-route OOC**. Status rule (`ooc.sh`):
DONE needs clean messages (no CRITICAL WARNING, `Synth 8-6859` multi-driven included), setup WNS ≥ 0, internal
reg-to-reg WHS ≥ 0 and WPWS ≥ 0; port-path hold is reported, not gated (an OOC artefact); every report newer than
the run's `launch.stamp`. Fmax = 1000 / (period − WNS) is an extrapolation, printed for DONE runs only. "Report
timestamp" is the `Date` line of `route_timing_summary.rpt`.

| block (run dir) | RTL HEAD | period | status | WNS ns | WHS int / port | WPWS | Fmax | LUT | FF | BRAM36 | URAM | DSP | report timestamp |
|---|---|---|---|---:|---|---:|---|---:|---:|---:|---:|---:|---|
| km_lane (`t12/out_ooc_lane_02`) | `0526ffeb` | 4.000 | DONE | +0.518 | +0.029 / −0.148 | 1.458 | 287.2 MHz | 7,774 | 5,653 | 6 | 0 | 40 | 2026-12-17 02:27:35 |
| km_home (`t12/out_ooc_home_01`) | `5efd9e96` | 4.000 | DONE | +0.422 | +0.010 / −0.136 | 1.468 | 279.5 MHz | 525 | 668 | 0 | 0 | 19 | 2026-12-17 01:03:52 |
| km_vote + km_parent_ram, one engine on one copy, P 4, fix 3 (`t5/fix3/ooc_vote_02`) | `155661c3` | 4.000 | DONE | +0.399 | +0.044 / −0.080 | 1.300 | | 2,326 | 1,401 | 0 | 16 | 0 | 2026-12-17 05:53:18 |
| km_net NL 16 NHM 4 (`t12/out_ooc_net_01`) | `1ec82630` | 4.000 | DONE | +0.299 | +0.034 / −0.080 | 1.468 | 270.2 MHz | 8,914 | 7,859 | 0 | 0 | 76 | 2026-12-17 01:28:58 |
| km_rec (`t12/out_ooc_rec_01`) | `1ec82630` | 4.000 | DONE | +1.544 | +0.059 / −0.049 | 1.725 | | 1,316 | 813 | 0 | 0 | 0 | 2026-12-17 01:10:36 |
| km_probe (`t12/out_ooc_probe_01`) | `1ec82630` | 4.000 | DONE | +1.181 | +0.011 / −0.135 | 1.468 | | 1,721 | 3,073 | 0 | 0 | 0 | 2026-12-17 01:17:51 |
| km_probe (`t12/out_ooc_probe_3p332_01`, ruling G1-1) | `1ec82630` | 3.332 | DONE | +0.691 | +0.023 / −0.135 | 1.134 | 378.6 MHz | 1,722 | 3,073 | 0 | 0 | 0 | 2026-12-17 01:36:10 |
| **km_top NL 16 / NV 8 / NHM 4, as built** (`t12/out_ooc_top_07`, default flow) | `5230af98` (RTL = `c2854a3b`, timing fix 4) | 4.000 | **DONE** | **+0.037** | +0.010 / −0.080 | 1.300 | 252.3 MHz | 167,049 | 131,879 | 104.5 | 64 | 716 | 2026-12-17 13:20:21 |
| km_top, best placement roll (`t12/out_ooc_top07_ExtraNetDelay_high_01`) | `5230af98` | 4.000 | DONE | +0.089 | +0.011 / −0.080 | 1.300 | 255.7 MHz | 167,105 | 131,002 | 104.5 | 64 | 716 | 2026-12-17 15:03:48 |

Earlier block runs kept for the record: `t12/out_ooc_lane_01` (`ad049a52`, before timing fix 1) TIMING_NOT_MET
−1.800 (the km_lbuf mask, below); `t12/out_ooc_vote_01` (`e159ae26`, P 3, before timing fix 3) DONE +0.306
(report 2026-12-17 00:56:53). The RTL HEADs differ because each block was run as it settled; each run's
`sources.sha256` names the exact sources (the Task 12 runs include the `wire` port keywords of `0da32cc4` from the
working tree). Since their runs, km_net, km_rec, km_probe and km_vote + km_parent_ram are unchanged; the later timing fixes
touched km_lbuf (inside km_lane, before `out_ooc_lane_02`), km_dispatch and km_top (fix 2), km_pkg's NV default (top
level only), km_parent_ram (fix 3, timed in `t5/fix3/ooc_vote_02`) and, with fix 4, km_lane (output skids), km_replay
(inside km_lane) and km_home. **The km_lane and km_home rows above are therefore of the RTL before fix 4**; fix 4's
versions are timed only inside km_top (`out_ooc_top_07`, DONE). In particular `synth/scripts/ooc_lane.f` (km_skid
added in `5230af98`) has not been exercised by a lane-only OOC run since fix 4. Task 7's own scratch runs (`t7/ooc_scratch/`, before the
final RTL): km_scan +0.803, km_events +1.099 at 4.000 ns. Task 5's post-synth check (`t5/ooc_synth_check/`): km_vote
**post-synth OOC** +1.469 ns at 4.000 ns. `synth_design -rtl` of km_top: `ELAB_OK`, 0 critical warnings
(`t12/elab_km_top.log`; NV 8 and fix 3: `elab_km_top_nv8.log`, `elab_km_top_fix3.log`). `Synth 8-6859` count 0 in every run (`multidriven.txt`),
km_net's per-lane writes to the return arrays included. DSP: 19 per km_hash and per km_home (the carry predicted
11-12): lane 2 × 19 + 2 = 40, net 4 × 19 = 76, top 16 × 40 + 4 × 19 = 716.

### km_top history (every run at 4.000 ns, NL 16, NHM 4; **post-route OOC**)

| run | RTL | config | what changed since the previous run | status | WNS ns | WHS int | LUT | FF | BRAM36 | URAM | DSP | worst paths | report timestamp |
|---|---|---|---|---|---:|---:|---:|---:|---:|---:|---:|---|---|
| `out_ooc_top_01` | `ad049a52` + `0da32cc4` (`wire` on struct-array ports, Vivado Synth 8-6735) | NV 4, P 3 | first run | TIMING_NOT_MET | −1.814 | +0.010 | 151,637 | 118,058 | 104.5 | 32 | 716 | every lane: km_lbuf `mask = (1 << 4*s1_ns) - 1`, 17 levels (15 CARRY8), into the word FIFO | 2026-12-17 01:42:57 |
| `out_ooc_top_02` | `0526ffeb` | NV 4, P 3 | **timing fix 1** (ruling T12-fix1, `2b0c964d`): the km_lbuf mask from a registered nibble thermometer; the stage-1 path is an AND | TIMING_NOT_MET | −0.637 | +0.012 | 151,605 | 118,288 | 104.5 | 32 | 716 | (A) km_dispatch order-FIFO BRAM read data → 16-way lane decode → lane call / trace FIFOs, 12 levels; (B) km_parent_ram 7-URAM cascade → first register, −0.617 | 2026-12-17 03:25:39 |
| `out_ooc_top_03` | `0526ffeb` | NV 4, P 3 | none (a repeat of top_02) | TIMING_NOT_MET | −0.637 | +0.012 | 151,605 | 118,288 | 104.5 | 32 | 716 | identical to top_02 (the flow is deterministic) | 2026-12-17 03:32:57 |
| `out_ooc_top_04` | `85dd68d6` | NV 4, P 4 | timing fix 2 at NV 4 | stopped at about 10 min of 66 by its owner, superseded by top_05 (NV 8) | — | — | — | — | — | — | — | no result | — |
| `out_ooc_top_05` | `fcfd2575` | **NV 8, P 4** | **timing fix 2** (ruling T12-fix2, `aa8d58ce`): the order-FIFO head registered in a km_skid before the lane decode; km_top's parent-RAM read latency P 3 → 4; then **NV 4 → 8** (ruling G1-11/T13-nv8, `fcfd2575`; 4 parent-RAM copies, URAM 32 → 64) | TIMING_NOT_MET | −0.275 | +0.012 | 162,788 | 124,144 | 104.5 | 64 | 716 | all top-10 in km_parent_ram: (i) URAM288 × 7 cascade → `g_pipe[1].pw_b_reg`, 8 levels, 85 % logic; (ii) port-B read data → km_vote next address → `CAS_IN_ADDR_B`, 11 levels, −0.259 | 2026-12-17 05:06:15 |
| `out_ooc_top05_*` (7 rolls from top_05's `post_synth.dcp`: AggrExplore, Explore, ExtraTimingOpt × 2, AltSpreadLogic_high, ExtraNetDelay_high, WLDrivenBlockPlacement) | `fcfd2575` | NV 8, P 4 | placement directives | 2 FAILED (no reports written; why: below), 5 stopped during route when fix 3 superseded them (`status.txt` says so) | — | — | — | — | — | — | — | no result | FAILED 05:16:57 / 05:21:08 (`status.txt`) |
| `out_ooc_top_06` | `fb6eee03` (RTL = `155661c3`) | NV 8, P 4 | **timing fix 3** (ruling T12-fix3, `155661c3`): km_parent_ram registers the read / write command before the URAMs and splits each copy into 4 explicit banks of 4 URAMs (cascade ≤ 4) with a register after each bank before the bank / entry select; P stays 4 | TIMING_NOT_MET | −0.077 | +0.010 | 162,615 | 124,987 | 104.5 | 64 | 716 | (1) lane 0 `u_trace` read pointer → km_rec 16:1 head select and pop decode → another lane's `u_call` LUTRAM read, 14 levels; (2) km_replay `t_q[kind]` → element-taxon decode → `tal_q[5][count]` CE, 10 levels, −0.064; every per-bank URAM path positive | 2026-12-17 07:31:08 |
| `out_ooc_top06_ExtraNetDelay_high_01` (best roll) | `fb6eee03` | NV 8, P 4 | placement roll from top_06's `post_synth.dcp`; post-route `phys_opt_design -directive AggressiveExplore` because WNS < 0 | TIMING_NOT_MET | −0.031 | +0.010 | 162,821 | 124,895 | 104.5 | 64 | 716 | `u_csr/cfg_reg[m]` replica → km_home x·M DSP chain, 11 levels | 2026-12-17 11:49:20 |
| `out_ooc_top06_WLDrivenBlockPlacement_01` | `fb6eee03` | NV 8, P 4 | roll | TIMING_NOT_MET | −0.047 | +0.010 | 162,752 | 125,024 | 104.5 | 64 | 716 | | 2026-12-17 11:45:58 |
| `out_ooc_top06_EarlyBlockPlacement_01` | `fb6eee03` | NV 8, P 4 | roll | TIMING_NOT_MET | −0.048 | +0.010 | 162,884 | 124,986 | 104.5 | 64 | 716 | | 2026-12-17 11:47:44 |
| `out_ooc_top06_Explore_01` | `fb6eee03` | NV 8, P 4 | roll | TIMING_NOT_MET | −0.073 | +0.010 | 162,675 | 124,988 | 104.5 | 64 | 716 | | 2026-12-17 11:46:54 |
| `out_ooc_top06_AltSpreadLogic_high_01` | `fb6eee03` | NV 8, P 4 | roll | TIMING_NOT_MET | −0.095 | +0.010 | 163,254 | 124,894 | 104.5 | 64 | 716 | | 2026-12-17 11:53:59 |
| `out_ooc_top06_ExtraTimingOpt_01` | `fb6eee03` | NV 8, P 4 | roll | TIMING_NOT_MET | −0.169 | +0.010 | 162,906 | 124,955 | 104.5 | 64 | 716 | | 2026-12-17 11:37:31 |
| **`out_ooc_top_07` (as built)** | `5230af98` (RTL = `c2854a3b`) | NV 8, P 4 | **timing fix 4** (ruling T12-fix4, `c2854a3b`): (A) each lane's trace / call FIFO output through a `km_skid`; (B) km_replay registers the element taxon (`et_q`); (C) km_home registers M and C (`m1`, `c1`); rtl.md §2.1, §6.3, §4.2 | **DONE** | **+0.037** | +0.010 | 167,049 | 131,879 | 104.5 | 64 | 716 | `u_csr/cfg_reg[mah]` → lane 14 `u_tokq` SKIP compare → `u_beatq` LUTRAM write enable, 4 levels, 91 % route; next: `g_pram[1].din_a_r` → `g_pram[3]` URAM DIN +0.065, `u_disp` `lb_cdesc` → `c_bases` +0.086, `cfg_reg[node_count]` → `u_vote` `out_call` +0.127 | 2026-12-17 13:20:21 |
| `out_ooc_top07_ExtraNetDelay_high_01` (best) | `5230af98` | NV 8, P 4 | roll from top_07's `post_synth.dcp` | DONE | +0.089 | +0.011 | 167,105 | 131,002 | 104.5 | 64 | 716 | `cfg_reg[node_count]` → `g_vote[1]` `out_call[flags]`, 9 levels | 2026-12-17 15:03:48 |
| `out_ooc_top07_WLDrivenBlockPlacement_01` | `5230af98` | NV 8, P 4 | roll | DONE | +0.079 | +0.010 | 167,264 | 131,154 | 104.5 | 64 | 716 | | 2026-12-17 14:25:46 |
| `out_ooc_top07_EarlyBlockPlacement_01` | `5230af98` | NV 8, P 4 | roll | DONE | +0.062 | +0.010 | 167,091 | 130,621 | 104.5 | 64 | 716 | `g_vote[3]` `dq` → `eq_r` | 2026-12-17 14:39:04 |
| `out_ooc_top07_Explore_01` | `5230af98` | NV 8, P 4 | roll | DONE | +0.032 | +0.010 | 167,036 | 131,879 | 104.5 | 64 | 716 | `u_tokq` BRAM → `u_replay/et_q` CE | 2026-12-17 14:34:06 |
| `out_ooc_top07_AltSpreadLogic_high_01` | `5230af98` | NV 8, P 4 | roll; route ended at −0.001, post-route `phys_opt_design -directive AggressiveExplore` closed it | DONE | +0.017 | +0.010 | 168,072 | 131,294 | 104.5 | 64 | 716 | `u_disp` `lb_cdesc` → `u_lbuf` `wr_commit` | 2026-12-17 15:14:21 |

Every top_07 run: WPWS 1.300, port-path hold −0.080 (reported, not gated), 0 critical warnings, `Synth 8-6859` 0;
Fmax 252.3 / 255.7 / 255.0 / 253.9 / 252.0 / 251.1 MHz in table order (default first). Default run: 1 h 16 min at
16 jobs.

**Why two top05 rolls FAILED.** `out_ooc_top05_AggrExplore_01`: `ERROR [Constraints 18-641] Directive
'AggressiveExplore' is not a recognized directive` — in 2024.2 `AggressiveExplore` is a `phys_opt_design` directive, not a
`place_design` one. `out_ooc_top05_ExtraTimingOpt_01`: `ERROR [Vivado_Tcl 4-2310] The option -subdirective is not
supported for part xcvu9p-fsgd2104-2L-e` (the launch had tried the strategy as a subdirective). The classic
`place_design` directives (Explore, ExtraNetDelay_high, AltSpreadLogic_high, ExtraTimingOpt, WLDrivenBlockPlacement,
EarlyBlockPlacement, …) are accepted, as the top06 / top07 rolls show; `ooc.sh` now appends the first ERROR line to a
FAILED status.

**Four timing fixes.** The plan allowed two timing-fix iterations before the placement rolls (Task 12 Step 3). The
third (T12-fix3) was ruled because both failing families after fix 2 were structural (a URAM cascade and a
read-data-to-address loop), not placement; the fourth (T12-fix4) because six placement rolls of fix 3 all failed
(best −0.031) on three logic-depth families, each cut by one register without changing a record. Each fix re-ran
Task 10's sets and directed (logs `t10/fix_lbuf/`, `t10/fix2/`, the fix-3 regression at `b3bcc9b5` in git history at
`ca899560`, `t12/fix4/`) with byte-identical records; fix 3 changed no cycle count, fix 4 moved them by −2.0 % to
+2.1 % (the lane output skids' extra cycle).

### Known simulation-only limitation (a Gate 2 carry, informational)

`km_top.sv:419`'s sim-only DONE check (`ifndef SYNTHESIS`, "DONE with work in flight") tests `cf_valid` / `tf_valid`, which
since fix 4 are the lane output skids' valids, not the lane FIFOs' own counts. Every record is still checked
against the model (a word left behind would be a missing record), but the DONE check itself no
longer sees a word left inside a lane FIFO; Gate 2 can add the FIFOs' counts to it (carry M4, below).

### Margin (a Gate 2 carry)

km_top meets 4.000 ns in every run, but thinly: the default flow +0.037 ns, the rolls +0.017 to +0.089. The next
families, in the order they would fail: `cfg_reg[mah]` → each lane's `u_tokq` SKIP compare (64-bit, 16 destinations;
a local MAH register per lane is the next cut), `cfg_reg[node_count]` → `u_vote` `out_call`, and `u_tokq` BRAM read →
`u_replay/et_q` CE. Gate 2 adds the XDMA / MIG shell around km_top; these three get a register each if the full design
loses the margin (carries I1, I2 in "Carried to Gate 2", below).

## Throughput simulation (Task 13, **sim**)

Scope of every rate (labels per the project rule): **sim**, Verilator 5.020, km_top NL 16 / NHM 4 / TAGS 32 / KCTX
64, engine clock **250 MHz assumed**, TRACE_EN 0, no output back-pressure, no input bubbles, **host path excluded**,
main index; one batch of the first 10,000 pairs of the pinned 1 M-pair `hmp_mock` / `zymo_mock` cuts; every record,
lookup and line checked against the model. Memory: `tb/km_rate_bfm.sv`, per channel 80.41 M lines/s token bucket
(hbm_sweep's **silicon** rate, quoted), 73-cycle latency (measured minimum AR-to-R 74 cycles = 296 ns), strictly in
order; the four channels carry **lookups only** (reads arrive on the stream, CALLs leave on it). "% of arch §11" is
against the **prediction** 51.4 M (`hmp_mock`) / 36.4 M (`zymo_mock`) pairs/s; 90 % is 46.3 / 32.8 M.

**As built (timing fix 4, P 4; close logs `t13/sim_perf_nv{8,4}_{hmp,zymo}.log` at `ef486aa9`; NV 8 cycle counts
identical to `t12/fix4/t13/` at `5230af98`):**

| set | NV | engine cycles | cycles / pair | pairs/s (derived) | % of arch §11 | % of the sample's memory bound (derived) | vote busy (mean, max) | cycles / vote |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| `hmp_mock` | **8 (as built)** | 50,214 | 5.021 | **49.79 M** | 96.9 % | 97.7 % | 50.5 %, 51.8 % | 20.3 |
| `zymo_mock` | **8 (as built)** | 75,107 | 7.511 | **33.29 M** | 91.4 % | 98.8 % | 33.3 %, 35.3 % | 20.0 |
| `hmp_mock` | 4 | 56,425 | 5.643 | 44.31 M | 86.2 % | 86.9 % | 89.8 %, 90.5 % | 20.3 |
| `zymo_mock` | 4 | 75,361 | 7.536 | 33.17 M | 91.1 % | 98.5 % | 66.5 %, 68.5 % | 20.0 |

(cycles / vote here = busy cycles summed over the 8 engines ÷ votes; the fix-3 table below used the engines' mean.)

**At P 4, timing fix 3 (Task 14a's logs at `b3bcc9b5`, in git at `ca899560`; identical cycle counts to `t13/p4/` at
`464be4f1`).** The NV 4 rows are the comparison that ruled NV 8; at the close RTL NV 4 moves by one cycle (56,425 /
75,361, table above), the same pairs/s:

| set | NV | engine cycles | cycles / pair | pairs/s (derived) | % of arch §11 | % of the sample's memory bound (derived) | vote busy (mean) | cycles / vote |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| `hmp_mock` | 8 | 50,213 | 5.021 | 49.79 M | 96.9 % | 97.7 % | 50.5 % | 20.5 |
| `hmp_mock` | 4 | 56,424 | 5.642 | 44.31 M | 86.2 % | 86.9 % | 89.8 % | 20.3 |
| `zymo_mock` | 8 | 74,847 | 7.485 | 33.40 M | 91.8 % | 99.1 % | 33.5 % | 20.7 |
| `zymo_mock` | 4 | 75,360 | 7.536 | 33.17 M | 91.1 % | 98.5 % | 66.5 % | 20.0 |

**At P 3 (before timing fix 2; logs at `ead2fb48` / `e159ae26`):**

| set | NV | engine cycles | cycles / pair | pairs/s (derived) | % of arch §11 | % of the sample's memory bound (derived) | vote busy (mean) | cycles / vote |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| `hmp_mock` | 4 | 50,321 | 5.032 | 49.68 M | 96.7 % | 97.5 % | 80.3 % | 16.2 |
| `hmp_mock` | 8 | 50,450 | 5.045 | 49.55 M | 96.4 % | 97.2 % | 40.0 % | 16.2 |
| `zymo_mock` | 4 | 74,966 | 7.497 | 33.35 M | 91.6 % | 99.0 % | 54.2 % | 16.2 |
| `zymo_mock` | 8 | 75,250 | 7.525 | 33.22 M | 91.3 % | 98.7 % | 27.0 % | 16.0 |

Reading (from `t13/README.md`): at P 4 four vote engines bind `hmp_mock` (engines 90 % busy, lanes 64 % of lane-cycles
in VOTE wait); eight return it to the memory bound (97.7 % of the sample's bound, vote engines 51 % busy), hence NV 8 ships (ruling
G1-11/T13-nv8). The sample's own memory bound is below the arch figure on `zymo_mock` (9.365 lines per pair against
arch's 8.84). Resident-read mode (reads and CALLs on the channels) is not in these figures: arch §11's −8.4 % / −7.2 %
estimate applied gives about 45.6 M / 31.0 M pairs/s (**derived**, not simulated). TRACE-mode throughput is
unmeasured (Task 13 minor M4, deferred).

## Reproduce

On labhost, from `cores/kmer` of a clone at the close HEAD, with `A="$HOME/lab/scripts/agentctl run
--group fpga --nice 19"`. Task 14a's driver (`.scratch/kmer_g1_reg/regress.sh`, git-ignored) ran these steps in a
pinned worktree (the perf steps by a second driver alongside), at JOBS 8-10; the final regression repeated them at
`ef486aa9`.

```
make -C tb clean
$A --mem 28G -- make -C tb prep_evidence stages                     # PREP OK 5 sets 702 cases; STAGES OK
( cd tb/gen && sha256sum -c ../../evidence/gate1/t2/stages.sha256 )  # 40 x OK
source sw/env.sh
$A -- kmpy -m pytest ref/tests/test_tbprep.py ref/tests/test_dump_stages.py -v
$A --mem 28G -- kmpy -m pytest ref/tests -q                          # 381 passed, 10 deselected
$A --mem 28G -- make -C tb -j 8 lint JOBS=8                         # 24 x LINT CLEAN (-Wall)
$A --mem 28G -- make -C tb -j 4 -k fifo hash home bfm probe vote vote_p5 unpack scan replay lane JOBS=8 VOTE_GEN_JOBS=16
$A --mem 28G -- make -C tb -j 3 build_top4 build_top16 build_topnv4 gen_directed JOBS=10
$A --mem 28G -- make -C tb sets TOP_PAR=20 JOBS=10                  # SETS 20/20 PASS
$A --mem 28G -- make -C tb -j 3 -k directed top16 topnv4 top16_abort TOP_PAR=12 JOBS=10   # DIRECTED 12/12 PASS, ...
# throughput (maps the 16 GB main index)
$A --mem 40G -- kmpy ref/perf_set.py --sets hmp,zymo --n 10000 --out tb/gen --counts-json evidence/gate1/t13/perf_counts.json
( cd tb/gen && sha256sum -c ../../evidence/gate1/t13/perf_sets.sha256 )   # 18 x OK
$A --mem 40G -- make -C tb perf_prep
$A --mem 40G -- make -C tb -j 2 -k perf_nv8 perf_nv4 JOBS=8
# full-chain mutants (pins itself to a git worktree; see its header)
$A -- evidence/gate1/t11/mutants/run_mut.sh                          # KILLED 19/19 (+ 2 equivalent)
# OOC (one run directory per run, never reused; launch detached, read status.txt / summary.txt)
nohup $A -- synth/ooc.sh <lane|home|vote|net|rec|probe|top> [period=4.000] > /dev/null 2>&1 &
OOC_START_DCP=synth/out_ooc_top_NN/post_synth.dcp OOC_DIRECTIVE=Explore synth/ooc.sh top 4.000 <run-name>   # a placement roll
```

Each command writes its logs into this directory (the make targets into the task directory named above); a log whose
first line shows `dirty` > 0 was not made from a committed HEAD.

## Carried to Gate 2

From the final whole-branch review (the project's internal notes, 2026-12-17: 0 Critical, 3
Important, 8 Minor; verdict "close with fixes"). None changes Gate 1's claim. Fixed before close (docs only): M1
(`docs/arch.md` §10.2 no-flag row), M2 (`MEASUREMENT.md` counter table), M7's host sentence (`docs/rtl.md` §2.5).
Paths are relative to `cores/kmer/`.

- **I1** OOC timing is ideal-clock and one SLR (`synth/scripts/ooc.tcl:143-145`; `t12/out_ooc_top_07/vivado.log:4040` Timing 38-242): the shell-build margin is unknown. Re-time km_top OOC with `HD.CLK_SRC` or 0.15–0.25 ns added uncertainty, apply the next path families up front ("Margin" above: per-lane MAH register, `node_count` registered in km_vote, `u_tokq` BRAM → `et_q` CE), and plan a km_skid on each probe's AR / R link for SLR crossings (`docs/rtl.md` §11.2).
- **I2** `eng_rst_n` is combinational from `rst_n` (`rtl/km_top.sv:386`) and drives 16,913 loads through a placer BUFG (`t12/out_ooc_top_07/vivado.log:4620`): register and replicate it (per lane, per probe / vote group) before the shell build; re-run `top16_abort` and one set.
- **I3** ABORT leaves both DMA streams undefined: C2H partial output without `tlast` (`rtl/km_top.sv:369`), H2C beats still queued frame the next batch (`rtl/km_top.sv:176`; `docs/rtl.md` §2.5): an abort-tail beat with `tlast` (and a STATUS bit), or a specified and tested host sequence (close / reopen C2H, drain or reset H2C before GO) on the PCIe card (`CARD0`), part of Gate 2 host-tool acceptance; extends Task 10 m2.
- **M3** `rtl/km_rec.sv:103` Vivado `Synth 8-324` "index 3 out of range" (`t12/out_ooc_top_07/vivado.log:374`; guarded, behaviour correct): loop `j < 3`, handle the `j == wcnt` slot apart; hold the warning class at zero.
- **M4** the sim-only DONE check (`rtl/km_top.sv:419-420`) cannot see the lane FIFOs' counts or `u_disp.u_ord`: add them under `ifndef SYNTHESIS`.
- **M5** no randomised-reset regression (`tb/Makefile:32`, `--x-initial fast`): before the bitstream, the sets at M3 plus `top16_abort` with `--x-initial unique` and `+verilator+rand+reset+2`, a few seeds.
- **M6** testbench waits without a cycle budget: `tb/tb_km_scan.sv:340`, `tb/tb_km_probe.sv:399`, `:401`, `:412`, `:510`; convert when those testbenches are next touched.
- **M7** (rest) an `ab_st` STATUS field (`rtl/km_top.sv:397-406`) and the "`BUSY` never falls after ABORT" path (`docs/rtl.md` §2.5) in the host-tool acceptance.
- **M8** t8 unit mutants (km_tokq / km_replay) predate fix 4's `et_q` (`evidence/gate1/README.md:70`, `:237`): re-run `.scratch/t8/mutants.sh` when km_replay is next touched (chain mutants cover km_replay at close).
- **T13 M4** TRACE-mode throughput not simulated (`evidence/gate1/README.md:385-386`): measure it when the host tool uses TRACE.
- **P-4** `OTHER_LINES[c]` not built (`docs/rtl.md:214`, `MEASUREMENT.md:157`): with resident mode.
- **G1-1** probes in the MIGs' `ui_clk`: SmartConnect clock converter or async FIFOs (`docs/rtl.md:738-739`, §12 item 1): the owner's choice.
- **Single-end rate at NV 8**: 98.5 M votes/s against 102.7 M reads/s (**derived**: 8 × 250 MHz ÷ 20.3 cycles per vote; `PLAN_GATE1.md:604`, `docs/rtl.md:727` R4; single-end vote cycles not simulated): simulate single-end first, or plan more engines (NV divides 16).
- **N1** `MEASUREMENT.md:423` check table has no OVERSIZE check although the counter table expects OVERSIZE = 0 on the cuts: add it to the Gate 2 host tool's checks (final re-review 2026-12-17).
