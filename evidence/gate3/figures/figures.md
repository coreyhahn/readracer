<!-- SPDX-License-Identifier: Apache-2.0 -->
# kmer Gate 3 figures

Written by `sw/km_report.py` from the committed CSVs; do not edit. `sw/km_report.py --check` recomputes them. `figures.csv` holds every figure with its full identity.

Each cell is the median (minimum-maximum) of three timed passes, or one value where there is one. Card figures are **silicon**, CPU figures **lab**, ratios and shares of a budget **derived**. All rows are valid; those marked **provisional** have a pass that fails MEASUREMENT.md's quiet-host rule and are in no comparison.

## Sessions

| Session | Bitstream sha256 | Programmed (UTC) | Vote engines | Lookups in flight | Engine clock (measured) | Host threads |
|---|---|---|---|---|---|---|
| `2026-12-25_p6_main_1m` | `ebe251d9380461677189aa2e3069d9252d85af97e4e8415aa11555558f6c0995` | 2026-12-25T16:18:29+00:00 | 8 | 256 | 250.002875 MHz | 32 |

## Rates

End to end includes the host path (FASTQ to last output line). The engine window excludes it from the clock, but the host feeds the engine during it: it is **not** the resident engine rate of MEASUREMENT.md figure 2, which was not built. Single-end rows count reads, paired rows count pairs.

| Configuration | Session | End to end, M/s | Gbases/s | Engine window, M/s | Gbases/s | Engine window / end-to-end time |
|---|---|---|---|---|---|---|
| `hmp_mock` first_8000000, paired, main Standard-16 2026-10-22 | `2026-12-25_p6_main_1m` | 24.162 (23.961-27.653) | 4.881 (4.840-5.586) | 28.172 (27.637-33.835) | 5.691 (5.583-6.835) | 85.8 % (81.7 %-86.7 %) |
| `zymo_mock` first_1000000, paired, main Standard-16 2026-10-22 | `2026-12-25_p6_main_1m` | 16.713 (16.297-17.118) | 4.287 (4.180-4.390) | 24.762 (23.260-26.882) | 6.351 (5.966-6.895) | 67.5 % (60.6 %-73.6 %) |
| `hmp_mock` first_1000000, single-end, main Standard-16 2026-10-22 | `2026-12-25_p6_main_1m` | 29.839 (25.709-29.858) | 3.014 (2.597-3.016) | 45.188 (42.606-51.121) | 4.564 (4.303-5.163) | 60.3 % (58.4 %-66.1 %) |
| **provisional**, `zymo_mock` first_1000000, single-end, main Standard-16 2026-10-22 | `2026-12-25_p6_main_1m` | 25.020 (22.539-26.058) | 3.208 (2.890-3.341) | 48.300 (43.522-60.540) | 6.193 (5.580-7.762) | 46.7 % (43.0 %-57.5 %) |

- **provisional**, `zymo_mock` first_1000000, single-end, main Standard-16 2026-10-22: PROVISIONAL: pass 1 and 3 not on a quiet host, another process was busy (load before 1.9 / 2.4 / 3.26).

## Beside the earlier session

| Configuration | Session | Transfer size | Transfer at the input ring's end | End to end, M/s | Quiet host |
|---|---|---|---|---|---|
| `hmp_mock` first_8000000, paired | `2026-12-23_p4_main` | 512 KiB | crosses it (two writes) | 21.815 (20.113-27.314) | yes |
| `hmp_mock` first_8000000, paired | `2026-12-25_p6_main_1m` | 1024 KiB | cut there | 24.162 (23.961-27.653) | yes |
| `zymo_mock` first_1000000, paired | `2026-12-23_p4_main` | 512 KiB | crosses it (two writes) | 12.642 (12.474-14.468) | yes |
| `zymo_mock` first_1000000, paired | `2026-12-25_p6_main_1m` | 1024 KiB | cut there | 16.713 (16.297-17.118) | yes |
| `hmp_mock` first_1000000, single-end | `2026-12-23_p4_main` | 512 KiB | crosses it (two writes) | 27.060 (25.655-32.033) | yes |
| `hmp_mock` first_1000000, single-end | `2026-12-25_p6_main_1m` | 1024 KiB | cut there | 29.839 (25.709-29.858) | yes |
| `zymo_mock` first_1000000, single-end | `2026-12-23_p4_main` | 512 KiB | crosses it (two writes) | 23.169 (22.554-25.200) | yes |
| `zymo_mock` first_1000000, single-end | `2026-12-25_p6_main_1m` | 1024 KiB | cut there | 25.020 (22.539-26.058) | **provisional** |

- `hmp_mock_8M_main_paired`: the ranges overlap; `zymo_mock_1M_main_paired`: the ranges do not overlap; `hmp_mock_1M_main_single`: the ranges overlap; `zymo_mock_1M_main_single`: the ranges overlap.
- One measurement session per setting was run, so the spread between sessions of one setting is not known. Same bitstream, reads, index and number of host threads; another programming and another version of the host software.
- The settings were chosen after a bring-up test. There `hmp_mock_8M_main_paired` with 1024 KiB transfers and the cut gave 25.455 M/s (24.189-25.940): **silicon, bring-up, provisional**, no published figure (provisional: pass 1 and 3 not on a quiet host (load before 3.5 / 3.83 / 4.03)).

