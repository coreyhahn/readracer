#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""The published figures, computed from the committed CSVs (MEASUREMENT.md, "How a figure is formed").

    km_report.py                    write figures.csv and figures.md of both reports: evidence/gate2/figures (sessions P4 and P5) and
                                    evidence/gate3/figures (session P6, P4 beside it)
    km_report.py --check            recompute both, compare with the committed files, and look for the quoted figures of README_FIGURES in the
                                    core's README.md and the repository's; write nothing
    km_report.py --session DIR ... [--cpu DIR] [--out DIR] [--beside DIR] [--bringup DIR] [--first-use FILE]     one report

Exit 0: written, or "FIGURES OK". 1: --check found a difference (named). 2: an input may not be published (REFUSED, nothing
written). A figure is the median, with minimum and maximum, of exactly three timed passes of one measurement session, or of
the three repetitions of one CPU baseline run. The output pass (TRACE on) enters no median. One bad row refuses its whole
session or baseline run: a figure is never a selection. One exception, from MEASUREMENT.md, "Quiet host": a configuration with a valid pass
that was not on a quiet host keeps all three passes and is labelled provisional, and it is refused in the comparison with the CPU.
`quiet` is taken as each row recorded it, by the rule of its day (ruling K-32 is for later runs). Sessions are never mixed: every figure
names the one it is from, and an earlier session (--beside) is only printed in rows of its own. What fed the engine is read from the passes' transfer stamps, the preparation time from session.json.
Standard library only; no card is touched."""
import argparse
import csv
import io
import json
import math
import re
import sys
from collections import namedtuple
from pathlib import Path
from statistics import median

GATE2 = Path(__file__).resolve().parents[1] / "evidence" / "gate2"
GATE3 = GATE2.with_name("gate3")
P4, P5, P6 = (GATE2 / "t14" / d for d in ("2026-12-23_p4_main", "2026-12-23_p5_small", "2026-12-25_p6_main_1m"))
CPU = GATE2 / "t16" / "2026-12-23_cpu_baseline_paused"
Report = namedtuple("Report", "sessions out title beside bringup first_use", defaults=(None, None, None))
REPORTS = [Report([P4, P5], GATE2 / "figures", "kmer Gate 2 figures"),
           Report([P6], GATE3 / "figures", "kmer Gate 3 figures", P4, GATE3 / "feed" / "3_1m_on", GATE3 / "prep" / "first_use.txt")]
CSV_NAME, MD_NAME = "figures.csv", "figures.md"

BUDGET = 321.6e6            # random 64 B lines/s over four channels: hbm_sweep, silicon (docs/arch.md section 11)
HOST_THREADS = 32           # the published host thread count (PLAN_GATE2.md O4)
MAX_LOAD = 4.0              # quiet host, ruling K-26
CPU_THREADS = [1, 8, 16, 32, 48]
# The engine's rate with input always there, fragments/s (sim, 250 MHz assumed; evidence/gate2/t12b/regress2 and single_end)
SIM_RATE = {("hmp_mock", "1"): 49.79e6, ("zymo_mock", "1"): 33.29e6, ("hmp_mock", "0"): 99.76e6, ("zymo_mock", "0"): 67.99e6}
HEADLINE = {"read_set": "hmp_mock", "cut": "first_8000000", "paired": "1"}      # the cut the CPU baseline ran, main index

COLUMNS = ["figure", "unit", "n", "median", "min", "max", "passes", "label", "read_set", "cut", "paired", "index", "hash_k2d_sha256",
           "engine_count", "lookups_in_flight", "clock_mhz", "host_threads", "host_path", "session", "bitstream_sha256",
           "programmed_utc", "note"]

# one programming, one bitstream, one table, one boot: the same in every row of a session
SAME_SESSION = ["session_id", "card", "bitstream_sha256", "programmed_utc", "boot_id", "git", "f_eng_hz", "vote_engines",
                "lookups_in_flight", "index", "hash_k2d_sha256", "load_s"]
# deterministic in the reads and the table: the same in every pass of a configuration
SAME_CONFIG = ["read_set", "cut", "reads_sha256", "paired", "fragments", "bases", "escalated", "batches", "io_threads", "comparable", "chunk", "ring_cut",
               *(f"{n}_c{c}" for n in ("lookups", "lines") for c in range(4))]
# what every row must read for its session to be published; `quiet` 0 makes its configuration provisional (read_session)
REQUIRED = {"label": "silicon", "mode": "stream", "valid": "1", "failed_checks": "", "reader": "fast", "readback_ok": "1",
            "call_mismatches": "0", "overrun": "0", "malformed": "0", "kernel_lines": "0", "host_threads": str(HOST_THREADS),
            "nice": "19", "calib_before": "0xf", "calib_after": "0xf"}


PREPARED = {"twice": "the table read twice (layout, sha256)", "full": "layout and sha256 in one pass on threads",
            "cached": "taken from the cache of an earlier full preparation of the same files; sha256 of the files not included",
            "verified": "made anew in one pass on threads, equal to the cache's"}


class Refused(Exception):
    """An input that MEASUREMENT.md does not allow a published figure to rest on."""


def need(ok, where, what):
    if not ok:
        raise Refused(f"{where}: {what}")


def read_rows(path):
    try:
        with open(path, newline="") as f:
            rows = list(csv.DictReader(f))
    except OSError as e:
        raise Refused(f"{path}: {e.strerror}") from e
    need(rows, path, "no rows")
    return rows


def num(s):
    return format(s, ".10g")


# ---------------------------------------------------------------- the card's sessions

def read_feed(path, row):
    """How the input of one timed pass reached the card, from km_host's stamps: when the first transfer was complete, how many of the
    later batches lay packed before the last transfer of the batch before them had ended, and the rate between the first and the
    last transfer completion of a batch, summed over the batches."""
    try:
        s = json.loads(path.read_text())
        t0, transfers, packed = s["t0_ns"], s["transfers"], [b["packed_ns"] for b in s["batches"]]
        same = (s["n_frags"] == int(row["fragments"]) and len(packed) == int(row["batches"])
                and abs((s["t1_ns"] - t0) / 1e9 - float(row["e2e_s"])) < 1e-6)
        of = [[t for t in transfers if t["batch"] == b] for b in range(len(packed))]
        need(same and all(of), path, "the stamps are not this pass's")
    except (OSError, ValueError, KeyError, TypeError) as e:
        raise Refused(f"{path}: no readable stamps: {type(e).__name__}: {e}") from e
    ends = [(ts[0]["t_ns"], ts[-1]["t_ns"]) for ts in of]
    return {"first_s": (transfers[0]["t_ns"] - t0) / 1e9, "later": len(of) - 1,
            "ready": sum(p < end for p, (_, end) in zip(packed[1:], ends)), "bytes": sum(t["bytes"] for t in transfers),
            "moved": sum(t["bytes"] for ts in of for t in ts[1:]), "moved_s": sum(b - a for a, b in ends) / 1e9}

def read_session(d):
    """The configurations of one measurement session, {run_id: {"1", "2", "3"[, "output"]: row}}, or Refused."""
    d = Path(d)
    rows = read_rows(d / "runs.csv")
    try:
        rec = json.loads((d / "session.json").read_text())
    except (OSError, ValueError) as e:
        raise Refused(f"{d}/session.json: {e}") from e
    for k, want in (("command", "measure"), ("label", "silicon"), ("valid", 1), ("closed", True), ("failed_checks", []), ("rows", len(rows))):
        need(rec.get(k) == want, d.name, f"session.json {k} is {rec.get(k)!r}, not {want!r}")
    need(rec.get("steps_done") and rec["steps_done"] == rec.get("steps_planned"), d.name, "the session's steps_done are not its steps_planned")
    for k in ("session_id", "bitstream_sha256", "programmed_utc"):
        need(all(r[k] == rec[k] for r in rows), d.name, f"a row's {k} is not the session's")
    for k in SAME_SESSION:
        need(len({r[k] for r in rows}) == 1, d.name, f"rows with different {k}")

    runs = {}
    for r in rows:
        where = f"{d.name} {r['run_id']} pass {r['pass']}"
        for k, want in REQUIRED.items():
            need(r[k] == want, where, f"{k} is {r[k]!r}, not {want!r}")
        need(r["quiet"] in ("0", "1"), where, f"quiet is {r['quiet']!r}, not '1' or '0'")
        need(r["quiet"] == "0" or float(r["loadavg_before"]) <= MAX_LOAD, where, f"loadavg_before {r['loadavg_before']} > {MAX_LOAD}")
        need(float(r["max_heartbeat_gap_s"]) <= 1, where, f"max_heartbeat_gap_s {r['max_heartbeat_gap_s']} > 1")
        need(abs(float(r["f_eng_hz"]) / 250e6 - 1) <= 0.01, where, f"f_eng_hz {r['f_eng_hz']} outside 1 % of 250 MHz")
        out = r["pass"] == "output"
        need(r["trace"] == str(int(out)), where, f"trace is {r['trace']!r}")
        if out:
            need(r["output_ok"] == "1", where, "output_ok is not 1: the output pass was not shown equal to the oracle's")
        else:
            for k, n in (("e2e_seq_per_s", "fragments"), ("e2e_bases_per_s", "bases")):
                need(r[k] and math.isclose(float(r[k]), int(r[n]) / float(r["e2e_s"]), rel_tol=1e-9), where, f"{k} is not {n} / e2e_s")
        passes = runs.setdefault(r["run_id"], {})
        need(r["pass"] not in passes, where, "this pass is there twice")
        passes[r["pass"]] = r
    for run, passes in runs.items():
        need(set(passes) - {"output"} == {"1", "2", "3"}, f"{d.name} {run}", f"needs pass 1, 2 and 3, has {sorted(passes)}")
        for k in SAME_CONFIG:
            need(len({r.get(k) for r in passes.values()}) == 1, f"{d.name} {run}", f"passes with different {k}")
    need(sum("output" in p for p in runs.values()) == 1, d.name, "needs exactly one output pass")
    try:
        load = rec["steps"]["load_readbacks"][0]["load"]
        prepare_s = float(load["prepare_s"])
    except (KeyError, IndexError, TypeError, ValueError) as e:
        raise Refused(f"{d}/session.json: no preparation time of the table load: {type(e).__name__}") from e
    for run, passes in runs.items():
        for p in "123":
            passes[p]["prepare_s"], passes[p]["feed"] = prepare_s, read_feed(d / "rows" / f"{run}_p{p}.stamps.json", passes[p])
            passes[p]["side"] = d / "rows" / f"{run}_p{p}.json"
            passes[p]["prepared"] = load.get("prepared", "twice")       # until 2026-12-24 the loader read the table twice
    return runs


def read_host(row):
    """(start, exit, whole) seconds of the pass's km_host process, as the session saw it: before t0, after t1, and all of it."""
    try:
        side, st = (json.loads(f.read_text()) for f in (row["side"], row["side"].with_suffix(".stamps.json")))
        a, b, c, d = side["t_start_ns"], st["t0_ns"], st["t1_ns"], side["t_stop_ns"]
    except (OSError, ValueError, KeyError) as e:
        raise Refused(f"{row['side']}: no start and exit of km_host: {type(e).__name__}: {e}") from e
    need(a <= b <= c <= d, row["side"], "km_host's times are not in order")
    return (b - a) / 1e9, (d - c) / 1e9, (d - a) / 1e9


