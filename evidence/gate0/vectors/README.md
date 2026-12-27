<!-- SPDX-License-Identifier: Apache-2.0 -->
# Gate 0 evidence: the vector sets (Task 5)

**Current state: see "Part B fix round 1" at the end (702 cases, five sets committed in `tb/vectors/`, 3,442,397 B), and
the final-fix-wave note after it.** (Note of 2026-11-27, U2: the "no vector set is committed" wording of the Part A
sections below is history.) The text between here and that section
is the history of Part A and Part B phases 1-2 and is superseded where it says otherwise (it described the state with no committed set, the
provisional `real` set, 695 cases and the earlier MANIFEST values).

## The generator (`ref/gen_vectors.py`; formats are in its docstring)

`kmpy ref/gen_vectors.py [--out tb/vectors] [--sets synth,edge,layout,paired,real] [--check] [--provisional]`. Per case it
classifies with the reference model (`classify_fragment`, `T_MAX` = 8, `--minimum-hit-groups 2`), takes the oracle's line from ONE
`sw/oracle.sh run` per (database, single-end | paired) over the set's FASTA, requires the model's line to equal it (the case is named
if not), then writes `db*/` (`opts.json`, `layout.json`, `taxonomy.hex`, `image_c0..3.hex`), `cases.json` and `MANIFEST.sha256`; it
re-runs the model against the written sparse images alone, through `layout`, and fails if any field differs
(`replay_set`, also the body of `test_real_images_are_sparse_and_sufficient`). Limits are enforced at generation (image <= 1 MiB,
`tb/vectors/` <= 20 MiB, minimum case counts). `--provisional` (oracle null) refuses a target under `tb/vectors/`; `--check`
verifies the committed files against their MANIFEST and regenerates from the databases (`VECTORS OK (n cases)`, or
`VECTORS DRIFT: <set>/<file> (...)`, exit 1; exit 3 if the regeneration needs an absent oracle; `PROVISIONAL` for a null-oracle set).

| Set | Database(s) | Cases (minimum) | Selection |
|---|---|---|---|
| synth | `small` | 240 (200) | seeded reads of 75-250 b from the genomes, 2 % substitutions, a few N, random strand, every 12th read random |
| edge | `tiny` + `capped` (`db_tiny/`, `db_capped/`) | 69 (40), 15 paired | a DATA table of named cases (`edge_rows`), each with a note and Review Focus items 1, 3, 4, 5, 6, 7; the property each name claims is CONSTRUCTED from the database by search (windows, chains) and ASSERTED on the model's result, generation fails naming the case otherwise |
| layout | `small` | 24 (20) | search over seeded random reads for lookups that wrap (3), reach channel 3's overlap (2), channel 0 / 1 / 2's overlap (3 each), cross a line inside a slice (4), start in a channel's local line 0 (4), and the longest probes (2) |
| paired | `small` | 62 (60) | 44 simulated pairs, 6 whose mate 2 starts with mate 1's last k-mer, 6 with an N span in mate 1 (4 followed by a REPEAT, 2 by a new minimizer; searched and asserted), 6 id forms (`x/1`, none, `/1`, `ab/1`, `y/3`, long) |
| real | main index (Standard-16) | 300 (300) | 200 pairs drawn with a fixed seed (100 per cut) + 100 from Task 4's statistics (`max_probe`, `distinct_taxa`, `call == 0 and distinct_taxa >= 1 and hit_groups < 2`) |

Why `layout` is against `small` and not `tiny`, and the size a table needs: `../synth_db/README.md` (an oracle-built `tiny` has load
<= 0.20, so probes into every overlap are unreachable; about 0.5 is needed).

## Tests (`ref/tests/test_vectors.py`, run on labhost)