## Counters

| Configuration | IN_STARVE | OUT_STALL | Lookups per fragment | Lines per lookup, channels 0 / 1 / 2 / 3 | M lines/s | Of 321.6 M lines/s | Escalated |
|---|---|---|---|---|---|---|---|
| `hmp_mock` first_8000000, paired, main Standard-16 2026-10-22 | 46.8 % (35.0 %-47.7 %) | 0.3 % (0.0 %-1.1 %) | 6.107 | 1.0246 / 1.0246 / 1.0247 / 1.0253 | 176.3 (173.0-211.7) | 54.8 % (53.8 %-65.8 %) | 0.00002 % |
| `zymo_mock` first_1000000, paired, main Standard-16 2026-10-22 | 35.4 % (27.7 %-39.4 %) | 0.0 % (0.0 %-2.2 %) | 8.582 | 1.0298 / 1.0292 / 1.0297 / 1.0297 | 218.8 (205.5-237.5) | 68.0 % (63.9 %-73.9 %) | 0.00020 % |
| `hmp_mock` first_1000000, single-end, main Standard-16 2026-10-22 | 47.0 % (43.9 %-49.4 %) | 5.7 % (2.4 %-13.6 %) | 3.060 | 1.0240 / 1.0234 / 1.0238 / 1.0245 | 141.6 (133.5-160.2) | 44.0 % (41.5 %-49.8 %) | 0.00000 % |
| **provisional**, `zymo_mock` first_1000000, single-end, main Standard-16 2026-10-22 | 16.4 % (13.8 %-38.8 %) | 3.6 % (2.0 %-18.3 %) | 4.292 | 1.0265 / 1.0259 / 1.0263 / 1.0265 | 212.8 (191.7-266.7) | 66.2 % (59.6 %-82.9 %) | 0.00000 % |

## What bound the engine window

- `hmp_mock` first_8000000, paired, main Standard-16 2026-10-22: host input, its transfer to the card: IN_STARVE 46.8%, OUT_STALL 0.3% of the window, lines at 54.8% of the budget (medians); the engine stood ready without input for that share; stamps of the three passes: 88 of 90 later batches lay packed before the last transfer of the batch before them had ended; the first transfer was complete 20.5-25.7 ms after t0; within a batch the input moved at 2.84-3.47 GB/s, against about 5.6 GB/s for the engine's simulated rate. No counter separates memory from votes in the other cycles.
- `zymo_mock` first_1000000, paired, main Standard-16 2026-10-22: host input, parsing and transfer: IN_STARVE 35.4%, OUT_STALL 0.0% of the window, lines at 68.0% of the budget (medians); the engine stood ready without input for that share; stamps of the three passes: 6 of 9 later batches lay packed before the last transfer of the batch before them had ended; the first transfer was complete 13.7-21.5 ms after t0; within a batch the input moved at 3.10-3.67 GB/s, against about 4.6 GB/s for the engine's simulated rate. No counter separates memory from votes in the other cycles.
- `hmp_mock` first_1000000, single-end, main Standard-16 2026-10-22: host input, parsing and transfer: IN_STARVE 47.0%, OUT_STALL 5.7% of the window, lines at 44.0% of the budget (medians); the engine stood ready without input for that share; stamps of the three passes: 8 of 9 later batches lay packed before the last transfer of the batch before them had ended; the first transfer was complete 8.0-9.0 ms after t0; within a batch the input moved at 2.18-2.56 GB/s, against about 5.6 GB/s for the engine's simulated rate. No counter separates memory from votes in the other cycles.
- **provisional**, `zymo_mock` first_1000000, single-end, main Standard-16 2026-10-22: PROVISIONAL: pass 1 and 3 not on a quiet host, another process was busy (load before 1.9 / 2.4 / 3.26); not shown: IN_STARVE 16.4%, OUT_STALL 3.6% of the window, lines at 66.2% of the budget (medians); no counter separates memory from votes.

Why a transfer takes that long is not measured. INFERENCE: one thread sends the input, one 1024 KiB `pwrite` after the other, so the time of each call bounds the feed.

## Table load, readback and the output pass

| Configuration | Preparation, s (one per session) | Load, s (one per session) | Readback, s | TRACE-mode end-to-end time, s (one pass, not a median) |
|---|---|---|---|---|
| `hmp_mock` first_8000000, paired, main Standard-16 2026-10-22 | 13.355 | 7.099 | 14.611 (14.599-14.941) | 1.190 |
| `zymo_mock` first_1000000, paired, main Standard-16 2026-10-22 | 13.355 | 7.099 | 15.128 (14.929-15.140) | - |
| `hmp_mock` first_1000000, single-end, main Standard-16 2026-10-22 | 13.355 | 7.099 | 15.038 (14.497-15.197) | - |
| **provisional**, `zymo_mock` first_1000000, single-end, main Standard-16 2026-10-22 | 13.355 | 7.099 | 14.853 (14.806-15.009) | - |

