<!-- SPDX-License-Identifier: Apache-2.0 -->
# ReadRacer: Kraken 2's read classification on an FPGA

ReadRacer is an open-source FPGA core that tells which organism each short piece of sequenced DNA (a "read") most likely comes from, with **the same calls as the program Kraken 2** and about 22 times as fast on the same server, once
Kraken 2's 16 GB index is loaded on the card. For a single run of ordinary size, loading included, Kraken 2 is faster.

The directory, the RTL and the tools keep the working name `kmer`. This is a cleaned copy of the lab's working tree: what was replaced or left out is in [EXPORT_NOTES.md](EXPORT_NOTES.md). ReadRacer is an independent project, not affiliated with or endorsed by the Kraken 2 authors or AMD.

<img src="docs/media/race/race.svg" width="100%" alt="Animated replay, drawn from measured times: Kraken 2 at 16 threads and ReadRacer, on one FPGA card, classify the same 8 million read pairs side by side in real time. The card finishes after 0.33 s, Kraken 2 after 7.35 s. At its measured rate the card could have done the job 22.2 times in that time. The index is already loaded on both sides; classifications only.">

*A replay drawn from measured times, not a recording. [Times, sources and limits](docs/media/race/README.md).*

Measured on the card: **24.2 M read pairs/s end to end (24.0–27.7)** (**silicon**). That is **22.2 × Kraken 2's best median on the same host** (21.0–29.6, **derived**). The limits that belong to this figure:

- **The index is already loaded.** For a single run from the files on, Kraken 2 is faster: 8.58 s against about 92 s for the card's first run (**derived, provisional**; "When is it worth it?").
- **Four of Kraken 2's five output columns.** The timed passes leave out the fifth, the list of k-mer hits. With all five the card is at about 6.2 × (**derived**, one pass).
- **One slow repetition of Kraken 2.** The slowest of the three behind its median ran beside another project's process and would not count as quiet under today's rule. With it as fast as the fastest the ratio is 21.2 ×.

<img src="docs/media/speed/speed.svg" width="640" alt="Bar chart of read classification speed in million read pairs per second. ReadRacer, on one FPGA card, reaches 24.16 (range 23.96–27.65). Kraken 2 on the same host reaches 0.082 with 1, 0.595 with 8, 1.088 with 16, 1.014 with 32, 0.988 with 48 threads. ReadRacer is 22 times as fast as Kraken 2’s best median, with the index already loaded and classifications only.">

What was measured (**silicon**): FASTQ in, one output line per pair out, on one BCU-1525 card (AMD/Xilinx VU9P, four DDR4-2400 channels, PCIe Gen3 x8) with 8 vote engines at 250 MHz and 32 host threads, host path included; the first
8,000,000 pairs of `hmp_mock`, Standard-16 index; median (minimum–maximum) of three passes. The ratio is **derived**, Kraken 2's side is **lab**. [About the chart](docs/media/speed/README.md).

**Same calls as Kraken 2:** all 702 vector cases of the session were bit-exact on the card, twice without reprogramming (300 of them, the set `real`, have since been replaced by cases on an index of public NCBI genomes, which are proven in simulation only); no measured pass had a wrong call; the 8 M-pair output with all five columns equals Kraken 2's byte for byte (**silicon**).

**Labels:** **silicon** (measured on the card), **sim** (Verilator), **model** (the Python reference), **post-route** (Vivado 2024.2 reports), **lab** (Kraken 2 measured on our host), **derived** (computed from the others),
**provisional** (host not quiet; in no comparison). A comparator's figure carries how it was published. "Quiet" is a written rule: `MEASUREMENT.md`, "Quiet host".

## When is it worth it?

- **Worth it:** many samples one after the other in one session, against one index that stays on the card; or one very large run, beyond roughly 80 to 100 million read pairs (below; measured at 133 million, **provisional**).
- **Not worth it:** a single run of ordinary size. The first run spends about a minute and a half on preparing and loading the index (**derived, provisional**). With the commands shipped here Kraken 2 is faster on our 8 M-pair cut whenever the table has to
  be loaded, in later sessions too ("One run from the files on").
- **Not possible:** confidence thresholds, protein search and Kraken 2's report files ("Scope and non-goals").

<img src="docs/media/breakeven/breakeven.svg" width="640" alt="Line chart of the total time of one run against the number of read pairs, 0 to 140 million. Kraken 2 at 16 threads rises steeply, from 8.6 seconds at 8 million pairs to about 130 seconds at 140 million. ReadRacer's first run starts at about 92 seconds and stays nearly flat, about 97 seconds at 140 million. The two lines cross at about 103 million pairs, range 84 to 110 million. With the index already loaded ReadRacer stays below Kraken 2 at every size, 1.1 seconds at 8 million pairs. Everything beyond 8 million pairs is dashed: extrapolated, not measured.">

**Only big jobs repay the set-up: the card’s first run would overtake Kraken 2 at roughly 100 million read pairs** (**derived, provisional**; about 103 million, range 84–110 million). Everything beyond 8 million pairs is
extrapolated at a constant rate, not measured. On a real sample of 133 million pairs the first run has since been timed as a whole: 74.8 s against 122.4 s, crossing at about 79 million (**provisional**, "A whole sample").
With the index already loaded the card is ahead at every size. Not counted: programming the card, the
taxonomy and control-register writes, the readback check. [Data, assumptions and limits](docs/media/breakeven/README.md).

## How it works

<picture>
  <source media="(max-width: 600px) and (prefers-color-scheme: dark)" srcset="docs/media/architecture/read_path_narrow_dark.svg">
  <source media="(max-width: 600px)" srcset="docs/media/architecture/read_path_narrow_light.svg">
  <source media="(prefers-color-scheme: dark)" srcset="docs/media/architecture/read_path_dark.svg">
  <img src="docs/media/architecture/read_path_light.svg" width="100%" alt="A read's path through ReadRacer: reads go from the host over PCIe into the FPGA's input ring, through 16 lanes that cut and hash them, 4 lookup engines that search a 16 GB table on four DDR4 channels, and 8 vote engines; the result returns to the host. The transfer to the card limits the speed today.">
</picture>

1. **Send.** The host computer reads the DNA reads from a FASTQ file, packs two letters into each byte and sends them to the card over PCIe. With the 16 GB index this transfer
   is what limits the speed today: in our 8-million-pair measurement the FPGA waited for input 47 % of its time.
2. **Wait in line.** The reads land in a 2 MiB ring buffer inside the FPGA, which hands each one to the least busy of 16 identical lanes.
3. **Cut and hash.** The lane slides along the read, looks at every stretch of 35 letters (a k-mer), picks one 31-letter piece to stand for it (its minimizer) and turns that piece into a
   number (a hash); neighbours that share a minimizer share one lookup.
