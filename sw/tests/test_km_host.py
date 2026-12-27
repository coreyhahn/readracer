# SPDX-License-Identifier: Apache-2.0
"""km_host (sw/host) against the Python reader, packer, model and the oracle's stored output. No card.

KM_HOST selects the binary (default sw/host/build/km_host); KM_HOST_QUICK=1 leaves out the 1,000,000-pair tests, for the
sanitizer builds. The large tests put their files in /dev/shm; those marked main_index map the 16 GB index (the model behind
--escalate-cmd) and run as pyproject.toml says: agentctl run --group fpga --mem 40G -- ... -m "main_index or not main_index".
"""
import dataclasses
import fcntl
import hashlib
import importlib.util
import json
import os
import random
import re
import shutil
import signal
import struct
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import pytest

CORE = Path(__file__).resolve().parents[2]
for p in (CORE / "ref", CORE / "sw"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

import km_load  # noqa: E402
from kmer import vecfmt  # noqa: E402
from kmer.classify import Params, classify_fragment, output_line  # noqa: E402
from kmer.k2db import K2Db  # noqa: E402
from kmer.reads import pack4, read_fragments  # noqa: E402

# ref/tests/conftest.py by its path: sw/tests has a conftest of its own
_spec = importlib.util.spec_from_file_location("km_ref_conftest", CORE / "ref" / "tests" / "conftest.py")
_ref_conftest = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_ref_conftest)
write_db = _ref_conftest.write_db

BIN = Path(os.environ.get("KM_HOST", CORE / "sw" / "host" / "build" / "km_host"))
QUICK = bool(os.environ.get("KM_HOST_QUICK"))
DATA = CORE / "ref" / "tests" / "data"
READS = CORE / "data" / "reads"
COMPARE = CORE / "data" / "model_out" / "compare"
big = pytest.mark.skipif(QUICK, reason="KM_HOST_QUICK: a sanitizer build, small inputs only")


@pytest.fixture(scope="session", autouse=True)
def built():
    if "KM_HOST" not in os.environ:
        subprocess.run(["make", "-C", str(CORE / "sw" / "host")], check=True, capture_output=True)


@pytest.fixture
def shm():
    d = Path(tempfile.mkdtemp(prefix="km_host_test_", dir="/dev/shm"))
    yield d
    shutil.rmtree(d)


def run(*args, code=0, env=None, **kw):
    if "--host-ring" not in args:  # the smallest: the default's 256 MiB are touched before every run
        args = (*args, "--host-ring", 64 << 20)
    p = subprocess.run([str(BIN), *map(str, args)], capture_output=True, timeout=600,
                       env=None if env is None else {**os.environ, **env}, **kw)
    assert p.returncode == code, (p.returncode, p.stdout, p.stderr.decode(errors="replace")[-3000:])
    return p


def fq_args(fq1, fq2=None):
    return ["--fq1", fq1] + (["--fq2", fq2] if fq2 else [])


def do_pack(tmp, fq1, fq2=None, n=262144, extra=(), tag="p"):
    out, bat = tmp / f"{tag}.bin", tmp / f"{tag}.txt"
    p = run("pack", *fq_args(fq1, fq2), "--batch-frags", n, "--out", out, "--batches", bat, *extra)
    return out, [tuple(map(int, x.split())) for x in bat.read_text().splitlines()], p.stdout.decode()


def classify(tmp, fq1, fq2, extid, backend, *extra, trace=False, code=0, env=None, tag="c", out=None):
    f = {k: tmp / f"{tag}.{k}" for k in ("out", "calls", "stamps", "counters")}
    p = run("classify", *fq_args(fq1, fq2), "--extid", extid, *(() if "--threads" in extra else ("--threads", 4)),
            "--out", out or f["out"], "--calls", f["calls"], "--stamps", f["stamps"], "--counters", f["counters"],
            "--backend", backend, *(["--trace"] if trace else []), *extra, code=code, env=env)
    f["p"] = p
    return f


def escalate_cmd(db):
    return f"exec {sys.executable} -I {CORE / 'sw' / 'km_escalate.py'} --db {db}"


def cols4(b: bytes) -> bytes:
    return b"".join(b"\t".join(x.split(b"\t")[:4]) + b"\n" for x in b.splitlines(keepends=True))


# --------------------------------------------------------------------------------------------- the reader

FQ = b"".join(b"@r%d/1 x\n%s\n+\n%s\n" % (i, b"ACGTN"[i % 5:] * (i % 7 + 1), b"@" * (len(b"ACGTN"[i % 5:]) * (i % 7 + 1)))
              for i in range(400))
CRAFTED = {
    "multiline_fa": b">r1 comment here\nACGT\n\nAC\nGT\n>r2\nTT\n",
    "crlf_fa": b">r1\r\nACGT\r\nACGT\r\n",
    "crlf_fq": b"@q\r\nACGT\r\n+\r\nIIII\r\n@q2 z\r\nAC\r\n+\r\nII\r\n",
    "multiline_fq": b"@q\nAC\nGT\n+\nII\nII\n@z\nA\n+\nI\n",
    "cr_first": b">r\n\r\nACGT\n", "double_cr": b">r\nAC\n\r\r\n", "inner_cr": b"@r\nA\rC\n+\nIII\n",
    "cr_seq_only": b"@a\nACG\r\n+\nIIII\n@b\nAC\n+\nII\n", "cr_qual_only": b"@a\nACG\n+\nIII\r\n@b\nAC\n+\nII\n",
    "cr_qual_same_len": b"@a\nACGT\n+\nIII\r\n@b\nAC\n+\nII\n@c\nA\n+\nI\n",
    "one_base_cr_qual": b"@a\nA\n+\n\r\n@b\nAC\n+\nII\n",
    "header_ws": b"@\tname\nAC\n+\nII\n@ sp\nGG\n+\nII\n@a\tb c\nTT\n+\nII\n@v\x0bw\nT\n+\nI\n@f\x0cw\nT\n+\nI\n",
    "leading_text": b"junk\n@r\nAC\n+\nII\n", "leading_nl": b"\n@r\nAC\n+\nII\n", "trailing_nl": b"@r\nAC\n+\nII\n\n\n",
    "fasta_after_fastq": b"@r\nAC\n+\nII\n>s\nGG\nTT\n", "empty_fq_record": b"@e\n\n+\n\n@f\nAC\n+\nII\n",
    "plus_text": b"@r\nAC\n+r again\nII\n@s\nAC\n+s\n@+\n", "no_final_nl": b"@r\nAC\n+\nII\n@s\nACG\n+\n@@@",
    # a quality of the sequence's length in bytes, but on two lines: the newline early, and in the last few bytes
    "qual_split_early": b"@a\n" + b"ACGTA" * 14 + b"\n+\n" + b"I" * 20 + b"\n" + b"I" * 49 + b"\n@b\nAC\n+\nII\n@c\nGG\n+\nII\n",
    "qual_split_late": b"@a\n" + b"ACGTA" * 14 + b"\n+\n" + b"I" * 66 + b"\n" + b"I" * 3 + b"\n@b\nAC\n+\nII\n@c\nGG\n+\nII\n",
    "bad_qual_mid": b"@a\nAC\n+\nII\n@b\nAC\n+\nIII\n@c\nGG\n+\nII\n",
    "bad_qual_first": b"@b\nAC\n+\nIII\n@c\nGG\n+\nII\n", "short_qual": b"@a\nACGT\n+\nII\n@b\nGG\n+\nII\n@c\nTT\n+\nII\n",
    "plus_at_eof": b"@a\nAC\n+\nII\n@b\nAC\n+", "cut_seq": b"@a\nAC\n+\nII\n@b\nAC", "cut_id": b"@a\nAC\n+\nII\n@b",
    "at_only": b"@a\nAC\n+\nII\n@", "empty": b"", "no_record": b"ACGT\n",
    "all_bytes": b"@x\n" + bytes(b for b in range(256) if b not in (10, 13, 0x3E, 0x2B, 0x40)) + b"\n+\n" + b"I" * 251 + b"\n",
    "id_latin1": b"@\xe9\xff\x01/1 q\nACGT\n+\nIIII\n",
    "strict": FQ, "strict_then_multiline": FQ + b"@m\nAC\nGT\n+\nIIII\n" + FQ, "strict_then_crlf": FQ + b"@m\r\nACGT\r\n+\r\nIIII\r\n" + FQ,
    "strict_nl": FQ + b"\n", "strict_many_nl": FQ + b"\n" * 700, "strict_nl_cr": FQ + b"\n\r\n", "only_nl": b"\n" * 90,
    "blank_between": FQ + b"\n\n" + FQ, "nl_then_text": FQ + b"\n" * 80 + b"junk\n",
    "long_records": b"".join(b"@l%d\n%s\n+\n%s\n" % (i, b"ACGTT" * (i * 37 % 700 + 1), b"@" * (5 * (i * 37 % 700 + 1))) for i in range(60)),
    "strict_then_bad": FQ + b"@m\nACGT\n+\nIIIII\n" + FQ, "page": b"@p\n" + b"A" * 2044 + b"\n+\n" + b"I" * 2044 + b"\n",
}


