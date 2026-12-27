<!-- SPDX-License-Identifier: Apache-2.0 -->
# Gate 0, Task 3: the model, and its proof against the oracle

**State (2026-11-27): run. The model's output is byte-for-byte identical to the oracle's on 24 of 24
comparisons** — 15 reader-input runs (13 on the small index, `odd.fa` / `odd.fq` also on the main), every read set × both indexes, single-end and paired (8 runs of 1,000,000
fragments), and the pinned 8,000,000-pair `hmp_mock` cut on the main index — with no change to the model since
its outputs were fixed on 2026-11-26 (the sha256 values recorded then, before any oracle existed, are the oracle's
own). The 13 oracle-backed tests pass. The oracle is Kraken 2 at **tag 2.17.2 (the binary reports 2.17.1)**,
source commit `8c190b1b668825935dbf6dee5f969227dc8269bb`, `classify` sha256
`ec8fccc987eb803a66822ebb21cf688521ba340938fb518ba46c2160a4aa66ce` (installed by the owner in
`~/opt/kraken2-2.17.2`; ruling K-21). This is a **comparison** of two programs' outputs on the same inputs, not a
measurement: no figure here is labelled silicon, and no oracle timing is published (Task 6 measures the CPU
baseline on a quieter host; the wall times inside the evidence files, and the "processed in …" line Kraken 2
writes to its own stderr, kept in `<tag>.oracle_t<n>.stderr.txt`, are bookkeeping from a shared host, not figures).

## What is here

