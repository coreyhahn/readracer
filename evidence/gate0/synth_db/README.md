<!-- SPDX-License-Identifier: Apache-2.0 -->
# Gate 0 evidence: the three small databases (Task 5, Part A)

**Current state (note of 2026-11-27, final fix wave, U2): the three databases are built by the oracle and reproducible;
see "Part B phase 1" below and `2026-11-27_partb/`. The status paragraph that follows is the Part A record of 2026-11-26
and is superseded.** Since the final fix wave `gen_synth_db.py` refuses (exit 2) an `--evidence` directory that already
holds `<name>.build.log` or `<name>.k2d.sha256`, so the Part B command below, which names this directory, is refused
now: a re-build names a new directory (README "Reproduce", step 1c).

Status at 2026-11-26T19:36Z: **the oracle is absent** (`sw/oracle.sh check` exits 3), so **no database has been built**.
What exists is everything that does not need it: the seeded inputs (`ref/gen_synth_db.py`, deterministic, tested), the
exact offline build sequence below, a Python replay of the build's arithmetic (**model**) that predicts each table's capacity,
size and occupied cells, and the check that compares the oracle's table with that prediction after the build. The build
logs and `*.k2d.sha256` files named in the plan are written here by Part B.

## What the generator writes (`kmpy ref/gen_synth_db.py --name tiny|small|capped --out data/synth/NAME`)

`inputs/taxonomy/nodes.dmp`, `names.dmp` (a seeded random tree, root 1, depth >= 5, external ids not in tree order),
`inputs/library.fna` (one FASTA file; every node has a genome; the root's is random, every other node's is its parent's with
seeded substitutions and short indels; headers `>kraken:taxid|<id>`), `inputs/inputs.sha256`, `inputs/inputs.json`. The same
seed and parameters give byte-identical files (`test_synth_inputs_are_deterministic_in_the_seed`; numpy is pinned, so the
stream is). The library is ONE file because `--add-to-library` copies each file to a random temporary name
(`add_to_library.sh:27,30`, `cp_into_tempfile.pl:32`) and `build_kraken2_db.sh:34-36` lists the library with `find`, i.e. in
directory order: one file gives one fixed order, so the second build of the same inputs can be byte-identical.

## The offline build (kraken2 2.17.2, commit 8c190b1b668825935dbf6dee5f969227dc8269bb; text read, nothing executed)

```
mkdir -p DB/taxonomy; cp inputs/taxonomy/{nodes,names}.dmp DB/taxonomy/
oracle.sh build -- --db DB --threads 1 --no-masking --add-to-library inputs/library.fna
oracle.sh build -- --db DB --threads 1 --no-masking [--max-db-size BYTES] --build        # BYTES only for `capped`
```
`gen_synth_db.py` runs this twice (`DB` = `db`, then `db_rebuild`), compares the builds (ruling K-19, a deviation from "the same `*.k2d` sha256"): raw sha256 equal for `hash.k2d` and `taxo.k2d`, and
PARSED FIELDS equal for `opts.k2d` (`build_db` writes it from an uninitialised stack struct, `build_db.cc:94-105`, so its padding bytes 33-39 and
60-63 may differ between identical builds); the raw sha256 of both `opts.k2d` and whether they happened to be equal are logged (exit 1 on a
difference), removes `db_rebuild`, and writes `NAME.build.log` and `NAME.k2d.sha256` here. It removes every
`KRAKEN2_*` variable from the environment first (`kraken2-build:71-84` reads them as defaults). `oracle.sh build -- ARGS` runs
`kraken2-build ARGS` unchanged, so its interface expresses the sequence: nothing is needed from `oracle.sh`.