def feed_text(feeds, need_rate):
    """What the stamps of the timed passes say of the feed, and whether parsing or packing ever held a batch up after the first."""
    ready, later = (sum(f[k] for f in feeds) for k in ("ready", "later"))
    first, rate = ([f(x) for x in feeds] for f in (lambda x: x["first_s"] * 1e3, lambda x: x["moved"] / x["moved_s"] / 1e9))
    return ("its transfer to the card" if ready >= 0.95 * later else "parsing and transfer",
            f"stamps of the three passes: {ready} of {later} later batches lay packed before the last transfer of the batch before them had "
            f"ended; the first transfer was complete {min(first):.1f}-{max(first):.1f} ms after t0; within a batch the input moved at "
            f"{min(rate):.2f}-{max(rate):.2f} GB/s, against about {need_rate / 1e9:.1f} GB/s for the engine's simulated rate")


def bound(starve, stall, budget, feed=("not read", "no stamps")):
    """What the counters show to have limited the engine window. They have no vote-engine or probe-idle count. feed: feed_text()."""
    s, o, b = median(starve), median(stall), median(budget)
    seen = f"IN_STARVE {s:.1%}, OUT_STALL {o:.1%} of the window, lines at {b:.1%} of the budget (medians)"
    if b >= 0.9 and s + o <= 0.05:
        return f"memory: {seen}; input and output hardly ever waited"
    if s >= 0.25 and s > o:
        return (f"host input, {feed[0]}: {seen}; the engine stood ready without input for that share; {feed[1]}. "
                "No counter separates memory from votes in the other cycles")
    if o >= 0.25:
        return f"output to the host: {seen}; the CSV does not separate memory from votes in the other cycles"
    return f"not shown: {seen}; no counter separates memory from votes"


