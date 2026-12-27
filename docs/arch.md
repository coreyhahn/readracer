<!-- SPDX-License-Identifier: Apache-2.0 -->
# kmer — architecture and semantics contract (Gate 0, 2026-11-26)

This file fixes what the Python model (`ref/kmer/`), the oracle (Kraken 2), the vector sets and, from Gate 1,
the RTL and the host tool all agree on. Change it only with a dated note; every consumer re-validates.

Every rule in §2–§8 cites `file:line` in Kraken 2 (MIT, https://github.com/DerrickWood/kraken2) at release tag
**`2.17.2` = commit `8c190b1b668825935dbf6dee5f969227dc8269bb`**, read as text (Ruling K-3; the files and their
sha256 are listed in `evidence/gate0/formats/README.md`). `classify.cc:830` means `src/classify.cc` line 830;
`scripts/…` and `Makefile` (= `src/Makefile`) are named in full. Values read from the two pinned indexes are
quoted from `evidence/gate0/formats/index_{main,small}_fields.txt`: **main** = Standard-16 of 2026-10-22,
**small** = Viral of 2026-10-22 (Task 1).

## 1. Scope and non-goals

In scope (Decision 3):

- Nucleotide Kraken 2 databases with a 32-bit cell, `k` 35, `l` 31, the default 7-space spaced seed, the default
  toggle mask, reverse-complement version 1, `db_version` 0, `db_type` 0 — what `kraken2-build` writes by default
  (`scripts/kraken2-build:30-32`, `build_db.cc:94-105`) and what both pinned indexes hold. `K2Db` refuses anything
  else with a `ValueError` naming the field (§2.4).
- Single-end and paired fragments, classified with the defaults of the `kraken2` wrapper: `--confidence 0`
  (`scripts/kraken2:45`), `--minimum-hit-groups 2` (`scripts/kraken2:50`, passed as `-g`, `scripts/kraken2:141`),
  no `--quick` (`scripts/kraken2:32`), no quality masking (`--minimum-base-quality 0`, `scripts/kraken2:46`, so
  `MaskLowQualityBases` never runs, `classify.cc:589-593`), no `--use-names` (`scripts/kraken2:40`).
- The **model** reproduces the whole standard output line (five columns, §8) for every fragment.
- The **RTL contract** (§10) returns per fragment a fixed-width CALL record from which the host prints columns 1–4,
  and, in TRACE mode (used by the vectors), the run-length records behind column 5.

Not in scope, stated in the README: confidence thresholds other than 0 (the `required_score` loop of
`classify.cc:757-777` is then live), `--quick` (`classify.cc:902-905`), quality masking, translated (protein)
search (`classify.cc:284`, `819-826`, `aa_translate.cc`), the 40-bit cell (`compact_hash.h:50-90`), reports
(`-R`, `reports.cc`), the classified/unclassified sequence outputs (`-C`, `-U`), daemon mode. A database that does
not match is refused, not approximated.

## 2. The index files

A database is a directory holding `hash.k2d`, `opts.k2d`, `taxo.k2d` (`scripts/kraken2:90-92`). All three are raw
memory images written by x86-64 g++ builds: little-endian, `size_t` = 8 bytes.

### 2.1 `opts.k2d` — `struct IndexOptions`, 64 bytes, no magic

Declared at `kraken2_data.h:15-25`, written whole with `write(&index_opts, sizeof(index_opts))`
(`build_db.cc:94-105`), read back by `classify` as `st_size` bytes into a zeroed struct (`classify.cc:277-283`).

| Offset | Width | Field (source name) | main | small | Meaning |
|---:|---:|---|---|---|---|
| 0 | 8 | `k` (`size_t`) | 35 | 35 | k-mer length |
| 8 | 8 | `l` (`size_t`) | 31 | 31 | minimizer (l-mer) length, ≤ 31 (`build_db.cc:245-246`) |
| 16 | 8 | `spaced_seed_mask` | `0x3ffffffff3333333` | same | 2 bits per base, AND-ed into the canonical l-mer (§3) |
| 24 | 8 | `toggle_mask` | `0xe37e28c4271b5a2d` | same | `DEFAULT_TOGGLE_MASK` (`mmscanner.h:15`) |
| 32 | 1 | `dna_db` (`bool`) | 1 | 1 | 0 = protein index (translated search, out of scope) |
| 33 | 7 | padding | `61 19 54 55 15 00 00` | same | uninitialised: `index_opts` is declared without an initialiser (`build_db.cc:94`); not checked |
| 40 | 8 | `minimum_acceptable_hash_value` | `0xdd1fdfadc814e800` | 0 | minimizers whose hash is below it are neither stored nor looked up (§4.3) |
| 48 | 4 | `revcom_version` (`int`) | 1 | 1 | `CURRENT_REVCOM_VERSION` (`mmscanner.h:19`, `build_db.cc:101`) |
| 52 | 4 | `db_version` (`int`) | 0 | 0 | `build_db.cc:102` |
| 56 | 4 | `db_type` (`int`) | 0 | 0 | `build_db.cc:103` |
| 60 | 4 | tail padding | 0 | 0 | uninitialised like bytes 33–39 and not checked: 0 in both published indexes, nonzero in two of three `kraken2-build` runs of 2026-11-27 (`41 79 00 00`, `51 7a 00 00`; `evidence/gate0/synth_db/`) |

The spaced seed: `kraken2-build` turns `--minimizer-spaces 7` (default, `scripts/kraken2-build:32`) at `l` 31 into
the bit string `"1"×17 + "01"×7` (`scripts/kraken2-build:343-348`), `build_db` parses it base 2 (`build_db.cc:229-230`)
and widens each bit to 2 (`build_db.cc:276-278`, `utilities.cc:15-28`): `0x3ffffffff3333333`, i.e. the l-mer's bases
18, 20, …, 30 (1-based from the first, most significant base) are cleared. The main index's
`minimum_acceptable_hash_value` is `0xdd1fdfadc814e800` = 0.863767605 × 2^64: it is a **capped** index, built with
`--max-db-size` (`build_db.cc:77-84`: `min_clear_hash_value = (1 − max_capacity/capacity) · UINT64_MAX`), and only the
13.6 % of minimizers with the largest hashes are in it (§4.3).

### 2.2 `hash.k2d` — the compact hash table

Written by `CompactHashTable::WriteTable` (`compact_hash.h:343-352`), read by `LoadTable` (`compact_hash.h:278-341`):

| Offset | Width | Field | main | small |
|---:|---:|---|---:|---:|
| 0 | 8 | `capacity` (cells) | 4,000,000,000 | 166,112,914 |
| 8 | 8 | `size` (occupied cells) | 2,803,445,161 | 116,395,863 |
| 16 | 8 | `key_bits` | 16 | 17 |
| 24 | 8 | `value_bits` | 16 | 15 |
| 32 | 4 × `capacity` | cells, `uint32` each | | |

- File size = 32 + 4 × `capacity` exactly, else "Capacity mismatch" (`compact_hash.h:293-297`): 16,000,000,032 and
  664,451,688 bytes. **derived:** load factor `size / capacity` = 0.700861 (main), 0.700703 (small); the small
  table's count of cells with a nonzero value equals its `size` (116,395,863; `evidence/gate0/formats/probe_check.log`).
- The cell type is chosen from `key_bits + value_bits`: 32 → `CompactHashCell` (one `uint32`), 40 →
  `CompactHashCell40` (5 packed bytes), anything else → error (`kv_store.h:35-57`, `classify.cc:291-300`). Only 32
  is in scope.
- `value_bits` is the smallest `b ≥ 1` with `2^b ≥ node_count` of the taxonomy, or more if `-r` asked for more
  (`build_db.cc:66-75`; `-r` ≤ 31, `build_db.cc:199-205`); `key_bits = 32 − value_bits` (`build_db.h:58-62`).
  main: 62,382 nodes → 16; small: 32,361 nodes → 15. Both match.

### 2.3 `taxo.k2d` — the taxonomy

Written by `Taxonomy::WriteToDisk` (`taxonomy.cc:274-287`), read by `Taxonomy::Init` (`taxonomy.cc:195-238`):

| Offset | Width | Field | main | small |
|---:|---:|---|---:|---:|
| 0 | 8 | magic `"K2TAXDAT"` (`taxonomy.h:90`; checked, `taxonomy.cc:220-224`) | | |
| 8 | 8 | `node_count` | 62,382 | 32,361 |
| 16 | 8 | `name_data_len` | 1,564,152 | 774,357 |
| 24 | 8 | `rank_data_len` | 450 | 450 |
| 32 | 56 × `node_count` | `TaxonomyNode[]` | | |
| … | `name_data_len` | NUL-terminated scientific names | | |
| … | `rank_data_len` | NUL-terminated rank names | | |

`TaxonomyNode` is seven `uint64`: `parent_id`, `first_child`, `child_count`, `name_offset`, `rank_offset`,
`external_id`, `godparent_id` (`taxonomy.h:18-26`). File sizes 5,058,026 and 2,587,055 bytes = 32 + 56 × nodes +
names + ranks exactly. Conventions, all from the construction in `NCBITaxonomy::ConvertToKrakenTaxonomy`
(`taxonomy.cc:123-185`):

- The internal ID is the node's index. **Node 0** is the all-zero node ("0 is illegal value",
  `taxonomy.cc:125-129`); internal ID 0 means "no taxon" everywhere (cell value 0 = empty, call 0 = unclassified).
- **Node 1** is the root: external ID 1, `parent_id` 0 (NCBI's root is forced to parent 0, `taxonomy.cc:67-68`;
  `external_id_map[0] = 0`, `taxonomy.cc:144`; BFS starts at 1, `taxonomy.cc:150`).
- Internal IDs are assigned in breadth-first order (`taxonomy.cc:147-170`), so **every node's parent is
  lower-numbered** (`taxonomy.h:19`, "Must be lower-numbered node") and a node's children are a contiguous block
  starting at `first_child` (`taxonomy.cc:162-169`). `IsAAncestorOfB` and `LowestCommonAncestor` depend on it
  (`taxonomy.cc:249`, `260`); the source does not check it on load, `K2Db` does (§2.4).
- `external_id` is the NCBI taxid printed in the output (`classify.cc:937`, `988`), set from the node being visited
  (`taxonomy.cc:153`, `159`). They are distinct: with one `nodes.dmp` line per node, each NCBI node has one parent
  (`parent_map_`, `taxonomy.cc:69`) and so sits in exactly one parent's child set (`taxonomy.cc:70`), and the BFS from the root pushes each marked child
  once, from its parent (`taxonomy.cc:149-170`), so each external ID is visited once. Largest: 3,899,443 (main),
  3,718,166 (small).

