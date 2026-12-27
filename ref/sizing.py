# SPDX-License-Identifier: Apache-2.0
"""Sizing of the kmer engine from the lookup-cost statistics and the hbm_sweep rule (docs/arch.md section 11).

Usage: kmpy ref/sizing.py --stats STATS_DIR --out NEW_FILE [--force]
(an existing --out is refused, exit 2, nothing written; --force overwrites it. The committed
evidence/gate0/sizing/sizing.txt is never a target: write into a new directory.)

Reads stats_<set>_<index>[_se].json (written by stats_summary.py) and prints every figure with its label and its
arithmetic. The lookup statistics are **model** figures; the model was proved byte-identical to the oracle on these
cuts and indexes (Task 3 Step 4, 2026-11-27, evidence/gate0/model_vs_oracle/). Rates per fragment are written
"fragments/s" (a fragment is a pair in the paired runs, a read in the _se runs; final fix wave, m1).
"""
from __future__ import annotations

import argparse
import glob
import json
import math
import os
import sys
import time

# Figures quoted from cores/hbm_sweep/README.md "Sizing rule for Regime C engines on this card" (lines 1-5) and
# evidence/gate2/figures/figures.md, build002 (sha256 0cb10c87...), sweep 2, BCU-1525 card, 64 B lines, whole-run
# counters at the measured clock (P0-P3 ui_clk 299.9961-299.9974 MHz, figures.md:5), host path excluded.
CHANNELS = 4
LINES_PER_S_CHANNEL = 80.41e6  # line 2: derived from silicon 5.146 GB/s / 64 B, RAND BURST 1, ws_log2 28 (256 MiB), P0 alone
LINES_PER_S_TOTAL = 321.6e6  # line 2: derived, x 4; silicon aggregate 20.583 GB/s / 64 B agrees
CONTEXTS_PER_CHANNEL = 24  # line 3: silicon (K 24 = first plan K at >= 95 % of the plateau)
CHASE_LAT_NS_K24 = 291.0  # line 3: silicon
# figure 1 (figures.md:19-41), P0 alone RAND B1 ws_log2 28 NID 1, GB/s against K, silicon
FIG1_K_GBPS = ((0, 0.0), (1, 0.361), (2, 0.705), (4, 1.385), (8, 2.641), (16, 4.379), (24, 5.079), (32, 5.146))
PLATEAU_GBPS = 5.146
# aggregate RAND B1 NID 1 against working set at K 48, GB/s (figures.md:65-77), silicon
WS_TREND = (("2^20 = 1 MiB", 22.279), ("2^24 = 16 MiB", 20.665), ("2^28 = 256 MiB", 20.566))
# RAND BURST 4, P0 alone, ws_log2 28, nid_log2 0, K 16-128: 7.476-7.479 GB/s (runs.csv of 2026-11-14_sweep2, silicon,
# the mean of the valid passes of each plan row; not in figures.md, which carries RAND BURST 1 only)
B4_GBPS = 7.478e9
CLOCK_HZ = 250e6  # the engine clock assumed here (the XDMA user clock of the lab's shells); hbm_sweep's P0-P3 ran at ~300 MHz
# cores/lz4/README.md:75-80 (silicon, lz4's shell): the whole round trip is 1.16-1.19 GB/s, bound by the card-to-host rate
# 1.7 GB/s measured against 5.1-5.8 GB/s host-to-card (PCIe Gen3 x8, one queue each way)
LZ4_ROUND_TRIP_GBPS = (1.16e9, 1.19e9)
H2C_BPS = (5.1e9, 5.8e9)
C2H_BPS = 1.7e9
CALL_BYTES = 16  # arch.md 10.2, 128-bit CALL record
# evidence/gate0/sizing/runs_main.txt: 2^26 lines - 62,500,017 lines (slice + OV 17) = 4,608,847 lines = 294,966,208 B spare per channel
SPARE_BYTES_MAIN = 294_966_208
SLICE_LINES_MAIN = 62_500_017  # runs_main.txt: lines(+OV) of every slice
CHECK_VALUE_BYTES = 4  # arch.md 11, option (c): one 4 B check value per 64 B table line
# figure 6 (figures.md:245-262), P0 alone LINEAR BURST 16 / 64, ws_log2 28, K >= 8 / 2: 17.874 GB/s per channel, silicon
SEQ_GBPS = 17.874e9
T_CANDIDATES = (4, 8, 16, 32)
ESC_LIMIT = 0.001


