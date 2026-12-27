# Whole-sample session of 2026-12-26: stopped, no card figure

The session (`sw/big/session.sh`) stopped itself in step d. Pass 1 of the card failed the `freeze` check: one transfer gap of 109.9 ms against
a median of 0.276 ms (limit: 4 x median + 10 ms = 11.1 ms). **`measure/` is VOID and gives no rate.** The jobs were resumed and another project's image was put back.

**What holds**
- All 133,229,485 calls of that pass equal the expected ones; the table's readback is equal (silicon).
- Kraken 2, 16 threads, all pairs, three valid quiet runs: 121.929, 117.881 and 122.182 s of its own time (lab, `../../cpu_baseline/2026-12-26_cotija`).

**What went wrong** (`stall/`)
- The pass took 7.533 s. It ran at about 29 M pairs/s for 1.3 s and at 10 to 21 M pairs/s after that; from there the card waits for the host to
  take its records (`OUT_STALL` 19 to 62 % of the engine's cycles, by groups of 24 batches; `reads.txt` for the reads).
- The reads themselves keep their speed (1.0 to 1.6 GB/s). Between them the host's reader thread pauses: 594 pauses over 2 ms, 3.71 s together,
  the longest 115 ms.
- The host program without the card (`--backend file:`) takes 4.1 to 4.8 s for the same reads on the busy, unpaused host, with no such drop
  (`host_only.txt`; not a benchmark). Linux's NUMA balancing was suspected and is not the cause: with `numactl --localalloc` it is 2 to 14 % faster,
  repetition by repetition, not twice as fast. The `stub:` rows are limited by the stub itself and say nothing.
- Every run is at nice 19. Spinning threads for 40 s on the unpaused host (`spin.c`, three of each at the same time): at nice 19, 25 to 31 pauses
  over 2 ms each, the longest 45.1 ms; at nice 0, 0 to 2, the longest 3.0 ms.
- During the pass normal-priority services ran that no pause of the agent jobs stops: video services, and a
  `llama-server`, started at 00:18:27, in the pause, and busy with a request from about 01:11:31 to 01:11:45 (the pass: 01:11:39.8 to 01:11:47.4).
  The quiet check lists only processes of the same user, so it did not see them.

**Reading (inference):** the reader thread, at the lowest priority, is pushed off its core by normal-priority work. Which process did it is not
shown, nor why it begins at 1.3 s. The valid runs of 2026-12-25 took 0.03 to 1.2 s; the longest rate run took 0.334 s, too short to show it.

**Time:** the host's load stayed near 4 because of those services, so the waits for a quiet host took up to 11 minutes before a run; step c took
22 minutes instead of 11.
