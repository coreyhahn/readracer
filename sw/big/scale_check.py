# SPDX-License-Identifier: Apache-2.0
"""The host side at more than 100 million pairs, without a card and without new data.

  scale_check.py make DIR [--copies 13]     hmp_mock's 8 M pairs, their expected records and the oracle's lines, repeated
  scale_check.py run DIR [--trace] [--backend file|stub] [--threads 16]
                                            km_host on it, then km_session's and km_check's own functions on the result

DIR is on tmpfs and is the caller's to delete: 13 copies are 56 GB of FASTQ and 13 GB of records, and an output pass writes about 23 GB
more. Nothing here is a measurement of the card: the records come from files. The stub back end is km_host's memory-backed card
with the ring pointers started below 2^32, so they wrap in the run."""
from __future__ import annotations

import argparse
import hashlib
import json
import resource
import shutil
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import numpy as np

CORE = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(CORE / "sw"), str(CORE / "ref")]
import km_check as C  # noqa: E402
import km_load  # noqa: E402
import km_session as S  # noqa: E402
from expect_cut import Expected  # noqa: E402
from kmer.k2db import K2Db  # noqa: E402

NAME = "hmp_mock_8M_main_paired"
DB = CORE / "data" / "index_main" / "db"


def say(what, t0):
    rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1e6
    print(f"{what}: {time.monotonic() - t0:.1f} s, this process's peak {rss:.1f} GB", flush=True)


def make(d, copies):
    d.mkdir()
    for m in (1, 2):
        data = (CORE / "data" / "reads" / "hmp_mock" / f"hmp_mock_8000000_{m}.fastq").read_bytes()
        with open(d / f"big_{m}.fastq", "wb") as f:
            for _ in range(copies):
                f.write(data)
        del data
    src = CORE / "data" / "expect" / NAME
    one = np.fromfile(src / "calls.bin", "<u4").reshape(-1, 4)
    n, first = len(one), one[:, 0].copy()
    trace = (src / "trace.bin").read_bytes()
    with open(d / "calls.bin", "wb") as f, open(d / "trace.bin", "wb") as g:
        for i in range(copies):
            one[:, 0] = first + i * n
            one.tofile(f)
            g.write(trace)
    c = json.loads((src / "counts.json").read_text())
    for k in ("n", "bases", "kmers", "hit_groups", "classified", "escalated", "escalated_classified"):
        if k in c:
            c[k] *= copies
    for k in ("lookups", "lines"):
        c[k] = [x * copies for x in c[k]]
    h, lines = hashlib.sha256(), (CORE / "data/model_out/compare" / NAME / "oracle_t1.txt").read_bytes()
    for _ in range(copies):
        h.update(lines)
    c["oracle_lines_sha256"], c["copies"] = h.hexdigest(), copies
    (d / "counts.json").write_text(json.dumps(c))
    km_load.write_extid(K2Db(str(DB)), d / "extid")
    print(f"{d}: {c['n']} pairs, {sum(f.stat().st_size for f in d.iterdir()) / 1e9:.1f} GB", flush=True)


def expected(d):
    c = json.loads((d / "counts.json").read_text())
    src, k = CORE / "data" / "expect" / NAME, c["copies"]
    off = np.load(src / "trace_off.npy")
    return Expected(c["n"], c, (d / "calls.bin").read_bytes(), np.tile(np.load(src / "chan_mask.npy"), k),
                    np.memmap(d / "trace.bin", np.uint8, "r"),
                    np.concatenate([[0], *(off[1:] + i * off[-1] for i in range(k))]))


def run(d, trace, backend, threads):
    out = d / "out"
    out.mkdir()
    exp = expected(d)
    files = S.host_files(out, "p", trace)
    back = (f"file:{d}/calls.bin" + f",{d}/trace.bin" * trace if backend == "file" else
            f"stub:calls={d}/calls.bin" + f",trace={d}/trace.bin" * trace + ",ptr=0xF0000000")
    cmd = S.host_command(SimpleNamespace(km_host=S.Site.km_host, backend=back), [d / "big_1.fastq", d / "big_2.fastq"], DB, d / "extid",
                         files, threads=threads, batch_frags=262144, trace=trace, chunk=1 << 20)
    t = time.monotonic()
    p = subprocess.run(["/usr/bin/time", "-f", "km_host: %e s, peak resident %M kB", *cmd], capture_output=True, text=True)
    print(p.stderr.strip()[-600:], f"exit {p.returncode}", flush=True)
    if p.returncode:
        return 1
    say("km_host with its start and exit", t)
    t = time.monotonic()
    st, bad = json.loads(files["stamps"].read_text()), []
    co = json.loads(files["counters"].read_text())
    if (st["n_frags"], st["bases"]) != (exp.n, exp.counts["bases"]):
        bad.append(f"stamps: {st['n_frags']} pairs, {st['bases']} bases")
    if sum(b["n_frags"] for b in co["batches"]) != exp.n:
        bad.append("the batches' fragments do not add up")
    print(f"pairs {st['n_frags']}, bases {st['bases']}, batches {len(co['batches'])}, transfers {len(st['transfers'])}, "
          f"in the clock {(st['t1_ns'] - st['t0_ns']) / 1e9:.1f} s", flush=True)
    calls = files["calls"].read_bytes()
    tr = Path(f"{files['calls']}.trace").read_bytes() if trace else None
    say("reading its files", t)
    t = time.monotonic()
    bad += [C.describe(m) for m in C.check_calls(calls, exp)[:3]] + C.check_framing(calls, tr, None, exp.n)
    if trace:
        bad += [C.describe(m) for m in C.check_trace(tr, exp)[:3]]
    sums = C.record_sums(calls)
    bad += [f"{k} {v}, not {exp.counts[k]}" for k, v in sums.items() if k in exp.counts and v != exp.counts[k]]
    say("records compared", t)
    if trace:
        t = time.monotonic()
        if (got := S.K.sha256_file(files["out"])) != exp.counts["oracle_lines_sha256"]:
            bad.append(f"the five columns' sha256 {got}")
        say("lines hashed", t)
    print("SIZES " + " ".join(f"{f.name}={f.stat().st_size}" for f in sorted(out.iterdir())), flush=True)
    shutil.rmtree(out)
    print("SCALE " + ("FAIL " + "; ".join(bad) if bad else "OK"), flush=True)
    return bool(bad)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("what", choices=("make", "run"))
    ap.add_argument("dir", type=Path)
    ap.add_argument("--copies", type=int, default=13)
    ap.add_argument("--trace", action="store_true")
    ap.add_argument("--backend", choices=("file", "stub"), default="file")
    ap.add_argument("--threads", type=int, default=16)
    a = ap.parse_args()
    return make(a.dir, a.copies) if a.what == "make" else run(a.dir, a.trace, a.backend, a.threads)


if __name__ == "__main__":
    sys.exit(main())
