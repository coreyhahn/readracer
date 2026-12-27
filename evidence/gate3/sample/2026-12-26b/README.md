# Second whole-sample session, 2026-12-26: stopped, no card figure

`sw/big/session.sh run --normal-priority`: Kraken 2 and the card's host programs at nice 0, a load up to 8.0 counts as quiet (MEASUREMENT.md, "A whole
sample"). It stopped itself in step d, because pass 2 failed `freeze`. **`measure/` is VOID and gives no rate.** The jobs were resumed and another project's image was put back.

| | seconds, all 133,229,485 pairs | |
|---|---|---|
| Kraken 2, 16 threads, its own time | 121.976, 120.011, 119.364 | lab, valid, quiet (`../../cpu_baseline/2026-12-26b_cotija`) |
| card, pass 1 | 5.221 | silicon, all checks ok, in a void session |
| card, pass 2 | 5.068 | silicon, all calls right; `freeze`: largest transfer gap 12.830 ms, limit 11.110 ms |

- At nice 0 the largest gap is 7.6 and 12.8 ms, against 109.9 ms at nice 19 in the session before (`../2026-12-26`); `reads.txt` has the reader thread's pauses.
- 16 M pairs: Kraken 2 takes 14.480 s (median) with 16 threads and 15.751 s with 32, so 16 stays its better setting (`../../cpu_baseline/2026-12-26b_cotija_16M`).
- `services.txt`: what else ran, every 15 s, of every user, from 5 % of a thread.
- `rehearsal/`: after the resume, on the same programming, one first run with all five columns (`sw/big/first_run.py --trace`) on the busy host at nice 19 with
  its files on the network store. All records, the output's sha256 and the readback are right. Its times say nothing about the card.