def expected(fq1, fq2):
    frags = list(read_fragments([str(p) for p in (fq1, fq2) if p], paired=fq2 is not None))
    return frags, b"".join(pack4(*(m.seq for m in f)) for f in frags)


def check_reader(tmp, fq1, fq2, extid, segments, inputs=("mmap", "pread")):
    """Packed bytes and batches from `pack`; ids and lengths from the lines of `classify` on made-up records."""
    frags, want = expected(fq1, fq2)
    lens = [len(pack4(*(m.seq for m in f))) for f in frags]
    paired = fq2 is not None
    (tmp / "calls").write_bytes(b"".join(vecfmt.call_record(i, 0, 0, 0, 8 * paired) for i in range(len(frags))))
    lines = b""
    for f in frags:
        rid = f[0].id
        if paired and len(rid) > 2 and rid[-2:] in ("/1", "/2"):
            rid = rid[:-2]
        lines += f"U\t{rid}\t0\t{'|'.join(str(len(m.seq)) for m in f)}\n".encode("latin-1")
    for seg, how in ((s, i) for s in segments for i in inputs):
        out, bat, _ = do_pack(tmp, fq1, fq2, n=7, extra=("--segment", seg, "--threads", 3, "--input", how), tag=f"p{seg}{how}")
        assert out.read_bytes() == want, (fq1, fq2, seg, how)
        assert bat == [(len(lens[i:i + 7]), sum(lens[i:i + 7]), 0) for i in range(0, len(lens), 7)]
        r = classify(tmp, fq1, fq2, extid, f"file:{tmp / 'calls'}", "--segment", seg, "--input", how, tag=f"c{seg}{how}")
        assert r["out"].read_bytes() == lines, (fq1, fq2, seg, how)
        s = json.loads(r["stamps"].read_text())
        assert (s["n_frags"], s["bases"]) == (len(frags), sum(len(m.seq) for f in frags for m in f))


@pytest.fixture
def ext0(tmp_path):
    p = tmp_path / "extid0"
    p.write_bytes(struct.pack("<2Q", 0, 1))
    return p


def test_reader_inputs(tmp_path, ext0):
    """Review Focus 3: every file of ref/tests/data, alone and in every pair, and the corner cases of the reader."""
    files = sorted(p for p in DATA.iterdir() if p.is_file())
    assert len(files) == 12
    n = 0
    for a in files:
        for b in [None, *files]:
            d = tmp_path / f"d{n}"
            d.mkdir()
            check_reader(d, a, b, ext0, (1 << 20, 64) if b is None or a.name[:4] == b.name[:4] else (257,))
            n += 1


@pytest.mark.parametrize("name", sorted(CRAFTED))
def test_reader_crafted(tmp_path, ext0, name):
    f, g = tmp_path / "a.fx", tmp_path / "g.fq"
    f.write_bytes(CRAFTED[name])
    g.write_bytes(FQ)
    for i, (a, b) in enumerate(((f, None), (f, g), (g, f))):
        d = tmp_path / f"d{i}"
        d.mkdir()
        check_reader(d, a, b, ext0, (1 << 20, 61))


def test_reader_random(tmp_path, ext0):
    """Random damage to strict FASTQ: whichever reader takes it, the result is reads.py's."""
    rng = random.Random(10)
    for i in range(40 if QUICK else 150):
        d = tmp_path / f"d{i}"
        d.mkdir()
        for name in ("a", "b"):
            x = bytearray(FQ[: rng.randrange(200, len(FQ))])
            for _ in range(rng.choice((0, 0, 1, 1, 3))):
                j = rng.randrange(len(x))
                op = rng.randrange(3)
                if op == 0:
                    x[j] = rng.choice(b"\n\r@>+A ")
                elif op == 1:
                    del x[j:j + rng.randrange(1, 40)]
                else:
                    x[j:j] = rng.choice((b"\n", b"\r\n", b"\n@", b"\n+\n", b">"))
            (d / name).write_bytes(x)
        check_reader(d, d / "a", d / "b" if i % 3 else None, ext0, (rng.choice((50, 333, 4096)),))


def test_reader_kind(tmp_path):
    """The fast reader takes strict FASTQ to the end; anything else goes to the exact one."""
    for name, kind in (("strict", "fast"), ("no_final_nl", "fast"), ("plus_text", "fast"), ("trailing_nl", "fast"), ("strict_nl", "fast"),
                       ("strict_many_nl", "fast"), ("only_nl", "fast"), ("long_records", "fast"), ("blank_between", "exact"),
                       ("nl_then_text", "exact"), ("crlf_fq", "exact"),
                       ("strict_then_multiline", "exact"), ("multiline_fa", "exact")):
        f = tmp_path / name
        f.write_bytes(CRAFTED[name])
        for seg in (100, 1 << 20):
            for how in ("mmap", "pread"):
                got = do_pack(tmp_path, f, extra=("--segment", seg, "--input", how), tag=f"{name}{seg}{how}")[2]
                assert f"reader={kind}" in got, (name, seg, how)


def test_reader_edge(tmp_path):
    """--input pread: a record whose quality line ends exactly where the first window does (the segment's end + 512 bytes)."""
    f, seg = tmp_path / "e.fq", 4096
    head = FQ[:FQ.rindex(b"@r", 0, seg - 200)]
    n = (seg + 512 - len(head) - 60) // 2
    rec = b"@" + b"x" * (seg + 512 - len(head) - 2 * n - 5) + b"\n" + b"A" * n + b"\n+\n" + b"I" * n
    assert len(head) + len(rec) == seg + 512 and len(head) < seg
    f.write_bytes(head + rec + b"\n" + FQ)
    out, _, msg = do_pack(tmp_path, f, extra=("--segment", seg, "--input", "pread"))
    assert "reader=fast" in msg and out.read_bytes() == expected(f, None)[1]


def test_input_from_a_pipe(tmp_path):
    """Process substitution: an input that cannot be mapped."""
    f = tmp_path / "f.fq"
    f.write_bytes(FQ)
    subprocess.run(["bash", "-c", f"{BIN} pack --fq1 <(cat {f}) --batch-frags 100 --out {tmp_path}/o --batches {tmp_path}/b"],
                   check=True, capture_output=True)
    assert (tmp_path / "o").read_bytes() == expected(f, None)[1]


# ------------------------------------------------------------------------------------- the 1,000,000 cuts

CUTS = {s: tuple(READS / s / f"{s}_1000000_{m}.fastq" for m in (1, 2)) for s in ("hmp_mock", "zymo_mock")}


def py_pack_sha(args):
    fq1, fq2, n = args
    h = hashlib.sha256()
    bat, k, b, total = [], 0, 0, 0
    for f in read_fragments([str(p) for p in (fq1, fq2) if p], paired=fq2 is not None):
        x = pack4(*(m.seq for m in f))
        h.update(x)
        k, b, total = k + 1, b + len(x), total + 1
        if k == n:
            bat.append((k, b, 0))
            k = b = 0
    return h.hexdigest(), bat + ([(k, b, 0)] if k else []), total


@big
def test_pack_1M_cuts(shm):
    gone = [f for c in CUTS.values() for f in c if not f.is_file()]
    if gone:
        pytest.skip(f"{gone[0]} is not there (git-ignored data, sw/fetch_data.sh)")
    from concurrent.futures import ProcessPoolExecutor
    jobs = [(a, b, 262144) for s in CUTS for a, b in (CUTS[s], (CUTS[s][0], None))]
    with ProcessPoolExecutor(4) as ex:
        for i, ((a, b, n), (sha, bat, total)) in enumerate(zip(jobs, ex.map(py_pack_sha, jobs))):
            # 256 MiB, the default: the asked-for batches. 64 MiB: the packed cut goes round the ring, batches end early
            for ring, how in ((256, "mmap"), (64, "pread")):
                out, got, msg = do_pack(shm, a, b, n, extra=("--host-ring", ring << 20, "--input", how), tag=f"p{i}_{ring}")
                assert vecfmt.sha256_file(out) == sha and total == 1_000_000 and "reader=fast" in msg
                assert got == bat if ring == 256 else (sum(x[0] for x in got) == total and sum(x[1] for x in got) == sum(x[1] for x in bat))
                out.unlink()


@big
@pytest.mark.main_index
def test_threads_do_not_change_output(shm):
    lines = {}
    a, b = CUTS["zymo_mock"]
    exp, _, esc, _ = cut_case(shm, "zymo_mock", "paired")
    for t in (1, 7, 32):
        out, bat, _ = do_pack(shm, a, b, 100_000, extra=("--threads", t), tag=f"t{t}")
        r = classify(shm, a, b, shm / "extid", f"file:{exp}/calls.bin", "--threads", t, *esc, tag=f"c{t}")
        lines[t] = (vecfmt.sha256_file(out), bat, vecfmt.sha256_file(r["out"]), vecfmt.sha256_file(r["calls"]))
    assert lines[1] == lines[7] == lines[32]


