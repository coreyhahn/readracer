<!-- SPDX-License-Identifier: Apache-2.0 -->
# Gate 0 evidence: comparators re-derived (2026-11-26)

The table itself is `docs/comparators.md`. This file records what was fetched and what each research lead became.

## Documents fetched (documents only; no software downloaded, built or run)

| document | URL | how read | saved | size | sha256 |
|---|---|---|---|---|---|
| MetaCache-GPU, arXiv:2106.08150v1, 11 pp. | https://arxiv.org/pdf/2106.08150 | PDF bytes via the WebFetch tool, text extracted locally with `pdftotext` (a text extractor); Tables 1-4 and the Section 6 text read | `data/papers/metacache_gpu_arxiv_2106.08150.pdf` (git-ignored) | 1,324,576 B | `57320cf67a075316370046a4e5066f7b87d418a2d3d0405170bad59df4368dc3` |
| Kraken 2, Genome Biol 20:257 (2019) | https://pmc.ncbi.nlm.nih.gov/articles/PMC6883579/ (PMC copy of the published text; the publisher URLs redirect to an authorisation endpoint or are refused, so no PDF) | HTML page saved as a document with `curl` (a page fetch, no script run), text extracted with a Python HTML-to-text pass; supplementary Tables S1 / S4 not read; no page numbers in HTML | `data/papers/kraken2_pmc6883579.html` (git-ignored) | 206,521 B | `17f9184cb6b98323caab260ac5486480e2296917e6b11d409fd12beb86369492` |
| KrakenOnMem record | https://repository.tudelft.nl/record/uuid:ae58263f-8732-48dc-91d4-48898852c710 | repository record page (abstract) | none | - | - |
| Sieve, ClaPIM, cuCLARK, CoBloom, BunchBloomer, McVicar thesis | search-result abstracts; McVicar record https://digital.lib.washington.edu/researchworks/items/8ca9c254-65cc-4203-a81b-6c780c2e434e/full | abstracts only; papers not read | none | - | - |

## Extract (MetaCache-GPU Table 4, PDF p. 9; "Query speed in million reads per minute")

```
Method       Dataset  RefSeq 202 time/speed   AFS31+RefSeq202 time/speed
Kraken2      HiSeq    4.6 s  130              4.1 s   147
             MiSeq    6.9 s   87              5.9 s   102
             KAL_D   42.6 s   74             37.8 s    83
MC CPU       HiSeq   11.4 s   53            107.4 s    5.6
             MiSeq   31.2 s   19            464.6 s    1.3
             KAL_D   38.9 s   81            237.0 s   13
MC 4 GPUs    HiSeq    2.1 s  292              -        -
             MiSeq    3.6 s  165              -        -
             KAL_D    6.9 s  454              -        -
MC 8 GPUs    HiSeq    2.0 s  305              2.0 s   298
             MiSeq    2.8 s  215              3.0 s   199
             KAL_D    7.2 s  435             12.6 s   249
```

Kraken 2 paper sentences (Results, before Methods): "for a total of 50 million reads (25 million fragments)"; "classifying paired-end data at over 93 million reads per
minute while using 16 threads"; Fig. 2 legend: "Processing speed (in millions of reads per minute)", "as evaluated on
50 million paired-end simulated reads with 16 threads"; Methods: "Classifiers were run on a computer with 32 Xeon
2.3 GHz CPUs (16 hyperthreaded cores) and 244 GB of RAM."

## Research leads: confirmed or corrected