def b2_interpolation(lines_per_s_channel=LINES_PER_S_CHANNEL, b4_bps=B4_GBPS):
    """BURST 2 request time by linear interpolation of the request time between BURST 1 and BURST 4 (a prediction)."""
    t1 = 1e9 / lines_per_s_channel
    t4 = 4 * 64 / b4_bps * 1e9
    marg = (t4 - t1) / 3
    t2 = t1 + marg
    return {"t1": t1, "t4": t4, "marg": marg, "t2": t2, "req_per_s_channel": 1e9 / t2}


def select_t_max(escalated: dict, limit=ESC_LIMIT, candidates=T_CANDIDATES):
    """Smallest candidate T whose escalated fraction is <= limit on every run; None if none qualifies.
    escalated: {run: {str(T): fraction}}."""
    for t in candidates:
        if all(e[str(t)] <= limit for e in escalated.values()):
            return t
    return None


def resident_pairs_per_channel(spare_bytes: int, padded_bytes: float, record_bytes: int = CALL_BYTES) -> int:
    """Pairs that fit resident in one channel's spare bytes: spare / (mean padded fragment bytes + the 16 B CALL record each
    fragment also needs on the card); record_bytes=0 gives the figure that leaves the records out."""
    return int(spare_bytes // (padded_bytes + record_bytes))


def traffic_share(padded_bytes: float, lookups_per_frag: float, lines_per_lookup: float,
                  seq_gbps: float = SEQ_GBPS, rand_lines_per_s: float = LINES_PER_S_CHANNEL, record_bytes: int = CALL_BYTES):
    """The reads and CALL records a resident run (or a memory-mapped host path) moves through the lookup channels, as extra
    channel time if it simply adds to the random lookup lines: sequential 64 B lines at the figure 6 rate against random lines at
    the figure 1 rate. Also returned: the share if those sequential lines cost as much as random ones (an upper bound)."""
    seq_lines = (padded_bytes + record_bytes) / 64.0
    rand_lines = lookups_per_frag * lines_per_lookup
    t_seq, t_rand = 64.0 / seq_gbps * 1e9, 1e9 / rand_lines_per_s
    return {"seq_lines": seq_lines, "rand_lines": rand_lines, "t_seq": t_seq, "t_rand": t_rand,
            "share": seq_lines * t_seq / (rand_lines * t_rand), "share_if_random": seq_lines / rand_lines}


def vote_engines(reads_per_s: float, cycles_per_read: float, clock_hz=CLOCK_HZ) -> int:
    return math.ceil(reads_per_s * cycles_per_read / clock_hz)


def host_bounds(engine_reads_per_s: float, bytes_per_frag: float):
    """The end-to-end read rate expected between its bounds (all per second, fragments):
    host-to-card bound = lz4's 5.1-5.8 GB/s over the bytes per fragment (the reads), card-to-host bound = 1.7 GB/s over the
    16 B CALL record; the engine rate is the DDR4-lookup prediction. Returns the low and high end of the expected
    end-to-end rate and which bound binds ('engine', 'host-to-card' or 'between')."""
    h_lo, h_hi = (b / bytes_per_frag for b in H2C_BPS)
    c2h = C2H_BPS / CALL_BYTES
    lo = min(engine_reads_per_s, h_lo, c2h)
    hi = min(engine_reads_per_s, h_hi, c2h)
    if engine_reads_per_s <= h_lo and engine_reads_per_s <= c2h:
        binds = "engine"
    elif min(h_hi, c2h) <= engine_reads_per_s:
        binds = "host-to-card" if h_hi <= c2h else "card-to-host"
    else:
        binds = "between"
    return {"h2c_lo": h_lo, "h2c_hi": h_hi, "c2h": c2h, "lo": lo, "hi": hi, "binds": binds}


def binom_below(n: int, p: float, k: int) -> float:
    """P(X < k) for X ~ Binomial(n, p)."""
    return sum(math.comb(n, i) * p ** i * (1 - p) ** (n - i) for i in range(k))


def curve_gbps(k: float) -> float:
    for (k0, g0), (k1, g1) in zip(FIG1_K_GBPS, FIG1_K_GBPS[1:]):
        if k <= k1:
            return g0 + (g1 - g0) * (k - k0) / (k1 - k0)
    return PLATEAU_GBPS


def expected_fraction(n_in_flight: int) -> float:
    """Mean fraction of the plateau when a channel carries X ~ Binomial(n, 1/4) requests in flight, reading figure 1's
    curve by linear interpolation between plan K's (a prediction: the curve is for a fixed K, a queue-fed channel varies)."""
    tot = 0.0
    for x in range(n_in_flight + 1):
        tot += math.comb(n_in_flight, x) * 0.25 ** x * 0.75 ** (n_in_flight - x) * curve_gbps(x)
    return tot / PLATEAU_GBPS


def load(d):
    runs = {}
    for p in sorted(glob.glob(os.path.join(d, "stats_*.json"))):
        name = os.path.basename(p)[len("stats_"):-len(".json")]
        with open(p) as f:
            runs[name] = json.load(f)
    return runs


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--stats", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--force", action="store_true", help="overwrite an existing --out")
    a = ap.parse_args(argv)
    if os.path.exists(a.out) and not a.force:
        print(f"REFUSED: {a.out} exists (an existing output is never overwritten; give a new --out or --force)", file=sys.stderr)
        return 2
    runs = load(a.stats)
    if not runs:
        ap.error("no stats_*.json found")
    L = []
    P = L.append
    P("kmer sizing (docs/arch.md section 11)  generated " + time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
      + f" by ref/sizing.py from {len(runs)} stats_*.json in {a.stats}")
    P("")
    P("STATUS OF EVERY STATISTIC BELOW: **model** figures. The model's output was proved byte-identical to the Kraken 2 oracle")
    P("on these cuts and indexes (Task 3 Step 4, 2026-11-27, evidence/gate0/model_vs_oracle/); they are re-run if the model changes.")
    P("Every rate is a **derived** or **prediction** figure; a prediction is labelled a prediction. Engine rate = DDR4 lookups only,")
    P("host path excluded; end-to-end rate = host path included (section 7).")
    P("")
    P("== 1. Rates quoted from cores/hbm_sweep (not re-measured) ==")
    P(f"  random 64 B lines per second per channel: {LINES_PER_S_CHANNEL / 1e6:.2f} M (derived from silicon: 5.146 GB/s / 64 B), over four: "
      f"{LINES_PER_S_TOTAL / 1e6:.1f} M (RAND BURST 1, 256 MiB working set per channel, four channels, P0-P3 at ui_clk 299.9961-299.9974 MHz, K 24-96,")
    P("  build002 sha256 0cb10c87..., sweep 2, host path excluded). The engine here is assumed to run at 250 MHz; the memory-side rate does not depend on it.")
    P("  silicon cross-check: aggregate RAND BURST 1 20.583 GB/s (K 48, NID 128) / 64 B = 321.6 M/s (derived)")
    P(f"  requests in flight per channel: {CONTEXTS_PER_CHANNEL} (silicon, figure 1 / S1): 5.079 GB/s = 98.7 % of the 5.146 GB/s plateau (K 24 row of figure 1;")
    P("  the 321.6 M figure is built on the plateau, K >= 32); chase latency 291.0 ns at K 24 (silicon)")
    b2 = b2_interpolation()
    P("  BURST 4 (RAND, P0 alone, ws_log2 28, nid_log2 0, K 16-128): 7.478 GB/s per channel (silicon, runs.csv of 2026-11-14_sweep2)")
    P("  BURST 2 was not measured. PREDICTION by linear interpolation of the request time between BURST 1 and BURST 4:")
    P(f"    t(B1) = 1 / 80.41 M = {b2['t1']:.3f} ns; t(B4) = 4 x 64 B / 7.478 GB/s = {b2['t4']:.3f} ns; extra per added line = (t(B4) - t(B1)) / 3 = {b2['marg']:.3f} ns;")
    P(f"    t(B2) = t(B1) + {b2['marg']:.3f} = {b2['t2']:.3f} ns -> {b2['req_per_s_channel'] / 1e6:.2f} M requests/s per channel, "
      f"{CHANNELS * b2['req_per_s_channel'] / 1e6:.1f} M over four ({2 * b2['req_per_s_channel'] / 1e6:.1f} M lines/s per channel)")
    P("  WORKING SET: the sweep's largest working set is 256 MiB per channel (ws_log2 28). hbm_sweep's rule (README, Sizing rule item 5: 'Size from the 256 MiB")
    P("  figure for tables of 16 MiB and up') covers tables of 16 MiB and up, but the sweep stops at 256 MiB; the main index's slice is 3.725 GiB per channel,")
    P("  so every rate that rests on it is an EXTRAPOLATION, labelled PREDICTION. The measured trend with working set (aggregate RAND B1 NID 1, K 48, figures.md:65-77):")
    P("  " + " -> ".join(f"{w}: {g:.3f} GB/s" for w, g in WS_TREND) + " (silicon): falling with size and flattening: 0.5 % from 16 MiB to 256 MiB;")
    P("  the extrapolation to 3.7 GiB is expected near the 256 MiB figure or slightly below it (an expectation from the trend, not a measurement).")
    P("  The small index's slice (0.155 GiB) lies inside the measured working sets, and the trend is falling, so the 256 MiB rate is a conservative figure for it (derived).")
    P("  Channels 1 and 2 need an end-to-end data check (hbm_sweep README line 6, item 6 of the Sizing rule).")
    P("")
    main_runs = {n: s for n, s in runs.items() if "_main" in n}
    small_runs = {n: s for n, s in runs.items() if "_small" in n}
    rows = {}

    def per_run(name, s):
        lpf = s["lookups_per_fragment"]["mean"]
        l1 = s["lines_per_lookup_burst1"]
        w2 = s["windows_per_lookup_burst2"]
        look_s_b1 = LINES_PER_S_TOTAL / l1
        look_s_b2 = CHANNELS * b2["req_per_s_channel"] / w2
        r1, r2 = look_s_b1 / lpf, look_s_b2 / lpf
        rows[name] = dict(r1=r1, r2=r2, lpf=lpf, l1=l1, w2=w2, s=s)
        P(f"  {name} | {s['fragments']} | {lpf:.3f} | {s['lookups_per_base']:.4f} | "
          f"{100 * s['skipped_share_of_new_minimizers']:.2f} | {100 * s['shares_of_clean_kmers']['repeat_shortcut']:.2f} | "
          f"{s['cells_probed_per_lookup']['mean']:.4f} | {l1:.4f} | {w2:.4f} | {r1 / 1e6:.3f} M | {r2 / 1e6:.3f} M | "
          f"{r1 * s['bases_per_fragment'] / 1e6:.1f} | {'BURST 1' if r1 >= r2 else 'BURST 2'}")

    hdr = ("run", "frags", "lookups/frag", "lk/base", "skip%new", "rep%", "cells/lk", "lines/lk B1", "win/lk B2",
           "fragments/s B1", "fragments/s B2", "Mbases/s B1", "choice")
    P("== 2a. Main index: lookups, lines and the ENGINE rates they imply (statistics: model; rates: PREDICTION, working set extrapolated) ==")
    P("  engine rate = DDR4 lookups only, four channels, host path excluded, engine clock 250 MHz assumed")
    P("  " + " | ".join(hdr))
    for n, s in main_runs.items():
        per_run(n, s)
    P("")
    P("== 2b. Small index (Viral): the same, rates DERIVED from the measured 256 MiB rate (the 0.155 GiB slice is inside the measured working sets) ==")
    P("  " + " | ".join(hdr))
    for n, s in small_runs.items():
        per_run(n, s)
    P("  arithmetic: lookups/s B1 = 321.6 M lines/s / lines per lookup; B2 = 4 x requests/s per channel / windows per lookup;")
    P("  fragments/s = lookups/s / lookups per fragment; Mbases/s = fragments/s x bases per fragment (fragment = a pair: pairs/s; or one mate in the _se runs: reads/s).")
    P("  CAVEAT to every engine rate above (derived): they leave out the DDR4 traffic of the reads and CALL records themselves, which resident mode (or a host path that")
    P("  writes the reads into DDR4) puts on the lookup channels. Per pair the mean padded fragment + its 16 B CALL record are read / written as 64 B lines, sequentially:")
    for name in ("hmp_mock_main", "zymo_mock_main"):
        if name in rows:
            r = rows[name]
            ts = traffic_share(r["s"]["fragment_bytes_10_1"]["mean_padded_bytes"], r["lpf"], r["l1"])
            P(f"    {name}: ({r['s']['fragment_bytes_10_1']['mean_padded_bytes']:.2f} + {CALL_BYTES}) B / 64 = {ts['seq_lines']:.3f} sequential lines per pair beside {r['lpf']:.3f} x {r['l1']:.4f} = {ts['rand_lines']:.3f} random lookup lines;")
            P(f"      a sequential line at {SEQ_GBPS / 1e9:.3f} GB/s (hbm_sweep figure 6, silicon: LINEAR BURST 16/64, P0 alone, ws_log2 28; reads only) takes 64 B / {SEQ_GBPS / 1e9:.3f} GB/s = {ts['t_seq']:.3f} ns,")
            P(f"      a random one 1 / 80.41 M = {ts['t_rand']:.3f} ns (figure 1): if the two simply add, channel time grows by {ts['seq_lines']:.3f} x {ts['t_seq']:.3f} / ({ts['rand_lines']:.3f} x {ts['t_rand']:.3f}) = {100 * ts['share']:.1f} %;")
            P(f"      the same lines priced as random ones would be {ts['seq_lines']:.3f} / {ts['rand_lines']:.3f} = {100 * ts['share_if_random']:.1f} %.")
    P("  ESTIMATE, not a result (derived): figure 6 is read-only traffic of one stream and takes no account of the 16 B record writes or of read/write turnaround, so it is")
    P("  neither a strict lower nor a strict upper bound; the sequential price is the favourable one for the added lines and the random price (the second figure above) the unfavourable one.")
    P("  The headline engine rates are not changed by it; `OTHER_LINES` (MEASUREMENT.md) measures it on silicon.")
    P("")
    all_b1 = all(r["r1"] >= r["r2"] for r in rows.values())
    P("== 3. Choice of burst ==")
    P(f"  BURST 1 is predicted faster than BURST 2 on every run: {all_b1}")
    P("  BURST 1 is measured; BURST 2 is an interpolation. Main index: a lookup touches 1.025-1.030 lines and 1.003-1.004 windows, so a 128 B request")
    P("  saves almost no requests (the requests per lookup are about the same) and costs 1.58x the request time of a 64 B one. Small index: B2 needs 1.044-1.045")
    P("  windows against 1.311-1.316 lines per lookup (fewer requests, 0.79x) but each costs 1.58x, so B1 is still faster (fragments/s columns above).")
    P("  Choice: BURST 1 (the measured rate; arch.md 11).")
    P("")
    P("== 4. Contexts: in-flight lookups (a PROPOSAL for Gate 1; the arithmetic is derived) ==")
    P(f"  hbm_sweep's rule: {CONTEXTS_PER_CHANNEL} requests in flight per channel (silicon) = {CHANNELS * CONTEXTS_PER_CHANNEL} over the four channels (derived: 4 x 24); 24 gives 5.079 GB/s = 98.7 % of the plateau.")
    P("  Lookups go to the four local ports P0-P3, one engine per channel, never through the crossbar port P4 (hbm_sweep README, Sizing rule item 4).")
    P("  A lookup's channel is chosen by its hash, so n lookups in flight put X ~ Binomial(n, 1/4) on a channel (mean n/4, sd sqrt(n x 3/16)).")
    P("  Interpolation (derived): figure 1 (figures.md:19-41, silicon, P0 alone RAND B1 ws_log2 28 NID 1) is measured at K = 1, 2, 4, 8, 16, 24, 32, ...; the rows around the means (figures.md:28-31) are")
    P("  K 8 -> 2.641, K 16 -> 4.379, K 24 -> 5.079, K 32 -> 5.146 GB/s. x in flight is read off the straight line between the two bracketing rows, e.g. x = 20: 4.379 + (5.079 - 4.379) x (20 - 16) / (24 - 16) =")
    P(f"  {curve_gbps(20):.3f} GB/s; x = 28: 5.079 + (5.146 - 5.079) x (28 - 24) / (32 - 24) = {curve_gbps(28):.4f} GB/s; x >= 32: 5.146. Expected fraction = sum_x P(X = x) x curve(x) / 5.146. The curve between rows is not measured (prediction).")
    P("  n | mean | sd | P(channel < 24 in flight) | P(channel < 16) | expected fraction of the 5.146 GB/s plateau (figure 1 curve, linear interpolation; prediction)")
    for n in (96, 128, 160, 192):
        P(f"  {n} | {n / 4:.1f} | {math.sqrt(n * 3 / 16):.2f} | {100 * binom_below(n, 0.25, 24):.1f} % | {100 * binom_below(n, 0.25, 16):.2f} % | {100 * expected_fraction(n):.1f} %")
    P("  PROPOSAL: per-channel request queues with back-pressure, fed from a shared pool of fragment slots that issues lookups ahead (the lookups of one fragment")
    P("  are independent of each other; only the replay of the taxa is in order), sized for 128 lookups in flight (mean 32 per channel). Gate 1 decides (arch.md section 12).")
    P("")
    P("== 5. T_MAX (Decision 5): smallest of 4 / 8 / 16 / 32 with <= 0.1 % of fragments escalated on every run ==")
    P("  run | distinct taxa mean / p99 / p99.9 / max | escalated (> T) at T = 4 / 8 / 16 / 32")
    esc = {}
    for name, s in runs.items():
        d = s["distinct_taxa_per_fragment"]
        e = s["escalated_fraction"]
        esc[name] = e
        P(f"  {name} | {d['mean']:.3f} / {d['p99']:.0f} / {d['p99.9']:.0f} / {d['max']:.0f} | "
          + " / ".join(f"{100 * e[str(t)]:.4f} %" for t in T_CANDIDATES))
    t_max = select_t_max(esc)
    P(f"  T_MAX = {t_max if t_max else 'NONE of 4 / 8 / 16 / 32 meets the limit'}   (derived: smallest T with escalated fraction <= 0.1 % = 0.001 on all {len(runs)} runs)")
    P("")
    P("== 6. Vote engines at 250 MHz (assumed engine clock) ==")
    P("  cycle model (assumption, labelled): per fragment 2 cycles if it has <= 1 distinct taxon, else 4 + distinct x (deepest taxon depth + 1)")
    P("  (one tree node per cycle on each taxon's path to the root, 4 cycles of fixed overhead); an upper bound on the path walks.")
    P("  run | vote cycles/frag | engine fragments/s B1 | engines = ceil(fragments/s x cycles / 250 MHz)")
    for name, r in rows.items():
        vc = r["s"]["vote_cycles_per_fragment"]["mean"]
        P(f"  {name} | {vc:.2f} | {r['r1'] / 1e6:.3f} M | {vote_engines(r['r1'], vc)}")
    P("")
    P("== 7. Host path: engine rate against end-to-end rate ==")
    P("  Units: GB = 10^9 bytes throughout, as in cores/lz4/README.md (lz4's GB/s are bytes / seconds / 1e9: sw/xdma_rate.py:48, sw/lz4_run.py:207-208), not GiB.")
    P("  Engine rate = what the four DDR4 channels sustain for lookups (PREDICTION, section 2). End-to-end rate = host path included.")
    P("  kmer's own host path is UNMEASURED. The only measured host-path figures in the lab are lz4's (cores/lz4/README.md:75-80, silicon, lz4's shell,")
    P("  PCIe Gen3 x8, XDMA memory-mapped to DDR4, one queue each way): host-to-card 5.1-5.8 GB/s and card-to-host 1.7 GB/s measured, and the 1.16-1.19 GB/s of a whole")
    P("  round trip (host -> DDR4 -> 64 engines -> DDR4 -> host, silicon), which is bound by the 1.7 GB/s card-to-host rate and by reading whole 68 KiB output slots back.")
    P("  The round trip does NOT apply to kmer, whose traffic is almost all host-to-card (4-bit reads in, a 16 B CALL record out per fragment). The applicable bounds:")
    P("    reads in: lz4's host-to-card rate 5.1-5.8 GB/s / bytes per fragment;  CALL records out: lz4's card-to-host rate 1.7 GB/s / 16 B = 106.25 M fragments/s.")
    P("  End-to-end rate expected (PREDICTION from another core's silicon host-path rates): between min(engine, H2C 5.1 GB/s bound, C2H bound) and min(engine, H2C 5.8 GB/s bound, C2H bound).")
    P("  run | bytes/frag | engine fragments/s | H2C bound 5.1 / 5.8 GB/s | CALL out at engine rate GB/s (limit 1.7) | expected end-to-end rate | binds")
    for name, r in rows.items():
        b = r["s"]["fragment_bytes_10_1"]["mean_padded_bytes"]
        hb = host_bounds(r["r1"], b)
        P(f"  {name} | {b:.2f} | {r['r1'] / 1e6:.2f} M | {hb['h2c_lo'] / 1e6:.2f} M / {hb['h2c_hi'] / 1e6:.2f} M | {r['r1'] * CALL_BYTES / 1e9:.2f} | "
          f"{hb['lo'] / 1e6:.2f} - {hb['hi'] / 1e6:.2f} M | {hb['binds']}")
    P("  (1.16-1.19 GB/s is kept only as the named non-applicable reference: at 112 B per pair it would carry 10.4 M pairs/s, which is lz4's output-slot readback, not kmer's reads.)")
    P("  Resident-read mode (reads held in the spare DDR4 of each channel, 294,966,208 B, runs_main.txt): the engine rate can be measured on silicon without the host path")
    P("  in the loop; only the one-time load of the reads crosses the host path. Each resident fragment also needs its 16 B CALL record on the card (derived):")
    P("  pairs per channel = floor(spare / (mean padded fragment bytes + 16)); without the records (the figure runs_main.txt gave before it counted them) = floor(spare / mean padded bytes):")
    for name in ("hmp_mock_main", "zymo_mock_main"):
        if name in rows:
            b = rows[name]["s"]["fragment_bytes_10_1"]["mean_padded_bytes"]
            P(f"    {name}: floor({SPARE_BYTES_MAIN} / ({b:.2f} + {CALL_BYTES})) = {resident_pairs_per_channel(SPARE_BYTES_MAIN, b)} per channel with the records"
              f" (floor({SPARE_BYTES_MAIN} / {b:.2f}) = {resident_pairs_per_channel(SPARE_BYTES_MAIN, b, 0)} without them; four channels: {4 * resident_pairs_per_channel(SPARE_BYTES_MAIN, b)} with)")
    if "hmp_mock_main" in rows:
        b = rows["hmp_mock_main"]["s"]["fragment_bytes_10_1"]["mean_padded_bytes"]
        need = 2_000_000 * (b + CALL_BYTES)
        P(f"  The first 8,000,000 hmp_mock pairs fit resident: 2,000,000 per channel x ({b:.0f} + {CALL_BYTES}) B = {need:,.0f} B {'<=' if need <= SPARE_BYTES_MAIN else '>'} {SPARE_BYTES_MAIN:,} B spare (derived; the 1 M-cut mean applied to the 8 M cut).")
    P("")
    P("== 8. End-to-end data check of channels 1 and 2 (hbm_sweep README line 6) ==")
    P("  hbm_sweep's finding is single-bit READ-side flips with the stored image intact (README: 'with the stored data intact'). So:")
    P("  (a) a whole-table readback of the four slices after loading and after each run (per-slice sha256 against sparse_image on the host) proves the STORED table;")
    P("      it does not see transient read flips of a lookup.")
    P("  (b) comparing every measured run's CALL records (and TRACE on the vector sets) with the model guards the correctness of the reported calls, not of every read:")
    P("      a flip in a non-matching cell, or one that does not move the vote, changes no CALL.")
    chk = SLICE_LINES_MAIN * CHECK_VALUE_BYTES
    left = SPARE_BYTES_MAIN - chk
    hb = rows["hmp_mock_main"]["s"]["fragment_bytes_10_1"]["mean_padded_bytes"] if "hmp_mock_main" in rows else 112.0
    P(f"  (c) hbm_sweep's other option (README, Sizing rule item 6) is a check value per table line: one 4-byte value per 64 B line = {SLICE_LINES_MAIN:,} lines x 4 B = {chk:,} B per")
    P(f"      channel against {SPARE_BYTES_MAIN:,} B spare (runs_main.txt), leaving {left:,} B = floor({left} / ({hb:.0f} + {CALL_BYTES})) = {int(left // (hb + CALL_BYTES)):,} hmp_mock pairs with their records")
    P("      per channel (derived): option (c) CANNOT coexist with the 8,000,000-pair resident batch (2,000,000 per channel); the choice is left to Gate 1 (arch.md section 12 item 14).")
    P("  The build uses the hbm_sweep termination policy (launch_build.sh <name> dqterm).")
    P("")
    with open(a.out, "w") as f:
        f.write("\n".join(L) + "\n")
    print("\n".join(L))
    return 0


if __name__ == "__main__":
    sys.exit(main())
