# SPDX-License-Identifier: Apache-2.0
"""The host tools on the simulated shell (Gate 2 Task 11b). Called by sw/live.sh; each case is a process of its own with a
simulator of its own (tb/tb_km_live.sv), on which nothing is loaded until km_load has loaded it.

  prep   --work DIR                       read sets, sparse images, external ids, the oracle's lines
  case   --work DIR --evd DIR --name N    one case; last line "OK <name>: ..." or "FAIL <name>: ..." and exit 1

Cases
  vectors   km_load.load_sparse of all six committed databases in turn, each read back, all 702 cases by KmCardBase.run_batch
  full      km_load.load_full of the tiny and the small database (hash.k2d, as on the card), read back whole, their
            cases by run_batch; then km_host on the state left behind, against the committed oracle lines
  host      500 hmp pairs: km_host with TRACE off and on, three batches; with a batch ramp, 4 KiB chunks
  long      the same pairs 100 and 40 times over: batches longer than the input ring, TRACE off and on
  starve    the host at a pace near the card's (PACE, an assumption): km_host with 16 KiB chunks, the engine must wait for input,
            TRACE off and on; then with its default chunk
  full_ring the same pace, and one read of the output ring returns only when the ring is full: the engine must stall, a read must be
            at least 64 KiB, and one of at least 64 KiB must end exactly at the ring's end, TRACE off and on
  early_end READ_ERR in batch 1, and channel 0 stops in batch 3: km_host ends by its timeout and must still name the bit, which the
            card no longer shows; then recover() and a right run
  escalate  80 zymo pairs of which 614,230 and 703,237 escalate, with the model behind --escalate-cmd
  card      LOOPBACK one way and both ways, ABORTs of km_session's kinds, km_host stopped by SIGTERM and by SIGKILL in a
            running batch, recover() and a right batch after each
  neg_*     a host tool with one planted fault; passes when the fault is caught. The line says by what

EXPECTED VALUES are the model's (perf_set's cases, the committed vector cases; for real pairs data/expect/ must agree) and Kraken 2's
stored lines (sha256 as committed). None come from the simulation. Counters are compared batch by batch.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import numpy as np

_SW = Path(__file__).resolve().parent
CORE = _SW.parent
for _p in (str(_SW), str(CORE / "ref")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import cosim  # noqa: E402
import km_card as K  # noqa: E402
import km_check as C  # noqa: E402
import km_load  # noqa: E402
import km_session  # noqa: E402
import perf_set  # noqa: E402
from expect_cut import load_expected  # noqa: E402
from km_sim_card import LiveSim, SimCard, SimGone  # noqa: E402
from kmer import vecfmt  # noqa: E402
from kmer.k2db import K2Db  # noqa: E402

BIN = CORE / "tb" / "obj_dir_live_nl16" / "Vtb_km_live"
HOST = CORE / "sw" / "host" / "build" / "km_host"
DB = CORE / "data" / "index_main" / "db"
SYNTH = CORE / "data" / "synth"
VECTORS = CORE / "tb" / "vectors"
SHA = CORE / "evidence" / "gate0" / "model_vs_oracle" / "step4_2026-11-27"
SETS = [("synth", "db"), ("edge", "db_tiny"), ("edge", "db_capped"), ("layout", "db"), ("paired", "db"), ("real", "db")]
N_HMP = 500
ESCALATES = (614_230, 703_237)
NEG_WAIT_S = 20                         # the same for the planted faults and their controls
WAIT_S = 300                            # km_host --timeout-s: wall time without progress; 1 s is about 10,000 cycles here
BIG = 64 << 10                          # a large read of the output ring
# Cycles at 250 MHz: 1 us per register access (assumed; not measured on the card), 10 us for the call around a DMA (assumed)
PACE = dict(reg_delay=250, h2c_hold=2500, c2h_hold=2500)
need, Failed = cosim.need, cosim.Failed


# ------------------------------------------------------------------------------------------------ inputs

def pick(path, wanted, unit):
    """Records `wanted` (ascending) of `unit` lines each."""
    out, it = [], iter(sorted(wanted))
    nxt = next(it, None)
    with open(path, "rb") as f:
        i = 0
        while nxt is not None:
            rec = [f.readline() for _ in range(unit)]
            need(rec[-1], f"{path}: ends before record {nxt}")
            if i == nxt:
                out.append(b"".join(rec))
                nxt = next(it, None)
            i += 1
    return out


def prep(a) -> str:
    w = Path(a.work)
    said = []
    km_load.write_extid(K2Db(str(DB)), w / "extid")
    for name, cut, idx in (("hmp", "hmp_mock", list(range(N_HMP))),
                           ("esc", "zymo_mock", [i for e in ESCALATES for i in range(e - 20, e + 20)])):
        d = w / name
        d.mkdir()
        for m in (1, 2):
            src = CORE / "data" / "reads" / cut / f"{cut}_1000000_{m}.fastq"
            perf_set.pinned_sha256(src)
            (d / f"{m}.fastq").write_bytes(b"".join(pick(src, idx, 4)))
        perf_set.build_set(name, DB, d / "1.fastq", d / "2.fastq", len(idx), d / "sets", name)
        shutil.move(d / "sets" / name, d / "set")
        cases = cosim.load_cases(d / "set")
        # the same fragments in the expected values of the whole cut, made by another run of the model
        whole, own = load_expected(CORE / "data" / "expect" / f"{cut}_1M_main_paired", DB), C.expected_of_cases(cases)
        need(own.calls == b"".join(k.to_bytes(4, "little") + whole.call(i)[4:] for k, i in enumerate(idx)), f"{name}: data/expect has other CALLs")
        need(bytes(own.trace_bin) == b"".join(whole.trace(i) for i in idx), f"{name}: data/expect has other TRACEs")
        esc = [i for i, c in zip(idx, cases) if c["expected"]["escalate"]]
        need(esc == (list(ESCALATES) if name == "esc" else []), f"{name}: {esc} escalate")
        oracle = CORE / "data" / "model_out" / "compare" / f"{cut}_main_paired" / "oracle_t1.txt"
        cosim.oracle_head(oracle, SHA / f"{cut}_main_paired.sha256", 1)          # its sha256 is the committed one
        (d / "oracle.txt").write_bytes(b"".join(pick(oracle, idx, 1)))
        said.append(f"{name}: {len(idx)} pairs of {cut}, escalating {esc}")
    # the small database's paired cases as FASTQ, with the oracle lines committed beside them
    d = w / "small"
    d.mkdir()
    cases = [c for c in cosim.load_cases(VECTORS / "paired") if c["paired"]]
    for m in (0, 1):
        with open(d / f"{m + 1}.fastq", "wb") as f:
            for c in cases:
                s = vecfmt.parse_fragment(c["fragment_hex"])[m]
                s = s if isinstance(s, bytes) else s.encode()
                f.write(b"@%s/%d\n%s\n+\n%s\n" % (c["expected"]["oracle_line"].split("\t")[1].encode(), m + 1, s, b"I" * len(s)))
    (d / "cases.json").write_text(json.dumps({"cases": cases}))
    (d / "oracle.txt").write_text("".join(c["expected"]["oracle_line"] + "\n" for c in cases), encoding="latin-1")
    km_load.write_extid(K2Db(str(SYNTH / "small" / "db")), d / "extid")
    said.append(f"small: {len(cases)} committed pairs")
    return "; ".join(said)


# ------------------------------------------------------------------------------------------------ km_host

class Data:
    """A read set `times` over, with what the model and the oracle say of it."""

    def __init__(self, work, name, times=1, db=DB, extid=None):
        d = work / name
        self.cases = cosim.load_cases(d / "set" if (d / "set").is_dir() else d) * times
        self.oracle = (d / "oracle.txt").read_bytes() * times
        self.extid, self.db = extid or work / "extid", db
        self.fq = [d / "1.fastq", d / "2.fastq"]
        if times > 1:
            self.fq = [work / "run" / f"{name}_x{times}_{m}.fastq" for m in (1, 2)]
            for m, f in enumerate(self.fq):
                f.write_bytes((d / f"{m + 1}.fastq").read_bytes() * times)


def host_cmd(sock, data, out, *, frags, trace, ramp=(), extra=(), host=HOST, timeout_s=WAIT_S):
    cmd = [host, "classify", "--fq1", data.fq[0], "--fq2", data.fq[1], "--extid", data.extid, "--threads", 2, "--batch-frags", frags,
           "--host-ring", 64 << 20, "--timeout-s", timeout_s, "--model-timeout-s", 600]
    cmd += ["--batch-ramp", ",".join(map(str, ramp))] if ramp else []
    cmd += ["--trace"] if trace else []
    for k in ("out", "calls", "stamps", "counters"):
        cmd += [f"--{k}", f"{out}.{k}"]
    cmd += ["--escalate-cmd", f"exec {sys.executable} -I {_SW / 'km_escalate.py'} --db {data.db}"]
    return [str(x) for x in (*cmd, *extra, "--backend", f"sim:{sock}")]


def judge_host(out, data, sizes, trace) -> list[str]:
    """Everything a finished km_host run left, against the model and the oracle. sizes: the fragments of each batch."""
    js, bad, first, want_calls, want_trace = json.loads(Path(f"{out}.counters").read_text()), [], 0, [], []
    calls = Path(f"{out}.calls").read_bytes()
    trace_part = Path(f"{out}.calls.trace").read_bytes() if trace else None
    bs = js["batches"]
    if [b["n_frags"] for b in bs] != list(sizes):
        return [f"batches of {[b['n_frags'] for b in bs]} fragments, not {list(sizes)}"]
    for k, b in enumerate(bs):
        cs = data.cases[first:first + b["n_frags"]]
        exp, c = C.expected_of_cases(cs), C.host_counters(b)
        n = b["n_frags"]
        f = C.check_counts(c, exp) + C.check_status(b["status"], b["kb_status"])
        f += [f"{x} is {c[x]}, not {n}" for x in ("FRAGS_IN", "CALLS_OUT") if c[x] != n]
        f += list(C.check_flags(calls[16 * first:16 * (first + n)], c).values())
        in_bytes = sum(len(x["fragment_hex"]) // 2 for x in cs)
        out_bytes = 16 * n + (len(exp.trace_bin) if trace else 0)
        if (b["in_bytes"], b["out_bytes"]) != (in_bytes, out_bytes):
            f.append(f"{b['in_bytes']} bytes in and {b['out_bytes']} out, not {in_bytes} and {out_bytes}")
        bad += [f"batch {k}: {x}" for x in f]
        want_calls.append(cosim.renumber(exp.calls, first))
        want_trace.append(bytes(exp.trace_bin))
        first += n
    if calls != b"".join(want_calls):
        bad.append("CALL records differ from the model's")
    if trace and trace_part != b"".join(want_trace):
        bad.append("TRACE and END records differ from the model's")
    s = C.record_sums(b"".join(want_calls))
    want = dict(n_frags=len(data.cases), classified_by_card=s["classified"], escalate=s["escalated"], malformed=0, oversize=0,
                probe_overrun=0, error_bits=0)
    if (got := {x: js[x] for x in want}) != want:
        bad.append(f"km_host's tallies are {got}, not {want}")
    try:
        cosim.judge_text(Path(f"{out}.out").read_bytes(), data.oracle, trace, None)
    except Failed as e:
        bad.append(str(e))
    return bad


def batch_sizes(n, frags, ramp=()):
    out = []
    while n:
        k = min(n, ramp[len(out)] if len(out) < len(ramp) else frags)
        out.append(k)
        n -= k
    return out


def run_host(x, name, data, *, frags, trace, ramp=(), extra=(), host=HOST, timeout_s=WAIT_S) -> tuple[int, str, list[str]]:
    """-> (exit, what it said, findings of the judge if it finished)."""
    out = x.run / name
    p = subprocess.run(host_cmd(x.sim.sock, data, out, frags=frags, trace=trace, ramp=ramp, extra=extra, host=host, timeout_s=timeout_s),
                       capture_output=True, text=True, timeout=3000)
    (x.evd / f"{x.name}.{name}.km_host.log").write_text(p.stdout + p.stderr)
    if p.returncode not in (0, 4):
        return p.returncode, p.stderr.strip(), []
    shutil.copy(f"{out}.counters", x.evd / f"{x.name}.{name}.counters.json")
    return p.returncode, p.stderr.strip(), judge_host(out, data, batch_sizes(len(data.cases), frags, ramp), trace)


def engine_cycles(x, go0, bs) -> list[str]:
    """km_host's cycle counters of each batch against km_mon's own count in the testbench (its BATCH lines)."""
    seen = {}
    for ln in x.sim.log.read_text().splitlines():
        if ln.startswith("BATCH "):
            go, *v = map(int, ln.split()[1:])
            seen[go] = v
    bad = []
    for k, b in enumerate(bs):
        got = [b["ENG_CYC"], b["IN_STARVE"], b["OUT_STALL"], *(b[f"{n}{c}"] for n in ("AR_STALL", "INFLIGHT") for c in range(K.NCH))]
        if got != seen.get(go0 + k + 1):
            bad.append(f"batch {k}: ENG_CYC, IN_STARVE, OUT_STALL, AR_STALL, INFLIGHT are {got}, km_mon counted {seen.get(go0 + k + 1)}")
    return bad


def good_host(x, name, data, **kw) -> str:
    x.card.set(clear_max=1)
    before, go0 = x.card.info(), x.card.rd(K.CSR_GO_COUNT)
    rc, said, bad = run_host(x, name, data, **kw)
    need(rc == 0 and not bad, f"{name}: km_host exit {rc} {said}; " + "; ".join(bad[:8]))
    i = x.card.info()
    d = {k: i[k] - before[k] for k in i}
    js = json.loads(Path(f"{x.run / name}.counters").read_text())
    bs = js["batches"]
    need(not (bad := engine_cycles(x, go0, bs)), f"{name}: " + "; ".join(bad[:4]))
    x.last = {"starve": sum(b["IN_STARVE"] for b in bs), "stall": sum(b["OUT_STALL"] for b in bs), "both": d["both_dma_cycles"],
              "full": d["ring_full_cycles"], "c2h_max": i["c2h_max"], "c2h_end": i["c2h_end_max"]}
    text = (f"{name}: {len(data.cases)} pairs, TRACE {int(kw['trace'])}, {len(js['batches'])} batches, at most "
            f"{max(-(-b['in_bytes'] // 32) for b in js['batches'])} input beats: lines = the oracle's, records and counters = the model's; "
            f"{js['escalate']} escalated; {d['h2c']} H2C, {d['c2h']} C2H, both at once in {d['both_dma_cycles']} of {d['cycles']} cycles, "
            f"{d['reg_during_dma']} register accesses during a DMA; ENG_CYC {sum(b['ENG_CYC'] for b in bs)}, IN_STARVE {x.last['starve']}, "
            f"OUT_STALL {x.last['stall']}, output ring full in {x.last['full']} cycles, largest read of it {i['c2h_max']} bytes, "
            f"largest that ended at its end {i['c2h_end_max']} bytes")
    print(text, flush=True)
    return text


# ------------------------------------------------------------------------------------------------ km_card, km_load

def start(x):
    """What a session does first (rtl.md 13.4)."""
    c = x.card
    try:
        c.dma_r(K.ddr4_addr(0), 64)
        raise Failed("a DMA before CALIB = 0xF was not refused")
    except K.NotCalibrated:
        pass
    need(c.wait_calib() == 0xF, "CALIB did not come up")
    c.identify()
    need(c.scratch_ok(), "SCRATCH")
    c.recover()


def load(x, how, path):
    rec = getattr(km_load, f"load_{how}")(x.card, path)
    rb = getattr(km_load, f"readback_{how}")(x.card, rec)
    need(rb.ok, f"{path}: readback: {rb.n_diff} lines differ")
    return rec


def judge_batch(exp, trace, rec, info) -> list[str]:
    calls, tr = C.split_stream(rec, trace)
    return [f"{len(m)} {k} records differ; {C.describe(m[0])}" for k, m in (("CALL", C.check_calls(calls, exp)),
                                                                            ("TRACE", C.check_trace(tr, exp) if trace else [])) if m] + \
        C.check_framing(calls, tr, info["counters"], exp.n) + list(C.check_flags(calls, info["counters"]).values()) + \
        C.check_counts(info["counters"], exp) + C.check_status(info["status"], info["buf"]) + C.check_ring(info["buf"])


def batch(x, cases, trace, limit=10.0) -> None:
    packed = b"".join(bytes.fromhex(c["fragment_hex"]) for c in cases)
    rec, info = x.card.run_batch(packed, len(cases), trace, limit)
    bad = judge_batch(C.expected_of_cases(cases), trace, rec, info)
    need(not bad, f"run_batch, TRACE {int(trace)}: " + "; ".join(bad))


def set_cases(name, db):
    return [c for c in cosim.load_cases(VECTORS / name) if c["db"] == db]


def case_vectors(x):
    start(x)
    n = lines = 0
    for name, db in SETS:
        cases = set_cases(name, db)
        lines += sum(load(x, "sparse", VECTORS / name / db).lines)
        for trace in (False, True):
            batch(x, cases, trace)
        n += len(cases)
        print(f"{name}/{db}: {len(cases)} cases, TRACE 0 and 1", flush=True)
    need(n == 702, f"{n} cases, not 702")
    return f"6 sparse loads ({lines} lines) read back equal; 702 cases, TRACE 0 and 1, bit-exact with exact counters by run_batch"


def case_full(x):
    start(x)
    said = []
    for d, sets in (("tiny", [("edge", "db_tiny")]), ("small", [("synth", "db"), ("layout", "db"), ("paired", "db")])):
        path, n = SYNTH / d / "db", 0
        sha = json.loads((VECTORS / sets[0][0] / "cases.json").read_text())["db_sha256"][sets[0][1]]["hash.k2d"]
        need(K.sha256_file(path / "hash.k2d") == sha, f"{path} is not the vector sets' database")
        rec = load(x, "full", path)
        for s in sets:
            for trace in (False, True):
                batch(x, set_cases(*s), trace)
            n += len(set_cases(*s))
        said.append(f"load_full {d}: {rec.lines} lines, {rec.nodes} nodes, read back whole and equal; {n} cases, TRACE 0 and 1, by run_batch")
    data = Data(x.work, "small", db=SYNTH / "small" / "db", extid=x.work / "small" / "extid")
    for trace in (False, True):
        said.append(good_host(x, f"on_full_load_t{int(trace)}", data, frags=25, trace=trace))
    return "; ".join(said)


def with_hmp(x):
    start(x)
    load(x, "sparse", x.work / "hmp" / "set" / "db")


def case_host(x):
    with_hmp(x)
    data = Data(x.work, "hmp")
    return "; ".join((good_host(x, "t0", data, frags=200, trace=False), good_host(x, "t1", data, frags=200, trace=True),
                      good_host(x, "ramp_t0", data, frags=150, trace=False, ramp=(1, 2, 7, 64, 100)),
                      good_host(x, "ramp_t1_chunk4k", data, frags=150, trace=True, ramp=(1, 2, 7, 64, 100), extra=("--chunk", 4096))))


def case_long(x):
    with_hmp(x)
    said = []
    for t, times, frags in ((0, 100, 25_000), (1, 40, 20_000)):
        said.append(good_host(x, f"t{t}", Data(x.work, "hmp", times), frags=frags, trace=bool(t)))
        need(x.last["both"] > 0, f"TRACE {t}: the two directions never moved at once")
    b = x.card.buf_status()
    beats = [-(-y["in_bytes"] // 32) for n in ("t0", "t1") for y in json.loads(Path(f"{x.run / n}.counters").read_text())["batches"]]
    need(min(beats) > K.IN_BEATS and b["IN_HEAD"] == sum(beats) and b["OUT_HEAD"] > K.OUT_BEATS, f"no batch longer than the ring: {beats}, {b}")
    return "; ".join(said) + f"; batches of {beats} beats (ring {K.IN_BEATS}), output {b['OUT_HEAD']} beats (ring {K.OUT_BEATS})"


def case_ring_cut(x):
    """Both transfer sizes (1 MiB is half the input ring), with --ring-cut 1 and 0. The second batch starts in mid-ring: its transfers
    end at the ring's end, or cross it in two writes, and the writer finds the ring full while the engine is in the batch before."""
    with_hmp(x)
    said, polls = [], 0
    for size, t, cut in ((512 << 10, 0, 1), (512 << 10, 1, 1), (1 << 20, 0, 1), (1 << 20, 1, 1), (512 << 10, 0, 0), (1 << 20, 0, 0)):
        times, frags, name = (40, 10_000, f"{size >> 10}k_t{t}_cut{cut}") if t else (100, 25_000, f"{size >> 10}k_t{t}_cut{cut}")
        said.append(good_host(x, name, Data(x.work, "hmp", times), frags=frags, trace=bool(t), extra=("--chunk", size, "--ring-cut", cut)))
        w = json.loads(Path(f"{x.run / name}.counters").read_text())["writer"]
        chunks = [dict(zip(w["chunk_columns"], c)) for c in w["chunks"]]
        st = json.loads(Path(f"{x.run / name}.stamps").read_text())["transfers"]
        last = {y["batch"]: i for i, y in enumerate(st)}
        short = sum(y["bytes"] < size and last[y["batch"]] != i for i, y in enumerate(st))
        two = sum(c["pieces"] == 2 for c in chunks)
        # with the cut a batch of little more than 1 MiB that begins near the ring's end has no whole transfer: 120,064 + 999,936 bytes
        need(sum(y["bytes"] == size for y in st) >= (1 if cut else 2), f"{name}: too few whole transfers: {st}")
        need((short > 0, two) == (True, 0) if cut else short == 0 and two > 0, f"{name}: {short} cut transfers, {two} in two writes")
        polls += sum(c["ring_polls"] for c in chunks)
        said[-1] += f"; {len(st)} transfers, {short} cut at the ring's end, {two} in two writes, {sum(c['ring_polls'] > 0 for c in chunks)} waited"
    need(polls, "the writer never waited for space in the ring")
    b = x.card.buf_status()
    need(b["IN_WR"] == b["IN_HEAD"] and not b["WR_LAG"], f"{b}")
    return "; ".join(said)