4. **Look up.** The hash says where in Kraken 2's 16 GB table to look, and so which of the four memory channels to ask; up to 256 lookups are under way at once, and each answer names a
   taxon (a species or a larger group) or says "not found".
5. **Vote.** The lane counts how many k-mers point to each taxon, and one of 8 vote engines picks the taxon whose path up the taxonomy tree collects the most votes; if several tie, it
   takes their closest common ancestor.
6. **Return.** The results go back to the host in the order the reads came, and the host writes one line for each read pair.

**What the figure leaves out.** The answers of step 4 go back to the lane the read is in, which counts them; the figure draws the arrow straight to the vote. The very rare read with more than
8 different taxa is finished by the host. With the small (0.66 GB) index the memory is the limit, not the transfer. [Where each box is in the RTL, and where each number is from](docs/media/architecture/README.md).

## The bug that passed every test

Our k-mer core passed every simulation and met timing, yet its hashes were wrong on the card. The cause was a one-line multiply that Vivado 2024.2 built with one register too many; here are the hunt, a small reproducer and the
netlist check we now run before every bitstream: **[The multiplier that was right only when nothing moved](docs/articles/multiplier/README.md)**.

## Limits

- Kraken 2's defaults only: no confidence threshold, no `--quick`, no quality masking, no protein search, no reports ("Scope and non-goals").
- **One card, one host, one bitstream.** The core was not run on another board, and nobody outside the lab has run it yet.
- **One session per setting, short passes, at most 8 M pairs.** The headline session's range overlaps that of the session before it, 21.8 M (20.1–27.3) ("Two sessions, and why the later one is the headline"). The whole-sample run
  of 133 M pairs ("A whole sample") is one session too.
- **The index must fit the card's 16 GB of DDR4** (Standard-16 does). Kraken 2 on a host with enough memory can use the far larger full indexes; this card cannot.
- Kraken 2's `--memory-mapping`, which saves it the copy of the index at the start, was not measured; it could shorten Kraken 2's first runs.
- The match with Kraken 2 is shown for the calls. A flipped DDR4 bit that changes no vote changes no record and would not be seen in a pass; the whole table is read back and compared after every measured pass.
- The engine's own rate on silicon is not measured ("What was measured").
- Known erratum of the measured bitstream: for one clock cycle after an `ABORT` of an idle engine, `STATUS.BUSY` still reads 0 (seen in simulation, not on the card); the host tools discard one read (`docs/rtl.md` §2.5).
- **Energy is not measured** and nothing is claimed about it. The method is written down in `docs/energy_method.md`.
- The host tools ask for the lab's card checkout and lock before they touch a device ("On a card").
- "First published FPGA implementation found by our searches" (`docs/comparators.md`), not "first".

**State: first public version, December 2026.** Gates 0–2 are closed; Gate 3 is this publication.

## Against Kraken 2 on labhost, the card's host

The same 8,000,000 `hmp_mock` pairs and the same index, both checked by sha256. Kraken 2 (tag 2.17.2; the binary reports 2.17.1) on the card's own host, reads and database in
`/dev/shm`, 15 / 15 repetitions on a quiet host by the rule of that day (**lab**, 2026-12-24 UTC; three of them would fail the later rule, below). Rate = pairs ÷ Kraken 2's own classification time, so both sides leave out the loading of the index. The card's
side is session P6.

| Kraken 2 threads | M pairs/s, median (min–max) | Wall time with the index load, s | Card ÷ Kraken 2 (**derived**) |
|---:|---:|---:|---:|
| 1 | 0.082 (0.081–0.083) | 99.08 | |
| 8 | 0.595 (0.565–0.603) | 14.64 | |
| 16 (its best median) | 1.088 (0.935–1.141) | 8.58 (8.19–9.82) | **22.2 × (21.0–29.6)** |
| 32 | 1.014 (0.971–1.035) | 9.17 | |
| 48 (the pairing `MEASUREMENT.md` names) | 0.988 (0.986–1.002) | 9.38 | **24.4 × (23.9–28.0)** |

A ratio's range is the slowest card pass over the fastest repetition to the fastest over the slowest. With P4's 21.8 M pairs/s the two ratios are 20.0 × and 22.1 ×.

**Read the ratio with these limits:**

- **The index is already loaded on the card.** For one run from the files on, see the end of this section: Kraken 2 is faster.
- **Classifications only.** Kraken 2 writes all five output columns; the card's timed passes write columns 1–4. The one pass with column 5 ran at 6.72 M pairs/s, about
  **6.2 ×** Kraken 2's best median (**derived**, one pass, not a median).
- **Part of the ratio may come from the reader.** Kraken 2 loads its input blocks inside one critical section (`classify.cc:534`), `km_host` parses in parallel. The share was not measured.
- **Three of the 15 Kraken 2 repetitions would not count as quiet under the later rule (K-32, `MEASUREMENT.md`):** 16 threads repetition 3, 8 threads repetition 1 and 32 threads repetition 2. A process
  of another project, at 106–110 % of a thread, is in the host sample after or before each. K-32 came after the baseline and is not applied backwards, so the rows stay as recorded; the card's session P6 was judged by it.
