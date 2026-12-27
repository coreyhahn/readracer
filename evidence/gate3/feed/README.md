# kmer Gate 3 preparation: host feed on the card (2026-12-25)

**Silicon, bring-up (`rates` rows: not quotable, not published figures).** PCIe card (`CARD0`), build002_r_Explore `ebe251d9…`, programmed once
(owner's yes of 2026-12-25), km_host `075eba97…`, `hmp_mock` first 8 M pairs, main index, 32 host threads at nice 19, host path included, table
load excluded; agent jobs on labhost paused 08:28:53–08:49:31. Script and log: `chain.sh`, `chain.log`. another project's image restored: `restore/`.

| Run | Pass 1 | Pass 2 | Pass 3 | Median | Engine without input, passes 2 / 3 |
|---|---|---|---|---|---|
| 512 KiB, cut off (as Gate 2) | 27.9 | 20.7 | 20.6 | 20.7 M pairs/s | 60 / 60 % |
| 512 KiB, cut on | 26.5 | 24.0 | 23.7 | 24.0 | 52 / 51 % |
| 1 MiB, cut on | 24.2 | 25.9 | 25.5 | 25.5 | 44 / 42 % |

- 9 / 9 rows valid, 0 wrong calls, table readback ok in all three. After a cut the H2C sources are 32 B but not page aligned: the records stayed exact.
- Pass 1 starts at the ring's start and has no transfer across its end; compare passes 2 and 3 (as decided before the run). Their mean time falls
  by 14 % with the cut and by 20 % with the cut and 1 MiB (**derived**).
- **Shown** by the writer's phases: the split's copy phase (86 and 76 ms of 387 and 388 ms) is gone with the cut; `pwrite` itself is now 81–85 % of
  the writer's time in passes 2 and 3 (median 136–144 µs for 512 KiB, 261–264 µs for 1 MiB). Ring full rises to 18–30 ms with 1 MiB.
- Without a card (`../prep/pipeline_ceiling_quiet.txt`, lab): 195–227 ms, so the host pipeline is not what limits these runs.
- **Limits:** one session per setting, in one order, not interleaved. 8 of 9 rows carry `quiet` 0 although the agent jobs were paused: in 7 the
  load average was still over 4.0 (`loadavg_before` 4.03-7.34), for 1 MiB pass 1 (3.5) see its `agentctl_before` / `agentctl_after`; 1 MiB pass 2 has 1. Pass 1 of 1 MiB is slower than pass 1 of 512 KiB, unexplained. A published figure needs a `measure` session.
