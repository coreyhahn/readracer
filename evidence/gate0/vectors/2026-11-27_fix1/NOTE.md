<!-- SPDX-License-Identifier: Apache-2.0 -->
# Note (2026-11-27, final fix wave, parked V4): which `.time` file is which

The controller's ledger (2026-11-27T04:38:57Z) said `suite_standard.time` and `suite_main_index.time` "look swapped".
They are **not** swapped; the files of this directory are left as they were. Evidence, from the files themselves
(as committed in d068219e, unchanged since):

| file | `Command being timed` | wall clock | peak RSS | matches |
|---|---|---|---|---|
| `suite_standard.time` | `... python -I -m pytest ref/tests -q -W error -p no:cacheprovider` (no `-m`) | 2:44.56 | 971,528 kB | `suite_standard.log`: `316 passed, 10 deselected in 163.85s`; `run.log`: standard suite 04:21:21Z → exit 04:24:05Z (2 min 44 s) |
| `suite_main_index.time` | `... -m pytest ref/tests -q -W error -m main_index -p no:cacheprovider` | 2:01.72 | 15,911,048 kB | `suite_main_index.log`: `10 passed, 316 deselected in 120.66s`; `run.log`: rerun 04:26:22Z → exit 04:28:24Z (2 min 2 s), `rerun_main_index.sh` writes this file |

Each file's own command line names its suite, each wall clock agrees with its log and with `run.log`'s stamps, and the
modification times (04:24:05Z and 04:28:24Z, `ls --full-time`) are those of the two `run.log` exits. The 15.9 GB peak
belongs to `-m main_index` (it maps the 16 GB index), the 0.97 GB peak to the standard suite. The vectors README
(`../README.md`, "Suites") quotes them the right way round.