The six tests of the brief's Step 1 exist; the five that need committed sets (`test_sets_present_and_sizes`,
`test_manifest_covers_every_file`, `test_check_passes_on_committed`, `test_every_case_equals_oracle_line`,
`test_real_images_are_sparse_and_sufficient`) are SKIPPED with the reason "vector sets not committed yet (oracle absent)" while
`tb/vectors/` has no set, and FAIL once any set directory exists but the five are not all there
(`test_committed_tests_fail_not_skip_...`). `test_check_detects_drift` runs on a tmp set. The machinery is covered on provisional sets
and on stand-in oracles written to tmp_path from Python-written databases (`conftest.write_synth_bundle`: the presets, built by a
Python replay of `kraken2-build`'s arithmetic): format round trips (`fragment_hex`, `image_c*.hex`, TRACE / CALL record bytes),
`--check` pass / drift / changed regeneration / absent oracle, sparse-and-sufficient replay (a lookup leaving the stored lines raises),
size limits, manifest coverage, determinism, oracle refusals (absent oracle, `--provisional` under `tb/vectors/`, a stand-in oracle
cannot write `tb/vectors/`), a tampered oracle line stops generation. Last full run at Part A's first commit (SUPERSEDED, see "Fix round 2")
(`kmpy -m pytest ref/tests -q -W error`, 2026-11-26T19:40Z): 263 passed, 17 skipped (12 oracle-absent in Tasks 2-3, 5 vector-set
skips), 9 deselected (`main_index`; `test_real_set_provisional_against_the_main_index` passed under agentctl, `-m main_index`).

## The provisional `real` set (main index; **model**) — SUPERSEDED by "Fix round 1" below (field renamed `minimizer_count` -> `kmer_count`, new MANIFEST)

Generated 2026-11-26T19:34Z on labhost with `agentctl run --group fpga --mem 40G -- ... ref/gen_vectors.py --provisional --out
data/vectors_provisional --sets real` (first run about 4 min: sha256 of the 16 GB `hash.k2d` and `layout.max_run`, both cached in
`data/vectors_provisional/.cache.json`; a repeat takes seconds). Output: `data/vectors_provisional/real/` (git-ignored). `--check` of it:
`VECTORS OK (300 cases) PROVISIONAL: no oracle line`.

| Item | Value |
|---|---|
| cases | 300 pairs: 200 random (hmp_mock 100, zymo_mock 100), 100 selected (longest_probe 34, unclassified_by_hit_groups 33, most_distinct 33; split over the two cuts); mate lengths up to 151 |
| model results | 245 classified, 2 escalated (distinct taxa > 8), 2,259 lookups, longest probe 158 cells |
| database | main index, capacity 4,000,000,000, `ov_lines` 17, `max_run` 254; `db_sha256` equal to the pinned `data/index_main/k2d.sha256` (`hash.k2d` `5ad463b2...2a79`) |
| stored lines | 1,486 / 1,538 / 1,605 / 1,612 (channels 0-3) of 250,000,000: sparse |
| sizes (bytes) | `cases.json` 384,887; `image_c0..3.hex` 206,554 / 213,782 / 223,095 / 224,068 (each <= 1,048,576); `taxonomy.hex` 4,760 (136 needed nodes of 62,382); `layout.json` 348; `opts.json` 310; set total 1,258,451 |
| `cases.json` sha256 | `b060ac57001829f34c690a2b7729caffdacf8766e4f5917e0d263482d2ae6410` |
| `MANIFEST.sha256` sha256 | `a03e16d5432a190d8cdc04b85111a9b9a548195d1e91fce3edc0f0aba2938579` |
| `numpy`, generator | 2.5.4, `gen_vectors.py 1 (format 1)` |

The other four provisional sets exist only in `tmp_path` (Python-written databases, so their hashes mean nothing outside the tests):
synth 240 cases / 1,006,137 B, edge 65 / 174,363 B, layout 24 / 268,286 B, paired 60 / 618,020 B (largest image 157,765 B).

## Part B (the oracle is installed)

1. `sw/oracle.sh check` exits 0 and its line starts `ORACLE kraken2 `.
2. Build the three databases (`../synth_db/README.md`, seconds to a minute each; the build logs and `*.k2d.sha256` go to `evidence/gate0/synth_db/`).
3. `$HOME/lab/scripts/agentctl run --group fpga --mem 40G -- "$UV" run --project "$KM_CORE" --frozen python -I ref/gen_vectors.py --out tb/vectors`
   (the oracle loads the 16 GB index once for `real`: minutes; the other sets are seconds; `db_sha256` and `max_run` of the main index are cached).
4. From a clean shell: `... ref/gen_vectors.py --check` must print `VECTORS OK (<n> cases)`; then `kmpy -m pytest ref/tests -q -W error` (the five skips run).
5. Fill the real counts, sizes, MANIFEST sha256 and the oracle's version line into this file and commit
   `kmer: three oracle-built databases, five hashed vector sets, gen_vectors --check`.

## Fix round 1 (2026-11-26T20:10Z, review of f8880275)

**Code layout.** `ref/gen_vectors.py` now holds the oracle plumbing, the five planners, `realize`, `run_check`, `main`; the formats, the sparse reader, the
manifest and `check_set` / `replay_set` are in `ref/kmer/vecfmt.py` (its docstring is the format reference); the edge-case table, the recipes and the facts
are in `ref/kmer/edge_cases.py`.

**Format changes.** (1) `expected.minimizer_count` is now `expected.kmer_count`: arch.md 10.2's `kmer_count` = `total_kmers` = the k-mers of both mates,
ambiguous ones included, the border excluded (not a count of minimizers; the model's attribute `Result.minimizer_count` keeps its name). (2) `db*/opts.json`
carries `toggle_mask` (raw, as in `opts.k2d`: 0xe37e28c4271b5a2d) and `toggle_mask_scanner` (cut to 2 * l bits, what the scanner XORs: 0x237e28c4271b5a2d for
l = 31), and `spaced_seed_mask` / `spaced_seed_mask_scanner` (both 0x3ffffffff3333333). (3) What the RTL must match: per fragment the MULTISET of lookups
(channel, home cell, cells probed), so the hardware LOOKUPS / LINES counters equal the model's; no order within or across fragments; CALL and TRACE records
exactly and in fragment order. `lookups` / `lookup_home` are stored in token order for readability. (4) `call_hex` has read_index 0 (a batch of one); a
testbench that sends several cases as one batch writes the case's 0-based batch position into bytes 0-3; TRACE records carry no index.

**Worked example** (bytes in transmission order, byte 0 first; arch.md 10.1-10.3, little-endian fields):

| | single read `ACGTNACG` (8 bases, no k-mer) | pair: mate 1 empty, mate 2 `ACG` |
|---|---|---|
| symbols | 0 1 2 3 4 0 1 2 (A C G T N A C G) | 5 0 1 2 (border, A C G) |
| `fragment_hex` | `0800000010320421`: header n = 8; bytes `0x10` = (A, C), `0x32` = (G, T), `0x04` = (N, A), `0x21` = (C, G): low nibble = even symbol | `0400000005210000`: n = 4; `0x05` = (border, A), `0x21` = (C, G); 2 zero bytes pad to 8 |
| TRACE | none (no k-mer: `taxa` empty, the line prints `0:0`) | `0000000001000002`: taxon 0, run_length 1, kind 2 = mate border |
| END | `0000000000000003`: run_length 0, kind 3 | `0000000001000003`: run_length 1 (one TRACE record before it), kind 3 |
| CALL (16 B) | `00000000000000000000000000000000`: read_index 0, taxon 0, kmer_count 0, hit_groups 0, flags 0 | `00000000000000000000000000000800`: flags = 0x0008 (PAIRED) in bytes 14-15, little-endian |

**The 16 GB `hash.k2d` sha256 is cached** by (path, size, mtime_ns) in `data/vectors_provisional/.cache.json`: a change of content that keeps both size and mtime
is not seen by `--check`. `--rehash` forces the recomputation (the default stays cached).

**`--check` without the oracle** on a set that carries oracle lines: MANIFEST verified, every case replayed against the set's own sparse images (the model's
line equals the stored `oracle_line`), the regeneration reported `skipped: oracle absent`, exit 0. A provisional set inside `tb/vectors/` is a failure.
Writing `tb/vectors/` needs the real `sw/oracle.sh` (no `KM_ORACLE_SH`).

**Edge and paired rows: what each asserts** is in `ref/kmer/edge_cases.py::edge_rows` (every row has `expect` / `expect_call` / `printed_id`; a test enforces
it) and in the task report. The N-span cases are SEARCHED (`nspan_search`) and asserted on the scanner's token stream: `repeat_across_n` and
`pair_nspan_repeat_00..03` have a REPEAT right after the span; `lookup_after_n` and `pair_nspan_new_04..05` a new minimizer; the earlier README line "4 with an
N span between equal minimizers" was wrong for 2 of the 4 cases of the first draft (the k-mer that starts at the N takes its minimum over the last four l-mers).
Every case also asserts `ambig` and `repeats` against counts recomputed from the bytes and the scanner.

### Provisional `real` set after the round (**model**; provisional: no oracle line, not a committed vector set)

Regenerated 2026-11-26T20:10Z under `agentctl run --group fpga --mem 40G`; `--check`: `VECTORS OK (300 cases) PROVISIONAL: no oracle line`.
300 pairs, same selection as before; `cases.json` 383,387 B (`bf60658eab93348baaaee21f97ee68460d3a679a705d3a14ab39928b845678c6`); images unchanged
(206,554 / 213,782 / 223,095 / 224,068 B); `opts.json` 401 B; set total 1,257,042 B.
**MANIFEST.sha256 sha256 `47ab0c7b41b46ce416e951ca6f83dd23fa1360a818364f3f2654c603bf0df2f7`** (the superseded one was `a03e16d5...8579`).

## Fix round 2 (2026-11-26T20:23Z, re-review of 45a609a9)

- `homopolymer_A_then_T` now asserts the property it names: `first_last_same == 1` (the minimizer of the first, all-A, k-mer equals that of the last, all-T,
  k-mer) and `distinct_min <= 8`; A60+C60 / A60+G60 pass the old `repeats` / `minimizer_dup` thresholds but fail it (test with the control). The other
  threshold-style facts were swept: `dinucleotide_repeat` / `trinucleotide_repeat` (`minimizer_dup >= 80` also passes for a random 160-base read) now assert
  `distinct_min <= 2` / `<= 3`; `tandem_genome_unit` asserts `recur40 == 1` (period 40) and `distinct_min <= 20`.
- `write_set` writes into a sibling temporary directory and swaps by rename (a failure leaves the previous set intact); generation into `tb/vectors/` is
  all-or-nothing (a failed set: nothing written, exit 1, the set named); elsewhere the sets that succeed are written (stated in `--help`).
- Last full run (`kmpy -m pytest ref/tests -q -W error`, 2026-11-26T20:22Z): 286 passed, 17 skipped, 9 deselected. The provisional `real` set is unaffected
  (MANIFEST `47ab0c7b...f2f7` stands).

## Part B phase 1 (2026-11-27T03:04Z): dry generation WITH the oracle's lines, not written to tb/vectors

Oracle identity (ruling K-21): source tag 2.17.2 (commit 8c190b1b668825935dbf6dee5f969227dc8269bb; the binary reports "Kraken version 2.17.1"),
`classify` sha256 `ec8fccc987eb803a66822ebb21cf688521ba340938fb518ba46c2160a4aa66ce`; the `oracle` field of each `cases.json` is the `sw/oracle.sh check` line.
`data/synth/run_dry.sh` (git-ignored) ran `ref/gen_vectors.py --out data/vectors_dry` (no `--provisional`) under `agentctl run --group fpga --mem 40G --nice 19`
against the three oracle-built databases and the main index: 20 s. **Every case's model line was compared with the oracle's: 695 of 695 equal (synth 240, edge 69,
layout 24, paired 62, real 300); no difference** (generation stops naming the case otherwise). `--check --out data/vectors_dry` regenerated everything, again with
the oracle: `VECTORS OK (695 cases)` (so the oracle's output and the generator are deterministic across two runs). Outputs per set: synth C 216 / U 24, edge C 48 / U 21,
layout U 24 (random reads), paired C 62, real C 247 / U 53. Edge examples (oracle lines equal the model's): `empty_read` `U empty_read 0 0 0:0`; `pe_both_empty`
`U pe_both_empty 0 0|0 |:|`; `lone_cr_first_line` length 81; `poly_A_N_poly_A` `0:16 A:34 0:17`; `n_at_last` ends `A:1 ` (the trailing space of an ambiguous last run).

| set | cases | bytes | MANIFEST.sha256 sha256 (dry run; the committed run must reproduce them) |
|---|---:|---:|---|
| synth | 240 | 1,026,960 | `f66392bf8c991085153d29e1803733a5a96044a703d92cdd8e3616c2567b1510` |
| edge | 69 | 187,302 | `540834cef4dcc2ecd253513995f12d01ebff1a9e7505c1b9df393f9decb4da52` |
| layout | 24 | 269,146 | `df417e040d4ae29df97ee6adf6de9f2130929ee6d4378906291ef21bbf132aa0` |
| paired | 62 | 634,089 | `b9f4b2a7246802c738973700152ef6213cc62d64ded96f00cda4cde1f9e9766e` |
| real | 300 | 1,290,093 | `0c0df0c1b8292d59a1b717dd7eb966d00fe9b6405fc7911215671350efc89a88` |

Total 3,407,590 B of set files (3,408,229 B with the logs) against the 20 MiB limit; every image under 1 MiB. The layout database is `small` (measured reasons in
`../synth_db/README.md`). The earlier provisional `real` MANIFESTs (`a03e16d5...`, `47ab0c7b...`) are superseded: the content now carries the oracle's lines.

**What generation into `tb/vectors/` still needs (phase 2):** the owner's word after Task 3 Step 4; `gen_vectors.py` with the default `--out` (only the real
`sw/oracle.sh`, no `KM_ORACLE_SH`; all-or-nothing), `--check`, the full suite with the five `vector sets not committed yet` tests running, this README's final numbers,
and the commit `kmer: three oracle-built databases, five hashed vector sets, gen_vectors --check`. Nothing else is missing; the databases stay in `data/synth/` (git-ignored).

## Part B phase 2 (2026-11-27T03:41Z): the five sets committed in `tb/vectors/`

**Labels (superseded counts):** each figure below is **derived** (counts, sizes, hashes of generated files) or **model** (a line printed by the model), and the 695 / 695 comparison is a comparison of model lines with the oracle's own output lines; nothing here is silicon or sim.
**Oracle identity (ruling K-21):** Kraken 2 source tag 2.17.2 (commit 8c190b1b668825935dbf6dee5f969227dc8269bb; the binary reports "Kraken version 2.17.1", the VERSION
file of that tag), built by the owner into `~/opt/kraken2-2.17.2` on labhost, `classify` sha256 `ec8fccc987eb803a66822ebb21cf688521ba340938fb518ba46c2160a4aa66ce`; the
`oracle` field of every `cases.json` is `ORACLE kraken2 Kraken version 2.17.1 /opt/kraken2-2.17.2/classify sha256=ec8fccc9...`. The model's source files
(`ref/kmer/{scanner,cht,classify,reads,batch,k2db,layout}.py`) are unchanged since their last commit (c5f1bfb0, 2026-11-26) and Task 3 Step 4 (commit 6316e1f8) found the model's
output byte-identical to the oracle's on 24 / 24 runs; the manifests carry no model source hash (the identity is the git commit; `--check` regenerates with the model).

**Which tables each set reads.** Every set was generated from the ORACLE-BUILT databases, never the Python-written test tables (12 cells of tiny and 654 of small sit in a
different order inside collision chains there, so `cells_probed` and lookup positions would differ). The `db_sha256` in each `cases.json` are the sha256 of the oracle's
files (they equal `evidence/gate0/synth_db/2026-11-27_partb/*.k2d.sha256` and the pinned `data/index_main/k2d.sha256`; a Python table has other bytes):

| set | database directory in the set | table (`data/...`) | `hash.k2d` sha256 |
|---|---|---|---|
| synth, layout, paired | `db/` | `synth/small/db` (oracle-built, first build) | `4d581489...adcd` |
| edge | `db_tiny/`, `db_capped/` | `synth/tiny/db`, `synth/capped/db` | `8ee7f8e6...4e8b`, `c0486069...5f35` |
| real | `db/` | `index_main/db` (Standard-16 2026-10-22) | `5ad463b2...2a79` |

The committed `db*/` directories are produced by `ref/gen_vectors.py` from those tables (`opts.json`, `layout.json`, `taxonomy.hex`, and `image_c<c>.hex` holding only the lines the
cases touch plus one line either side); they are not copies of the table files.

**Generation and check (2026-11-27T03:41Z, `agentctl run --group fpga --mem 40G --nice 19`):** `ref/gen_vectors.py` (default `--out`: the real `sw/oracle.sh`, all-or-nothing) wrote
the five sets in 16 s, then `ref/gen_vectors.py --check` printed `VECTORS OK (695 cases)` (regeneration with the oracle, file by file).
**The committed MANIFEST sha256 values equal the dry run's exactly** (the model, the databases and the inputs are unchanged, and the generator is deterministic):

| set | cases | bytes | MANIFEST.sha256 sha256 |
|---|---:|---:|---|
| synth | 240 | 1,026,960 | `f66392bf8c991085153d29e1803733a5a96044a703d92cdd8e3616c2567b1510` |
| edge | 69 | 187,302 | `540834cef4dcc2ecd253513995f12d01ebff1a9e7505c1b9df393f9decb4da52` |
| layout | 24 | 269,146 | `df417e040d4ae29df97ee6adf6de9f2130929ee6d4378906291ef21bbf132aa0` |
| paired | 62 | 634,089 | `b9f4b2a7246802c738973700152ef6213cc62d64ded96f00cda4cde1f9e9766e` |
| real | 300 | 1,290,093 | `0c0df0c1b8292d59a1b717dd7eb966d00fe9b6405fc7911215671350efc89a88` |

`tb/vectors/` totals **3,407,590 bytes** (limit 20 MiB; every image under 1 MiB; no dot-prefixed leftover). numpy 2.5.4, generator `gen_vectors.py 1 (format 1)`.
The full standard suite ran the five formerly skipped tests (no skip remained) -- superseded: the 16 GB-index check is behind the `main_index` marker since fix round 1.

## Part B fix round 1 (2026-11-27T04:20Z; ruling K-25) -- CURRENT

**Labels.** Counts, sizes, hashes and peak memory below are **derived** (measured on generated files and runs). "Model = oracle" means the **model**'s output line equals
the oracle's own output line for the case (the comparison is made by the generator and again by `--check`). Nothing here is silicon or sim.

**What changed.** (I1) The standard suite no longer opens the 16 GB index: `test_check_passes_on_committed` (the full `--check`, `real` regenerated through the oracle) is marked
`main_index`; the standard suite runs `--check --sets synth,edge,layout,paired`, which prints `VECTORS PARTIAL (...; not checked: real)` and never the plain OK line.
(I2) `cases.json` pins `opts.k2d` by `opts_fields_sha256`, a digest of the PARSED fields (canonical serialisation in `ref/kmer/vecfmt.py`'s format reference), plus the raw sha256 of `hash.k2d` and
`taxo.k2d`; the raw `opts.k2d` bytes (padding 33-39, 60-63 differ on every build) are no longer pinned. (I3) A full `--check` requires exactly the five sets and nothing else
(except `.gitkeep`), one generator / oracle / numpy across the headers; an explicit subset prints PARTIAL. (I4) The guard tests use a temporary `COMMITTED_DIR`; an autouse module fixture
asserts the real `tb/vectors` is byte-identical after the module; checked by mutation: with the oracle guard and the provisional refusal removed in a scratch copy, the three guard
tests FAIL and the scratch copy's `tb/vectors` hash is unchanged. (m1) every requested set is checked for leftovers before the first write. (m5) coverage, below.

**Proof for I2** (`2026-11-27_fix1/`; commands in `run.sh`, stamps in `run.log`): the three databases were built afresh with the installed `kraken2-build` into a NEW directory
(`data/synth_rebuild/`, 2026-11-27T04:20Z, logs in `rebuild/`), then `gen_vectors.py --check --synth-dir data/synth_rebuild` printed `VECTORS OK (702 cases)` (`check_rebuilt.log`), as did the check
against the original databases (`check.log`). The rebuilt `opts.k2d` files differ in the padding bytes from the originals (`rebuild/*.build.log`), the parsed fields do not.

**Regenerated sets** (2026-11-27T04:21Z, `generate.log`; model = oracle for all 702 cases): all five MANIFEST hashes changed, because every `cases.json` header changed (`db_sha256`), and edge / layout gained cases.

| set | cases | bytes | MANIFEST sha256 (new) | MANIFEST sha256 (old, phase 2) |
|---|---:|---:|---|---|
| synth | 240 | 1,026,970 | `96b5c9b88095db5be16bdd02ac0dbf50174df19001d5b838b1019ec42731f81f` | `f66392bf...1510` (1,026,960 B) |
| edge | 70 | 190,025 | `524c0f74480e36abf00a869e7572de864ec2ecd1850e5a28771b7227810901c1` | `540834ce...da52` (187,302 B, 69 cases) |
| layout | 30 | 301,200 | `18a7f16decd5f15d1705b75f0e89c062fe452fc7a25a7f7e70d77fd7feff243f` | `df417e04...aa0` (269,146 B, 24 cases) |
| paired | 62 | 634,099 | `22ea1a4329d7436c4d48491c13728cf395086a83de1e47fe719be19b87662b05` | `b9f4b2a7...766e` (634,089 B) |
| real | 300 | 1,290,103 | `91b5ec19b727f20fb9cbb9c76a872fbffab834e35ee3474a19e98b4713e063de` | `0c0df0c1...9a88` (1,290,093 B) |

Total **702 cases, 3,442,397 B** in `tb/vectors/` (old: 695 cases, 3,407,590 B; limit 20 MiB). The old edge MANIFEST sha256 was `540834cef4dcc2ecd253513995f12d01ebff1a9e7505c1b9df393f9decb4da52`.

**Suites** (`2026-11-27_fix1/suite_*.log`, `.time`): standard command under `agentctl run --group fpga --mem 4G --nice 19`: **316 passed, 10 deselected** in 164 s, **peak RSS 971,528 kB**
(`/usr/bin/time -v`; previously 15.6 GB). `-m main_index` under `--mem 40G` (rerun 2026-11-27T04:26Z after correcting the expected case count 695 -> 702 in the test; `rerun_main_index.sh`): **10 passed, 316 deselected** in 121 s, peak RSS 15,911,048 kB (the full `--check` regenerating `real` through the index is among them).

**Coverage added (m5).** `layout` gained 6 genome-derived cases whose lookups HIT a cell read from the overlap lines of channel 0, 1 and 2 (2 each); the table has NO stored key past `capacity`
(wrap hits) or past `n_lines` (channel 3 overlap hits): measured 0 genome minimizers of `small` have their hit cell there (`build.hit_classes` in `layout/cases.json`: `wrap_hit` 0, `ov3_hit` 0), so the RTL's key
compare on a wrapped cell is exercised only by misses (5 wrap and 5 ov3 probes) in the committed sets; a directed Gate 1 case would have to place a key there. `edge` gained `capped_multicell_probe` (a `capped` lookup reading >= 3 cells;
the capped table's longest probe is 5 cells: run-length histogram of the probe length per home cell {1: 4000, 2: 428, 3: 65, 4: 6, 5: 1}).
**Flags.** The committed sets exercise CALL flag values 0, 1, 2, 8, 9, 10 (CLASSIFIED, ESCALATE, PAIRED and their combinations). PROBE_OVERRUN (4) and MALFORMED (16) have no oracle line by definition
(ruling K-13), so they are not in the committed sets: they are Gate 1 directed or fault-injected testbench cases (a table loaded with a too-small `OV`, a corrupted line, a reserved symbol or header bit).

## Final fix wave (2026-11-27)

- **Format reference beside the sets:** `tb/vectors/README.md` (m3 of the final review): a guide to the format, the
  K-18 matching rule (CALL / TRACE exactly and in fragment order; lookups as a per-fragment multiset of `(channel, home
  cell, cells_probed)`, with `lookup_home`), and a pointer to `ref/kmer/vecfmt.py`'s docstring. It is part of no set and
  not counted in the 3,442,397 B; `gen_vectors.py --check` accepts exactly that one file beside the five sets (tested).
- **Overlap hit coverage (parked V2):** the six `layout` cases that hit a cell in an overlap region (2 each in the
  overlaps of channels 0, 1 and 2) hit only **three distinct stored cells**: each pair is two shifted windows of one
  genome (found by the Part B fix-round re-review, `task-5-rereview-partB-1.md`). Counted as coverage, it is three
  cells, one per overlap.
- **The `.time` files of `2026-11-27_fix1/` are not swapped (parked V4):** `2026-11-27_fix1/NOTE.md` states which is
  which and why.
- **Suite logs (U5):** the standard suite and `-m main_index` of the final fix wave, with their counts, are in
  `../reproduce/2026-11-27/` (a fresh clone) and in `../tests_2026-11-27_final_fix/` (this tree).
