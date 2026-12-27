<!-- SPDX-License-Identifier: Apache-2.0 -->
# Gate 0 evidence: pinned downloads (Task 1)

Fetched 2026-11-26 on labhost by `sw/fetch_data.sh all` under `agentctl run --group fpga` into
`cores/kmer/data/` (git-ignored, NFS). `fetch.log` is the log of every run (UTC timestamps, sizes, the
publisher's checksums, `df` before and after, the idempotent second run, the wrong-pin check);
`downloads.sha256` lists every pinned file (paths relative to `data/`). The sha256 pins are in
`sw/fetch_data.sh` (`PIN_*`). Nothing here was executed.

| File (under `data/`) | Bytes | sha256 | Publisher's check |
|---|---:|---|---|
| `index_main/k2_standard_16_GB_20261022.tar.gz` | 11,989,783,342 | `c8b47852...aa7b1657` | size = bucket Content-Length |
| `index_main/db/hash.k2d` | 16,000,000,032 | `5ad463b2...17742a79` | md5 `0fa147839ea88aa0d77b352a3e63b70d`: OK (standard_16_GB.md5) |
| `index_main/db/opts.k2d` | 64 | `983a6a5e...ff2c5d59` | md5 OK |
| `index_main/db/taxo.k2d` | 5,058,026 | `cf96589f...4f226d64` | md5 OK |
| `index_small/k2_viral_20261022.tar.gz` | 589,941,425 | `1532b484...6778cfa4` | size = bucket Content-Length |
| `index_small/db/hash.k2d` | 664,451,688 | `cd5d0098...dd5b9c4c` | md5 OK (viral.md5) |
| `index_small/db/opts.k2d` | 64 | `2d7784ef...3f65e233` | md5 OK |
| `index_small/db/taxo.k2d` | 2,587,055 | `661300e7...7a870d3e` | md5 OK |
| `reads/hmp_mock/SRR2822457_1.fastq.gz` | 1,319,177,425 | `655db6d7...dfe8ec7c` | md5 `52699a2299a732240aa9c06158bc4177` (ENA): OK |
| `reads/hmp_mock/SRR2822457_2.fastq.gz` | 1,389,618,323 | `0b0d3721...53720901` | md5 `c9bf804dae4f067dccdfa628bed00197` (ENA): OK |
| `reads/hmp_mock/hmp_mock_1000000_1.fastq` | 268,374,742 | `53be1b78...4b23dce9` | cut: first 1,000,000 records |
| `reads/hmp_mock/hmp_mock_1000000_2.fastq` | 268,374,742 | `089c5ea3...0aeea2ed` | cut |
| `reads/hmp_mock/hmp_mock_8000000_1.fastq` | 2,154,863,416 | `89bb200a...b2efb11c` | cut: first 8,000,000 records (fix wave 1, below) |
| `reads/hmp_mock/hmp_mock_8000000_2.fastq` | 2,154,863,416 | `fceb8887...d8fae1` | cut |
| `reads/zymo_mock/ERR10162502_1.fastq.gz` | 603,779,379 | `2d1e0ef1...7ff88942` | md5 `2866275cf0650df62f3cde5d6a0998e5` (ENA): OK |
| `reads/zymo_mock/ERR10162502_2.fastq.gz` | 617,033,598 | `4d34022f...59fdfdb9` | md5 `ddc144c7aeff2c12204dab5b727f2712` (ENA): OK |
| `reads/zymo_mock/zymo_mock_1000000_1.fastq` | 323,518,866 | `bb087cb4...995e0de8` | cut |
| `reads/zymo_mock/zymo_mock_1000000_2.fastq` | 323,597,660 | `1a023b55...3d0aa6c8` | cut |

(Hashes are abbreviated here; the full values are in `downloads.sha256`.) The publisher's md5 for the two
archives does not exist; the md5 lists name the extracted files, and the three `.k2d` files of each index were
checked against them (`md5sum -c`). `hash.k2d` of the main index is 16,000,000,032 bytes, as pinned.

Read sets (ENA file report, queried 2026-11-26): `hmp_mock` = SRR2822457, PAIRED, 15,396,579 pairs, "Metagenome
from HMP mock community"; `zymo_mock` = ERR10162502, study PRJEB55832, sample title `ZymoMock`, PAIRED, 7,592,469
pairs (ENA's read count 15,184,938 counts each mate; 1,953,155,556 bases over both mate files; counted 2026-11-26,
"Fix wave 1" below): a mock community, so both sets are kept. Mate files of each cut have matching first
read names (`.../1` and `.../2`).

Wrong-pin check (Review Focus 9): a scratch copy of the script with `PIN_INDEX_SMALL` altered, run on the real
data, printed `ERROR: PIN_INDEX_SMALL: ... differs from pin 0000b484...` and exited 1 (in `fetch.log`).

Transfer note: ENA throttles one connection to about 60-200 KB/s, so the script fetches each file as 12 parallel
byte ranges (resumable); the reads took about 80 minutes, the S3 archives about 5 minutes each.

## Fix wave 1 (2026-11-26): the pinned 8 M-pair cut (A6) and what zymo_mock holds (A8)

**The 8,000,000-pair cut of `hmp_mock` (ruling K-16).** `sw/fetch_data.sh` now also writes
`data/reads/hmp_mock/hmp_mock_8000000_{1,2}.fastq`, the first 8,000,000 records of each mate, uncompressed, by the same function as the
1,000,000-pair cut (`gzip -dc | head -n 32000000` into `<file>.part`, line count checked = 32,000,000, then rename; sha256 pinned as
`PIN_HMP_CUT8M_1/2`). Nothing was downloaded: the cut reads the two `.fastq.gz` already on disk (both `size ok` / `publisher md5 ok`
again in the log). Run 2026-11-26T19:28Z-19:31Z on labhost under `agentctl run --group fpga --nice 19`; 2,154,863,416 B per file
(= 2 x 2,154,863,416 = 4,309,726,832 B written to the git-ignored `data/reads/hmp_mock/`).

```
89bb200a918ab0fd3b1743f0e9b4a4fdf0bcf601250ff003b2f4bfa7a2efb11c  reads/hmp_mock/hmp_mock_8000000_1.fastq
fceb88873814b9bb5251b7c57705f8c515c5a2505347bb66b119e8d95bd8fae1  reads/hmp_mock/hmp_mock_8000000_2.fastq
```

Both lines are in `downloads.sha256`. The first 4,000,000 lines of each file equal the 1,000,000-pair cut byte for byte (`cmp -n`,
so the 1 M cut is a prefix of the 8 M cut). A second `fetch_data.sh all` (19:33Z-19:37Z) was idempotent: no curl, no download, no
cut, every pin matched (`fetch.log`, appended). A scratch copy with `PIN_HMP_CUT8M_1` altered exited 1 naming the pin (`fetch.log`).

**What the zymo_mock files hold (A8).** Counted by `zcat | awk` over the `.fastq.gz` on disk (`read_counts.txt`):

| File | Records (reads) | Bases | Mean read length |
|---|---:|---:|---:|
| `ERR10162502_1.fastq.gz` | 7,592,469 | 976,546,145 | 128.62 |
| `ERR10162502_2.fastq.gz` | 7,592,469 | 976,609,411 | 128.63 |
| `SRR2822457_1.fastq.gz` (hmp_mock) | 15,396,579 | 1,555,054,479 | 101.00 |
| `SRR2822457_2.fastq.gz` (hmp_mock) | 15,396,579 | 1,555,054,479 | 101.00 |

So `zymo_mock` is **7,592,469 pairs**, not 15,184,938: ENA's "15,184,938 reads" is 2 x 7,592,469, mates counted separately, and its
1,953,155,556 bases are 976,546,145 + 976,609,411, **both mate files together** (about 128.6 per read; 257.2 per pair for the whole set against
256.5 per pair in the first 1 M pairs). For `hmp_mock` the counts are per pair (15,396,579 pairs) and ENA's 3,110,108,958 bases = 2 x 1,555,054,479 are
both mates (101.0 per read). Any whole-set `zymo_mock` figure uses 7,592,469 pairs. The 1,000,000-pair cuts and every figure computed
from them are unaffected. The wording is corrected in this README, in `NOTICE` and in `sw/fetch_data.sh`.

**Correction (fix wave 1, 2026-11-26, item B5).** The first paragraph and the header of `fetch.log` describe the fetches as runs of
`sw/fetch_data.sh all`. In fact runs 4-6 ran with every pin still empty (the log prints `UNPINNED` for each), runs 5 and 6 were helper
copies of the script restricted to one read set / one mate and run from a scratch directory, and the first run with all pins filled is
run 7 (the idempotence check). See the correction note at the end of `fetch.log`. The publisher's md5 lists of the two indexes are now
in `downloads.sha256` too (`index_main/standard_16_GB.md5`, `index_small/viral.md5`), and the lists contain a line for each
index archive as well (not checked by the script; see the report of fix wave 1).

## Final fix wave (2026-11-27): W6, W10, W11

- **The archives' own md5 (W6).** The sentence above that "the publisher's md5 for the two archives does not exist" is
  wrong: each publisher list holds a line for its archive as well (`standard_16_GB.md5`: `98dfe7527064392b05b17999c9c084bc
  k2_standard_16_GB_20261022.tar.gz`; `viral.md5`: `2c8c97686c45474d1d82cf940b4d9893  k2_viral_20261022.tar.gz`).
  `sw/fetch_data.sh` now checks that line (`check_archive_md5`, before the archive is listed or extracted, on every run)
  and refuses a list with no line or two lines for the archive (`sw/test_fetch_data.sh`). The run of the reproduction
  (`../reproduce/2026-11-27/`) shows both archives `OK`.
- **Why ENA's read_count means pairs for one run and mates for the other (W10).** Observed, not explained by ENA:
  for SRR2822457 (hmp_mock, a run brokered from NCBI SRA) ENA's `read_count` 15,396,579 equals the records of **each**
  mate file, i.e. pairs; for ERR10162502 (zymo_mock, an ENA run) its 15,184,938 is 2 × 7,592,469, the records of
  **both** mate files together (`read_counts.txt`). The likely reason is that the two runs were loaded differently (as
  paired spots, counted one per pair, against two separate files, counted per record); that is an inference, since no
  ENA statement of its convention was fetched. Every figure here uses the record counts of `read_counts.txt`.
- **The "helper copies" of runs 5 and 6 (W11).** That runs 5 and 6 were copies of the script restricted to one read set
  or one mate, run from a scratch directory, is the account given in the Task 1 brief and report; `fetch.log` shows
  only what they printed (their targets and `UNPINNED` lines), not the scripts themselves, so it cannot prove it.
- **W1:** `check_tar_members` now checks the exit status of both listings (`tar -t`, `tar -tv`) and refuses an empty
  listing; before, a failing listing inside the `|| exit 1` call left an empty member list that passed (tested).
- **Link mode:** `sw/fetch_data.sh link SRC_DATA_DIR` symlinks every pinned input from another checkout on the same host
  instead of downloading it; `fetch_data.sh all` then checks every pin, size and md5 and downloads nothing (README
  "Reproduce", step 1; used by the reproduction).
