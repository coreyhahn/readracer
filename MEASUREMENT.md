<!-- SPDX-License-Identifier: Apache-2.0 -->
# kmer — MEASUREMENT (written 2026-11-26, before any RTL)

This document fixes, before Gate 1, what every figure this core publishes means. Any later change is stated in the
README with its date. The contract is `docs/arch.md` (§ below), the comparators `docs/comparators.md`, the CPU
baseline `sw/cpu_baseline.sh` with `evidence/gate0/cpu_baseline/README.md`.

**Status of the reference (updated 2026-11-27):** the model (`ref/kmer/`) is byte-identical to the oracle on 24 of
24 comparisons (both read sets × both indexes × single-end / paired at 1,000,000 fragments, the pinned 8,000,000-pair
`hmp_mock` cut on the main index, with the oracle at 1 and 8 threads; and 15 reader-input runs of 13 distinct inputs at 1
thread, `odd.fa` / `odd.fq` also on the main index; `evidence/gate0/model_vs_oracle/README.md`). Model identity:
`batch.model_identity()` = `0fe48014b544be9d94cbeb983069966dfa16498019b8eff29610ffa94037c589` over the six model modules
at the proof's commit 6316e1f8 (**derived** from the files at that commit; unchanged at 2026-11-27; recorded with the
command, the six blob ids and the value at 6316e1f8 and at HEAD in
`evidence/gate0/model_vs_oracle/model_identity_2026-11-27/model_identity.txt`). The oracle is Kraken 2
at tag 2.17.2 (the binary reports 2.17.1), source commit `8c190b1b…`, `classify` sha256 `ec8fccc9…66ce` (ruling K-21).
The correctness rule below compares the card with the model, so **no figure of this core is valid before the model has
been shown byte-exact to the oracle on the index and cut that figure uses**; a new cut or index needs its own
comparison. (2026-11-26 text: "prepared and not run", the oracle then absent.)

Card: the **PCIe card (`CARD0`)** in labhost (BCU-1525, four 4 GiB DDR4 channels behind four MIGs, XDMA, PCIe Gen3 x8).
The desk card (`CARD1`) has no PCIe and is not used.

**Gate 2 notes (2026-12-21).** Marked *(Gate 2, 2026-12-21)*, for the stream path of `PLAN_GATE2.md` (`docs/rtl.md`
§13), written before it is built. Where an older sentence disagrees with a marked one, the marked one holds. Figure 2
and its resident-read mode are **unchanged**: whether that mode is built is the owner's open decision (`PLAN_GATE2.md`
O1).

**Gate 2 results (2026-12-24).** Marked *(Gate 2, 2026-12-24)*. They record what was built and measured; no rule is changed. **Figure 2 is
not measured:** resident mode is deferred. The controller recommended that, and the owner gave the go-ahead for the
measurements on that basis. The report gives the "engine window" of the stream passes instead, N ÷ (Σ `ENG_CYC` ÷ f_eng),
under that name: the host feeds the engine during it, so it is no substitute for figure 2. Figures: `evidence/gate2/figures/figures.md`.

Units and conventions:

- A **fragment** is Kraken 2's unit of classification (§6): a **pair** in a paired run, a **read** (mate 1) in a
  single-end run. Every rate is written **pairs/s** or **reads/s (single-end)**, never bare "fragments/s".
- **Bases** of a fragment = the sum of its mates' sequence lengths as the reader returns them (§6), ambiguous bytes
  included, the mate boundary excluded: Kraken 2's `total_bases` (`classify.cc:622-624`, both mates) and the card's
  symbols 0–4 (§10.1). Bases/s is given beside every fragment rate.
- M = 10^6, G = 10^9, GB/s = 10^9 B/s. Clocks are measured, never nominal.
- Labels: **silicon**, **sim**, **model**, **derived** (arithmetic shown). A figure resting on an extrapolation or on
  another core's measurement is also called a **prediction**. A CPU figure measured here is tagged **lab** with its
  load average; published comparators keep their CHARTER tags.
- Every throughput figure names: read set and cut, index (name, date), paired or single-end, vote engines and lookups
  in flight (the four lookup channels are fixed), measured engine clock, and whether the host path is included; a
  figure set against the CPU also names the oracle version and thread count.

## The quoted figures

1. **End-to-end rate — the headline.** Fragments and bases of the cut ÷ host time from opening the FASTQ to writing
   the last output line, the table already resident and verified ("Definitions"). Host path included: reading and
   packing the reads (§10.1), every transfer, the card, the CALL records' return, the model's classification of
   escalated fragments (§7), printing. **Why the headline:** the comparator is Kraken 2 on 48 threads (CHARTER), and
   its own time `oracle_s` runs from after the index load to after `ProcessFiles` (`classify.cc:324-344`), which opens
   and parses the FASTQ, classifies and formats every line. The comparator includes the read handling, and the
   CHARTER's scoring asks for the host path "included where the comparator included it".
2. **Engine rate — always beside the headline** (adjacent column of the same row; the same sentence in prose).
   Fragments and bases ÷ engine time from the first fragment accepted by the engines to the last CALL record
   produced, counted on the card at the measured engine clock, host path excluded. Measured only in **resident-read
   mode** (§11): the cut is first written into the channels' spare DDR4, one GO classifies it from there, the CALL
   records go to DDR4 and are read back after the clock stops. It bounds the end-to-end rate from above.
3. **Table load time**, and separately the readback check's time: reported, part of neither rate.

**How a figure is formed (ruling K-26; sessions, ruling K-30).** A *session* runs from step 2 (its own programming)
to step 6 of "Run protocol". There are two kinds, never mixed in one session; one checkout may hold several sessions,
each starting with its own programming:
- a **vector-set session** loads each set's sparse images in turn and runs every set twice ("Vector sets" below); it
  gives no rate;