| lead | verdict | where |
|---|---|---|
| Kraken 2 at 130 / 87 / 74 M reads/min, MetaCache on 8 GPUs 305 / 215 / 435, RefSeq 202 | **confirmed**, HiSeq / MiSeq / KAL_D in that order | Table 4, p. 9 |
| 80-thread host | **confirmed**, with detail: 80 threads = SMT on 40 cores of 2 x Xeon E5-2698 v4 2.20 GHz, 512 GB; 8 x V100 32 GB | p. 8 |
| three read sets, lengths | **filled in**: HiSeq 10 M FASTA single (19-101, mean 92.3), MiSeq 10 M FASTA single (19-251, mean 156.8), KAL_D 26,114,376 FASTQ paired (101) | Table 2, p. 7 |
| database build | **filled in**: NCBI RefSeq Release 202 (complete archaeal, bacterial, fungal, viral), 15,461 species, 74 GB; plus an AFS31 variant | Table 1, p. 7 |
| (not in the lead) Kraken 2 version in MetaCache-GPU | **not stated** in the paper | - |
| (new) KAL_D unit | **corrected / added**: the 74 and 435 count each mate separately (2 x 26.1 M / 42.6 s = 73.5 M/min, derived), unlike Kraken 2's own Kseq/m | Table 2 + Table 4 |
| MetaCache-GPU "ICPP 2021" | **confirmed** as ICPP'21 (Chicago); the arXiv v1 carries a placeholder DOI, the ACM version was not read | p. 1 |
| Kraken 2 paper 93 M reads/min at 16 threads | **confirmed in the published Genome Biology text**: "over 93 million reads per minute while using 16 threads". **Unit resolved (review fix)**: the Results say "a total of 50 million reads (25 million fragments)"; so the "50 M" of Fig. 2 and the "25 million sequences" of Methods are the same data counted as mates and as fragments, and the 93 is most naturally mates, about 46.5 M fragments/min (derived); the paper does not state the unit of the 93. Machine: 32 Xeon 2.3 GHz CPUs (16 hyperthreaded cores), 244 GB; data and databases on a RAM filesystem. Speed-run database not named in the text | saved HTML, PMC6883579 |
| no FPGA Kraken-style classification | **confirmed** by seven searches (list in `docs/comparators.md`; run 2026-11-26); adjacent FPGA work listed there | - |
| KrakenOnMem and Sieve are processing-in-memory, not FPGA | **confirmed**: KrakenOnMem memristor PIM (ICS 2022, simulated end to end, memory-cell prototype only), Sieve in-situ DRAM (ISCA 2021) | search results + TU Delft record |

## Searches (2026-11-26, WebSearch)

1. "FPGA Kraken2 metagenomic classification accelerator": Kraken 2 paper, a storage-centric genomics review
   (arXiv 2607.02552), Kun-peng (software). No FPGA classifier.
2. "FPGA k-mer taxonomic read classification minimizer hash table DDR4": MetaCache-GPU, KATKA, META^2. No FPGA.
3. "hardware accelerator Kraken metagenomics KrakenOnMem Sieve processing-in-memory k-mer matching": KrakenOnMem,
   Sieve, ClaPIM, PIM-for-genomics review.
4. "FPGA metagenomic classification Bloom filter reads taxonomic profiling accelerator": CoBloom (FPGA, k-mer
   counting Bloom filter), KrakenOnMem, software Bloom-filter classifiers (Taxor, KMCP, ganon). No FPGA classifier.
5. "FPGA near-memory acceleration metagenomics k-mer classification HBM": FPGA-HBM pre-alignment filter
   (arXiv 2106.06433), CoBloom, McVicar thesis, cuCLARK.
6. "FPGA k-mer counting accelerator genomics": CoBloom, BunchBloomer, McVicar thesis, FPL 2020 CAPI k-mer counting.
7. "FPGA taxonomic classifier metagenomic reads Centrifuge CLARK Kraken hardware implementation": cuCLARK,
   KrakenOnMem, MetaOthello, Kraken. No FPGA Centrifuge / CLARK / Kraken.

## Review round 1 fixes (2026-11-26)

- Kraken 2 unit resolved from the paper's own sentence (above); tags changed to the CHARTER vocabulary
  (peer-reviewed / preprint); Table 4 times exclude database load (Table 5, p. 9: Kraken 2 load 23 s / 63 s); the
  section 6.2 page is p. 8; KrakenOnMem's 1386x / 111x are from a search-result snippet of the TU Delft PDF body, not
  the abstract; Sieve's evaluation method was not read; KAL_D's "26,114,376" is "Sequences" in Table 2 and read as
  pairs by inference; the Kraken 2 paper now has a saved copy and hash.

## Step 3, 2026-11-27

Our own provisional Kraken 2 rows (lab, labhost, load 32–43; corrected 2026-11-27 from "31-43", parked T2: the samples are 32.35–43.30) are in `docs/comparators.md` ("Our Kraken 2 rows") and `../cpu_baseline/README.md`; they are not comparator figures.
