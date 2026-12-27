<!-- SPDX-License-Identifier: Apache-2.0 -->
# Gate 0 evidence: Kraken 2 CPU baseline on labhost

**Status (2026-11-27): measured, PROVISIONAL.** The oracle is installed (`oracle.txt` of each run below). Tonight labhost
carried a load average of about 32-43 from other projects' jobs on 48 threads, so **every row of tonight is
provisional** (tag **lab**, with its load) and **no row is the comparator figure**; the quiet-host run is the owner's
(command at the end). Before 2026-11-27 this directory said "measurement not run: oracle absent"; that is superseded.
The directory's own `runs.csv` stays the header-only placeholder; runs live in dated subdirectories:

| subdirectory | what | rows |
|---|---|---|
| `shakedown_20261127T0341Z/` | end-to-end proof of the real path on the first 200,000 pairs of the pinned cut | 1 and 8 threads, 1 rep |
| `provisional_20261127T0344Z/` | the full pinned 8,000,000-pair cut, paired, main index | 1, 8, 16 threads, 3 reps each |
| `followup_tiny_20261127T0447Z/` | first test of the quiet poll and heartbeat (20,000 pairs, 1 and 8 threads): exposed a script defect, kept as evidence, **void, not a result** | 2 rows, the t=8 row falsely `frozen` |
| `followup2_tiny_20261127T0449Z/` | the same test after the fix (heartbeat on tmpfs); `--settle 5 --settle-cap 30` because labhost's load was about 32-36 | 2 rows, `quiet = no`, gaps 0.12 / 0.11 s |
| `followup2_frozen_test_20261127T0449Z/` | the forced frozen path (test-only sampler stop of 2 s at t=8): the t=8 row is `frozen = yes`, gap 2.10 s, exit 5 | 2 rows, **void by design** |