def cut_case(tmp, cut, mode):
    """The records the model made for the cut (ref/expect_cut.py, main index), the oracle's stored lines, the model."""
    exp, db = CORE / "data" / "expect" / f"{cut}_1M_main_{mode}", CORE / "data" / "index_main" / "db"
    if not (exp / "counts.json").exists():
        pytest.skip(f"{exp} is missing: make it with ref/expect_cut.py --trace (Gate 2 Task 8)")
    km_load.write_extid(K2Db(str(db)), tmp / "extid")
    want = COMPARE / f"{cut}_main_{mode}" / "oracle_t1.txt"
    return exp, want, ("--escalate-cmd", escalate_cmd(db)), json.loads((exp / "counts.json").read_text())


@big
@pytest.mark.main_index
@pytest.mark.parametrize("mode", ("paired", "single"))
@pytest.mark.parametrize("cut", sorted(CUTS))
def test_lines_equal_oracle(shm, cut, mode):
    """Both cuts, main index: columns 1-4, and all five with TRACE, equal the oracle's stored output."""
    a, b = CUTS[cut] if mode == "paired" else (CUTS[cut][0], None)
    exp, oracle, esc, counts = cut_case(shm, cut, mode)
    want = oracle.read_bytes()
    r = classify(shm, a, b, shm / "extid", f"file:{exp}/calls.bin", "--threads", 16, *esc)
    assert r["out"].read_bytes() == cols4(want), "ORACLE MISMATCH, columns 1-4"
    assert r["calls"].read_bytes() == (exp / "calls.bin").read_bytes()
    assert json.loads(r["counters"].read_text())["escalate"] == counts["escalated"]
    r = classify(shm, a, b, shm / "extid", f"file:{exp}/calls.bin,{exp}/trace.bin", "--threads", 16, *esc, trace=True, tag="t")
    assert r["out"].read_bytes() == want, "ORACLE MISMATCH, TRACE"
    assert (shm / "t.calls.trace").read_bytes() == (exp / "trace.bin").read_bytes()


# --------------------------------------------------------------- records the model made: the committed vector sets

@pytest.mark.parametrize("name", ("synth", "edge", "layout", "paired", "real"))
def test_lines_equal_vector_sets(tmp_path, name):
    """The card's records and the oracle's lines of the committed cases (escalated ones: test_escalate_...)."""
    root = CORE / "tb" / "vectors" / name
    doc = json.loads((root / "cases.json").read_text())
    done = 0
    for db in sorted({c["db"] for c in doc["cases"]}):
        for paired in (False, True):
            cs = [c for c in doc["cases"] if c["db"] == db and c["paired"] == paired and not c["expected"]["escalate"]]
            if not cs:
                continue
            d = tmp_path / f"{db}{paired}"
            d.mkdir()
            mates = [vecfmt.parse_fragment(c["fragment_hex"]) for c in cs]
            fq = [d / "1.fa", d / "2.fa"][:1 + paired]
            for m, f in enumerate(fq):
                f.write_bytes(b"".join(vecfmt.fasta_record(c["record_id"], s[m]) for c, s in zip(cs, mates)))
            km_load.write_extid(vecfmt.SparseDb(root / db), d / "extid")
            (d / "calls").write_bytes(b"".join(struct.pack("<I", i) + bytes.fromhex(c["expected"]["call_hex"])[4:] for i, c in enumerate(cs)))
            (d / "trace").write_bytes(b"".join(bytes.fromhex("".join(c["expected"]["trace_hex"])) for c in cs))
            want = "".join(c["expected"]["oracle_line"] + "\n" for c in cs).encode("latin-1")
            for kind in ("file:{0}/calls,{0}/trace", "stub:calls={0}/calls,trace={0}/trace,in={0}/in"):
                r = classify(d, *fq, *([None] if not paired else []), d / "extid", kind.format(d), "--batch-frags", 13, trace=True, tag=kind[:4])
                assert r["out"].read_bytes() == want
            assert (d / "in").read_bytes().hex() == "".join(c["fragment_hex"] for c in cs)
            done += len(cs)
    assert done == sum(not c["expected"]["escalate"] for c in doc["cases"])


# ------------------------------------------------------------------------------------------- the model's lines