- a **measurement session** loads the **main table once** (whole slices, whole-slice readback, "Table load and
  readback") and then runs **only the measured configurations of the cut** on that table, three passes each, plus the
  one output pass. No vector set runs in it, so nothing ever writes a sparse image over the table being measured.

A quoted FPGA figure is the **median of exactly three valid passes of one measurement session**. If **any** pass of
the session is invalid (any check of "A run is invalid" below), **the session is void**: it gives no figure, and after
the cause is found it is re-run whole. A vector-set session with any failed check is void likewise, and no measurement
session of that bitstream is quoted until a vector-set session of it has passed (step 0). A figure is never a
selection among passes and never a median of the remaining passes; a void session's rows stay in the CSV with
`valid = 0`. The engine rate printed beside an end-to-end rate comes from the **same session, programming and cut**;
figures of different sessions are never put in one row.

Secondary (labelled, never the headline): the **escalated fraction** (ESCALATE records ÷ fragments) beside every rate;
lookups per fragment and lines per lookup, per channel, against the model; the DDR4 random-line rate achieved
(Σ `LINES` ÷ engine time) against hbm_sweep's 321.6 M lines/s (§11); `IN_STARVE` and `OUT_STALL` as fractions of
`ENG_CYC`; the CPU thread curve; single-end and `zymo_mock` figures.

## Definitions

**Engine clock (hardware).** The *fragment input port* is where the engine block accepts the framed stream (§10.1)
from its feeder; the *CALL output port* is where it hands each 128-bit CALL record (§10.2) to its sink (the DDR4
writer in resident mode, the card-to-host path otherwise). Both are in the engine clock (one clock per engine,
the lab's working rules).

- **t_start**: the engine-clock cycle of the handshake (`valid && ready`) that accepts the first word of fragment 0's
  header at the fragment input port after GO.
- **t_stop**: the cycle of the handshake that accepts, at the CALL output port, the record with `read_index` = N − 1,
  N the batch's fragment count (§10.1's CSR); records leave in fragment order, so it is the batch's last.
- **`ENG_CYC` = t_stop − t_start + 1** (hbm_sweep's convention). GO clears every engine counter of the counter table
  below except `ENG_CLK`, and every sticky flag of the engine. GO never clears `ENG_CLK` (the free-running engine-clock
  count, like `UPTIME`) or the shell's `UPTIME`, VERSION or `GO_COUNT` (`csr_opus`):
  GO latches `T_GO` from `UPTIME` and increments `GO_COUNT`, and only a reset or a reconfiguration restarts them
  (`common/bcu1525_shell/rtl/csr_opus.sv`); the `identity` check and the clock measurement rely on that.
- **Edges.** Every fetch of resident reads that the feeder issues before t_start, and the write responses of the last
  CALL records after t_stop, are outside `ENG_CYC`. They are < 1 µs against a batch of about 0.16 s
  (8,000,000 pairs at the predicted 51.4 M pairs/s, **derived**).
- **Engine rate** = N ÷ (`ENG_CYC` ÷ f_eng) and `BASES` ÷ (`ENG_CYC` ÷ f_eng).
- **Inside:** the feeder's DDR4 reads of the resident reads (those issued from t_start on, see "Edges"), scanning, hashing, the minimum-hash test, every lookup
  and probe (§5, §9), tally and vote (§7), issuing the CALL writes to DDR4, every stall. **Not inside:** the table load,
  writing the resident reads, CSR writes before GO, reading the records back, the host's work.
- If Gate 1 puts the two ports in different clocks, each event is latched into the shell's aclk counter `UPTIME`
  (`csr_opus`, as hbm_sweep's `T_GO` / `TDONE`) and the engine time is (ΔUPTIME + 1) ÷ f_aclk; the crossings' few
  cycles are < 10^-4 of any run of ≥ 10^5 aclk cycles (**derived**). Vector-set runs, shorter, carry no rate.

**Batches** *(Gate 2, 2026-12-21)*. A stream pass runs as batches, one GO each (262,144 fragments by default), and GO
clears the engine counters, so the host reads them and `STATUS` after each batch, before the next GO. Engine time =
Σ `ENG_CYC` over the pass's batches (the gaps between batches are in no `ENG_CYC`); a pass's `FRAGS_IN`, `CALLS_OUT`,
`BASES`, `LOOKUPS[c]`, `LINES[c]`, `IN_STARVE`, `OUT_STALL`, `AR_STALL[c]`, `INFLIGHT[c]`, `PROBE_OVR[c]`, `OVERRUN`,
`MALFORMED` and `OVERSIZE` are the sums over its batches, `PROBE_HWM[c]` is the maximum over them, and the sticky
status bits are OR-ed; `read_index` restarts at 0 in each batch. This does not change figure 2's definition, which is of
one resident batch. The first batches of a stream pass may be smaller: `batch_ramp` lists the fragments of batch 0, 1, …;
later batches have `batch_frags`. Any batch may be shorter, at the end of the input or when its packed bytes reach a
quarter of the host ring; each batch's `n_frags` is in the stamps. The ramp is part of the configuration: it is chosen on
untimed runs, fixed before the first timed pass, the same for every pass of a figure, and named in the row.

**End-to-end clock (host).** `CLOCK_MONOTONIC` (`time.monotonic_ns`).

- **t0**: immediately before the host tool opens the input FASTQ. At t0 the card is programmed, CALIB reads 0xF, the
  table is loaded and its readback passed, the layout CSRs are written, the host model's index is open (outside the
  clock, as the oracle's `load_index` is outside `tv1`…`tv2`), and the input is the same `/dev/shm` cut the CPU
  baseline read (sha256 equal to its `read_cuts.sha256`). *(Gate 2, 2026-12-21)* Before t0 the host tool has also opened
  the card and checked its registers, opened its output files, started its threads (idle), mapped and touched the host
  ring and the DMA buffers, loaded `extid` and started the model. It has read no byte of the FASTQ.
- **t1**: after the last output line is written and the output closed. The output goes where the baseline's does
  (`/dev/null`); the CALL records are kept in memory and written to the evidence directory after t1.
- **Inside:** reading and parsing the FASTQ (reproducing the oracle's reader, §6), packing, every transfer, GO and
  CSR access, the card's work, the records' return and parse (§10.3), the model's classification of ESCALATE
  fragments, formatting and writing every line. **Not inside:** programming, the table load and readback, the
  host tool's start-up listed under t0, the CALL-versus-model check.
- **End-to-end rate** = N ÷ (t1 − t0) and Σ bases ÷ (t1 − t0); the host tool's thread count is recorded.
- Timed runs are in **CALL mode**: the host prints columns 1–4 (§8) from the record; column 5 (the hit list) needs
  TRACE mode, which the vector sets and untimed correctness runs use.
- **Output pass (ruling K-26).** Once per measurement session, one stream pass of the same host tool, outside the three passes of
  any configuration, runs with TRACE on and writes its full five-column output to a file in `/dev/shm`. That file is compared **byte for byte** with the oracle's
  output on the same input. For the 8,000,000-pair cut that is the oracle's output of Task 3 Step 4
  (`hmp_mock_8M_main_paired`, under the git-ignored `data/model_out/compare/`) if it is still kept, else the model's
  output, which was proved equal to it; either way its sha256 must be `725ef092…e75e80`
  (`evidence/gate0/model_vs_oracle/README.md`); for any other cut, the oracle's output of that cut's own
  model-versus-oracle comparison. A difference voids the session (check `output`). The timed passes
  keep writing to `/dev/null`. The output pass gives no rate and is never the headline; its t1 − t0 is reported
  beside the headline as the "TRACE-mode end-to-end time (one pass, TRACE on, full output to `/dev/shm`, not a
  median)". That time includes the TRACE transfer and the file write as well as column 5's formatting.
  *(Gate 2, 2026-12-24)* Where the README divides the cut by that time to show what column 5 costs, the quotient is **derived**, from one pass, not a
  median and not a figure of this core.

**Clocks.** f_aclk is measured once per session, and again at its end, as ΔUPTIME ÷ Δ`CLOCK_MONOTONIC` over ≥ 1 s
(hbm_sweep's method; error < 10^-5, **derived**). f_eng per run = Δ(free-running engine-clock counter) ÷ (ΔUPTIME ÷
f_aclk) between GO and done (f_aclk itself if the engine runs on aclk). Outside 1 % of 250 MHz (aclk) or of the build's
constraint (engine): check `clock` fails.

**Counters.** The engine counters below are cleared by GO and read after completion, except `ENG_CLK`, which GO never
clears (`UPTIME`, VERSION and `GO_COUNT` are not engine counters and are never cleared by GO either). Cycle and per-channel counters are **64 bits**: a 32-bit cycle
counter at 300 MHz wraps after 2^32 ÷ (3 × 10^8) = 14.3 s, shorter than an end-to-end run of a whole read set behind a
slow host path; 64 bits wrap after about 1,948 years (**derived**). `BASES` is 64 bits for headroom: the whole `hmp_mock`
set, 15,396,579 pairs × 202 bases (the 1,000,000-pair cut's mean, `stats_hmp_mock_main.json`), is 3.11 × 10^9, which fits
32 bits at 72 % of 2^32, but a read set 1.4 × larger, or a replay, would wrap it (**derived**). Fragment and flag counters are 32 bits, the width of `read_index` (§10.2).

Register names and offsets are `docs/rtl.md` §2.3's (`km_pkg`'s `CSR_*` constants; 64-bit registers LO at the offset,
HI at offset + 4); that section is authoritative where this table and it differ *(table brought up to Gate 1's RTL,
final-review M2, 2026-12-17)*.

| Counter | Source | CSR (rtl.md §2.3) | Definition | Expected |
|---|---|---|---|---|
| `ENG_CYC` | hw, 64 | 0x0300 | t_stop − t_start + 1: t_start = the input handshake of the beat holding fragment 0's header, t_stop = the output handshake of the beat holding the last byte of the CALL with `read_index` = N − 1 (0 when N = 0) | the measurement |
| `FRAGS_IN`, `CALLS_OUT` | hw, 32 | 0x0308, 0x030C | fragment headers parsed from the input; CALL records whose last byte was accepted at the output port | N, N |
| `BASES` | hw, 64 | 0x0310 | symbols 0–4 of the fragments scanned (neither `MALFORMED` nor `OVERSIZE`); the boundary symbol `5` and padding are not counted | Σ bases of the cut |
| `IN_STARVE`, `OUT_STALL` | hw, 64 | 0x0318, 0x0320 | cycles in [t_start, t_stop] with `s_axis_tready` 1 and `s_axis_tvalid` 0; with `m_axis_tvalid` 1 and `m_axis_tready` 0 | reported |
| `OVERRUN`, `MALFORMED`, `OVERSIZE` | hw, 32 | 0x0328, 0x032C, 0x0330 | CALL records with `PROBE_OVERRUN` (§9); with `MALFORMED` (§10.1); with `OVERSIZE` (arch §10.1, `FRAG_MAX_SYM` = 16,368, ruling G1-2) | **0**, **0**, **0** on the pinned cuts (short reads, far below `FRAG_MAX_SYM`) |
| `LOOKUPS[c]`, c = 0–3 | hw, 64 | 0x0340 + 8c | lookups accepted by `km_probe[c]` (LOOKUP tokens, §6.1, whose home line is in channel c's own range) | the model's lookups whose home line is in c's own range (`Layout.locate`) |
| `LINES[c]` | hw, 64 | 0x0360 + 8c | AR handshakes of `km_probe[c]`: 64 B table read requests on channel c (BURST 1) | the model's lines touched on the **extended** layout (§9), per channel, at one request per line touched (BURST 1, §11); another read policy restates it first |
| `PROBE_OVR[c]` | hw, 32 | 0x0380 + 4c | probes of channel c that ended with `overrun` (diagnostic) | **0** (as `OVERRUN`) |
| `PROBE_HWM[c]` | hw, [6:0] | 0x0390 + 4c | most contexts of `km_probe[c]` in use at once (diagnostic; ≤ `KCTX` = 64) | reported |
| `AR_STALL[c]` | hw, 64 | 0x03A0 + 8c | *(Gate 2, 2026-12-21)* cycles in [t_start, t_stop] with `m<c>_arvalid` 1 and `m<c>_arready` 0 | reported |
| `INFLIGHT[c]` | hw, 64 | 0x03C0 + 8c | *(Gate 2, 2026-12-21)* Σ over the same cycles of channel c's outstanding reads; ÷ `LINES[c]` = mean read latency in cycles (Little's law) | reported |
| `OTHER_LINES[c]` | hw, 64 | not built in Gate 1 (resident mode, Gate 2, ledger P-4) | other 64 B requests on c: resident-read fetches, CALL writes | the host tool's count of those bytes in 64 B lines |
| `ENG_CLK` | hw, 64 | not built in Gate 1 (one clock, rtl.md D1) | free-running count of engine-clock cycles, **never cleared by GO** (like `UPTIME`), latched at GO and at done | f_eng × run time (check `clock`; open item 17); not needed when the engine runs on aclk |
| kmers, hit groups | host, records | — | Σ `kmer_count` (§6.4), Σ `hit_groups` (§6.3) | the model's |
| escalated | host, records | — | records with `ESCALATE` | the model's (`len(hit_counts) > T_MAX`, `T_MAX` = 8) |
| classified / unclassified | host, output | — | `C` / `U` lines after the model classified the escalated fragments | the model's (and the oracle's "sequences classified") |

The model computes every expected value from the same cut and index (`ref/kmer/batch.py`, `layout.py`); the host tool
writes them beside the measured ones. For a whole cut this needs a tool Gate 1 has to build (open item 16): today
`batch.classify_batch` gives `call`, `kmers`, `hit_groups` and `escalate` but neither the per-channel `LOOKUPS[c]` /
`LINES[c]` on the extended layout nor the CALL records, and `vecfmt.expected_for` runs the reference path at about 750
pairs/s, about 3 h for the 8,000,000-pair cut (**derived**: 8,000,000 ÷ 750 = 10,667 s). *(Gate 2, 2026-12-24)* The tool exists:
`ref/expect_cut.py` (open item 16).

## Correctness of every run

A run is **valid** only when every condition below holds. A failing run is recorded with its failed checks and never
quoted; a failure is a bug to root-cause, never a run to repeat until it passes.

- **Every CALL record equals the model's**, all 128 bits, every fragment, every channel; no tolerance. For the
  8,000,000-pair cut this needs one untimed oracle run that writes its output to a file (the baseline writes to
  `/dev/null`) with the model's output equal to it (done 2026-11-27: tag `hmp_mock_8M_main_paired`, identical).
- **Escalated fragments** (more than `T_MAX` = 8 distinct taxa, §7): the record still equals the model's (`taxon` 0,
  `CLASSIFIED` 0, `ESCALATE` 1); the host prints the model's line; they are counted and their fraction reported in
  every row. Their host time is inside the end-to-end clock; the engine rate counts them as processed fragments and is
  quoted with the escalated fraction beside it.
- **`PROBE_OVERRUN` is zero** by construction (§9, "Why no probe leaves its slice"); a nonzero count means the layout
  CSRs or the stored table are not what was loaded, and invalidates the run. **`MALFORMED` is zero**: the framing is
  the host packer's, and a malformed record is a host packing error.
- **Framing and counts:** `FRAGS_IN` = `CALLS_OUT` = record count = N, every `read_index` the next expected (§10.1,
  ruling K-11; §10.3); `BASES`, `LOOKUPS[c]`, `LINES[c]` equal their expected values (deterministic in reads and table).
- **A CALL mismatch on channel 1 or 2 is first a hardware fault to explain (ruling K-26).** A mismatching fragment
  is attributed to **every channel the fragment touched**: the channel or channels holding its read bytes in the
  resident batch region (or, on a stream pass, in the host-path ring in DDR4 if Gate 1 chooses that transport, open
  item 5), every channel holding a line its lookups read, per the model (`Layout.locate`,
  `Layout.holders`), and the channel its CALL record was written to and read back from (the host tool records where it
  put each fragment's bytes and record). If channel 1 or 2 is among them, the PCIe card's (`CARD0`) known read-side
  flips on those channels (the lab's notes) are the first suspect, and nothing from that programming is
  publishable until it is explained. Only a mismatch whose fragment touched channels 0 and 3 alone is first an RTL or
  host bug. *(Gate 2, 2026-12-21)* On a stream pass the reads and the CALL records pass through on-chip rings, not DDR4
  (open item 5), so the channels a fragment touched are those of its lookups only.
- **Every CALL line printed is the oracle's:** the session's output pass (above) equals the oracle's output byte for
  byte.

**Channels 1 and 2: the data-integrity check (§11).** hbm_sweep found read-side flips with the stored data intact.
(a) A **whole-table readback** after the load and after every run (sha256 of each slice read back, plain `pread`,
against the image written; in a vector-set session the readback of exactly the lines its sparse image wrote) proves
the **stored** table, not a transient flip on a lookup. (b) The **CALL-versus-model
comparison** (TRACE too on the vector sets) guards the **reported calls**, not every read: a flip in a non-matching
cell, or one that does not move the vote, changes no record; the README says so beside every figure. (c) A **check
value per table line** would guard every read, at 62,500,017 × 4 B = 250,000,068 B of each channel's 294,966,208 B
spare (`evidence/gate0/sizing/runs_main.txt`); a Gate 1 choice (§12 item 14 (ii)). (d) Resident mode puts the reads
and the CALL records on those channels too: after every resident pass the **resident batch region** (reads and
records area as written) is read back and its read bytes compared with what was written (sha256); a difference is a
data-path fault on that channel, not an RTL bug, and voids the session (check `resident`). The CALL records read back
are themselves checked against the model (above), and a mismatch is attributed to their channel.

**Build policy.** Every measured bitstream uses the owner's DDR4 termination policy of 2026-11-14 (decision (b),
the lab's notes, `cores/hbm_sweep/evidence/gate3/2026-11-13_remediation/FINDINGS.md` §8): RTT_60 / EQ_LEVEL3 as
hbm_sweep's `launch_build.sh <name> dqterm` sets it (`hs_dq_term.xdc` after the DIMM XDCs), with `postimpl_checks.tcl`'s
`MIG_DQTERM` check passed on the routed IO report. A bitstream without that check passed is not measured.

**Identity of a run:** the bitstream sha256; the programming (UTC time of the `program_fpga.sh` run); the MIG
calibration state (`csr_opus` CALIB = 0xF, all four channels, before the load, before every GO and after every run;
the MIG calibration read over JTAG once per programming, as hbm_sweep did); the card's name. Figures of two
programmings of one bitstream are reported per programming, never averaged (hbm_sweep found rows that move between
programmings, the lab's notes, 2026-11-15).
*(Gate 2, 2026-12-21)* CALIB is read from `km_csr` (`CSR_CALIB`, 0x000C, `docs/rtl.md` §2.3), not from `csr_opus`; a GO
with CALIB ≠ 0xF is refused.
*(Gate 2, 2026-12-24)* **What is done instead of a host reading before every GO.** On a stream pass the host reads CALIB before the pass and after it
(`sw/km_session.py`, `calib_before`, `calib_after`), and `km_host` reads it once more before t0 (`prepare()`, `sw/host/ring.cc:120-121`), not before each of
the pass's GOs. The card makes that check itself, at every GO: `rtl/km_csr.sv:252-253` accepts none while a synchronised CALIB bit is 0, sets
`CALIB_ERR` and leaves `GO_COUNT` as it is. `km_host` reads `GO_COUNT` before and after each GO and ends the pass with an error unless it rose by
one (`sw/host/ring.cc:254-259`), and a failed pass voids the session. So no batch can start on an uncalibrated channel unseen. A loss of CALIB during a
batch that has come back by the end of the pass is not seen by this check; the comparison of every CALL and the table readback stand behind it.
*(2026-12-24, for sessions after that date)* `session.json` also has the sha256 of the netlist gate's record and of the `km_host` binary, the card's NUMA node and the CPU affinity of the
run (recorded, nothing is pinned; the CPU baseline's `host.txt` has the same two). `km_session.py` refuses a `km_host` that `make -q` calls out of date,
a bitstream that its build directory's `bitstream.sha256` does not list, a build directory with a `VOID*` file, and one whose
`netlist_gate.ok` is missing or does not fit its files (`check_netlist_record`, `synth/scripts/gates.sh`).

## Vector sets and the CHARTER's (c)

Rule (c), at least four vector sets each run twice without reprogramming, bit-exact against the model, applies to
Task 5's five sets: `synth`, `edge`, `layout`, `paired`, `real` (`tb/vectors/<set>/`, each with a `MANIFEST.sha256`).
They are committed (2026-11-27, 702 cases; `real` replaced 2026-12-26, 3,382,419 B since, each case carrying the oracle's own line;
`evidence/gate0/vectors/README.md`).

- **A set passes** when every case's CALL record and, in TRACE mode, every TRACE and END record (§10.3) equal its
  `expected` values, exactly and in fragment order, and `LOOKUPS[c]` / `LINES[c]` equal the sums over the cases'
  `lookups` and `lookup_home` (`LINES` needs each lookup's home cell: its lines are `home_line` .. (`home_cell` +
  `cells_probed` − 1) // 16, `ref/kmer/vecfmt.py`). In Verilator the testbench also checks each fragment's
  **multiset** of `(channel, home cell, cells_probed)` (`lookups` with `lookup_home`; the order within and across
  fragments is not part of the contract, ruling K-18, `docs/arch.md` §10.4, `tb/vectors/README.md`).
- **Verilator first (Gate 1):** every set passes twice in one simulation without a reset in between (state left by
  the first run must not change the second), zero mismatches, `-Wall` clean. No bitstream before that.
- **Silicon (Gate 2):** in one **vector-set session** ("How a figure is formed"), every set passes twice without
  reprogramming. Each database of a set (a case's `db` field: `edge` has two) is loaded from its sparse images by the
  vector-set load below, its layout CSRs written, and its cases run twice; then the next database is loaded. `real`
  is loaded the same way: its images are lines of a 16 GB index (Standard-16 at Gate 2; `ncbi22` since 2026-12-26), and a lookup of a `real` case reads only those lines
  (the images are sufficient, `test_real_images_are_sparse_and_sufficient`). No measured configuration runs in a
  vector-set session.

## Table load and readback

There are two loads, one per kind of session ("How a figure is formed", ruling K-30). A measurement session loads its one table
once, before its first run, and never writes another table over it. A vector-set session loads each set's own sparse
images before that set's runs (step 4V: `synth`, `layout` and `paired` each load `small`; `edge` loads `db_capped` over
`db_tiny`) and reads them back as exactly the lines written.

1. **Images:** from `hash.k2d` with the model's `Layout` (§9): channel c holds the extended lines `[L_c, L_{c+1} + OV)`
   from local line 0 (`Layout.slice(c)`).
   - *Measurement session, full image:* every line of each slice, by a full-image writer over the same `Layout`
     (Gate 1 host tool, open item 8). Main index: 62,500,017 × 64 B = 4,000,001,088 B per channel, 16,000,004,352 B in
     all (**derived**).
   - *Vector-set session, sparse image:* only the lines the set's `image_c<c>.hex` lists (`layout.sparse_image`), at
     their local lines; the lines in between are not written and hold whatever an earlier load left there, which no
     lookup of the set reads (the images are sufficient, checked by `gen_vectors.py --check`'s replay).

   The host records each image's sha256 (full: of the whole slice; sparse: of the written lines concatenated in
   ascending local-line order).
2. **Write** only after CALIB = 0xF, with plain `pwrite` from a page-aligned bounce buffer (the lab's hard rules).
3. **Layout CSRs:** each slice's line count, the `L_c`, `OV` (§9), plus what Gate 1 adds (capacity, `key_bits`,
   `value_bits`, minimum acceptable hash, the vote's taxonomy); read back.
   *(Gate 2, 2026-12-21)* The parent array cannot be read back (`TAX_DATA` is write-only): it is covered by the
   `TAX_ADDR` count after the write and by the CALL comparison.
4. **Readback:** *full image:* each slice read back whole and its sha256 compared; *sparse image:* **exactly the
   lines written** read back and compared with the image (the sha256 of item 1), nothing else. A difference stops
   the session as a hardware fault to explain. Repeated after every run (check (a), check `readback`).
5. **Time:** load = first image `pwrite` to the last one's completion; readback likewise; reported, in neither rate.
   Expected (**prediction** from lz4's **silicon** host-path rates on this shell, `cores/lz4/README.md:75-80`, via
   §11): load 16,000,004,352 B ÷ 5.1–5.8 GB/s = 2.76–3.14 s, readback ÷ 1.7 GB/s = 9.41 s (**derived**).
6. **Named in every figure:** index name and date, its `hash.k2d` sha256 (`evidence/gate0/data/downloads.sha256`:
   main `5ad463b2…17742a79`, small `cd5d0098…dd5b9c4c`) and the four image sha256.

## Datasets and indexes

- **Read sets** (`evidence/gate0/data/README.md`): `hmp_mock` = SRR2822457 (paired, 15,396,579 pairs) and `zymo_mock`
  = ERR10162502 (paired, ZymoMock, 7,592,469 pairs: ENA's 15,184,938 counts each mate, `read_counts.txt`).
- **Cuts:** the first 1,000,000 pairs of each (`*_1000000_{1,2}.fastq`, sha256 in `downloads.sha256`) for the
  statistics (§11) and the `real` vectors. The CPU baseline uses the **first 8,000,000 `hmp_mock` pairs**, the pinned cut
  `data/reads/hmp_mock/hmp_mock_8000000_{1,2}.fastq` written by `sw/fetch_data.sh` (ruling K-16; sha256 in
  `downloads.sha256`) and copied by `sw/cpu_baseline.sh` into `/dev/shm` (the largest cut within its 20 GiB cap beside
  the index); **the headline runs use that cut byte for byte** (sha256 equal). `zymo_mock` figures use its 1,000,000-pair cut and are set against a
  CPU figure only if the baseline is run on that cut with the same script.
- **Indexes:** **main** = Standard-16 of 2026-10-22 (`hash.k2d` 16,000,000,032 B), the index of every headline;
  **small** = Viral of 2026-10-22 (664,451,688 B), for iteration (its slice lies inside hbm_sweep's measured working
  sets, §11).
- **Paired and single-end:** single-end runs classify mate 1 of the same cut and are compared only with a single-end
  oracle run on that cut.
- **Resident capacity:** packed fragments plus 16 B per CALL record in each channel's 294,966,208 B spare:
  294,966,208 ÷ (112 + 16) = 2,304,423 `hmp_mock` pairs and ÷ (137.320312 + 16) = 1,923,856 `zymo_mock` pairs per channel
  at the 1,000,000-pair cuts' mean packed sizes (**derived**; `runs_main.txt`'s 2,633,626 / 2,148,015 leave out the
  records). The 8,000,000-pair cut needs 2,000,000 × 128 B = 256,000,000 B per channel (**derived**, same mean); the
  host tool computes the cut's exact bytes and refuses a batch that does not fit.

## The CPU comparison

**Conditions** (`sw/cpu_baseline.sh`): the same reads (the 8,000,000-pair cut, sha256 recorded); the same index (main,
sha256 above); the oracle `sw/oracle.sh check` names at the time (`oracle.txt`); the wrapper's defaults
(`--minimum-hit-groups 2`, `--confidence 0`, §1), `--paired`, `--output /dev/null`; database and reads in `/dev/shm`;
**1 / 8 / 16 / 32 threads**, and **48 threads on a quiet host** (below) with the owner's go-ahead for exceeding labhost's 32-thread background
reservation (`--quiet-host-ok`; a reservation matter, not a priority one);
**three repetitions** each, after the settle rule below. Per run: `oracle_s` (the oracle's "processed in" time,
`classify.cc:324-344`, database load excluded), `wall_s` (the process's wall clock, load included), the 1-minute load
average before and after; per session the host, CPU model, `nproc`, kernel (`uname -r`) and UTC time. Quoted: the
median of the three repetitions of one baseline run of `sequences ÷ oracle_s` (from the CSV, not the rounded `Kseq/m`),
minimum and maximum beside, never mixed with repetitions of another run; the FPGA figure is the median of the three
passes of one configuration in one session ("How a figure is formed").

**Settle rule (ruling K-27).** Before each repetition (CPU) and each pass (FPGA), wait until the 1-minute load is ≤ 4.0,
polling, with a cap of 600 s. At the cap the run goes ahead and the row is provisional, with its load. The minimum
settle (`--settle`, at least 60 s) is slept first, and the 600 s cap counts the polling only (every 5 s, the kernel's
load-average update interval), so a repetition or pass can wait up to 660 s; the time waited is recorded (`waited_s`
in the baseline's `runs.csv`). *(2026-12-24)* In sessions after that date `waited_s` is the elapsed time by the clock, and so is the cap; before,
`km_session.py` recorded the sum of the planned sleeps.

**Quiet host (ruling K-26).** A pass or repetition is taken on a **quiet host** when (1) labhost's 1-minute load
average, sampled immediately before it (after the settle rule), is **≤ 4.0**, and (2) `agentctl status labhost`,
sampled **both immediately before and immediately after it**, lists **no agent job except the run itself** in either
sample (the after sample bounds a competitor that starts during the pass). Both samples are kept. The rule **fails
closed**: a status output that cannot be parsed (no `<host>: running` first line, a `PAUSED` state, an unexpected
line), an empty one, or a missing or failing `agentctl` counts as not quiet (`sw/cpu_baseline.sh`, `agent_scan`).
**Ruling K-31 (2026-12-23, before any Gate 2 measurement):** a `PAUSED` host does count as free of agent jobs when every agent slice in the status
reads `frozen` or `no jobs`; the run itself is then started outside `agentctl` (owner's go-ahead). On a running host the database standby
container (`agents-dbstandby.slice/libpod-*.scope`) is a standing service and is not counted. The load limit applies unchanged in both cases.

*(Gate 2, 2026-12-24)* **Caveat, no change of the rule: "quiet" counts agent scopes and the load before a run, nothing else.** In the
paused CPU baseline (`evidence/gate2/t16/2026-12-23_cpu_baseline_paused/`, 15 / 15 rows quiet) `agentctl status` lists a process outside every agent scope,
`other_project.py job_o`, at 107 % of a thread in the sample after 8 threads rep 1 and at 110 % after 16 threads rep 3, and `other_project.py job_q`
at 106 % before 32 threads rep 2 (also before P4's output pass, which gives no rate). Two rows end at a high load, `loadavg_after` 13.35 (1 thread,
rep 3) and 8.82 (8 threads, rep 2), after 3.80 and 3.96 before. No sample at those two rows' ends shows the process, and the cause of the two loads
is not established. The rows stand as quiet by the rule as written.

**Ruling K-32 (2026-12-24, for runs after that date; it follows K-31 above, and the Gate 0 ledger's rulings of the same two numbers are others).**
Busy processes that `agentctl status` lists **outside** the agent slices (over 50 % of a thread, averaged over their life) count as competitors, on a
running and on a paused host alike. Not counted are the run's own processes, by pid, and a named standing list: the database standby container of K-31
and labhost's `ffmpeg` video capture. The list stands in one place, `sw/cpu_baseline.sh` (`STANDING_SCOPES`, `STANDING_PROCS`), which
`sw/km_session.py` calls. An `(agentctl status failed…)` line anywhere in a sample makes it unparseable, so the row is not quiet.
**It is not applied backwards:** every committed row keeps the `quiet` value it was recorded with, and `sw/km_report.py` reads that value only.
Limits: `agentctl` lists this user's processes only, and a short burst of a long-lived process stays under its 50 % average.
From the same date the stored status text has the host part of every URL replaced by `<host>`.

Both rules apply alike to every CPU repetition and to every FPGA pass. A row with any pass or repetition that
fails the rule is published only as **provisional**, with its measured loads beside it, and is never the denominator
of a published comparison (the CPU rows of 2026-11-27 at 1 / 8 / 16 threads, load 32–43 from `runs.csv`, are such rows:
`docs/comparators.md`, "Our Kraken 2 rows"). The threshold 4.0 is the controller's number; the owner may change it.

*(Gate 3, 2026-12-25)* **Tool change, no change of the rule.** `sw/km_report.py` used to refuse a session with any row that is not quiet. It now does what the
paragraph above says: it prints that row's configuration as **provisional**, with the loads before its passes, and refuses it as a side of a comparison. The change was made after session P6,
whose single-end `zymo_mock` row has two such passes; P6's other three configurations are quiet in every pass.

**A frozen repetition voids the run.** As one invalid pass voids an FPGA session, one repetition that fails the
heartbeat (`freeze`) voids the **whole CPU baseline run**: no row of it is quoted, and it is re-run whole into a new
evidence directory.

**Priority (ruling K-29).** Every run on labhost, every FPGA session and every CPU baseline run, runs at `nice 19` by the
owner's rule for its hosts. Its nice value is recorded: in the session's
sidecar or the baseline's `host.txt`, and in a `nice` column of both CSV schemas. A row taken on a quiet host is publishable at nice 19. The quiet rule allows a load of at most 4.0, so at
most about 4 runnable competitors share labhost's 48 hardware threads. At 1, 8, 16 and 32 oracle threads at least 12
CPUs are idle, so a nice-19 thread finds an idle CPU: its wake-up latency and its share are set by the competitors'
load, not by its priority.

**Residual bias at 48 threads (derived, an estimate).** At 48 oracle threads on 48 hardware threads no CPU is idle, so
each nice-0 competitor shares a CPU with one oracle thread.
- *Basis:* the CFS weights are 1024 (nice 0) and 15 (nice 19). The oracle's threads pull work from one shared input,
  so its rate follows the CPU time it gets.
- *Per competitor:* at nice 19 the competitor takes 1024 ÷ (1024 + 15) = 98.6 % of that CPU, against 50 % if the
  oracle ran at nice 0.
- *Against an idle host:* k competitors cost the oracle 0.986 k ÷ 48 of its CPU time.
- *Against a nice-0 run under the same load:* (0.986 − 0.5) k ÷ 48 = 1.0 % per competitor.
- *At labhost's standing load:* about 1.5 runnable threads outside the agent slices (ffmpeg 0.83, video_service 0.65, read in
  `task-7-rereview-2.md`). That gives about 3.1 % against an idle host and 1.5 % against nice 0.
- *Bound:* at the rule's limit, k = 4, at most 8.2 % and 4.1 %. Hyper-threading siblings and load spikes during the
  run are not modelled, and the quiet rule samples the load only before a repetition.

The bias lengthens `oracle_s`, so it lowers the CPU figure, in the FPGA's favour. It is stated beside every 48-thread
CPU row, with the row's measured load and its nice value.

| FPGA figure | CPU figure | Why | Caveat stated beside it |
|---|---|---|---|
| **end-to-end rate** (headline) | `sequences ÷ oracle_s`, 48 threads (thread curve beside) | the same boundary: both start with the index in memory and include reading and parsing the FASTQ from `/dev/shm`, classifying and writing to `/dev/null` | the oracle formats all five columns, column 5 (`AddHitlistString`, §8) included; the timed FPGA run prints columns 1–4. The FPGA host tool's thread count is stated |
| **engine rate** | none with its boundary | Kraken 2 has no timer around its lookups | a ratio to `oracle_s`, if shown, is labelled "kernel against the whole CPU classifier", never "speed-up" |
| table load + end-to-end (**derived**) | `wall_s` | both include bringing the table into the memory that classifies | `wall_s` also holds process start and the taxonomy load; the FPGA sum leaves out the readback check. *(Gate 2, 2026-12-24)* It also leaves out the loader's preparation, 46.4 s on the main index (`prepare_s`: `km_load.load_full` reads the table twice before the first DMA), and the host tool's start-up. **It is therefore no cold run**; preparation + load + end to end is about 54.4 s (**derived**), against 8.58 s |

**Units.** Kraken 2 counts a pair as **one** sequence (`classify.cc:588`) and its `Mbp/m` counts both mates
(`classify.cc:622-624`): pairs/s = Kseq/m × 1,000 ÷ 60. The MetaCache-GPU and Kraken 2 papers count **each mate** as a
read (`docs/comparators.md`, "Unit warning"): mates/min = 2 × pairs/s × 60. Worked (**derived** from
`docs/comparators.md`): MetaCache-GPU, 8 GPUs, KAL_D, 435 M reads/min = 217.5 M pairs/min = 3.625 M pairs/s; the Kraken 2
paper's "over 93 million reads per minute" (16 threads, most naturally read as mates) = 46.5 M pairs/min = 0.775 M
pairs/s. A pairs figure never stands beside a mates figure without the conversion written out; single-read comparators
(HiSeq, MiSeq) stand only beside single-end figures; published figures are context, never the denominator.

## Run protocol

On labhost, under the lab's hard rules (board lock via `board_tools/sw/board_lock.py`; reprogramming only through
`board_tools/sw/program_fpga.sh`; plain `pread`/`pwrite` on XDMA devices, 32 B-aligned host-to-card buffers; no DMA
before CALIB; an empty or unexplained tool result explained before anything else touches the card) and the lab's card
checkout rules (`cardctl --help`).

0. **Preconditions:** the model-versus-oracle proof committed for the index and cut; the five sets pass in Verilator;
   `MIG_DQTERM` passed; for a measurement session, a vector-set session of the same bitstream has passed (step 4V).
1. `cardctl status`, then `cardctl checkout pcie --project kmer` with purpose, end time, session link, `--image` and
   `--restore`; every tool that talks to the card runs under the card's lock (`cardctl exec pcie --project kmer …`).
   One checkout may hold several sessions; each runs steps 2–6 with its own programming.
2. `program_fpga.sh --expect-sha256 <sha256> <bit>` (remove → JTAG → rescan); record sha256 and UTC time. Read MAGIC,
   VERSION, CALIB; abort unless CALIB = 0xF. Read the MIG calibration over JTAG into the run directory. Measure f_aclk.

Then **either** a vector-set session (3V–4V) **or** a measurement session (3M–4M), never both in one session:

3V. **Vector-set session.** No main-table load.
4V. For each set, and each database of the set in turn: load its sparse images and check them (the vector-set load of
   "Table load and readback": exactly the written lines read back), write its layout CSRs, run its cases twice without
   reprogramming, check both runs ("Vector sets"); re-read the written lines after each run. Then the next database.

3M. **Measurement session.** Load and check the main table once: the full image, whole-slice readback ("Table load
   and readback"). Nothing else is loaded in this session.
4M. Each measured configuration of the cut on that table (read set, cut, paired or single-end): **three passes** without reprogramming
   (the CHARTER's two, plus one for a median). Before each pass: the settle rule, then the 1-minute load average and
   `agentctl status` (the quiet-host rule; the status lines are recorded, they are not the freeze detector). During
   each pass: the heartbeat ("A run is invalid", `freeze`). Engine rate: write the resident batch, check CALIB, GO,
   poll for completion every ≤ 1 ms with a timeout, read every counter and the records, check. End-to-end: check CALIB, run the
   host tool, then check. After each pass: `agentctl status` again, the resident batch region read back (resident passes), the
   whole-table readback and CALIB. No host DMA between GO and completion of a resident batch. Once per measurement session: the
   output pass ("Definitions"). No vector set runs in a measurement session.
6. Write the rows and sidecars; f_aclk again; the identity and kernel-log checks below at the session's end;
   `cardctl release pcie --project kmer --left "…"` as soon as done.

Priority: the session runs at `nice 19` like every run on labhost ("Priority (ruling K-29)" in "The CPU comparison"), and
its nice value is recorded in the sidecar and the `nice` column. The `freeze` tolerances hold for a nice-19 poller and
sampler on a quiet host. With at most about 4 runnable competitors and a session of a few threads, more than 40 of
labhost's 48 hardware threads are idle. A waking nice-19 thread is placed on an idle CPU and runs at once: its wake-up
latency is that of an idle CPU, microseconds, not a function of its priority. That is far inside the resident rule's
10 ms and the heartbeat's 1 s. On a host that is not quiet the rows are provisional anyway, and a poller delayed past
10 ms voids the session, which is the safe direction.

**Session start** is the moment, recorded in UTC and `CLOCK_MONOTONIC`, when step 2's programming and rescan have
completed and the XDMA driver is bound to the endpoint. The remove and probe kernel lines of the session's own
programming come before it and are expected. At the session's start and at its end, the host records the host's
`boot_id` (`/proc/sys/kernel/random/boot_id`), MAGIC and VERSION, `UPTIME` with the host time it was read at, and
`GO_COUNT`; at the end also the `cardctl history pcie` lines and the kernel log (`journalctl -k`) since the session's
start. The bitstream sha256 is the host's record of what `program_fpga.sh --expect-sha256` programmed; nothing reads a
sha256 from the card, so MAGIC and VERSION are the card's readable proxies for it.

**A run is invalid** when any check fails, and one invalid pass voids its whole session ("How a figure is formed"):

| Check | Fails when |
|---|---|
| `call` | any CALL record differs from the model's |
| `overrun` / `malformed` | `OVERRUN` ≠ 0 / `MALFORMED` ≠ 0, or a record carries the flag |
| `oversize` | *(Gate 2, 2026-12-21)* `OVERSIZE` ≠ 0, or a record carries the flag |
| `status` | *(Gate 2, 2026-12-21)* any of `FRAMING_ERR`, `TAXON_ERR`, `DEPTH_ERR`, `BUSY_ERR`, `READ_ERR`, `CFG_ERR`, `CALIB_ERR` set |
| `buffer` | *(Gate 2, 2026-12-21)* any `km_buf` sticky bit set (`KB_STATUS`: `DB_ERR`, `BATCH_ERR`, `AXI_ERR`, `WR_LAG`, `CTRL_ERR`; `docs/rtl.md` §13.2), or `KB_IN_WR` ≠ `KB_IN_HEAD` at the end of a batch's input |
| `aborted` | *(Gate 2, 2026-12-21)* an `ABORT` was written after the session's first GO |
| `framing` | `FRAGS_IN`, `CALLS_OUT` or the record count ≠ N; a `read_index` out of order; a TRACE/END framing error |
| `counts` | `BASES`, `LOOKUPS[c]` or `LINES[c]` ≠ expected |
| `readback` | a table readback after the load or after the run differs from the image (measurement session: whole slices; vector-set session: exactly the lines its sparse image wrote) |
| `calib` | CALIB ≠ 0xF before the load, before GO or after the run. *(Gate 2, 2026-12-24)* Read before and after each stream pass; at every GO inside it the card refuses by itself and `km_host` finds the refusal in `GO_COUNT` (check `host`): "Identity of a run" |
| `clock` | f_aclk or f_eng (from `ENG_CLK`) outside 1 %. *(Gate 2, 2026-12-21)* f_aclk only: the engine runs on aclk and `ENG_CLK` is not built (open item 17) |
| `bitstream` | sha256 not the one named, or programmed without `--expect-sha256` |
| `host` | a host tool error, nonzero exit or timeout; an empty or unexplained result |
| `dma` | host DMA during a resident batch |
| `oracle` | no committed model-versus-oracle proof for the index and cut (recorded, never published) |
| `model` | `batch.model_identity()` of the model that computed the expected values differs from the identity recorded with the model-versus-oracle proof for that index and cut (Step 4: `0fe48014b544be9d94cbeb983069966dfa16498019b8eff29610ffa94037c589`, the six modules at 6316e1f8, `evidence/gate0/model_vs_oracle/model_identity_2026-11-27/model_identity.txt`) |
| `layout` | `layout_py_blob` (the git blob id of `ref/kmer/layout.py`, on which the channel expectations of `counts` rest) differs from the blob the committed vector sets were generated with (`79d05ad0…`, unchanged since f11a69f7) |
| `resident` | the resident batch region read back after a resident pass differs from what was written |
| `output` | the session's output pass differs from the oracle's output on the same input |
| `identity` | between the session's start and end (hbm_sweep's continuity rule, `cores/hbm_sweep/sw/hs_run.py` `continuity()`): the host `boot_id` changed; or MAGIC or VERSION changed; or `UPTIME` is not where the start reading and the host clock put it, within 1 s absolute: abs(UPTIME_end − (UPTIME_start + f_aclk × (t_end − t_start))) > 1 s × f_aclk (a reconfiguration or a PCIe reset restarts it); or `GO_COUNT_end − GO_COUNT_start` is not exactly the number of GO writes the session made (a foreign GO or a restart); or `cardctl history pcie` shows, between start and end, a checkout, takeover or release by a project other than kmer, or an `exec` line of kmer's own whose command contains `program_fpga.sh`. *(Gate 2, 2026-12-21)* `GO_COUNT` counts accepted GOs: its difference must equal the number of the session's GOs that were accepted (a GO refused for `BUSY` or CALIB is not counted, and sets `BUSY_ERR` or `CALIB_ERR`, check `status`) |
| `freeze` | **heartbeat (primary, FPGA and CPU side alike):** a sampler inside the run's own `agentctl` scope writes a timestamp of a monotonic clock (`CLOCK_MONOTONIC`, or `CLOCK_BOOTTIME` as `/proc/uptime` gives it: the two differ only across a suspend) every 100 ms during every pass and every repetition, from before t0 (or before the oracle starts) to after t1, into a file on a local tmpfs (`/dev/shm`) that is copied to the evidence directory after the pass, and any gap > 1 s between two timestamps fails the pass. The file is never written on NFS: a sampler appending to NFS showed a false 1.02 s gap (`evidence/gate0/cpu_baseline/followup_tiny_20261127T0447Z/`). **Second checks:** on a resident pass, host time T_h (from just before the GO write to the poll that saw completion) and engine time T_e = `ENG_CYC` ÷ f_eng must satisfy −0.1 ms ≤ T_h − T_e ≤ 10 ms + 0.001 × T_e; on a stream pass, T_e ≤ t1 − t0, and the transfer-stamp rule below. The `agentctl status` samples are recorded beside the row; they are not a detector |
| `kernel` | a new kernel-log line between the session's start (after the session's own programming, rescan and driver bind, "Session start" above) and its end that names XDMA (`xdma`), `BUG:` or `Oops` (excerpt in the sidecar). AER is not observable on labhost: it boots with `pci=noaer` (`/proc/cmdline`, read 2026-11-27), so no AER line can appear and none is looked for. *(2026-12-24, for sessions after that date)* Lines with `AER`, `PCIe Bus Error` or `Link Down` count too: they cost nothing where none can appear, and the boot options may change |

**Why the heartbeat, and its limit.** A frozen scope stops its own heartbeat, so the gap shows the whole freeze,
including the head and tail of a stream pass and a whole CPU repetition; a host that stalls a 100 ms sleeper for 1 s
is not quiet either. The `agentctl status` samples cannot be the detector: a sampler inside the frozen slice samples
only after the resume, and `agentctl` keeps no record of a pause once it is thawed. **Detection limit:** a freeze
or stall of ≤ 1 s can pass. Pauses are set by hand (the lab's working rules, "Pausing agent work"), so assume at most one
undetected stall in a session. It lengthens one pass by δ < 1 s. Let the three honest pass times be a ≤ b ≤ c. Adding
δ to one of them moves the median time from b by at most min(δ, c − b): the median never leaves [b, c]. So one
undetected stall cannot move a median of three by more than the spread between the middle and the slowest honest
pass. Two stalls in two passes could move it by up to 1 s. For the headline cut that is large: 8,000,000 pairs at the
predicted 45.5–51.4 M pairs/s end-to-end take T = 0.156–0.176 s (**derived**, a prediction), so 1 s is more than five
times T. For so short a pass the heartbeat alone is weak, and the second checks bound the error: the resident rule at
10 ms, and the transfer-stamp rule at about 14 ms between the completions of full transfers (below). The head of a
stream pass (t0 to the first completion) and its tail (the last completion to t1: the last partial transfer, the
drain, the ESCALATE handling, closing the output) are watched only by the heartbeat, so a stall of up to 1 s there
passes every check. Such a stall lengthens t1 − t0 and lowers the FPGA figure: the cautious direction. For a CPU repetition of the 16-thread provisional row
(`oracle_s` median 15.276 s), 1 s is 6.5 % of T; the 48-thread `oracle_s` is not measured yet.
*(Gate 2, 2026-12-24)* Now measured on a quiet host (**lab**, `evidence/gate2/t16/2026-12-23_cpu_baseline_paused/runs.csv`): median 8.095 s at 48
threads and 7.351 s at 16, so 1 s is 12 % and 14 % of T (**derived**). The headline passes took T = 0.293–0.398 s (**silicon**).

**Resident tolerance.** On a resident pass the legitimate excess of T_h over T_e is the GO write, the feeder's first
fetch, the last write responses and the done flag's crossing (microseconds), the poll interval (≤ 1 ms) and the
poller's scheduling delay on a busy host (milliseconds). 10 ms is ten poll intervals, and 0.001 × T_e is far above
the f_eng measurement error (< 10^-5, "Clocks").

**Transfer-stamp rule (stream passes, second check).** A stamp at the end of every batch of fragments would give
bimodal gaps whenever the host path writes in larger chunks than the stamp unit (for example a DDR4 ring written in
64 MB `pwrite`s: many stamps a few µs apart, then one gap the length of a whole transfer). The median would be about
0, and the rule would fail every honest pass. So the stamp is taken at the **completion of each host-to-card
transfer**, and the host tool sends the fragments in transfers of equal size U ≤ 65,536 fragments (the last may be
shorter; Gate 1 requirement, open item 10). Each gap between consecutive completions of full-size transfers then
covers the same work. The rule: the largest such gap ≤ 4 × their median gap + 10 ms. It detects an extra delay f
only when f > 3g + 10 ms, with g = U ÷ rate. At U = 65,536 and the predicted 51.4 M pairs/s, g = 1.3 ms, so delays
of about 14 ms and more are caught (**derived**, a prediction). At slower rates g grows, the rule weakens, and the
heartbeat is the bound. If Gate 1 chooses a transport without equal transfers, this rule is restated before any
run.

*(Gate 2, 2026-12-21)* **Restated for the Gate 2 transport; this replaces U ≤ 65,536 fragments above and in open item
10.** The host-to-card transfers are equal chunks of U = 524,288 B (512 KiB); a shorter one carries a remainder. The
stamp is taken at the completion of each. A gap counts only between consecutive completions, both of full-size
transfers, inside one batch (a pair spanning a batch boundary or a short transfer is excluded). The largest such gap
must be ≤ 4 × the median such gap + 10 ms. Equal bytes are not exactly equal fragments (read lengths vary). With
g = U ÷ input rate, g = 91 µs at 51.4 M pairs/s × 112 B = 5.76 GB/s (**derived**, a prediction), so an extra delay of
about 10.3 ms or more is caught.

*(2026-12-24, for sessions after that date)* **U is the session's `--chunk`:** 524,288 B (the default, as in every session until
then) or 1,048,576 B, half the card's input ring and the most `km_host` takes. It is one value for all passes of a session, is
in every row (`chunk`) and in `session.json`, and a pass whose `km_host` stamps name another value fails `host`. The rule is
otherwise unchanged. A transfer of any other size is a short one and is not judged. At U = 1 MiB g is up to twice as large, so
the bound rises by at most 3 × the added g: at the 2.3–3.2 GB/s measured in the Gate 2 feed, from about 10.5–10.7 ms to about 11.0–11.4 ms
(**derived**). A figure names its U; passes with different U are different configurations and are never pooled.
`counters.json` of each pass also has, for each transfer, the writer thread's time by phase (waiting for packed data, reading IN_TAIL,
waiting for ring space, `pwrite`, copy at the ring's end, doorbell, bookkeeping) and the start, time and size of every
card-to-host read (`sw/host/ring.h`). They explain a rate; no check judges them, but for the count of writes below.

*(2026-12-24, for sessions after that date)* **A transfer ends at the input ring's end (`--ring-cut on`, the default).** Until then a transfer
that crossed it was written in two pieces with a copy between them; `--ring-cut off` still does that. With the cut a batch
has at most one transfer shorter than U besides its last one. The stamp rule needs no other wording for it: such a transfer is
not full, so the gap before it and the gap after it are not judged, and the rest are. What is not judged is at most two gaps in each batch (after the
first cut the batch's transfers lie on whole multiples of U in the ring), and the heartbeat covers them. `ring_cut` is one value for a session, in every row
and in `session.json`; `off` and `on` are different configurations. With `on`, a pass whose `km_host` made more writes than transfers fails `host`.

A cut whose sha256 differs from the baseline's leaves the run valid but **not comparable** (`comparable = 0`). A row
that fails the quiet-host rule stays valid and is marked provisional (`quiet = 0`).

*(2026-12-24, for sessions after that date)* **The loader's preparation may come from a cache** (`sw/km_load.py`, `--prep-cache use`, the
default; `verify`; `off`). What is kept is the longest run, from which the layout follows, and the sha256 of the four slices, under the
sha256 of `hash.k2d`, `opts.k2d` and `taxo.k2d` and the git blobs of `ref/kmer/layout.py`, `ref/kmer/k2db.py` and `sw/km_load.py`.

| When | What is checked | Finds |
|---|---|---|
| every load, before the first DMA | the key: the three files are hashed in this session, while they are staged, and the code's blobs at import | another index, a rebuilt or changed one, other layout code |
| every load, before the first DMA | device, inode, size and mtime of the staged files, as when they were hashed | a file replaced or written after it was hashed |
| every load, before the first DMA | the entry's own sha256 over all its fields; line counts against `Layout`; the named run is in the table with an empty cell at both ends | a damaged or misplaced entry |
| every load, after it | the whole-table readback (check `readback`): sha256 of the bytes on the card = the kept sha256, and the bytes equal the source's | everything else that makes the kept values those of other bytes |
| `--prep-cache verify` | the preparation made anew and compared; a difference voids the session (`layout`) before the first DMA | an entry that this same code once computed wrongly |

An entry that fails a check before the DMA is not used: the table is prepared in full and the session's log and `load.prepare_note` say why.
**Why the readback is enough for a measured session.** The four slices hold every cell of the table. If their sha256 on the card are the
kept ones, the cells are those from which the entry was made, and the longest run is a function of the cells and of code that the key names. What
is left is a wrong computation by that code, which an uncached load would carry as well. A readback is made after every load, before the
first GO, and again after every pass; no command leaves it out.
**Outside a session** `km_load.load_full` may remember the files' sha256 by path, device, inode, size, mtime_ns and ctime_ns
(`load.identity` = `remembered`). That does not see content that changed under an unchanged `stat()`, for example media corruption. A measured or
published session never uses it: it hashes the three files in the session (`load.identity` = `given`) and reads the whole table back.
**What a figure says.** `load.prepared` is `full`, `cached` or `verified`. The uncached preparation is a single pass on threads (before: two
passes, one of them on one thread); a `prepare_s` from before this change is not comparable with one after it. A cold-run figure states whether its
preparation was cached; a cached one is not the first run on an index, and leaves out the hashing of the files, which this driver does while staging.

## CSV schema

`cores/kmer/evidence/<gate>/<date>_<name>/runs.csv` (`gate1` sim, `gate2` silicon), one row per pass, one directory per
session, never overwritten; one JSON sidecar per row with every raw counter and `failed_checks`, from which every
derived column can be recomputed.

| column | meaning |
|---|---|
| `session_id`, `run_id`, `pass`, `label` | session id; configuration id; pass 1–3; `silicon` or `sim` |
| `host`, `utc`, `git` | host, UTC start (ISO 8601), `git rev-parse HEAD` |
| `card`, `bitstream_sha256`, `programmed_utc`, `version_csr`, `calib_before`, `calib_after` | `CARD0`; run identity (above) |
| `model_identity`, `layout_py_blob` | `batch.model_identity()`; the git blob id of `ref/kmer/layout.py` (the channel expectations) |
| `f_aclk_hz`, `f_eng_hz`, `vote_engines`, `lookups_in_flight` | measured clocks; build configuration |
| `index`, `hash_k2d_sha256`, `image_sha256_c0`…`c3` | table identity |
| `read_set`, `cut`, `reads_sha256`, `paired`, `mode`, `trace` | e.g. `hmp_mock`, `first_8000000`; `resident` or `stream`; TRACE on |
| `fragments`, `bases`, `kmers`, `hit_groups` | N and the sums above |
| `lookups_c0`…`c3`, `lines_c0`…`c3`, `other_lines_c0`…`c3`, `eng_cyc`, `in_starve`, `out_stall` | hardware counters |
| `probe_ovr_c0`…`c3`, `probe_hwm_c0`…`c3`, `ar_stall_c0`…`c3`, `inflight_c0`…`c3` | *(Gate 2, 2026-12-21)* the per-channel counters `PROBE_OVR`, `PROBE_HWM`, `AR_STALL`, `INFLIGHT` |
| `batch_frags`, `batches` | *(Gate 2, 2026-12-21)* fragments per batch (any may be shorter: "Batches"); GO batches in the pass |
| `batch_ramp`, `io_threads`, `reader` | *(Gate 2, 2026-12-21)* the sizes of the first batches (empty: no ramp); the host tool's transfer threads, beside the `host_threads` workers; its FASTQ reader, `fast` or `exact` (a pass that used `exact` gives no rate) |
| `chunk` | *(for sessions after 2026-12-24; earlier files do not have the column: 524288)* bytes of a full host-to-card transfer, the U of the transfer-stamp rule; empty where `km_host` did not run |
| `ring_cut` | *(for sessions after 2026-12-24; earlier files do not have the column: 0)* 1: no transfer crosses the input ring's end; 0: one that does takes two writes |
| `engine_seq_per_s`, `engine_bases_per_s` | resident rows (empty on stream rows); a "seq" is Kraken 2's sequence: a pair when `paired` = 1, a read when 0, and a quoted figure says pairs/s or reads/s |
| `e2e_s`, `e2e_seq_per_s`, `e2e_bases_per_s`, `host_threads` | stream rows (empty on resident rows); same unit rule |
| `loadavg_before`, `loadavg_after`, `agentctl_before`, `agentctl_after`, `quiet` | labhost's 1-minute load average; the `agentctl status` lines; 1 when the quiet-host rule held |
| `nice`, `waited_s` | the run's nice value (19 by the lab rule, "Priority (ruling K-29)"); the seconds the settle rule waited before the pass |
| `max_heartbeat_gap_s`, `host_minus_engine_s`, `max_stamp_gap_s`, `median_stamp_gap_s` | the `freeze` check's quantities (every pass; resident; stream) |
| `boot_id`, `uptime_start`, `uptime_end`, `go_count_start`, `go_count_end`, `session_start_utc` | the `identity` and `kernel` checks' readings |
| `resident_readback_ok`, `output_ok`, `kernel_lines` | the `resident`, `output` and `kernel` checks (the last: count of matching lines; excerpt in the sidecar) |
| `escalated`, `overrun`, `malformed`, `classified`, `unclassified` | counts as defined above |
| `call_mismatches`, `mismatch_channels` | records differing from the model; the channels they are attributed to |
| `load_s`, `readback_s`, `readback_ok` | the session's load time; this pass's readback |
| `comparable`, `valid`, `failed_checks` | 1 / 0; 1 / 0; check names |

## Expectations before RTL (predictions, not results)

Quoted from §11 and `evidence/gate0/sizing/sizing.txt` so that Gate 2 can be set against them. The statistics are
**model** figures on the 1,000,000-pair cuts (the model has since been proved byte-identical to the oracle with no
change, so they stand as computed); every rate is **derived** and, on the main index, a **prediction** (hbm_sweep's **silicon** 321.6 M random 64 B lines/s over four channels at a 256 MiB working
set, extrapolated to the 3.725 GiB slice; engine clock 250 MHz assumed).

| Main index unless named | `hmp_mock` | `zymo_mock` |
|---|---|---|
| lookups per pair (per read single-end), **model** | 6.102 (3.060) | 8.582 (4.292) |
| lines per lookup at BURST 1, **model** | 1.0250 | 1.0296 |
| engine rate, pairs/s (bases/s), **prediction** | 51.4 M (10.4 G) | 36.4 M (9.3 G) |
| engine rate, single-end reads/s, **prediction** | 102.7 M | 73.0 M |
| end-to-end rate, pairs/s, **prediction** (lz4's host-to-card rate; kmer's path unmeasured) | 45.5–51.4 M | 36.4 M |
| escalated fraction at `T_MAX` 8, pairs, **model** | 0 % | 0.0002 % |
| small index engine rate, pairs/s, **derived** | 5.4 M | 3.9 M |

The predictions leave out the DDR4 traffic of the reads and the CALL records, which resident mode (and a host path
that writes the reads into DDR4) adds to the lookup channels: 112 + 16 B = 2 lines per `hmp_mock` pair against
6.102 × 1.0250 = 6.25 random lines. If the two simply add, a sequential line at hbm_sweep's 17.874 GB/s per channel
(figure 6, **silicon**, as `docs/arch.md` §11 quotes it) takes 64 B ÷ 17.874 GB/s = 3.58 ns against
1 ÷ 80.41 M = 12.44 ns for a random one (§11), and channel time grows by 2 × 3.58 ÷ (6.25 × 12.44) = 9.2 %
(**derived**, an estimate on that assumption); `OTHER_LINES` measures it. Nothing here is a result of this core.
*(Gate 2, 2026-12-21)* The stream path does not write the reads or the records into DDR4 (open item 5), so this added
traffic applies to resident mode only.

*(Gate 2, 2026-12-24)* **Measured** (**silicon**, 32 host threads, medians of three; `docs/arch.md` §11 has the comparison): end to end 21.8 M
(`hmp_mock`, 8 M pairs) and 12.6 M pairs/s (`zymo_mock`), single-end 27.1 M and 23.2 M reads/s, all limited by the host feed: on the 8 M cut by the transfer to the card, not by parsing (`km_host`'s stamps, `figures.md`). The
main-index engine rates above are therefore neither confirmed nor refuted. The small index reached 5.28 M pairs/s in the engine
window against 5.4 M. Lookups per fragment and lines per lookup are the model's exactly (check `counts`).

## Open items carried to Gate 1

Parts of this document that wait for a Gate 1 choice (§12), each restated when it is made:

1. **Lookups in flight** (§12 item 14 (i); proposal 128, minimum 96): named in every figure; an occupancy counter, if
   added, joins the counter table.
   *Settled by Gate 1 (2026-12-17):* 64 probe contexts per channel (`KCTX`) and 32 tags per lane (`TAGS`), up to 512
   lookups in flight over the 16 lanes (ruling G1-11), left unchanged by the throughput simulation (Task 13): a
   channel held a mean of 43–59 lookups and sat at the 64-context cap on 17–52 % of cycles, engine-wide at most 433 of
   512 (**sim**, P 3 runs, `evidence/gate1/t13/README.md`), so neither limit binds. Every figure names NL 16, KCTX 64,
   TAGS 32. The occupancy counter built is `PROBE_HWM[c]` (`docs/rtl.md` §2.3): a diagnostic high-water mark of the
   contexts in use per channel, cleared by GO, not a histogram; Gate 2 adds it to the counter table above as
   "reported" (with `PROBE_OVR[c]`) when it writes the CSV columns.
2. **The per-line check value** (§12 item 14 (ii)): it would leave 44,966,140 B per channel, i.e. 351,297 `hmp_mock`
   pairs with their records (÷ 128 B, **derived**), so the 8,000,000-pair cut could not be resident in one batch; the
   engine-rate run would need batches or a replay, defined here then, and its check-failure count would join the
   invalidation table.
3. **Counter placement and clocks:** where the two ports sit, whether in one clock (else the `UPTIME` method), the
   engine clock itself.
   *Settled by Gate 1 (2026-12-17):* by ruling G1-1 km_top, the probes included, is one clock domain `clk`, the shell's
   aclk (250 MHz target). The fragment input port is km_top's `s_axis` and the CALL output port its `m_axis` (ruling
   G1-10); `ENG_CYC`, `IN_STARVE`, `OUT_STALL` and the other counters are kept in `km_csr` on that clock
   (`docs/rtl.md` §2.3, which defines t_start / t_stop at the handshakes of the beats holding fragment 0's header and
   the last byte of CALL N − 1). Both ports are in one clock, so the `UPTIME` latch method above is not needed and
   f_eng = f_aclk ("Clocks"). Checked in simulation: the directed `late_tlast` case compares `ENG_CYC` / `IN_STARVE` /
   `OUT_STALL` with an independent monitor's window (**sim**, `evidence/gate1/t10/sim_top_dir_late_tlast.log`). Left to
   Gate 2: how the probes reach the MIGs' `ui_clk` (an owner question, `docs/rtl.md` §12; with option (b) `LOOKUPS[c]` /
   `LINES[c]` would be counted in `ui_clk` and cross once), and whether the full design with the shell keeps 4.000 ns:
   km_top alone meets it (**post-route OOC**, `out_ooc_top_07`, WNS +0.037 ns, 252.3 MHz; best roll +0.089 ns;
   `evidence/gate1/README.md`), with a thin margin.
   *(Gate 2, 2026-12-21)* The owner chose option (a) (`docs/rtl.md` §12): all kmer logic stays on aclk and the
   SmartConnects' converters cross to `ui_clk`, so every counter stays on aclk. Whether the full design keeps 4.000 ns is
   still open until the shell build.
   *Settled (Gate 2, 2026-12-24):* it does, WNS +0.021 ns over the whole design (a MIG clock) and +0.026 ns on the engine clock (**post-route**, build002_r_Explore, `evidence/gate2/t12b/build002/`).
4. **TRACE mode's cost** (§12 items 6, 12): whether TRACE runs at the engine rate within the card-to-host rate; until
   shown, timed runs are CALL mode and column 5 is the stated caveat of the CPU pairing, with the output pass's
   TRACE-mode end-to-end time reported beside the headline as its measured cost.
   *Settled by Gate 1 (2026-12-17), as a design choice:* TRACE is not a timed mode (ruling G1-4). It is the CSR bit
   `TRACE_EN` on the same output stream as the CALL records; the record merger `km_rec` moves one 64-bit word per cycle
   (a CALL in 2 cycles, each TRACE / END record in 1), so TRACE may run below the engine rate. Timed runs stay in CALL
   mode as written above, and the full-chain testbench checks every set with TRACE on and off, bit-exact (**sim**,
   `evidence/gate1/t10/sets.log`). Not measured in Gate 1: TRACE-mode throughput (the throughput simulation ran
   TRACE 0 only, Task 13 minor M4); its cost stays the output pass's measured time in Gate 2.
   *Measured (Gate 2, 2026-12-24):* 1.217 s end to end for the 8 M cut and 0.215 s for the small-index 1 M cut (**silicon**, one pass each, not a
   median), against timed medians of 0.367 s and 0.209 s. On the 8 M pass the output was stalled for 58 % of the window.
5. **The host path:** XDMA memory-mapped into a DDR4 ring (lz4's path, from which §11's bounds come) or AXI-Stream into
   the engines (the lab's regex100g XDMA facts), which decides whether a stream run adds DDR4 traffic; the host
   tool's threads and language, on which the headline depends.
   *Settled (Gate 2, 2026-12-21):* XDMA **memory-mapped** (ruling G2-1) into **on-chip** input and output rings
   addressed with doorbells (`km_buf`, G2-2; `docs/rtl.md` §13), not a DDR4 ring and not AXI-Stream DMA, so a stream run
   adds no DDR4 traffic. The host tool of the timed runs is **native, multi-threaded** (C++17, `km_host`), and the
   headline is **reported as measured** (G2-8). Its thread count is stated with each figure; the number of threads for
   the quoted runs is not yet chosen (`PLAN_GATE2.md` O4).
   *(Gate 2, 2026-12-24)* The quoted runs use **32** worker threads and 2 transfer threads (`host_threads`, `io_threads`).
6. **Replay of a resident batch**, if added: how every pass's records are checked.
   *Dropped (Gate 2, 2026-12-21):* the 8,000,000-pair cut fits the resident region in one batch ("Datasets and
   indexes"), so no replay is added.
7. **The vote's cycle model and engine count** (§12 item 14 (iii)): named in every figure.
   *Settled by Gate 1 (2026-12-17):* **NV = 8 vote engines** at parent-RAM read latency P = 4 (rulings G1-11/T13-nv8,
   T12-fix2), from simulated cycles, not the cycle model: 23.99 cycles per vote on the `real` set (`tb_km_vote`) and
   20.0–20.7 busy cycles per vote in the full chain on the 10,000-pair samples; at NV 4 the vote binds `hmp_mock`
   (44.31 M pairs/s, 86.2 % of 51.4 M), at NV 8 memory binds (49.79 M, 96.9 %; `zymo_mock` 33.29 M, 91.4 %, at timing fix 4) (**sim**,
   250 MHz assumed, host path excluded; `docs/arch.md` §11 "Vote engines", `evidence/gate1/t13/README.md`). Every
   figure names NV 8 and P 4. Single-end at 102.7 M reads/s is not settled (arch §11).
   *Settled in simulation (Gate 2, 2026-12-24; ruling G2-6, branch NV-A):* NV 8 stays. Single-end takes 11.25 (`hmp_mock`) and 15.24
   (`zymo_mock`) cycles per vote; the engine reaches 99.76 M and 67.99 M reads/s, and NV 16 gives no gain (**sim**, 250 MHz assumed, host path
   excluded, `evidence/gate2/single_end/`). The input parser's ceiling is 100.0 M reads/s, so 102.7 M is out of reach whatever NV is. Silicon does not
   test this: the host feeds 27.1 M reads/s end to end.
8. **The full-image writer and the layout and taxonomy CSRs** (§9): steps 1 and 3 of the table load.
   *Settled (Gate 2, 2026-12-24):* `sw/km_load.py` writes and reads back whole slices (16,000,004,352 B, main index) and sets the CSRs. Every
   readback of P2–P5 matched (**silicon**, `readback_ok` in each `runs.csv`).

**Requirements the run checks place on Gate 1 (ruling K-27).** Each is also an item of `docs/arch.md` §12 (items
18–26; items 16–17 here and 25–26 there added by the final fix wave). A Gate 1 design that lacks one cannot run the check named, and every session would then be void.

9. **Heartbeat sampler** (check `freeze`, primary; arch §12 item 18). A process inside the run's own `agentctl` scope
   writes a monotonic timestamp every 100 ms during every FPGA pass and every CPU repetition, into a file on tmpfs
   (`/dev/shm`, never NFS), copied to the evidence directory afterwards and kept with the row.
   *Settled (Gate 2, 2026-12-24):* built into `sw/km_session.py` and `sw/cpu_baseline.sh`; column `max_heartbeat_gap_s`, stamps in
   `rows/` and `hb_*.txt`. The card runs were started outside `agentctl` (owner's approval), so the sampler runs beside them there, not in an
   `agentctl` scope.
10. **Equal host-to-card transfers with completion stamps** (check `freeze`, transfer-stamp rule; arch §12 item 19).
    The host tool sends in transfers of one size U ≤ 65,536 fragments (the last may be shorter) and stamps
    `CLOCK_MONOTONIC` at each completion.
    *(Gate 2, 2026-12-21)* U is 524,288 B, not a fragment count ("Transfer-stamp rule").
    *Settled (Gate 2, 2026-12-24):* `km_host` stamps every 512 KiB transfer; check `freeze` passed on all 17 measured rows.
11. **Per-fragment channel records** (checks `call` attribution and `resident`; arch §12 item 20). The host tool
    records, for every fragment, the channel or channels that hold its bytes (resident region or host-path ring) and
    its CALL record.
    *(Gate 2, 2026-12-21)* On a stream pass the bytes and the record are in no DDR4 channel (open item 5).
    *Half settled (Gate 2, 2026-12-24):* on stream passes `sw/km_check.py` attributes a wrong record through its lookups, and through
    TRACE to a channel and line (used on session P1b). **Open:** the resident half, with resident mode.
12. **The completion poll** (check `freeze`, resident rule; arch §12 item 21). It polls at ≤ 1 ms, at the run's nice 19
    ("Priority"), with a host stamp just before the GO write and one at the poll that sees completion.
    **Open** *(Gate 2, 2026-12-24)*: this is the rule of resident passes, which are not built; `host_minus_engine_s` is empty on every row.
13. **A TRACE-mode stream path on silicon** (check `output`; arch §12 item 22). The output pass needs TRACE on the
    stream path in every session, whatever TRACE's speed (open item 4).
    *Settled (Gate 2, 2026-12-24):* the output passes of P4 and P5 equal the oracle's output (`output_ok` = 1, **silicon**).
14. **Shell registers that GO does not clear** (checks `identity` and `clock`; arch §12 item 23). The kmer shell keeps
    `csr_opus`'s MAGIC, VERSION, the 64-bit `UPTIME` and `GO_COUNT`, and GO clears none of them.
    *Settled (Gate 2, 2026-12-24):* built; checks `identity` and `clock` passed in P2–P5 (**silicon**; 160 GOs in P4, 16 in P5).
15. **A session driver** (checks `kernel`, `identity`, `freeze`, `layout`, `model` and the quiet-host rule; arch §12
    item 24). It:
    - records the session start (after the programming, the rescan and the driver bind);
    - captures `journalctl -k`, `cardctl history pcie`, `agentctl status`, `boot_id`, MAGIC / VERSION / `UPTIME` /
      `GO_COUNT` at the session's start and end;
    - runs the settle rule and the heartbeat;
    - records the run's nice value;
    - writes the CSV columns `quiet`, `nice`, `waited_s`, `model_identity`, `layout_py_blob`, `agentctl_before` / `agentctl_after` and the
      `freeze` quantities.

    *Settled (Gate 2, 2026-12-24):* `sw/km_session.py` with `sw/km_check.py`; `sw/km_report.py` forms the figures and refuses a row that is
    not valid and quiet. **Open:** `other_lines_c0`…`c3` and the resident columns stay empty (no resident mode), and the CSV has no column for
    NL or TAGS: both come from the build (`rtl/km_pkg.sv`: NL 16, TAGS 32) and are written beside the figures by hand.
16. **A whole-cut expected-value tool** (checks `call`, `counts` and `framing`; arch §12 item 25; final review m7). For
    the cut of a measurement it computes, from the model at the recorded `model_identity` and `layout_py_blob`, every
    fragment's 128-bit CALL record (and TRACE / END records for the output pass) and the per-channel `LOOKUPS[c]` /
    `LINES[c]` on the extended layout. `batch.classify_batch` gives neither; the reference path
    (`vecfmt.expected_for`) does, at about 750 pairs/s, about 3 h for the 8,000,000-pair cut (**derived**).
    *Settled (Gate 2, 2026-12-24):* `ref/expect_cut.py`. The expected values of six cuts, 13,000,000 fragments, equal the oracle's output on
    6 / 6 (**model**, `evidence/gate2/t8/check_oracle.log`), and every card pass was compared with them.
17. **The engine-clock counter `ENG_CLK`** (check `clock`; arch §12 item 26; final review m7). A free-running 64-bit
    count of engine-clock cycles, not cleared by GO, latched at GO and at done, so that f_eng = ΔENG_CLK ÷ (ΔUPTIME ÷
    f_aclk) ("Clocks"). Not needed if the engine runs on aclk.
    *Settled by Gate 1 (2026-12-17):* not built. The engine runs on aclk (ruling G1-1, open item 3), `UPTIME` counts the
    same `clk` cycles (`docs/rtl.md` §2.3), so f_eng = f_aclk, measured by "Clocks" as ΔUPTIME ÷ Δ`CLOCK_MONOTONIC`, and
    check `clock` compares f_aclk with 250 MHz. The `ENG_CLK` row of the counter table does not apply to this design;
    if Gate 2 moves any counted logic to another clock (open item 3), this item reopens.

## A whole sample (2026-12-25, written before the reads were downloaded or anything was run on them)

Every figure so far is of a mock community and at most 8,000,000 pairs. This section fixes one run of a whole real sample, over 100 million
pairs, on the card and with Kraken 2, and how it decides the break-even claim. Nothing in it is a result.

**The sample.** ENA run `SRR2081070`, study `PRJNA286900`, "Cotija cheese metagenome": Cotija, a Mexican cheese of spontaneous fermentation. Illumina
HiSeq 2000, one library, 133,229,485 pairs of 2 × 101 bases; 16.8 GB compressed. All pairs, in the files' order; no filter, no trimming. Why this one
and what else was looked at: `docs/media/sample/README.md`. Configuration `cotija_full_main_paired`, Standard-16 index of 2026-10-22, defaults as in
"The CPU comparison". It joins no default list, and no published figure of `hmp_mock` or `zymo_mock` changes.

**Before the session** (`sw/big/prepare.sh`, no card, no quiet host): Kraken 2 on all pairs with 16 and with 8 threads must give the same bytes; the
model (`ref/expect_cut.py --trace`) must give the same lines, by sha256; the proof is committed. Without it there is no session.

**What is timed** (`sw/big/session.sh run`, one pause of the host's other agent jobs):

| | Quantity | Runs | Clock |
|---|---|---:|---|
| 1 | card, index loaded: `e2e_s` as in "Definitions" (FASTQ on tmpfs to CALL records and columns 1–4), 32 host threads, 1 MiB transfers | 3 | `km_host`'s |
| 2 | card, output pass, all five columns | 1 | the same; a time, no rate |
| 3 | card, **first run** as one process (`sw/big/first_run.py`): start of Python, sha256 and preparation of the index with an empty cache, table and registers, `km_host` from start to exit | 3 | the process's whole life |
| 4 | as 3 with all five columns; as 3 with the cache of an earlier run ("later run") | 1 each | the same |
| 5 | Kraken 2, 16 threads, all pairs: its own time (warm: index loaded) and its whole process (cold: with start and index load) | 3 | its own; `cpu_baseline.sh`'s `wall_s` |
| 6 | Kraken 2, 16 and 32 threads, first 16,000,000 pairs | 3 each | the same |
| 7 | optional: 3 and 5 with index and reads read from the disk store, the host's cache of them dropped | 1 each | the whole process |

In 1–6 index and reads are in memory (tmpfs) for both sides, so no disk is in the numbers. 7 is recorded and claims nothing: the store's own cache is not
under our control. Not in any time: programming the FPGA, and the readback of the table (about 15 s), which a careful user would add.

**Kraken 2's thread count.** 16 was the fastest of 1, 8, 16, 32 and 48 on `hmp_mock`. Row 6 tests 16 against 32 on this sample. If the median of 32 is
shorter, 16 was not its best setting, and there is no verdict until 32 threads have run on all pairs.

**Equality.** After every card run, outside its clock, all 133,229,485 CALL records are compared with the model's, all 128 bits; in the runs with five columns also
every TRACE record, and the sha256 of the lines with that of Kraken 2's output. One difference voids the session. The rows' checks and "one invalid
pass voids its session" stay as they are; a first run that fails a check counts as not made, and three good ones are needed.

**Quiet and provisional.** The rules of "The CPU comparison" (load at most 4.0, no other agent job, settle 60 s and up to 600 s more, `nice 19`). A run that was not
quiet is kept and labelled provisional, and so is every ratio or verdict that uses it. Rows 2, 4 and 7 are single runs and always say so.

*(Gate 3, 2026-12-26, written before the second session)* **Priority and load of this session.** The first session (`evidence/gate3/sample/2026-12-26`)
stopped: at nice 19 the host's reader thread was off its CPU for 3.7 s of a 7.5 s pass. The estimate in "Priority (ruling K-29)", that a nice-19 thread
finds an idle CPU, does not hold for it. With the owner's go-ahead, Kraken 2 and the card's host programs therefore both run at **nice 0** in the second
session (`--normal-priority`), and Kraken 2 is measured again. The host's standing services (video capture and detection, a language-model
server) hold its load near 4, so for this session a load up to **8.0** on 48 hardware threads counts as quiet, for both sides. Nice value and limit are in every
record, and `services.txt` lists what else ran, of every user. All other rules and checks stay, `freeze` included. Every other published figure was taken at nice 19.

*(Gate 3, 2026-12-26, written after the second session and before the third)* **The stall limit of a long pass.** The second session
(`evidence/gate3/sample/2026-12-26b`) stopped because one transfer gap of a 5.068 s pass was 12.8 ms, against a limit of 11.1 ms. The 10 ms in the
transfer-stamp rule were chosen for passes of 0.2 to 0.4 s, where they are 3 to 5 %. The rule is now: the largest gap ≤ 4 × the median gap + the larger of
**10 ms and 1 % of the pass**. Passes up to 1 s are judged as before, so no earlier published row changes. **This was decided with the owner after seeing
that session's data.** It cannot flatter the card: a stall is inside `e2e_s` and only lengthens it. The first session's pass (109.9 ms in 7.533 s) still
fails. No void session becomes valid by it; all quoted passes come from a session started after this change.

**Escalated fragments.** They go to one model process, one after the other. The mock communities had 0 to 2 per million pairs. `prepare.sh` prints this sample's
number; if it is over 1,000, the time they take is stated beside the rate, not taken out of it.

**The break-even claim.** So far derived and extrapolated from 8 M pairs of `hmp_mock`: the card's first run (about 92 s) overtakes Kraken 2, start
included, at about 103 million pairs (84–110). On this sample, with rows 3 and 5, columns 1–4 on the card:

- **confirmed at this size** if each of the card's three first runs is shorter than each of Kraken 2's three runs;
- **refuted at this size** if the card's median is not shorter than Kraken 2's;
- **not decided** otherwise.

The crossing itself is then an interpolation between 16,000,000 pairs and all of them: Kraken 2's line through the medians of rows 5 and 6, the card's through the
median of row 3 with row 1's seconds per pair; the range pairs the fastest of one side with the slowest of the other. `sw/big/result.py` applies this rule and
prints the verdict; it is committed with this section. The published number stays a statement about `hmp_mock`; this sample gives its own. Kraken 2 always
writes five columns, so row 4 with five columns is quoted wherever the verdict is, and if it is slower than Kraken 2's median, that is said in the same sentence.

**Expectation, not a result** (**derived** from `hmp_mock`'s rates): Kraken 2 about 124 s, the card's first run about 97 s, about 112 s with five columns, one pass with
the index loaded 5.5 s.

**Size limits**, found by running over 104 million repeated pairs without a card (`evidence/gate3/sample/scale/`, **sim**) and by reading the RTL. One run can have 2^32 pairs:
`read_index` has 32 bits in the CALL record. Every counter of the card is cleared by GO or has 64 bits, except `GO_COUNT` and the ring pointers, which count modulo 2^32. The
input pointer wraps after 137 GB of packed reads since the last recovery, 1.2 billion pairs of 2 × 101; that is by design, tested in simulation and with
`km_host`'s memory-backed card, and has never happened on silicon. The session stays below it. What limits a session is the host: `km_session` needs about 1.2 kB of
memory per pair for the output pass, tmpfs included, and now refuses beforehand if it is not there; with 225 GB that is about 170 million pairs of 2 × 101.
