<!-- SPDX-License-Identifier: Apache-2.0 -->
# Gate 0 evidence: the Kraken 2 oracle

Status at 2026-11-26T16:23:52Z, host labhost: **ORACLE ABSENT**.

`sw/oracle.sh check` printed, with exit status 3:

```
ORACLE ABSENT: ask the owner for 'sudo apt install kraken2' on labhost
```

Lookup done: `$KM_KRAKEN2_DIR` (unset), `~/opt/kraken2-*/` (`~/opt` does not exist), `PATH`
(`command -v kraken2` finds nothing). Nothing was installed, downloaded, built or run by this task: the owner
installs the oracle (requested: release `2.17.2` in `~/opt/kraken2-2.17.2`, or Ubuntu 24.04's package
`kraken2` 2.1.3-1). Tasks 2-3 read the source as a document; every task that needs the oracle's output waits
for `oracle.sh check` to exit 0.

Files: `oracle_version.txt` records the line above; `oracle_files.sha256` is empty (nothing to hash) and is
rewritten from `sw/oracle.sh check --files` once the oracle exists.

Re-run at 2026-11-26T17:27:19Z (end of Task 1): the same line, exit 3.

## 2026-11-27 (final fix wave, S3): the oracle is installed; current identity in the dated files

**Superseded above:** the "ORACLE ABSENT" status, `oracle_version.txt` and the empty `oracle_files.sha256` are the
record of 2026-11-26 and are kept as they were. The owner installed Kraken 2 on 2026-11-27 (ledger, 02:58Z); the
identity used by every evidence file since then (ruling K-21) is recorded in:

- `oracle_version_2026-11-27.txt`: the `sw/oracle.sh check` line (`ORACLE kraken2 Kraken version 2.17.1
  /opt/kraken2-2.17.2/classify sha256=ec8fccc9…aa66ce`, exit 0); the source: tag **2.17.2**, commit
  `8c190b1b668825935dbf6dee5f969227dc8269bb` of the owner's `--depth 1` clone `~/src/kraken2-2.17.2`, no tracked file
  changed; the VERSION file at that commit reads 2.17.1, so **the binary reports 2.17.1**; the pinned classify sha256;
  the sha256 of the tag's LICENSE.
- `oracle_files_2026-11-27.sha256`: the sha256 of every installed file in `~/opt/kraken2-2.17.2` (32 files),
  as `sw/oracle.sh check --files` lists them.

Since the final fix wave `sw/oracle.sh` enforces this identity: it prefers `~/opt/kraken2-2.17.2`, refuses another
`~/opt/kraken2-*` when the pinned one is absent (exit 6, `ORACLE NOT PINNED`), and refuses a classify whose sha256 is
not `ec8fccc987eb803a66822ebb21cf688521ba340938fb518ba46c2160a4aa66ce` (exit 6, `ORACLE MISMATCH`) unless
`--accept-oracle-sha256 <that hash>` names it (tests: `sw/test_oracle.sh`). The owner's install commands are in
`cores/kmer/README.md`, "Reproduce (Gate 0)", step 1b.