| Step | What | Source |
|---|---|---|
| defaults | k 35, l 31, 7 spaces, load factor 0.7, `--threads 1` | `kraken2-build:30-34, 132-134`; seed template `:342-349` |
| `--add-to-library` | `scan_fasta_file.pl` writes `TAXID<TAB>seqid<TAB>taxid` per header; the file is copied to `DB/library/added/XXXXXXXXXX.fna`; `--no-masking` leaves `KRAKEN2_MASK_LC` empty so `mask_low_complexity.sh` (dustmasker) never runs | `kraken2-build:199-200, 183`; `add_to_library.sh:25-35`; `scan_fasta_file.pl:35-45`; `kraken2lib.pm:70-72` |
| `--build`, map | `seqid2taxid.map` from the TAXID lines; the ACCNUM branch (and `*.accession2taxid`) is not entered because the headers carry `kraken:taxid\|<id>` | `build_kraken2_db.sh:67-96` (ACCNUM `:82-92`) |
| `--build`, capacity | `estimate_capacity` counts the distinct minimizers whose hash has `(hash & 1023) < 4`, estimate = (count + 1) * 1024 / 4; + 8192; capacity = int(estimate / 0.7); `--max-db-size B` becomes `-M int(B / 4)` only if `B < capacity * 4`, then `min_clear_hash = (1 - M / capacity) * 2^64` | `build_kraken2_db.sh:101-117`; `estimate_capacity.cc:94-99, 185-203`; `build_db.cc:77-84` |
| `--build`, tables | `build_db`, deterministic (no `--fast-build`), `-p 1` | `build_kraken2_db.sh:123-138`; `build_db.cc:52` |

**Files the build expects in the taxonomy directory:** exactly `taxonomy/nodes.dmp` and `taxonomy/names.dmp` (`build_db.cc:166-169`,
`taxonomy.cc:19-26`). Nodes: first three `\t|\t`-separated fields = id, parent, rank, every line ending in `\t|`
(`taxonomy.cc:32-66, 34-35`); names: id, name, unique name, class, class `scientific name` (`taxonomy.cc:94-108`); root id 1,
its parent read as 0 (`taxonomy.cc:67-68, 145`). No `merged.dmp`, `delnodes.dmp`, gi map or accession-to-taxid map is read
(`build_kraken2_db.sh:82-92` is skipped as above). `build_kraken2_db.sh:49-59` insists on `DB/taxonomy/` and `DB/library/`.

**Network and tools.** Nothing in this sequence reaches the network: the downloading paths are `--download-taxonomy`,
`--download-library`, `--standard`, `--special` (`kraken2-build:289-309, 319-338`) and are never called. Needed on the host
besides the compiled `estimate_capacity` and `build_db` (libgomp): perl (the wrapper and `report_time_elapsed`), bash, `find`,
`xargs`, `cat`, `grep`, `cut`, `mv`. Not needed: rsync, wget, curl, dustmasker, segmasker, `lookup_accession_numbers`.
The text of the six scripts read beyond Task 2's list is under `data/src_read/2.17.2/` (git-ignored); their sha256 are appended to
`../formats/kraken2_src_2.17.2.sha256`.

## Presets (`PRESETS` in `ref/gen_synth_db.py`) and the predicted tables (**model**, `kmpy ref/gen_synth_db.py --name N --out data/synth/N --plan`)

The build's capacity arithmetic is deterministic (`estimate_capacity` samples 4 of 1024 hash sections of the minimizers, no
randomness), so it is replayed exactly: predicted capacity, `minimum_acceptable_hash` and `hash.k2d` size are checked against
the oracle's table after Part B's build (a mismatch prints a WARNING).

| Name | seed, taxa, genome length, mutation | `--max-db-size` | distinct minimizers | sampled / estimate | predicted capacity | `hash.k2d` bytes | limit | `minimum_acceptable_hash` |
|---|---|---:|---:|---:|---:|---:|---:|---|
| tiny | 101, 14, 700, 0.03 | none | 1,798 | 8 / 2,304 | 14,994 (% 16 = 2) | 60,008 | 65,536 | 0 |
| small | 384, 40, 12,000, 0.01 | none | 41,314 | 165 / 42,496 | 72,411 (% 16 = 11) | 289,676 | 1,048,576 | 0 |
| capped | 303, 14, 700, 0.03 | 18,000 | 1,869 | 10 / 2,816 | 4,500 (% 16 = 4) | 18,032 | 65,536 | 0xb6bda8e72c5cd000 = 13,167,866,596,336,390,144 (0.714 of 2^64) |

sha256 of the generated inputs (`inputs.sha256`):

