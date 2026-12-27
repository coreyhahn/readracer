# Third whole-sample session, 2026-12-26: valid; the break-even verdict is provisional

`sw/big/session.sh run --normal-priority` (nice 0 and a load up to 8.0 as quiet, for both sides; stall limit of a long pass 1 %; both changes are in
MEASUREMENT.md, "A whole sample", and were made before this session). ENA `SRR2081070`, 133,229,485 pairs of 2 × 101, Standard-16 index, one BCU-1525 (`CARD0`),
8 vote engines at 250 MHz, 32 host threads, host path included, all files in memory. `measure/` ends with `SESSION measure PASS`; the readback of the table is right.

| All pairs | seconds | median | |
|---|---|---|---|
| card, index loaded, columns 1–4 | 4.795, 4.574, 4.420 | **4.574** | silicon, valid, quiet |
| Kraken 2, 16 threads, its own time | 125.645, 119.566, 119.935 | **119.935** | lab, valid, quiet (`../../cpu_baseline/2026-12-26c_cotija`) |
| card, first run, whole process, columns 1–4 | 81.90, 74.81, 74.56 | **74.81** | silicon, valid; **the first was not quiet**: provisional |
| Kraken 2, 16 threads, whole process | 140.01, 122.37, 121.34 | **122.37** | lab, valid, quiet |
| card, first run, all five columns | 100.29 | one run | silicon, valid, quiet |
| card, later run (prepared index cached) | 19.21 | one run | silicon, valid, quiet |
| card, output pass, all five columns | 41.53 | one pass, no rate | silicon, valid; see below |

- **With the index loaded: 29.1 M pairs/s (27.8–30.1), 26.2 × Kraken 2's median (24.9–28.4)** (**derived**; classifications only, columns 1–4; Kraken 2 writes five).
- **Break-even** (`sw/big/result.py`): **confirmed at this size, provisional.** Each of the card's three first runs is shorter than each of Kraken 2's three runs. With all
  five columns, as Kraken 2 writes them, the card took 100.29 s (one run) against Kraken 2's median of 122.37 s. The crossing is at 78.9 M pairs (69.5–87.7),
  **derived, provisional**; the extrapolation from `hmp_mock` was 102.5 M (83.7–110.0).
- **Why provisional:** `first_1` (`agentctl` listed one busy process outside the paused jobs at its start) and one 32-thread run of Kraken 2 on 16 M pairs were not quiet, and the rule, written
  beforehand, labels every verdict that uses such a run. The figures with the index loaded use neither.
- 16 M pairs: Kraken 2 is faster with 16 threads than with 32 (whole process 15.63 s against 17.27 s), so 16 stays its better setting.
- Not in any time: programming the FPGA, and the readback of the table (15.3 s in `first_1`).

## The output pass is slower than the same work in the first run: 41.5 s against 17.8 s

The two ran the same `km_host` command options. For the first 6 s both finished about 29 batches a second; then the output pass fell to about 8 and stayed there, with the
card waiting for the host to take its records (`OUT_STALL` 33.0 s against 9.6 s). During that pass the paused agent jobs' memory shrank from 182,665 to 158,156 MiB
(`measure/rows/*poutput.agentctl_*`), and `kswapd1`, the kernel's memory reclaim, appears in `services.txt`. So **most likely** the host ran short of free memory on one of its two
memory nodes while the pass wrote its output to tmpfs. That is an inference from these records, not a test. The output pass gives no rate by the
rules; its purpose, byte equality with Kraken 2's output, is met. The five-column figure to quote is the first run's, as one run.

**Correction (2026-12-26, after an outside review).** The range of the crossing printed above, 69.5–87.7 M pairs, paired the card's time per pair with the wrong end:
`sw/big/result.py` now gives 69.3–87.8 M. The median, 78.9 M, is unchanged.
