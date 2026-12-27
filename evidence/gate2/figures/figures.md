<!-- SPDX-License-Identifier: Apache-2.0 -->
# kmer Gate 2 figures

Written by `sw/km_report.py` from the committed CSVs; do not edit. `sw/km_report.py --check` recomputes them. `figures.csv` holds every figure with its full identity.

Each cell is the median (minimum-maximum) of three timed passes, or one value where there is one. Card figures are **silicon**, CPU figures **lab**, ratios and shares of a budget **derived**. All rows are valid and pass MEASUREMENT.md's quiet-host rule.

## Sessions

| Session | Bitstream sha256 | Programmed (UTC) | Vote engines | Lookups in flight | Engine clock (measured) | Host threads |
|---|---|---|---|---|---|---|
| `2026-12-23_p4_main` | `ebe251d9380461677189aa2e3069d9252d85af97e4e8415aa11555558f6c0995` | 2026-12-24T04:14:36+00:00 | 8 | 256 | 250.002639 MHz | 32 |
| `2026-12-23_p5_small` | `ebe251d9380461677189aa2e3069d9252d85af97e4e8415aa11555558f6c0995` | 2026-12-24T04:45:49+00:00 | 8 | 256 | 250.002976 MHz | 32 |

## Rates

End to end includes the host path (FASTQ to last output line). The engine window excludes it from the clock, but the host feeds the engine during it: it is **not** the resident engine rate of MEASUREMENT.md figure 2, which was not built. Single-end rows count reads, paired rows count pairs.

| Configuration | Session | End to end, M/s | Gbases/s | Engine window, M/s | Gbases/s | Engine window / end-to-end time |
|---|---|---|---|---|---|---|
| `hmp_mock` first_8000000, paired, main Standard-16 2026-10-22 | `2026-12-23_p4_main` | 21.815 (20.113-27.314) | 4.407 (4.063-5.517) | 23.579 (22.151-31.265) | 4.763 (4.474-6.315) | 90.8 % (87.4 %-92.5 %) |
| `zymo_mock` first_1000000, paired, main Standard-16 2026-10-22 | `2026-12-23_p4_main` | 12.642 (12.474-14.468) | 3.242 (3.199-3.711) | 18.780 (17.615-21.315) | 4.817 (4.518-5.467) | 67.9 % (67.3 %-70.8 %) |
| `hmp_mock` first_1000000, single-end, main Standard-16 2026-10-22 | `2026-12-23_p4_main` | 27.060 (25.655-32.033) | 2.733 (2.591-3.235) | 46.905 (35.897-55.795) | 4.737 (3.626-5.635) | 57.7 % (57.4 %-71.5 %) |
| `zymo_mock` first_1000000, single-end, main Standard-16 2026-10-22 | `2026-12-23_p4_main` | 23.169 (22.554-25.200) | 2.971 (2.892-3.231) | 35.847 (35.841-44.560) | 4.596 (4.595-5.713) | 62.9 % (52.0 %-70.3 %) |
| `hmp_mock` first_1000000, paired, small Viral 2026-10-22 | `2026-12-23_p5_small` | 4.793 (4.631-4.962) | 0.968 (0.935-1.002) | 5.281 (5.263-5.282) | 1.067 (1.063-1.067) | 90.7 % (88.0 %-94.0 %) |

## Counters

| Configuration | IN_STARVE | OUT_STALL | Lookups per fragment | Lines per lookup, channels 0 / 1 / 2 / 3 | M lines/s | Of 321.6 M lines/s | Escalated |
|---|---|---|---|---|---|---|---|
| `hmp_mock` first_8000000, paired, main Standard-16 2026-10-22 | 58.0 % (43.0 %-60.6 %) | 0.0 % (0.0 %-0.8 %) | 6.107 | 1.0246 / 1.0246 / 1.0247 / 1.0253 | 147.6 (138.6-195.7) | 45.9 % (43.1 %-60.8 %) | 0.00002 % |
| `zymo_mock` first_1000000, paired, main Standard-16 2026-10-22 | 54.8 % (48.7 %-57.5 %) | 0.0 % (0.0 %-0.0 %) | 8.582 | 1.0298 / 1.0292 / 1.0297 / 1.0297 | 165.9 (155.7-188.3) | 51.6 % (48.4 %-58.6 %) | 0.00020 % |
| `hmp_mock` first_1000000, single-end, main Standard-16 2026-10-22 | 52.8 % (32.0 %-62.2 %) | 2.0 % (0.3 %-12.4 %) | 3.060 | 1.0240 / 1.0234 / 1.0238 / 1.0245 | 146.9 (112.5-174.8) | 45.7 % (35.0 %-54.4 %) | 0.00000 % |
| `zymo_mock` first_1000000, single-end, main Standard-16 2026-10-22 | 52.8 % (29.5 %-53.0 %) | 0.0 % (0.0 %-11.6 %) | 4.292 | 1.0265 / 1.0259 / 1.0263 / 1.0265 | 157.9 (157.9-196.3) | 49.1 % (49.1 %-61.0 %) | 0.00000 % |
| `hmp_mock` first_1000000, paired, small Viral 2026-10-22 | 0.0 % (0.0 %-0.4 %) | 0.0 % (0.0 %-0.0 %) | 44.862 | 1.3145 / 1.3160 / 1.3166 / 1.3163 | 311.7 (310.7-311.8) | 96.9 % (96.6 %-97.0 %) | 0.00040 % |

