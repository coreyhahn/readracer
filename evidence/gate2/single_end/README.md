# Single-end read rate of km_top (kmer Gate 2; owner decision 2026-12-21: simulate before changing NV)

**Answer (sim, host path excluded): NV 8 is enough. `hmp_mock` single-end runs at 99.76 M reads/s (80,000 reads), 97.1 % of
the 102.7 M prediction, and NV 16 gives the same rate (99.78 M). The vote does not bind on either read set.** On `hmp_mock` the
input parser `km_unpack` binds, at 100.0 M reads/s; on `zymo_mock` the memory binds.

Scope of every figure: **sim** (Verilator 5.020), km_top NL 16, NHM 4, TAGS 32, KCTX 64, P 4, engine clock 250 MHz, TRACE_EN 0,
main index, one batch, no input bubbles, no output back-pressure, lookups only on the four channels, the memory model of Task 13
(`tb/km_rate_bfm.sv`; its assumptions and biases are in `../../gate1/t13/README.md` and apply unchanged). RTL = the Gate 1 close's.
Every CALL record, lookup and line of every run is checked against the model (PASS lines). Logs: HEAD 7ed9be61, dirty=0, run in a
detached worktree at that commit. "Derived" columns are computed from the logs.

## Read sets (`ref/perf_set.py --single-end`; model unchanged; hashes in `perf_gen.log`, `prep.log`)
- `hmp_se`, `zymo_se`: mate 1 of the first 20,000 pairs of the 1 M cuts (arch §11's single-end fragments).
- `hmp_se12`, `zymo_se12`: both mates of the first 10,000 pairs, exactly the reads of Task 13's paired sets.
- `hmp_se80k`: mate 1 of the first 80,000 `hmp_mock` pairs, to shrink the share of the final drain.

## Results
| set | NV | engine cycles | M reads/s | % of arch §11 (102.7 / 73.0) | cycles/vote | vote busy (mean) | lines/read | memory bound, M reads/s (derived) | parser bound, M reads/s (derived) | parser busy | binds |
|---|---|---|---|---|---|---|---|---|---|---|---|
| hmp_se80k | 8 | 200,480 | **99.76** | 97.1 % | 11.25 | 56.1 % | 3.139 | 101.69 | 100.00 | 100.0 % | parser |
| hmp_se80k | 16 | 200,432 | 99.78 | 97.2 % | 11.25 | 28.1 % | 3.139 | 101.69 | 100.00 | 100.0 % | parser |
| hmp_se | 8 | 50,745 | 98.53 | 95.9 % | 11.12 | 54.8 % | 3.139 | 101.65 | 100.00 | 100.0 % | parser |
| hmp_se | 16 | 50,857 | 98.31 | 95.7 % | 11.12 | 27.3 % | 3.139 | 101.65 | 100.00 | 100.0 % | parser |
| hmp_se12 | 8 | 50,714 | 98.59 | 96.0 % | 11.14 | 54.9 % | 3.130 | 101.94 | 100.00 | 100.0 % | parser |
| hmp_se12 | 16 | 50,711 | 98.60 | 96.0 % | 11.14 | 27.5 % | 3.130 | 101.94 | 100.00 | 100.0 % | parser |
| zymo_se | 8 | 73,536 | **67.99** | 93.1 % | 15.24 | 51.8 % | 4.591 | 69.67 | 83.37 | 84.6 % | memory |
| zymo_se | 16 | 73,669 | 67.87 | 93.0 % | 15.24 | 25.9 % | 4.591 | 69.67 | 83.37 | 84.5 % | memory |
| zymo_se12 | 8 | 75,286 | 66.41 | 91.0 % | 15.24 | 50.6 % | 4.683 | 67.37 | 82.38 | 83.9 % | memory |
| zymo_se12 | 16 | 75,115 | 66.56 | 91.2 % | 15.24 | 25.4 % | 4.683 | 67.37 | 82.38 | 84.0 % | memory |

Memory bound = the busiest channel's lines at the 80.41 M lines/s bucket. Parser bound = 250 MHz / `km_unpack` output words per read.
Parser busy = share of cycles with an accepted output word between the first and the last one.

## What this says
- **The 98.5 M vote limit was wrong in its input.** It used the paired sets' 20.3 cycles per vote; a single-end read takes 11.2 (`hmp_mock`)
  or 15.2 (`zymo_mock`). Eight engines could vote 178 M / 131 M reads/s (derived). The 98.53 M of `hmp_se` is a coincidence, not that
  limit: the vote is 55 % busy there and doubling NV changes nothing.
- **The parser limit on `hmp_mock`.** `km_unpack` sends one fragment's words of one beat per cycle. An `hmp_mock` read is 7 words (56 B) on
  a 4-word beat, so four reads take 10 cycles: 2.5 cycles per read, 100.0 M reads/s. Measured: an accepted word on every cycle from the
  first to the last, never held by the dispatcher (`stalled_by_dispatch 0`), input never missing. Not in arch §11's sizing.
- **The drain.** After the last word the engine needs 476-741 more cycles at NV 8 on `hmp_mock`: 1.5 % of a 20,000-read batch, 0.2 % of 80,000.
  Long batches tend to 100.0 M reads/s (derived). `zymo_mock` was run at 20,000 reads only; its drain is 2,665-2,903 cycles (3.6-3.9 %).
- A wider parser could gain at most 1.7 % on `hmp_mock` before the memory binds (100.0 to 101.69 M, derived).

## Not shown here
The host path (arch §11 derives 91.1-103.6 M reads/s in for `hmp_mock` from lz4's silicon rate, level with this result), resident mode (reads
and CALL records on the channels: arch §11's estimate lowers it), TRACE_EN 1, and silicon.

Paired targets: re-run at NV 8 after the testbench edits, before the commit (dirty tree, logs not kept): 50,214 / 75,107 cycles, every line of
the reports equal to `../../gate1/t13/sim_perf_nv8_{hmp,zymo}.log` except paths, the header and the `$finish` line number. Those logs are untouched.

Reproduce (labhost, under agentctl `--mem 40G`): `make -C tb perf_se_gen perf_se_prep perf_se_nv8 perf_se_nv16 JOBS=8`.
