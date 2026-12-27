# SPDX-License-Identifier: Apache-2.0
"""The numpy batch path equals the reference path (Decision 7): same output lines, same Result fields, same
per-fragment statistics, on hand-made tables and on 2,000 fragments sampled with a fixed seed from each read set.
"""
import json
import random
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from conftest import write_db
from kmer import batch
from kmer import classify as kc
from kmer.cht import murmur_hash3
from kmer.classify import Params, classify_fragment, output_line
from kmer.k2db import K2Db
from kmer.reads import Record, read_fastx
from kmer.scanner import minimizers

CORE = Path(__file__).resolve().parents[2]
SMALL = CORE / "data" / "index_small" / "db"
MAIN = CORE / "data" / "index_main" / "db"
READS = CORE / "data" / "reads"
SETS = {"hmp_mock": READS / "hmp_mock" / "hmp_mock_1000000", "zymo_mock": READS / "zymo_mock" / "zymo_mock_1000000"}
SAMPLE = 2000
SEED = 20261126


def _random_seq(rng, n):
    alphabet = b"ACGTACGTACGTACGTacgtNNRY"
    return bytes(rng.choice(alphabet) for _ in range(n))


def test_scan_matches_reference_scanner():
    rng = random.Random(1)
    db_opts = SimpleNamespace(k=35, l=31, dna_db=True, revcom_version=1, toggle_mask=0xE37E28C4271B5A2D,
                              spaced_seed_mask=0x3FFFFFFFF3333333)
    seqs = [_random_seq(rng, rng.choice([0, 1, 30, 31, 34, 35, 36, 40, 70, 151, 300])) for _ in range(400)]
    # dense and sparse N patterns, lone non-base first bases, CR
    seqs += [b"N" + b"ACGT" * 20, b"ACGT" * 9 + b"N" + b"TTGCA" * 10, b"\r" + b"GATTACA" * 8,
             bytes(rng.choice(b"ACGT") for _ in range(200)).replace(b"A", b"N", 3)]
    item_mate, item_pos, mz, amb = batch.scan(db_opts, seqs)
    got = [[] for _ in seqs]
    for m, p, v, a in zip(item_mate.tolist(), item_pos.tolist(), mz.tolist(), amb.tolist()):
        got[m].append((None if a else v, p))
    for s, g in zip(seqs, got):
        assert g == list(minimizers(s, db_opts)), s


def _equal_paths(db, frags, params):
    """Reference vs batch: Results, lines and statistics."""
    ref = [classify_fragment(db, [m.seq for m in f], params) for f in frags]
    ref_lines = [output_line(db, f[0].id, [len(m.seq) for m in f], r) + "\n" for f, r in zip(frags, ref)]
    out = batch.classify_batch(db, frags, params, want_results=True)
    assert out.lines == ref_lines
    assert out.results == ref
    for name in batch.STATS_DTYPES:
        want = np.array([kc.stats_row(db, r)[name] for r in ref], dtype=batch.STATS_DTYPES[name])
        assert np.array_equal(out.stats[name], want), name
    # the histograms count every lookup once
    assert int(out.probe_hist.sum()) == sum(len(r.lines_touched) for r in ref)
    assert int(out.lines_hist.sum()) == int(out.probe_hist.sum())
    return out


def test_batch_equals_reference_on_tiny_tables(tmp_path):
    rng = random.Random(7)
    m_c = 0x1555555551111111
    h_c = murmur_hash3(m_c)
    cap = 97
    cells = {0: (0, 4), h_c % cap: ((h_c >> 44) ^ 1, 3), (h_c % cap + 1) % cap: (h_c >> 44, 5)}
    # a nearly full table with keys that never match: long probes and wraps past the last cell
    full = {i: (0xFFFFF, 1 + i % 6) for i in range(cap) if i % 31}
    for i, (name, cl, mh) in enumerate((("plain", cells, 0), ("capped", cells, h_c), ("full", full, 0))):
        db = K2Db(str(write_db(tmp_path / name, cl, cap, key_bits=20, value_bits=12, min_hash=mh)))
        a, c, n = b"A" * 36, b"C" * 36, b"N"
        seqs = [a + n + c, a + n + a, c + n + a + n + c, b"A" * 40, b"N" * 40, b"", a.lower(), b"G" * 50]
        seqs += [_random_seq(rng, rng.choice([0, 20, 35, 36, 80, 150])) for _ in range(60)]
        seqs += [b"".join(rng.choice([a, c, n, b"T" * 3, b"GG"]) for _ in range(8)) for _ in range(5)]
        frags = [[Record(f"s{j}", s)] for j, s in enumerate(seqs)]
        frags += [[Record(f"p{j}/1", seqs[j]), Record(f"p{j}/2", seqs[-1 - j])] for j in range(len(seqs))]
        for params in (Params(), Params(minimum_hit_groups=1), Params(t_max=1), Params(minimum_hit_groups=0,
                                                                                         t_max=0)):
            _equal_paths(db, frags, params)