What exists: `sw/cpu_baseline.sh` (complete) and `dry_run.txt` (2026-11-26, the earlier script version; the current script's dry run is in `evidence/gate0/cpu_baseline/dry_run_20261127T0453Z/`), the output of
`sw/cpu_baseline.sh --dry-run --db data/index_main/db --reads data/reads/hmp_mock/hmp_mock_8000000_1.fastq --paired data/reads/hmp_mock/hmp_mock_8000000_2.fastq --reps 3 --evd evidence/gate0/cpu_baseline/RUN`
(exit 0; run on labhost after fix wave 1, 2026-11-26; the command prints what it would do and creates nothing; the oracle
was not run, nothing was copied to `/dev/shm`). `RUN` stands for the dated subdirectory of the real run (below).

## Read set and why

The first **8,000,000 pairs of the HMP mock (SRR2822457)**, as the **pinned cut** `data/reads/hmp_mock/hmp_mock_8000000_{1,2}.fastq`
made by `sw/fetch_data.sh` (fix wave 1, ruling K-16; sha256 pins `PIN_HMP_CUT8M_1/2` in the script and in
`../data/downloads.sha256`), so that this baseline, the model-versus-oracle proof and later silicon runs read byte-identical
files. The script copies the uncompressed cut into `/dev/shm` (a `.gz` input is still accepted with `--first-n`, decompressed
straight into `/dev/shm`, nothing written to NFS). **The sha256 of each cut in `read_cuts.sha256` of a run must equal the pin
in `../data/downloads.sha256`** (same hash, file names differ only by directory); a run whose cut differs is not comparable. Why not the 1,000,000-pair cuts: at the Kraken 2 paper's rate (93 M mates/min = 46.5 M
fragments/min at 16 threads, a different machine, **derived** from the published figure) 1 M pairs classify in about
1.3 s, so a 32-thread figure would be start-up noise; 8 M pairs take about 10 s at 16 threads on that machine (at the
paper's rate, derived; 1 thread, assuming linear scaling and nothing more, about 2.7 min per rep). 8 M pairs is the
largest cut that fits the 20 GiB cap beside the index: database 16,005,058,122 B + reads 4,309,726,832 B
(the size of the two cut files, 2,154,863,416 B each, measured with `stat`) = 20,314,784,954 B = 18.92 GiB (see `dry_run.txt`); 12 M pairs
is refused (exit 4). The budget is checked from the estimate before anything is decompressed or copied; the cut itself is bounded by
`head -c` on the byte budget that is left (so nothing written can pass the cap or the free space, even if the estimate was
low) and a truncated cut fails the line-count check (exit 1); the real sizes are checked again after the cut.

## What the script does

1. Refuses a `--evd` whose `runs.csv` already has data rows or that already has `run_t*_r*.log` files, `host.txt`,
   `oracle.txt` or `read_cuts.sha256` (evidence is never overwritten; exit 2, the file named; a header-only `runs.csv` may be
   replaced), and refuses to start while another `/dev/shm/km_cpu_baseline.*` exists (a killed run, whose
   trap did not fire, leaves ~16 GB; the operator removes it by hand; the script names it).
2. Finds the oracle only via `sw/oracle.sh check`; absent or unusable and not `--dry-run` -> its message and exit code
   are passed through (3 absent, 4 no classify binary).
3. Copies the three `.k2d` files and cuts the reads into `mktemp -d /dev/shm/km_cpu_baseline.XXXXXX`, removed by an
   `EXIT` trap on every exit path and again at the end.
4. Writes `oracle.txt` (the check line), `host.txt` (hostname, kernel `uname -r`, CPU model, nproc, UTC time, the index's `k2d.sha256` as
   recorded by the download task, not re-hashed, and the cut hashes) and `read_cuts.sha256` into `--evd`.
5. Per thread count and rep: sleeps `--settle` seconds (default 60); then polls the 1-minute load every 5 s until it
   is ≤ `--quiet-load` (default 4.0), at most `--settle-cap` (default 600) seconds of polling, and records the load and
   `waited_s`; saves `agentctl status` (the **before** sample); starts the 100 ms **heartbeat** sampler in its own
   scope; runs `sw/oracle.sh run -- --db ... --threads N --paired --output /dev/null R1 R2`; stops the sampler, samples
   the load again and saves `agentctl status` again (the **after** sample); sets `quiet` (load ≤ the limit and no other
   scope in either sample, fail closed), `max_heartbeat_gap_s` and `frozen`; parses the oracle's line `N sequences (X
   Mbp) processed in Ss (K Kseq/m, M Mbp/m)`; raw output in `run_t<N>_r<rep>.log`. A frozen repetition writes its row
   and stops the run (exit 5). (Item rewritten 2026-11-27, final review m4: it named only the settle sleep and the
   load samples; the column notes below give each step in full.)

`runs.csv` columns: `threads,rep,sequences,mbp,oracle_s,wall_s,kseq_per_min,mbp_per_min,loadavg_before,loadavg_after,db_in_page_cache,waited_s,quiet,max_heartbeat_gap_s,frozen,nice`.
The first eleven keep their meaning; `waited_s,quiet,max_heartbeat_gap_s,frozen` were appended on 2026-11-27 (K-26/K-27) and `nice` after them (K-29); the committed `provisional_20261127T0344Z/runs.csv` (eleven columns) and the follow-up runs (fifteen) stay readable.
- `mbp` is the Mbp value as the oracle prints it. The brief's column was `bases`; the oracle prints Mbp, not bases, so
  the column is named `mbp` (deviation accepted by the controller).
- `oracle_s` is the oracle's own "processed in S s": from after the index load to after the last output line, so it **includes FASTQ parsing and output
  formatting** (output to `/dev/null`) and excludes the database load; the same kind of time as MetaCache-GPU's Table 4. `wall_s` is the wall clock measured around the whole process (database load
  included). Both are recorded; the brief's `wall_s` is the second.
- `loadavg_before` is the 1-minute load average **at the start of the repetition**, sampled after the settle sleep and the quiet poll; `loadavg_after` is sampled after the run and
  includes the run's own load. The 1-minute average lags: it shows other work on the host in the minute before a run, not the load during it.
- `db_in_page_cache`: `fincore` residency of the `/dev/shm` copy. A tmpfs file is memory-resident by construction, so
  this is "yes" by construction here, and Kraken 2 also reads the table into its own heap; the column is kept because
  the brief names it, and it does not tell whether the oracle's heap copy is warm.
- `waited_s`: the `--settle` sleep (default 60 s) plus the quiet-poll time (polling every 5 s), i.e. seconds from the start of the repetition's settle sleep to its start. Column names `nice` and `waited_s` match MEASUREMENT.md's definition (checked 2026-11-27, no rename needed).
- `quiet`: `yes` only if `loadavg_before` <= `--quiet-load` (default 4.0) **and** `agentctl status <host>` listed **no scope other than this run's own unit** (round 2, M4). The run's own unit is the `*.scope` component under an `agents*` slice in
  `/proc/self/cgroup` (`host.txt` records it as "agentctl own unit"); **every other** `*.scope` listed in the agent slices counts, whatever its name or command (a named scope, a second `cpu_baseline.sh` run, a newer systemd's names).
  If the status text cannot be parsed (first line not `<host>: running`, a PAUSED state, no slice line, an unexpected line) or `agentctl` is missing or fails, `quiet = no` (fail closed). `agentctl status` is sampled **before and after** each repetition (the after sample bounds a competitor that starts mid-repetition) and both are saved, `agentctl_status_before_t<N>_r<R>.txt` and
  `agentctl_status_after_t<N>_r<R>.txt`; `quiet = yes` needs both to show no other scope (the earlier runs of 2026-11-27 have a single `agentctl_status_t<N>_r<R>.txt`, a before sample). The poll reads `/proc/loadavg` field 1 every 5 s until it is <= 4.0, at most `--settle-cap` (default 600) seconds; at the cap the repetition runs anyway.
  **A `quiet = no` row is provisional**; the script prints the count at the end. (The six `agentctl_status_*` files of 2026-11-27 were taken before this rule; scanned with it they give OTHERS = 4-5 each: none quiet.)
- `nice` (appended 2026-11-27, ruling K-29): the nice value of the script's process, which the oracle runs inherit (`ps -o ni`); also in `host.txt`. Every run is at nice 19 (`agentctl run --nice 19`); a quiet-host row at nice 19 is publishable.
- `max_heartbeat_gap_s`, `frozen`: while each oracle run executes, a sampler started in the script's own scope (so a frozen scope stops it) writes the monotonic clock (`/proc/uptime`, CLOCK_BOOTTIME) every
  100 ms, plus one stamp before the run and one after; `hb_t<N>_r<R>.txt` is that file (written on tmpfs and copied into the evidence directory after the run: a first version appended
  to the NFS evidence file and the NFS latency alone produced a false 1.02 s gap, see below). The largest gap between consecutive stamps is `max_heartbeat_gap_s`; **> 1 s sets `frozen = yes`**.
  The sampler is stopped by PID on every exit path (success, failure, signal; trap), never with `pkill`.
- **A frozen repetition is invalid and the whole run is void** (ruling K-26: one invalid repetition voids the session, never a selection). Round 2 (D6): the script **stops at the first frozen repetition**: it writes that row, prints
  `VOID: repetition t=... had a heartbeat gap of ...`, removes the `/dev/shm` copies (trap) and exits 5, so the owner's window is not spent finishing a void run; the owner re-runs the whole command into a **new** `--evd`; a void
  directory is kept, not edited, and never quoted.
- Test-only: the environment variable `KM_CPU_BASELINE_TEST_ONLY_FREEZE_SAMPLER="<threads>,<rep>,<seconds>"` stops the sampler for that long during that repetition (and then waits it out), to prove the frozen path without
  freezing any agentctl scope. It prints a warning and writes `test_only_freeze.txt` into the evidence directory; it exists only for the test below and is never set for a real run.

## Running it (owner's go; labhost)

The command to use is **"The owner's quiet-window run" at the end of this file** (it includes `--threads "1 8 16 32 48" --quiet-host-ok`). The shorter form below is what ran on 2026-11-27 (1, 8, 16 threads, not quiet):

```
ssh labhost 'cd /path/to/readracer && \
  $HOME/lab/scripts/agentctl run --group fpga --mem 44G --nice 19 -- \
  sw/cpu_baseline.sh --db data/index_main/db \
    --reads data/reads/hmp_mock/hmp_mock_8000000_1.fastq --paired data/reads/hmp_mock/hmp_mock_8000000_2.fastq \
    --threads "1 8 16" --evd evidence/gate0/cpu_baseline/provisional_$(date -u +%Y%m%dT%H%MZ)'
