<!-- SPDX-License-Identifier: Apache-2.0 -->
# `sw/reproduce.sh all` from a clean clone (2026-12-25, labhost): every stage PASS

A fresh `git clone` of commit **7a5b5f4c**, run by `go.sh` under `agentctl` with `JOBS=16`; 17:04:55 to 17:47 UTC. No card, no Vivado. After the run `git status` in the clone was empty.

| Stage | Result | Time | Label | What it compared |
|---|---|---:|---|---|
| `figures` | PASS, 2 checks | 4 s | derived | both figure reports, recomputed from the committed CSVs, equal the committed ones |
| `tools` | PASS, 6 checks | 403 s | tests | `km_host` built (sha256 `075eba97…`, the binary of session P6); 16 / 16 test files of `sw/tests`; four script self-tests, `test_cpu_baseline.sh` among them |
| `sim` | PASS, 12 checks | 711 s | **sim** | 29 lint targets clean; `SETS 20/20`, `DIRECTED 18/18`, 702 cases on 16 lanes, `SHELL 12/12`; 38 + 12 PASS lines, cycle counts included, equal those of `evidence/gate2/t17/2026-12-24_fixwave/regress/` |
| `fetch` | PASS, 2 checks | 456 s | – | every pin of the indexes and read sets |
| `model` | PASS, 18 checks | 991 s | **model** | three test databases, the model's tests (398 passed), model equal to Kraken 2 on 1,000,000 pairs (`4c0c2932…`), `VECTORS OK (702 cases)` |

Logs: `console.log`, `summary.txt`, `stage_<name>.log`, one log per command, `tools/`, `sim/`.

**What this run does not show**

- **The download.** The data came from the main checkout through `KM_LINK_DATA`; all pins were checked, nothing was fetched. `uv` used its cache (`UV_OFFLINE=1`), and Kraken 2 was already installed.
- **Another machine.** It ran on the lab's own host. No outsider has run it.
- **Skipped tests.** Two tests of `test_km_session.py` need build directories, which are not committed. Six `main_index` tests of `test_km_host.py` need files that `all` does not make; the stage
  `expect` below makes them and runs the tests.
- **The card stage.** It was run on stubs only (`sw/test_reproduce.sh`, 17 / 17).

**The first attempt (commit ff3abb95) failed and was stopped by hand;** `first_run_faults/`. Two faults, both fixed in 7a5b5f4c: `test_pack_1M_cuts` failed in a clone without the read
cuts (now a named skip; the stage `model` runs it after the fetch), and the stage `tools` waited for its own log writer and never ended.

## `expect` and `long`

The same clone, pulled to commit **654307e6** (the changes since 7a5b5f4c are `sw/reproduce.sh` and documents), run by `expect_long/exp.sh`; logs in `expect_long/`.

| Stage | Result | Time | Label | What it compared |
|---|---|---:|---|---|
| `expect` | PASS, 26 checks | 483 s | **model** | the expected values of the six read cuts equal the committed `evidence/gate2/t8/*.counts.json`; Kraken 2's output of the four 1 M cuts, equal to the model's; `km_host`'s output lines equal to it, 6 / 6 tests |
| `long` | PASS, 4 checks | 914 s | **sim** | `XRAND 40/40`; the real host tools on the simulated card: `LIVE 10/10 PASS, 10/10 FAULTS CAUGHT` |

The six cuts were made in the attempt before (`expect_long/made_values/`) and only compared in this one. **Two earlier attempts of `long` failed** in the clone, because `sw/live.sh` reads files no stage
made then: the expected values, then Kraken 2's output (`first_run_faults/long_1_live.log`, `long_2_live.log`). That is why the stage `expect` exists.