| | library.fna | nodes.dmp | names.dmp |
|---|---|---|---|
| tiny | `3d13b9e7...5922` | `7bfe09d2...5a3d` | `c74a8168...a3ef` |
| small | `ad74d52b...d8d1` | `8b651002...a756` | `882db590...0066` |
| capped | `830bd9d5...efb` | `35723ce5...fa90` | `1cb012e8...757f` |

(full hashes: `data/synth/<name>/inputs/inputs.sha256`, regenerated by the command above.)

## The `layout` vector set: which database, and the load factor (ruling K-17 (1): chosen on the real tables at Part B)

The `layout` set needs probes that run into **every channel's overlap** (the lines past channel c's own range: `ov0`..`ov2`; channel 3's overlap =
the lines at or beyond `n_lines`) and probes that wrap at the capacity, on a table with `capacity % 16 != 0`. A probe reaches channel c's overlap
only if cell `16 * L_{c+1} - 1` is occupied (a probe reads the occupied run it starts in and the empty cell that ends it); to reach channel 3's
overlap it must also read the wrapped head cells. So the table needs a high LOAD FACTOR (occupied / capacity).

At the oracle's DEFAULT load factor (0.7, `kraken2-build:34`, `build_kraken2_db.sh:104-105`: capacity = int((estimate + 8192) / 0.7)) the +8192 pad
dominates a small table: a table of at most 64 KiB (capacity <= 16,376) holds at most 3,271 estimated minimizers, a load of at most 0.20 (this
`tiny`: 1,798 / 14,994 = 0.12), and the chance that all four boundary cells are occupied is about 0.12^4 = 2e-4. **That bound is a property of the default only.** `kraken2-build --load-factor F` accepts F up to 1.0 (`kraken2-build:111, 169-173, 187`) and the capacity
becomes int((estimate + 8192) / F): with F = 1.0 a table of at most 64 KiB (capacity <= 16,376, so an estimate of at most 8,184 minimizers) has a load of
est / (est + 8192), about 0.5 at est = 8,000. A denser `tiny` therefore needs about 8,000 distinct minimizers (roughly four times this tiny's genome budget)
and `--load-factor 1.0`; the cost is a full table's longer probes. `gen_synth_db.py --load-factor F` passes the option to the `--build` call (default: not
passed) and the predicted capacity uses it.

Two options for Part B, decided on the real tables (`gen_synth_db.py` prints, after each build, the occupied-cell comparison and the layout classes of
the BUILT table; `gen_vectors.py --sets layout` fails at once naming a class the table cannot supply):
1. `small` (default load factor, load 0.57, 289,676 B): `gen_vectors.py` builds the `layout` set against it (the default, `plan_layout(db_name="small")`).
   With seed 384 the replay predicts home cells reaching `ov0` 19 / `ov1` 6 / `ov2` 4 / wrap 1 / `ov3` 1; the seed was chosen by a search of 1,598 seeds
   (202..1,799; 384 is the first of three, with 1586 and 1761, having every class reachable, `capacity % 16 != 0` and >= 3 home cells for each of ov0, ov1, ov2).
2. a denser `tiny`-sized database built with a stated load factor (`--load-factor 1.0` and a larger genome budget, a table of about 100 KiB), then
   `plan_layout(src, db_name=<that name>)`; the load factor goes into the evidence name and the log.
Linear probing makes the SET of occupied cells independent of the insertion order, so the replay's occupied set is the oracle's (a compacted-key
collision on one probe path, 2^-26 per probe, is the only exception).

## Part B (the oracle is installed)

```
cd <lab path> && source sw/env.sh
for n in tiny small capped; do
  $HOME/lab/scripts/agentctl run --group fpga --mem 4G -- \
    "$UV" run --project "$KM_CORE" --frozen python -I ref/gen_synth_db.py --name $n --out data/synth/$n \
    --evidence evidence/gate0/synth_db
done
```
Each takes seconds to a minute (two builds of a table of at most 290 KB). Exit 3 = oracle absent, 1 = not reproducible or over the
size limit. The results are then recorded below.

## Part B phase 1 (2026-11-27T03:03Z): the three databases built by the oracle