def not_quiet(rows):
    """'' when every row was taken on a quiet host, else what makes the figures of these rows provisional."""
    bad = [r["pass"] for r in rows if r["quiet"] != "1"]
    if not bad:
        return ""
    why = "" if any(float(r["loadavg_before"]) > MAX_LOAD for r in rows if r["quiet"] != "1") else ", another process was busy"
    return f"PROVISIONAL: pass {' and '.join(bad)} not on a quiet host{why} (load before {' / '.join(r['loadavg_before'] for r in rows)})"


def config_figures(run, passes):
    r0 = passes["1"]
    timed = [passes[p] for p in "123"]
    n, bases = int(r0["fragments"]), int(r0["bases"])
    unit = "pairs/s" if r0["paired"] == "1" else "reads/s (single-end)"
    lookups, lines = ([int(r0[f"{k}_c{c}"]) for c in range(4)] for k in ("lookups", "lines"))
    cyc = [int(r["eng_cyc"]) for r in timed]
    eng_s = [c / float(r["f_eng_hz"]) for c, r in zip(cyc, timed)]
    e2e_s = [float(r["e2e_s"]) for r in timed]
    starve, stall = ([int(r[k]) / c for r, c in zip(timed, cyc)] for k in ("in_starve", "out_stall"))
    lines_rate = [sum(lines) / t for t in eng_s]
    share = [x / BUDGET for x in lines_rate]
    common = {k: r0[k] for k in ("read_set", "cut", "paired", "index", "hash_k2d_sha256", "lookups_in_flight", "host_threads",
                                 "bitstream_sha256", "programmed_utc")}
    common.update(engine_count=r0["vote_engines"], clock_mhz=f"{float(r0['f_eng_hz']) / 1e6:.6f}", session=r0["session_id"])
    inc, exc = "included", "excluded from the clock; the host feeds the engine during it"
    window = "streamed passes, N / (sum of ENG_CYC / f_eng); not the resident engine rate of MEASUREMENT figure 2"
    out = []
    fixed = ("lookups_per_fragment", "lines_per_lookup", "escalated_fraction", "load_s", "prepare_s")       # no pass's speed is in these

    def add(name, unit, values, host_path, label="silicon", note=""):
        prov = "" if name.startswith(fixed) else not_quiet([passes["output"]] if name == "trace_e2e_s" else timed)
        if prov:
            label, note = label + ", provisional", "; ".join(x for x in (prov, note) if x)
        out.append({**common, "figure": f"{run}.{name}", "unit": unit, "values": values, "label": label, "host_path": host_path, "note": note})
    add("e2e_rate", unit, [n / t for t in e2e_s], inc)
    add("e2e_bases_rate", "bases/s", [bases / t for t in e2e_s], inc)
    add("engine_window_rate", unit, [n / t for t in eng_s], exc, note=window)
    add("engine_window_bases_rate", "bases/s", [bases / t for t in eng_s], exc, note=window)
    add("engine_time_share", "fraction", [a / b for a, b in zip(eng_s, e2e_s)], inc, "derived", "engine window / end-to-end time")
    add("in_starve_fraction", "fraction", starve, exc, note="IN_STARVE / ENG_CYC: engine ready, no input")
    add("out_stall_fraction", "fraction", stall, exc, note="OUT_STALL / ENG_CYC: output ready, not accepted")
    add("lookups_per_fragment", "lookups", [sum(lookups) / n], exc, note="the same count in every pass, equal to the model's")
    for c in range(4):
        add(f"lines_per_lookup_c{c}", "lines", [lines[c] / lookups[c]], exc, note="the same count in every pass, equal to the model's")
    add("lines_rate", "lines/s", lines_rate, exc, note="sum of LINES[c] / engine window")
    add("lines_rate_vs_budget", "fraction", share, exc, "derived", "over hbm_sweep's 321.6 M random 64 B lines/s (silicon)")
    add("escalated_fraction", "fraction", [int(r0["escalated"]) / n], exc, note=f"{r0['escalated']} fragments")
    feeds = [r["feed"] for r in timed]
    rate = SIM_RATE.get((r0["read_set"], r0["paired"]), 0) * feeds[0]["bytes"] / n
    add("bound", "text", [], exc, "derived", bound(starve, stall, share, feed_text(feeds, rate)))
    add("load_s", "s", [float(r0["load_s"])], "host to card; in no rate", note="one load per session")
    add("prepare_s", "s", [r0["prepare_s"]], "host only; in no rate and not in load_s", "lab",
        note=f"before the load: {PREPARED[r0['prepared']]}; one per session")
    add("cold_s", "s", [r0["prepare_s"] + float(r0["load_s"]) + t for t in e2e_s], "preparation, load and end-to-end time", "derived",
        "a cold run, without the host tool's start-up, the programming and the readback check" +
        "; NOT the first run on an index: its preparation was kept from an earlier one" * (r0["prepared"] == "cached"))
    add("readback_s", "s", [float(r["readback_s"]) for r in timed], "card to host; in no rate", note="whole table, after each timed pass")
    if "output" in passes:
        add("trace_e2e_s", "s", [float(passes["output"]["e2e_s"])], inc,
            note="output pass: TRACE on, all five columns written to /dev/shm, one pass, no rate, not a median")
    return out


# ---------------------------------------------------------------- the CPU baseline

