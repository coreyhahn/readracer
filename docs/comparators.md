<!-- SPDX-License-Identifier: Apache-2.0 -->
# kmer: comparators, re-derived from their sources

Written 2026-11-26; review fixes 2026-11-26. Rule (the lab's working rules, Flow discipline): comparators are re-derived from their sources before being
quoted, with dataset, thread count and device. Every figure below was read from the document named in its row
(fetch records and hashes: `evidence/gate0/comparators/README.md`). **Tags:** the CHARTER's comparator tags
(**peer-reviewed / vendor / lab / preprint**) say how the source was published; every row here is somebody else's
number, never silicon / sim / model of this core, and "their hardware" or "their simulation" is stated as a
condition in the row, not as the tag. A figure computed by us from published numbers is marked **derived**. Nothing is quoted from memory. Our own Kraken 2 rate on labhost
(tag **lab**, with load average) is a separate measurement: `sw/cpu_baseline.sh`; **provisional rows of 2026-11-27 are in the section "Our Kraken 2 rows" below**, the
quiet-host rows are the owner's run (`evidence/gate0/cpu_baseline/README.md`).

## Unit warning (read before comparing)

Two published sources count **each mate of a pair as one read**; Kraken 2 itself prints `Kseq/m`, where a pair is
one sequence.
- MetaCache-GPU: Table 2 lists KAL_D as "26,114,376" sequences (paired-end FASTQ; we read this as pairs, an inference
  from the arithmetic). Its Kraken 2 row is 42.6 s at "74"; 2 x 26,114,376 / 42.6 s x 60 = 73.5 M/min (**derived**),
  whereas 26,114,376 / 42.6 s x 60 = 36.8 M/min. The 435 for MetaCache-GPU on 8 GPUs (7.2 s) checks the same way.
- Kraken 2 paper: its Results say "we simulated 1 million Illumina 100 x 100 nt paired-end reads from each of the 50
  selected genomes, for a total of 50 million reads (25 million fragments)". So "reads" there are mates, and the
  Fig. 2 speed "over 93 million reads per minute" on those 50 M reads is most naturally read as mates, i.e. about
  46.5 M fragments/min = 46,500 Kseq/m in Kraken 2's own unit (**derived**). The paper does not state the unit of the
  93 explicitly; we say "most naturally read as" and no more.

Every comparison to our core states which unit it uses; the baseline script records the oracle's own `Kseq/m` and
`Mbp/m`, and the follow-up converts.

## Comparator table

All MetaCache-GPU rows: Kobus, Müller, Jünger, Hundt, Schmidt, "MetaCache-GPU: Ultra-Fast Metagenomic
Classification", ICPP 2021; read from **arXiv:2106.08150v1** (14 Jun 2021, https://arxiv.org/abs/2106.08150; the ACM
version was not read), page numbers are the PDF's. System (p. 8, Section 6): **DGX-1 Volta, dual-socket Xeon
E5-2698 v4 (2 x 20 cores, 2.20 GHz), 512 GB DDR4, 8 x Tesla V100 (32 GB HBM2 each)**, CUDA 11.0, GCC 9.3.0;
references, taxonomy and reads were loaded into a RAM drive; "Kraken2 and MetaCache (CPU version) were executed using
a maximum of **80 threads** incorporating simultaneous multithreading on the 40 cores". Kraken 2 version: not stated
in the paper. Database RefSeq 202: "all complete archaeal, bacterial, fungal and viral genomes from RefSeq Release
202", 15,461 species, 74 GB on disk (Table 1, p. 7); AFS31+RefSeq202: RefSeq 202 plus 31 All-Food-Seq genomes, 15,492
species, 151 GB (Table 1). Read sets (Table 2, p. 7): **HiSeq** FASTA single-end, 10,000,000 reads, length 19-101, mean
92.3 (10-species bacterial mock, Wood and Salzberg); **MiSeq** FASTA single-end, 10,000,000 reads, 19-251, mean 156.8
(same origin); **KAL_D** FASTQ paired-end, 26,114,376 sequences, 101/101/101 (sausage sample, AFS).