Oracle (ruling K-21): source tag 2.17.2, commit 8c190b1b668825935dbf6dee5f969227dc8269bb, built by the owner into `~/opt/kraken2-2.17.2` on labhost (the binary
reports "Kraken version 2.17.1": the VERSION file at that tag reads 2.17.1); `sw/oracle.sh check` -> `ORACLE kraken2 Kraken version 2.17.1
/opt/kraken2-2.17.2/classify sha256=ec8fccc987eb803a66822ebb21cf688521ba340938fb518ba46c2160a4aa66ce`. Nothing was downloaded or built by this task.
Run by `data/synth/run_builds.sh` (git-ignored; under `agentctl run --group fpga --mem 4G --nice 19`, one thread each), evidence in
`2026-11-27_partb/`: `run.log` (stamps, stdout), `<name>.build.log` (every command as run, both builds), `<name>.k2d.sha256`,
`python_vs_oracle_db.txt`. Databases in `data/synth/<name>/db/` (git-ignored).

| db | capacity (predicted = built) | `hash.k2d` B | occupied cells (replay = built) | `hash.k2d` sha256 | `taxo.k2d` sha256 | opts.k2d (first build, raw) |
|---|---:|---:|---|---|---|---|
| tiny | 14,994 | 60,008 | 1,798 = 1,798, sets IDENTICAL | `8ee7f8e6...4e8b` | `6b42fa63...c603` | `e6bb702d...57ad` |
| small | 72,411 | 289,676 | 41,314 = 41,314, IDENTICAL | `4d581489...adcd` | `a01c18ec...bc40` | `88f9870a...090a` |
| capped | 4,500 | 18,032 | 500 = 500, IDENTICAL (`minimum_acceptable_hash` 13167866596336390144 = predicted) | `c0486069...5f35` | `6da81887...de29` | `b5f564c9...a6b9` |

(full hashes in the three `.k2d.sha256` files; the table is a summary.) **Reproducibility (ruling K-19), all three: the second build gives byte-identical
`hash.k2d` and `taxo.k2d`; the parsed `opts.k2d` fields are equal; the raw `opts.k2d` sha256 DIFFERS between the two builds of each database** (tiny
`e6bb702d...` / `f98faaab...`): the padding bytes of the uninitialised struct, exactly the case the ruling anticipated. Every capacity, size, key / value bit
width and `minimum_acceptable_hash` equals the Part A replay's prediction; Size limits met (tiny 60,008 <= 65,536; small 289,676 <= 1 MiB); capped is capped (minimum_acceptable_hash != 0).

**The Python-written databases of the tests against these** (`ref/compare_pydb.py`, `python_vs_oracle_db.txt`): equal opts fields, capacity, key / value bits,
taxonomy (every node's parent and external id), occupied cell SET, header `size`, and the TAXON returned by the lookup of every genome minimizer plus 5,000 random
values (6,798 / 46,314 / 6,869 lookups: 0 differences). They are NOT byte-identical: which key sits in which cell inside a collision chain depends on the insertion
order, so 12 cells of tiny and 654 of small hold a different (key, value) and the same number of lookups report a different `cells_probed`; capped is
byte-identical. The tests therefore use a table with the oracle's occupancy and taxa and the oracle's probe lengths except in collision chains; every committed
vector comes from the oracle's own table.

## The `layout` set's database, chosen on the real tables (ruling K-17)

Measured on the built tables with `gen_synth_db.layout_classes` (home cells whose longest probe reaches each region; the build logged them):
tiny (load 1,798 / 14,994 = 0.12, capacity % 16 = 2): wrap 0, ov0 0, ov1 0, ov2 0, ov3 0 -> cannot give a single probe into any overlap.
small (load 41,314 / 72,411 = 0.57, capacity % 16 = 11, `ov_lines` from `max_run`): wrap 1, ov3 1, ov0 19, ov1 6, ov2 4 -> every class reachable.
capped (load 500 / 4,500 = 0.11): ov0 1, ov1 1, others 0. **Choice: `small`** (the default, option 1; no `--load-factor` build needed). The dry generation found every
quota (wrap 3, ov3 2, ov0 3, ov1 3, ov2 3, line_cross 4, first_line 4, long_probe 2: 24 cases) in the random-read search against the real table.