def read_cpu(d):
    """({threads: [three rows]}, {reads, hash, oracle}) of one CPU baseline run, or Refused."""
    d = Path(d)
    by = {}
    for r in read_rows(d / "runs.csv"):
        where = f"{d.name} threads {r['threads']} rep {r['rep']}"
        for k, want in (("quiet", "yes"), ("frozen", "no"), ("nice", "19"), ("db_in_page_cache", "yes")):
            need(r[k] == want, where, f"{k} is {r[k]!r}, not {want!r}: no denominator of a published comparison")
        need(float(r["loadavg_before"]) <= MAX_LOAD, where, f"loadavg_before {r['loadavg_before']} > {MAX_LOAD}")
        need(float(r["max_heartbeat_gap_s"]) <= 1, where, f"max_heartbeat_gap_s {r['max_heartbeat_gap_s']} > 1")
        by.setdefault(int(r["threads"]), []).append(r)
    need(sorted(by) == CPU_THREADS, d.name, f"thread counts {sorted(by)}, not {CPU_THREADS}")
    for t, rows in by.items():
        need(sorted(r["rep"] for r in rows) == ["1", "2", "3"], d.name, f"threads {t}: rep {[r['rep'] for r in rows]}, not 1, 2, 3")
    need(len({r["sequences"] for rows in by.values() for r in rows}) == 1, d.name, "rows with different sequences")
    try:
        host, cuts, oracle = ((d / f).read_text() for f in ("host.txt", "read_cuts.sha256", "oracle.txt"))
    except OSError as e:
        raise Refused(f"{e.filename}: {e.strerror}") from e
    h = re.search(r"^([0-9a-f]{64})\s+\S*hash\.k2d$", host, re.M)
    need(h, d.name, "host.txt names no hash.k2d sha256")
    return by, {"reads": " ".join(x.split()[0] for x in cuts.splitlines() if x.strip()), "hash": h[1], "oracle": oracle.strip()}


def read_first_use(path):
    """{what: [whole-process seconds]} of evidence/gate3/prep/first_use.txt: the loader's preparation with everything around it, no DMA."""
    try:
        text = path.read_text()
    except OSError as e:
        raise Refused(f"{path}: {e.strerror}") from e
    got = {}
    for what, i, t in re.findall(r"^(no cache|first use|second use|third use), (\d)\s+whole process\s+([\d.]+) s", text, re.M):
        got.setdefault(what, {})[i] = float(t)
    need(set(got) == {"no cache", "first use", "second use", "third use"} and all(set(v) == {"1", "2", "3"} for v in got.values()),
         path.name, "first_use needs three runs each without a cache and of the first, second and third use")
    return {"no_cache": list(got["no cache"].values()), "first_with_cache": list(got["first use"].values()),
            "later": [*got["second use"].values(), *got["third use"].values()]}


def cpu_figures(d, card, extra=False, first_use=None):
    """The CPU curve and the ratios. `card` is every (run_id, passes) of the card's sessions. extra: also the ratio with the slowest CPU
    repetition as fast as the fastest. first_use: the log the cold runs are added up from."""
    by, ident = read_cpu(d)
    match = [(run, p) for run, p in card if all(p["1"][k] == v for k, v in HEADLINE.items()) and p["1"]["index"].startswith("main")]
    need(len(match) == 1, "CPU comparison", f"{len(match)} card configurations of hmp_mock 8 M paired on the main index, needs one")
    run, passes = match[0]
    r0 = passes["1"]
    need(r0["reads_sha256"] == ident["reads"], "CPU comparison", "the card and the CPU classified different reads (sha256)")
    need(r0["hash_k2d_sha256"] == ident["hash"], "CPU comparison", "the card and the CPU used another index (hash.k2d sha256)")
    need(all(passes[p]["quiet"] == "1" for p in "123"), "CPU comparison", f"{run}: quiet is not 1 in every pass: no published ratio")
    need(r0["comparable"] == "1", "CPU comparison", "the card's rows have comparable = 0")
    need(by[1][0]["sequences"] == r0["fragments"], "CPU comparison", "sequences differ from the card's fragments")

    common = {k: r0[k] for k in ("read_set", "cut", "paired", "index", "hash_k2d_sha256")}
    blank = dict(engine_count="none (CPU)", lookups_in_flight="", clock_mhz="CPU, not fixed", session=Path(d).name,
                 bitstream_sha256="none (CPU)", programmed_utc="none (CPU)", host_path="included")
    out, rates = [], {}
    for t in CPU_THREADS:
        rows = sorted(by[t], key=lambda r: r["rep"])
        load = "/".join(r["loadavg_before"] for r in rows)
        note = f"Kraken 2, sequences / oracle_s, database load excluded; load before {load}, nice 19"
        if t == 48:
            note += "; bias: no CPU idle, a competing thread costs about 2 % (derived; at most 8.2 % at load 4), in the card's favour"
        rates[t] = [int(r["sequences"]) / float(r["oracle_s"]) for r in rows]
        base = {**common, **blank, "host_threads": str(t), "label": "lab"}
        out.append({**base, "figure": f"cpu.t{t}.rate", "unit": "pairs/s", "values": rates[t], "note": note})
        out.append({**base, "figure": f"cpu.t{t}.bases_rate", "unit": "bases/s", "note": note,
                    "values": [float(r["mbp"]) * 1e6 / float(r["oracle_s"]) for r in rows]})
        out.append({**base, "figure": f"cpu.t{t}.wall_s", "unit": "s", "values": [float(r["wall_s"]) for r in rows],
                    "note": "whole process, database load from the page cache included"})

    card_rate = [int(r0["fragments"]) / float(passes[p]["e2e_s"]) for p in "123"]
    ref = config_figures(run, passes)[0]                    # e2e_rate: its identity is the ratio's
    best = max(CPU_THREADS, key=lambda t: median(rates[t]))
    for name, t in (("best", best), ("48", 48)):
        c = rates[t]
        out.append({**ref, "figure": f"ratio.card_vs_cpu_{name}", "unit": "ratio", "label": "derived",
                    "mmm": (median(card_rate) / median(c), min(card_rate) / max(c), max(card_rate) / min(c)), "values": [],
                    "note": f"card end-to-end median / Kraken 2 median at {t} threads; min and max are the extreme quotients of the passes; "
                            "Kraken 2 formats all five output columns, the timed card passes columns 1-4"})
    out.append({**ref, "figure": f"{run}.load_plus_e2e_s", "unit": "s", "label": "derived",
                "values": [float(passes[p]["load_s"]) + float(passes[p]["e2e_s"]) for p in "123"],
                "note": "table load + end-to-end time, not a cold run: the preparation (prepare_s) and the host tool's start-up are left out, as is the readback check"})
    if extra:
        c = [max(rates[best]) if x == min(rates[best]) else x for x in rates[best]]
        out.append({**ref, "figure": "ratio.card_vs_cpu_best_unbiased", "unit": "ratio", "label": "derived", "values": [median(card_rate) / median(c)],
                    "note": f"as ratio.card_vs_cpu_best, with the slowest Kraken 2 repetition at {best} threads taken as fast as the fastest"})
    if extra and "output" in passes and passes["output"]["quiet"] == "1":     # a provisional row is no side of a comparison
        out.append({**ref, "figure": "ratio.trace_vs_cpu_best", "unit": "ratio", "label": "derived",
                    "values": [int(r0["fragments"]) / float(passes["output"]["e2e_s"]) / median(rates[best])],
                    "note": f"output pass, all five columns / Kraken 2 median at {best} threads; one pass, not a median"})
    if first_use:
        load, host = float(r0["load_s"]), list(zip(*(read_host(passes[p]) for p in "123")))
        for name, v, note in zip(("host_start_s", "host_exit_s", "host_whole_s"), host, (
                "km_host from its start to t0 (opening the FASTQ)", "km_host from t1 (last output line) to its exit", "km_host from its start to its exit")):
            out.append({**ref, "figure": f"{run}.{name}", "unit": "s", "values": list(v), "host_path": "host process; start and exit are in no rate", "note": note})
        for what, t in read_first_use(first_use).items():
            out.append({**ref, "figure": f"cold.{what}_s", "unit": "s", "label": "derived, provisional", "values": [x + load + median(host[2]) for x in t],
                        "host_path": "preparation, load and the whole host process",
                        "note": f"whole process of the loader's preparation ({first_use.name}, no DMA, lab, loaded host) + this session's table DMA "
                                f"{load:.3f} s + its median km_host process {median(host[2]):.3f} s; not measured and not in it: the taxonomy and CSR writes "
                                "after the DMA; also without the programming and the readback check"})
    return out, {**ident, "fragments": r0["fragments"]}