def case_starve(x):
    with_hmp(x)
    x.card.set(**PACE)
    data, said = Data(x.work, "hmp", 40), []
    for t in (0, 1):
        said.append(good_host(x, f"chunk16k_t{t}", data, frags=20_000, trace=bool(t), extra=("--chunk", 16384)))
        need(x.last["starve"] > 0, f"TRACE {t}: IN_STARVE is 0: the engine never waited for its input")
    for t in (0, 1):
        said.append(good_host(x, f"default_chunk_t{t}", data, frags=20_000, trace=bool(t)))
    return f"pace {PACE}: " + "; ".join(said)


def case_full_ring(x):
    with_hmp(x)
    x.card.set(**PACE)
    said = []
    for t, times in ((0, 160), (1, 40)):                        # 40,000 and 76,450 output beats in one batch; the ring has 32,768
        x.card.set(wait_full=1)
        said.append(good_host(x, f"t{t}", Data(x.work, "hmp", times), frags=500 * times, trace=bool(t)))
        g = x.last
        need(g["stall"] > 0, f"TRACE {t}: OUT_STALL is 0")
        need(g["full"] > 0, f"TRACE {t}: the output ring was never full")
        need(g["c2h_max"] >= BIG, f"TRACE {t}: the largest read of the output ring is {g['c2h_max']} bytes")
        need(g["c2h_end"] >= BIG, f"TRACE {t}: the largest read that ended at the ring's end is {g['c2h_end']} bytes")
    return f"pace {PACE}: " + "; ".join(said)


