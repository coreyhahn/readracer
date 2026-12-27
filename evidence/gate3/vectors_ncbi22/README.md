# The vector set `real` on an index of public genomes, 2026-12-26

Until 2026-12-26 `tb/vectors/real/db/` held 6,241 lines of the Standard-16 index, whose publisher states no licence. The set now uses `ncbi22`: 22 RefSeq genomes and NCBI's
taxonomy dump of 2026-11-01, built by Kraken 2's own `kraken2-build` (`ref/gen_ncbi_db.py`, `ref/ncbi22.tsv`). The 300 read pairs are the same.

| | old, Standard-16 | new, `ncbi22` |
|---|---:|---:|
| cells, key bits, value bits | 4,000,000,000, 16, 16 | the same |
| minimum acceptable hash | `0xdd1fdfadc814e800` | `0xdd10e8c1ab6cb000` |
| lookups (**model**) | 2,259 | 2,263 |
| longest probe, cells | 158 | 2 |
| most distinct taxa in a pair | 9 | 4 |
| classified / escalated | 245 / 2 | 232 / 0 |

- **Lost:** long probes on a 16 GB table, and a paired fragment that escalates (CALL flags 10). Long probes (34 cells) are in `synth` and `layout`, longer ones in the directed
  cases; 12 distinct taxa and a single-end escalation are in `edge`.
- `index.txt`, `build.log`: the index. A second build, run beside it, gave the same `hash.k2d` and `taxo.k2d`; `opts.k2d` differs only in bytes 61 and 62, the padding after its last field (ruling K-19).
- `check.log`: `gen_vectors.py --check` with Kraken 2: VECTORS OK (702 cases).
- `regress/`: the logs that `sw/reproduce.sh sim` compares with since (**sim**, the RTL unchanged). `t10_pass.diff`, `shell_pass.diff`: against the logs of 2026-12-24 (`>`). Only runs that
  replay `real` differ (the four `real` runs of t10; `set_real`, `full` and `long` of the shell).
- **Silicon:** the vector session of the measured bitstream passed the old set. The new one has not been on the card.