# ---------------------------------------------------------------- output

def finish(f):
    v = f.pop("values")
    m = f.pop("mmm", None) or ((median(v), min(v), max(v)) if v else None)
    n = 3 if m and not v else len(v)
    return {**f, "n": str(n) if m else "", "passes": " ".join(map(num, v)), **dict(zip(("median", "min", "max"), map(num, m) if m else ("", "", "")))}


def csv_text(figs):
    s = io.StringIO()
    w = csv.DictWriter(s, COLUMNS, lineterminator="\n")
    w.writeheader()
    w.writerows(figs)
    return s.getvalue()


def table(head, rows):
    return ["| " + " | ".join(head) + " |", "|" + "---|" * len(head), *("| " + " | ".join(r) + " |" for r in rows), ""]


def feed_setting(r):
    """The host software's two settings that changed between the sessions; until 2026-12-24 no row names them."""
    return f"{int(r.get('chunk') or 524_288) >> 10} KiB", "cut there" if r.get("ring_cut") == "1" else "crosses it (two writes)"


def beside_text(card, beside, bringup):
    """The earlier session's end-to-end rates in rows of their own, with what differs."""
    old, L = read_session(beside), ["## Beside the earlier session", ""]
    rows, say = [], []
    for run, passes in card:
        if run not in old:
            continue
        mm = []
        for ps in (old[run], passes):
            r0, v = ps["1"], [int(ps[p]["fragments"]) / float(ps[p]["e2e_s"]) / 1e6 for p in "123"]
            need(all(r0[k] == passes["1"][k] for k in ("reads_sha256", "hash_k2d_sha256", "bitstream_sha256", "host_threads")), beside.name,
                 f"{run}: other reads, index, bitstream or host threads than the session beside it")
            mm.append((median(v), min(v), max(v)))
            rows.append([f"`{r0['read_set']}` {r0['cut']}, {'paired' if r0['paired'] == '1' else 'single-end'}", f"`{r0['session_id']}`",
                         *feed_setting(r0), "{:.3f} ({:.3f}-{:.3f})".format(*mm[-1]),
                         "**provisional**" if not_quiet([ps[p] for p in "123"]) else "yes"])
        say.append(f"`{run}`: the ranges {'overlap' if mm[0][2] >= mm[1][1] and mm[1][2] >= mm[0][1] else 'do not overlap'}")
    need(rows, beside.name, "no configuration in both sessions")
    L += table(["Configuration", "Session", "Transfer size", "Transfer at the input ring's end", "End to end, M/s", "Quiet host"], rows)
    L += ["- " + "; ".join(say) + ".",
          "- One measurement session per setting was run, so the spread between sessions of one setting is not known. Same bitstream, reads, index and "
          "number of host threads; another programming and another version of the host software."]
    if bringup:
        b = read_rows(bringup / "runs.csv")
        need(all(r["quiet"] in ("0", "1") for r in b), bringup.name, "a row's quiet is not '1' or '0'")
        need(all(r["label"] == "silicon, bring-up" and r["valid"] == "1" and r["trace"] == "0" for r in b) and len(b) == 3, bringup.name, "not three valid bring-up passes")
        v = [int(r["fragments"]) / float(r["e2e_s"]) / 1e6 for r in b]
        L += [f"- The settings were chosen after a bring-up test. There `{b[0]['run_id']}` with {feed_setting(b[0])[0]} transfers and the cut gave "
              f"{median(v):.3f} M/s ({min(v):.3f}-{max(v):.3f}): **silicon, bring-up{', provisional' * bool(not_quiet(b))}**, no published figure"
              + not_quiet(b).replace("PROVISIONAL", " (provisional") + ")" * bool(not_quiet(b)) + "."]
    return L + [""]