def case_early_end(x):
    with_hmp(x)
    data, c = Data(x.work, "hmp"), x.card
    go0 = c.rd(K.CSR_GO_COUNT)
    c.set(slverr_go=go0 + 2, block_go=go0 + 4)
    rc, said, _ = run_host(x, "read_err_then_timeout", data, frags=100, trace=True, timeout_s=NEG_WAIT_S)
    want = ["km_host: error: timeout: no records arrive",
            "km_host: the card's error bits in the 3 complete batches: STATUS.READ_ERR first in batch 1"]
    left = sticky(x)
    need(rc == 1 and said.splitlines() == want, f"km_host exit {rc}: {said!r}")
    need(not left and c.rd(K.CSR_GO_COUNT) == go0 + 4 and c.status()["BUSY"], f"the card shows {left}, GO_COUNT {c.rd(K.CSR_GO_COUNT)}")
    check, why = km_session.host_exit(rc, said + "\n")
    print(f"km_session.host_exit files it under {check!r}: {why!r}", flush=True)
    c.set(slverr_go=0, block_go=0)
    c.recover()
    return f"exit 1: {' | '.join(want)}; the card itself shows no error bit any more; recover(); " + good_host(x, "after", data, frags=100, trace=True)


def case_escalate(x):
    start(x)
    load(x, "sparse", x.work / "esc" / "set" / "db")
    data = Data(x.work, "esc")
    return "; ".join(good_host(x, f"t{t}", data, frags=30, trace=bool(t)) for t in (0, 1))


