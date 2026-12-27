# SPDX-License-Identifier: Apache-2.0
"""ref/expect_cut.py: the expected CALL / TRACE records and per-channel counts of a whole cut (Gate 2 Task 8).

The committed 702 cases are replayed through the batch path over the sets' own sparse images (no index needed);
the 2,000-pair samples of the two cuts against vecfmt.expected_for need the main index (-m main_index).
"""
import json
import random
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import numpy as np
import pytest

import expect_cut
import gen_vectors as gv
from conftest import H_C, KB, KEY_C, VB, write_db
from kmer import batch, vecfmt
from kmer.classify import Params, classify_fragment
from kmer.k2db import K2Db
from kmer.layout import Layout
from kmer.reads import Record

CORE = Path(__file__).resolve().parents[2]
SETS = ("synth", "edge", "layout", "paired", "real")
MODEL_IDENTITY = "0fe48014b544be9d94cbeb983069966dfa16498019b8eff29610ffa94037c589"
LAYOUT_BLOB = "79d05ad03e85711e5b7e21d1327eafb8a50c2356"
MAIN = CORE / "data" / "index_main" / "db"


class ImageCells:
    """hash cells gathered from a set's sparse images; reading a cell the set does not store raises."""

    def __init__(self, sdb):
        cells = {}
        for c, img in enumerate(sdb.images):
            first, _count = sdb.layout.slice(c)
            for local, raw in img.items():
                for j, v in enumerate(np.frombuffer(raw, dtype="<u4").tolist()):
                    i = (16 * (first + local) + j) % sdb.capacity
                    assert cells.setdefault(i, v) == v  # overlap and wrap copies agree
        self.idx = np.array(sorted(cells), dtype=np.int64)
        self.val = np.array([cells[i] for i in self.idx.tolist()], dtype=np.uint32)

    def __getitem__(self, want):
        want = np.asarray(want).astype(np.int64)
        at = np.minimum(np.searchsorted(self.idx, want), len(self.idx) - 1)
        if not np.array_equal(self.idx[at], want):
            raise vecfmt.MissingLine("a cell outside the set's images")
        return self.val[at]


def batch_db(path):
    """vecfmt.SparseDb with what the batch path needs on top: gathered cells and array-valued taxonomy columns."""
    sdb = vecfmt.SparseDb(path)
    sdb.cells = ImageCells(sdb)
    tax = sdb.taxonomy
    for name in ("parent", "external_id"):
        col = np.zeros(tax.node_count, dtype=np.uint64)
        for i, v in getattr(tax, name).items():
            col[i] = v
        setattr(tax, name, col)  # tax._parent stays the dict: the vote cannot use a node the set does not store
    return sdb


def want_counts(e):
    lookups, lines = [0] * 4, [0] * 4
    for (ch, _local, probed), home in zip(e["lookups"], e["lookup_home"]):
        lookups[ch] += 1
        lines[ch] += (home + probed - 1) // 16 - home // 16 + 1
    return lookups, lines