- **What that does to the ratio.** The 16-thread repetition is the slowest of its three (8.56 s; the others 7.01 and 7.35 s), which can only favour the card: with it as fast as the fastest the ratio would be **21.2 ×** (**derived**). A standing video-capture process at about 95 % of a thread ran throughout, on both sides.
- At 48 threads Kraken 2 leaves no CPU idle, so each competing thread costs it about 2 % (**derived**; at most 8.2 % at the quiet rule's load limit), in the card's favour.
- The baseline was taken once, before the host software changed; it does not use that software. The card also uses 32 threads of the same host.

### One run from the files on

From the index and FASTQ files to the last output line, on the headline cut. The index files were **already in `/dev/shm`**, for the card's runs as for Kraken 2; reading them from a disk comes on top for both.
**No such run was timed as a whole on this cut** (on the whole sample below it was). The card's times are sums of measured parts (**derived, provisional**; `evidence/gate3/figures/figures.md`): the loader's process up to the first DMA (loaded host), the table's DMA
(7.1 s) and the whole `km_host` process (1.1 s, of which 0.46 s before the clock starts and 0.37 s after it stops).
**Not measured and not in the sums:** the writes of the 62,382 taxonomy nodes and of the control registers after the table's DMA. The programming of the card and the readback check are left out too.

| Run | Does a shipped command do this? | Card, s | Kraken 2 at 16 threads, wall time, s | |
|---|---|---:|---:|---|
| first, hashing the index and writing the cache | nearly: a first `sw/km_session.py` run does the same work, but hashes first and prepares then | 91.5 (88.1–93.2) | 8.58 (8.19–9.82) | **Kraken 2 is faster** |
| first, no cache and no hashing | **no** | 32.3 (27.7–32.4) | 8.58 (8.19–9.82) | **Kraken 2 is faster** |
| later, with the cache, the files recognised without hashing | **no**: only a direct call of `load_full` in `sw/km_load.py` | 8.6 (8.6–8.7) | 8.58 (8.19–9.82) | **no win shown**: inside Kraken 2's range, and a part is missing from the card's sum |
| later, table still on the card (`km_host` alone, from start to exit; **silicon**) | yes, inside a session | 1.1 | 8.58 (8.19–9.82), 7.35 of it classification | the case of the ratios above |

`sw/km_session.py` hashes the 16 GB index in **every** run, later ones too: 71 s on one thread (**lab, provisional**, one measurement on a loaded host, `evidence/gate3/prep/prep_time.txt`). So with the shipped
commands Kraken 2 is faster whenever the table has to be loaded. An optional readback of the whole table takes about 15 s (**silicon**).

### A whole sample: 133 million pairs of a Cotija cheese

All 133,229,485 pairs of the public run ENA `SRR2081070` (2 × 101 bases, Standard-16 index, one BCU-1525, 8 vote engines at 250 MHz, 32 host threads, host path included, files in memory; 2026-12-26). Both sides ran at normal priority
on a host that was not idle: the 1-minute load before these runs was 4.0–7.8 of 48 threads, highest before Kraken 2's three; the session is described in [its record](evidence/gate3/sample/2026-12-26c/README.md).

| | Card, s | Kraken 2 at 16 threads, s | Ratio (**derived**) |
|---|---:|---:|---:|
| index already loaded, columns 1–4 (**silicon**, three passes); Kraken 2 writes all five | 4.57 (4.42–4.80) | 119.9 (119.6–125.6), its own time | **26.2 × (24.9–28.4)** |
| first run as one process, index prepared and loaded, columns 1–4 (three runs, **provisional**) | 74.8 (74.6–81.9) | 122.4 (121.3–140.0), whole process | 1.6 × |
| first run, all five columns (one run) | 100.3 | the same | 1.2 × |
| index already loaded, all five columns (the classification alone, one run) | 17.8 (41.5 in a second pass, probably short of memory) | 119.9, its own time | 6.7 × (2.9 ×) |
| later run, prepared index cached (one run) | 19.2 | the same | 6.4 × |

- **On this sample the card's first run is shorter than Kraken 2's, provisionally:** one of the card's three first runs and one of Kraken 2's 16 M-pair runs were not on a quiet host. The crossing interpolated from these runs is at 78.9 M pairs (69.3–87.8; **derived, provisional**).
- **Files and output:** both sides read uncompressed FASTQ from memory; `km_host` reads no `.gz`. Kraken 2 wrote to `/dev/null`, the card's runs to files in memory.
- **Two earlier sessions the same day were void** and gave no card figure: a stall in the transfer to the card failed a check. After them the priority of both sides, the load that counts as quiet (4.0 to 8.0) and the stall limit for long passes were changed, the stall limit after seeing the data (`MEASUREMENT.md`, "A whole sample").
<img src="docs/media/sample/cotija.svg" width="640" alt="Bar charts of what Kraken 2 and ReadRacer find in the Cotija sample, as shares of read pairs: Lactiplantibacillus 24.2 %, Weissella 16.2 %, Leuconostoc 10.5 %, unclassified 13.4 %.">

*Read shares under one index, not abundances. [The sample, the chart and its cautions](docs/media/sample/README.md).*

- Every call equals the model's, which equals Kraken 2's on all pairs; the five-column output equals Kraken 2's byte for byte (**silicon**).
- Not counted: programming the card and the readback of the table (about 15 s).

## Comparators from the literature

None of these is a figure of this core, and none is a denominator above: other machines, databases and reads. Each was re-derived from its source; `docs/comparators.md` has every row, page and condition.

| Figure | Value, in the source's unit | Conditions | Source | Tag |
|---|---|---|---|---|
| Kraken 2 query, RefSeq 202, HiSeq / MiSeq (single-end) | 130 / 87 M reads/min | 80 threads, 2 × Xeon E5-2698 v4, RAM drive, 10 M reads; database load excluded (MetaCache-GPU paper, Table 4) | Kobus et al., ICPP 2021, read as [arXiv:2106.08150v1](https://arxiv.org/abs/2106.08150), Table 4 | preprint |
| Kraken 2 query, RefSeq 202, KAL_D (paired) | 74 M reads/min, **mates** counted | same; 26,114,376 sequences read as pairs | Kobus et al., ICPP 2021, read as [arXiv:2106.08150v1](https://arxiv.org/abs/2106.08150), Table 4 | preprint |
| MetaCache-GPU, 8 × V100, RefSeq 202, HiSeq / MiSeq / KAL_D | 305 / 215 / 435 M reads/min (KAL_D: mates) | a different classifier, no identical-output claim | Kobus et al., ICPP 2021, read as [arXiv:2106.08150v1](https://arxiv.org/abs/2106.08150), Table 4 | preprint |
| Kraken 2 paper | "over 93 million reads per minute while using 16 threads", paired; most naturally read as mates | 32 vCPU Xeon 2.3 GHz, simulated reads, RAM filesystem (Wood, Lu, Langmead, Genome Biol 2019) | Wood, Lu, Langmead, Genome Biology 20:257 (2019), [doi:10.1186/s13059-019-1891-0](https://doi.org/10.1186/s13059-019-1891-0) | peer-reviewed |
| KrakenOnMem, Sieve | processing-in-memory designs (simulated / kernel only), not FPGA | abstracts | ICS 2022, [doi:10.1145/3524059.3532367](https://doi.org/10.1145/3524059.3532367); Wu et al., ISCA 2021 | peer-reviewed (abstract) |
| FPGA Kraken-style classifier | none found by the searches listed | "first found by these searches", not "first" | `docs/comparators.md`, "No FPGA result" | — |

Conversions into this core's unit (**derived**, `docs/comparators.md`). MetaCache-GPU KAL_D: 435 M mates/min = 217.5 M
pairs/min = 3.625 M pairs/s. Kraken 2 paper: 93 M mates/min ≈ 46.5 M pairs/min ≈ 0.775 M pairs/s.

## Build

Whole shell, **post-route**, 4.000 ns, `xcvu9p-fsgd2104-2L-e`: build002_r_Explore WNS +0.021 ns over the whole design (a DDR4 controller clock) and +0.026 ns on the engine clock, WHS +0.009 ns.
Utilisation: 294,778 LUT (24.9 %), 331,841 FF (14.0 %), 256.5 BRAM36 (11.9 %), 160 URAM (16.7 %), 600 DSP (8.8 %); reports in `evidence/gate2/t12b/build002/r_Explore/`.

Bitstreams are not committed. To make one (Vivado 2024.2 with a licence for the VU9P; from the core's directory, which holds `common/`):

```
export VIVADO_SETTINGS=/path/to/Vivado/2024.2/settings64.sh
SYNTH_ONLY=1 synth/scripts/launch_build.sh build100                                   # fetches the GPL board files; synthesis
synth/scripts/netlist_gate.sh synth/out_build100 /path/to/new/work_dir                # simulates the synthesised netlist
synth/scripts/launch_rolls.sh build100 Default Explore ExtraNetDelay_high AltSpreadLogic_high       # placement and routing, four at once
```

**These scripts are written for our build host:** they refuse to run where `hostname -s` is not `labhost` or the value of `KM_BUILD_HOST`, and `launch_rolls.sh` starts its jobs through our job scheduler (`agentctl`), and so must `launch_build.sh`. Elsewhere
change the host name; `KM_NO_AGENTCTL=1` lets `launch_build.sh` run without the scheduler, `launch_rolls.sh` needs a stand-in for it (`KM_AGENTCTL`). The netlist gate also needs the main index and generated test files; its header names them.

**Do not skip the netlist gate.** build001 passed every timing and constraint check and gave wrong hashes on the card, because Vivado 2024.2 mis-built an inferred 64-bit multiply; RTL
simulation cannot see that. Without the gate's record the build scripts release no bitstream and `sw/km_session.py` programs none. The gate's vectors hold no ABORT at random cycles.
A rebuilt bitstream has another sha256 and needs its own vector session before anything is measured with it. Rolls differ: one of our four missed timing.

## Reproduce

The host tools need an x86-64 CPU with AVX2.

`sw/reproduce.sh` (its `--help` has the tools needed and every option) prints each check and fails on a mismatch. Nothing in `quick` and `all` touches a card:

```
git clone https://github.com/coreyhahn/readracer && cd readracer
sw/reproduce.sh quick        # figures from the CSVs; host tools built and tested; the 702 vector cases in Verilator
sw/reproduce.sh all          # also: 38.7 GB of public data, the model against Kraken 2, the vectors regenerated
sw/reproduce.sh expect long  # after `all`: the expected values of the read cuts; random initial states; the real host tools on the simulated card
```

| Stage | Shows | Needs | Time in our clean run |
|---|---|---|---:|
| `figures` | every published rate, ratio and cold run, again from the committed CSVs; the main ones as quoted in the READMEs; the images against the same data | uv | 4 s |
| `tools` | `km_host`, session driver, checker, loader: every test file of `sw/tests`; scripts' self-tests | g++ | 7 min |
| `sim` | the 702 vector cases bit-exact on the engine, 18 directed cases, the engine behind a model of the PCIe shell; cycle counts as in our logs | Verilator 5.020 | 12 min |
| `fetch` | two indexes, two read sets, every sha256 | 65 GB of disk | 8 min (the check alone; our first download took about 90 minutes) |
| `model` | the model's output equal to Kraken 2's on 1,000,000 pairs; all vector sets regenerated | Kraken 2 tag 2.17.2, 40 GB of memory, 17 GB more disk | 17 min, before the set `real` had an index of its own |
| `expect` | the expected values of six read cuts, equal to the committed counts; `km_host`'s output equal to Kraken 2's | after `fetch`; Kraken 2 | 8 min, and about 10 more to make the values |
| `long` | 40 runs from random initial states; the real host tools on the simulated card, with 10 planted faults caught | after `expect` | 15 min |

The second half of `long` (`sw/live.sh`) refuses to run on a host that is not named `labhost`; set `KM_BUILD_HOST` to your host's name.

Clean run of all seven: `evidence/gate3/2026-12-25_reproduce/README.md`; the check of the images and some tests were added after it. It used data already on the host and our lab's machine; nobody outside the lab has run it yet.

### On a card

`sw/reproduce.sh --card card --bit FILE --expect-sha256 H` programs a BCU-1525 over JTAG (volatile, never its flash), runs the vector session and then the two measurement sessions. It never runs
without `--card`, and `sw/reproduce.sh card_check --bit FILE --expect-sha256 H` tells beforehand what is missing. The conditions are in `--help`, "The card stage". This stage was tested on stubs only; our sessions were started with the same `km_session.py` commands by hand.

**Three helpers of our lab are not in this repository**, and without equivalents the stage refuses:

- `cardctl`: `may-use pcie --project kmer` exits 0 when the card is reserved for you; `exec pcie --project kmer --no-lock -- CMD` runs CMD with `CARDCTL_CARD=pcie` and `CARDCTL_PROJECT=kmer`;
- `board_lock.py` in `KM_BOARD_LOCK_DIR`: an exclusive lock over everything that opens the card;
- `KM_PROGRAM_FPGA`: a script that takes the card off the PCIe bus, programs it and rescans the bus, all in one hold of the lock, and `KM_PCIE_HELPER`, its root part. A JTAG
  programming of a card that is still on the bus can hang the host.

**`sw/km_session.py` is also tied to our card and host**, in `mig_readback`: set `KM_JTAG_SERIAL` to the USB (JTAG) serial of your card, and `VIVADO_SETTINGS` to your Vivado's `settings64.sh`; `KM_CARD_PCI` is the card's PCIe address.

The stage `expect` makes the expected values the sessions need. Rates also need a Kraken 2 baseline of your own host (`sw/cpu_baseline.sh`); our ratios say nothing about another host.
The commands of every log, build and session of ours are in `evidence/gate2/README.md`.

## What was measured

Method, fixed before the RTL: `MEASUREMENT.md`. Every figure of this section and of "Against Kraken 2 on labhost" is in `evidence/gate3/figures/figures.md` (session P6) or
`evidence/gate2/figures/figures.md` (sessions P4 and P5); `sw/km_report.py --check` recomputes both from the committed CSVs.
It also looks for the main ones, sentence by sentence, in this page; a wrong number outside those sentences it does not see.

**Conditions (silicon).** One BCU-1525 (the lab's PCIe card, `CARD0`) in a host with two Xeon E5-2650 v4 (48 threads); bitstream build002_r_Explore, sha256 `ebe251d9…0995`; **16
lanes, 64 lookups in flight per channel (256 over four), 8 vote engines**; engine clock 250.003 MHz as measured; **32 host threads**; reads in `/dev/shm`,
output to `/dev/null`. Each cell is the median (minimum–maximum) of the three passes of one session.

| Read set, cut, index | Session | End to end, **host path included** | Engine window | Engine without input | DDR4 lines, share of 321.6 M/s |
|---|---|---:|---:|---:|---:|
| `hmp_mock`, 8 M pairs, main (**headline**) | P6 | **24.2 M pairs/s (24.0–27.7)**, 4.88 Gbases/s | 28.2 M (27.6–33.8) | 46.8 % | 54.8 % |
| `zymo_mock`, 1 M pairs, main | P6 | 16.7 M pairs/s (16.3–17.1) | 24.8 M (23.3–26.9) | 35.4 % | 68.0 % |
| `hmp_mock`, 1 M single-end, main | P6 | 29.8 M reads/s (25.7–29.9) | 45.2 M (42.6–51.1) | 47.0 % | 44.0 % |
| `zymo_mock`, 1 M single-end, main, **provisional** | P6 | 25.0 M reads/s (22.5–26.1) | 48.3 M (43.5–60.5) | 16.4 % | 66.2 % |
| `hmp_mock`, 1 M pairs, small | P5 | 4.79 M pairs/s (4.63–4.96) | 5.28 M (5.26–5.28) | 0.0 % | **96.9 %** |

- "main" is the 16 GB Standard-16 index, "small" the 0.66 GB Viral index, both of 2026-10-22. `hmp_mock` is ENA run SRR2822457, `zymo_mock` ERR10162502.
- **End to end** runs from opening the FASTQ to the last output line. It leaves out the programming, the table load and the host tool's start-up (the
  list is in `evidence/gate2/README.md`).
- **The engine window is not the engine's own rate.** It leaves the host path out of the clock, but the host feeds the engine meanwhile. The mode
  that would measure the engine alone (reads already in the card's DDR4, `MEASUREMENT.md` figure 2) is not built.
- **Why one row is provisional:** in two of its three passes another project's process was busy on the host (load average before the passes 1.90, 2.40 and 3.26, under the
  rule's 4.0). All three passes stay in the row; it is in no comparison.
- **Every row is short:** 0.29–0.33 s a pass on the headline cut, 33–61 ms on the 1 M main-index cuts, about 0.2 s on the small index. The host's load average before the three headline
  passes was 3.95, 4.00 and 3.79; the rule allows 4.0.

### Two sessions, and why the later one is the headline

| Session | Host software | `hmp_mock` 8 M pairs, end to end |
|---|---|---:|
| **P4**, 2026-12-24 (UTC), Gate 2 | 512 KiB transfers, some across the input ring's end | 21.8 M pairs/s (20.1–27.3) |
| **P6**, 2026-12-25 | 1 MiB transfers, ended at the ring's end | **24.2 M pairs/s (24.0–27.7)** |

Same card, bitstream, reads, index and thread count; each session has its own programming, and no figure mixes the two. **P6 is the headline because it measures the host software that is
published here.** After Gate 2 closed, and before any later card run, it was decided to improve the host software first and to publish then (`NEXT_SESSION.md`, 2026-12-24). It was not picked for
being the higher of two runs of the same thing. Read it with this in mind:

- **The two ranges overlap** (20.1–27.3 and 24.0–27.7), and one measurement session per setting was run. How much sessions of the same setting differ is not known.
- The two settings were chosen after a bring-up test on this same cut, where 1 MiB with the cut was the fastest of three settings at **25.5 M pairs/s** (24.2–25.9; **silicon, bring-up,
  provisional**: passes 1 and 3 were not on a quiet host, load before the passes 3.50, 3.83 and 4.03, and none of the other two
  settings' passes was, at loads of 4.13 to 7.34; no published figure). P6 was then a new session and gave less.
- P4's other rows, all quiet: `zymo_mock` 1 M pairs 12.6 M pairs/s (12.5–14.5), single-end `hmp_mock` 27.1 M reads/s (25.7–32.0), `zymo_mock` 23.2 M reads/s (22.6–25.2). Only the ranges
  of `zymo_mock` pairs do not overlap with P6's.
- P6's rows are judged by a stricter quiet rule than P4's (a busy process outside the job scheduler counts since 2026-12-24).

### What limits the rate

- **On the main index, the way from the host.** On the headline cut the engine waited for input for 47 % of its window (median). 88 of 90 later batches lay packed before the last transfer of the batch before them
  had ended, so there it is the transfer to the card and not FASTQ parsing. Within a batch the input moved at 2.8–3.5 GB/s, against about 5.6 GB/s for the engine's
  simulated rate (**derived** from the stamps of `km_host`). On the 1 M cuts parsing counts as well.
- **On the small index, the DDR4:** 311.7 M random 64 B lines/s, 96.9 % of what `hbm_sweep` measured on the same card (321.6 M, **silicon**).
- The engine alone is simulated at 49.8 M pairs/s on `hmp_mock` and 33.3 M on `zymo_mock` (**sim**, 250 MHz and the DDR4's rate assumed, host path left out).
  No measured pass reached that.

## Scope and non-goals

An FPGA core that reproduces Kraken 2's metagenomic read classification. The database is the 16 GB hash table, held in
the four DDR4 channels of a BCU-1525. The goal is the same output as Kraken 2, measured against Kraken 2 on the same
host's 48 threads (CHARTER). The contract is `docs/arch.md`, and the measurement method,
fixed before any RTL, is `MEASUREMENT.md`.

In scope (`docs/arch.md` §1): nucleotide Kraken 2 databases with a 32-bit cell and the default `k` 35, `l` 31, spaced
seed and toggle mask. Single-end and paired reads. Kraken 2's defaults: `--confidence 0`, `--minimum-hit-groups 2` (the
wrapper's), no `--quick`, no quality masking. For every fragment the model reproduces the whole five-column output
line. The RTL returns a 128-bit CALL record per fragment (columns 1–4), plus TRACE records (column 5) in TRACE mode.

Out of scope: confidence thresholds other than 0, `--quick`, quality masking, translated (protein) search, the 40-bit
cell, reports (`-R`), the classified / unclassified sequence outputs, daemon mode. A database that does not match is
refused, not approximated (§2.4).

Units used throughout: a **fragment** is a **pair** in a paired run and a **read** (mate 1) in a single-end run. Kraken 2
counts a pair as one "sequence" (`classify.cc:588`). The MetaCache-GPU and Kraken 2 papers count **each mate** as a
read (`docs/comparators.md`, "Unit warning"). Every figure on this page says which unit it uses.

## How it was built and checked

Four gates: model and vectors, RTL bit-exact in simulation, silicon, published. Each has its evidence index. What the silicon gate established and where it left its plan is in the lab's internal plan, which is not in this copy.

<details>
<summary><b>Gate by gate:</b> what Gates 0 and 1 established, resources, the prediction, the first CPU rows</summary>

### What Gate 0 established

| Item | Result | Evidence |
|---|---|---|
| Oracle | Kraken 2, built by the owner from tag 2.17.2 into `~/opt/kraken2-2.17.2` on labhost; **tag 2.17.2 (the binary reports 2.17.1)**, source commit `8c190b1b668825935dbf6dee5f969227dc8269bb`, `classify` sha256 `ec8fccc987eb803a66822ebb21cf688521ba340938fb518ba46c2160a4aa66ce` (ruling K-21) | `evidence/gate0/oracle/oracle_version_2026-11-27.txt`, `evidence/gate0/model_vs_oracle/README.md`; enforced by `sw/oracle.sh` (exit 6 for any other build) |
| Data | main index Standard-16 of 2026-10-22 (`hash.k2d` 16,000,000,032 B, sha256 `5ad463b2…17742a79`); small index Viral of 2026-10-22 (664,451,688 B); `hmp_mock` = SRR2822457, 15,396,579 pairs; `zymo_mock` = ERR10162502, 7,592,469 pairs (ENA's 15,184,938 counts mates); 1,000,000-pair cuts of both; the 8,000,000-pair `hmp_mock` cut; all pinned by sha256 | `evidence/gate0/data/README.md`, `downloads.sha256`, `read_counts.txt` |
| Contract | index formats, scanner, hash, lookup, vote, output line, transcribed from the 2.17.2 source with `file:line`; DDR4 layout (main index: `max_run` 254 cells, `OV` 17 lines, four slices of 62,500,017 lines against 2^26: fits); read framing; CALL / TRACE records; `T_MAX` = 8 | `docs/arch.md` §1–§12, `evidence/gate0/formats/`, `evidence/gate0/sizing/runs_main.txt` |
| **Model against the oracle** | **byte-identical output on 24 of 24 runs**: `hmp_mock` and `zymo_mock` × main and small index × single-end and paired at 1,000,000 fragments (8 runs, oracle at 1 and 8 threads, identical), the 8,000,000-pair `hmp_mock` cut on the main index (paired, oracle at 1 and 8 threads), and 15 reader-input runs of 13 distinct FASTA / FASTQ corner-case inputs (oracle at 1 thread; `odd.fa` / `odd.fq` also on the main index). No model change was needed. This compares two programs' outputs; it is not a speed figure. | `evidence/gate0/model_vs_oracle/README.md`, `step4_2026-11-27/` |
| Vector sets | five sets, **702 cases, 3,382,419 B**: `synth` 240, `edge` 70, `layout` 30, `paired` 62, `real` 300. Every case carries the oracle's own line, equal to the model's (702 / 702). They were generated from oracle-built databases (`tiny`, `small`, `capped`) and, for `real`, `ncbi22`. `real` was replaced on 2026-12-26: the same 300 read pairs, now against an index built from 22 public NCBI genomes (`ref/gen_ncbi_db.py`) with Standard-16's geometry; until then its images were excerpts of Standard-16 itself, which states no licence. `gen_vectors.py --check` prints `VECTORS OK (702 cases)`. | `tb/vectors/<set>/MANIFEST.sha256`, `evidence/gate0/vectors/README.md`, `evidence/gate0/synth_db/` |
| Comparators | re-derived from their sources, tagged (below); no FPGA Kraken-style classifier found | `docs/comparators.md`, `evidence/gate0/comparators/` |
| CPU baseline | **provisional** rows only (below); measured on a quiet host at Gate 2 ("Against Kraken 2 on labhost") | `evidence/gate0/cpu_baseline/README.md` |
| Measurement method | the end-to-end rate is the headline, with the engine rate always beside it, compared with `sequences ÷ oracle_s` at 48 threads on a quiet host (rulings K-15, K-26) | `MEASUREMENT.md` |

### What Gate 1 established

Plan `PLAN_GATE1.md` (its "What Gate 1 established" has the deviations and rulings), RTL spec `docs/rtl.md`, evidence
index `evidence/gate1/README.md` (every log, the reproduce commands). **No figure in this section is silicon.**

| Item | Result | Evidence |
|---|---|---|
| RTL | 20 SystemVerilog files in `rtl/`; km_top = 16 lanes (4 symbols per cycle each), 4 Barrett home units, 4 probe engines (64 lookups in flight each, AXI4 reads of 64 B lines), **8 vote engines** on 4 URAM parent-array copies, an in-order record merger; one clock; NL 16 / NV 8 / NHM 4 / TAGS 32 / KCTX 64 | `rtl/`, `docs/rtl.md` |
| Bit-exact (**sim**) | all 702 cases, every record, lookup multiset and counter, under four memory models × 2 seeds × 4 batchings (TRACE on and off): `SETS 20/20 PASS`, NL 16 at NV 8 and NV 4, `DIRECTED 12/12 PASS` (malformed, oversize, probe overrun, corrupt taxa, long TRACE / probe at the head, batch edges, CSR, late `tlast`, ABORT); unit testbenches; `-Wall` clean on 24 lint targets; all at HEAD `ef486aa9` dirty=0 from a clean tree (evidence commit `93311b4a`) | `evidence/gate1/t1`–`t10/` |
| Mutants | full chain `KILLED 19/19` + 2 equivalent, control 22 / 22; unit campaigns all killed (one more equivalent) | `evidence/gate1/t11/mutants/summary.txt` |
| Timing (**post-route OOC**, 4.000 ns) | **km_top NL 16 / NV 8 meets: WNS +0.037 ns (default flow, 252.3 MHz); best of five placement rolls +0.089 ns (255.7 MHz)**; internal WHS +0.010; every block meets alone (worst km_net +0.299 ns); km_probe also at 3.332 ns (+0.691). Four timing fixes (the plan allowed two) | `evidence/gate1/README.md`, `evidence/gate1/t12/` |
| Throughput (**sim**, see the conditions below) | `hmp_mock` 49.79 M pairs/s (96.9 % of the 51.4 M prediction), `zymo_mock` 33.29 M (91.4 % of 36.4 M), memory-bound | `evidence/gate1/t13/README.md` |

Throughput conditions: km_top NL 16 / NV 8, engine clock **250 MHz assumed** (km_top meets it post-route OOC, without the Gate 2 shell), **host
path excluded**, the four DDR4 channels modelled at hbm_sweep's **silicon** 80.41 M random lines/s each with a fixed
latency, carrying lookups only (resident-read traffic not included), the first 10,000 pairs of each 1 M-pair cut,
main index, TRACE off. A simulation of the engine against a memory model; not a measurement of this core.

**Resources** (**post-route OOC**, `xcvu9p-fsgd2104-2L-e`, Vivado 2024.2, clock `clk` at 4.000 ns, zero port delays,
no shell; report timestamps in `evidence/gate1/README.md`). VU9P totals: 1,182,240 LUT, 2,364,480 FF, 2,160 BRAM36,
960 URAM, 6,840 DSP.

| Block (one OOC run) | per km_top | WNS ns | LUT | FF | BRAM36 | URAM | DSP |
|---|---:|---:|---:|---:|---:|---:|---:|
| **km_top NL 16 / NV 8 / NHM 4 (as built, default flow `out_ooc_top_07`)** | 1 | **+0.037** | 167,049 | 131,879 | 104.5 | 64 | 716 |
| km_top, best placement roll (`out_ooc_top07_ExtraNetDelay_high_01`) | 1 | +0.089 | 167,105 | 131,002 | 104.5 | 64 | 716 |
| km_lane (before timing fix 4) | 16 | +0.518 | 7,774 | 5,653 | 6 | 0 | 40 |
| km_net NL 16 / NHM 4 (incl. 4 km_home) | 1 | +0.299 | 8,914 | 7,859 | 0 | 0 | 76 |
| km_home (before timing fix 4) | (in km_net) | +0.422 | 525 | 668 | 0 | 0 | 19 |
| km_probe | 4 | +1.181 | 1,721 | 3,073 | 0 | 0 | 0 |
| km_vote + km_parent_ram (one engine, one copy) | 8 engines, 4 copies | +0.399 | 2,326 | 1,401 | 0 | 16 | 0 |
| km_rec | 1 | +1.544 | 1,316 | 813 | 0 | 0 | 0 |

The block rows are separate OOC runs; they are not meant to sum to km_top (km_top also holds km_unpack, km_dispatch,
km_csr and the vote arbiters, and a combined run places differently). km_top uses 14.1 % of the VU9P's LUTs, 5.6 % of
its FFs, 4.8 % of its BRAM36, 6.7 % of its URAM and 10.5 % of its DSPs. Timing fix 4 (lane output skids, km_replay's
registered element taxon, km_home's registered M / C; `docs/rtl.md` §2.1, §6.3, §4.2) came after the km_lane and
km_home block runs; their fix-4 versions are timed only inside km_top.

### Sizing prediction (derived; a prediction, not a result)

From `docs/arch.md` §11 and `evidence/gate0/sizing/sizing.txt`. The lookup statistics are **model** figures on the
1,000,000-pair cuts; the model has since matched the oracle, so they stand unchanged. The rates are **derived** from
hbm_sweep's **silicon** DDR4 rate (321.6 M random 64 B lines/s over four channels, 256 MiB working set per channel,
host path excluded). On the main index (3.725 GiB slices) they are an extrapolation, so they are a **prediction**.
Engine clock 250 MHz assumed, BURST 1, four lookup channels.

| Main index, paired | `hmp_mock` | `zymo_mock` |
|---|---|---|
| lookups per pair (**model**) | 6.102 | 8.582 |
| lines per lookup (**model**) | 1.0250 | 1.0296 |
| engine rate, host path excluded (**prediction**) | 51.4 M pairs/s (10.4 G bases/s) | 36.4 M pairs/s (9.3 G bases/s) |
| end-to-end rate, host path included (**prediction** of Gate 0, from lz4's **silicon** 5.1–5.8 GB/s host-to-card rate; **measured: 24.2 M and 16.7 M in session P6, 21.8 M and 12.6 M in P4**, above) | 45.5–51.4 M pairs/s | 36.4 M pairs/s |

Single-end engine rate (**prediction**): 102.7 M reads/s (`hmp_mock`) and 73.0 M reads/s (`zymo_mock`).

The engine rates count DDR4 lookups only. In resident-read mode, the reads and the CALL records add about 9 % channel
time on `hmp_mock` and 7.8 % on `zymo_mock` (**derived**, an estimate, §11 caveat).

### Kraken 2 on labhost, Gate 0 rows (lab, PROVISIONAL, superseded by the Gate 2 baseline)

From `docs/comparators.md`, "Our Kraken 2 rows", and `evidence/gate0/cpu_baseline/provisional_20261127T0344Z/`.

Conditions:
- Oracle: Kraken 2 at tag 2.17.2 (the binary reports 2.17.1).
- Index and reads: main index; the 8,000,000-pair `hmp_mock` cut, paired; both in `/dev/shm`.
- Output: `--output /dev/null`.
- Host: labhost, Xeon E5-2650 v4 @ 2.20 GHz, 48 threads, kernel 6.8.0-149-generic.
- Repetitions: 3 per row, after a 60 s settle.
- Host path: included (the oracle's own time includes FASTQ parsing and output formatting; the table load is
  excluded).
- Rate: `sequences ÷ oracle_s` (8,000,000 pairs ÷ the oracle's time), in **k pairs/s**, **derived** from `runs.csv`;
  M pairs/min in brackets, as `docs/comparators.md` gives it.

**Provisional:** labhost carried a 1-minute load average of 32–43 (`runs.csv`, 32.35–43.30) from other projects at every
row, against the quiet-host limit of 4.0, so no row is the comparator figure.

| threads | k pairs/s, median (min..max) [M pairs/min median] | `oracle_s` median | tag |
|---|---|---|---|
| 1 | 63.2 (55.5..65.1) [3.792] | 126.589 s | lab, provisional |
| 8 | 321.1 (287.4..399.3) [19.269] | 24.911 s | lab, provisional |
| 16 | 523.7 (501.5..540.2) [31.422] | 15.276 s | lab, provisional |

32 and 48 threads were not run then (labhost's 32-thread reservation; 48 needed the owner's quiet host).

</details>

<details>
<summary><b>The Gate 0 steps one by one</b> (<code>sw/reproduce.sh fetch model</code> runs these)</summary>

These are the steps as the lab ran them: on labhost, from the top directory of a clone. Every job longer than a minute runs under `agentctl`.
Jobs that open the 16 GB main index need `--mem 40G`; the CPU baseline needs `--mem 44G`. An agent installs nothing:
`sw/oracle.sh` only finds the owner's Kraken 2 and refuses any other build (exit 6). The steps below were followed in
a fresh clone on 2026-11-27 (`evidence/gate0/reproduce/2026-11-27/`, which has the command log, the times and the
peak memory of every step); the times quoted are from that run, on a host loaded by other projects.

```
ssh labhost
cd <clone>
source sw/env.sh                                   # kmpy = uv run --frozen python -I, one venv per host (made from uv.lock
                                                   # on the first call)
A="$HOME/lab/scripts/agentctl run --group fpga --nice 19"

# 1. data: indexes, reads, the 1 M and 8 M cuts into data/ (git-ignored); every file checked against its sha256 pin and
#    the publisher's md5. 38.7 GB in all (derived from the sizes in evidence/gate0/data/README.md); the reads took about
#    80 minutes from ENA, each index archive about 5 minutes (same README)
$A -- sw/fetch_data.sh all
#    On a host that already holds the data in another checkout O, link it instead of downloading it, then let `all`
#    check every pin, size and md5 (it downloads nothing when every file is there): 4.5 minutes in the reproduction
#    (every sha256 and md5 of the 38.7 GB recomputed), under 4 MB
sw/fetch_data.sh link O/data
$A --mem 4G -- sw/fetch_data.sh all

# 1b. the oracle: the OWNER's step, once per host (an agent never runs it). Kraken 2 tag 2.17.2 into ~/opt:
#       mkdir -p ~/opt
#       git clone --branch 2.17.2 --depth 1 https://github.com/DerrickWood/kraken2 ~/src/kraken2-2.17.2
#       git -C ~/src/kraken2-2.17.2 rev-parse HEAD      # expect 8c190b1b668825935dbf6dee5f969227dc8269bb
#       cd ~/src/kraken2-2.17.2 && ./install_kraken2.sh ~/opt/kraken2-2.17.2
#     (the binary then reports "Kraken version 2.17.1": the tag's VERSION file says so, ruling K-21)
#     Then anyone checks it: one line "ORACLE kraken2 Kraken version 2.17.1 .../classify sha256=ec8fccc9…aa66ce", exit 0
#     (exit 3 = absent; exit 6 = a classify that is not the pinned one, or another ~/opt/kraken2-* without the pinned one)
sw/oracle.sh check

# 1c. the three test databases tiny, small, capped (data/synth/, git-ignored), built by the oracle's kraken2-build from
#     seeded inputs, each twice to check it is reproducible (ruling K-19). The build log and *.k2d.sha256 go to a NEW
#     directory: gen_synth_db.py refuses an existing one (exit 2), so the committed evidence/gate0/synth_db/ is never
#     written. Seconds each (6.1 / 2.9 / 1.6 s in
#     the reproduction, the first including the venv), under 60 MB
for n in tiny small capped; do
  $A --mem 4G -- bash -c "source sw/env.sh; kmpy ref/gen_synth_db.py --name $n --out data/synth/$n --evidence data/reproduce/synth_db"
done

# 1d. the lookup statistics: eight model runs (both 1 M cuts x both indexes x paired / single-end; 4 at a time, 1 thread
#     each) into data/model_out/stats/ (git-ignored; the real vector set is selected from them). No JSON_DIR is given,
#     so nothing is summarised; `sw/run_stats.sh summarise <new dir>` writes the JSON summaries and sizing.txt into a new
#     directory and refuses one that holds them (the committed evidence/gate0/sizing/ is refused). About 5 minutes
#     (4:41 in the reproduction); peak 17.2 GB in the largest process, inside --mem 40G
$A --mem 40G -- sw/run_stats.sh run

# 2. the tests. The standard suite stays under 1 GB and checks the four small vector sets; the tests marked main_index
#    (among them the full --check, which regenerates the real set through its 16 GB index, and batch path = reference
#    path on the main index) are left out by default (pyproject.toml) and run separately with --mem 40G. The shell
#    scripts have their own self-tests (stub oracles and data in mktemp directories). Times: about 3 minutes for the standard suite
#    (325 passed, peak RSS 973,356 kB), about 4 minutes for main_index (10 passed, 3:37), half a minute for the
#    scripts (35 + 18 + 38 PASS); evidence/gate0/reproduce/2026-11-27/suite_*.time, script_tests.out
$A --mem 4G -- bash -c 'source sw/env.sh; kmpy -m pytest ref/tests -q -W error'
$A --mem 40G -- bash -c 'source sw/env.sh; kmpy -m pytest ref/tests -q -m main_index'
$A --mem 4G -- bash -c 'sw/test_oracle.sh && sw/test_fetch_data.sh && sw/test_cpu_baseline.sh'

# 3. model against the oracle, one comparison (prints MODEL == ORACLE, exit 0); a new --evd directory, since a tag
#    that already exists there is refused, and its own --work directory. Compare its sha256 with
#    evidence/gate0/model_vs_oracle/README.md (hmp_mock_main_paired: 4c0c2932…). About 2 minutes (1:42 in
#    the reproduction, peak 16.8 GB)
R=data/reads/hmp_mock/hmp_mock_1000000
$A --mem 40G -- bash -c "source sw/env.sh; kmpy ref/compare_oracle.py --db data/index_main/db --paired \
    --reads ${R}_1.fastq ${R}_2.fastq --evd data/reproduce_oracle --work data/reproduce_oracle_work \
    --tag hmp_mock_main_paired"

# 4. the vector sets: manifests checked and every set regenerated with the oracle from the databases of 1c and the
#    statistics of 1d; prints VECTORS OK (702 cases). Seconds (13 s in the
#    reproduction)
$A --mem 40G -- bash -c 'source sw/env.sh; kmpy ref/gen_vectors.py --check'
```

The full list of the 24 comparisons is in `evidence/gate0/model_vs_oracle/README.md`, "Step 4 commands". The CPU
baseline command is in `evidence/gate0/cpu_baseline/README.md`.

</details>

## Layout

The layout follows the lab's working rules:
- `sw/`: host scripts. `fetch_data.sh` is the only way data enters (or `link` from another checkout on the host);
  `oracle.sh` finds the owner-installed Kraken 2 and verifies it is the pinned one (ruling K-21); `cpu_baseline.sh`
  takes the CPU baseline; `host/` is `km_host`, the native timed tool; `km_session.py` drives a card session, `km_check.py` checks it,
  `km_card.py` and `km_load.py` talk to the card, `km_report.py` forms the figures; `reproduce.sh` runs the checks above; `cosim.sh` and `live.sh` run the host tools against the
  simulated shell; `run_stats.sh` the lookup statistics; `test_*.sh` are the scripts' self-tests.
- `tb/vectors/README.md`: a guide to the vector format and the matching rule (ruling K-18).
- `ref/`: the model `ref/kmer/`, its tests, `compare_oracle.py`, `gen_vectors.py`, the sizing.
- `tb/vectors/`: the five hashed sets.
- `docs/`: `arch.md`, `comparators.md`, `rtl.md` (the RTL spec, Gates 1 and 2), `energy_method.md`; `media/`: the images of this page, each with its script, data and
  limits; `articles/`.
- `rtl/`: the SystemVerilog (Gates 1 and 2); `tb/`: testbenches, `tb/Makefile` and `tb/mk/*.mk` (run on labhost), `tb/gen/`
  git-ignored; `synth/`: `ooc.sh`, `scripts/` (OOC, shell build, placement rolls, netlist gate), `constraints/`, `out_*` run directories
  (git-ignored; reports copied to the evidence).
- `evidence/gate0/` … `evidence/gate3/` (index and reproduce commands in each gate's `README.md`).
- `data/`: git-ignored.

Licence: Apache-2.0 (`LICENSE`); third-party sources and data in `NOTICE`.
