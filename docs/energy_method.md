<!-- SPDX-License-Identifier: Apache-2.0 -->
# kmer: how energy per million read pairs is to be measured

Written 2026-12-25, **before any energy result exists**. A later change is dated and keeps the old text. The tool is `sw/km_energy.py`.
Nothing here has been measured on the card. Rates quoted below come from the README; what is computed from them is marked **derived**.

**Verdict.** Not measurable soundly with what an ordinary user of the host can read today. Measurable after one cheap addition: **permission to read the
server's own input power from its management controller** (one line for the owner, below). If that reading fails the test in "Is the meter good
enough", a metering plug takes its place. Until then **no energy figure and no ratio is published**, and none is made from estimates.

## What can be read

| Source | What it covers | Resolution, update | Who may read it | Kind |
|---|---|---|---|---|
| Management controller (`ipmitool dcmi power reading`) | by its definition the server's input power, so the card too if the card is fed by the server | not known here; `changes` measures it | root | measured |
| Metering plug (`Switch.GetStatus`), not fitted to this server | everything behind the plug | power and an energy counter; the maker's pages give no accuracy or update interval | anyone on the network | measured |
| UPS (`apcaccess`, `LOADPCT`) | every load on the UPS; which these are is not recorded | 1 % of 865 W = 8.65 W; its status was seen to be renewed every 1 to 14 s | any user | measured by the UPS, accuracy not stated |
| Processor counters (RAPL: two packages, two DRAM domains) | processors and host memory. **Not the card, fans, disks or supply losses** | counter in µJ; wraps after 262 kJ | root (`energy_uj` is mode 0400) | the processor's own figure |
| `perf` (`power/energy-pkg`), `turbostat` | the same counters | the same | root here (`perf_event_paranoid` 4; the MSR devices are root's) | the same |
| `hwmon` | temperatures only. The ACPI power meter exists, but its driver timed out at boot and shows nothing | – | any user | – |
| GPU in the server (`nvidia-smi`) | a card that takes no part; about 10 W idle | 0.01 W printed | any user | measured |
| Card, through the bitstream | **nothing**: build002's block design has no system monitor (0 of 3 `SYSMONE4` used), no I2C or PMBus master and no link to the board's controller | – | – | – |
| Card, system monitor over JTAG | die temperature and supply **voltages**; no current, so no power | – | the card's holder | not power |
| Card, slot and auxiliary supply | no meter for either is known here. **Which supply feeds the card's auxiliary connector is not recorded** | – | – | – |
| Vivado's post-route estimate for build002_r_Explore | the FPGA alone, 21.7 W (18.8 dynamic, 2.9 static). Not the DIMMs, regulators or fan | "Confidence Level: Low", no simulated activity | on disk | **estimate**; never used in a figure |

**For the owner** (not run by us):

- Management controller, exactly this read and no other, as a sudoers line: `<user> ALL=(root) NOPASSWD: /usr/bin/ipmitool dcmi power reading`
- RAPL, optional, until the next boot: `sudo chmod a+r /sys/class/powercap/intel-rapl:*/energy_uj`. Every local user can then read it, which is
  a known side channel; undo it with `chmod 0400` after the session.

## What is compared

**Unit:** joules per million read **pairs**, the same reads and index on both sides. Both sides are charged the same way, at the same meter:

1. **Whole server.** All energy at the server's input over the window. Nothing is subtracted: idle power, fans, disks, the unused GPU, the standing
   services and the host threads that feed the card are all in it.
2. **Above idle.** The same energy minus (idle power × window). **The idle power of both sides is the server's without the card.** So the card is
   charged for all it draws, also when it waits. "Above idle with the card fitted" hides the card's standing power and is not published.

Kraken 2's own side is measured **with the card taken out of the server**, because a Kraken 2 user has none. With the card fitted, Kraken 2 would pay for
a card it does not use. That run is made too and shown as a check; it is no side of a ratio.

**Work.** The timed card passes print four of Kraken 2's five columns. Both figures are measured: four columns, and `--trace` with all five. A ratio against
Kraken 2 uses the **five-column** pass; the four-column one stands beside it and says so.

**Threads.** The card with 32 host threads, as in the headline. Kraken 2 at 16, 32 and 48 threads; the ratio uses the thread count with the **fewest joules per
million pairs**, which need not be the fastest.

**Loading.** Kraken 2 loads its index in every process; the card's table stays. The energy of programming, preparing and loading the card is reported
beside the figure as a one-off, with the number of pairs at which the totals meet. Kraken 2's loading is measured the same way, by a loop on a
very small input. No ratio is quoted without that sentence.

## How long a run must be

A pass of 8 M pairs lasts 0.33 s. No whole-server source here resolves that: the UPS value alone can be 14 s old.

- **Window:** at least 120 s, at least 50 update intervals of the meter; planned 180 s. The error at the two edges is then at most about 2 updates ÷ window
  × (load step ÷ mean power): under 4 % at 50 updates, under 2 % when the step is at most half of the mean power (**derived**). `report` refuses shorter windows.
- **The UPS** would need 750 s by this rule.
- **Input:** the planned sample of more than 100 M pairs. At 24.2 M pairs/s it takes about 4.3 s (**derived**), so one run is still too short. Both programs are therefore
  **started again and again, without a pause, until 180 s have passed**, and the window runs from the first start to the last exit. Start-up and closing are charged on
  both sides. Kraken 2 needs about 96 s per process (**derived**, 16 threads), so two processes.
- With the 8 M cut the card's loop would spend 0.33 s of each 1.1 s classifying. It is allowed as a trial and is not the figure.
- **Repetitions:** three windows per side; median with minimum and maximum. **Idle:** 120 s before and after each window. If the two idles differ by more than 5 %, the
  window is void.

## Other jobs

The quiet-host rule of `MEASUREMENT.md` (K-26, K-31, K-32) holds for idles and windows alike: load at most 4.0 before, no agent job, both samples kept. The standing
services run on both sides. The sampler runs in the measurement's own scope, on both sides, so that the rule does not take it for a competitor. The fan steps follow
the temperature; the idles and the first minute of each window are looked at for a step. A frozen or failed run voids its window. All calls must be correct, as in every session.

## Is the meter good enough

Before any session, with both the management controller and the UPS sampled:

1. Ten minutes of `run` with a command that loads all threads for 20 s and then sleeps 20 s. The longest delay from a run's start (`runs.json`) to the first changed
   reading (`samples.csv`) is the update interval given to `report`. (`changes` alone gives only an upper bound: a coarse value also stands still under a steady load, the UPS's for 53 s.)
2. The **step** between idle and full load, over windows of at least 750 s, must agree between the two within 15 %. Steps are compared, not levels, because the UPS may feed more.
3. Any known load outside the server's supplies that belongs to the measurement, first of all the card's auxiliary connector, must be at the meter too.

If 1 gives more than 3.6 s (50 updates in 180 s), the windows are made longer. If 2 fails, the management controller is not used, and the plug decides. A plug must carry
**all** of the server's supplies, or the server must run on one supply; its relay can switch the server off, so its power-on state is set to "on" first.
A constant gain error of one meter cancels in a ratio; an offset does not, and it is why the absolute figures carry the meter's name.

## What would favour the card unfairly

- Subtracting an idle that already holds the card, or charging Kraken 2 for a card it does not use.
- RAPL alone: it does not see the card. Or RAPL for Kraken 2's side and an estimate for the card's.
- Vivado's estimate in the place of a measurement, or the card's energy without the 32 host threads that feed it.
- The card's auxiliary connector on a supply that the meter does not see.
- Four columns against five; the 48-thread Kraken 2 run if another thread count needs less energy.
- Leaving out the card's programming, preparation and loading without saying so.
- Whole-server figures alone: the longer run pays more for idle power, the unused GPU and the standing services. That is why "above idle" always stands beside it.
- A window cut to the fastest part, or the times between card runs left out.

Against the card: this server is old and its idle power is high; the card's loop pays for its start-ups. Neither is corrected.

## What may be published

A ratio only if: the meter passed its test, both sides come from the same meter and the same day's conditions, Kraken 2's side was run without the card, all three windows of
each side are valid, and the five-column figure is used. Both figures, whole server and above idle, stand together. Otherwise the README says "energy not measured".

## Session steps

On the host, from the core's directory, `E="python3 -I sw/km_energy.py"`, sources `--source dcmi --source apc --source gpu` (and `rapl` if opened). Times are **derived** from the plan.

| Step | What | Time |
|---|---|---:|
| 0 | `$E probe`; the meter test above | 45 min |
| 1 | Power-down: take the card out, start up, let the host settle | 30 min, by hand |
| 2 | Without the card, quiet host: Kraken 2 at 16, 32 and 48 threads, three times each, reads and index on tmpfs: `$E run --out D/k_t16_1 --idle-s 120 --min-s 180 -- sw/oracle.sh run -- --db DB --threads 16 --paired --output /dev/null R1 R2` | 70 min |
| 3 | Kraken 2's loading: the same with a one-pair input, at the chosen thread count | 7 min |
| 4 | Power-down: put the card back, start up | 30 min, by hand |
| 5 | Card checked out; `$E watch --out D/card --pid P` in the session's scope; programming, vector session, table load | as in earlier sessions |
| 6 | The energy loop, four columns, three times; then five columns, three times; readback of the table after each | 50 min |
| 7 | Check with the card fitted: Kraken 2 at the chosen thread count, three times | 25 min |
| 8 | `$E report --from-run --fragments N --idle-w W` per window, W from step 2's idles; release the card | 10 min |

About 2 h without the card and 2 h with it, besides the vector session and the work by hand. Start of step 5 without a shell between the card tool and Python:
`bash -c 'python3 -I sw/km_energy.py watch --out D/card --pid $$ & exec cardctl exec ... sw/km_session.py ...'`; the sampler ends 90 s after the session.

**What `sw/km_session.py` still lacks.** Its passes have a settling time and a table readback between them, so none fills a window. It needs a pass that, after the settling:
notes an idle of 120 s; starts `km_host` again and again with fresh output names until 180 s have passed; notes a second idle; and only then judges every run's calls and reads the
table back. It writes `{"failed": null, "idles": [[a, b], ...], "t0_ns": first start, "t1_ns": last exit, "runs": [{"t0_ns", "t1_ns", "rc"}, ...]}`, all
`CLOCK_MONOTONIC`, which `report --from-run --runs FILE` reads. If the records of a loop do not fit on tmpfs (1.7 GB a run, about 13 GB with `--trace`), each run is compared
and deleted inside the loop, and that time and energy is charged to the card. The loop gives no rate.
