# Task 13: throughput simulation of km_top (committed summary; logs beside this file)

Scope of every rate below (labels per the core's rule): **sim** (Verilator 5.020), km_top NL 16, NHM 4, TAGS 32, KCTX 64, NV 4 and 8, engine
clock 250 MHz, TRACE_EN 0, no output back-pressure, no input bubbles, host path excluded, main index, one batch of the first 10,000 pairs
of the 1 M-pair `hmp_mock` / `zymo_mock` cuts. The four DDR4 channels carry **lookups only**: the input reads and the 16 B CALL
records are not on them (the input arrives on the stream port, the CALLs leave on it). Every record (20,000 CALL words), lookup multiset
and line multiset is checked against the model (Task 10's checker; PASS lines in `sim_perf_*.log`). Memory model: `tb/km_rate_bfm.sv`.

## Results at P = 3 (parent-RAM / vote read latency 3, RTL before aa8d58ce; sim, derived columns marked)
Superseded as the current design by the P = 4 table below; kept as the previous figures. *(Corrected 2026-12-17, Task 14b:)*
the P = 3 logs are in git history, committed by ead2fb48 (their headers read HEAD e159ae26):
`git show ead2fb48:cores/kmer/evidence/gate1/t13/sim_perf_nv4_hmp.log` and likewise for the other three. The
`sim_perf_nv{4,8}_{hmp,zymo}.log` files now in this directory hold the P = 4 runs at timing fix 4 (the close regression at
ef486aa9, commit 93311b4a; fix 3's at b3bcc9b5 are in git at ca899560 and had cycle counts identical to `p4/`); `sim_perf_nv4_hmp_latency_check.log` is still a P = 3 run.
| set | NV | engine cycles | cycles/pair | pairs/s | % of arch §11 (51.4 / 36.4 M, prediction) | busiest-channel memory bound (derived) | % of that bound |
|---|---|---|---|---|---|---|---|
| hmp_mock | 4 | 50,321 | 5.032 | 49.68 M | 96.7 % | 50.97 M | 97.5 % |
| hmp_mock | 8 | 50,450 | 5.045 | 49.55 M | 96.4 % | 50.97 M | 97.2 % |
| zymo_mock | 4 | 74,966 | 7.497 | 33.35 M | 91.6 % | 33.69 M | 99.0 % |
| zymo_mock | 8 | 75,250 | 7.525 | 33.22 M | 91.3 % | 33.69 M | 98.7 % |
90 % of the arch figures is 46.3 / 32.8 M: both sets pass at NV 4 and NV 8. NV 8 gives no gain (memory binds). Step 3's trigger is not hit.

## Sample versus arch §11 (lookups and lines are different quantities)
| | hmp_mock | zymo_mock |
|---|---|---|
| lookups per pair, first 10,000 pairs (model) | 6.092 | 9.101 |
| lines per pair, same sample (model; 1.0276 / 1.0291 lines per lookup) | 6.260 | 9.365 |
| arch §11 lines per pair (whole set; 6.102 x 1.0250, 8.582 x 1.0296) | 6.25 | 8.84 |
Where the gap to the arch rate comes from (derived):
- hmp: the sample's lines per pair equal arch's (6.26 vs 6.25). Of the 3.3 points below 51.4 M, about 0.8 % is channel imbalance (busiest
  channel 15,776 lines against a mean of 15,651: bound 50.97 M) and about 2.5 % is the engine and the ramp (97.5 % of the bound; the window
  includes the ~74-cycle fill and drain, 0.2-0.3 %). The engine side is therefore a real shortfall, small.
- zymo: the sample reads 5.9 % more lines per pair than arch's whole-set mean (9.365 vs 8.84) and its busiest channel carries 1.95 % more (23,870 lines against a mean of 23,413; busiest vs lightest is 3.4 %)
  than the mean, so its own bound is 33.69 M against 36.4 M; the engine reaches 99.0 % of that bound. About 1.0 point is the engine and ramp.
  The 91.6 % of arch is thus mostly the sample's heavier mix, not the engine, but the margin over 90 % (1.6 points) is the one to watch.

## Resident mode is not in these figures (derived)
arch §11 puts the reads and the CALL records on the channels in resident mode and estimates the engine rate 8.4 % (hmp) / 7.2 % (zymo)
lower (an estimate, two sequential lines per pair at 3.58 ns each beside the random lookups). Applied to these sim figures: hmp NV 4 about
45.5 M (88.5 % of 51.4 M), zymo NV 4 about 30.9 M (85 % of 36.4 M). Gate 3's resident-mode measurement is where this is decided; nothing
here measures it.

## Memory-model assumptions and the direction each biases the figure
1. Strictly in order across IDs (no out-of-order return). Small effect under a fixed latency and one global token limit; out-of-order
   return is covered by Task 10's `km_axi_rd_bfm` runs, not here. Neutral to slightly pessimistic.
2. Latency: constant 291 ns target, built as 73 cycles from AR to the registered slot; measured minimum AR handshake to R handshake is
   74 cycles = 296 ns (`sim_perf_nv4_hmp_latency_check.log`, all four channels; cycles and records identical to the run before the monitor
   was added: 50,321 cycles). Constant at every load, so pessimistic at light load (real latency falls); the rate is token-bound, not
   latency-bound (23.4 lookups in flight needed per channel, 64 contexts).
3. Rate: 80.41 M lines/s applied at every in-flight depth. The silicon curve is lower below saturation (hbm_sweep: K 16 about 85 % of the
   plateau), so this is optimistic on the few percent of cycles when fewer than 24 lookups are in flight (1.9-11.7 % of cycles per channel, from the in-flight histograms of the four runs).
4. Token bucket depth 2: forfeits idle credit; about neutral for saturated channels (95-99 % of the bucket), bounded to a few percent.
   Sensitivity runs (`+rate_bucket`, `+rate_lat`) exist but were not made.
5. No refresh, bank conflicts, read/write turnaround; no ARREADY gaps (ARQ 128). Optimistic.
6. TRACE_EN 0 only (the timed mode, ruling G1-4). TRACE mode throughput is unmeasured; the 133 k / 181 k expected trace records of these
   sets are not exercised here (Task 10's sets cover TRACE 1). Deferred.

## Stall findings (sim, at P = 3; full numbers in the P = 3 logs of ead2fb48, above, not in this directory's `sim_perf_*.log`, which hold P = 4)
Memory binds: each channel delivers 95-99 % of the 80.41 M lines/s bucket. Lanes wait for results (F_WAIT 21-60 % of lane-cycles), are
never starved of tokens (idle < 1.5 %). Lookups in flight per channel: mean 43-59, at the 64-context cap on 17-52 % of cycles; engine-wide
mean 277-343, max 433 of 512. Vote engines at NV 4: 78-82 % busy on hmp (53-55 % zymo), about 16 cycles per vote (arch estimate 12.83);
NV 8: 40 % / 26 %. Order-FIFO head-of-line: 60 % (hmp) / 73 % (zymo) of window cycles the head's CALL is missing while another lane's is
ready; output stall 0; not rate-limiting. FEND (TRACE_EN 0): at least 4 lane-cycles per fragment = 5.0 % (hmp) / 3.3 % (zymo) of
lane-cycles, plus vote wait (hmp NV 4: 32 lane-cycles per pair; NV 8: 7.5).

Default path: the 11 directed cases at NL 4 pass 11/11 on a separate obj dir after the edits (`default_path/`); SETS 20/20 was not re-run
by Task 13 (Task 14's regression does).

## Re-run at P = 4 (aa8d58ce: parent-RAM / vote read latency 3 -> 4, order-FIFO head registered; RTL HEAD 464be4f1, logs in `p4/`; regenerated with identical cycle counts at b3bcc9b5; superseded at the close by the fix-4 runs, see the note below the verdict)
Same scope and memory model as above (sim, NL 16, NHM 4, 250 MHz, TRACE 0, host path excluded, lookups only on the channels, in-order BFM).
All four runs PASS (every record, lookup and line checked). Vote busy = mean over all vote engines of the fraction of window cycles the
engine is not idle (derived from the logs).
| set | NV | P | engine cycles | pairs/s | % of arch §11 | % of the sample's memory bound | vote busy (mean, max) | cycles/vote (mean) |
|---|---|---|---|---|---|---|---|---|
| hmp_mock | 4 | 3 | 50,321 | 49.68 M | 96.7 % | 97.5 % | 80.3 %, 82.2 % | 16.2 |
| hmp_mock | 4 | **4** | 56,424 | **44.31 M** | **86.2 %** | 86.9 % | 89.8 %, 90.5 % | 20.3 |
| hmp_mock | 8 | 3 | 50,450 | 49.55 M | 96.4 % | 97.2 % | 40.0 %, 41.0 % | 16.2 |
| hmp_mock | 8 | 4 | 50,213 | 49.79 M | 96.9 % | 97.7 % | 50.5 %, 51.8 % | 20.5 |
| zymo_mock | 4 | 3 | 74,966 | 33.35 M | 91.6 % | 99.0 % | 54.2 %, 55.4 % | 16.2 |
| zymo_mock | 4 | 4 | 75,360 | 33.17 M | 91.1 % | 98.5 % | 66.5 %, 68.5 % | 20.0 |
| zymo_mock | 8 | 3 | 75,250 | 33.22 M | 91.3 % | 98.7 % | 27.0 %, 27.9 % | 16.0 |
| zymo_mock | 8 | 4 | 74,847 | 33.40 M | 91.8 % | 99.1 % | 33.5 %, 35.2 % | 20.7 |
(cycles/vote = vote-engine busy cycles per vote, from the logs' per-engine lines, rounded.) 90 % of the arch figures is 46.3 / 32.8 M.

Verdict at P = 4 (sim):
- **hmp_mock at NV 4 no longer clears 90 % of arch §11: 44.31 M = 86.2 %** (was 96.7 %). The vote now binds the rate there: the four vote
  engines are 89-90 % busy at about 20 cycles per vote, lanes spend 64 % of lane-cycles waiting in VOTE (was 40 %), the channels deliver only
  86 % of the 80.41 M bucket (was 96-97 %), per-channel in flight mean 28 (was 46-51), and the output of the 10,000 votes needs
  10,000 x 20.3 / 4 = about 50,700 engine cycles at 100 % utilisation against 56,424 measured.
- **hmp_mock at NV 8 clears it: 49.79 M = 96.9 %**; the memory binds again (vote busy 51 %).
- **zymo_mock at NV 4 still clears 90 %: 33.17 M = 91.1 %** (margin 0.4 M, 1.1 points over 90 %); the vote is not binding (engines 66 %
  busy; 98.5 % of the memory bound). At NV 8: 33.40 M = 91.8 %.
- Resident mode (derived, not simulated; arch §11 -8.4 % / -7.2 %): zymo NV 4 about 30.8 M = 84.6 % of 36.4 M.
- *Timing fix 4 (2026-12-17, Task 14b round 2):* km_lane's trace / call FIFO outputs now pass a km_skid (one more cycle to km_rec).
  NV 8 at P 4, `../t12/fix4/t13/sim_perf_nv8_{hmp,zymo}.log` (HEAD 5230af98 dirty=0): hmp_mock 50,214 cycles = **49.79 M** (96.9 %),
  zymo_mock 75,107 cycles = **33.29 M** (91.4 %, 98.8 % of the memory bound); vote busy 50.5 % / 33.3 % mean. These are the as-built
  figures. The close regression (Task 14a second pass, HEAD ef486aa9 dirty=0, commit 93311b4a) regenerated this directory's
  `sim_perf_*.log` at that RTL: NV 8 50,214 / 75,107 cycles (identical), NV 4 56,425 / 75,361 (one cycle more than the table above:
  44.31 / 33.17 M, unchanged). The P = 4 table above therefore holds the fix-3 cycle counts; the evidence index has the close table.
- Order-FIFO head-of-line (registered head): 64 % hmp NV 4 / 60 % NV 8 / 73 % zymo of window cycles, output stall 0; as before, not limiting.