```

Every run writes into a **new dated subdirectory** of `evidence/gate0/cpu_baseline/` (the ones that exist are listed under "Status" above and in "Step 3"), never into this directory,
whose `runs.csv` is the header-only placeholder. Afterwards compare
`read_cuts.sha256` with the two `hmp_mock_8000000_*` lines of `../data/downloads.sha256`.

`--mem 44G` (tonight's value; 40G in the earlier text was too tight) covers the 16.0 GB shm copy of the table, 4.3 GB of reads (20.3 GB of tmpfs in all) and the oracle's own 16 GB in-memory load (about 37 GB).
Default threads are `1 8 16 32`: labhost's standing background reservation is 32 threads, so the **48-thread row needs
the owner's quiet-host go-ahead** and `--threads "1 8 16 32 48" --quiet-host-ok` (refused without it). A 48-thread
run is minutes, not a background job. Rows taken while other agents load the host are **provisional**; the quiet-host
run is a request to the owner. An agent never runs `agentctl resume`. The settle sleeps add about 60 s per run
(12 runs by default: 12 minutes of waiting).

## Tested on 2026-11-26 (no oracle)

All with the commands and output in the project's internal notes (Fix round 1):
- `--dry-run` prints every command including the cut, the line-count check, the evidence files, the settle sleeps,
  the oracle run, and the cleanup; exit 0; creates nothing.
- Oracle absent: ORACLE ABSENT line, exit 3, nothing created. Oracle without classify binary: its message, exit 4.
- Usage errors exit 2 (no arguments, a `.gz` input without `--first-n`, `--first-n 0`, `--reps 0`, 48 threads without
  `--quiet-host-ok`, unknown flag, a stale `/dev/shm/km_cpu_baseline.*`, an `--evd` with data rows); over-cap exit 4.
- Real-mode plumbing (cut from `.gz`, line check, copy, trap cleanup, parse, csv, `oracle.txt`, `host.txt`,
  `read_cuts.sha256`, page-cache field, a too-short input) against a **stub `kraken2`** printing a fixed line, with a
  3 KB fake database and 50-record gzip inputs in the session scratch directory; the stub's output is not data, nothing
  from it was kept, `/dev/shm` was left clean. (Superseded: on 2026-11-27 the parser read real oracle lines and one log was checked against its csv row by hand, see Step 3.)

Fix wave 1 additions, tested against the same kind of stub (scratch under `data/wave1/`, git-ignored): `--dry-run` and a real run print the
same `+ ...` lines (only the byte budget in `head -c` differs); the four leftover-file refusals (exit 2); an uncompressed input copied
byte for byte (sha256 equal to the input's); a cut that would pass a 1 GiB cap truncated by `head -c` and failing the line count
(exit 1, `/dev/shm` left clean).

## Step 3, 2026-11-27: what was run

Host: **labhost**, Intel Xeon E5-2650 v4 @ 2.20 GHz, 48 threads (`nproc` 48), kernel 6.8.0-149-generic. Oracle: `ORACLE kraken2 Kraken version 2.17.1 /opt/kraken2-2.17.2/classify sha256=ec8fccc9...a66ce` (ruling K-21: tag 2.17.2, the binary reports 2.17.1
because the tag's VERSION file does; identity = source commit 8c190b1b + that classify sha256). Index: main (Standard-16, 2026-10-22), Kraken 2's defaults
(`--minimum-hit-groups 2`, `--confidence 0`), `--paired`, `--output /dev/null`. Reads: the pinned first 8,000,000 `hmp_mock` pairs
(SRR2822457); `read_cuts.sha256` equals the pins in `../data/downloads.sha256` (89bb200a...b11c, fceb8887...d8fae1) as checked. Database and reads in `/dev/shm`.
Launched detached on labhost under `agentctl run --group fpga --mem 44G --nice 19` (agent log `data/agentctl_provisional_20261127T0344Z.log`, git-ignored;
nothing frozen; `agentctl resume` never used). Settle 60 s before each run. **Host path included: yes, the oracle's own time includes FASTQ
parsing and output formatting** (to `/dev/null`); the table load is excluded from `oracle_s` and included in `wall_s`.

**Shake-down** (`shakedown_20261127T0341Z/`, 200,000 pairs, 1 and 8 threads, 1 rep, settle 5 s): no defect found, so the script is unchanged.
By hand, `run_t1_r1.log` says `200000 sequences (40.40 Mbp) processed in 5.078s (2363.3 Kseq/m, 477.38 Mbp/m).` and its `runs.csv` row is
`1,1,200000,40.40,5.078,6.665,2363.3,477.38,37.09,37.98,yes`: sequences, Mbp, seconds, Kseq/m and Mbp/m all agree (200000 / 5.078 s x 60 = 2363 Kseq/m);
`run_t8_r1.log` (0.829 s, 14473.9 Kseq/m) likewise. The log also reports `192814 sequences classified (96.41%)`. `/dev/shm` was empty afterwards.
(The shake-down rates are of a 200,000-pair cut and are not baseline figures.)

**Provisional rows** (`provisional_20261127T0344Z/runs.csv`; M pairs/min = `sequences / oracle_s x 60 / 10^6`, computed from the CSV, not the rounded Kseq/m, **derived**; load = 1-minute loadavg before..after, range over the 3 reps):

| threads | reps | oracle_s median (min..max) | M pairs/min median (min..max) | loadavg before..after | wall_s median |
|---|---|---|---|---|---|
| 1 | 3 | 126.589 (122.908..144.156) | 3.792 (3.330..3.905) | 33.4-38.5 .. 32.4-40.7 | 128.359 |
| 8 | 3 | 24.911 (20.033..27.838) | 19.269 (17.243..23.960) | 32.7-36.6 .. 34.4-43.3 | 26.334 |
| 16 | 3 | 15.276 (14.809..15.952) | 31.422 (30.090..32.413) | 35.3-39.5 .. 39.2-41.8 | 16.862 |

All **provisional**: the host ran at a load average of 32-43 on 48 hardware threads, i.e. the oracle shared its cores with other jobs at every thread count, and the 8-thread
spread (17.2-24.0) shows it. Three reps at 1 thread took about 7 minutes in all, so no rep was dropped. 32 and 48 threads were **not** run (reservation: 32 threads;
the quiet-host go-ahead is the owner's). `/dev/shm` was checked empty on labhost after the run (`ls /dev/shm/km_*`: no such file); the script's trap removed the copies.
The headline pairing in `MEASUREMENT.md` (end-to-end rate against `sequences / oracle_s` at 48 threads) is **not measured tonight**.

## The owner's quiet-window run (not run by an agent)

One command, on a quiet labhost (the evidence directory name takes its date when the command runs; 44G covers the tmpfs copies and the oracle's heap).
**Start it only when `agentctl status labhost` lists no other agent scope, and do not use `agentctl pause` to quiet the host
for it** (final review m8): the baseline itself runs under `agentctl`, so a pause freezes it too, which voids the run
(heartbeat gap, exit 5); a `PAUSED` status reads as not quiet (fail closed), and a paused scope still counts as another
job, so every row would be provisional. The script now waits, before each repetition, until the 1-minute load is <= 4.0
(`--quiet-load 4.0`, at most `--settle-cap 600` s, after the 60 s `--settle` sleep) and records `quiet`, the heartbeat gap, `frozen` and `nice`; a frozen repetition stops the run at once (exit 5):

```
ssh labhost 'cd /path/to/readracer && \
  $HOME/lab/scripts/agentctl run --group fpga --mem 44G --nice 19 -- \
  sw/cpu_baseline.sh --db data/index_main/db \
    --reads data/reads/hmp_mock/hmp_mock_8000000_1.fastq --paired data/reads/hmp_mock/hmp_mock_8000000_2.fastq \
    --threads "1 8 16 32 48" --reps 3 --quiet-host-ok --settle 60 --quiet-load 4.0 --settle-cap 600 \
    --evd evidence/gate0/cpu_baseline/quiet_$(date -u +%Y%m%dT%H%MZ)'