`IsAAncestorOfB(a, b)`: false if either is 0; else walk `b` up while `b > a`; true iff it lands on `a`
(`taxonomy.cc:251-258`). A node is its own ancestor. `LowestCommonAncestor(a, b)`: `LCA(x, 0) = LCA(0, x) = x`;
else repeatedly replace the larger of the two by its parent until equal (`taxonomy.cc:262-272`). The model
transcribes both (`k2db.Taxonomy.is_a_ancestor_of_b`, `.lca`).

### 2.4 What `K2Db` refuses (Review Focus 8)

`ValueError("<file>: field <name> = <value>: <reason>")` for: `opts.k2d` not 64 bytes (another layout; `classify`
would read it into the struct regardless, `classify.cc:277-283`); `dna_db` not 0/1, or 0 (protein); `k` ≠ 35,
`l` ≠ 31, `spaced_seed_mask` ≠ `0x3ffffffff3333333`, `toggle_mask` ≠ `0xe37e28c4271b5a2d`, `revcom_version` ≠ 1,
`db_version` ≠ 0, `db_type` ≠ 0 (an index newer than the contract); `key_bits + value_bits` ≠ 32; `key_bits` or
`value_bits` 0 (`compact_hash.h:171-174`); `capacity` 0 or not matching the file size; `size > capacity`;
`value_bits` too narrow for `node_count`; `taxo.k2d` magic, a size not matching its header, `node_count < 2`, a
`parent_id` not lower-numbered, or a nonzero node 0. Tests: `test_k2db.py::test_rejects_unsupported_index*`.

## 3. The minimizer scanner

`MinimizerScanner` (`mmscanner.h:26-72`, `mmscanner.cc`), built per thread from `opts.k2d`
(`classify.cc:513-515`) and loaded with each mate's whole sequence, start 0 (`classify.cc:828`). The model is
`scanner.minimizers(seq, db_opts)`, a statement-by-statement transcription of `LoadSequence` and `NextMinimizer`
(`mmscanner.cc:98-190`) that yields one `(minimizer | None, pos)` per return of `NextMinimizer`, `None` where
`is_ambiguous()` (`mmscanner.h:47-49`) is true, `pos` = first base of the k-mer.