| figure | value | device / conditions | source (page / table) | tag |
|---|---|---|---|---|
| Kraken 2 query, RefSeq 202, HiSeq | 130 M reads/min (4.6 s) | 80 threads, 2 x Xeon E5-2698 v4, RAM drive, 10 M single reads | arXiv 2106.08150v1, p. 9, Table 4; times exclude database load (Table 5, p. 9, lists Kraken 2 "Load" 23 s / 63 s separately) | preprint (arXiv v1 read; ICPP 2021 version not read) |
| Kraken 2 query, RefSeq 202, MiSeq | 87 M reads/min (6.9 s) | same | same | preprint (arXiv v1 read; ICPP 2021 version not read) |
| Kraken 2 query, RefSeq 202, KAL_D | 74 M reads/min (42.6 s) | same; 26,114,376 sequences (read as pairs), each mate counted as a read (see unit warning) | same | preprint (arXiv v1 read; ICPP 2021 version not read) |
| Kraken 2 query, AFS31+RefSeq202, HiSeq / MiSeq / KAL_D | 147 / 102 / 83 M reads/min (4.1 / 5.9 / 37.8 s) | same | same | preprint (arXiv v1 read; ICPP 2021 version not read) |
| MetaCache CPU query, RefSeq 202, HiSeq / MiSeq / KAL_D | 53 / 19 / 81 M reads/min (11.4 / 31.2 / 38.9 s) | 80 threads; MetaCache is a different classifier (location lists, not taxon per minimizer) | same | preprint (arXiv v1 read; ICPP 2021 version not read) |
| MetaCache-GPU, 4 GPUs, RefSeq 202, HiSeq / MiSeq / KAL_D | 292 / 165 / 454 M reads/min (2.1 / 3.6 / 6.9 s) | 4 x V100; the AFS31+RefSeq202 database does not fit 4 GPUs (the paper's "-") | same | preprint (arXiv v1 read; ICPP 2021 version not read) |
| **MetaCache-GPU, 8 GPUs, RefSeq 202, HiSeq / MiSeq / KAL_D** | **305 / 215 / 435 M reads/min** (2.0 / 2.8 / 7.2 s) | 8 x V100 (32 GB HBM2 each), database split over GPUs | same | preprint (arXiv v1 read; ICPP 2021 version not read) |
| MetaCache-GPU, 8 GPUs, AFS31+RefSeq202 | 298 / 199 / 249 M reads/min (2.0 / 3.0 / 12.6 s) | same | same | preprint (arXiv v1 read; ICPP 2021 version not read) |
| MetaCache-GPU vs Kraken 2 | 1.9-6.2x (RefSeq 202), 2-3.3x (AFS31+RefSeq202) | paper's own summary | Section 6.2, p. 8 | preprint (arXiv v1 read; ICPP 2021 version not read) |
| Kraken 2 build, RefSeq 202 / AFS31+RefSeq202 | 72 min (40 GB DB) / 256 min (110 GB DB), 80 threads | build + write | p. 8 Table 3 | preprint (arXiv v1 read; ICPP 2021 version not read) |
| **Kraken 2 classification speed** | **"over 93 million reads per minute while using 16 threads"**, paired-end data; "reads" are mates there (see unit warning): most naturally read as about 46.5 M fragments/min (**derived**); the paper does not state the unit of the 93 | Genome Biology 2019 text (not the preprint). Fig. 2 legend: "50 million paired-end simulated reads with 16 threads" (Results: 50 genomes x 1 M 100x100 nt pairs = "50 million reads (25 million fragments)"); Methods: 32 Xeon 2.3 GHz CPUs (16 hyperthreaded cores), 244 GB RAM; reads and database copied to a RAM filesystem; database not named in the text (the Methods imply the strain-exclusion database) | Wood, Lu, Langmead, Genome Biol 20:257 (2019), doi:10.1186/s13059-019-1891-0; Results text before Methods, Fig. 2, Methods "Execution of strain exclusion experiments" (PMC6883579 HTML, saved; no page numbers; Table S1/S4 are supplementary and were not read) | peer-reviewed |
| Kraken 2 vs Kraken 1 | "over 5 times faster than Kraken 1"; superior thread scaling (1, 4, 16 threads) | same | same; Table S4 (supplement, not read) | peer-reviewed |
| KrakenOnMem (TL-PIM, memristor PIM table lookup in Kraken2) | average 61.3 % end-to-end speedup over Kraken2 (TU Delft record abstract); table-lookup-only speedups of 1386x over Kraken2 and 111x over Sieve (from a search-result snippet of the paper body at the TU Delft repository PDF, not from the abstract; the PDF itself was not read as a document, so no table is cited) | calibrated large-scale **simulation** for end-to-end; silicon prototype of the memory cell only, small scale; **not FPGA** | Shahroodi et al., ICS 2022, doi:10.1145/3524059.3532367 (TU Delft record read) | peer-reviewed (abstract; body via snippet) |
| Sieve (in-situ DRAM k-mer matching) | avg 326x / 32x over multi-core CPU / GPU for k-mer matching, most aggressive design, 74x / 48x energy | their evaluation method not read (abstract text via a catalogue record only); k-mer matching kernel only; **not FPGA** | Wu et al., ISCA 2021 (abstract only; paper not read) | peer-reviewed (abstract only) |

Not used, and why: MetaCache-GPU's KAL_D "74" is not a Kseq/m figure (above); the Kraken 2 paper's 93 is a
simulated-read throughput on a 32-vCPU 2.3 GHz Xeon at 16 threads, a different machine and read set from every other
row. Corrections to the research lead are listed in `evidence/gate0/comparators/README.md`.

## No FPGA result

Searches run 2026-11-26 (WebSearch, standard mode; the engine returned the pages listed in the evidence README):
"FPGA Kraken2 metagenomic classification accelerator"; "FPGA k-mer taxonomic read classification minimizer hash
table DDR4"; "hardware accelerator Kraken metagenomics KrakenOnMem Sieve processing-in-memory k-mer matching";
"FPGA metagenomic classification Bloom filter reads taxonomic profiling accelerator"; "FPGA near-memory
acceleration metagenomics k-mer classification HBM"; "FPGA k-mer counting accelerator genomics"; "FPGA taxonomic
classifier metagenomic reads Centrifuge CLARK Kraken hardware implementation".

**Result: no FPGA implementation of Kraken, Kraken 2 or any minimizer / k-mer taxonomic read classifier was found.
The CHARTER's "none on FPGA" stands (confirmed, with the limit that a search engine cannot prove absence).** What
exists is adjacent, and none of it is a Kraken 2-equivalent result:

- Processing-in-memory, not FPGA: KrakenOnMem (ICS 2022, **peer-reviewed**, memristor, simulated), Sieve (ISCA 2021, **peer-reviewed**, DRAM, k-mer
  matching kernel), ClaPIM (arXiv 2302.08284, **preprint**, abstract only, memristive classifier with *approximate* matching, 1.8x Kraken2
  throughput by its abstract).
- GPU: MetaCache-GPU (above), cuCLARK (CLARK on CUDA, **peer-reviewed** (BMC Bioinformatics record PMC5209836), abstract only, "up to 50 million reads per minute" on one Titan X per its
  abstract; different classifier).
- FPGA, adjacent: CoBloom (Duke, IISWC 2025; counting Bloom filter *insertion*, k-mer counting, hybrid CPU-FPGA);
  BunchBloomer (IEEE 2022; FPGA Bloom-filter accelerator on DDR); an FPL 2020 FPGA-CAPI k-mer counting co-design;
  McVicar, University of Washington PhD thesis 2018 (FPGA short-read aligner, ncRNA homology filter, HMC Bloom-filter
  k-mer counter; a two-species read classifier built **on the aligner**, no taxonomy, no throughput figure on the
  record page); an HBM-FPGA read pre-alignment filter (arXiv 2106.06433). They count k-mers, filter or align
  reads; none returns a per-read taxon from a minimizer-to-LCA table with Kraken 2's vote.

So the claim this core can make is "first published FPGA implementation found by these searches", not "first".

## Our Kraken 2 rows (lab, PROVISIONAL, 2026-11-27)

Our own measurement, not a published figure: tag **lab**, with the load of the host. **Provisional** because labhost carried a load average of 32-43 (other projects'
jobs, 48 hardware threads) at every row; none of these rows is the comparator figure, and none may be used as the denominator of a published comparison.

Conditions: host **labhost**, Intel Xeon E5-2650 v4 @ 2.20 GHz, 48 threads, kernel 6.8.0-149-generic; oracle Kraken 2 tag 2.17.2 (the binary reports 2.17.1; source commit
`8c190b1b`, `classify` sha256 `ec8fccc9...aa66ce`); index main = Standard-16 of 2026-10-22; reads = the first 8,000,000 pairs of the HMP mock (SRR2822457), paired, pinned cut
(sha256 in `evidence/gate0/cpu_baseline/provisional_20261127T0344Z/read_cuts.sha256`, equal to the pins); `--paired --output /dev/null`, defaults `--minimum-hit-groups 2`,
`--confidence 0`; index and reads in `/dev/shm`; 3 reps after a 60 s settle. **Host path included: yes, the oracle's own time (`oracle_s`) includes FASTQ parsing and output
formatting**; the table load is excluded (it is in `wall_s`). Rates are `sequences / oracle_s` in M pairs/min (a pair is one sequence in Kraken 2's unit), from `runs.csv`: **derived**.

| threads | oracle_s median (min..max) | M pairs/min median (min..max) | loadavg before..after | tag |
|---|---|---|---|---|
| 1 | 126.589 (122.908..144.156) | 3.792 (3.330..3.905) | 33.4-38.5 .. 32.4-40.7 | lab, provisional |
| 8 | 24.911 (20.033..27.838) | 19.269 (17.243..23.960) | 32.7-36.6 .. 34.4-43.3 | lab, provisional |
| 16 | 15.276 (14.809..15.952) | 31.422 (30.090..32.413) | 35.3-39.5 .. 39.2-41.8 | lab, provisional |

Not run tonight: 32 and 48 threads. **The headline pairing of `MEASUREMENT.md` (end-to-end rate against `sequences / oracle_s` at 48 threads) is not measured yet.** For context
only, in the same unit: the Kraken 2 paper's 93 M mates/min at 16 threads is about 46.5 M pairs/min (derived), on a 32-vCPU 2.3 GHz Xeon with simulated reads. It is not set against any
row of ours: our rows are on a different machine, read set and load, and are provisional.

## What this core will measure against each

- **Kraken 2 (the oracle and the CPU baseline):** identical outputs on the committed read sets (Gate 1 onward), and
  pairs per minute (`sequences / oracle_s`, a pair being one sequence) against `sw/cpu_baseline.sh` on labhost, at 1 / 8 / 16 / 32 threads (48 with the owner's quiet-host
  go-ahead; the 32- and 48-thread rows are the owner's quiet-window run), main index (Standard-16, 2026-10-22), the first 8,000,000 pairs of the HMP mock (SRR2822457; the largest
  cut that fits the 20 GiB `/dev/shm` cap beside the 16.0 GB index; the pinned files
  `data/reads/hmp_mock/hmp_mock_8000000_{1,2}.fastq`), database and reads in `/dev/shm`, load average recorded, tag
  **lab**. What the CPU time contains: the oracle's "processed in" time covers reading and parsing the FASTQ from
  `/dev/shm` and formatting every output line (`classify.cc:324-344` at tag 2.17.2); only the write goes to
  `/dev/null` (`--output /dev/null`), so the CPU figure is a whole-program figure, not a lookup-only one. Two times
  are recorded per run: the oracle's own "processed in" time (database load excluded, like MetaCache-GPU's Table 4
  times) and the wall clock around the whole process (database load included). The 93 M reads/min and 130 / 87 / 74
  figures are context from other machines, never the denominator.
  **Pairing (ruling K-15):** kmer's headline figure is its END-TO-END rate (host path included), always printed beside
  the engine rate, and the CPU figure it is compared with is `sequences ÷ oracle_s` of the baseline. The engine rate
  has no CPU counterpart with its boundary: a ratio of it to the CPU time, if shown at all, is labelled "kernel
  against the whole CPU classifier", never "speed-up" (`MEASUREMENT.md`, the CPU-comparison table; aligned 2026-11-27,
  parked W9). The definitions and conditions are in `MEASUREMENT.md` ("The quoted figures" 1-2 and
  "The CPU comparison").
- **MetaCache-GPU:** a different classifier (location lists, different outputs), 8 V100s. Compared as throughput
  context only: reads/min in its unit (mates counted separately), our figure converted and labelled; no
  identical-output claim. Its RefSeq-202 database (74 GB) is not our index (Standard-16, 16 GB).
- **KrakenOnMem / Sieve:** simulated PIM designs; cited as related hardware, no number of ours is compared to them.