def small_case(tmp, n, paired, seed=1, special=()):
    """n random fragments against a tiny database, the records the card would return (T_MAX 8), the model's lines.
    special: {index: flag}: that fragment comes back with ESCALATE, OVERSIZE or PROBE_OVERRUN and a wrong call."""
    from kmer.cht import murmur_hash3
    from kmer.scanner import minimizers
    rng = random.Random(seed)
    path = write_db(tmp / "db0", {}, 1009)
    db0 = K2Db(str(path))
    seqs = []
    for i in range(n):
        k = rng.choice((0, 34, 35, 60, 101, 150))
        if dict(special).get(i) == 32:
            k = 17000
        seqs.append([bytes(rng.choice(b"ACGT" if rng.random() < .99 else b"N") for _ in range(k + (rng.randrange(3) if k else 0)))
                     for _ in range(1 + paired)])
    # a table that knows some of the minimizers
    cells = {}
    for f in seqs[: n // 2]:
        for s in f:
            for mz, _pos in minimizers(s[:200], db0.opts):
                if mz is None:
                    continue
                h = murmur_hash3(mz)
                if h % 1009 not in cells and len(cells) < 500:
                    cells[h % 1009] = (h >> 44, rng.randrange(1, 7))
    db = K2Db(str(write_db(tmp / "db", cells, 1009)))
    fq = [tmp / "1.fq", tmp / "2.fq"][:1 + paired]
    for m, f in enumerate(fq):
        # an empty sequence is not strict FASTQ: it exercises the exact reader too
        f.write_bytes(b"".join(b"@f%d/%d c\n%s\n+\n%s\n" % (i, m + 1, s[m], b"I" * len(s[m])) for i, s in enumerate(seqs)))
    calls, trace, lines = [], [], []
    for i, s in enumerate(seqs):
        r = classify_fragment(db, s, Params())
        line = output_line(db, f"f{i}/1", [len(x) for x in s], r)
        flag = dict(special).get(i, 0)
        flags = (r.classified and not flag) | paired << 3 | flag
        runs = vecfmt.trace_runs(r.taxa)
        if flag in (16, 32):
            flags, runs = flag, []
        calls.append(vecfmt.call_record(i, r.call if not flag else 6 * (flag == 4), 0, 0, flags))
        for code, k in runs:
            trace.append(vecfmt.trace_record(1 if code == "A" else 2 if code == "|" else 0, code if isinstance(code, int) else 0, k))
        trace.append(vecfmt.trace_record(3, 0, len(runs)))
        lines.append(line + "\n")
    (tmp / "calls").write_bytes(b"".join(calls))
    (tmp / "trace").write_bytes(b"".join(trace))
    km_load.write_extid(db, tmp / "extid")
    want = "".join(lines).encode("latin-1")
    assert b"C\t" in want and b"U\t" in want
    return dataclasses.make_dataclass("Case", ["fq1", "fq2", "want", "db", "packed"])(
        fq[0], fq[1] if paired else None, want, tmp / "db", b"".join(pack4(*s) for s in seqs))


@pytest.mark.parametrize("paired", (False, True))
def test_escalate_and_oversize_lines(tmp_path, paired):
    """Review Focus 4: ESCALATE, OVERSIZE and PROBE_OVERRUN fragments get the model's line, in their place."""
    sp = {0: 2, 5: 32, 6: 2, 77: 4, 78: 6, 199: 32}
    c = small_case(tmp_path, 200, paired, special=sp)
    for trace in (False, True):
        for kind in ("file:{0}/calls" + ",{0}/trace" * trace, "stub:calls={0}/calls" + ",trace={0}/trace" * trace):
            r = classify(tmp_path, c.fq1, c.fq2, tmp_path / "extid", kind.format(tmp_path), "--batch-frags", 50,
                         "--escalate-cmd", escalate_cmd(c.db), trace=trace, tag=f"{kind[:4]}{trace}", code=4)
            assert b"2 OVERSIZE, 2 PROBE_OVERRUN" in r["p"].stderr
            assert r["out"].read_bytes() == (c.want if trace else cols4(c.want))
            k = json.loads(r["counters"].read_text())
            assert (k["escalate"], k["oversize"], k["probe_overrun"], k["malformed"]) == (3, 2, 2, 0)
            assert json.loads(r["stamps"].read_text())["model_lines"] == 6
    f = classify(tmp_path, c.fq1, c.fq2, tmp_path / "extid", f"file:{tmp_path}/calls", code=1, tag="nomodel")
    assert b"needs the model" in f["p"].stderr and not f["out"].exists()


def test_escalate_alone_is_good(tmp_path):
    """ESCALATE is the card working as designed: exit 0."""
    c = small_case(tmp_path, 60, True, special={0: 2, 59: 2})
    r = classify(tmp_path, c.fq1, c.fq2, tmp_path / "extid", f"file:{tmp_path}/calls", "--escalate-cmd", escalate_cmd(c.db))
    assert r["out"].read_bytes() == cols4(c.want)


def test_model_does_not_hold_up_the_pipeline(tmp_path):
    """Review I1: with one worker and an answer that takes 1.5 s, every later batch is still parsed, sent and formatted."""
    c = small_case(tmp_path, 3000, True, special={5: 2, 6: 2})
    fake = tmp_path / "slow.py"
    fake.write_text(f"import sys, time\nsys.path[:0] = [{str(CORE / 'sw')!r}]\nimport km_escalate as E\ndb = E.K2Db({str(c.db)!r})\n"
                    "print('READY', flush=True)\nfor i, x in enumerate(sys.stdin.buffer):\n    time.sleep(0 if i else 1.5)\n"
                    "    sys.stdout.buffer.write(E.answer(db, E.Params(), x.rstrip(b'\\n')) + b'\\n')\n    sys.stdout.flush()\n")
    r = classify(tmp_path, c.fq1, c.fq2, tmp_path / "extid", f"file:{tmp_path}/calls", "--escalate-cmd", f"exec {sys.executable} {fake}", "--threads", 1,
                 "--batch-frags", 50, "--segment", 4096, "--host-ring", 64 << 10)  # small: packing cannot run far ahead
    assert r["out"].read_bytes() == cols4(c.want)
    s = json.loads(r["stamps"].read_text())
    assert s["t1_ns"] - s["t0_ns"] > 1.5e9 and s["transfers"][-1]["t_ns"] - s["t0_ns"] < 1.2e9
    assert s["worker_ns"]["model"] > 1.4e9 and s["model_lines"] == 2


def test_malformed_is_reported(tmp_path):
    c = small_case(tmp_path, 30, True, special={7: 16})
    r = classify(tmp_path, c.fq1, c.fq2, tmp_path / "extid", f"file:{tmp_path}/calls", "--escalate-cmd", escalate_cmd(c.db), code=4)
    assert r["out"].read_bytes() == cols4(c.want)
    assert json.loads(r["counters"].read_text())["malformed"] == 1


def test_fragment_over_24_bits(tmp_path):
    """More than 2^24 - 1 symbols: never sent; its line is the model's, between its neighbours'."""
    n = (1 << 24) + 5
    f = tmp_path / "l.fq"
    f.write_bytes(b"@a\nACGT\n+\nIIII\n@long\n" + b"N" * n + b"\n+\n" + b"I" * n + b"\n@b\nAC\n+\nII\n")
    (tmp_path / "calls").write_bytes(b"".join(vecfmt.call_record(i, 0, 0, 0, 0) for i in range(2)))
    (tmp_path / "extid").write_bytes(struct.pack("<2Q", 0, 1))
    fake = tmp_path / "fake.py"
    fake.write_text("import sys\nprint('READY', flush=True)\nfor l in sys.stdin:\n i, s = l.rstrip('\\n').split('\\t')\n"
                    " print('C', i, 1, len(s), 'A:%d ' % s.count('N'), sep='\\t', flush=True)\n")
    r = classify(tmp_path, f, None, tmp_path / "extid", f"file:{tmp_path}/calls", "--escalate-cmd", f"exec {sys.executable} {fake}")
    assert r["out"].read_bytes() == b"U\ta\t0\t4\nC\tlong\t1\t%d\nU\tb\t0\t2\n" % n
    run("pack", "--fq1", f, "--batch-frags", 9, "--out", tmp_path / "o", "--batches", tmp_path / "b", code=1)
    assert not (tmp_path / "o").exists() and not (tmp_path / "b").exists()


# --------------------------------------------------------------------------------------------- the card's side

def test_refuses_without_lock(tmp_path, ext0):
    """The xdma back end opens nothing without the inherited, held lock. The device name does not exist, on purpose."""
    fq, lock, other = tmp_path / "a.fq", tmp_path / "lock", tmp_path / "other"
    fq.write_bytes(FQ)
    lock.touch()
    other.touch()
    dev = f"xdma:{tmp_path}/nodev"
    base = {"KM_BOARD_LOCK": str(lock), "KM_BOARD_LOCK_FD": "", "CARDCTL_CARD": "pcie", "CARDCTL_PROJECT": "kmer"}

    def refused(why, **env):
        r = classify(tmp_path, fq, None, ext0, dev, code=2, env={**base, **env})
        assert why in r["p"].stderr.decode() and not list(tmp_path.glob("c.*"))

    # first the checkout: only a child of `cardctl exec pcie --project kmer`
    for k, v in (("CARDCTL_CARD", "desk"), ("CARDCTL_CARD", ""), ("CARDCTL_PROJECT", "lz4"), ("CARDCTL_PROJECT", "")):
        refused("not under `cardctl exec pcie --project kmer`", **{k: v})
    refused("KM_BOARD_LOCK_FD is not set")
    refused("is not an open file", KM_BOARD_LOCK_FD="99")
    refused("is not an open file", KM_BOARD_LOCK_FD="1x")

    def with_fd(path, locked, why, holder=None):
        fd = os.open(path, os.O_RDWR)
        try:
            if locked:
                fcntl.flock(fd, fcntl.LOCK_EX)
            args = ["classify", "--fq1", fq, "--extid", ext0, "--threads", 1, "--backend", dev]
            for k in ("out", "calls", "stamps", "counters"):
                args += [f"--{k}", tmp_path / f"c.{k}"]
            p = run(*args, code=2, env={**base, "KM_BOARD_LOCK_FD": str(fd)}, pass_fds=(fd,))
            assert why in p.stderr.decode()
        finally:
            os.close(fd)

    with_fd(other, True, "is not the board lock")
    with_fd(lock, False, "is not held")
    holder = os.open(lock, os.O_RDWR)
    fcntl.flock(holder, fcntl.LOCK_EX)
    with_fd(lock, False, "held by another process")
    os.close(holder)
    with_fd(lock, True, "nodev_user")  # the lock is good: the next step is the device


def stub(c, tmp, opts="", *extra, trace=False, **kw):
    spec = f"stub:calls={tmp}/calls" + (f",trace={tmp}/trace" if trace else "") + opts
    return classify(tmp, c.fq1, c.fq2, tmp / "extid", spec, *extra, trace=trace, **kw)


@pytest.fixture(scope="module")
def case3000(tmp_path_factory):
    d = tmp_path_factory.mktemp("case")
    return d, small_case(d, 3000, True)


def test_ring_against_stub(tmp_path, case3000, shm):
    d, c = case3000
    # LAST_HEAD is stale after DONE for a batch whose whole output is late: one and three fragments per batch
    i = 0
    for n, opts, extra in ((1000, "", ()), (3000, ",ptr=0xFFFFFF00", ()), (1, "", ("--threads", 2)), (3, ",ptr=0xFFFFFFF0", ()),
                           (700, ",rd_us=2000", ("--chunk", 4096)), (700, ",eng_us=300", ("--chunk", 8192)), (999, "", ("--threads", 1))):
        if QUICK and n == 1:
            n = 10
        for trace, cut in ((False, 0), (True, 0), (False, 1), (True, 1)):
            i += 1
            r = stub(c, d, f",in={tmp_path}/in{opts}", "--ring-cut", cut, "--batch-frags", n, *extra, trace=trace, tag=f"r{i}")
            assert r["out"].read_bytes() == (c.want if trace else cols4(c.want)), (n, opts, trace)
            assert (tmp_path / "in").read_bytes() == c.packed
            s, k = (json.loads(r[x].read_text()) for x in ("stamps", "counters"))
            assert len(k["batches"]) == len(s["batches"]) == -(-3000 // n) and k["error_bits"] == 0
            if cut:                 # one may be short at the ring's end too
                ptr = int(re.search(r"ptr=(\w+)", opts)[1], 16) if "ptr" in opts else 0
                assert [(x["batch"], x["bytes"]) for x in s["transfers"]] == cut_sizes(k, ptr, s["chunk"])
            for b in () if cut else k["batches"]:  # every batch: full transfers, then one short one
                t = [x for x in s["transfers"] if x["batch"] == b["batch"]]
                assert sum(x["bytes"] for x in t) == b["in_bytes"]
                assert all(x["full"] and x["bytes"] == s["chunk"] for x in t[:-1]) and t[-1]["full"] == (t[-1]["bytes"] == s["chunk"])
            assert [x["t_ns"] for x in s["transfers"]] == sorted(x["t_ns"] for x in s["transfers"])
            assert s["t0_ns"] <= s["batches"][0]["sized_ns"] <= s["t1_ns"]


@big
@pytest.mark.main_index
def test_ring_wraps_with_a_real_cut(shm):
    """112 MB in and 16 MB out: both rings go round many times, chunks straddle the end, the pointers pass 2^32."""
    a, b = CUTS["hmp_mock"]
    exp, oracle, esc, _ = cut_case(shm, "hmp_mock", "paired")
    r = classify(shm, a, b, shm / "extid", f"stub:calls={exp}/calls.bin,in={shm}/in,ptr=0xFFFFF123",
                 "--batch-frags", 99_999, *esc)
    assert r["out"].read_bytes() == cols4(oracle.read_bytes()), "ORACLE MISMATCH"
    packed, _, _ = do_pack(shm, a, b)
    assert vecfmt.sha256_file(shm / "in") == vecfmt.sha256_file(packed)


@pytest.mark.parametrize("fault,why,code", (
    ("calib", "CALIB is 0x7", 1), ("no_table", "no table is loaded", 1), ("dirty", "not idle and empty", 1),
    ("dup_write", "KB_IN_WR is", 1), ("flush", "km_buf is flushing", 1),
    ("gone", "the card is gone", 1), ("tail_back", "IN_TAIL reads 0x00000000", 1), ("hang", "timeout: no records arrive", 1), ("wr_lag", "KB_STATUS bits 0x800", 4),
    ("framing", "STATUS bits 0x4", 4), ("h2c_eio", "failed: errno 5", 1),
    ("h2c_512", "errno 512 (the driver timed out)", 1), ("h2c_short", "was short: 32768 bytes", 1),
    ("c2h_eio", "failed: errno 5", 1), ("c2h_512", "errno 512 (the driver timed out)", 1), ("c2h_short", "was short", 1)))
def test_card_faults(tmp_path, case3000, fault, why, code):
    d, c = case3000
    r = stub(c, d, f",fault={fault},ptr=70000", "--batch-frags", 1000, "--chunk", 65536, "--timeout-s", 1, code=code, tag=f"f_{fault}")
    assert why in r["p"].stderr.decode()
    files = [r[k].exists() for k in ("out", "calls", "stamps", "counters")]
    assert files == [code == 4] * 4 and not list(d.glob(f"f_{fault}*.part"))


ERRORS = ("km_host: the card's error bits in the 3 complete batches: STATUS.TAXON_ERR first in batch 2, STATUS.READ_ERR first in batch 1, "
          "KB_STATUS.WR_LAG first in batch 2")


@pytest.mark.parametrize("fault,code,first", (("errors_hang", 1, "km_host: error: timeout: no records arrive"),
                                              ("errors_bad_index", 5, "km_host: records: framing: batch 3 fragment 0: ")))
def test_error_bits_of_earlier_batches_are_told(tmp_path, case3000, fault, code, first):
    """Task 11b review M5: a GO clears STATUS, so the bits of batches 1 and 2 are nowhere else once batch 3 has ended the run."""
    d, c = case3000
    r = stub(c, d, f",fault={fault}", "--batch-frags", 700, "--timeout-s", 1, code=code, tag=fault)
    lines = r["p"].stderr.decode().splitlines()
    # exit 5: another thread finds the wrong record, and batch 3 may have been read whole by then
    assert len(lines) == 2 and lines[0].startswith(first)
    assert lines[1] == ERRORS or code == 5 and lines[1] == ERRORS.replace("3 complete", "4 complete")


def test_error_bits_are_told_after_a_signal(tmp_path, case3000):
    d, c = case3000
    args = [str(BIN), "classify", "--fq1", str(c.fq1), "--fq2", str(c.fq2), "--extid", str(d / "extid"), "--threads", "2",
            "--batch-frags", "700", "--host-ring", str(64 << 20), "--timeout-s", "60",
            "--backend", f"stub:calls={d}/calls,fault=errors_hang,log={tmp_path}/log"]
    for k in ("out", "calls", "stamps", "counters"):
        args += [f"--{k}", str(tmp_path / f"k.{k}")]
    p = subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    seen, since = -1, time.monotonic()
    while time.monotonic() - since < 1:         # batch 3 hangs: no transfer for a second
        n = (tmp_path / "log").stat().st_size if (tmp_path / "log").exists() else 0
        if n != seen:
            seen, since = n, time.monotonic()
        time.sleep(0.01)
    assert p.poll() is None
    p.send_signal(signal.SIGTERM)
    assert p.wait(30) == -signal.SIGTERM
    assert p.stderr.read().decode().splitlines() == [f"km_host: stopped by signal {int(signal.SIGTERM)}; no output", ERRORS]


@pytest.mark.parametrize("fault,code", (("hang", 1), ("bad_index", 5), ("framing", 4)))
def test_no_line_about_error_bits_without_need(tmp_path, case3000, fault, code):
    """No bit was set in a complete batch, or the run came to its end and says so as before (exit 4)."""
    d, c = case3000
    r = stub(c, d, f",fault={fault}", "--batch-frags", 1000, "--timeout-s", 1, code=code, tag=f"no_{fault}")
    assert len(r["p"].stderr.decode().splitlines()) == 1 and b"complete batches" not in r["p"].stderr


def records_failure(tmp, tag, r):
    """Exit 5: only the raw records and the counters. -> the raw bytes, the counters file"""
    assert sorted(x.name for x in tmp.glob(f"{tag}.*")) == [f"{tag}.calls.raw", f"{tag}.counters"]
    raw, k = (tmp / f"{tag}.calls.raw").read_bytes(), json.loads(r["counters"].read_text())
    assert sum(b["out_bytes"] for b in k["batches"]) == len(raw)
    assert f"km_host: records: {k['failed']}" in r["p"].stderr.decode()
    return raw, k


@pytest.mark.parametrize("trace", (False, True))
def test_wrong_read_index_keeps_the_records(tmp_path, case3000, trace):
    """Task 9 review M4: a framing fault of the card has its own exit code, and what the card sent is kept as it was sent."""
    d, c = case3000
    good = stub(c, d, "", "--batch-frags", 1000, trace=trace, tag=f"good{trace}")
    r = stub(c, d, ",fault=bad_index", "--batch-frags", 1000, trace=trace, code=5, tag=f"bad{trace}")
    raw, k = records_failure(d, f"bad{trace}", r)
    assert k["failed"].startswith("framing: batch 1 fragment 0: the CALL record has read_index 1")
    # batch 0 whole; batch 1 up to where the run stopped, its first read_index wrong; read_index counts within the batch
    calls = [good["calls"].read_bytes()[i:i + 16] for i in range(0, 48000, 16)]
    if trace:
        runs, at = (d / "goodTrue.calls.trace").read_bytes(), 0
    want = b""
    for i, x in enumerate(calls):
        if trace:
            b = at
            while runs[at + 7] != 3:
                at += 8
            at += 8
            want += runs[b:at]
        want += struct.pack("<I", i % 1000 ^ (i == 1000)) + x[4:]
    n = json.loads(good["counters"].read_text())["batches"][0]["out_bytes"]
    assert k["batches"][0]["out_bytes"] == n < len(raw) and k["batches"][0]["CALLS_OUT"] is not None and "CALLS_OUT" not in k["batches"][-1]
    assert raw == want[:len(raw)]
    assert b"not overwritten" in stub(c, d, "", trace=trace, code=2, tag=f"bad{trace}")["p"].stderr


@pytest.mark.parametrize("threads", (1, 4, 8))
def test_records_before_their_input(tmp_path, case3000, threads):
    """Re-review N1: right records before the input of their unit (the whole batch, over 100 transfers) was sent. The run
    stops, and the transfer in progress ends first."""
    d, c = case3000
    for i in range(5):
        log = tmp_path / f"log{i}"
        tag = f"early{threads}_{i}"
        r = stub(c, d, f",fault=early,wr_us=3000,log={log}", "--batch-frags", 3000, "--threads", threads, "--chunk", 4096,
                 code=5, tag=tag)
        _, k = records_failure(d, tag, r)
        assert k["failed"] == "framing: batch 0 fragment 0: its records came before its input was sent"
        x = log.read_bytes()
        assert x.count(b"B") == x.count(b"E") > 0 and b"I" not in x


@pytest.mark.parametrize("threads", (1, 3))
def test_records_before_the_packing(tmp_path, case3000, threads):
    """Re-review N1, the crash: the batch is sized and has its GO, its records are there, and most units are not packed (one
    segment holds the whole file, so every unit is made at once)."""
    n = 60000
    for m in (1, 2):
        (tmp_path / f"{m}.fq").write_bytes(b"".join(b"@r%d/%d\n%s\n+\n%s\n" % (i, m, b"ACGTT" * 20, b"I" * 100) for i in range(n)))
    (tmp_path / "calls").write_bytes(b"".join(struct.pack("<IIIHH", i, 0, 0, 0, 8) for i in range(n)))
    codes = []
    for i in range(6):
        p = subprocess.run([BIN, "classify", "--fq1", tmp_path / "1.fq", "--fq2", tmp_path / "2.fq", "--extid", case3000[0] / "extid",
                            "--threads", str(threads), "--batch-frags", str(n), "--segment", "16777216", "--chunk", "65536",
                            *(x for k in ("out", "calls", "stamps", "counters") for x in (f"--{k}", tmp_path / f"{i}.{k}")),
                            "--backend", f"stub:calls={tmp_path}/calls,fault=early,wr_us=500"], capture_output=True, timeout=120)
        codes.append(p.returncode)
        assert p.returncode != 5 or b"came before its input was sent" in p.stderr
    assert codes == [5] * 6


def test_exact_size_of_the_raw_file(tmp_path):
    """Re-review N2: the file says for each batch whether its size is the card's, or whole 32 B beats so far."""
    c = small_case(tmp_path, 51, True)
    r = stub(c, tmp_path, ",fault=short_records", code=5, tag="short")  # 50 records of 51, the batch complete
    raw, k = records_failure(tmp_path, "short", r)
    assert (len(raw), k["batches"][0]["out_bytes_exact"]) == (800, True)
    r = stub(c, tmp_path, ",fault=bad_index_hang", "--batch-frags", 25, code=5, tag="stuck")
    raw, k = records_failure(tmp_path, "stuck", r)
    b = k["batches"]
    assert [(x["out_bytes"], x["out_bytes_exact"]) for x in b[:2]] == [(400, True), (416, False)]
    assert raw[800:] == bytes(16)  # the padding of the last beat


def test_records_failure_is_told_when_the_file_cannot_be_written(tmp_path):
    """Re-review N3."""
    c = small_case(tmp_path, 50, True)
    (tmp_path / "x.calls.raw.part").mkdir()
    r = stub(c, tmp_path, ",fault=short_records", code=1, tag="x")
    err = r["p"].stderr.decode()
    assert "km_host: records: framing: batch 0" in err and "x.calls.raw" in err.split("records: framing", 1)[1]
    assert sorted(x.name for x in tmp_path.glob("x.*")) == ["x.calls.raw.part"]


def test_pointer_of_all_ones_is_not_a_dead_card(tmp_path):
    """Re-review N4: a ring pointer may read 0xFFFFFFFF."""
    c = small_case(tmp_path, 50, True)
    assert stub(c, tmp_path, ",ptr=0xFFFFFFFF", tag="ones")["out"].read_bytes() == cols4(c.want)


def test_wrong_record_in_a_batch_that_never_ends(tmp_path, case3000):
    """The records of a batch that is still arriving are kept too, not only those of whole batches."""
    d, c = case3000
    r = stub(c, d, ",fault=bad_index_hang", "--batch-frags", 1000, code=5, tag="stuck")
    raw, k = records_failure(d, "stuck", r)
    n = [b["out_bytes"] for b in k["batches"]]  # batch 2 may be listed too, with nothing received
    assert n[:2] == [16000, 16000] and not any(n[2:]) and struct.unpack_from("<I", raw, 16000) == (1,)


def test_wrong_records_of_other_kinds(tmp_path):
    c = small_case(tmp_path, 50, True)
    good = (tmp_path / "calls").read_bytes()
    r = stub(c, tmp_path, ",fault=short_records", code=5, tag="short")
    assert records_failure(tmp_path, "short", r)[1]["failed"].startswith(  # by whichever sees it first
        ("framing: batch 0: 49 of 50 fragments", "framing: batch 0 fragment 49: the CALL record has read_index 0"))
    for tag, at, b, why in (("flag", 16 * 7 + 14, 0, "framing: batch 0 fragment 7: PAIRED is 0"),
                            ("taxon", 16 * 9 + 6, 0xFF, "call: batch 0 fragment 9: the CALL record names taxon")):
        x = bytearray(good)
        x[at] = b
        x[16 * 9 + 14] |= tag == "taxon"
        (tmp_path / "calls").write_bytes(x)
        r = classify(tmp_path, c.fq1, c.fq2, tmp_path / "extid", f"file:{tmp_path}/calls", code=5, tag=tag)
        raw, k = records_failure(tmp_path, tag, r)
        assert k["failed"].startswith(why) and raw == x


def test_batch_ramp(tmp_path, case3000):
    """Review I2: the schedule is given, recorded, and followed by --batch-frags."""
    d, c = case3000
    r = stub(c, d, f",in={tmp_path}/in", "--batch-frags", 1000, "--batch-ramp", "10,20,400", tag="ramp")
    s, k = (json.loads(r[x].read_text()) for x in ("stamps", "counters"))
    n = [10, 20, 400, 1000, 1000, 570]
    assert [b["n_frags"] for b in s["batches"]] == [b["n_frags"] for b in k["batches"]] == n
    assert s["batch_ramp"] == [10, 20, 400] and s["batch_frags"] == 1000
    assert r["out"].read_bytes() == cols4(c.want) and (tmp_path / "in").read_bytes() == c.packed
    assert json.loads(stub(c, d, "", tag="noramp")["stamps"].read_text())["batch_ramp"] == []
    for x in ("0", "5,", ",5", "5,x", "5,-1", "5,0", "9999999999"):
        assert b"--batch-ramp" in stub(c, d, "", "--batch-ramp", x, code=2, tag="badramp")["p"].stderr


def test_small_host_ring(tmp_path, case3000):
    """Review M10: the packed input goes round the host ring many times, in small batches, on every build."""
    d, c = case3000
    r = stub(c, d, f",in={tmp_path}/in,eng_us=100", "--host-ring", 64 << 10, "--chunk", 4096, tag="small_ring")
    b = json.loads(r["counters"].read_text())["batches"]
    assert len(c.packed) > 3 * (64 << 10) and sum(x["n_frags"] for x in b) == 3000 and max(x["in_bytes"] for x in b) <= 16 << 10
    assert r["out"].read_bytes() == cols4(c.want) and (tmp_path / "in").read_bytes() == c.packed
    f = tmp_path / "big.fq"
    f.write_bytes(b"@a\n" + b"A" * 200000 + b"\n+\n" + b"I" * 200000 + b"\n")
    p = run("pack", "--fq1", f, "--batch-frags", 9, "--host-ring", 64 << 10, "--out", tmp_path / "o", "--batches", tmp_path / "b", code=1)
    assert b"does not fit the host ring" in p.stderr


def fq_of(lens):
    return b"".join(b"@r%d\n%s\n+\n%s\n" % (i, (b"ACGTTGCA" * (n // 8 + 1))[:n], b"I" * n) for i, n in enumerate(lens))


HOST_RING = 64 << 10
LONGEST = 2 * (HOST_RING - 32 - 4)  # bases of the longest fragment that the host ring takes: 65,504 packed bytes


@pytest.mark.parametrize("lens", (
    (10, 126000), (10, LONGEST), (LONGEST, 10, LONGEST), (LONGEST - 6, LONGEST - 6, LONGEST - 6), (0, LONGEST, 0, 0, LONGEST),
    (8184, LONGEST), (8168, LONGEST), (10, 20, 30, LONGEST, 10, 126000, 40000, 30, LONGEST)), ids=lambda x: "-".join(map(str, x)))
@pytest.mark.parametrize("back", ("pack", "file", "stub"))
def test_large_fragment_after_a_part_page(tmp_path, lens, back):
    """A fragment of nearly the host ring's size, after a batch that does not end on a page: batches start on pages, so the
    bytes up to the next page must be free once the batch is consumed. They were not, and km_host waited for ever. Bounded:
    a hang fails after 60 s. The bytes sent must be right in every case: the space may not be given away too early either."""
    f = tmp_path / "r.fq"
    f.write_bytes(fq_of(lens))
    want = b"".join(pack4(m.seq) for (m,) in read_fragments([str(f)], paired=False))
    assert max(8 * ((n + 23) // 16) for n in lens) <= HOST_RING - 32
    common = ("--fq1", f, "--batch-frags", 2, "--host-ring", HOST_RING, "--threads", 2)
    if back == "pack":
        args = ("pack", *common, "--out", tmp_path / "in", "--batches", tmp_path / "b")
    else:
        extid, calls = tmp_path / "extid", tmp_path / "calls"
        extid.write_bytes(struct.pack("<2Q", 0, 1))
        calls.write_bytes(b"".join(struct.pack("<IIIHH", i, 0, 0, 0, 0) for i in range(len(lens))))
        args = ("classify", *common, "--extid", extid, "--chunk", 4096, "--backend",
                f"file:{calls}" if back == "file" else f"stub:calls={calls},in={tmp_path}/in",
                *(x for k in ("out", "calls", "stamps", "counters") for x in (f"--{k}", tmp_path / f"o.{k}")))
    try:
        p = subprocess.run([str(BIN), *map(str, args)], capture_output=True, timeout=60)
    except subprocess.TimeoutExpired:
        pytest.fail("km_host hangs")
    assert p.returncode == 0, p.stderr.decode(errors="replace")
    if back != "file":
        assert (tmp_path / "in").read_bytes() == want


def test_clock_and_stamps(tmp_path, case3000):
    """Review M1-M3: t1 comes after the last batch's last register read; a stamp is taken when its transfer ends, not after
    the doorbell; the I/O threads are counted."""
    d, c = case3000
    r = stub(c, d, f",times={tmp_path}/times,db_us=20000,info_us=100000", "--batch-frags", 1500, "--chunk", 8192, tag="clock")
    s, k = (json.loads(r[x].read_text()) for x in ("stamps", "counters"))
    assert all(b["t_go_ns"] < b["t_done_ns"] < b["t_read_ns"] <= s["t1_ns"] for b in k["batches"])
    ends = [int(x) for x in (tmp_path / "times").read_text().split()]
    late = sorted(x["t_ns"] - max(e for e in ends if e <= x["t_ns"]) for x in s["transfers"])
    assert len(late) > 10 and late[len(late) // 2] < 5_000_000
    assert s["io_threads"] == 2 and s["threads"] == 4


@pytest.mark.parametrize("sig", (signal.SIGTERM, signal.SIGINT, signal.SIGHUP))
@pytest.mark.parametrize("way", ("wr_us", "rd_us"))
def test_kill_waits_for_the_transfer(tmp_path, case3000, way, sig):
    """A signal during a transfer: the transfer ends undisturbed, no other one starts, no output is left, and the exit says
    which signal. The stub's transfer is a sleep that any signal delivered to its thread would interrupt."""
    d, c = case3000
    log = tmp_path / "log"
    args = [str(BIN), "classify", "--fq1", str(c.fq1), "--fq2", str(c.fq2), "--extid", str(d / "extid"), "--threads", "2",
            "--batch-frags", "1000", "--chunk", "65536", "--host-ring", str(64 << 20),
            "--backend", f"stub:calls={d}/calls,{way}=600000,log={log}"]
    for k in ("out", "calls", "stamps", "counters"):
        args += [f"--{k}", str(tmp_path / f"k.{k}")]
    p = subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    for _ in range(4000):
        x = log.read_bytes() if log.exists() else b""
        # a transfer that has begun and is a slow one (reads: the writes are immediate, so an open B stays open)
        if x.count(b"B") > x.count(b"E"):
            time.sleep(0.1)
            y = log.read_bytes()
            if y.count(b"B") > y.count(b"E"):
                break
        time.sleep(0.002)
    else:
        pytest.fail("no transfer in progress seen")
    began, t = y.count(b"B"), time.monotonic()
    p.send_signal(sig)
    assert p.wait(30) == -sig
    end = log.read_bytes()
    assert b"I" not in end and end.count(b"E") == end.count(b"B") == began, end
    assert 0.1 < time.monotonic() - t < 5
    assert f"stopped by signal {int(sig)}".encode() in p.stderr.read()
    assert not list(tmp_path.glob("k.*"))


def test_killed_run_leaves_no_output(tmp_path, case3000):
    """SIGKILL, which nothing can catch, with lines already written: no file under its final name; the next run succeeds."""
    d, c = case3000
    names = {k: tmp_path / f"k.{k}" for k in ("out", "calls", "stamps", "counters")}
    args = [str(BIN), "classify", "--fq1", str(c.fq1), "--fq2", str(c.fq2), "--extid", str(d / "extid"), "--threads", "2",
            "--batch-frags", "10", "--host-ring", str(64 << 20), "--backend", f"stub:calls={d}/calls,eng_us=3000"]
    for k, f in names.items():
        args += [f"--{k}", str(f)]
    for sig in (signal.SIGKILL, signal.SIGTERM):
        p = subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        part = Path(f"{names['out']}.part")
        for _ in range(2000):
            if part.exists() and part.stat().st_size:
                break
            time.sleep(0.005)
        else:
            pytest.fail("no output seen before the kill")
        p.send_signal(sig)
        assert p.wait(30) == -sig
        assert not any(f.exists() for f in names.values())
        assert part.exists() == (sig == signal.SIGKILL)
        part.unlink(missing_ok=True)
    r = stub(c, d, "", "--batch-frags", 1000, tag="after_kill")
    assert r["out"].read_bytes() == cols4(c.want)


def test_signal_while_the_model_works(tmp_path):
    """A stop does not wait for an answer the model never gives."""
    c = small_case(tmp_path, 50, True, special={20: 2})
    args = [str(BIN), "classify", "--fq1", str(c.fq1), "--fq2", str(c.fq2), "--extid", str(tmp_path / "extid"), "--threads", "1",
            "--host-ring", str(64 << 20), "--backend", f"file:{tmp_path}/calls", "--escalate-cmd", f"echo READY; read x; : > {tmp_path}/asked; exec sleep 60"]
    for k in ("out", "calls", "stamps", "counters"):
        args += [f"--{k}", str(tmp_path / f"k.{k}")]
    p = subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    for _ in range(2000):
        if (tmp_path / "asked").exists():
            break
        time.sleep(0.005)
    p.send_signal(signal.SIGTERM)
    assert p.wait(10) == -signal.SIGTERM and not list(tmp_path.glob("k.*"))


def test_model_process_dies(tmp_path):
    c = small_case(tmp_path, 50, True, special={20: 2, 40: 2})
    for i, cmd in enumerate(("echo READY; read x; kill -TERM $$", "exit 3")):
        r = classify(tmp_path, c.fq1, c.fq2, tmp_path / "extid", f"file:{tmp_path}/calls", "--escalate-cmd", cmd, code=1, tag=f"m{i}")
        assert b"--escalate-cmd process ended" in r["p"].stderr and not list(tmp_path.glob(f"m{i}.*"))


def test_model_hangs(tmp_path):
    """Review M6: a limit on every answer; a failure elsewhere does not wait for the answer; the whole child goes, also when
    the command is a shell with children of its own."""
    c = small_case(tmp_path, 50, True, special={20: 2})
    cmd = "echo READY; read x; sleep 61.0137; echo"
    t = time.monotonic()
    r = classify(tmp_path, c.fq1, c.fq2, tmp_path / "extid", f"file:{tmp_path}/calls", "--escalate-cmd", cmd, "--model-timeout-s", 1,
                 code=1, tag="hang")
    assert b"timeout: the --escalate-cmd process does not give an answer" in r["p"].stderr
    r = stub(c, tmp_path, ",fault=c2h_eio,eng_us=20000", "--batch-frags", 10, "--escalate-cmd", cmd, code=1, tag="hang2")
    assert b"failed: errno 5" in r["p"].stderr and time.monotonic() - t < 15
    assert subprocess.run(["pgrep", "-f", "sleep 61.0137"], capture_output=True).stdout == b""


def test_wrong_number_of_records(tmp_path):
    c = small_case(tmp_path, 50, True)
    good = (tmp_path / "calls").read_bytes()
    for i, (data, why) in enumerate(((good[:-16], "ends at fragment 49"), (good + good[:16], "more fragments than the input"))):
        (tmp_path / "calls").write_bytes(data)
        r = classify(tmp_path, c.fq1, c.fq2, tmp_path / "extid", f"file:{tmp_path}/calls", code=1, tag=f"w{i}")
        assert why in r["p"].stderr.decode() and not r["out"].exists()


def test_outputs_are_not_overwritten(tmp_path, case3000):
    d, c = case3000
    r = stub(c, d, "", tag="twice")
    before = r["out"].read_bytes()
    assert b"not overwritten" in stub(c, d, "", tag="twice", code=2)["p"].stderr
    assert r["out"].read_bytes() == before


def test_no_vectored_io():
    for f in (CORE / "sw" / "host").glob("*.*"):
        for word in ("preadv", "pwritev", "readv", "writev", "aio_", "io_uring", "io_submit"):
            assert word not in f.read_text(), (f.name, word)


# ------------------------------------------------------------------------ 1 MiB chunks and the writer's times (Gate 3)

MIB = 1 << 20                           # batches of 50,001 pairs: three such chunks and a short one
RING = 2 * MIB


@pytest.fixture(scope="module")
def case_mib(tmp_path_factory):
    """About 13 MB of packed input, six input rings: 3,000 distinct pairs, 60 times over (sanitizer builds: 20, two rings)."""
    d = tmp_path_factory.mktemp("mib")
    c, k = small_case(d, 3000, True), 20 if QUICK else 60
    names = (c.fq1, c.fq2)
    for f in names:
        f.write_bytes(f.read_bytes() * k)
    calls = (d / "calls").read_bytes()
    one = [calls[i:i + 16] for i in range(0, len(calls), 16)]
    (d / "calls").write_bytes(b"".join(struct.pack("<I", i) + r[4:] for i, r in enumerate(one * k)))
    return d, dataclasses.replace(c, want=c.want * k, packed=c.packed * k)


def splits(k, s, ptr):
    """Per chunk, in order: does it cross the input ring's end? From the transfers alone."""
    at, out = ptr * 32 % RING, []
    for t in s["transfers"]:
        n = -(-t["bytes"] // 32) * 32
        out.append(1 + (at + n > RING))
        at = (at + n) % RING
    return out


def writer_rows(k):
    w = k["writer"]
    return [dict(zip(w["chunk_columns"], r, strict=True)) for r in w["chunks"]]


@pytest.mark.parametrize("ptr", (0, 1, 32767, 32768, 65535, 0xFFFFFFF0))
@pytest.mark.parametrize("eng_us", (0, 300))
def test_mib_chunks_in_a_two_mib_ring(tmp_path, case_mib, ptr, eng_us):
    """--chunk 1048576, half the ring: every start position, a fast engine and one that keeps the ring full. The stub refuses a
    write over beats not yet taken, a doorbell past the free space and a transfer at the wrong place; it checks each batch's
    framing and keeps the bytes it was given."""
    d, c = case_mib
    r = stub(c, d, f",in={tmp_path}/in,ptr={ptr},eng_us={eng_us}", "--ring-cut", 0, "--chunk", MIB, "--batch-frags", 50_001, tag=f"mib_{ptr}_{eng_us}")
    assert r["out"].read_bytes() == cols4(c.want) and (tmp_path / "in").read_bytes() == c.packed
    s, k = (json.loads(r[x].read_text()) for x in ("stamps", "counters"))
    assert s["chunk"] == MIB and k["error_bits"] == 0
    assert sum(t["full"] for t in s["transfers"]) >= 2 and all(t["full"] == (t["bytes"] == MIB) for t in s["transfers"])
    rows = writer_rows(k)
    assert [x["pieces"] for x in rows] == splits(k, s, ptr)
    assert QUICK or {x["pieces"] for x in rows} == {1, 2}
    if eng_us:                          # it did wait for space, and the wait is told apart from the register read
        assert sum(x["ring_polls"] for x in rows) > 0 and sum(x["ring_full"] for x in rows) > 0


def cut_sizes(k, ptr, chunk):
    """The transfers' sizes as they must be with --ring-cut 1: whole chunks, one cut short at the ring's end, one at the batch's."""
    at, out = ptr * 32 % RING, []
    for i, b in enumerate(k["batches"]):
        left = b["in_bytes"]
        while left:
            n = min(chunk, left, RING - at)
            out.append((i, n))
            left, at = left - n, (at + -(-n // 32) * 32) % RING
    return out


CUT_PTRS = (0, 1, 127, 128, 16383, 16384, 16385, 32767, 32768, 32769, 49152, 65535, 0xFFFFFFF0)


@pytest.mark.parametrize("chunk", (MIB // 2, MIB))
@pytest.mark.parametrize("ptr", CUT_PTRS)
def test_ring_cut(tmp_path, case_mib, ptr, chunk):
    """No transfer crosses the ring's end: one pwrite and one doorbell each, no copy; the stub refuses a write that is not at the next
    place. Off and on give the card the same bytes, and the engine keeps the ring full in half of the runs."""
    d, c = case_mib
    eng = 300 if ptr % 2 else 0
    got = {}
    for cut in (1, 0):
        r = stub(c, d, f",in={tmp_path}/in{cut},log={tmp_path}/log{cut},ptr={ptr},eng_us={eng}", "--ring-cut", cut, "--chunk", chunk,
                 "--batch-frags", 50_001, tag=f"cut{cut}_{ptr}_{chunk}")
        s, k = (json.loads(r[x].read_text()) for x in ("stamps", "counters"))
        assert r["out"].read_bytes() == cols4(c.want) and (tmp_path / f"in{cut}").read_bytes() == c.packed and k["error_bits"] == 0
        assert s["ring_cut"] == cut and s["chunk"] == chunk
        got[cut] = s, k
    s, k = got[1]
    t = s["transfers"]
    assert [(x["batch"], x["bytes"]) for x in t] == cut_sizes(k, ptr, chunk) and all(x["full"] == (x["bytes"] == chunk) for x in t)
    rows = writer_rows(k)
    assert len(rows) == len(t) and k["writer"]["pwrites"] == len(t) and k["writer"]["sum_ns"]["copy"] == 0
    assert sum(x["bytes"] for x in t) == sum(x["bytes"] for x in got[0][0]["transfers"]) == len(c.packed)
    # the transfer-stamp rule still finds consecutive whole transfers
    assert QUICK or any(a["full"] and b["full"] and a["batch"] == b["batch"] for a, b in zip(t, t[1:]))
    if eng:
        assert QUICK or k["writer"]["sum_ns"]["ring_full"] > 0


def test_ring_cut_is_the_default(tmp_path, case3000):
    d, c = case3000
    assert json.loads(stub(c, d, "", tag="def")["stamps"].read_text())["ring_cut"] == 1
    assert b"--ring-cut" in stub(c, d, "", "--ring-cut", 2, code=2, tag="two")["p"].stderr


def test_ring_cut_with_a_batch_shorter_than_the_rest_of_the_ring(tmp_path, case3000):
    """Batches of one to a few beats around the ring's end: a last transfer that ends there exactly, just before and just after."""
    d, c = case3000
    for ptr in range(65536 - 9, 65536):
        r = stub(c, d, f",in={tmp_path}/in{ptr},ptr={ptr}", "--batch-ramp", "1,1,1,2,3", "--batch-frags", 700, tag=f"p{ptr}")
        k = json.loads(r["counters"].read_text())
        t = json.loads(r["stamps"].read_text())["transfers"]
        assert r["out"].read_bytes() == cols4(c.want) and (tmp_path / f"in{ptr}").read_bytes() == c.packed
        assert [(x["batch"], x["bytes"]) for x in t] == cut_sizes(k, ptr, MIB // 2)


def test_mib_chunk_is_the_largest(tmp_path, case3000):
    d, c = case3000
    assert b"more than half the input ring" in stub(c, d, "", "--chunk", 2 * MIB, code=1, tag="two_mib")["p"].stderr


@pytest.mark.parametrize("fault,why,code", (
    ("dup_write", "KB_IN_WR is", 1), ("flush", "km_buf is flushing", 1), ("gone", "the card is gone", 1),
    ("tail_back", "IN_TAIL reads 0x00000000", 1), ("wr_lag", "KB_STATUS bits 0x800", 4), ("h2c_eio", "failed: errno 5", 1),
    ("h2c_short", "was short", 1)))
def test_card_faults_with_mib_chunks(tmp_path, case_mib, fault, why, code):
    d, c = case_mib
    r = stub(c, d, f",fault={fault},ptr=40000", "--batch-frags", 50_001, "--chunk", MIB, "--timeout-s", 1, code=code, tag=f"m_{fault}")
    assert why in r["p"].stderr.decode() and [r[k].exists() for k in ("out", "calls", "stamps", "counters")] == [code == 4] * 4


def test_writer_times(tmp_path, case_mib):
    """The writer thread's whole time, by what it did: the phases of a chunk and of a batch leave nothing out, and a slow transfer,
    doorbell or engine shows in its own phase."""
    d, c = case_mib

    def go(opts, tag):
        r = stub(c, d, opts, "--ring-cut", 0, "--batch-frags", 50_001, tag=tag)
        s, k = (json.loads(r[x].read_text()) for x in ("stamps", "counters"))
        rows, w = writer_rows(k), k["writer"]
        assert len(rows) == len(s["transfers"]) and [x["batch"] for x in rows] == [t["batch"] for t in s["transfers"]]
        batches = [dict(zip(w["batch_columns"], b, strict=True)) for b in w["batches"]]
        assert len(batches) == len(k["batches"])
        phases = ("pack_wait", "tail_read", "ring_full", "pwrite", "copy", "doorbell", "consumed")
        for p in phases:
            assert w["sum_ns"][p] == sum(x[p] for x in rows)
        for p in ("batch_wait", "queue_wait", "end_check"):
            assert w["sum_ns"][p] == sum(b[p] for b in batches)
        # the last wait finds that there are no more batches: in thread_ns, in no batch
        assert 0 <= w["thread_ns"] - sum(w["sum_ns"].values()) - w["last_wait_ns"] < 0.02 * w["thread_ns"] + 2_000_000
        for x, t in zip(rows, s["transfers"]):
            assert x["pwrite_start"] + x["pwrite"] + x["copy"] <= t["t_ns"] + 1000 and x["pwrite_start"] >= s["t0_ns"]
        return rows, w, k
    n = len(go("", "w0")[0])
    rows, w, _ = go(",wr_us=2000", "w1")
    assert w["sum_ns"]["pwrite"] >= 2_000_000 * sum(x["pieces"] for x in rows) and w["sum_ns"]["doorbell"] < w["sum_ns"]["pwrite"] / 2
    assert go(",db_us=2000", "w2")[1]["sum_ns"]["doorbell"] >= 2_000_000 * n
    assert go(",eng_us=1000", "w3")[1]["sum_ns"]["ring_full"] > 1_000_000


def test_reads_are_logged(tmp_path, case_mib):
    """Every C2H read with its start, time and size; the time during which one ran beside a pwrite."""
    d, c = case_mib
    k = json.loads(stub(c, d, ",wr_us=1000,rd_us=1000", "--batch-frags", 10_000, "--chunk", 65536, tag="reads")["counters"].read_text())
    r = k["reads"]
    assert r["columns"] == ["start", "ns", "bytes"] and r["calls"] == len(r["list"]) > 0
    assert r["bytes"] == sum(x[2] for x in r["list"]) == sum(-(-b["out_bytes"] // 32) * 32 for b in k["batches"])
    assert r["largest"] == max(x[2] for x in r["list"]) and r["ns"] == sum(x[1] for x in r["list"]) >= 1_000_000 * r["calls"]
    want = 0
    for x in writer_rows(k):
        a, b = x["pwrite_start"], x["pwrite_start"] + x["pwrite"] + x["copy"]
        want += sum(max(0, min(b, t + n) - max(a, t)) for t, n, _ in r["list"])
    assert (want or QUICK) and r["beside_pwrite_ns"] == want


def test_file_backend_has_the_pipeline_phases(tmp_path, case3000):
    """Without a card: the waits for packing and the hand-back of the ring, which cost the same with one."""
    d, c = case3000
    k = json.loads(classify(tmp_path, c.fq1, c.fq2, d / "extid", f"file:{d}/calls", "--chunk", 4096, tag="f")["counters"].read_text())
    w = k["writer"]
    assert w["sum_ns"]["consumed"] > 0 and w["sum_ns"]["pack_wait"] > 0 and w["sum_ns"]["pwrite"] == 0 and k["reads"]["calls"] == 0