def cold_text(by, best, head):
    """The cold-run table: what one run costs from the files on, against Kraken 2's wall time."""
    names = {"first_with_cache": ("first run, writing the cache (hash and preparation side by side)", "nearest to a session's first run"),
             "no_cache": ("first run, no cache and no hashing", "no shipped command does this"),
             "later": ("later run, cache used, the files' identity remembered and not hashed", "no shipped command does this")}
    wall, low, high = (float(by[f"cpu.t{best}.wall_s"][k]) for k in ("median", "min", "max"))
    rows = []
    for k, (what, how) in names.items():
        f = by[f"cold.{k}_s"]
        m = float(f["median"])
        rows.append([what, how, f"{m:.1f} ({float(f['min']):.1f}-{float(f['max']):.1f})", f"{wall:.2f} ({low:.2f}-{high:.2f})",
                     "Kraken 2 is faster" if m > high else "no win shown: inside Kraken 2's range, and the card's sum lacks a part" if m >= low else
                     "not decided: the card's sum lacks a part"])
    start, end, whole, load, prep = (float(by[f"{head}.{k}"]["median"]) for k in ("host_start_s", "host_exit_s", "host_whole_s", "load_s", "prepare_s"))
    return ["## One run from the files on (derived, provisional)", "",
            "The loader's whole process before the first DMA (`evidence/gate3/prep/first_use.txt`, three or six direct `load_full` calls on a **loaded** host) + this "
            f"session's table DMA ({load:.2f} s) + its median `km_host` process ({whole:.2f} s, of which {start:.2f} s before t0 and {end:.2f} s after t1). No such run was "
            "timed as a whole. **Not measured, so not in the sums:** the writes of the taxonomy (one register write per node) and of the CSRs after the table DMA. "
            "Also left out: the programming and the readback check. The index files were already in `/dev/shm`, for Kraken 2 too.", "",
            "The shipped way to load a table is `sw/km_session.py`. It hashes the index files in every run, first or later, on one thread, and then prepares; "
            "71 s for the hash (`evidence/gate3/prep/prep_time.txt`, one measurement, loaded host). So a later session costs that minute again.", "",
            f"On this session's own, paused host the preparation took {prep:.1f} s (made anew, no cache read).", "",
            *table(["Run on the headline cut", "Shipped command", "Card, s", f"Kraken 2 wall time at {best} threads, s", ""], rows)]