1. **Base codes.** A lookup table maps `A C G T` and `a c g t` to 0 1 2 3 and every other byte to "not a base"
   (`mmscanner.cc:15-18`, `39-46`). `scanner.BASE_CODE` is that table with 4 for "not a base" (Decision 6's code).
   Lower case is a base; `N`, IUPAC codes, `U`, `-`, `.`, CR and any other byte are not.
2. **The l-mer register.** Each base shifts the register left by 2 and ORs its code, masked to `2l` = 62 bits
   (`mmscanner.cc:126-139`): the first base of the l-mer is the most significant pair.
3. **Canonical form.** `reverse_complement` reverses the 2-bit pairs of the 64-bit word, complements, and (version 1)
   shifts right by `64 − 2l` (`mmscanner.cc:194-216`); the canonical l-mer is the smaller of the two
   (`mmscanner.cc:218-221`, `151`). `l` = 31 is odd, so no l-mer is its own reverse complement: no canonical tie.
4. **Spaced seed, toggle.** canonical `&= spaced_seed_mask` when the mask is nonzero (`mmscanner.cc:152-153`);
   `candidate = canonical ^ toggle_mask`, where the scanner first cut the toggle mask to the l-mer width:
   `0xe37e28c4271b5a2d & (2^62 − 1) = 0x237e28c4271b5a2d` (`mmscanner.cc:34`, `154`). The mask is applied *after*
   the canonical choice, so a k-mer and its reverse complement have the same minimizer.
5. **Window minimum.** A monotonic deque of `(candidate, l-mer index)` keeps the minimum candidate over the last
   `k − l + 1` = 5 l-mers (`mmscanner.cc:159-175`; equal candidates are kept, `>` at `mmscanner.cc:160`). The
   minimizer of the k-mer is `front.candidate ^ toggle_mask` (`mmscanner.cc:188`), i.e. the masked canonical l-mer
   with the smallest toggled value. Worked example: `test_scanner.py::test_scanner_known_answer`.
6. **One item per k-mer.** Once `k` bases have been read, every further base produces exactly one return
   (`mmscanner.cc:146-147`, `183-185`): a sequence of `n` bytes gives `max(0, n − k + 1)` items, none for `n < k`
   (`mmscanner.cc:105-106`, `149-150`). The model asserts `pos` = 0, 1, …, `n − k`.
7. **Ambiguous bases.** A non-base clears the deque, the l-mer register and `queue_pos_`, sets `loaded_ch_` = 0
   and marks `last_ambig_` (`mmscanner.cc:129-136`). Until `l` clean bases have been loaded again, each base
   returns early (`mmscanner.cc:146-147`); a return is ambiguous while `queue_pos_ < k − l` or a non-base is among
   the last `l` loaded (`mmscanner.h:47-49`). Because `queue_pos_` is tested *after* its increment
   (`mmscanner.cc:180`), the rule that results is:
   - a k-mer is reported **ambiguous** iff a non-base lies among its **last `k − 1`** bases;
   - a k-mer whose **first** base is a non-base and whose other `k − 1` bases are clean is reported **with a
     minimizer**, the minimum over the `k − l` = 4 l-mers of its last `k − 1` bases.
   This is the source's behaviour (an off-by-one against the comment at `mmscanner.cc:177`), and the model and the
   RTL reproduce it. It makes the scanner asymmetric under reverse complement when a non-base is present (the
   reverse read's k-mer that *ends* at the non-base is ambiguous). Tests: `test_scanner_ambiguous_reset` (against
   that rule, stated independently), `test_scanner_revcomp_invariant` (clean reads: the minimizer sequence of the
   reverse complement is the reverse sequence).
8. The `k == l` short cut (`mmscanner.cc:155-158`), the protein alphabet (`mmscanner.cc:47-95`) and
   `revcom_version` 0 (`mmscanner.cc:211-213`) are not reachable for an index `K2Db` accepts; the model raises on
   the last two.

## 4. The hash and the cell

### 4.1 Hash

`MurmurHash3(key)` is MurmurHash3's 64-bit finalizer (`kv_store.h:59-67`): `k ^= k>>33; k *= 0xff51afd7ed558ccd;
k ^= k>>33; k *= 0xc4ceb9fe1a85ec53; k ^= k>>33` (mod 2^64). A bijection on 64 bits; `MurmurHash3(0) = 0`. Model:
`cht.murmur_hash3`; known answers for 0, 1, 2^63, 2^64 − 1 in `test_cht.py::test_murmur_known_answers`.

### 4.2 Cell

With `hc = MurmurHash3(minimizer)`:

- stored key (`compacted_key`) = `hc >> (64 − key_bits)`, the top `key_bits` of the hash (`compact_hash.h:357`);
- home index = `hc % capacity` (`compact_hash.h:358`), a 64-bit remainder by a capacity that is not a power of two
  (4,000,000,000 and 166,112,914);
- cell = `compacted_key << value_bits | value` (`CompactHashCell::populate`, `compact_hash.h:31-43`); the value is
  the low `value_bits` (`compact_hash.h:27-29`), the stored key the rest (`compact_hash.h:23-25`).
- **Value 0 means empty** (`compact_hash.h:100-105`, `362-363`). A nonzero value is an internal taxon ID: the LCA
  of every reference sequence's taxon that produced this minimizer (`SetMinimizerLCA`, `build_db.h:186-194`).
- The table is probabilistic: only `key_bits` of the 64-bit hash are compared, so a minimizer absent from the
  database can return another minimizer's value (`compact_hash.h:92-111`). The model makes the same comparison and
  so the same false positives.

### 4.3 Minimum acceptable hash (capped index)

A minimizer with `hc < minimum_acceptable_hash_value` (when that value is nonzero) was never inserted
(`build_db.h:206`, `251`) and is **not looked up** at classification (`classify.cc:837-840`): it becomes a SKIP
token (§6). On the main index this is 86.4 % of the hash space; **derived:** in the first 1,500 reads of
`zymo_mock` mate 1, 43,386 of 50,274 distinct consecutive minimizers (86.3 %) were skipped
(`evidence/gate0/formats/probe_check.log`). Review Focus 4 therefore applies to the main index itself, not only to
Task 5's capped builds.

## 5. The lookup and its termination

`CompactHashTable::Get` (`compact_hash.h:354-374`), called through `GetBatch` (`compact_hash.h:379-392`, whose
prefetch changes nothing observable): start at the home index; at each cell, **stop with "not found" (0)** if its
value is 0; **return its value** if its stored key equals `compacted_key`; otherwise step on, `idx = (idx + step)
% capacity`, and **stop with 0** when `idx` returns to the home index (every cell read once). The step is
`second_hash(hc)`: **1 when built with `LINEAR_PROBING`**, `(hc >> 8) | 1` otherwise (`compact_hash.h:493-500`);
the release Makefile defines it (`Makefile:4`, `CXXFLAGS += -DLINEAR_PROBING`), and `build_db` inserts with the
same probe (`CompareAndSet`, `compact_hash.h:416-462`).

Model: `cht.lookup(db, hc) -> (taxon, first_index, cells_probed)`, linear probing only; `cells_probed` counts
every cell read including the empty one that ends a miss (a miss from an empty home cell reads 1 cell; a full
table reads `capacity`). Tests: `test_probe_wraps_at_capacity` (64-cell table, wrap past the last cell, full
table), `test_lookup_agrees_with_stored_cells` (10,000 occupied cells of the small index, hashes constructed to
land on each cell with its key from a home cell up to its run start, plus an absent key from the same home).

**Which probe built the published index (derived, `probe_check.log`, `test_published_index_is_linear_probed`):**
the distinct consecutive minimizers of 1,500 `zymo_mock` reads (6,888 looked up in the main index) give 6,411
hits with the linear walk, 59 of them past the home cell, where chance key matches would account for 0.034; the
double-hash walk finds the same 6,352 home hits and nothing past home. The main index was built with linear
probing. Note that 99.1 % of these hits sit at their home cell although the table is 70 % full: real reads hit
keys that were inserted early (Task 4 measures probe lengths per read set rather than assuming the
load-factor formulas). Whether the oracle binary the owner installs was built with `LINEAR_PROBING` is Task 3's
check (a double-hashing oracle voids Decision 4; stop and report).

## 6. Classification of a fragment, up to the taxon stream

`ClassifySequence` (`classify.cc:791-968`), called once per fragment: mate 1 with an empty mate 2 when single-end
(`classify.cc:600-604`), the two mates when paired (`classify.cc:595-599`). With translated search off
(`frame_ct` = 1, `classify.cc:803`):

1. **Tokens** (`classify.cc:815-855`). For each mate (the second only when paired, `classify.cc:816-817`): load the
   scanner with the mate's sequence (`classify.cc:828`), set `last_minimizer = UINT64_MAX` (`classify.cc:830`), and
   for every scanner item:
   - ambiguous → **AMBIG** (`classify.cc:832-834`); `last_minimizer` is *not* changed;
   - minimizer ≠ `last_minimizer` → set `last_minimizer`; **SKIP** if `minimum_acceptable_hash_value` ≠ 0 and its
     hash is below it, else **LOOKUP** of that minimizer (`classify.cc:835-845`);
   - minimizer = `last_minimizer` → **REPEAT** (`classify.cc:846-848`), no lookup.
   After mate 1 of a pair, one **MATE** border token (`classify.cc:853-854`).
   A minimizer is < 2^62, so the first clean k-mer of each mate is always a LOOKUP or SKIP. The shortcut runs
   across an AMBIG span: a minimizer after the span equal to the one before it is a REPEAT (Review Focus 7).
2. **Lookups** of the LOOKUP minimizers (`classify.cc:857-861`), §5.
3. **Replay** into the per-k-mer taxon list `taxa` and the tally `hit_counts` (`classify.cc:863-908`), with
   `last_taxon` starting at 0 for the fragment (`classify.cc:865`, not reset at the mate border):
   - AMBIG → push `AMBIGUOUS_SPAN_TAXON` (= 2^64 − 3, `classify.cc:36`, `870-872`);
   - MATE → push `MATE_PAIR_BORDER_TAXON` (= 2^64 − 1, `classify.cc:34`, `876-878`);
   - SKIP → taxon 0, `last_taxon = 0` (`classify.cc:879-882`);
   - LOOKUP → taxon = the looked-up value, `last_taxon = taxon`; if nonzero, **`minimizer_hit_groups += 1`**
     (`classify.cc:883-891`);
   - REPEAT → taxon = `last_taxon` (`classify.cc:892-897`);
   - for SKIP / LOOKUP / REPEAT push the taxon, and if nonzero `hit_counts[taxon] += 1` (`classify.cc:899-901`).
4. `total_kmers` = `taxa.size()`, minus 1 for the mate marker when paired (`classify.cc:912-914`); it matters only
   to a nonzero confidence (`classify.cc:733`).

So `taxa` has one element per k-mer of each mate plus the border, `hit_counts` maps each nonzero taxon to the number
of k-mers (not lookups) that carry it, and `minimizer_hit_groups` counts the LOOKUPs that hit. A mate shorter than
`k` contributes no element; a pair of two such mates gives `taxa` = [MATE].

**The reader** is klib's `kseq` as shipped in the Kraken 2 tree (`seqreader.h:14-22`; `kseq_read`,
`kseq.h:182-223`), copied into `Sequence` by `copy_from_kseq` (`seqreader.h:188-204`). What the scanner sees:

- **Header line.** Records start at the first `>` or `@` (`kseq.h:187-191`). The ID is the bytes after it up to the
  first whitespace byte (`isspace`: space, `\t`, `\n`, `\v`, `\f`, `\r`; `ks_getuntil` with `KS_SEP_SPACE`,
  `kseq.h:193`, `121-123`), so it never holds a CR. If that byte is not `\n` the rest of the line is the comment
  (`kseq.h:194`, `KS_SEP_LINE`), which is not printed in the output line (§8). A space right after `>` gives an
  empty ID.
- **Sequence lines.** Until a line whose first byte is `>`, `+` or `@` (`kseq.h:199`): a line's first byte is read
  alone and appended (`kseq.h:201`) unless it is `\n` (an empty line is skipped, `kseq.h:200`), then the rest of the
  line up to `\n` is appended to the same string (`ks_getuntil2(…, append = 1)`, `kseq.h:202`, `103`, `134-135`).
  After each line one trailing `\r` is removed **if the sequence accumulated so far (this line included) is longer
  than 1 byte** (`kseq.h:146`: `str->l > 1` is the whole string's length in append mode). So CRLF line ends are
  dropped on every sequence line, a line of `\r\r\n` keeps one `\r`, and the one case that keeps a lone CR is a
  record whose **first non-empty** sequence line is just `\r\n` (empty lines before it are skipped and append
  nothing, so the string is then `"\r"`, length 1): the sequence starts
  with a `\r`, a non-base to the scanner. A CR elsewhere inside a line is kept (a non-base). A FASTA sequence is
  all its lines concatenated; a sequence line starting with `>` or `@` starts the next record (`kseq.h:204`), one
  starting with `+` turns the record into FASTQ and the next lines are read as its quality (`kseq.h:211-218`).
- **Quality lines** (FASTQ, after a line starting with `+`, whose rest is skipped, `kseq.h:216`): appended line by
  line until the quality is at least as long as the sequence (`kseq.h:218`), with the same CR rule on the
  accumulated quality string (`kseq.h:146`). A record whose quality length differs from its sequence length, or
  with no quality line, makes `kseq_read` return -2 (`kseq.h:217`, `221`). The record is dropped silently and the
  batch reader ends the **current block** there (`LoadBlock`, `seqreader.h:124-135`; `LoadBatch`,
  `seqreader.h:170-177`), not the input: the next `LoadBlock` / `LoadBatch` call resumes by searching for the next line
  that starts with `>` or `@` (a mismatch sets `last_char = 0` first, `kseq.h:220`). After a quality that is too
  long that is the next record; after one that is too short, the following record's lines were already consumed
  as quality, so the search resumes further on, and a record assembled from what follows can even be accepted
  (`ref/tests/test_reads.py`, `test_reader_short_quality_reads_on`). Only a
  block that comes back empty — the bad record was the first of its block — ends the thread's loop
  (`classify.cc:556-557`). Single-end with `--threads 1` and blocks of 3 MiB of sequence (`classify.cc:538`): the
  bad record is skipped and classification goes on, unless it is the first record of a block, which ends the
  input. Paired (batches of 10,000 records per file, `classify.cc:542-544`): a bad record in either file cuts that
  file's batch short, the pairs of the block stop at the shorter batch (`classify.cc:567-580`), the surplus records
  of the other batch are dropped, and the next batches pair records that are no longer mates. With several
  threads another thread may read on past an empty block (not modelled;
  the model is `reads.read_fastx` / `read_fragments`, one thread). *(Corrected 2026-11-26 by Task 3 from the
  source; it said "the end of the input", which holds only for a first-of-block record.)* Qualities are not used
  (no `-Q`).
- Task 3 owns these corner cases against the installed oracle (Review Focus 6).

## 7. The vote

`ResolveTree(hit_counts, …)` (`classify.cc:728-780`) with confidence 0:

- For each taxon `t` in `hit_counts`, `score(t)` = Σ `hit_counts[t2]` over the taxa `t2` in `hit_counts` with
  `IsAAncestorOfB(t2, t)` — the hits on `t`'s root-to-leaf path, `t` included (`classify.cc:736-746`).
- `max_taxon` = the taxon with the highest score; a tie with the current maximum replaces `max_taxon` by
  `LCA(max_taxon, t)` (`classify.cc:748-754`). Every score is ≥ 1, so the result is the **LCA of all taxa that
  reach the maximum score**, independent of the `unordered_map`'s iteration order (two leaves with equal path
  scores resolve to their LCA, Review Focus 5). An empty tally gives 0.
- `required_score = ceil(0 × total_kmers) = 0` (`classify.cc:733`): the climb of `classify.cc:757-777` never runs
  (`max_score < 0` is false) and the call is `max_taxon`.
- **Hit groups:** the call is voided (unclassified) if `minimizer_hit_groups < minimum_hit_groups` = 2
  (`classify.cc:918-920`), whatever the scores.
- **Escalation (Decision 5):** the hardware tally holds at most `T_MAX` distinct taxa. A fragment whose
  `hit_counts` has more than `T_MAX` keys is returned with the ESCALATE flag and no call (§10.2), and the host
  classifies it with the model. The model computes the call for every fragment and the flag exactly
  (`len(hit_counts) > T_MAX`) and reports the escalated fraction per read set. `T_MAX` = **8**, chosen by Task 4 from the
  measured distribution of distinct taxa per fragment (§11: ≤ 0.1 % of fragments escalated on every read set × index; at 4, up to 1.2 % escalate).

## 8. The output line

`ClassifySequence` writes one line per fragment, in input order (the output priority queue,
`classify.cc:496-502`, `653-711`), tab-separated (`classify.cc:928-965`):

1. `C` if the call is nonzero, else `U` (`classify.cc:928-931`).
2. The sequence ID: mate 1's header up to the first whitespace (`seqreader.h:32`, `190`); when paired, with a
   trailing `/1` or `/2` removed if the ID is longer than 2 characters (`TrimPairInfo`, `classify.cc:782-789`,
   `932-935`).
3. The call's external ID (`classify.cc:937`, `946`); 0 when unclassified (node 0's external ID is 0).
4. The length: `len` single-end, `len1|len2` paired (`classify.cc:950-953`).
5. The hit list (`AddHitlistString`, `classify.cc:970-1011`), or `0:0` when `taxa` is empty (`classify.cc:959-960`):
   consecutive equal elements of `taxa` are merged into runs; a run prints as `<external id>:<count>` (taxon 0 →
   `0:<count>`), an ambiguous run as `A:<count>`, the mate border as `|:|`; runs are separated by one space. The
   last run prints **without** a trailing space, except an ambiguous last run, which prints `A:<count> ` **with**
   one (`classify.cc:999-1007`).

Then `\n` (`classify.cc:965`).

## 9. DDR4 layout

Plan Decision 4, as implemented and tested in `ref/kmer/layout.py` (`ref/tests/test_layout.py`); the numbers are from
`evidence/gate0/sizing/runs_main.txt` and `runs_small.txt` (**model** / **derived**, each with its arithmetic there).

**Lines.** A line is 16 cells, 64 B, cell `16·line + j` at bytes `4j … 4j+3`, little-endian. `n_lines = ceil(capacity / 16)`.
The extended array is `E[i] = cell[i mod capacity]` for every line index `i ≥ 0` (cell index `16·i + j`): a table whose
`capacity % 16 ≠ 0` has a last line that holds the table's tail and then its head, and the lines at or beyond `n_lines`
repeat the head, which is how a probe wraps past cell `capacity − 1` without leaving a slice.

**Slices.** `L_c = floor(c · n_lines / 4)` for `c = 0 … 4` (`L_4 = n_lines`). Channel `c` stores the extended lines
`[L_c, L_{c+1} + OV)` at local lines `0 …` (`Layout.slice(c) = (L_c, L_{c+1} − L_c + OV)`; channel 3 includes the lines at or beyond
`n_lines`). `OV = ceil((max_run + 17) / 16)` lines, `max_run` the longest cyclic run of occupied cells (value field
nonzero, §4.2; `layout.max_run`, chunked over the memmap, the wrap included). A table that has no empty cell is an error
(a probe would never end except by the full-table rule). **fits** = every slice ≤ 2^26 lines (4 GiB); the loader refuses
(`ValueError`) a table that does not fit, and the sizing can build the layout with `strict=False` to report why.

**Which channel.** A lookup is sent to the channel whose *own* range `[L_c, L_{c+1})` holds its home line
(`Layout.locate(cell) = (channel, local line)`); a line in an overlap is stored by two channels (`Layout.holders(line)` lists both) but a
probe never starts there. `sparse_image(db, layout, lines)` gives, for each extended line, the 64 bytes at every
`(channel, local line)` that holds it (for the loader and the Task 5 vectors).

**Why no probe leaves its slice (derived).** A probe from a home cell in line `h ≤ L_{c+1} − 1` reads the occupied run it
starts in and the empty cell that ends it: at most `max_run + 1` cells, so its last cell is in line
`≤ L_{c+1} − 1 + floor((15 + max_run) / 16)`, which is below `L_{c+1} + OV` for `OV = ceil((max_run + 17) / 16)` (the exact need is `ceil(max_run / 16)` lines of overlap, and the formula carries 1–2 lines of margin over it: main index need 16, `OV` 17). `Layout.probe_fits(home_cell, cells_read)` is that test on an actual probe
(`cells_read` counts every cell read, the terminating one included, as `cht.lookup`'s `cells_probed`); `test_layout_no_probe_leaves_slice`
checks it for every occupied start of random tables at load factor 0.7, and `test_ov_exact_need_at_slice_boundary` puts a run of each length `m` = 1…69, 254…257 (every `m mod 16`) at the last own cell of a slice and shows that
`ceil(m/16)` lines pass, one fewer fails, and the formula's `OV` is 1–2 lines above the need.

**PROBE_OVERRUN (RTL contract).** The RTL keeps, per lookup, the local line of the next cell it is about to read; if that local line is
`≥` the slice's line count (`Layout.slice(c)[1]`), it does not issue the read, stops the probe, and sets `PROBE_OVERRUN` on the fragment
(§10.2). With `OV` computed from the loaded table this cannot happen (the proof above); the flag exists so that a table loaded with another
`OV`, or a corrupted line, ends in a host re-classification and not in a read of another channel's address space. The card gets its layout values (each slice's line count, the `L_c`
boundaries, `OV`) from CSRs the loader writes (Gate 1), and the next cell of a probe is computed on the **extended** index (home + j, not reduced mod `capacity`), the same index `probe_fits` takes.
`batch.lines_per_lookup` (the statistics of §11) counts a probe that wraps the table's end on the physical table, while the layout reads extended lines; the two differ only when `capacity % 16 ≠ 0` (the small index) and only for probes that cross the table's end.

**Main index (Standard-16, 2026-10-22; `runs_main.txt`).** capacity 4,000,000,000; size 2,803,445,161 (load factor 0.700861,
**derived**); `max_run` 254 cells (first cell 3,718,914,275, channel 3; **model**, 35.7 s on labhost); `OV` = ceil((254 + 17) / 16) = 17
lines; `n_lines` 250,000,000; every slice 62,500,017 lines = 3.725291 GiB against 2^26 = 67,108,864 lines: **fits**; 4,608,847 lines =
294,966,208 B spare per channel. Small index (Viral; `runs_small.txt`): capacity 166,112,914, `max_run` 268, `OV` 18, slices of
2,595,532–2,595,533 lines (0.154706 GiB). The model's longest probe on the 1,000,000-pair read sets is 158 cells on the main index (157 on `hmp_mock`, 158 on `zymo_mock`; §11), below `max_run` 254, as it must be.

## 10. Read framing and the CALL / TRACE records

Fixed here from Decisions 3 and 6. All multi-byte fields are little-endian; bit 0 is the least significant bit of
the first byte.

### 10.1 Read framing (host → card)

- A **batch** is a sequence of fragments; the number of fragments in a batch is given out of band (a CSR, Gate 1),
  because an empty fragment is legal.
- A **fragment** is a 32-bit header word followed by its symbols:
  - the header is Decision 6's 32-bit length header; the length `n`, the number of 4-bit symbols that follow,
    is its low 24 bits [23:0], and bits [31:24] are reserved and must be 0 (nonzero → `MALFORMED`, §10.2). Why 24:
    the CALL record's `kmer_count` and `hit_groups` and the TRACE record's `run_length` are 24-bit fields, and
    every one of them is bounded by `n` (`kmer_count` ≤ `n` − 1 for a pair, ≤ `n` single-end), so a 24-bit length
    guarantees none of them overflows; 16,777,215 symbols is ≥ 5 × 10^4 times a 2 × 150 bp pair (301 symbols). The
    host classifies a longer fragment with the model instead (as for ESCALATE) and never sends it. The reserved
    byte keeps the header one 32-bit word as Decision 6 fixes it while leaving room for Gate 1.
  - symbol `j` (0-based) is in byte `4 + ⌊j/2⌋` of the fragment, low nibble for even `j`, high nibble for odd `j`;
  - the fragment is zero-padded to a multiple of 8 bytes, so every header is 8-byte aligned (a 2 × 150 bp pair:
    4 + 151 = 155 → 160 bytes, 3 % padding).
- **Symbols** (Decision 6): `0 1 2 3` = `A C G T` — the codes of the oracle's table (`mmscanner.cc:42-45`), so a
  base symbol's low 2 bits are the scanner's 2-bit code; `4` = any other byte (the scanner's reset,
  `mmscanner.cc:129-136`); `5` = mate boundary; `6`–`15` reserved. The host maps bytes with `scanner.BASE_CODE`
  (lower case = upper case; IUPAC, `N`, `U`, everything else → 4).
- A single-end fragment has no `5`; a pair is mate 1, one `5`, mate 2 (`n = len1 + 1 + len2`; an empty mate is
  zero symbols, so a pair of empty mates is the single symbol `5`). A fragment with nonzero header bits [31:24], a
  reserved symbol (6–15) or more than one `5` is malformed (`MALFORMED`, §10.2).
- **Finding the next fragment (ruling K-11).** The card always takes `n` from header bits [23:0], whatever bits
  [31:24] hold, consumes exactly `n` symbols and the zero padding to the next 8-byte boundary, and reads the next
  header there; this holds for every fragment, malformed or not. A `MALFORMED` fragment therefore costs one CALL
  record and nothing else, provided its `n` is right; a header whose `n` is itself wrong desynchronises the rest
  of the batch, which the card cannot detect — the framing is produced by the host packer, and the host checks
  that the number of CALL records and every `read_index` are as sent (§10.3's parse rule).
- **Card limit** *(2026-12-16, Gate 1 ruling G1-2)*: **`FRAG_MAX_SYM` = 16,368 symbols** (8,192 B with header and
  padding). The card stores each fragment whole before it scans it (16 KiB per lane, two maximal fragments;
  `docs/rtl.md` §6.5). A fragment with `n > FRAG_MAX_SYM` is consumed like any other (framing by `n`, ruling K-11) but
  not buffered and not scanned: it returns one CALL with `OVERSIZE` (§10.2) and the host classifies it with the model,
  as it does a fragment with `n ≥ 2^24`, which it never sends. The checks are made in this order: header bits [31:24]
  nonzero → `MALFORMED` (whatever `n`); else `n > FRAG_MAX_SYM` → `OVERSIZE` (its symbols are not examined); else a
  reserved symbol or a second `5` → `MALFORMED`. No committed vector set holds a fragment over the limit (the longest
  fragment is 224 bytes), so none is re-validated. Long-read workloads (ONT) go to the host whole.
- The scanner restarts at the boundary exactly as at a new sequence (`classify.cc:828-830`): the boundary is not
  a non-base inside a mate, and no k-mer spans it.

### 10.2 CALL record (card → host), 128 bits, one per fragment, in fragment order

| Bits | Width | Field | Justification |
|---|---:|---|---|
| [31:0] | 32 | `read_index`: the fragment's 0-based position in its batch | a batch of up to 2^32 − 1 fragments; the pinned cuts have 10^6 pairs (both read sets, Task 1) and 8 × 10^6 pairs (`hmp_mock`, fix wave 1, ruling K-16), and a whole read set (15.4 M pairs) fits |
| [63:32] | 32 | `taxon`: the internal taxon ID of the call, 0 = unclassified | main needs 16 bits (62,382 nodes, 2^16 = 65,536: 3,154 nodes or 5 % headroom); a 32-bit cell allows `value_bits` up to 31 (`build_db.cc:199-205`, `compact_hash.h:31-36`), so 32 covers every index §1 accepts; the host prints `external_id[taxon]` |
| [87:64] | 24 | `kmer_count`: `total_kmers` (§6.4), k-mers of both mates including ambiguous, excluding the border | < 2^24 by §10.1 |
| [111:88] | 24 | `hit_groups`: `minimizer_hit_groups` (§6.3) | ≤ `kmer_count` |
| [127:112] | 16 | `flags` | |

`flags`: bit 0 `CLASSIFIED`, bit 1 `ESCALATE`, bit 2 `PROBE_OVERRUN`, bit 3 `PAIRED`, bit 4 `MALFORMED`, bit 5
`OVERSIZE` *(added 2026-12-16, Gate 1 ruling G1-2; until then bits 5–15 were reserved)*, bits 6–15 reserved, 0. What the
other fields hold under each:

| Flag | Set when | `taxon` | `kmer_count`, `hit_groups` | Host action |
|---|---|---|---|---|
| `CLASSIFIED` | the call is nonzero after the hit-group rule (§7) | the call | as defined | prints `C` and `external_id[taxon]` |
| no flag among `CLASSIFIED`, `ESCALATE`, `PROBE_OVERRUN`, `MALFORMED`, `OVERSIZE` (an ordinary unclassified fragment; `PAIRED` may be set) | the call is 0 | 0 | as defined | prints `U` and `0` |
| `ESCALATE` | more than `T_MAX` distinct taxa in the tally (§7) | 0 (`CLASSIFIED` = 0) | as defined (they do not depend on the tally) | classifies the fragment with the model |
| `PROBE_OVERRUN` | a probe reached the end of its DDR4 slice (Decision 4) | as produced, not trusted (`CLASSIFIED` as produced) | as produced | classifies the fragment with the model |
| `PAIRED` | the fragment had one `5` | unaffected | unaffected | prints `len1\|len2` |
| `MALFORMED` | §10.1 (reserved header bits, reserved symbol, two `5`) | 0 (`CLASSIFIED` = 0; no other flag set) | 0, 0 | reports a host packing error |
| `OVERSIZE` *(2026-12-16, G1-2)* | `n > FRAG_MAX_SYM` = 16,368 with header bits [31:24] zero (§10.1) | 0 (`CLASSIFIED` = 0; no other flag set, `PAIRED` included) | 0, 0 | classifies the fragment with the model |

`ESCALATE` and `PROBE_OVERRUN` may both be set. A record with `PROBE_OVERRUN` takes that row's host action whatever
`CLASSIFIED` holds (final-review M1, 2026-12-17). The host prints columns 1–4 from `CLASSIFIED`, `taxon`, its own
copy of the header and the mate lengths.

### 10.3 TRACE and END records (TRACE mode only), 64 bits each

| Bits | Width | Field |
|---|---:|---|
| [31:0] | 32 | `taxon`: internal ID of a taxon run (0 = no hit: a miss, a SKIP, or a REPEAT of either); 0 for every other kind |
| [55:32] | 24 | `run_length`: kinds 0–2, the run's length ≥ 1 (1 for a border); kind 3, the number of TRACE records of this fragment before the END record |
| [63:56] | 8 | `kind`: 0 = taxon run, 1 = ambiguous run (`A:n`), 2 = mate border (`|:|`), 3 = END; 4–255 reserved |

Runs are exactly `AddHitlistString`'s (`classify.cc:976-998`): maximal runs of equal elements of `taxa`. Widths:
`taxon` as in §10.2; `run_length` ≤ `kmer_count` + 1 < 2^24 (§10.1).

**Stream (ruling K-8).** Outside TRACE mode the card → host stream is CALL records only, one per fragment, in
fragment order. In TRACE mode each fragment produces, in this order and contiguously: its TRACE records (kinds
0–2) in `taxa` order, then exactly **one END record** (kind 3, `taxon` 0, `run_length` = the number of TRACE
records just emitted), always, also when there are none, then its 128-bit CALL record. The END record is what makes
the stream self-delimiting: a 64-bit TRACE record and the first 64 bits of a CALL (`read_index | taxon`) cannot be
told apart (a CALL with `taxon` < 2^24 reads as `kind` 0). **Host parse rule:** read 64-bit records until one with
`kind` 3; check that its `run_length` equals the number of records read before it (and that none had a reserved
kind), else stop with a framing error; then read the 128-bit CALL; check its `read_index` is the next expected one.
The TRACE records carry no read index; the CALL that follows names the fragment. A fragment with no TRACE record
(END count 0) prints `0:0` (empty `taxa`, `classify.cc:959-960`).

**TRACE on a flagged fragment (ruling K-8):**

- `ESCALATE`: the full TRACE list is emitted (`taxa` does not depend on the tally); the host may discard it, since
  it classifies the fragment with the model.
- `PROBE_OVERRUN`: the list is emitted as produced and is not trusted (a taxon on it may come from a probe that
  stopped at the slice end); the host reclassifies with the model.
- `MALFORMED`: an empty list (END with count 0), then the CALL with `taxon` = 0, `kmer_count` = 0,
  `hit_groups` = 0.
- `OVERSIZE` *(2026-12-16, G1-2)*: as `MALFORMED`: an empty list (END with count 0), then the CALL with `taxon`,
  `kmer_count` and `hit_groups` 0 and `OVERSIZE` as its only flag.

### 10.4 What a testbench or a run matches (ruling K-18)

The vector sets (`tb/vectors/`; the format reference is the docstring of `ref/kmer/vecfmt.py`, with a guide in
`tb/vectors/README.md`) give, per case, the records above and the lookups the model made. They are matched as
follows:

- **CALL, TRACE and END records: exactly**, all bits, **in fragment order** (§10.2–10.3). A batch of several cases
  carries each case's position in the batch as `read_index` (a case stores 0).
- **Lookups: per fragment, the MULTISET of `(channel, home cell, cells_probed)`.** The lists `expected.lookups`
  (`[channel, local_line, cells_probed]`, `local_line` from `Layout.locate` of the home cell) and
  `expected.lookup_home` (the home cell index of each lookup, the parallel list) give it. The **order** of the
  lookups within a fragment and across fragments is **not part of the contract**: engines may issue lookups in
  parallel and out of order (§11's proposal). A checker that compares the lists in order is wrong. The stored order is
  the model's token order, for readability only.
- **Counters:** `LOOKUPS[c]` and `LINES[c]` (`MEASUREMENT.md`) are sums over that multiset. `LINES` needs `lookup_home`:
  a lookup reads the lines `home_line` .. (`home cell` + `cells_probed` − 1) // 16, which `local_line` and
  `cells_probed` alone do not determine.

## 11. Sizing

Task 4 (`ref/sizing.py` → `evidence/gate0/sizing/sizing.txt`; the statistics `stats_<set>_<index>[_se].json` by `ref/stats_summary.py`).
**Caveat for every figure of this section:** the lookup statistics are **model** figures. *(Updated 2026-11-27, Task 7 fix round 1:)* Task 3
Step 4 has since found the model's output byte-identical to the oracle's on 24 of 24 runs, these eight read-set × index runs among them, with
no model change (`evidence/gate0/model_vs_oracle/README.md`), so the statistics stand as computed; they would be re-run only if the model
changed. (2026-11-26 text: "pending the oracle comparison … Kraken 2 is not installed on labhost yet".) Every rate below is **derived**; those that rest on the
main index's DDR4 working set are **predictions** (below). **Engine rate** = what the four DDR4 channels sustain for lookups, host path excluded; **end-to-end rate** = host path included ("Host path" below). Read sets: the first 1,000,000 pairs of `hmp_mock` and `zymo_mock`, paired
(fragment = a pair) and single-end (mate 1 only, `_se`), both indexes; 1 thread, `t_max` unbounded.

**Lookup cost (model).** Per fragment, main index: `hmp_mock` pairs 6.102 lookups (single-end 3.060), `zymo_mock` pairs 8.582 (single-end 4.292);
per base 0.0302 / 0.0335. Of the clean k-mers 66.4–66.6 % are the repeat shortcut, 28.9–29.1 % are skipped by `minimum_acceptable_hash` and
4.6 % are looked up; the skipped share of the minimizers that are not repeats is **86.40 %** (`hmp_mock`) and **86.37 %** (`zymo_mock`), the
capped index's 0.8638 (§4.3) as it must be; the small index has no cap (0 % skipped; 33.4–33.6 % of clean k-mers looked up; 44.9 / 63.0 lookups per pair).
Cells probed per lookup: 1.398 / 1.473 (main), 6.056 / 5.980 (small, the unsuccessful-search expectation at load 0.70 being
(1 + 1/(1 − 0.7)^2)/2 = 6.06); lines touched per lookup at BURST 1: **1.0250 / 1.0296** (main), 1.3159 / 1.3112 (small); 128 B windows per lookup at BURST 2: 1.0034 / 1.0041 (main),
1.045 / 1.044 (small). 97.6–97.9 % of main-index lookups touch one line; the longest probe is 158 cells (main; 157 on `hmp_mock`, 158 on `zymo_mock`), 267 (small), both within `max_run`.

**Rates used (quoted from `cores/hbm_sweep/README.md`, "Sizing rule for Regime C engines", lines 1–3, with their labels; not re-measured).**
BCU-1525 DDR4, build002 (sha256 `0cb10c87…`), sweep 2, 64 B lines, whole-run counters at the measured clock, host path excluded:
24 requests in flight per channel (**silicon**, K 24 = first K at ≥ 95 % of the plateau); **80.41 M random 64 B lines per second per channel,
321.6 M over four** (**derived**: 5.146 GB/s ÷ 64 B; × 4; **silicon** aggregate 20.583 GB/s ÷ 64 B agrees), RAND BURST 1, 256 MiB working set;
chase latency 291.0 ns at K 24 (**silicon**). BURST 4: 7.478 GB/s per channel (**silicon**, `runs.csv`, RAND, P0 alone, ws_log2 28, K 16–128) =
34.23 ns per request. BURST 2 was not measured: **prediction** by linear interpolation of the request time, 12.44 ns (B1) + (34.23 − 12.44)/3 ns = 19.70 ns, 50.76 M requests/s per channel,
203.0 M over four. The memory-side rates are for four channels (P0–P3 at ui_clk 299.9961–299.9974 MHz, `figures.md:5`); the engine is assumed to run at 250 MHz (the vote-engine count below uses that).
**Working set:** the sweep's largest is 256 MiB per channel (ws_log2 28); hbm_sweep's rule (README, Sizing rule item 5) sizes "from the 256 MiB figure for tables of 16 MiB and up", and the measured trend with working set falls and flattens (aggregate RAND BURST 1, NID 1, K 48, `figures.md:65-77`, **silicon**: 22.279 GB/s at 2^20 → 20.665 at 2^24 → 20.566 at 2^28, 0.5 % from 16 to 256 MiB). This core's main-index slice is 3.725 GiB, so every engine rate on the
main index is an extrapolation of that trend and labelled a **prediction**; the small index's slice (0.155 GiB) is inside the measured working sets, so its rates are **derived** from the measured figure (conservative, the trend falling with size). Channels 1 and 2 need the end-to-end check below.

**Burst choice: BURST 1** (one 64 B request per line). Predicted lookups/s = 321.6 M ÷ 1.0250 = 313.8 M at B1 against 203.0 M ÷ 1.0034 = 202.3 M at B2 (`hmp_mock`
pairs): on the main index a probe almost never needs the second line (1.025 lines and 1.003 windows per lookup: a 128 B request saves almost no requests) and costs 1.58× the time of a 64 B one; on the small index B2 needs fewer requests (1.045 windows against 1.316 lines per lookup) but each costs 1.58×, so B1 is still faster (5.4 M against 4.3 M pairs/s, `hmp_mock`). B1 is also the measured rate. (**prediction** for the main index, **derived** for the small)

**Engine rate, main index (BURST 1, four channels, host path excluded, engine clock 250 MHz assumed; prediction, working set extrapolated).** fragments/s (pairs/s on the paired rows, reads/s single-end) = (321.6 M ÷ lines per lookup) ÷ lookups per fragment:
`hmp_mock` pairs 313.8 M ÷ 6.102 = **51.4 M pairs/s** (10.4 G bases/s; single-end 102.7 M reads/s); `zymo_mock` pairs 312.4 M ÷ 8.582 = **36.4 M pairs/s**
(9.3 G bases/s; single-end 73.0 M).
**Engine rate, small index (derived** from the measured 256 MiB rate, which the 0.155 GiB working set lies inside**):** 5.4 M pairs/s `hmp_mock`, 3.9 M `zymo_mock` (lines per lookup 1.32, 45–63 lookups per pair).

**Caveat to every engine rate above: the reads and CALL records are not in it (derived).** The rates count DDR4 lookups only. In resident-read mode, and on a host path that writes the reads into DDR4 (memory-mapped, §12 item 15), each fragment's reads are also read from the channel and its 16 B CALL record written to it.
Per `hmp_mock` pair: (112.0 + 16) B ÷ 64 B = **2.0 sequential 64 B lines** beside 6.102 × 1.0250 = **6.25 random lookup lines** (`zymo_mock`: (137.32 + 16) ÷ 64 = 2.40 beside 8.582 × 1.0296 = 8.84). A sequential line costs 64 B ÷ 17.874 GB/s = 3.58 ns
(hbm_sweep figure 6, **silicon**, P0 alone, LINEAR BURST 16 / 64, ws_log2 28, K ≥ 8 / 2, reads only, `figures.md:245-262`), a random one 1 ÷ 80.41 M = 12.44 ns (figure 1). If the two simply add, channel time grows by 2 × 3.58 ÷ (6.25 × 12.44) = **9.2 %** (`zymo_mock` 7.8 %), so the engine rate
would be 1 − 1 ÷ 1.092 = **8.4 % lower** than the prediction in resident mode (`zymo_mock` 1 − 1 ÷ 1.078 = 7.2 %; **derived**, an estimate on that assumption; corrected 2026-11-27 from "about 9 % lower", parked W3). Priced as random lines the same 2 lines would be 2 ÷ 6.25 = 32 % (the unfavourable end); figure 6 has no writes and no read/write turnaround, so the 9.2 % is an estimate, not a bound. The headline prediction is not changed;
the `OTHER_LINES` counter (`MEASUREMENT.md`) measures it. `sizing.txt` §2 carries the same arithmetic.

**Contexts.** hbm_sweep's rule: 24 requests in flight per channel = 96 over the four (**silicon**, K 24: 5.079 GB/s = 98.7 % of the 5.146 GB/s plateau, `figures.md` figure 1; the 321.6 M lines/s is built on the plateau, K ≥ 32; **derived** 4 × 24).
A context is one outstanding lookup: the minimizer hash, its home cell and key (`key_bits` ≤ 17), the probe's cell count, and the index of the fragment slot it belongs to. The fragment slots hold the per-fragment state (scanner
window, last minimizer and taxon, the `T_MAX`-entry tally of taxon (≤ 32 bits) and count (24 bits), `kmer_count`, `hit_groups`). Lookups go to the four local ports P0–P3, never through the crossbar port P4 (hbm_sweep README, Sizing rule item 4).
A lookup's channel is chosen by its hash, so `n` lookups in flight put X ~ Binomial(`n`, ¼) on a channel (mean `n`/4, sd √(`n`·3/16)), **derived**: `n` = 96 gives mean 24, sd 4.24, P(X < 24) = 46 %, expected 96.0 % of the plateau (figure 1's curve read by linear interpolation between plan K's, **prediction**; the interpolation is shown below);
`n` = 128 gives mean 32, sd 4.90, P(X < 24) = 3.8 %, P(X < 16) = 0.02 %, expected 99.5 %; `n` = 160: 0.1 %, 100.0 %.
*Interpolation behind the expected fractions (**derived**).* hbm_sweep figure 1 (`figures.md:19-41`, **silicon**, P0 alone, RAND BURST 1, ws_log2 28, NID 1) is measured only at K = 1, 2, 4, 8, 16, 24, 32, …; the rows around the means used here are
`figures.md:28-31`: K 8 → 2.641, **K 16 → 4.379**, **K 24 → 5.079**, **K 32 → 5.146** GB/s. A channel with x requests in flight is read off the straight line between the two rows that bracket x, e.g. x = 20 lies between K 16 and K 24: 4.379 + (5.079 − 4.379) × (20 − 16) ÷ (24 − 16) = 4.729 GB/s;
x = 28 between K 24 and K 32: 5.079 + (5.146 − 5.079) × 4 ÷ 8 = 5.1125 GB/s; x ≥ 32 is the plateau 5.146. The expected fraction is Σₓ P(X = x) · curve(x) ÷ 5.146 (X ~ Binomial(`n`, ¼)): 96.0 % for `n` = 96 (mean 24, itself a row, 98.7 %; the spread below the mean costs more than the spread above gains) and 99.5 % for `n` = 128.
The curve between rows was not measured (the real rise may lie above the chord); the percentages are a prediction.
**Proposal for Gate 1 (not a decision):** per-channel request queues with back-pressure, fed from a shared pool of fragment slots that issues lookups ahead (the lookups of one fragment are independent of each other; only the replay of the taxa is in order),
sized for 128 lookups in flight; with about 6–9 lookups per pair that is at least 128 ÷ 6.1 ≈ 21 fragments in flight (**derived**). §12 item 14.

**`T_MAX` = 8.** Distinct taxa per fragment (mean / p99 / p99.9 / max) and the escalated fraction (distinct > T) at T = 4 / 8 / 16 / 32, **model**:

| run | mean | p99 | p99.9 | max | > 4 | > 8 | > 16 | > 32 |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| hmp_mock main, pairs | 1.581 | 4 | 5 | 8 | 0.5543 % | 0 | 0 | 0 |
| hmp_mock main, single | 1.217 | 3 | 4 | 7 | 0.0463 % | 0 | 0 | 0 |
| zymo_mock main, pairs | 1.557 | 5 | 6 | 9 | 1.2127 % | 0.0002 % | 0 | 0 |
| zymo_mock main, single | 1.340 | 4 | 5 | 7 | 0.2379 % | 0 | 0 | 0 |
| hmp_mock small, pairs | 0.023 | 1 | 3 | 9 | 0.0102 % | 0.0004 % | 0 | 0 |
| hmp_mock small, single | 0.016 | 1 | 2 | 8 | 0.0019 % | 0 | 0 | 0 |
| zymo_mock small, pairs | 0.070 | 2 | 4 | 9 | 0.0769 % | 0.0001 % | 0 | 0 |
| zymo_mock small, single | 0.059 | 2 | 4 | 8 | 0.0255 % | 0 | 0 | 0 |

T = 4 fails the 0.1 % limit on three runs (up to 1.21 %); T = 8 meets it on all eight (worst 0.0004 %), so `T_MAX` = 8 (derived: the smallest of 4 / 8 / 16 / 32 with ≤ 0.1 % escalated on every run). The deepest
taxon depth is 31 (main), 14 (small); mean 7.3–8.3 (main).

**Vote engines at 250 MHz.** Cycle model (an assumption, to be replaced by Gate 1's simulated vote): 2 cycles for a fragment with ≤ 1 distinct taxon, else 4 + distinct × (deepest depth + 1) (one tree
node per cycle on each taxon's path to the root, 4 cycles overhead). Mean 12.83 cycles per pair (`hmp_mock`, main) and 12.87 (`zymo_mock`); engines = ceil(fragments/s × cycles ÷ 250 MHz) = ceil(51.4 M pairs/s × 12.83 ÷ 250 M) =
**3** (`zymo_mock` 2; single-end at 102.7 M reads/s 4). **prediction** (rates) on the model's statistics.

*Gate 1 (2026-12-17), restated from simulation (§12 item 14 (iii); ruling G1-11/T13-nv8):* the vote as built
(`docs/rtl.md` §7: interleaved ancestor walks through the parent RAM at read latency P = 4, a binary-search LCA of
ties) takes a mean of **23.99 cycles per vote on the 300-case `real` set** of that date and 48.00 over all 1,001,456 tallies of
`tb_km_vote` (mostly random multi-taxon tallies) (**sim**, `evidence/gate1/t5/sim_tb_km_vote.log`; at P = 3, before
timing fix 2, 20.27 and 44.29). In the full chain (km_top NL 16, the first 10,000 pairs of `hmp_mock` / `zymo_mock`,
main index) an engine is busy **20.0–20.7 cycles per vote** (**sim**, `evidence/gate1/t13/README.md`), against the
cycle model's 12.83 / 12.87 above. At 20.3 cycles `hmp_mock` pairs need ceil(51.4 M × 20.3 ÷ 250 M) = ceil(4.17) = 5
engines (**derived**), and NV must divide the 16 lanes, so **NV = 8 ships**: at NV 4 `hmp_mock` runs at 44.31 M pairs/s
(86.2 % of 51.4 M; engines 90 % busy, the vote binds), at NV 8 at 49.79 M (96.9 %; engines 51 % busy, memory binds);
`zymo_mock` 33.17 M at NV 4 and 33.40 M at NV 8 (33.29 M after timing fix 4's one-cycle lane output skids; **sim**: engine clock 250 MHz assumed, host path excluded, the
channels carry lookups only). The cost is 64 URAM (four parent-array copies) instead of 32. Single-end at the
predicted 102.7 M reads/s is not settled: eight engines at the paired samples' 20.3 cycles give 98.5 M votes/s
(**derived**; single-end fragments carry fewer distinct taxa, mean 1.217 against 1.581, but their cycles per vote were
not simulated), a Gate 2 question.
*Gate 2 (2026-12-24), answered:* simulated single-end votes take 11.25 (`hmp_mock`) and 15.24 cycles (`zymo_mock`), and NV 16 gives no gain over NV 8
(**sim**, `evidence/gate2/single_end/`), so NV 8 stays. The input parser, at 100.0 M reads/s, is the lower ceiling.

**Host path: engine rate against end-to-end rate.** (GB = 10^9 bytes here, as in `cores/lz4/README.md`: lz4's GB/s figures are bytes ÷ seconds ÷ 1e9, `sw/xdma_rate.py:48`, `sw/lz4_run.py:207-208`; not GiB, so no conversion is needed.) The 4-bit stream (§10.1) is 112.0 bytes per `hmp_mock` pair and 137.32 per `zymo_mock` pair (mean padded bytes, **model**; 56.0 / 69.96 single-end), and the CALL record is 16 B (§10.2).
**kmer's own host path is unmeasured** *(until Gate 2: "Measured against predicted" below)*. The only measured host-path figures in the lab are lz4's (`cores/lz4/README.md:75-80`, **silicon**, lz4's shell, PCIe Gen3 x8, XDMA memory-mapped into DDR4, one queue each way): the **host-to-card rate 5.1–5.8 GB/s** and the **card-to-host rate 1.7 GB/s**,
measured, and **1.16–1.19 GB/s for a whole round trip** (host → DDR4 → 64 engines → DDR4 → host), which that README says is bound by the 1.7 GB/s card-to-host rate and by reading whole 68 KiB output slots back. The round trip does **not** apply to kmer, whose traffic is almost all host-to-card
(112–137 B of reads in, 16 B out per pair); it is kept here only as the named non-applicable reference. The applicable bounds (**derived** from lz4's **silicon** rates, a **prediction** for kmer's different path):
reads in, 5.1–5.8 GB/s ÷ 112.0 B = **45.5–51.8 M pairs/s** (`hmp_mock`), ÷ 137.32 B = **37.1–42.2 M** (`zymo_mock`) (single-end: 91.1–103.6 M and 72.9–82.9 M); CALL records out, 1.7 GB/s ÷ 16 B = 106.25 M fragments/s, at the engine rate 0.82 GB/s (`hmp_mock` pairs) and 0.58 GB/s (`zymo_mock`),
below the limit (single-end `hmp_mock` at 102.7 M reads/s needs 1.64 GB/s, within 4 % of it).

**Conclusion (engine rate against end-to-end rate).** The **engine rate** (DDR4-lookup bound, host path excluded; **prediction**, main index) is 51.4 M pairs/s on `hmp_mock` and 36.4 M on `zymo_mock`. The **end-to-end rate** (host path included; **prediction** from another core's **silicon** host-path rates, kmer's own path unmeasured)
is expected between 45.5 and 51.4 M pairs/s on `hmp_mock` (the host-to-card bound 45.5–51.8 M sets the low end, the engine the high end: the two are level) and at 36.4 M on `zymo_mock` (the engine binds: the host-to-card bound 37.1–42.2 M is at or above it); single-end: 91.1–102.7 M (`hmp_mock`) and 72.9–73.0 M (`zymo_mock`).
So the host path and the DDR4 lookups are within 16 % of each other, neither dominates: the earlier reading of the host path as 5× below the memory side came from using lz4's round-trip figure and is withdrawn. Which bound applies is decided by a measurement on kmer's own path (Gate 3; *done at Gate 2, 2026-12-24: neither, the host feed binds far below both, "Measured against predicted" below*). **Resident-read mode** (reads held in the spare DDR4 of each channel, 294,966,208 B) lets the engine rate be measured on silicon without the host path in the loop; only the one-time load of the reads crosses it.
Each resident fragment also needs its 16 B CALL record on the card, so the capacity is floor(294,966,208 ÷ (mean padded bytes + 16)) pairs per channel (**derived**): **2,304,423** `hmp_mock` pairs (112.0 + 16 = 128 B) and **1,923,856** `zymo_mock` pairs (137.320312 + 16 B), 9.2 M and 7.7 M over four channels;
the figures without the records, 2,633,626 and 2,148,015 (floor(294,966,208 ÷ 112.0), ÷ 137.320312), are the earlier values in `runs_main.txt` before the records were counted and are too high by 11.7 % (`zymo_mock`) and 14.3 % (`hmp_mock`). The first 8,000,000 `hmp_mock` pairs fit resident: 2,000,000 per channel × 128 B = 256,000,000 B ≤ 294,966,208 B.

**End-to-end data check for channels 1 and 2.** hbm_sweep's finding is single-bit **read-side** flips with the stored image intact (README, item 6 of the Sizing rule). So (a) a whole-table readback of the four slices after loading and after each run, with a per-slice sha256 compared with the sha256 of `sparse_image` of the same lines on the host,
proves the **stored** table, not the transient read flips of a lookup; (b) comparing every measured run's CALL records (and TRACE on the vector sets) with the model on the same reads guards the correctness of the **reported calls**, not of every read: a flip in a non-matching cell, or one that does not move the vote, changes no CALL.
(c) hbm_sweep's other option is a check value per table line: one 4-byte value per 64 B line is 62,500,017 × 4 B = 250,000,068 B per channel against 294,966,208 B spare (`runs_main.txt`), leaving 44,966,140 B, which holds floor(44,966,140 ÷ 128) = **351,297** `hmp_mock` pairs with their records (**derived**).
**Option (c) therefore cannot coexist with the 8,000,000-pair resident batch** (2,000,000 pairs per channel): with (c) the engine-rate run needs batches of at most 351,297 pairs per channel or a replay. The choice is left to Gate 1 (§12 item 14). A mismatch is a hardware fault, not a result.
The build uses the hbm_sweep termination policy (`launch_build.sh <name> dqterm`).
*Gate 2 (2026-12-24):* (a) and (b) are what was built; there is no check value (c). kmer's `launch_build.sh` takes no variant argument: every build is `dqterm`.

**Measured against predicted** *(Gate 2, 2026-12-24)*. PCIe card (`CARD0`), build002_r_Explore (`ebe251d9…`), NL 16 / NV 8 / KCTX 64 / TAGS 32, 250.003 MHz
measured, 32 host threads, quiet host; medians of three passes with (minimum–maximum), **silicon**, from `evidence/gate2/figures/figures.md`; shares are **derived**. The
predictions are this section's, those of the table load and readback `MEASUREMENT.md`'s (bytes ÷ link rate).

| Quantity | Predicted above | Measured | Measured ÷ predicted |
|---|---:|---:|---:|
| lookups per pair, `hmp_mock` / `zymo_mock` | 6.102 / 8.582 (1 M cuts) | 6.107 (8 M cut) / 8.582 | as the model |
| end to end, `hmp_mock` pairs, host path included | 45.5–51.4 M/s | **21.8 M/s (20.1–27.3)** | 42–48 % |
| end to end, `zymo_mock` pairs | 36.4 M/s | 12.6 M/s (12.5–14.5) | 35 % |
| end to end, single-end `hmp_mock` / `zymo_mock` | 91.1–102.7 M / 72.9–73.0 M reads/s | 27.1 M (25.7–32.0) / 23.2 M (22.6–25.2) | 26–30 % / 32 % |
| engine rate, main index, host path excluded | 51.4 M / 36.4 M pairs/s | **not measured** (needs resident mode, deferred) | |
| engine window of the streamed passes, main index | (no prediction) | 23.6 M (22.2–31.3) / 18.8 M (17.6–21.3) pairs/s | |
| small index, `hmp_mock` pairs, engine window | 5.4 M/s (engine rate) | 5.28 M/s (5.26–5.28) | 98 % |
| random 64 B lines, four channels, small index | 321.6 M/s | 311.7 M/s (310.7–311.8) | **96.9 %** |
| table load, 16.0 GB | 2.76–3.14 s | 7.58 s (one load), of which 5.27 s in DMA calls; 46.4 s of preparation before it are not in this | 2.4–2.7 × as long |
| table readback, 16.0 GB | 9.41 s | about 14.8 s (14.4–17.4 over all passes) | 1.6 × as long |

- **The host feed is what the predictions missed.** On the main index the engine stood ready without input for 53–58 % of its window (medians). The
  predicted bound was lz4's 5.1–5.8 GB/s of host-to-card transfer. The transfer reached less: 2.33–3.23 GB/s within a batch of the 8 M cut
  (**derived** from `km_host`'s stamps), where parsing and packing were ahead of it for 90 / 90 later batches. On the 1 M cuts, which the prediction's
  steady state does not describe, the start of the pass and single late batches count too. The engine window of `hmp_mock` corresponds to 2.6 GB/s of input (**derived**, 23.6 M × 112 B).
- **The main-index engine predictions are untested:** no main-index pass was bound by memory. The simulation gives 49.8 M and 33.3 M pairs/s (**sim**).
- **The memory prediction holds where memory binds:** the small index, whose slice lies inside hbm_sweep's measured working sets.
- **The predicted load and readback times count bytes over a link rate.** The measured times also hold the tools' own work: the readback after
  the load spent 6.65 s of 14.20 s in DMA calls (**silicon**, `t14/2026-12-23_p4_main/session.json`).

## 12. Open questions for Gate 1

1. **Bytes ≥ 0x80 in a read.** The oracle indexes its 256-entry table with a `char` (`mmscanner.cc:129`); with
   g++ on x86-64 `char` is signed, so such a byte reads outside the table (undefined behaviour; in practice a byte
   of the preceding member `last_ambig_` for 0xF8–0xFF, often 0 = `A`). The model and the framing treat it as
   "other" (4). Vector sets must not contain such bytes unless what the installed oracle does is measured. *(2026-11-27:)*
   still open: Task 3 Step 4 did not test such a byte, and no reader input (`ref/tests/data/`) or edge case
   (`ref/kmer/edge_cases.py`) contains one; how the host treats a read holding one, until it is measured, is a Gate 1
   decision.
   *Gate 1 (2026-12-16):* settled by ruling G1-8: such bytes are the host packer's, which maps them to symbol 4
   (`scanner.BASE_CODE`); the RTL sees 4-bit symbols only, and the oracle's behaviour on them stays a stated non-goal of
   the oracle comparison (`docs/rtl.md` §5).
2. **The off-by-one after a non-base (§3.7)** is reproduced on purpose; Task 3's `edge` vectors must show the
   installed oracle doing it (it follows from the code at the tag; a different oracle version may differ).
   *Settled 2026-11-27:* the installed oracle does it — the reader input `odd.fa` (record `n_at_0`) gives identical
   output from model and oracle (`evidence/gate0/model_vs_oracle/README.md`, tags `reader_odd_fa*`), and the `edge`
   set's `n_at_0` and `lone_cr_first_line` cases carry the oracle's own line, equal to the model's
   (`evidence/gate0/vectors/README.md`).
3. **Probing of the installed oracle.** The tag's Makefile defines `LINEAR_PROBING` and the main index was built
   with it (§5); Task 3 checks the installed binary (Ubuntu's package may use its own build flags).
   *Settled 2026-11-27:* the installed `classify` (built by the owner from tag 2.17.2) probes linearly — the
   main-index comparisons are identical, which a double-hashing build would not give on the lookups found past their
   home cell (`evidence/gate0/model_vs_oracle/README.md`, "arch.md §12.3").
4. **`hc % capacity` in hardware:** a 64-bit remainder by a 32-bit non-power-of-two constant per lookup (and
   `hc < minimum_acceptable_hash_value` before it, which skips 86 % of lookups on the main index). Gate 1 design.
5. **Probe lengths of real reads** are much shorter than the 70 % load factor suggests (99.1 % of hits at home in
   the sample, §5); Task 4 sizes `OV` from the longest run of occupied cells (Decision 4), which the miss walks do
   reach (82 of 477 misses read ≥ 10 cells).
6. **TRACE ordering with several engines:** §10.3 needs each fragment's TRACE, END and CALL records contiguous in
   one stream; an engine-interleaved output would need a read index in TRACE (the reserved kinds 4–255 leave room
   for a per-fragment start record).
   *Gate 1 (2026-12-16):* settled without a format change: an order FIFO of lane ids written at dispatch makes the record merger
   emit each fragment's TRACE, END and CALL contiguously and in fragment order (`docs/rtl.md` §6.4); TRACE mode may run
   below full rate (ruling G1-4).
7. **`opts.k2d` padding** (bytes 33–39, and the tail bytes 60–63) is uninitialised: bytes 33–39 are nonzero in
   both published indexes, and both ranges differ between runs of `kraken2-build` on identical inputs (observed on the oracle's own output files, three builds of 2026-11-27, `evidence/gate0/synth_db/`). A byte comparison of two `opts.k2d` files
   can differ for identical options; `K2Db` ignores both ranges, and a database's identity is the raw sha256 of
   `hash.k2d` and `taxo.k2d` plus the parsed `opts.k2d` fields (ruling K-19).
8. **`--minimum-hit-groups`:** the wrapper passes 2 (`scripts/kraken2:50`, `141`) while `classify` alone defaults
   to 0 (`classify.cc:105`): the oracle runs of Task 3 must go through the wrapper (or pass `-g 2`), and say which.
   *Gate 1 (2026-12-16):* the card's threshold is the CSR `MIN_HIT_GROUPS`, reset value 2 (ruling G1-9, `docs/rtl.md` §2.3).
9. **The reader:** klib `kseq` corner cases (§6: a first sequence line of just `\r\n` keeps its CR, a sequence
   line starting with `+` or `@`, a quality-length mismatch dropping the record and ending its block (corrected
   2026-11-26, §6; with more than one oracle thread another thread may read on past an empty block, which the
   one-thread model does not reproduce, so malformed FASTQ is compared at `--threads 1` only), empty records) belong to Task 3 (Review Focus 6); the host packer must reproduce whatever the
   installed oracle reads.
10. **Older indexes:** an `opts.k2d` shorter than 64 bytes (pre-`revcom_version` layouts, `classify.cc:277-283`
    zero-fills) and `revcom_version` 0 are refused rather than modelled.
11. **§10 widths (ruling K-7)** are the Gate 0 contract: CALL 128 bits (`read_index` 32, `taxon` 32, `kmer_count`
    24, `hit_groups` 24, `flags` 16), TRACE / END 64 bits, the fragment header one 32-bit word with `n` in [23:0].
    Gate 1 may revise them (with a dated note here and a re-validation of the vectors).
    *Gate 1 (2026-12-16):* kept as they are (ruling G1-6); the only change is the new flag bit 5 `OVERSIZE` (ruling G1-2,
    §10.1 / §10.2 notes), which no committed vector uses.
12. **The END record (ruling K-8)** that closes each fragment's TRACE list (§10.3) is a Gate 0 choice; Gate 1 may
    replace it (e.g. by a count in a start record or a wider TRACE record) if the record stream changes.
    *Gate 1 (2026-12-16):* kept (ruling G1-6); the record stream is §10.3's, packed into 256-bit AXI-Stream beats (ruling
    G1-10, `docs/rtl.md` §2.5).
13. **Resynchronisation after a bad header (ruling K-11):** `n` is trusted even when the header's reserved bits
    are nonzero (§10.1); a wrong `n` is not detectable on the card. Gate 1 may add a per-fragment check (a magic
    value or a checksum in bits [31:24]) if the host path proves able to corrupt framing.
    *Gate 1 (2026-12-16):* no resynchronisation check is added (ruling G1-6). The batch's `tlast` is checked against the CSR
    `N_FRAGS`, which stays authoritative; a disagreement sets the sticky `FRAMING_ERR` (ruling G1-10).
14. **Gate 1 choices left open by Task 4 (§11).** (i) Lookups in flight: the proposal is 128 (per-channel request queues with back-pressure, a shared fragment pool; mean 32 per channel, P(< 24) = 3.8 %); the minimum from hbm_sweep's rule is 96.
    (ii) How channels 1 and 2 are checked at run time: the whole-table readback (stored table only), the comparison of reported calls with the model, or a check value per table line (250,000,068 B per channel of the 294,966,208 B spare, leaving 44,966,140 B = 351,297 `hmp_mock` pairs with their records per channel: it conflicts with the 8,000,000-pair resident batch, §11).
    (iii) The vote's cycle model (§11) is an assumption; the engine count (2–4) is replaced by the simulated vote's.
    *Gate 1 (2026-12-16):* (i) 64 probe contexts per channel (`KCTX`) and 32 tags per lane (`TAGS`): 512 lookups in flight over
    16 lanes, above the 128 proposal and the 96 minimum (ruling G1-11; the throughput simulation, Task 13, may change
    them). (ii) No per-line check value in the RTL (ruling G1-7): Gate 2 checks channels 1 and 2 by the whole-table
    readback and by CALL-against-model. (iii) Tasks 5 and 13 measure the vote's cycles in simulation (**sim**) and
    restate §11's "Vote engines".
    *Gate 2 (2026-12-24):* (ii) built as ruled: whole-table readback after every pass and every CALL against the model; no mismatch on
    build002 (**silicon**). A read flip that changes no CALL would pass unseen.
15. **The host transport is not fixed (Task 7, fix wave 1).** XDMA memory-mapped into a DDR4 ring (as lz4's shell, the source of §11's host-path bounds), or AXI-Stream into the engines. It decides whether
    streamed runs share DDR4 with the lookups (the reads and CALL records then add to the lookup channels' traffic, §11 caveat) and which of the lab's XDMA AXI-Stream rules apply (32 B-aligned H2C source buffer,
    C2H opened `O_TRUNC` with one hardware transfer per read, errno 512 on a timeout). `MEASUREMENT.md` open item 5 carries it.
    *Gate 2 (2026-12-24):* settled: XDMA memory-mapped into on-chip rings (`km_buf`, `docs/rtl.md` §13). Streamed runs put no reads or records
    into DDR4, and the AXI-Stream rules do not apply.
16. **The full per-channel image writer is a Gate 1 host-tool item.** `layout.py` has `sparse_image` only (a dict of the lines a test touches); loading the table (step 1 of the table load) needs a writer of
    each channel's whole slice (§9), with its layout and taxonomy CSRs. `MEASUREMENT.md` open item 8.
    *Gate 2 (2026-12-24):* settled: `sw/km_load.py`.
17. **`PROBE_OVERRUN` and `MALFORMED` have no committed vector (Task 5 review, ruling K-25).** Every committed case
    carries the oracle's line, and neither flag has one: `MALFORMED` is a host packing error the oracle never sees,
    and `PROBE_OVERRUN` cannot occur on an image written from a consistent table (the overlap is sized from
    `max_run`, Decision 4). The committed sets exercise flag values 0, 1, 2, 8, 9 and 10 only. Gate 1's testbench
    needs directed cases for both: fragments with reserved header bits, a reserved symbol and two `5` symbols
    (§10.1), and a fault-injected image whose probe reaches the end of its slice (§9), each checked against the
    record §10.2–10.3 defines.
18. **Heartbeat sampler (`MEASUREMENT.md` check `freeze`, primary; open item 9; ruling K-27).** A process inside the
    run's own `agentctl` scope writes a monotonic timestamp every 100 ms during every FPGA pass and every CPU
    repetition. A gap of more than 1 s voids the pass. The file lives on a local tmpfs (`/dev/shm`) and is copied to
    the evidence directory afterwards. A sampler appending to NFS showed a false 1.02 s gap
    (`evidence/gate0/cpu_baseline/followup_tiny_20261127T0447Z/`).
    *Gate 2 (2026-12-24):* settled for items 18, 19, 22, 23, 24 and 25; `MEASUREMENT.md` open items 9, 10, 13, 14, 15 and 16 say how.
19. **Equal host-to-card transfers with completion stamps (check `freeze`, transfer-stamp rule; open item 10).** The
    host tool sends fragments in transfers of one size U ≤ 65,536 fragments (the last may be shorter) and stamps each
    completion. Stamps per batch inside larger transfers would give bimodal gaps and void honest passes.
    *Gate 2 (2026-12-24):* U is 524,288 B, not a fragment count.
20. **Per-fragment channel records (checks `call` attribution and `resident`; open item 11).** The host tool records,
    for every fragment, the channel or channels holding its bytes (resident region or host-path ring) and its CALL
    record.
    *Gate 2 (2026-12-24):* on stream passes the bytes are in no DDR4 channel, and wrong records are attributed through their lookups. The
    resident half is open: resident mode is deferred.
21. **The completion poll (check `freeze`, resident rule; open item 12).** It polls every ≤ 1 ms, at the run's nice 19
    (`MEASUREMENT.md`, "Priority (ruling K-29)"), with a host stamp just before the GO write and one at the poll that
    sees completion.
    *Gate 2 (2026-12-24):* open, a rule of resident passes only.
22. **A TRACE-mode stream path on silicon (check `output`; open item 13).** The output pass needs TRACE on the stream
    path in every session, whatever its speed (item 6, `MEASUREMENT.md` open item 4); without it every session is
    void.
    *Gate 1 (2026-12-16):* TRACE mode is the CSR bit `TRACE_EN` on the same output stream as the CALL records; it may run below
    full rate (ruling G1-4); the full-chain testbench runs every set with it on and off.
23. **Shell registers GO does not clear (checks `identity` and `clock`; open item 14).** The kmer shell keeps
    `csr_opus`'s MAGIC, VERSION, 64-bit `UPTIME` and `GO_COUNT`. GO clears only the engine's counters and flags, never
    these four.
24. **A session driver (checks `kernel`, `identity`, `freeze`, `layout`, `model` and the quiet-host rule; open item
    15).** It:
    - records the session start (after the programming, the rescan and the driver bind);
    - captures `journalctl -k`, `cardctl history pcie`, `agentctl status`, the host `boot_id`, and MAGIC / VERSION /
      `UPTIME` / `GO_COUNT` at the session's start and end;
    - runs the settle rule (the minimum settle, then waiting, polling, up to 600 s for a 1-minute load ≤ 4.0) and the
      heartbeat;
    - records the run's nice value (19, ruling K-29);
    - writes the CSV columns `MEASUREMENT.md` defines for these checks.
25. **A whole-cut expected-value tool (checks `call`, `counts`, `framing`; `MEASUREMENT.md` open item 16; final review
    m7).** For a measured cut it computes every fragment's CALL record (and TRACE / END records for the output pass)
    and the per-channel `LOOKUPS[c]` / `LINES[c]` on the extended layout, from the model at the recorded
    `model_identity`. `batch.classify_batch` gives neither; the reference path does, at about 750 pairs/s (about 3 h
    for the 8,000,000-pair cut, **derived**).
26. **The engine-clock counter `ENG_CLK` (check `clock`; `MEASUREMENT.md` open item 17; final review m7).** A
    free-running 64-bit count of engine-clock cycles, never cleared by GO, latched at GO and at done, so that f_eng
    can be measured against `UPTIME`. Not needed if the engine runs on aclk.
    *Gate 1 (2026-12-16):* the engine is one clock domain on `aclk` (ruling G1-1), so `ENG_CLK` is not built; how the probes reach
    the MIGs' `ui_clk` is a Gate 2 question for the owner (`docs/rtl.md` §1, §12).
