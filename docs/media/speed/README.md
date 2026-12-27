<!-- SPDX-License-Identifier: Apache-2.0 -->
<!-- Written by make_chart.py; do not edit. -->
# ReadRacer speed chart

`speed.svg` is for the README and follows the reader's light or dark theme. `speed.png` (1200 px wide, light) is for posts.

![Bar chart of read classification speed in million read pairs per second. ReadRacer, on one FPGA card, reaches 24.16 (range 23.96–27.65). Kraken 2 on the same host reaches 0.082 with 1, 0.595 with 8, 1.088 with 16, 1.014 with 32, 0.988 with 48 threads. ReadRacer is 22 times as fast as Kraken 2’s best median, with the index already loaded and classifications only.](speed.svg)

## Alt text

Bar chart of read classification speed in million read pairs per second. ReadRacer, on one FPGA card, reaches 24.16 (range 23.96–27.65). Kraken 2 on the same host reaches 0.082 with 1, 0.595 with 8, 1.088 with 16, 1.014 with 32, 0.988 with 48 threads. ReadRacer is 22 times as fast as Kraken 2’s best median, with the index already loaded and classifications only.

## Caption

**22 × Kraken 2's best median on the same host, once the index is loaded.** ReadRacer: 24.16 M read pairs/s (23.96–27.65), FASTQ in to calls out, 32 host threads (**silicon**). Kraken 2: 1.088 M (0.935–1.141) at 16 threads, its fastest setting (**lab**, Intel Xeon E5-2650 v4, 48 threads). Medians and ranges of three runs; `hmp_mock`, first 8,000,000 pairs, Standard-16 index. Ratio 22.2 × (21.0–29.6) (**derived**); against 48 threads 24.4 × (23.9–28.0). Loading the index is in neither rate: for a first run from the files on, Kraken 2 is faster (8.6 s against about 92 s for the card, **derived, provisional**). The card's timed passes write classifications only (columns 1–4); Kraken 2 also writes column 5, and with it the card is at about 6.2 × (one pass). The slowest 16-thread run shared the host with another job; had it been as fast as the fastest, the ratio would be 21.2 ×.

## Make and check

From the top directory, with Python 3.9 or later:

```
python3 docs/media/speed/make_chart.py          # the SVG and this file
python3 docs/media/speed/make_chart.py --png    # the PNG, from the SVG; needs Chrome or Chromium
python3 docs/media/speed/make_chart.py --check  # fails if any of the three no longer matches the data
```

The numbers come from `evidence/gate3/figures/figures.csv` (`sw/km_report.py --check` compares that file with the runs) and the
host's CPU from the `host.txt` of the Kraken 2 baseline. The PNG carries the SVG's sha256 and one of its own pixel data; `--check` compares both.