## What bound the engine window

- `hmp_mock` first_8000000, paired, main Standard-16 2026-10-22: host input, its transfer to the card: IN_STARVE 58.0%, OUT_STALL 0.0% of the window, lines at 45.9% of the budget (medians); the engine stood ready without input for that share; stamps of the three passes: 90 of 90 later batches lay packed before the last transfer of the batch before them had ended; the first transfer was complete 11.9-15.6 ms after t0; within a batch the input moved at 2.33-3.23 GB/s, against about 5.6 GB/s for the engine's simulated rate. No counter separates memory from votes in the other cycles.
- `zymo_mock` first_1000000, paired, main Standard-16 2026-10-22: host input, parsing and transfer: IN_STARVE 54.8%, OUT_STALL 0.0% of the window, lines at 51.6% of the budget (medians); the engine stood ready without input for that share; stamps of the three passes: 8 of 9 later batches lay packed before the last transfer of the batch before them had ended; the first transfer was complete 17.9-24.6 ms after t0; within a batch the input moved at 2.34-2.86 GB/s, against about 4.6 GB/s for the engine's simulated rate. No counter separates memory from votes in the other cycles.
- `hmp_mock` first_1000000, single-end, main Standard-16 2026-10-22: host input, parsing and transfer: IN_STARVE 52.8%, OUT_STALL 2.0% of the window, lines at 45.7% of the budget (medians); the engine stood ready without input for that share; stamps of the three passes: 8 of 9 later batches lay packed before the last transfer of the batch before them had ended; the first transfer was complete 8.4-10.5 ms after t0; within a batch the input moved at 1.87-2.78 GB/s, against about 5.6 GB/s for the engine's simulated rate. No counter separates memory from votes in the other cycles.
- `zymo_mock` first_1000000, single-end, main Standard-16 2026-10-22: host input, parsing and transfer: IN_STARVE 52.8%, OUT_STALL 0.0% of the window, lines at 49.1% of the budget (medians); the engine stood ready without input for that share; stamps of the three passes: 7 of 9 later batches lay packed before the last transfer of the batch before them had ended; the first transfer was complete 8.8-12.9 ms after t0; within a batch the input moved at 2.25-2.73 GB/s, against about 4.8 GB/s for the engine's simulated rate. No counter separates memory from votes in the other cycles.
- `hmp_mock` first_1000000, paired, small Viral 2026-10-22: memory: IN_STARVE 0.0%, OUT_STALL 0.0% of the window, lines at 96.9% of the budget (medians); input and output hardly ever waited.

Why a transfer takes that long is not measured. INFERENCE: one thread sends the input, one 512 KiB `pwrite` after the other, so the time of each call bounds the feed.

## Table load, readback and the output pass

| Configuration | Preparation, s (one per session) | Load, s (one per session) | Readback, s | TRACE-mode end-to-end time, s (one pass, not a median) |
|---|---|---|---|---|
| `hmp_mock` first_8000000, paired, main Standard-16 2026-10-22 | 46.416 | 7.580 | 14.917 (14.795-17.430) | 1.217 |
| `zymo_mock` first_1000000, paired, main Standard-16 2026-10-22 | 46.416 | 7.580 | 14.814 (14.543-14.815) | - |
| `hmp_mock` first_1000000, single-end, main Standard-16 2026-10-22 | 46.416 | 7.580 | 14.485 (14.482-14.595) | - |
| `zymo_mock` first_1000000, single-end, main Standard-16 2026-10-22 | 46.416 | 7.580 | 14.527 (14.395-14.533) | - |
| `hmp_mock` first_1000000, paired, small Viral 2026-10-22 | 1.933 | 0.407 | 0.532 (0.521-0.551) | 0.215 |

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
| card end to end (32 host threads) / Kraken 2 median at 16 threads | 20.045 (17.624-29.219) |
| card end to end (32 host threads) / Kraken 2 median at 48 threads | 22.074 (20.075-27.703) |
| card table load + end-to-end time, s (not a cold run: preparation left out) | 7.947 (7.873-7.978) |
| card preparation + table load + end-to-end time, s (a cold run, without the host tool's start-up) | 54.363 (54.289-54.394) |

A ratio's range is the slowest card pass over the fastest CPU repetition to the fastest over the slowest.

## Caveats

- The ratios hold for an index that is already loaded. A cold run takes the card 54.4 s and Kraken 2 8.6 s (medians, wall time at 16 threads): the card is slower than Kraken 2 on one run of this cut.
- Kraken 2 formats all five output columns; the timed card passes print columns 1-4. The output pass, with column 5, is 6.57 M pairs/s, 6.04 times Kraken 2's best median (derived; one pass, not a median, and no published rate).
- Kraken 2 loads its input blocks inside one critical section (`classify.cc:534`), km_host parses in parallel: part of the ratio may come from the reader.
- Processes outside the paused agent slices, the lengths of the passes: README.md, "Against Kraken 2 on labhost".
- The 48-thread CPU rows leave no CPU idle: at nice 19 a competing thread costs about 2 % (derived; at most 8.2 % at the rule's load limit of 4), in the card's favour.
- Every CALL record equals the model's. That guards the reported calls, not every DDR4 read: a flipped bit that moves no vote changes no record.
- Figures belong to the programming named above and are never averaged with another programming's.
