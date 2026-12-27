# SPDX-License-Identifier: Apache-2.0
"""km_session `measure` from end to end on more than 100 million pairs with the tests' fake card: no card, no measurement.

  agentctl run --group fpga --nice 19 --mem 100G -- .venv-labhost/bin/python -m sw.tests.scale_session DIR [--pairs 110000000] [--wrong]

DIR (new, on tmpfs) gets the short pairs of the synthetic set that do not escalate, repeated, with the records of the Python model repeated as well. km_session
then stages, runs the real km_host on its stub back end three times and once with TRACE, and judges every record. The counters and the even
transfer times, which the stub does not have, are put in; the staged reads are links, to stay below 100 GB. --wrong: every TRACE and CALL record of the last pass is wrong, the largest failure there is."""
import argparse
import hashlib
import json
import os
import resource
import shutil
import sys
import tempfile
import time
from pathlib import Path

import numpy as np

CORE = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(CORE / "sw"), str(CORE / "ref")]
import expect_cut  # noqa: E402
import km_card as K  # noqa: E402
import km_check as C  # noqa: E402
import km_load  # noqa: E402
import km_session as S  # noqa: E402
from kmer import vecfmt  # noqa: E402
from sw.tests import test_km_session as T  # noqa: E402


def repeat(src, dst, copies, block=4096):
    data = src.read_bytes()
    with open(dst, "wb") as f:
        for _ in range(copies // block):
            f.write(data * block)
        f.write(data * (copies % block))


def big_cut(d, db, small, copies):
    """small: S.Config of the few pairs. The same config of `copies` times as many."""
    fq = tuple(d / f"big_{m}.fastq" for m in (1, 2))
    for a, b in zip(small.fq, fq):
        repeat(a, b, copies)
    e, out = expect_cut.load_expected(small.expected), d / "expect"
    out.mkdir()
    calls = np.tile(np.frombuffer(e.calls, "<u4").reshape(-1, 4), (copies, 1))
    calls[:, 0] = np.arange(len(calls))
    calls.tofile(out / "calls.bin")
    repeat(small.expected / "trace.bin", out / "trace.bin", copies)
    off = np.diff(e.trace_off)
    np.save(out / "trace_off.npy", np.concatenate([[0], np.cumsum(np.tile(off, copies))]))
    np.save(out / "chan_mask.npy", np.tile(e.chan_mask, copies))
    c = dict(e.counts)
    for k in ("n", *expect_cut.SUMS):
        c[k] *= copies
    for k in ("lookups", "lines"):
        c[k] = [x * copies for x in c[k]]
    lines, h = b"".join(T.output_line(db, f[0].id, [len(m.seq) for m in f], T.classify_fragment(db, [m.seq for m in f], T.Params())).encode() + b"\n"
                        for f in T.read_fragments([str(x) for x in small.fq], paired=True)), hashlib.sha256()
    assert hashlib.sha256(lines).hexdigest() == e.counts["oracle_lines_sha256"]
    for _ in range(copies):
        h.update(lines)
    sha = expect_cut.sha256_file
    c.update(oracle_lines_sha256=h.hexdigest(), reads_sha256={f.name: sha(f) for f in fq}, calls_sha256=sha(out / "calls.bin"),
             trace_sha256=sha(out / "trace.bin"), trace_off_sha256=sha(out / "trace_off.npy"), chan_mask_sha256=sha(out / "chan_mask.npy"))
    (out / "counts.json").write_text(json.dumps(c))
    proof = d / "proof.sha256"
    proof.write_text(f"{h.hexdigest()}  repeated\n")
    return S.Config("big", "synthetic", f"repeated_{c['n']}", fq, "small", small.db, out, proof, None), c


def counters(path, c):
    """The stub's counters file with the counters of a card: the expected sums, spread over the batches."""
    j = json.loads(path.read_text())
    n, done = len(j["batches"]), 0
    for i, b in enumerate(j["batches"]):
        flat = {k: 0 for k in (*K.COUNTERS64, *K.COUNTERS32)} | {f"{k}{x}": 0 for k in S.C._CHAN for x in range(4)}
        flat.update(ENG_CYC=1, FRAGS_IN=b["n_frags"], CALLS_OUT=b["n_frags"])
        done += b["n_frags"]
        if i == n - 1:
            flat["BASES"] = c["bases"]
            for x in range(4):
                flat[f"LOOKUPS{x}"], flat[f"LINES{x}"] = c["lookups"][x], c["lines"][x]
        b.update(flat)
    path.write_text(json.dumps(j))


def even(path):
    j = json.loads(path.read_text())
    step = (j["t1_ns"] - j["t0_ns"]) // (len(j["transfers"]) + 1)
    for i, t in enumerate(j["transfers"]):
        t["t_ns"] = j["t0_ns"] + step * (i + 1)
    path.write_text(json.dumps(j))
    return j


def link_hashed(src, dst, copy=S.copy_hashed):
    if src.suffix != ".fastq":
        return copy(src, dst)
    os.link(src, dst)
    return K.sha256_file(dst)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("dir", type=Path)
    ap.add_argument("--pairs", type=int, default=110_000_000)
    ap.add_argument("--wrong", action="store_true")
    a = ap.parse_args()
    a.dir.mkdir()
    root = Path(tempfile.mkdtemp(dir=a.dir))
    ref = __import__("importlib.util").util
    spec = ref.spec_from_file_location("km_ref_conftest", CORE / "ref" / "tests" / "conftest.py")
    m = ref.module_from_spec(spec)
    spec.loader.exec_module(m)
    m.write_synth_bundle(root, "small")
    db = root / "small" / "db"
    cases = [c for c in json.loads((CORE / "tb/vectors/synth/cases.json").read_text())["cases"] if c["db"] == "db" and not c["expected"]["escalate"]
             and sum(c["seq_lens"]) <= 75]
    cases = cases[:len(cases) // 2 * 2]
    seqs = [vecfmt.parse_fragment(c["fragment_hex"])[0] for c in cases]
    for k, part in ((1, seqs[::2]), (2, seqs[1::2])):
        (root / f"c_{k}.fastq").write_bytes(b"".join(b"@r%d/%d\n%s\n+\n%s\n" % (i, k, s, b"I" * len(s)) for i, s in enumerate(part)))
    fq = (root / "c_1.fastq", root / "c_2.fastq")
    one = expect_cut.run(db, fq, root / "one", jobs=1, trace=True)
    assert one["escalated"] == 0
    t = time.monotonic()
    cfg, c = big_cut(root, T.K2Db(str(db)), S.Config("s", "", "", fq, "small", db, root / "one", root, None), a.pairs // one["n"] + 1)
    print(f"made {c['n']} pairs in {time.monotonic() - t:.0f} s: {sum(f.stat().st_size for f in cfg.fq) / 1e9:.1f} GB of FASTQ, "
          f"{(cfg.expected / 'trace.bin').stat().st_size / 1e9:.1f} GB of TRACE", flush=True)
    build = T.make_build(root)
    site = T.FakeSite(root, [cfg])
    site.reserve_bytes = 0
    S.copy_hashed, n = link_hashed, []
    site.km_host = S.Site.km_host

    def run_host(cmd, card, log, stop=None):
        n.append(1)
        cmd = list(map(str, cmd))
        trace, e = "--trace" in cmd, cfg.expected
        cmd[cmd.index("--backend") + 1] = f"stub:calls={e}/calls.bin" + f",trace={e}/trace.bin" * trace + ",ptr=0xF0000000"
        t0 = time.monotonic()
        with open(log, "ab") as f:
            rc = T.subprocess.run(cmd, stdout=f, stderr=T.subprocess.STDOUT).returncode
        print(f"km_host run {len(n)}{' with TRACE' * trace}: exit {rc}, {time.monotonic() - t0:.1f} s", flush=True)
        if rc == 0:
            counters(Path(cmd[cmd.index("--counters") + 1]), c)
            j = even(Path(cmd[cmd.index("--stamps") + 1]))
            card.go_count += j["n_frags"] // j["batch_frags"] + (j["n_frags"] % j["batch_frags"] > 0)
            print(f"  in the clock {(j['t1_ns'] - j['t0_ns']) / 1e9:.1f} s, {j['n_frags']} pairs", flush=True)
            if a.wrong and trace:
                for f, w, at in ((Path(cmd[cmd.index("--calls") + 1]), 16, 4), (Path(cmd[cmd.index("--calls") + 1] + ".trace"), 8, 0)):
                    x = np.memmap(f, np.uint8, "r+")
                    x[at::w] ^= 1
        return rc
    site.run_host = run_host
    v = T.session(T.FakeSite(root), build, "vectors", name="vec")
    assert v.rc == 0, v.rec["failures"]
    t = time.monotonic()
    r = T.session(site, build, "measure", "--config", "big", "--batch-frags", "262144", "--threads", "16", "--chunk", str(1 << 20), name="big")
    print(f"km_session exit {r.rc} in {time.monotonic() - t:.0f} s; peak resident {resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1e6:.1f} GB")
    if r.rec:
        for x in r.rows:
            print("row", {k: x[k] for k in ("pass", "trace", "fragments", "bases", "batches", "classified", "call_mismatches", "output_ok", "valid", "failed_checks")})
        print("failures", [str(f)[:300] for f in r.rec["failures"]])
        print("evidence bytes", sum(f.stat().st_size for f in r.evd.rglob("*") if f.is_file()))
    good = r.rc == (1 if a.wrong else 0)
    shutil.rmtree(a.dir)
    print("SCALE SESSION", "OK" if good else "FAIL")
    return not good


if __name__ == "__main__":
    sys.exit(main())