def _sample(name, paired, n=SAMPLE, seed=SEED):
    base = SETS[name]
    want = set(random.Random(f"{seed}-{name}").sample(range(1_000_000), n))
    mates = []
    for m in ((1, 2) if paired else (1,)):
        recs = [r for i, r in enumerate(read_fastx(f"{base}_{m}.fastq")) if i in want]
        assert len(recs) == n
        mates.append(recs)
    return [list(f) for f in zip(*mates)]


def _write_fasta(path, recs):
    path.write_bytes(b"".join(b">" + r.id.encode("latin-1") + b"\n" + r.seq + b"\n" for r in recs))


def _read_set_case(tmp_path, index, name, paired):
    db = K2Db(str(index))
    frags = _sample(name, paired)
    params = Params()
    out = _equal_paths(db, frags, params)
    # the file path: reader, chunking, part files, the stats file
    files = []
    for m in range(len(frags[0])):
        p = tmp_path / f"mate{m + 1}.fa"
        _write_fasta(p, [f[m] for f in frags])
        files.append(str(p))
    lines_path = tmp_path / "out.txt"
    stats_path = tmp_path / "stats.npz"
    counts = batch.classify_file(db, files, params, lines_path, stats_path, paired=paired, chunk=700)
    assert lines_path.read_text(encoding="latin-1") == "".join(out.lines)
    assert counts["fragments"] == len(frags)
    assert counts["classified"] == out.oracle_classified
    with np.load(stats_path) as z:  # no pickle needed
        for nm, dt in batch.STATS_DTYPES.items():
            assert z[nm].dtype == dt and np.array_equal(z[nm], out.stats[nm]), nm
        assert np.array_equal(z["probe_hist"], out.probe_hist)
        assert np.array_equal(z["lines_b1_hist"], out.lines_hist)
        meta = json.loads(str(z["meta"]))
    assert meta["fragments"] == len(frags) and meta["capacity"] == db.capacity
    assert meta["params"] == {"minimum_hit_groups": 2, "t_max": None} and meta["paired"] == paired
    assert not Path(str(lines_path) + ".parts").exists()


CASES = [(n, p) for n in SETS for p in (False, True)]


@pytest.mark.parametrize("name,paired", CASES, ids=[f"{n}-{'paired' if p else 'single'}" for n, p in CASES])
def test_batch_equals_reference_on_read_sets(tmp_path, name, paired):
    _read_set_case(tmp_path, SMALL, name, paired)


@pytest.mark.main_index
@pytest.mark.parametrize("name,paired", CASES, ids=[f"{n}-{'paired' if p else 'single'}" for n, p in CASES])
def test_batch_equals_reference_on_read_sets_main(tmp_path, name, paired):
    _read_set_case(tmp_path, MAIN, name, paired)


def test_classify_file_restarts(tmp_path):
    # an interrupted run leaves finished chunks in <out>.parts; a rerun reuses them and gives the same files
    db = K2Db(str(SMALL))
    rng = random.Random(3)
    fa = tmp_path / "r.fa"
    _write_fasta(fa, [Record(f"r{i}", _random_seq(rng, 100)) for i in range(50)])
    whole = tmp_path / "whole.txt"
    batch.classify_file(db, [str(fa)], Params(), whole, tmp_path / "whole.npz", chunk=10)
    part = tmp_path / "part.txt"

    def stop(i, n):
        if i == 2:
            raise KeyboardInterrupt
    with pytest.raises(KeyboardInterrupt):
        batch.classify_file(db, [str(fa)], Params(), part, tmp_path / "part.npz", chunk=10, progress=stop)
    assert len(list((tmp_path / "part.txt.parts").glob("part_*.txt"))) == 3
    batch.classify_file(db, [str(fa)], Params(), part, tmp_path / "part.npz", chunk=10)
    assert part.read_bytes() == whole.read_bytes()
    with np.load(tmp_path / "whole.npz") as a, np.load(tmp_path / "part.npz") as b:
        for nm in batch.STATS_DTYPES:
            assert np.array_equal(a[nm], b[nm])
    # an input rewritten after an interruption (same size, other content) invalidates the parts (review M5)
    with pytest.raises(KeyboardInterrupt):
        batch.classify_file(db, [str(fa)], Params(), part, tmp_path / "part.npz", chunk=10, progress=stop)
    data = bytearray(fa.read_bytes())
    i = data.index(b"\n", 1) + 1  # first base of r0
    data[i] = ord("A") if data[i] != ord("A") else ord("C")
    fa.write_bytes(bytes(data))
    with pytest.raises(RuntimeError, match="another run"):
        batch.classify_file(db, [str(fa)], Params(), part, tmp_path / "part.npz", chunk=10)
    ident = batch.input_identity(str(fa))
    assert ident["size"] == len(data) and len(ident["edges_sha256"]) == 64 and ident["mtime_ns"] > 0
    assert len(batch.model_identity()) == 64
    # parts of a different run are refused
    (tmp_path / "x.txt.parts").mkdir()
    (tmp_path / "x.txt.parts" / "ident.json").write_text("{}")
    with pytest.raises(RuntimeError):
        batch.classify_file(db, [str(fa)], Params(), tmp_path / "x.txt")