def md_text(figs, ident, fragments, chunks, title="kmer Gate 2 figures", card=(), beside=None, bringup=None):
    by = {f["figure"]: f for f in figs}
    runs = list(dict.fromkeys(f["figure"].rsplit(".", 1)[0] for f in figs if f["figure"].endswith(".e2e_rate")))

    def cell(name, scale=1.0, digits=3, suffix=""):
        f = by[name]
        m, lo, hi = (f"{float(f[k]) * scale:.{digits}f}{suffix}" for k in ("median", "min", "max"))
        return m if f["n"] == "1" else f"{m} ({lo}-{hi})"

    prov = {run: f["note"] for run in runs if "provisional" in (f := by[run + ".e2e_rate"])["label"]}

    def what(run):
        f = by[run + ".e2e_rate"]
        return "**provisional**, " * (run in prov) + f"`{f['read_set']}` {f['cut']}, {'paired' if f['paired'] == '1' else 'single-end'}, {f['index']}"
    L = ["<!-- SPDX-License-Identifier: Apache-2.0 -->", f"# {title}", "",
         "Written by `sw/km_report.py` from the committed CSVs; do not edit. `sw/km_report.py --check` recomputes them. "
         f"`{CSV_NAME}` holds every figure with its full identity.", "",
         "Each cell is the median (minimum-maximum) of three timed passes, or one value where there is one. Card figures are **silicon**, "
         "CPU figures **lab**, ratios and shares of a budget **derived**. " + (
             "All rows are valid; those marked **provisional** have a pass that fails MEASUREMENT.md's quiet-host rule and are in no comparison."
             if prov else "All rows are valid and pass MEASUREMENT.md's quiet-host rule."), "",
         "## Sessions", ""]
    seen = {}
    for run in runs:
        f = by[run + ".e2e_rate"]
        seen.setdefault(f["session"], f)
    L += table(["Session", "Bitstream sha256", "Programmed (UTC)", "Vote engines", "Lookups in flight", "Engine clock (measured)", "Host threads"],
               [[f"`{s}`", f"`{f['bitstream_sha256']}`", f["programmed_utc"], f["engine_count"], f["lookups_in_flight"],
                 f["clock_mhz"] + " MHz", f["host_threads"]] for s, f in seen.items()])
    L += ["## Rates", "",
          "End to end includes the host path (FASTQ to last output line). The engine window excludes it from the clock, but the host feeds "
          "the engine during it: it is **not** the resident engine rate of MEASUREMENT.md figure 2, which was not built. "
          "Single-end rows count reads, paired rows count pairs.", ""]
    L += table(["Configuration", "Session", "End to end, M/s", "Gbases/s", "Engine window, M/s", "Gbases/s", "Engine window / end-to-end time"],
               [[what(r), f"`{by[r + '.e2e_rate']['session']}`", cell(r + ".e2e_rate", 1e-6), cell(r + ".e2e_bases_rate", 1e-9),
                 cell(r + ".engine_window_rate", 1e-6), cell(r + ".engine_window_bases_rate", 1e-9),
                 cell(r + ".engine_time_share", 100, 1, " %")] for r in runs])
    if prov:
        L += [*(f"- {what(r)}: {n}." for r, n in prov.items()), ""]
    if beside:
        L += beside_text(card, beside, bringup)
    L += ["## Counters", ""]
    L += table(["Configuration", "IN_STARVE", "OUT_STALL", "Lookups per fragment", "Lines per lookup, channels 0 / 1 / 2 / 3", "M lines/s",
                "Of 321.6 M lines/s", "Escalated"],
               [[what(r), cell(r + ".in_starve_fraction", 100, 1, " %"), cell(r + ".out_stall_fraction", 100, 1, " %"),
                 cell(r + ".lookups_per_fragment"), " / ".join(cell(f"{r}.lines_per_lookup_c{c}", 1, 4) for c in range(4)),
                 cell(r + ".lines_rate", 1e-6, 1), cell(r + ".lines_rate_vs_budget", 100, 1, " %"),
                 cell(r + ".escalated_fraction", 100, 5, " %")] for r in runs])
    L += ["## What bound the engine window", "", *(f"- {what(r)}: {by[r + '.bound']['note']}." for r in runs), "",
          "Why a transfer takes that long is not measured. INFERENCE: one thread sends the input, one " +
          " or ".join(f"{int(x) >> 10} KiB" for x in chunks) + " `pwrite` after the other, so "
          "the time of each call bounds the feed.", "",
          "## Table load, readback and the output pass", ""]
    L += table(["Configuration", "Preparation, s (one per session)", "Load, s (one per session)", "Readback, s", "TRACE-mode end-to-end time, s (one pass, not a median)"],
               [[what(r), cell(r + ".prepare_s"), cell(r + ".load_s"), cell(r + ".readback_s"), cell(r + ".trace_e2e_s") + ", **provisional**" * ("provisional" in by[r + ".trace_e2e_s"]["label"]) if r + ".trace_e2e_s" in by else "-"] for r in runs])
    head = next(f["figure"][:-len(".load_plus_e2e_s")] for f in figs if f["figure"].endswith(".load_plus_e2e_s"))
    best = int(re.search(r"median at (\d+) threads", by["ratio.card_vs_cpu_best"]["note"])[1])
    cold, wall = float(by[head + ".cold_s"]["median"]), float(by[f"cpu.t{best}.wall_s"]["median"])
    trace = ["- Kraken 2 formats all five output columns; the timed card passes print columns 1-4."]
    if "provisional" in by.get(head + ".trace_e2e_s", {"label": ""})["label"]:
        trace[0] += f" The output pass, with column 5: {by[head + '.trace_e2e_s']['note'].split(';')[0].replace('PROVISIONAL', 'provisional')}; it gets no ratio."
    elif head + ".trace_e2e_s" in by:
        r = int(fragments) / float(by[head + ".trace_e2e_s"]["median"])
        trace[0] += (f" The output pass, with column 5, is {r / 1e6:.3g} M pairs/s, {r / float(by[f'cpu.t{best}.rate']['median']):.3g} times "
                     "Kraken 2's best median (derived; one pass, not a median, and no published rate).")
    L += ["## Against Kraken 2 on the CPU", "", f"{what(head)}: the same reads and index (sha256). CPU run `{by['cpu.t1.rate']['session']}`, "
          f"`{ident['oracle']}`.", ""]
    L += table(["Kraken 2 threads", "M pairs/s", "Gbases/s", "Wall time with database load, s", "Load average before"],
               [[str(t), cell(f"cpu.t{t}.rate", 1e-6), cell(f"cpu.t{t}.bases_rate", 1e-9), cell(f"cpu.t{t}.wall_s"),
                 re.search(r"load before ([^,]+)", by[f"cpu.t{t}.rate"]["note"])[1].replace("/", " / ")] for t in CPU_THREADS])
    L += table(["Comparison (derived)", "Value"],
               [[f"card end to end ({HOST_THREADS} host threads) / " + by[k]["note"].split(" / ")[1].split(";")[0], cell(k, 1, 3)]
                for k in ("ratio.card_vs_cpu_best", "ratio.card_vs_cpu_48")]
               + [["card table load + end-to-end time, s (not a cold run: preparation left out)", cell(head + ".load_plus_e2e_s")],
                  ["card preparation + table load + end-to-end time, s (" + ("this session's own parts; see the next section" if "cold.later_s" in by else
                   "a cold run, without the host tool's start-up") + ")", cell(head + ".cold_s")]])
    if "ratio.card_vs_cpu_best_unbiased" in by:
        f = by["ratio.card_vs_cpu_best_unbiased"]
        L += [f"With the slowest Kraken 2 repetition at {best} threads as fast as the fastest the first ratio would be {float(f['median']):.1f} (derived).", ""]
    L += ["A ratio's range is the slowest card pass over the fastest CPU repetition to the fastest over the slowest.", ""]
    if "cold.later_s" in by:
        L += cold_text(by, best, head)
    if "cold.later_s" in by:
        cold = float(by["cold.first_with_cache_s"]["median"])
    L += ["## Caveats", "",
          f"- The ratios hold for an index that is already loaded. A cold run takes the card {cold:.1f} s and Kraken 2 {wall:.1f} s (medians, "
          f"wall time at {best} threads): the card is {'slower' if cold > wall else 'faster'} than Kraken 2 on one run of this cut.",
          *trace,
          "- Kraken 2 loads its input blocks inside one critical section (`classify.cc:534`), km_host parses in parallel: part of the ratio may "
          "come from the reader.",
          "- Processes outside the paused agent slices, the lengths of the passes: README.md, \"Against Kraken 2 on labhost\".",
          "- The 48-thread CPU rows leave no CPU idle: at nice 19 a competing thread costs about 2 % (derived; at most 8.2 % at the "
          "rule's load limit of 4), in the card's favour.",
          "- Every CALL record equals the model's. That guards the reported calls, not every DDR4 read: a flipped bit that moves no vote changes no record.",
          "- Figures belong to the programming named above and are never averaged with another programming's.", ""]
    return "\n".join(L)


def build(sessions, cpu, title="kmer Gate 2 figures", beside=None, bringup=None, first_use=None):
    card = [(run, passes) for d in sessions for run, passes in read_session(d).items()]
    need(len({run for run, _ in card}) == len(card), "sessions", "one configuration in two sessions")
    # until 2026-12-24 no row has its transfer size: it was 512 KiB
    chunks = sorted({int(r.get("chunk") or 524_288) for _, passes in card for r in passes.values()})
    figs = [f for run, passes in card for f in config_figures(run, passes)]
    more, ident = cpu_figures(cpu, card, beside is not None, first_use)
    figs = [finish(f) for f in figs + more]
    return {CSV_NAME: csv_text(figs), MD_NAME: md_text(figs, ident, ident["fragments"], chunks, title, card, beside, bringup)}


def differences(name, want, got):
    """Lines that say where the committed text `got` leaves the recomputed text `want`."""
    if name == CSV_NAME:
        w, g = ({r.get("figure"): r for r in csv.DictReader(io.StringIO(t))} for t in (want, got))
        for fig in w.keys() | g.keys():
            if fig not in g or fig not in w:
                yield f"{name}: {fig}: {'missing from' if fig not in g else 'only in'} the committed file"
                continue
            for k in COLUMNS:
                if w[fig][k] != g[fig].get(k):
                    yield f"{name}: {fig} {k}: committed {g[fig].get(k)!r}, recomputed {w[fig][k]!r}"
        return
    a, b = want.splitlines(), got.splitlines()
    for i in range(max(len(a), len(b))):
        x, y = (t[i] if i < len(t) else None for t in (a, b))
        if x != y:
            yield f"{name} line {i + 1}: committed {y!r}, recomputed {x!r}"