| File | What |
|---|---|
| `pytest.log` | standard suite on labhost (`kmpy -m pytest ref/tests -q -W error -rs`): 132 passed, 2 skipped (`oracle absent`), 8 deselected (`main_index`), with `date` stamps; appended section "Fix round 1" (2026-11-26T19:03Z): 148 passed, 12 skipped (`oracle absent`), 8 deselected; appended "Step 4" sections (2026-11-27, oracle installed): 303 passed, 6 skipped, then — after the absent-oracle test was made to simulate absence — **304 passed, 5 skipped** (all five are Task 5's `test_vectors.py`, "vector sets not committed yet"), 9 deselected; no test of this task skips |
| `pytest_main_index.log` | `test_batch.py -m main_index` under `agentctl run --group fpga --mem 40G`: 4 passed (batch = reference on 2,000 fragments of each read set × single / paired on the main index); appended "Fix round 1" section (2026-11-26T19:02Z): 4 passed |
| `step4_2026-11-27/` | the Step 4 comparisons: per tag `<tag>.txt` (oracle check line, every command, `date` stamps, wall times as bookkeeping, the verdict), `<tag>.sha256` (oracle output per thread count, model output), `<tag>.oracle_t<n>.stderr.txt`; `step4_runs.log` (the driver's log, labhost load average at each start) |
| `model_runs.log` | the model-only runs: `date` stamps, labhost load average at start and end, the `k2model.py` summary line (fragments, C / U, wall time, fragments/s, sha256) |

## Step 4: model vs oracle (run 2026-11-27T03:00Z–03:38Z, label: comparison)

On labhost, one `agentctl run --group fpga --mem 40G --nice 19` job running the comparisons one after another
(driver `step4_runs.log`), each through `ref/compare_oracle.py`: the oracle via `sw/oracle.sh run` (the
`kraken2` wrapper; absolute `--db` and read paths; `--minimum-hit-groups 2`; `--output` to a file), then the
model's batch path on the same files (1 thread), then a byte-for-byte comparison. The read-set runs ran the
oracle with `--threads 1` and with `--threads 8`; both outputs are identical in every case (input order). The
reader inputs ran at `--threads 1` only (the one-thread semantics of arch.md §6). Never more than 8 threads at a
time.

| Tag | Input | Index | Mode | Oracle threads | Lines | sha256, oracle (`--threads 1`) | sha256, model | Compared |
|---|---|---|---|---|---:|---|---|---|
| `reader_noeol_fa` | `ref/tests/data/noeol.fa` | small | single | 1 | 2 | `38a034a2c309ca1b37164b5ab60531a5f844c36c9c701980f3b930554d58eac8` | `38a034a2c309ca1b37164b5ab60531a5f844c36c9c701980f3b930554d58eac8` | identical |
| `reader_noeol_fq` | `ref/tests/data/noeol.fq` | small | single | 1 | 2 | `05addc885d3a16ee627761a8e44ec45d79ae79d009003e583a45a0a9690ffa12` | `05addc885d3a16ee627761a8e44ec45d79ae79d009003e583a45a0a9690ffa12` | identical |
| `reader_odd_fa` | `ref/tests/data/odd.fa` | small | single | 1 | 22 | `a51e4cf52ccb145dd77169540bc992ed984fda6f20afd6b08a6a54cb8bb33047` | `a51e4cf52ccb145dd77169540bc992ed984fda6f20afd6b08a6a54cb8bb33047` | identical |
| `reader_odd_fq` | `ref/tests/data/odd.fq` | small | single | 1 | 7 | `baa78bb4f244a1f3d179f1fd98934b5653425b229ed54292e4094c22a9942f3e` | `baa78bb4f244a1f3d179f1fd98934b5653425b229ed54292e4094c22a9942f3e` | identical |
| `reader_badfirst_single` | `ref/tests/data/badfirst.fq` | small | single | 1 | 0 | `e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855` | `e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855` | identical |
| `reader_trim_single` | `ref/tests/data/trim_1.fa` | small | single | 1 | 7 | `0c55df28f33324651650e2f331dc086adc346b1831cc632ab74283596ed4193b` | `0c55df28f33324651650e2f331dc086adc346b1831cc632ab74283596ed4193b` | identical |
| `reader_unequal_3_2` | `ref/tests/data/pairs_3.fa` + `pairs_2.fa` | small | paired | 1 | 2 | `92ac2e0382087f2cac16d7241a297c81bd0df1c6e37e58a3b059f2c6cb29d9e6` | `92ac2e0382087f2cac16d7241a297c81bd0df1c6e37e58a3b059f2c6cb29d9e6` | identical |
| `reader_unequal_2_3` | `ref/tests/data/pairs_2.fa` + `pairs_3.fa` | small | paired | 1 | 2 | `92ac2e0382087f2cac16d7241a297c81bd0df1c6e37e58a3b059f2c6cb29d9e6` | `92ac2e0382087f2cac16d7241a297c81bd0df1c6e37e58a3b059f2c6cb29d9e6` | identical |
| `reader_mixed` | `ref/tests/data/mix_1.fa` + `mix_2.fq` | small | paired | 1 | 2 | `eeea3edad4bc774ce1c80823ec329c939f1cb7c100723246c090511321adf319` | `eeea3edad4bc774ce1c80823ec329c939f1cb7c100723246c090511321adf319` | identical |
| `reader_badfirst_mate1` | `ref/tests/data/badfirst.fq` + `goodpair.fq` | small | paired | 1 | 0 | `e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855` | `e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855` | identical |
| `reader_badfirst_mate2` | `ref/tests/data/goodpair.fq` + `badfirst.fq` | small | paired | 1 | 0 | `e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855` | `e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855` | identical |
| `reader_trim_paired` | `ref/tests/data/trim_1.fa` + `trim_2.fa` | small | paired | 1 | 7 | `fa48672fe308b1c6ff391ccb8b83c030ed672ce4e4ce22a7bdf5283757f8389e` | `fa48672fe308b1c6ff391ccb8b83c030ed672ce4e4ce22a7bdf5283757f8389e` | identical |
| `reader_odd_fa_paired` | `ref/tests/data/odd.fa` + `odd.fa` | small | paired | 1 | 22 | `44bccf4aab502893ae7c768f8f9e3152c5e7df515999abb604e9a77d819991de` | `44bccf4aab502893ae7c768f8f9e3152c5e7df515999abb604e9a77d819991de` | identical |
| `reader_odd_fa_main` | `ref/tests/data/odd.fa` | main | single | 1 | 22 | `e267338c9ab0f407358e18767ecc096cf0ddf4c456298150599cc090e93150e0` | `e267338c9ab0f407358e18767ecc096cf0ddf4c456298150599cc090e93150e0` | identical |
| `reader_odd_fq_main` | `ref/tests/data/odd.fq` | main | single | 1 | 7 | `7f0a025b6eaad1535c5b2d042e2bd3ac3cd5578b1bc93f96796dfee396950004` | `7f0a025b6eaad1535c5b2d042e2bd3ac3cd5578b1bc93f96796dfee396950004` | identical |
| `hmp_mock_small_single` | `hmp_mock_1000000` mate 1 | small | single | 1 and 8 (identical) | 1,000,000 | `677c4da9870cbdc6f8858eec52602bf88d6c9b23ab8546acb8c6df1b9f3c6ff9` | `677c4da9870cbdc6f8858eec52602bf88d6c9b23ab8546acb8c6df1b9f3c6ff9` | identical |
| `hmp_mock_small_paired` | `hmp_mock_1000000` | small | paired | 1 and 8 (identical) | 1,000,000 | `b526408fbcab6ad4cde4ef0ca0e2852a60625a71fe39f3b22bc2c21e169c1f29` | `b526408fbcab6ad4cde4ef0ca0e2852a60625a71fe39f3b22bc2c21e169c1f29` | identical |
| `zymo_mock_small_single` | `zymo_mock_1000000` mate 1 | small | single | 1 and 8 (identical) | 1,000,000 | `29877384ad4d254c1788d542e96818ae5ba5231e1dd3c90d7622f58d6d89506a` | `29877384ad4d254c1788d542e96818ae5ba5231e1dd3c90d7622f58d6d89506a` | identical |
| `zymo_mock_small_paired` | `zymo_mock_1000000` | small | paired | 1 and 8 (identical) | 1,000,000 | `5839a5edba624d020c4d78b84b4d49678b8b5f4c96d115d8d33a869757bcd473` | `5839a5edba624d020c4d78b84b4d49678b8b5f4c96d115d8d33a869757bcd473` | identical |
| `hmp_mock_main_single` | `hmp_mock_1000000` mate 1 | main | single | 1 and 8 (identical) | 1,000,000 | `764b2372f5ea980b2eeb8dae1aa79b92ed434106c97fe3356cd681af12d4df2c` | `764b2372f5ea980b2eeb8dae1aa79b92ed434106c97fe3356cd681af12d4df2c` | identical |
| `hmp_mock_main_paired` | `hmp_mock_1000000` | main | paired | 1 and 8 (identical) | 1,000,000 | `4c0c293245cfb48554e5cc249443d8a69303bf16c6fa63c20a08a6d2cb8c7b74` | `4c0c293245cfb48554e5cc249443d8a69303bf16c6fa63c20a08a6d2cb8c7b74` | identical |
| `zymo_mock_main_single` | `zymo_mock_1000000` mate 1 | main | single | 1 and 8 (identical) | 1,000,000 | `8df9809180be6407436cc561a51879f9de9f87e8c87585fee340cdcc013944ef` | `8df9809180be6407436cc561a51879f9de9f87e8c87585fee340cdcc013944ef` | identical |
| `zymo_mock_main_paired` | `zymo_mock_1000000` | main | paired | 1 and 8 (identical) | 1,000,000 | `f3c81d8def3dafec7793b8449b66c5f14be612d6a4e36a703d082fa12c891d22` | `f3c81d8def3dafec7793b8449b66c5f14be612d6a4e36a703d082fa12c891d22` | identical |
| `hmp_mock_8M_main_paired` | `hmp_mock_8000000` | main | paired | 1 and 8 (identical) | 8,000,000 | `725ef09296e14cc538f3311a4784d77b0e8d5fc2881679c4437276b058e75e80` | `725ef09296e14cc538f3311a4784d77b0e8d5fc2881679c4437276b058e75e80` | identical |

**24 of 24 identical.** Consequences:

- Every model-only sha256 recorded on 2026-11-26 (table below) is now the oracle's: the small-index rows and
  the `odd.*` rows (small and main) directly; the four main-index `_100000` rows because the first 100,000 lines of the oracle's
  1,000,000-line main-index outputs hash to those values (checked with `head -n 100000 … | sha256sum`).
- arch.md §12.3: the installed `classify` probes linearly (a double-hashing build would disagree on the main
  index, where hits past the home cell occur: `evidence/gate0/formats/probe_check.log`, 59 of 6,411 hits read 2 or
  more cells; pointer added 2026-11-27, parked S4).
- arch.md §6 reader rules hold as transcribed, including the corrected one: a bad-quality-length record that is
  the first of its block ends the input, and then classify opens no `--output` file at all
  (`reader_badfirst_*`: "no output file written (no block read): taken as empty", classify.cc:642-644).
- No model change was needed, so Task 4's statistics stand as they are.

## Model-only runs before the oracle (2026-11-26, label **model**; compared on 2026-11-27: identical)

Host labhost (Intel Xeon E5-2650 v4 @ 2.20 GHz, 48 threads, load average 19–34 from other projects during the
runs, see `model_runs.log`), **1 thread** (`OMP_NUM_THREADS=1`, numpy), batch path (`kmpy ref/k2model.py`,
default chunk 20,000 fragments), parameters = the `kraken2` wrapper's defaults (`--minimum-hit-groups 2`,
`--confidence 0`), output = the oracle's standard output format. Host path: file read from NFS (page cache),
lines written to `data/model_out/<name>.txt` (git-ignored). Run 2026-11-26T18:30Z–18:38Z under `agentctl run
--group fpga --mem 40G`. The main index's 16 GB table was in labhost's page cache (warm; a cold first run reads it
from NFS on demand).

| Read set | Index | Mode | Fragments | C | sha256 of the model's output | Wall s | Fragments/s | Compared with the oracle (Step 4) |
|---|---|---|---:|---:|---|---:|---:|---|
| hmp_mock_1000000 | small | single (mate 1) | 1,000,000 | 9,571 | `677c4da9870cbdc6f8858eec52602bf88d6c9b23ab8546acb8c6df1b9f3c6ff9` | 71.3 | 14,030 | identical: `hmp_mock_small_single` |
| hmp_mock_1000000 | small | paired | 1,000,000 | 11,839 | `b526408fbcab6ad4cde4ef0ca0e2852a60625a71fe39f3b22bc2c21e169c1f29` | 132.2 | 7,563 | identical: `hmp_mock_small_paired` |
| zymo_mock_1000000 | small | single (mate 1) | 1,000,000 | 33,576 | `29877384ad4d254c1788d542e96818ae5ba5231e1dd3c90d7622f58d6d89506a` | 94.1 | 10,628 | identical: `zymo_mock_small_single` |
| zymo_mock_1000000 | small | paired | 1,000,000 | 37,850 | `5839a5edba624d020c4d78b84b4d49678b8b5f4c96d115d8d33a869757bcd473` | 174.5 | 5,732 | identical: `zymo_mock_small_paired` |
| hmp_mock_100000 | main | paired | 100,000 | 96,442 | `6ad36b17b507669d5a92f87c7c0677135f3bb4b254b23b16f6072c7fbfd27472` | 10.4 | 9,655 | identical: first 100,000 lines of `hmp_mock_main_paired` |
| hmp_mock_100000 | main | single (mate 1) | 100,000 | 77,037 | `cce43913e799c7ce8a8e6784e6ff4495c5c42efc499ddb0094503e4b268c0bd9` | 5.5 | 18,329 | identical: first 100,000 lines of `hmp_mock_main_single` |
| zymo_mock_100000 | main | paired | 100,000 | 90,913 | `26e5c6a394ad532c5011e5f98eb0b8495f5fdb2ed249fe6c33e4030fbbb83145` | 11.9 | 8,414 | identical: first 100,000 lines of `zymo_mock_main_paired` |
| zymo_mock_100000 | main | single (mate 1) | 100,000 | 81,464 | `4610d3f3343d2848d91f7bf5eb02dd345c72f7355fda7b82aee27b230c6191a2` | 7.5 | 13,418 | identical: first 100,000 lines of `zymo_mock_main_single` |
| odd.fa | small | single | 22 | 14 | `a51e4cf52ccb145dd77169540bc992ed984fda6f20afd6b08a6a54cb8bb33047` | 0.1 | | identical: `reader_odd_fa` |
| odd.fa × odd.fa | small | paired | 22 | 17 | `44bccf4aab502893ae7c768f8f9e3152c5e7df515999abb604e9a77d819991de` | 0.1 | | identical: `reader_odd_fa_paired` |
| odd.fq | small | single | 7 | 6 | `baa78bb4f244a1f3d179f1fd98934b5653425b229ed54292e4094c22a9942f3e` | 0.1 | | identical: `reader_odd_fq` |
| odd.fa | main | single | 22 | 9 | `e267338c9ab0f407358e18767ecc096cf0ddf4c456298150599cc090e93150e0` | 0.1 | | identical: `reader_odd_fa_main` |
| odd.fq | main | single | 7 | 6 | `7f0a025b6eaad1535c5b2d042e2bd3ac3cd5578b1bc93f96796dfee396950004` | 0.1 | | identical: `reader_odd_fq_main` |

Reference path against batch path (2,000 zymo_mock pairs = the first 8,000 lines of each `_100000` subset, 1
thread, **model**): small index 746.5 pairs/s reference vs 4,930 batch, output sha256
`115ddf37280c9dfda5bc66951c8d4e4c416d0410c24185d6cb9462c2acfd538a` from both; main index 766.7 vs 5,141, sha256
`de6a22865ad1932e070225f5dbd8dfba24efb2a1ef558742d1db915db48b7a09` from both (identical files, `cmp`).

**derived** from the table: 1,000,000 pairs on the main index at the measured 8,414–9,655 pairs/s on 1 thread
take about 2 minutes (warm page cache); the batch path is not the bottleneck of any later task.

### Inputs

The `_1000000` files are Task 1's (`evidence/gate0/data/downloads.sha256`). The main-index runs use the first
100,000 records of each (`head -n 400000`), written to `data/subsets/` (git-ignored) so that the oracle could later
be run on the very same files (it was not needed: Step 4 compared the 1,000,000-record files, whose first
100,000 output lines hash to the rows above):

```
8ac0bbcc4f4866308996a773365f65bd9d38da892d2208f0e87fbd2d49024065  data/subsets/hmp_mock_100000_1.fastq
8c2179d473ffa394ab272f4d6381c4a2b34a8e593e6450ae98f86e24101f7a8b  data/subsets/hmp_mock_100000_2.fastq
0d68ababe0e3959d056a494cec80bf7b6d82e99b108fbdaa42b00b4f61b3f167  data/subsets/zymo_mock_100000_1.fastq
a4432eba2928a845126af4c20416efdc12bbdb7b4729d96108324d5e806947b3  data/subsets/zymo_mock_100000_2.fastq
e13212f9e123f64a5ce040aa144fa396533a5197b9e67c18d3aa387acdf63bb7  ref/tests/data/odd.fa
801b02064a77ae45bde39428e43d616b70bc9e1e6b9a03f5848a6da81c3b86d0  ref/tests/data/odd.fq
```

`odd.fa` / `odd.fq` (committed, ≤ 4 KiB each) hold the hand-specified odd records of Review Focus 1 and 6; their
sequences are cut from the zymo_mock mate-1 reads `ERR10162502.3587` and `ERR10162502.13478`, which the model
classifies on the small index, so the odd records also carry taxon runs. `odd.fq` holds one record whose
quality is one byte longer than its sequence (`q_badqual`): by the source (arch.md §6, corrected by this task) it
is dropped and the next block resumes with `q_after_bad`; the oracle run showed it (2026-11-27, `reader_odd_fq`: 7 lines,
identical to the model's; tense corrected 2026-11-27, parked S2).

## Step 4 commands as planned (written 2026-11-26; NOT the commands as run, parked S1: what ran is `step4_2026-11-27/step4_runs.sh` with `step4_runs.log`, whose reader runs and tags differ from this listing, and the oracle-backed tests are 13, not the 12 named below; run 2026-11-27 by `step4_2026-11-27/step4_runs.sh` (a copy of `.scratch/step4_runs.sh`; the two `reader_odd_*_main` runs were added after it by hand, see `step4_runs.log`) with `E=evidence/gate0/model_vs_oracle/step4_2026-11-27`, main-index read sets at 1,000,000 fragments)

All on labhost, from `cores/kmer`, under agentctl (the oracle without `--memory-mapping` loads the 16 GB table):

```
source sw/env.sh
sw/oracle.sh check --files                       # record version + sha256 in evidence/gate0/oracle/
A="$HOME/lab/scripts/agentctl run --group fpga --mem 40G --"
E=evidence/gate0/model_vs_oracle
for s in hmp_mock zymo_mock; do
  R=data/reads/$s/${s}_1000000
  $A bash -c "source sw/env.sh; kmpy ref/compare_oracle.py --db data/index_small/db --reads ${R}_1.fastq --evd $E --tag ${s}_small_single"
  $A bash -c "source sw/env.sh; kmpy ref/compare_oracle.py --db data/index_small/db --paired --reads ${R}_1.fastq ${R}_2.fastq --evd $E --tag ${s}_small_paired"
  $A bash -c "source sw/env.sh; kmpy ref/compare_oracle.py --db data/index_main/db --reads ${R}_1.fastq --evd $E --tag ${s}_main_single"
  $A bash -c "source sw/env.sh; kmpy ref/compare_oracle.py --db data/index_main/db --paired --reads ${R}_1.fastq ${R}_2.fastq --evd $E --tag ${s}_main_paired"
done
# the reader inputs, one thread each (review round 1, I2), small index
D=ref/tests/data
for run in "noeol_fa::$D/noeol.fa" "noeol_fq::$D/noeol.fq" "odd_fa::$D/odd.fa" "odd_fq::$D/odd.fq" \
           "badfirst_single::$D/badfirst.fq" "trim_single::$D/trim_1.fa" \
           "unequal_3_2:--paired:$D/pairs_3.fa $D/pairs_2.fa" "unequal_2_3:--paired:$D/pairs_2.fa $D/pairs_3.fa" \
           "mixed:--paired:$D/mix_1.fa $D/mix_2.fq" "badfirst_mate1:--paired:$D/badfirst.fq $D/goodpair.fq" \
           "badfirst_mate2:--paired:$D/goodpair.fq $D/badfirst.fq" "trim_paired:--paired:$D/trim_1.fa $D/trim_2.fa" \
           "odd_fa_paired:--paired:$D/odd.fa $D/odd.fa"; do
  IFS=: read -r tag p files <<<"$run"
  $A bash -c "source sw/env.sh; kmpy ref/compare_oracle.py --db data/index_small/db $p --threads 1 --reads $files --evd $E --tag reader_$tag"
done
$A bash -c "source sw/env.sh; kmpy -m pytest ref/tests -q -W error -rs -m 'oracle'"   # the 12 oracle-backed tests
```

`compare_oracle.py` refuses (exit 2, naming the file) a tag whose `<tag>.txt`, `<tag>.sha256` or
`<tag>.oracle_t*` already exists in `--evd`: a re-run takes a new `--tag`. It passes the oracle absolute `--db`
and read paths and `--minimum-hit-groups 2` explicitly. The three `badfirst_*` runs expect **no output line**
(the first `kseq_read` fails, so classify never opens `--output`, classify.cc:642-644; taken as an empty
output).

### Reader inputs added in review round 1 (2026-11-26, I2; `ref/tests/data/`, each ≤ 4 KiB)

Each has a model-only unit test whose expected lines are worked by hand on the A / C test table
(`test_reads.py::test_more_odd_inputs_model_lines`) and an oracle-backed twin on the small index
(`test_reader_matches_oracle_on_more_odd_inputs`; skipped until 2026-11-27, passing since the oracle was installed).

```
6a1742f9953227e2a1e057f819a085bca5b1883281ef5fd78b424c3300e160a8  noeol.fa      (a) FASTA, no final newline
0b16b5f5659667046c743c2057858a540b32283b732e3885f800ceb30fd7a3d6  noeol.fq      (a) FASTQ, last quality line without newline
9e5fdda6eaa3800c49dd9e25e641b9ffc918e8e054aaf1f689081651130fefc1  pairs_3.fa    (b) 3 records
ed9702ed06a1cc6e99cf4616de69deca2e1c15f5ec4b1077d1be9b7f1716b7e3  pairs_2.fa    (b) 2 records
b2d2d5c6c9781c5668c223e88b7a6c9c56988f8fa396d95a4d83c399b1ba11b9  mix_1.fa      (c) FASTA mate 1
10fae960e3cd479d2eddb24c69a332ecd7704a45cb7170336fef2c9b33a770fb  mix_2.fq      (c) FASTQ mate 2
e3055c6959eef86153c54ec23d469b11cbb32852802944cb84a57ab1ae2b6d6e  badfirst.fq   (d) bad quality length in record 1
f87278e42b91a7cf904eaa7831556dd12a54a5b98b0d47eb43067250a685979b  goodpair.fq   (d) its well-formed partner
bffdbe2d7070db2034b7332a2d8ef56362445ccba71b9a882cf7194bb63c2b83  trim_1.fa     (e) mate-1 IDs t1/1 /1 t2/2 t3 t4/3 ab/1 a/1
bdd34327d9eee81062adabf96618851091b7a0cc433331cd49faf78000651ead  trim_2.fa     (e) mate-2 IDs t1/2 /2 t2/1 other t4/3 ab/2 a/2
```

Each `compare_oracle.py` prints `MODEL == ORACLE (<n> lines, sha256 <…>)` (exit 0) or the first ten differing
lines (exit 1); it writes `<tag>.txt` (commands, `date` stamps, wall times, verdict) and `<tag>.sha256` here, the
outputs under `data/model_out/compare/<tag>/`. The oracle runs with `--threads 1` and `--threads 8`, whose outputs
must be identical. The main-index comparison also settles arch.md §12.3 (the installed binary's probing): a
double-hashing build would disagree on the lookups found past their home cell.

## Added by fix wave 1 (2026-11-26T19:34Z)

**Step 4, the 8,000,000-pair cut (ruling K-16).** The CPU baseline times the pinned cut `data/reads/hmp_mock/hmp_mock_8000000_{1,2}.fastq`
(`../data/downloads.sha256`) with its output going to `/dev/null`, and `MEASUREMENT.md` requires one untimed oracle run on that cut with
the output kept in a file, and the model's output equal to it, before a headline figure is valid. So the Step 4 list gains one
comparison, **8 M-pair cut x main index, paired**, run with the oracle's output in a file (`compare_oracle.py` does that: its
`--threads 1` and `--threads 8` runs write to `--work`, and the two outputs must be identical):

```
R=data/reads/hmp_mock/hmp_mock_8000000
$A bash -c "source sw/env.sh; kmpy ref/compare_oracle.py --db data/index_main/db --paired --threads 1 8 --reads ${R}_1.fastq ${R}_2.fastq --evd $E --tag hmp_mock_8M_main_paired"
```

`--threads 1` then `8` is the default; `$A` and `$E` are those of the Step 4 listing. The model's batch path on 8,000,000 pairs takes
about 15 minutes on one thread at the 9,655 pairs/s of the `hmp_mock_100000` main-index run (**derived**: 8,000,000 / 9,655 = 829 s
= 13.8 min), and the two oracle runs a few minutes; the work files (one output per oracle thread count and the model's, each several hundred MB) stay in the git-ignored `data/model_out/compare/`.

**Restart identity (review note P1).** The identity that decides whether an interrupted run's `.parts` directory may be resumed
includes a hash of the six model modules (`ref/kmer/*.py`): any edit of them, **comments included**, makes the `.parts`
directory invalid and the run stops asking for its removal. Finish a run before editing the model, or expect to remove `.parts`
and start that run again.

## Added by the final fix wave (2026-11-27): the model identity (I5, parked C2)

`model_identity_2026-11-27/model_identity.txt` records `batch.model_identity()` =
`0fe48014b544be9d94cbeb983069966dfa16498019b8eff29610ffa94037c589` computed at the proof's commit 6316e1f8 and at
HEAD (same six blob ids, same value), with the command (`compute.sh` beside it: `git archive <rev> cores/kmer/ref/kmer`,
then `kmpy -c 'import sys; sys.path.insert(0, "<dir>/cores/kmer/ref"); from kmer import batch;
print(batch.model_identity())'`). `MEASUREMENT.md`'s check `model` compares against this value. The identity is a hash
of the six modules' bytes, so a comment-only edit of any of them changes it (parked P1; see "Restart identity" above):
no such edit was made.