```

The `--dry-run` of exactly these options (with a placeholder directory) is `evidence/gate0/cpu_baseline/dry_run_20261127T0453Z/dry_run.txt` (new directory, 2026-11-27, on labhost, exit 0; the older `dry_run.txt` of this directory is the 2026-11-26 output of the earlier script and is left as it was). The script never writes a dry-run file itself.

Time (**derived** from the 2026-11-27 walls and ruling K-27's N2): 15 repetitions x 60 s settle = 15 min; the quiet poll adds 0-60 s per repetition when the previous run's own load must decay (a 48-thread run can leave
the 1-minute load at 2.8-5.8 a minute later), so 0-15 min more; walls 3 x (128 + 26 + 17 + about 17 + about 17) s, taking 32 and 48 threads no slower than 16 (an upper bound, not a prediction), about 10 min; the
database copy and the cut about 2 min: **about 27-42 minutes**. If the host never gets quiet, every repetition waits the 600 s cap and the worst case is 15 x 660 s + 12 min, about 3 h, with every row `quiet = no`.
Afterwards: `quiet` is `yes` on all 15 rows and `frozen` `no` on all (else the run is void or provisional, per the notes above); compare `read_cuts.sha256` with the pins; check one log against its row; quote the median of
`sequences / oracle_s` per thread count, minimum and maximum beside, with the loads.

## Match with MEASUREMENT.md "Settle rule (ruling K-27)" and "Quiet host (ruling K-26)"

Since MEASUREMENT.md commit 56b093d2 the two agree: `--settle` minimum sleep first (60 s), then polling every 5 s with the 600 s cap counting the polling only, so a repetition can wait up to 660 s, `waited_s` recorded; the
1-minute load <= 4.0 (`--quiet-load`, the owner may change it); at the cap the run goes ahead and the row is provisional with its load; quiet = load <= 4.0 and no agent job but the run itself in `agentctl status` sampled before **and after**
the repetition; a failing row is provisional, never a denominator; `nice` (of the run, 19) is recorded in `host.txt` and in the `nice` column. No difference remains (earlier text of this file listed one when MEASUREMENT.md did not yet state
the 660 s; that is superseded).

## Step 3 follow-up, 2026-11-27 (K-26/K-27): tests of the quiet poll and the heartbeat

Under `agentctl run --group fpga --mem 40G --nice 19`, 20,000 pairs of the pinned cut, threads `1 8`, 1 rep, `--settle 5 --settle-cap 30` (labhost's load was about 32-36, so the cap is reached: the 600 s default would wait ten minutes for nothing):
- `followup2_tiny_20261127T0449Z/`: the poll printed `poll: load 36.66 > 4.0 (polled 25s of 30s)` every 5 s then ran; rows `waited_s` 35, `quiet = no` (load 36.05 and 34.82 > 4.0, and 3-4 other agent scopes in
  `agentctl_status_t*_r1.txt`), `max_heartbeat_gap_s` 0.12 and 0.11, `frozen = no`, exit 0, "provisional rows (quiet=no): 2 of 2" printed.
- `followup2_frozen_test_20261127T0449Z/`: with `KM_CPU_BASELINE_TEST_ONLY_FREEZE_SAMPLER=8,1,2` the t=8 row has `max_heartbeat_gap_s` 2.10, `frozen = yes`, the script printed `FROZEN repetitions: 1 ... this run is VOID` and exited 5.
- `followup_tiny_20261127T0447Z/` is the first attempt: the sampler appended to the NFS evidence file, and the NFS latency alone made a 1.02 s gap on a 0.3 s oracle run (`frozen = yes` with nothing frozen). The sampler now writes to `/dev/shm` and the file is copied afterwards;
  the directory is kept as the record of the defect and is not a result.
- The `quiet = yes` branch cannot be reached on labhost tonight (load about 32). It was exercised against a stub `kraken2` and stub `agentctl` outputs on desktop (own scope only -> `quiet = yes`; one other scope -> `quiet = no`), nothing kept, `/dev/shm` clean.

## Round 2, 2026-11-27 (re-review items M4, M5, D6, m-n1, m-n3, ruling K-29)

- **M4:** the run's own unit comes from `/proc/self/cgroup`; every other scope in `agentctl status` counts, unparseable output is not quiet (see the `quiet` note above). Tests: `sw/test_cpu_baseline.sh` (committed; stub oracle and stub
  `agentctl`; cases named scope, second `cpu_baseline.sh` run, garbage, PAUSED, empty, no jobs; `quiet = yes` / `no` end to end; a competitor appearing mid-repetition seen by the after sample; `nice` column and `host.txt`; the stop at the first frozen
  row; `/dev/shm` clean). Output: `round2_notes_20261127T0508Z/test_cpu_baseline.out` (ALL PASS), with the six committed status files scanned (OTHERS = 4-5) and the live status (`live_status_scan.txt`).
- **D6:** `round2_frozen_stop_20261127T0508Z/`: test-only hook at t=8 of `--threads "1 8 2"`: the t=8 row has gap 2.11 s, `frozen = yes`, the script printed `VOID: ...`, exited 5, never started t=2 and left no `/dev/shm` directory.
- **K-29:** `nice` in `host.txt` and as the last `runs.csv` column (19 under `agentctl run --nice 19`).
- **Before/after status:** `round2_beforeafter_20261127T0510Z/` has `agentctl_status_before_*` and `agentctl_status_after_*` per repetition (own unit named in `host.txt`; 3 other scopes in both; `quiet = no`, load 32-35).
- **M5:** poll lines, row lines and exit codes of tonight's follow-up runs: `round2_notes_20261127T0508Z/followup_run_output_and_exit_codes.txt`; the dry run of the owner's command (15 oracle runs planned, no directory created): `round2_notes_20261127T0508Z/dry_run_owner_command.txt`.
- Host-load caveat: labhost's load was about 32-37 throughout, so no real run could be `quiet = yes` tonight; that branch is proved with the stubs only.

## Final fix wave, 2026-11-27 (m10, parked Q-b, K-21 pin)

`sw/test_cpu_baseline.sh` (38 checks, ALL PASS on labhost; output in `../tests_2026-11-27_final_fix/`):
- **m10:** the stub runs now work under the test's own directory (`KM_CPU_BASELINE_TEST_ONLY_SHM_ROOT`, a test-only
  override of `/dev/shm`, with a warning), so a real run's `/dev/shm/km_cpu_baseline.*` neither fails the test nor makes
  its stub runs exit 2; a real run's directory is reported as `INFO`, never touched. A stale directory under the test's
  root is refused (exit 2), as it would be under `/dev/shm`.
- **Q-b:** the settle poll is tested through `KM_CPU_BASELINE_TEST_ONLY_LOADAVG` (the load read from a file): the cap
  reached (load 9.00, `--settle 1 --settle-cap 5`: one poll line, `waited_s` 6, `quiet = no`), the load falling below
  the limit during the poll (9.00 then 0.50: `waited_s` 6, `quiet = yes`) and no poll at all (`--settle 2`, load 0.50:
  `waited_s` 2).
- **The oracle pin (ruling K-21):** a stub oracle whose classify is not the pinned one is refused by `sw/oracle.sh`
  (exit 6, `ORACLE MISMATCH`), and `cpu_baseline.sh` passes that exit code and message through, writing nothing; the
  stub runs accept the stub's hash explicitly (`KM_ACCEPT_ORACLE_SHA256`).