def test_equals_committed_cases():
    n = 0
    kinds = set()
    for name in SETS:
        d = CORE / "tb" / "vectors" / name
        hdr = json.loads((d / "cases.json").read_text())
        assert (hdr["params"]["t_max"], hdr["params"]["minimum_hit_groups"]) == (expect_cut.PARAMS.t_max,
                                                                                 expect_cut.PARAMS.minimum_hit_groups)
        for dbn in sorted({c["db"] for c in hdr["cases"]}):
            db = batch_db(d / dbn)
            cases = [c for c in hdr["cases"] if c["db"] == dbn]
            frags = [[Record(c["record_id"], s) for s in vecfmt.parse_fragment(c["fragment_hex"])] for c in cases]
            whole = expect_cut.classify_chunk(db, db.layout, 1000, frags, trace=True)
            at = 0
            for i, (c, f) in enumerate(zip(cases, frags)):
                e = c["expected"]
                call = whole.calls[16 * i:16 * i + 16]
                assert int.from_bytes(call[:4], "little") == 1000 + i, c["id"]
                assert call[4:].hex() == e["call_hex"][8:], c["id"]
                k = int(whole.trace_n[i])
                assert whole.trace[8 * at:8 * (at + k)].hex() == "".join(e["trace_hex"]), c["id"]
                at += k
                one = expect_cut.classify_chunk(db, db.layout, 0, [f], trace=False)
                assert one.calls.hex() == e["call_hex"] and one.trace == b"", c["id"]
                assert (one.lookups, one.lines) == want_counts(e), c["id"]
                chans = sorted({x[0] for x in e["lookups"]})
                assert expect_cut.mask_channels(int(whole.chan_mask[i])) == chans, c["id"]
                kinds.add((c["paired"], e["escalate"], e["classified"]))
            assert 8 * at == len(whole.trace)
            tot = [want_counts(c["expected"]) for c in cases]
            assert whole.lookups == [sum(t[0][ch] for t in tot) for ch in range(4)]
            assert whole.lines == [sum(t[1][ch] for t in tot) for ch in range(4)]
            assert whole.sums["bases"] == sum(sum(c["seq_lens"]) for c in cases)
            assert whole.sums["kmers"] == sum(c["expected"]["kmer_count"] for c in cases)
            assert whole.sums["hit_groups"] == sum(c["expected"]["hit_groups"] for c in cases)
            assert whole.sums["classified"] == sum(c["expected"]["classified"] for c in cases)
            assert whole.sums["escalated"] == sum(c["expected"]["escalate"] for c in cases)
            assert whole.oracle_lines == "".join(c["expected"]["oracle_line"] + "\n" for c in cases).encode("latin-1")
            n += len(cases)
    assert n == 702
    assert {k[0] for k in kinds} == {True, False} and any(k[1] for k in kinds)


# ------------------------------------------------------------------------------------- whole runs, synthetic db

def write_fastq(path, seqs, mate):
    path.write_bytes(b"".join(b"@r%d/%d\n%s\n+\n%s\n" % (i, mate, s, b"I" * len(s)) for i, s in enumerate(seqs)))
    return path


@pytest.fixture
def cut(tmp_path, synth_root):
    """600 synthetic pairs (genome reads, an N in some, a few random) against the `small` synthetic database."""
    b = gv.load_bundle(gv.Sources(synth_dir=synth_root), "small")
    rng = random.Random(8)
    m1, m2 = [], []
    for i in range(600):
        g = b.genomes[rng.randrange(len(b.genomes))][1]
        s = rng.randrange(len(g) - 300)
        a, c = g[s:s + rng.choice((100, 60, 20))], vecfmt.revcomp(g[s + 150:s + 250])
        if i % 7 == 0:
            a = a[:10] + b"N" + a[11:]
        if i % 50 == 0:
            c = bytes(rng.choice(b"ACGT") for _ in range(100))
        m1.append(a)
        m2.append(c)
    return b, write_fastq(tmp_path / "c_1.fastq", m1, 1), write_fastq(tmp_path / "c_2.fastq", m2, 2)


def reference(db, paths, paired):
    """[(expected_for dict, sequence lengths)] of every fragment, by the reference path."""
    from kmer import reads
    lay = Layout(db.capacity, 0)
    out = []
    for f in reads.read_fragments([str(p) for p in paths], paired=paired):
        res = classify_fragment(db, [m.seq for m in f], expect_cut.PARAMS)
        out.append((vecfmt.expected_for(lay, res, paired, None), [len(m.seq) for m in f]))
    return out


def check_run(d, ref):
    exp = expect_cut.load_expected(d)
    assert exp.n == len(ref) == exp.counts["n"]
    look, line = np.zeros((len(ref), 4), int), np.zeros((len(ref), 4), int)
    for i, (e, _lens) in enumerate(ref):
        assert exp.call(i) == i.to_bytes(4, "little") + bytes.fromhex(e["call_hex"])[4:], i
        assert exp.trace(i).hex() == "".join(e["trace_hex"]), i
        assert exp.channels_of(i) == sorted({x[0] for x in e["lookups"]}), i
        look[i], line[i] = want_counts(e)
    c = exp.counts
    assert c["lookups"] == look.sum(0).tolist() and c["lines"] == line.sum(0).tolist()
    ends = [min(k, len(ref)) for k in range(c["cum_every"], len(ref) + c["cum_every"], c["cum_every"])]
    assert c["cum_lookups"] == [look[:k].sum(0).tolist() for k in ends]
    assert c["cum_lines"] == [line[:k].sum(0).tolist() for k in ends]
    assert c["bases"] == sum(sum(x) for _e, x in ref)
    assert c["kmers"] == sum(e["kmer_count"] for e, _ in ref)
    assert c["hit_groups"] == sum(e["hit_groups"] for e, _ in ref)
    assert c["classified"] == sum(e["classified"] for e, _ in ref)
    assert c["escalated"] == sum(e["escalate"] for e, _ in ref)
    assert c["oracle_classified"] == sum(e["oracle_call"] != 0 for e, _ in ref)
    assert c["classified"] + c["escalated_classified"] == c["oracle_classified"]
    return c


