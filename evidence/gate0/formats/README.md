<!-- SPDX-License-Identifier: Apache-2.0 -->
# Gate 0 evidence: index formats, scanner, hash and lookup (Task 2)

Produced 2026-11-26 on labhost (the probe check and every test run that maps the main index under
`agentctl run --group fpga --mem 40G`; the field dumps, which read headers only, and the standard test command run
directly; timestamps inside each log come from `date` in the same command). The contract these files back is `../../../docs/arch.md` §2–§5.

## Files

| File | What | How it was made |
|---|---|---|
| `index_main_fields.txt` | every header field of Standard-16 of 2026-10-22 | `kmpy ref/kmer/k2db.py data/index_main/db` |
| `index_small_fields.txt` | the same for Viral of 2026-10-22 | `kmpy ref/kmer/k2db.py data/index_small/db` |
| `probe_check.py`, `probe_check.log` | which probe built the main index; occupied-cell count of the small one | `kmpy evidence/gate0/formats/probe_check.py ref data/index_main/db data/reads/zymo_mock/zymo_mock_1000000_1.fastq 1500 data/index_small/db` |
| `pytest.log` | first section (17:49Z): the whole suite before the `main_index` marker existed, 26 passed. Fix round 1 sections (appended 18:03Z / 18:04Z): the standard command, 32 passed, 3 deselected; the main-index tests, 3 passed | see "Test commands" below |
| `kraken2_src_2.17.2.sha256` | sha256 of every Kraken 2 source file fetched as text at the tag | `sha256sum` in `data/src_read/2.17.2/` (git-ignored) |

## Test commands (ruling K-9)

Tests that open `data/index_main` (its 16 GB `hash.k2d` is mapped) carry the pytest marker `main_index`, which
`pyproject.toml` deselects by default (`addopts = "-m 'not main_index'"`):

- standard command, everything else (small index, synthetic tables), run directly on labhost:
  `source sw/env.sh && kmpy -m pytest ref/tests -q -W error` → 32 passed, 3 deselected;
- the main-index tests (`test_opens_both_indexes[index_main]`, `test_taxonomy_root_and_parents[index_main]`,
  `test_published_index_is_linear_probed`), on labhost:
  `$HOME/lab/scripts/agentctl run --group fpga --mem 40G -- bash -c "source sw/env.sh && kmpy -m pytest
  ref/tests -q -W error -m main_index"` (the logged run used `-v`) → 3 passed.

`test_opens_both_indexes` compares each `*_fields.txt` byte for byte with what `k2db.fields_text` prints now, so
the dumps cannot drift from the reader.

## The two indexes

All values **model** (read from the files by `ref/kmer/k2db.py`) unless marked **derived**.

| Field | main (Standard-16) | small (Viral) |
|---|---:|---:|
| `opts.k2d` bytes | 64 | 64 |
| `k`, `l` | 35, 31 | 35, 31 |
| `spaced_seed_mask` | `0x3ffffffff3333333` | `0x3ffffffff3333333` |
| `toggle_mask` | `0xe37e28c4271b5a2d` | `0xe37e28c4271b5a2d` |
| `dna_db`, `revcom_version`, `db_version`, `db_type` | 1, 1, 0, 0 | 1, 1, 0, 0 |
| `minimum_acceptable_hash_value` | `0xdd1fdfadc814e800` | 0 |
| ... as a fraction of 2^64 (**derived**) | 0.863767605 | 0 |
| `hash.k2d` bytes | 16,000,000,032 | 664,451,688 |
| `capacity` | 4,000,000,000 | 166,112,914 |
| `size` | 2,803,445,161 | 116,395,863 |
| `key_bits` / `value_bits` | 16 / 16 | 17 / 15 |
| 32 + 4 × `capacity` (**derived**) | 16,000,000,032 | 664,451,688 |
| load factor `size / capacity` (**derived**) | 0.700861 | 0.700703 |
| `taxo.k2d` bytes | 5,058,026 | 2,587,055 |
| `node_count` | 62,382 | 32,361 |
| `name_data_len` / `rank_data_len` | 1,564,152 / 450 | 774,357 / 450 |
| smallest `b` with 2^b ≥ `node_count` (**derived**) | 16 = `value_bits` | 15 = `value_bits` |
| largest `external_id` | 3,899,443 | 3,718,166 |

**derived:** the small table's cells with a nonzero value number 116,395,863 = its `size` (`probe_check.log`).

## Which probe built the main index (derived, `probe_check.log`)

Read set `zymo_mock` mate 1, first 1,500 reads, main index, the distinct consecutive minimizers `classify` would look
up (one thread, pure Python, CPU and host path not measured):

| | count |
|---|---:|
| minimizers below `minimum_acceptable_hash_value` (skipped, not looked up) | 43,386 |
| looked up | 6,888 |
| linear walk: hits | 6,411 (6,352 at the home cell, 59 past it) |
| linear walk: misses | 477 (82 of them read ≥ 10 cells) |
| cells read past home over all linear walks; chance key matches expected there | 2,206; 0.034 |
| double-hash walk (`(hc >> 8) \| 1`): hits | 6,352, all at the home cell |

59 hits past home against 0.034 expected by chance, and none for the double-hash walk: the index was built with
linear probing, as the tag's `Makefile:4` defines. 99.1 % of the hits sit at their home cell in a 70 %-full table
(arch.md §12.5).

## Source read

Kraken 2 at tag `2.17.2` = commit `8c190b1b668825935dbf6dee5f969227dc8269bb`, fetched file by file from
`https://raw.githubusercontent.com/DerrickWood/kraken2/<commit>/<path>` (every URL answered); nothing cloned, built or
run. Read for the contract: `src/mmscanner.{h,cc}`, `src/kv_store.h`, `src/compact_hash.{h,cc}`, `src/classify.cc`,
`src/taxonomy.{h,cc}`, `src/kraken2_data.h`, `src/utilities.cc`, `src/seqreader.{h,cc}`, `src/kseq.h` (klib's,
MIT, Attractive Chaos / Heng Li, vendored in the Kraken 2 tree; the reader part), `src/build_db.{h,cc}`, `scripts/kraken2`, `scripts/kraken2-build`, `src/Makefile`; also fetched, not cited:
`src/aa_translate.cc`, `src/reports.cc`, `src/kraken2_headers.h`, `src/utilities.h`.