## Against Kraken 2 on the CPU

`hmp_mock` first_8000000, paired, main Standard-16 2026-10-22: the same reads and index (sha256). CPU run `2026-12-23_cpu_baseline_paused`, `ORACLE kraken2 Kraken version 2.17.1 /opt/kraken2-2.17.2/classify sha256=ec8fccc987eb803a66822ebb21cf688521ba340938fb518ba46c2160a4aa66ce`.

| Kraken 2 threads | M pairs/s | Gbases/s | Wall time with database load, s | Load average before |
|---|---|---|---|---|
| 1 | 0.082 (0.081-0.083) | 0.017 (0.016-0.017) | 99.080 (97.549-99.530) | 1.71 / 2.27 / 3.80 |
| 8 | 0.595 (0.565-0.603) | 0.120 (0.114-0.122) | 14.639 (14.449-15.383) | 3.91 / 3.96 / 3.89 |
| 16 | 1.088 (0.935-1.141) | 0.220 (0.189-0.231) | 8.576 (8.194-9.817) | 2.53 / 2.58 / 3.81 |
| 32 | 1.014 (0.971-1.035) | 0.205 (0.196-0.209) | 9.167 (8.969-9.545) | 3.77 / 3.80 / 3.93 |
| 48 | 0.988 (0.986-1.002) | 0.200 (0.199-0.202) | 9.375 (9.246-9.399) | 3.79 / 3.98 / 3.62 |

| Comparison (derived) | Value |
|---|---|
| card end to end (32 host threads) / Kraken 2 median at 16 threads | 22.202 (20.996-29.582) |
| card end to end (32 host threads) / Kraken 2 median at 48 threads | 24.449 (23.916-28.047) |
| card table load + end-to-end time, s (not a cold run: preparation left out) | 7.430 (7.388-7.433) |
| card preparation + table load + end-to-end time, s (this session's own parts; see the next section) | 20.784 (20.743-20.787) |

With the slowest Kraken 2 repetition at 16 threads as fast as the fastest the first ratio would be 21.2 (derived).

A ratio's range is the slowest card pass over the fastest CPU repetition to the fastest over the slowest.

## One run from the files on (derived, provisional)

The loader's whole process before the first DMA (`evidence/gate3/prep/first_use.txt`, three or six direct `load_full` calls on a **loaded** host) + this session's table DMA (7.10 s) + its median `km_host` process (1.12 s, of which 0.46 s before t0 and 0.37 s after t1). No such run was timed as a whole. **Not measured, so not in the sums:** the writes of the taxonomy (one register write per node) and of the CSRs after the table DMA. Also left out: the programming and the readback check. The index files were already in `/dev/shm`, for Kraken 2 too.

The shipped way to load a table is `sw/km_session.py`. It hashes the index files in every run, first or later, on one thread, and then prepares; 71 s for the hash (`evidence/gate3/prep/prep_time.txt`, one measurement, loaded host). So a later session costs that minute again.

On this session's own, paused host the preparation took 13.4 s (made anew, no cache read).

| Run on the headline cut | Shipped command | Card, s | Kraken 2 wall time at 16 threads, s |  |
|---|---|---|---|---|
| first run, writing the cache (hash and preparation side by side) | nearest to a session's first run | 91.5 (88.1-93.2) | 8.58 (8.19-9.82) | Kraken 2 is faster |
| first run, no cache and no hashing | no shipped command does this | 32.3 (27.7-32.4) | 8.58 (8.19-9.82) | Kraken 2 is faster |
| later run, cache used, the files' identity remembered and not hashed | no shipped command does this | 8.6 (8.6-8.7) | 8.58 (8.19-9.82) | no win shown: inside Kraken 2's range, and the card's sum lacks a part |

## Caveats

- The ratios hold for an index that is already loaded. A cold run takes the card 91.5 s and Kraken 2 8.6 s (medians, wall time at 16 threads): the card is slower than Kraken 2 on one run of this cut.
- Kraken 2 formats all five output columns; the timed card passes print columns 1-4. The output pass, with column 5, is 6.72 M pairs/s, 6.18 times Kraken 2's best median (derived; one pass, not a median, and no published rate).
- Kraken 2 loads its input blocks inside one critical section (`classify.cc:534`), km_host parses in parallel: part of the ratio may come from the reader.
- Processes outside the paused agent slices, the lengths of the passes: README.md, "Against Kraken 2 on labhost".
- The 48-thread CPU rows leave no CPU idle: at nice 19 a competing thread costs about 2 % (derived; at most 8.2 % at the rule's load limit of 4), in the card's favour.
- Every CALL record equals the model's. That guards the reported calls, not every DDR4 read: a flipped bit that moves no vote changes no record.
- Figures belong to the programming named above and are never averaged with another programming's.