def test_cum_every_is_65536():
    assert expect_cut.CUM_EVERY == 65536 and expect_cut.CUM_EVERY % expect_cut.CHUNK == 0


@pytest.mark.parametrize("paired", [True, False])
def test_jobs_do_not_change_output(tmp_path, cut, paired, monkeypatch):
    monkeypatch.setattr(expect_cut, "CHUNK", 32)  # many chunks, and cumulative rows inside a small cut
    monkeypatch.setattr(expect_cut, "CUM_EVERY", 128)
    b, p1, p2 = cut
    paths = [p1, p2] if paired else [p1]
    got = []
    for jobs in (1, 4):
        d = tmp_path / f"out{jobs}"
        expect_cut.run(b.path, paths, d, jobs=jobs, trace=True)
        got.append({p.name: p.read_bytes() for p in d.iterdir()})
    assert got[0] == got[1]
    assert set(got[0]) == {"calls.bin", "chan_mask.npy", "counts.json", "trace.bin", "trace_off.npy"}
    c = check_run(tmp_path / "out4", reference(K2Db(str(b.path)), paths, paired))
    assert c["n"] == 600 and len(c["cum_lines"]) == 5 and c["cum_lines"][-1] == c["lines"]
    assert 0 < c["classified"] and all(c["lookups"])
    assert c["model_identity"] == MODEL_IDENTITY and c["layout_py_blob"] == LAYOUT_BLOB
    assert c["hash_k2d_sha256"] == vecfmt.sha256_file(b.path / "hash.k2d")
    assert c["taxo_k2d_sha256"] == vecfmt.sha256_file(b.path / "taxo.k2d")
    assert c["opts_fields_sha256"] == vecfmt.opts_fields_digest(b.path / "opts.k2d")
    assert c["expect_cut_py_blob"] == expect_cut.git_blob(CORE / "ref" / "expect_cut.py")
    assert c["reads_sha256"] == {p.name: vecfmt.sha256_file(p) for p in paths}
    assert c["calls_sha256"] == vecfmt.sha256_bytes(got[0]["calls.bin"])


