<!-- SPDX-License-Identifier: Apache-2.0 -->
# What lives in a sample

Chosen on 2026-12-25, measured on 2026-12-26 (`evidence/gate3/sample/2026-12-26c`). Here are the choice, the chart (`cotija.svg`, `cotija.md`), its generator and its test on a mock community.
The chart counts Kraken 2's output on all pairs (sha256 `11a95b09…645192775`), which the card's five-column run reproduced byte for byte. Two cautions: human is the only animal in this index, so
DNA of any other animal, the cow's included, can only be labelled human: the 0.26 % with that label are not shown to be human. And the index holds eight eukaryotic species, so yeasts and moulds are almost invisible.
How the run is measured: `MEASUREMENT.md`, "A whole sample".

## The sample

Read from the public ENA file reports, ENA study records and NCBI's STAT taxonomy pages; no reads were fetched. Sizes are those of the two compressed FASTQ files.

| | **Cotija cheese (chosen)** | Kefir | Austrian hard cheese |
|---|---|---|---|
| Run, study | **`SRR2081070`, `PRJNA286900`** | `SRR7287342`, `PRJNA388572` | `ERR7245779`, `PRJEB48589` |
| What | Mexican cheese of spontaneous fermentation | kefir consortium K03, Chile | cheese at 30 days of ripening |
| Pairs, length | 133,229,485 × 2 × 101 | 132,366,111 × 2 × 101 | 109,485,636 × 2 × 125 |
| Compressed | 8,569,751,556 + 8,228,338,004 B | 6,793,904,920 + 7,523,431,467 B | 7,233,385,709 + 7,362,108,664 B |
| Uncompressed (estimate, ± 5 %) | 68 GB | 67 GB | 66 GB |
| md5, mate 1 | `ac15853c6f406c99ba41e730ab17a9e2` | `73752a918c44ee11cb6b82625195ae73` | `d97e04b99461d5734681b8488d968071` |
| md5, mate 2 | `632371e846d51963c766179f3800057c` | `e35397111d82633342801a31311266e1` | `e06c4587601c0088ab745f190bffcf13` |
| URL, below `ftp.sra.ebi.ac.uk/vol1/fastq/` | `SRR208/000/SRR2081070/` | `SRR728/002/SRR7287342/` | `ERR724/009/ERR7245779/` |
| Identified by NCBI STAT | 86 % | 88 % | 67 % |
| Main genera there | *Lactobacillus* (old, wide sense) 33 %, *Weissella* 13 %, *Leuconostoc* 11 % | *Acetobacter* 62 %, *Lactobacillus* 20 % | *Brevibacterium* 25 %, *Corynebacterium* 25 % |
| *Homo sapiens* there | 0.001 % | 0.003 % | none listed |

**Why Cotija.** The most varied of the three, with eleven genera at about 0.3 % or more, so the chart has something to show; the same read length as `hmp_mock`, so the speeds
compare; the furthest above the expected break-even; one library in one run. The study's own aim was a picture of the bacteria that ripen this cheese. A paper by a group that
works on Cotija describes the same three dominant genera (Escobar-Zepeda, Sanchez-Flores, Quirasco Baruch, *Food Microbiology* 57, 2016, doi `10.1016/j.fm.2016.02.004`; read as an abstract
only, and whether it used this very run was not checked).

**How the classifiable share was judged.** By STAT's share of identified reads and by the genera it names, which RefSeq covers with complete genomes. STAT uses another database and
other rules, so 86 % is a sign, not a forecast. The Standard-16 index is thinned to 16 GB and will leave more reads unclassified.

**Terms.** No licence is stated in the records. EMBL-EBI's terms of use say that it "places no additional restrictions on the use or redistribution of the data other than
those provided by the original data owners", and that third-party rights are the user's to respect. The reads are fetched by the user, never committed here. Food sample, no human subject.

Also looked at: `SRR41129964` (Swiss mountain cheese of 1957; 2.7 % mammalian reads, public since November 2026), `SRR28502122` (84 % one genus), `SRR6952351` (a
wine ferment, 100.2 M pairs, too close to the expected crossing).

## The chart

`composition.py` (Python 3.9 or later, standard library) counts column 3 of a classification output, Kraken 2's or the card's, and draws read shares per major group and for the top
genera. Unclassified reads are a bar of their own and part of every 100 %; reads placed above phylum or genus level are shown as that, not spread over the others.
**Read shares under one index are not abundances.**

```
python3 docs/media/sample/composition.py count LINES --taxdump data/ncbi/taxdmp_2026-11-01.zip --name cotija --title "What lives in a Cotija cheese" --source "Reads: SRR2081070, 133,229,485 pairs."
python3 docs/media/sample/composition.py draw cotija      # cotija.svg and cotija.md, with alt text and the table
python3 docs/media/sample/composition.py --check          # fails if a chart or table no longer matches its JSON
```

`hmp_mock.json`, `.svg`, `.md`: the test, 8,000,000 pairs of a bacterial mock community. Its phylum and genus counts were compared with Kraken 2's own `--report` for the same
reads: Pseudomonadota 4,196,546, Campylobacterota 29,023, the ten genera and the unclassified 274,793 are equal.