# The READMEs' figures that --check looks for, {report:figure:scale:digits[:median|min|max]} filled in from the recomputed figures. A sentence must be there
# with these numbers; a wrong number elsewhere in a README is not seen.
_E = "gate3:hmp_mock_8M_main_paired.e2e_rate:1e-6:1"
_MMM = lambda f: f"{{{f}}} ({{{f}:min}}–{{{f}:max}})"       # noqa: E731
_RATE = lambda rep_, run: _MMM(f"{rep_}:{run}.e2e_rate:1e-6:1")       # noqa: E731
_COLD = "gate3:cold.first_with_cache_s:1:0"
CORE = GATE2.parents[1]
README_FIGURES = {
    CORE / "README.md": [
        f"**{{{_E}}} M read pairs/s end to end ({{{_E}:min}}–{{{_E}:max}})**",
        "**{gate3:ratio.card_vs_cpu_best:1:1} × Kraken 2's best median on the same host**",
        "{gate3:cpu.t16.wall_s:1:2} s against about {" + _COLD + "} s for the card's first run",
        f"**{{{_E}}} M pairs/s ({{{_E}:min}}–{{{_E}:max}})**, {{gate3:hmp_mock_8M_main_paired.e2e_bases_rate:1e-9:2}} Gbases/s",
        *("| P6 | " + _MMM(f"gate3:{r}.e2e_rate:1e-6:1").replace(" (", f" M {u}/s (") for r, u in
          (("zymo_mock_1M_main_paired", "pairs"), ("hmp_mock_1M_main_single", "reads"), ("zymo_mock_1M_main_single", "reads"))),
        "| P5 | " + _MMM("gate2:hmp_mock_1M_small_paired.e2e_rate:1e-6:2").replace(" (", " M pairs/s ("),
        *(f"{{gate3:{r}.in_starve_fraction:100:1}} % | {{gate3:{r}.lines_rate_vs_budget:100:1}} %" for r in
          ("hmp_mock_8M_main_paired", "zymo_mock_1M_main_paired", "hmp_mock_1M_main_single", "zymo_mock_1M_main_single")),
        *(_MMM(f"gate3:{r}.engine_window_rate:1e-6:1").replace(" (", " M (") for r in
          ("hmp_mock_8M_main_paired", "zymo_mock_1M_main_paired", "hmp_mock_1M_main_single", "zymo_mock_1M_main_single")),
        _RATE("gate2", "hmp_mock_8M_main_paired").replace(" (", " M pairs/s ("),
        *(f"| {_MMM(f'gate3:cpu.t{t}.rate:1e-6:3')} | {{gate3:cpu.t{t}.wall_s:1:2}} " for t in CPU_THREADS),
        *(f"**{_MMM(f'gate3:ratio.card_vs_cpu_{k}:1:1')}**".replace(" (", " × (") for k in ("best", "48")),
        "**{gate3:ratio.trace_vs_cpu_best:1:1} ×** Kraken 2's best median", "**{gate3:ratio.card_vs_cpu_best_unbiased:1:1} ×**",
        *(f"| {_MMM(f'gate3:cold.{k}_s:1:1')} |" for k in ("first_with_cache", "no_cache", "later")),
        "| {gate3:hmp_mock_8M_main_paired.host_whole_s:1:1} |"]}


def readme_differences(want, figs):
    """List of lines for every sentence of `want` {README: [template]} that the README does not have with the figures `figs` {report: {figure: row}}."""
    def fill(m):
        rep_, fig, scale, digits, what = m[1], m[2], float(m[3]), int(m[4]), m[5] or "median"
        return f"{float(figs[rep_][fig][what]) * scale:.{digits}f}"
    bad = []
    for path, templates in want.items():
        try:
            text = " ".join(path.read_text().split())
        except OSError as e:
            bad.append(f"{path}: {e.strerror}")
            continue
        for t in templates:
            s = re.sub(r"\{(\w+):([\w.]+):([\d.e-]+):(\d+)(?::(median|min|max))?\}", fill, t)
            if s not in text:
                bad.append(f"{path}: does not say {s!r}")
    return bad


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--session", action="append", type=Path, help="a measurement session's directory (repeat; default: the two committed reports)")
    ap.add_argument("--cpu", type=Path, default=CPU, help="the CPU baseline run's directory")
    ap.add_argument("--out", type=Path, default=REPORTS[0].out)
    ap.add_argument("--beside", type=Path, help="an earlier session, printed in rows of its own")
    ap.add_argument("--bringup", type=Path, help="with --beside: the bring-up run the settings were chosen from")
    ap.add_argument("--first-use", type=Path, help="first_use.txt: adds the cold runs")
    ap.add_argument("--check", action="store_true", help="recompute and compare; write nothing")
    a = ap.parse_args(argv)
    if not a.session and (a.beside or a.bringup or a.first_use or a.out != REPORTS[0].out):
        ap.error("--out, --beside, --bringup and --first-use need --session")
    reports = [Report(a.session, a.out, REPORTS[0].title, a.beside, a.bringup, a.first_use)] if a.session else REPORTS
    try:
        files = {r.out / name: text for r in reports
                 for name, text in build(r.sessions, a.cpu, r.title, r.beside, r.bringup, r.first_use).items()}
    except Refused as e:
        print(f"REFUSED: {e}", file=sys.stderr)
        return 2
    if not a.check:
        for path, text in files.items():
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)
            print(f"wrote {path}")
        return 0
    bad = []
    for path, want in files.items():
        name = path.name if a.session else f"{path.parents[1].name}/{path.name}"
        try:
            got = path.read_text()
        except OSError as e:
            bad.append(f"{name}: {e.strerror}")
            continue
        if got != want:
            found = sorted(differences(path.name, want, got)) or [f"{path.name}: differs in form (line ends, order or a repeated row)"]
            bad += [name + x[len(path.name):] for x in found]
    if not a.session:
        figs = {r.out.parent.name: {f["figure"]: f for f in csv.DictReader(io.StringIO(files[r.out / CSV_NAME]))} for r in reports}
        bad += readme_differences(README_FIGURES, figs)
    print("\n".join(bad) if bad else "FIGURES OK")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