def test_oversize_fragment(tmp_path, cut):
    """arch.md 10.2: more than 16,368 symbols (the mate boundary included) -> CALL with only OVERSIZE, END(0), no
    lookup, no bases; one symbol fewer is classified."""
    b, *_ = cut
    g = max((x[1] for x in b.genomes), key=len)
    s = (g * (16368 // len(g) + 2))
    lim = expect_cut.FRAG_MAX_SYM
    assert lim == 16368
    f1 = write_fastq(tmp_path / "o_1.fastq", [s[:lim - 101], s[:lim - 100], s[:100]], 1)
    f2 = write_fastq(tmp_path / "o_2.fastq", [s[:100]] * 3, 2)
    expect_cut.run(b.path, [f1, f2], tmp_path / "o", jobs=1, trace=True)
    e = expect_cut.load_expected(tmp_path / "o")
    assert e.call(1) == vecfmt.call_record(1, 0, 0, 0, 32)
    assert e.trace(1) == vecfmt.trace_record(vecfmt.KIND_END, 0, 0)
    assert e.channels_of(1) == []
    assert e.call(0)[14] & 32 == 0 and e.channels_of(0)
    assert e.counts["oversize"] == 1 and e.counts["bases"] == lim - 101 + 100 + 200


def test_without_trace(tmp_path, cut):
    b, p1, p2 = cut
    expect_cut.run(b.path, [p1, p2], tmp_path / "nt", jobs=1, trace=False)
    e = expect_cut.load_expected(tmp_path / "nt")
    assert not (tmp_path / "nt" / "trace.bin").exists() and e.counts["trace"] is False
    with pytest.raises(ValueError, match="--trace"):
        e.trace(0)


@pytest.mark.parametrize("jobs", [1, 2])
def test_failed_run_leaves_nothing(tmp_path, cut, jobs, monkeypatch):
    b, p1, p2 = cut
    monkeypatch.setattr(expect_cut, "CHUNK", 64)
    monkeypatch.setattr(expect_cut, "CUM_EVERY", 128)
    real = expect_cut.classify_chunk

    def boom(db, lay, base, frags, trace):
        if base >= 256:
            raise RuntimeError("boom")
        return real(db, lay, base, frags, trace)

    out = tmp_path / "res" / "x"
    monkeypatch.setattr(expect_cut, "classify_chunk", boom)
    with pytest.raises(RuntimeError, match="boom"):
        expect_cut.run(b.path, [p1, p2], out, jobs=jobs, trace=True)
    assert list(out.parent.iterdir()) == []
    monkeypatch.setattr(expect_cut, "classify_chunk", real)
    expect_cut.run(b.path, [p1, p2], out, jobs=jobs, trace=True)  # restarts cleanly
    with pytest.raises(vecfmt.GenerationError, match="exists"):
        expect_cut.run(b.path, [p1, p2], out, jobs=jobs, trace=True)


def test_lines_are_counted_on_the_extended_layout(tmp_path):
    """arch.md 9: a probe that wraps past the last cell goes on in the SAME extended line when capacity % 16 != 0. The
    physical count (batch.lines_per_lookup, the Gate 0 statistics) sees a second line, line 0."""
    cap = next(c for c in range(50, 100000) if c % 16 and H_C % c == c - 1)
    db = K2Db(str(write_db(tmp_path / "wrap", {cap - 1: (KEY_C ^ 1, 3), 0: (KEY_C, 5)}, cap, key_bits=KB,
                           value_bits=VB)))
    c = expect_cut.classify_chunk(db, Layout(cap, 0), 0, [[Record("r", b"C" * 36)]], trace=False)
    assert c.lookups == [0, 0, 0, 1] and c.sums["hit_groups"] == 1  # one lookup, two cells: cap - 1, then cell 0
    assert (cap - 1) // 16 == cap // 16  # extended cells cap - 1 and cap share a line
    assert c.lines == [0, 0, 0, 1]
    assert batch.lines_per_lookup(np.array([cap - 1]), np.array([2]), cap).tolist() == [2]


def test_load_refuses_another_model_or_index(tmp_path, cut, monkeypatch):
    b, p1, p2 = cut
    d = tmp_path / "s"
    db = tmp_path / "index"
    shutil.copytree(b.path, db)
    expect_cut.run(db, [p1, p2], d, jobs=1, trace=False)
    assert expect_cut.load_expected(d).n == expect_cut.load_expected(d, db_dir=b.path).n == 600

    def refused(what):
        with pytest.raises(expect_cut.StaleExpected, match=what):
            expect_cut.load_expected(d)

    with monkeypatch.context() as m:
        m.setattr(batch, "model_identity", lambda: "0" * 64)
        refused("model_identity")
    with monkeypatch.context() as m:
        m.setattr(expect_cut, "git_blob", lambda _p: "0" * 40)
        refused("layout_py_blob")
    with monkeypatch.context() as m:
        m.setattr(expect_cut, "PARAMS", Params(minimum_hit_groups=2, t_max=16))
        refused("params")
    for name, key, at in (("hash.k2d", "hash_k2d_sha256", -1), ("taxo.k2d", "taxo_k2d_sha256", -1),
                          ("opts.k2d", "opts_fields_sha256", 40)):  # byte 40: minimum_acceptable_hash_value
        good = (db / name).read_bytes()
        bad = bytearray(good)
        bad[at] ^= 1
        (db / name).write_bytes(bad)
        refused(key)
        (db / name).write_bytes(good)
    text = (d / "counts.json").read_text()
    for key in ("db_dir", "taxo_k2d_sha256"):  # a counts.json of before fix round 1
        (d / "counts.json").write_text(json.dumps({k: v for k, v in json.loads(text).items() if k != key}))
        refused(key)
    (d / "counts.json").write_text(text)
    assert expect_cut.load_expected(d).n == 600
    shutil.rmtree(db)
    refused("cannot be checked")


@pytest.mark.parametrize("sig", [signal.SIGTERM, signal.SIGHUP, signal.SIGKILL])
def test_killed_run_publishes_nothing(cut, sig):
    """On the core's own (NFS) file system: SIGTERM and SIGHUP remove the partial directory; SIGKILL leaves only it; neither
    leaves a worker behind, and a rerun succeeds."""
    b, p1, p2 = cut
    for p in (p1, p2):
        p.write_bytes(p.read_bytes() * 150)  # long enough to be caught in the middle
    (CORE / ".scratch").mkdir(exist_ok=True)
    root = Path(tempfile.mkdtemp(prefix="expect_kill_", dir=CORE / ".scratch"))
    try:
        cmd = [sys.executable, "-I", str(CORE / "ref" / "expect_cut.py"), "--db", str(b.path), "--fq1", str(p1),
               "--fq2", str(p2), "--out", str(root / "x"), "--jobs", "2", "--trace"]
        # the default SIGHUP even when this test runs under nohup
        p = subprocess.Popen(cmd, stdout=subprocess.DEVNULL,
                             preexec_fn=lambda: signal.signal(signal.SIGHUP, signal.SIG_DFL))
        until = time.monotonic() + 60
        while not any(f.stat().st_size for f in root.glob(".x.partial-*/calls.bin")):
            assert p.poll() is None and time.monotonic() < until
            time.sleep(0.02)
        kids = Path(f"/proc/{p.pid}/task/{p.pid}/children").read_text().split()
        assert len(kids) == 2
        p.send_signal(sig)
        assert p.wait(60) == (-sig if sig == signal.SIGKILL else 128 + sig)
        assert [f.name[:11] for f in root.iterdir()] == ([".x.partial-"] if sig == signal.SIGKILL else [])
        time.sleep(1)
        assert not [k for k in kids if Path(f"/proc/{k}").exists()]
        assert subprocess.run(cmd, stdout=subprocess.DEVNULL).returncode == 0
        assert expect_cut.load_expected(root / "x").n == 90000
    finally:
        shutil.rmtree(root)


def test_load_refuses_damage(tmp_path, cut):
    b, p1, p2 = cut
    expect_cut.run(b.path, [p1, p2], tmp_path / "d", jobs=1, trace=True)
    for name in ("calls.bin", "trace.bin", "trace_off.npy", "chan_mask.npy"):
        p = tmp_path / "d" / name
        good = p.read_bytes()
        p.write_bytes(good[:-1] + bytes([good[-1] ^ 1]))
        with pytest.raises(ValueError, match=name):
            expect_cut.load_expected(tmp_path / "d")
        p.write_bytes(good)
    (tmp_path / "d" / "counts.json").unlink()
    with pytest.raises(FileNotFoundError):
        expect_cut.load_expected(tmp_path / "d")


def test_refuses_reads_that_differ_from_their_pin(tmp_path, cut):
    b, p1, p2 = cut
    p1.with_name(p1.name + ".sha256").write_text("0" * 64 + "  c_1.fastq\n")
    with pytest.raises(vecfmt.GenerationError, match="pinned"):
        expect_cut.run(b.path, [p1, p2], tmp_path / "p", jobs=1, trace=False)
    assert not (tmp_path / "p").exists()


def test_model_identity_unchanged():
    assert batch.model_identity() == MODEL_IDENTITY
    assert expect_cut.git_blob(CORE / "ref" / "kmer" / "layout.py") == LAYOUT_BLOB
    assert expect_cut.PARAMS == Params(minimum_hit_groups=2, t_max=8)


@pytest.mark.main_index
@pytest.mark.parametrize("stem", ["hmp_mock", "zymo_mock"])
def test_equals_expected_for(tmp_path, stem):
    """2,000 pairs sampled over each 1 M cut, the main index: every record and count equals the reference path's."""
    d = CORE / "data" / "reads" / stem
    idx = sorted(random.Random(20261221).sample(range(1_000_000), 2000))
    pairs = gv.fastq_pairs(d / f"{stem}_1000000_1.fastq", d / f"{stem}_1000000_2.fastq", idx)
    paths = [tmp_path / "s_1.fastq", tmp_path / "s_2.fastq"]
    for m, p in enumerate(paths):
        p.write_bytes(b"".join(pairs[i][m] for i in idx))  # whole 4-line records of the cut
    db = K2Db(str(MAIN))
    for paired in (True, False):
        use = paths if paired else paths[:1]
        expect_cut.run(MAIN, use, tmp_path / f"o{paired}", jobs=2, trace=True)
        c = check_run(tmp_path / f"o{paired}", reference(db, use, paired))
        assert c["n"] == 2000