def session(x):
    """km_session's own LOOPBACK, partial batch and recovery, on this card, with its own limits."""
    s = km_session.Session(SimpleNamespace(evd=x.evd, command="abort", threads=2),
                           SimpleNamespace(label="sim", reader_of=lambda card: card, rng=np.random.default_rng(11)))
    s.log = lambda m: print(f"  session: {m}", flush=True)
    s.card, s.where = x.card, x.name
    return s


def case_card(x):
    start(x)
    load(x, "full", SYNTH / "small" / "db")
    s, said = session(x), []
    K.guard_signals()                   # as KmCard() does: device calls of a second thread
    for how, run in (("one way", s.loopback), ("both ways", s.loopback_both)):
        i0 = x.card.info()["both_dma_cycles"]
        r = run(3 << 20, 256 << 10)     # past both rings' ends
        need(r["equal"] and not (r["sticky"] or r["write_lag"] or r["ring"]), f"LOOPBACK {how}: {r}")
        both = x.card.info()["both_dma_cycles"] - i0
        need(both > 0 or how == "one way", "LOOPBACK both ways: the two directions never moved at once")
        said.append(f"LOOPBACK {how}: 3 MiB equal, both DMAs at once in {both} cycles")
        x.card.recover()          # BATCHES and TLASTS back to 0
    cases = set_cases("synth", "db")
    many = s.many(cases, 40)
    kinds = [("random", t, u) for t, u in ((0, 0.0), (1, 0.05), (0, 0.4), (1, 1.5), (0, 4.0), (1, 9.0))] + \
        [("input_cut", 0, 1), ("input_cut", 0, 4), ("output_full", 1, None), ("idle", 0, None)]
    try:
        for k, (kind, t, v) in enumerate(kinds):
            run = {"kind": kind, "batch": {}}
            got = None
            if kind == "random":        # v: seconds of wall time after the GO
                got = s.partial(many, bool(t), run["batch"], until_ns=int(v * 1e9 / x.card.SLOW))
            elif kind == "input_cut":
                got = s.partial(many, False, run["batch"], beats_in=len(many.packed) // K.BEAT * v // 7)
            elif kind == "output_full":
                got = s.partial(many, True, run["batch"], read=False)
            bad = s.recovery(run, natural=kind == "random")
            if got is not None and (wrong := s.start_of(many, bool(t), got)):
                bad["call"] = wrong
            need(not bad and run["busy"] == (kind != "idle"), f"ABORT {k} {kind}: {bad} {run}")
            batch(x, cases, bool(k % 2))
            said.append(f"ABORT {kind}: BUSY {run['busy']}, {run['calls_out']} of {run['n_frags']} CALLs out, recovered, next batch bit-exact")
            print(said[-1], flush=True)
    except km_session.SessionStop:
        raise Failed(f"km_session: {s.failures}") from None
    # km_host dies in a running batch, then recover(), then km_host again
    data = Data(x.work, "small", 100, db=SYNTH / "small" / "db", extid=x.work / "small" / "extid")
    one = Data(x.work, "small", db=SYNTH / "small" / "db", extid=x.work / "small" / "extid")
    # On the card SIGKILL is not harmless as it is here: see the text below and the README. Answers held for 20,000 cycles make it
    # likely that a transfer is in flight at the signal; the testbench counts those whose process had died when they ended.
    x.card.set(h2c_hold=20_000, c2h_hold=20_000)
    for sig in (signal.SIGTERM, signal.SIGKILL):
        i0 = x.card.info()
        gos = x.card.rd(K.CSR_GO_COUNT)
        out = x.run / f"killed_{sig.name}"
        p = subprocess.Popen(host_cmd(x.sim.sock, data, out, frags=3000, trace=True), stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                             start_new_session=True)
        try:
            t0 = time.monotonic()
            while x.card.rd(K.CSR_GO_COUNT) == gos or x.card.rd(K.CSR_CALLS_OUT) < 200:
                need(p.poll() is None and time.monotonic() - t0 < 300, f"km_host ended or hangs before the kill: {p.poll()}")
            at = x.card.info()
            p.send_signal(sig)
            err = p.communicate(timeout=300)[1].decode()
        finally:
            if p.poll() is None:
                os.killpg(p.pid, signal.SIGKILL)
                p.wait()
        need(p.returncode == -sig, f"km_host's exit after {sig.name}: {p.returncode} {err}")
        need(not Path(f"{out}.out").exists(), "a killed km_host left an output")
        for _ in range(100):            # the transfers of the dead process run to their end, on this link
            i1 = x.card.info()
            if not (i1["h2c_on"] or i1["c2h_on"]):
                break
            time.sleep(0.2)
        died = i1["h2c_orphans"] - i0["h2c_orphans"], i1["c2h_orphans"] - i0["c2h_orphans"]
        need(sig == signal.SIGKILL or died == (0, 0), f"km_host left after SIGTERM with transfers in flight: {died}")
        st, buf = x.card.status(), x.card.buf_status()
        need(st["BUSY"] and not C.check_status(st, buf), f"after {sig.name}: STATUS {st}, km_buf {buf}")
        refused = run_host(x, f"refused_{sig.name}", one, frags=30, trace=False)
        need(refused[0] == 1 and "run the recovery first" in refused[1], f"km_host on a card left busy: {refused}")
        x.card.recover()
        said.append(f"km_host killed by {sig.name} with BUSY 1 and {st['raw']:#x}; in progress just before the signal: H2C {at['h2c_on']}, C2H "
                    f"{at['c2h_on']}; in flight when the process died: {died[0]} H2C, {died[1]} C2H" +
                    (" (they ran to their end HERE; on the card the driver stops the engine and frees the pages, which the card may still "
                     "write: after a SIGKILL there, stop, read the kernel log, reprogram; do not rely on recover())" if sig == signal.SIGKILL else "") +
                    "; the next km_host refuses; recover(); " +
                    good_host(x, f"after_{sig.name}", one, frags=30, trace=sig == signal.SIGKILL))
    return "; ".join(said)


# ------------------------------------------------------------------------------------------------ planted faults

DOORBELL = "                kb_wr(KB_IN_HEAD, in_head);\n"
HOST_FAULTS = {                         # name: (file, the text that occurs once, what replaces it)
    "neg_host_early_doorbell": ("ring.cc", "                dev->h2c(KBUF_ADDR + ro, src, n1);\n",
                                "                dev->wr(KB_IN_HEAD, in_head + u32(beats));\n                dev->h2c(KBUF_ADDR + ro, src, n1);\n"),
    "neg_host_lost_doorbell": ("ring.cc", DOORBELL, "                if (id != 1 || to < b->bytes)\n    " + DOORBELL),
    "neg_host_lost_count": ("ring.cc", "            kb_wr(KB_BATCH_BEATS, u32(b->beats()));", "            if (id != 1) kb_wr(KB_BATCH_BEATS, u32(b->beats()));"),
    # the output doorbell at KB_LAST_HEAD (read only). In dev.h the stub's switch would not compile with two equal offsets
    "neg_host_offset_out_tail": ("ring.cc", "                kb_wr(KB_OUT_TAIL, out_tail);\n", "                kb_wr(KB + 0x038, out_tail);\n"),
    "neg_host_offset_lines": ("dev.h", "CSR_LINES0 = 0x0360", "CSR_LINES0 = 0x0340"),
    # 0x0134: no register. The card keeps the N_FRAGS it had, which neg_host() sets to 37
    "neg_host_offset_n_frags": ("dev.h", "CSR_N_FRAGS = 0x0100", "CSR_N_FRAGS = 0x0134"),
}


def faulty_host(x) -> Path:
    file, old, new = HOST_FAULTS[x.name]
    d = x.run / "host"
    shutil.copytree(_SW / "host", d, ignore=shutil.ignore_patterns("build*"))
    s = (d / file).read_text()
    need(s.count(old) == 1, f"{file}: the text to change occurs {s.count(old)} times")
    (d / file).write_text(s.replace(old, new))
    r = subprocess.run(["make", "-j4", "-C", str(d)], capture_output=True, text=True)
    need(r.returncode == 0, f"the build of the faulty km_host failed: {r.stderr[-800:]}")
    diff = subprocess.run(["diff", "-u", _SW / "host" / file, d / file], capture_output=True, text=True).stdout
    (x.evd / f"{x.name}.diff").write_text("".join(ln for ln in diff.splitlines(True) if ln[:3] not in ("---", "+++")))
    return d / "build" / "km_host"


def sticky(x) -> list[str]:
    """The card's error bits as the fault left them."""
    st, buf = x.card.status(), x.card.buf_status()
    return [k for k in K.STATUS_ERRORS if st[k]] + [k for k in K.KBUF_STICKY if buf[k]]


def neg_host(x):
    """Caught means: by the sign that this fault must give, not by any failure. The unchanged tool passes first, on the same card
    and with the same limits, so a timeout is the fault's and not the machine's."""
    host = faulty_host(x)
    with_hmp(x)
    data, c = Data(x.work, "hmp"), x.card
    good_host(x, "control", data, frags=200, trace=True, timeout_s=NEG_WAIT_S)
    if x.name == "neg_host_offset_n_frags":
        c.write_cfg({"N_FRAGS": 37})
    b0, gos = c.buf_status(), c.rd(K.CSR_GO_COUNT)
    rc, said, bad = run_host(x, "faulty", data, frags=200, trace=True, host=host, timeout_s=NEG_WAIT_S)
    left, b1, went = sticky(x), c.buf_status(), c.rd(K.CSR_GO_COUNT) - gos
    last = said.splitlines()[-1] if said else ""
    text = f"exit {rc}: {last!r} {bad[:3]}; error bits on the card {left}"

    def sign(ok, what):
        need(ok, f"not caught as it must be ({what}): {text}; km_buf before {b0}, after {b1}")
        return f"caught: {what}; {text}"
    if x.name == "neg_host_early_doorbell":
        return sign(rc in (1, 5) and "WR_LAG" in left, "stale input was streamed, and the card shows WR_LAG")
    if x.name == "neg_host_lost_doorbell":
        lag = b1["IN_WR"] - b1["IN_HEAD"]
        return sign(rc == 1 and "after batch 1's input KB_IN_WR is" in last and lag > 0 and not left, "km_host sees IN_WR ahead of IN_HEAD at the batch's end")
    if x.name == "neg_host_lost_count":
        return sign(rc == 1 and "timeout: no records arrive" in last and went == 2 and "FRAMING_ERR" in left,
                    "batch 1 ran on batch 2's count: FRAMING_ERR in batch 1, then no records")
    if x.name == "neg_host_offset_lines":
        wrong = [re.fullmatch(r"batch \d+: LINES\[(\d)\] is (\d+), not \d+", m) for m in bad]
        look = [str(v["LOOKUPS%d" % ch]) for v in json.loads(Path(f"{x.run / 'faulty'}.counters").read_text())["batches"] for ch in range(K.NCH)]
        return sign(rc == 0 and wrong and all(wrong) and all(m[2] in look for m in wrong), "LINES alone is wrong, and holds LOOKUPS; km_host itself says nothing")
    if x.name == "neg_host_offset_n_frags":
        return sign(rc == 5 and "37 of 200 fragments" in last and c.rd(K.CSR_N_FRAGS) == 37, "the card ran the 37 fragments it had before")
    # the wrong OUT_TAIL: the run is right, because its output fits the ring; the ring is not released
    moved = b1["OUT_HEAD"] - b0["OUT_HEAD"]
    need(rc == 0 and not bad and not left, f"the run with the lost output doorbells: {text}")
    rc, said, bad = run_host(x, "next", data, frags=200, trace=True, timeout_s=NEG_WAIT_S)
    text = f"the run itself is right; the next, unchanged km_host: exit {rc}: {said!r}"
    return sign(rc == 1 and "the card is not idle and empty" in said and moved > 0 and b1["OUT_TAIL"] == b0["OUT_TAIL"],
                f"OUT_TAIL stayed at {b1['OUT_TAIL']} while {moved} beats came out")


class EarlyDoorbell(SimCard):
    """Rings IN_HEAD for a chunk before it writes it."""

    def _dma_w(self, gaddr, data):
        if gaddr >= K.KBUF_MEM:
            self.wr(K.KBUF_BAR + K.KB_IN_HEAD, self.rd(K.KBUF_BAR + K.KB_IN_HEAD) + len(data) // K.BEAT)
        return super()._dma_w(gaddr, data)


class LostDoorbell(SimCard):
    lost = False

    def wr(self, addr, v):
        if addr == K.KBUF_BAR + K.KB_IN_HEAD and not self.lost:
            self.lost = True
            return
        super().wr(addr, v)


def neg_card(x):
    """The same in km_card's place; caught means the same."""
    start(x)
    c, cases = x.card, set_cases("synth", "db")
    if x.name in ("neg_card_offset_l2", "neg_card_offset_tax"):
        if x.name == "neg_card_offset_l2":                      # 0x0134: no register, so the write is lost
            K.CFG_REGS["L2"], want = (0x0134, 28), "L2 reads back 0xdeadc0de, not"
        else:
            K.CSR_TAX_DATA, want = K.CSR_TAX_DATA + 4, "TAX_ADDR reads 0 after the write of node"
        try:
            load(x, "sparse", VECTORS / "synth" / "db")
        except K.CardError as e:
            l2 = c.rd(0x012C)                                   # the RTL's L2, by its number
            need(want in str(e) and (l2 == 0 or x.name != "neg_card_offset_l2"), f"not caught as it must be ({want}): {e}; L2 {l2:#x}")
            return f"caught by km_load: {str(e)[:200]}"
        raise Failed("km_load loaded the table with the wrong offset")
    load(x, "sparse", VECTORS / "synth" / "db")
    batch(x, cases, True, 1.0)                                  # the unchanged control, with the fault's time limit
    c.close()
    c = x.card = (EarlyDoorbell if x.name == "neg_card_early_doorbell" else LostDoorbell)(x.sim.sock)
    b0, exp = c.buf_status(), C.expected_of_cases(cases)
    try:
        packed = b"".join(bytes.fromhex(q["fragment_hex"]) for q in cases)
        rec, info = c.run_batch(packed, len(cases), True, 1.0)
        said, bad = "", judge_batch(exp, True, rec, info)
    except K.CardError as e:
        said, bad = f"{type(e).__name__}: {str(e)[:120]}", []
    left, b1 = sticky(x), c.buf_status()
    text = f"run_batch: {said!r}, checker: {[b[:160] for b in bad[:3]]}; error bits on the card {left}"
    if x.name == "neg_card_early_doorbell":
        need((said or bad) and "WR_LAG" in left, f"not caught as it must be (WR_LAG): {text}")
        return f"caught: stale input was streamed, and the card shows WR_LAG; {text}"
    lag = b1["IN_WR"] - b1["IN_HEAD"]
    need("BatchTimeout" in said and "622 of 622 input beats sent, 0 output" in said and b1["IN_HEAD"] == b0["IN_HEAD"] and lag == 622 and not left,
         f"not caught as it must be (all input sent, none handed over): {text}; km_buf {b1}")
    return f"caught: 622 beats written and none handed over; {text}"


CARD_FAULTS = ("neg_card_early_doorbell", "neg_card_lost_doorbell", "neg_card_offset_l2", "neg_card_offset_tax")
CASES = {"vectors": case_vectors, "full": case_full, "host": case_host, "long": case_long, "ring_cut": case_ring_cut, "starve": case_starve, "full_ring": case_full_ring, "early_end": case_early_end, "escalate": case_escalate, "card": case_card,
         **dict.fromkeys(HOST_FAULTS, neg_host), **dict.fromkeys(CARD_FAULTS, neg_card)}


def run_case(a) -> str:
    x = SimpleNamespace(name=a.name, work=Path(a.work), evd=Path(a.evd), run=Path(a.work) / "run" / a.name)
    x.run.mkdir(parents=True)
    with LiveSim(BIN, x.evd / f"{a.name}.sim.log") as x.sim:
        x.card = SimCard(x.sim.sock)
        t0 = time.monotonic()
        try:
            said = CASES[a.name](x)
        except SimGone as e:
            raise Failed(f"{e}; {x.sim.tail()}") from e
        end = x.sim.finish()
        i = x.sim.info
        (x.evd / f"{a.name}.info.json").write_text(json.dumps(i, indent=1) + "\n")
        wrong = {k: i[k] for k in ("ddr4_unwritten_read", "dma_before_calib", "out_of_map", "h2c_slverr", "c2h_slverr", "unloaded0", "unloaded1",
                                   "unloaded2", "unloaded3") if i[k]}
        need(not wrong or a.name.startswith("neg_"), f"the shell counted {wrong}")
        print(end)
        print(f"TIME {i['cycles']} cycles in {time.monotonic() - t0:.0f} s of wall time: {x.sim.rate():.0f} cycles/s (sim)")
    return said


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("cmd", choices=("prep", "case", "names"))
    for o in ("--work", "--evd", "--name"):
        ap.add_argument(o)
    a = ap.parse_args(argv)
    if a.cmd == "names":
        print(*CASES)
        return 0
    label = a.name or a.cmd
    try:
        said = prep(a) if a.cmd == "prep" else run_case(a)
    except (Failed, K.CardError, subprocess.TimeoutExpired) as e:
        print(f"FAIL {label}: {type(e).__name__}: {e}")
        return 1
    print(f"OK {label}: {said}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
