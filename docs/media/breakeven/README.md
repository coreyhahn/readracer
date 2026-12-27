<!-- SPDX-License-Identifier: Apache-2.0 -->
<!-- Written by breakeven.py from the committed measurements. Do not edit by hand. -->
# When is ReadRacer worth it?

![Line chart of the total time of one run against the number of read pairs, 0 to 140 million. Kraken 2 at 16 threads rises steeply, from 8.6 seconds at 8 million pairs to about 130 seconds at 140 million. ReadRacer's first run starts at about 92 seconds and stays nearly flat, about 97 seconds at 140 million. The two lines cross at about 103 million pairs, range 84 to 110 million. With the index already loaded ReadRacer stays below Kraken 2 at every size, 1.1 seconds at 8 million pairs. Everything beyond 8 million pairs is dashed: extrapolated, not measured.](breakeven.svg)

**Caption.** Only big jobs repay the set-up: the card’s first run would overtake Kraken 2 at roughly 100 million read pairs: about 103 million, range 84–110 million (**derived, provisional**). Everything beyond 8 million
pairs is extrapolated at a constant rate, not measured. With the index already loaded the card is ahead at every size.

**Alt text.** Line chart of the total time of one run against the number of read pairs, 0 to 140 million. Kraken 2 at 16 threads rises steeply, from 8.6 seconds at 8 million pairs to about 130 seconds at 140 million. ReadRacer's first run starts at about 92 seconds and stays nearly flat, about 97 seconds at 140 million. The two lines cross at about 103 million pairs, range 84 to 110 million. With the index already loaded ReadRacer stays below Kraken 2 at every size, 1.1 seconds at 8 million pairs. Everything beyond 8 million pairs is dashed: extrapolated, not measured.

## The numbers behind the lines

Time = fixed part + pairs × time per pair. Median (minimum–maximum); the lines go through the published medians at 8 million pairs. Read set `hmp_mock`, first 8,000,000 pairs; Standard-16 index; index and reads already in memory.

| Line | Fixed, s | Seconds per million pairs | Fixed part is |
|---|---:|---:|---|
| Kraken 2, 16 threads | 1.23 (1.18–1.26) | 0.9189 (0.8762–1.0697) | wall time minus Kraken 2's own classification time: start and index load |
| Card, first run | 91.18 (87.78–92.94) | 0.0414 (0.0362–0.0417) | preparing and hashing the index (83.3 s), table transfer (7.1 s), host program's start and exit (0.79 s) |
| Card, index already loaded | 0.79 (0.79–0.83) | 0.0414 (0.0362–0.0417) | host program's start and exit |

| Million pairs | Kraken 2, s | Card, first run, s | Card, index loaded, s |
|---:|---:|---:|---:|
| 8 (measured size) | 8.6 | 91.5 | 1.1 |
| 40, extrapolated | 38.0 | 92.8 | 2.4 |
| 80, extrapolated | 74.7 | 94.5 | 4.1 |
| 100, extrapolated | 93.1 | 95.3 | 4.9 |
| 120, extrapolated | 111.5 | 96.2 | 5.8 |
| 140, extrapolated | 129.9 | 97.0 | 6.6 |

**The crossing.** (91.18 − 1.23) ÷ (0.9189 − 0.0414) = **102.5 million pairs**. The low end, 83.7, takes the card's fastest parts and Kraken 2's slowest;
the high end, 110.0, the reverse. This is the spread of three runs each, not a confidence interval. With the index loaded there is no crossing: the
card's fixed part and its time per pair are both smaller than Kraken 2's, in the worst combination too.

**Is Kraken 2's start-up separated correctly?** Yes, as far as the data can show. Its clock starts after the index load and stops after the last read.
Wall time minus that clock is 1.16–1.31 s in all 15 repetitions, while the classification itself takes 7 to 98 s, so the fixed part does not grow with the length of the run.

## What to keep in mind

- **One size was measured, 8 million pairs.** The straight lines assume that both rates hold at every size. No run near the crossing was made; it lies
  13 times beyond the largest one.
- **No first run was timed as a whole.** Its point is a sum of measured parts. The preparation was timed on a busy host (**provisional**).
- **Not in the sum:** programming the card; the taxonomy and control-register writes after the table transfer (not measured); the readback check of the
  table. Each second they take moves the crossing up by 1.1 million pairs. With the 14.6 s readback it would be 119 million.
- **The card writes four of Kraken 2's five output columns here.** With all five (one pass, 1.19 s for 8 million pairs) the crossing would be near 117 million, outside the drawn range.
- The slowest of Kraken 2's three repetitions ran beside another process. With it as fast as the fastest the crossing would be 108 million.
- **The reads are assumed to be in memory.** 103 million pairs of this kind are about 55 GB of FASTQ. A disk that delivers them more slowly than the
  card takes them removes part or all of the gain.
- **A later run without hashing is not drawn.** Its sum is 8.6 s at 8 million pairs, inside Kraken 2's own range there, which would put the crossing at about
  8 million (6.8–8.6). No shipped command does such a run, and the unmeasured writes could decide it either way, so the data show no win and no crossing.
- **Linear axes on purpose.** On logarithmic axes the straight lines bend, and 8 and 100 million look close together. Here the measured part is as small as it is.

## Files

`breakeven.py` (standard library only) writes `breakeven.svg` and this page; with `--png` it also renders `breakeven.png` with a headless Chrome or Chromium.
`breakeven.py --check` fails when the SVG, the PNG or this page no longer matches the data:
`evidence/gate2/t16/2026-12-23_cpu_baseline_paused/runs.csv`, `evidence/gate3/figures/figures.csv` and `evidence/gate3/prep/first_use.txt`.
The SVG follows the reader's light or dark setting and brings its own background.
