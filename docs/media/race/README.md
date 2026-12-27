<!-- SPDX-License-Identifier: Apache-2.0 -->
<!-- Written by make_race.py; do not edit. -->
# Race: Kraken 2 and ReadRacer in real time

![Animated replay, drawn from measured times: Kraken 2 at 16 threads and ReadRacer, on one FPGA card, classify the same 8 million read pairs side by side in real time. The card finishes after 0.33 s, Kraken 2 after 7.35 s. At its measured rate the card could have done the job 22.2 times in that time. The index is already loaded on both sides; classifications only.](race.svg)

*Replay drawn from measured times, not a recording.* 8 M `hmp_mock` read pairs, Standard-16 index, same host: Kraken 2 at 16 threads (the fastest of 5 settings measured) 7.35 s (**lab**), ReadRacer (the card) with 32 host threads 0.33 s (**silicon**), host path included; medians of three. 22.2 × (21.0–29.6, **derived**) compares the two rates; the card ran the job once per pass, not 22 times. The index is already loaded on both sides: for one run from the files on, Kraken 2 is faster. Classifications only: Kraken 2 also writes column 5; when the card does too, it is about 6.2 × (one pass). Progress within each run is drawn as linear; it was not measured.

| File | What it is |
|---|---|
| `race.svg` | the animation for a README: no script, no external font, light and dark by the viewer's system setting; a still end state under `prefers-reduced-motion` |
| `race.gif` | the same frames in the light theme for places that take no SVG. A GIF cannot respect `prefers-reduced-motion` |
| `make_race.py` | writes `race.svg` and this page from the committed CSV files (standard library only); `--check` fails when they, or the GIF, no longer match the data |
| `render_gif.py` | makes `race.gif` from `race.svg` (needs Playwright with Chromium, and Pillow) |

## What the times are

- **Kraken 2, 7.351 s:** its own "processed in" time, the median of three runs. It starts after the index is loaded and includes reading and parsing the FASTQ,
  classifying, and formatting and writing the lines. With process start and index load the median is 8.58 s; that time is not used here.
- **The card, 0.331 s:** from opening the FASTQ to the last output line, the median of three passes: the same boundary. The index load, the programming
  and the start and exit of the host tool are outside.
- **Both:** reads in memory (`/dev/shm`), output to `/dev/null`.
- **The slowest of the three Kraken 2 runs** had another process beside it. With that run as fast as the fastest, the ratio would be 21.2 ×.

Sources: `evidence/gate2/t16/2026-12-23_cpu_baseline_paused/runs.csv` (`oracle_s`), `evidence/gate2/t14/2026-12-25_p6_main_1m/runs.csv` (`e2e_s`),
`evidence/gate3/figures/figures.csv` (rates and ratios). The script refuses to draw when the times and the published rates disagree.

## Alt text

Animated replay, drawn from measured times: Kraken 2 at 16 threads and ReadRacer, on one FPGA card, classify the same 8 million read pairs side by side in real time. The card finishes after 0.33 s, Kraken 2 after 7.35 s. At its measured rate the card could have done the job 22.2 times in that time. The index is already loaded on both sides; classifications only.
