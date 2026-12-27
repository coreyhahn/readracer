# SPDX-License-Identifier: Apache-2.0
"""sw/km_load.py: slices against the model's sparse image, loads and readbacks on the fake card."""
import hashlib
import json
import os
import shutil
import signal
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

import km_card as K
import km_load as L
from km_fake_card import KmFakeCard
from kmer import layout, vecfmt
from kmer.k2db import K2Db

from .test_km_card import Child

CORE = Path(__file__).resolve().parents[2]
VECTORS = CORE / "tb" / "vectors"
SMALL = CORE / "data" / "index_small" / "db"
MAIN = CORE / "data" / "index_main" / "db"
SYNTH = CORE / "data" / "synth"
# vector database -> the Kraken 2 database it was cut from
SOURCES = {("synth", "db"): SYNTH / "small" / "db", ("layout", "db"): SYNTH / "small" / "db",
           ("paired", "db"): SYNTH / "small" / "db", ("edge", "db_tiny"): SYNTH / "tiny" / "db",
           ("edge", "db_capped"): SYNTH / "capped" / "db", ("real", "db"): CORE / "data" / "index_ncbi22" / "db"}


def need(path):
    if not (path / "hash.k2d").exists():
        pytest.skip(f"{path}/hash.k2d is not there (git-ignored data)")
    return path


def edge_lines(lay, c):
    """Local lines worth testing: the slice's two ends and everything around the table's end."""
    first, count = lay.slice(c)
    wrap = lay.n_lines - 1 - first
    want = {*range(3), *range(count - lay.ov_lines - 2, count), *range(wrap - 1, wrap + 3), count // 2}
    return sorted(x for x in want if 0 <= x < count)


def check_slices(cells, lay, lines_of):
    db = SimpleNamespace(cells=cells, capacity=lay.capacity)
    for c in range(4):
        first, _count = lay.slice(c)
        lines = lines_of(c)
        want = layout.sparse_image(db, lay, [first + x for x in lines])
        for x in lines:
            assert L.slice_bytes(cells, lay, c, x, 1) == want[c, x], (c, x)
        a, b = min(lines), min(max(lines), min(lines) + 5000)
        whole = L.slice_bytes(cells, lay, c, a, b - a + 1)
        for x in lines:
            if x <= b:
                assert whole[64 * (x - a):64 * (x - a + 1)] == want[c, x]


@pytest.mark.parametrize("cap", [1, 5, 16, 17, 100, 1000, 1023, 4097])
def test_slice_equals_sparse_image_tiny(cap):
    """Every line of every slice, the overlap that wraps (several times over for the smallest tables) included."""
    cells = np.random.default_rng(cap).integers(0, 1 << 32, cap, dtype=np.uint32).astype("<u4")
    lay = layout.Layout(cap, 3)
    check_slices(cells, lay, lambda c: list(range(lay.slice(c)[1])))


@pytest.mark.parametrize("key", [pytest.param(k, marks=pytest.mark.main_index if k[0] == "real" else ()) for k in SOURCES],
                         ids="/".join)
def test_slice_equals_sparse_image(key):
    """All six vector databases: the slices of the source table equal the committed sparse images, line for line, and
    layout.sparse_image at the slices' ends."""
    db = K2Db(str(need(SOURCES[key])))
    sdb = vecfmt.SparseDb(VECTORS / key[0] / key[1])
    assert db.capacity == sdb.capacity
    n = 0
    for c, img in enumerate(sdb.images):
        for ln, data in img.items():
            assert L.slice_bytes(db.cells, sdb.layout, c, ln, 1) == data
            n += 1
    assert n == sum(map(len, sdb.images)) > 80
    check_slices(db.cells, sdb.layout, lambda c: edge_lines(sdb.layout, c))


def test_slice_equals_sparse_image_small_index():
    """The Viral index: capacity % 16 != 0, so its last line is stitched from the table's end and its start."""
    db = K2Db(str(need(SMALL)))
    lay = layout.Layout(db.capacity, layout.ov_lines_for(layout.max_run(db)))
    assert db.capacity % 16
    check_slices(db.cells, lay, lambda c: edge_lines(lay, c))
    first, _count = lay.slice(3)
    last = L.slice_bytes(db.cells, lay, 3, lay.n_lines - 1 - first, 1)
    r = db.capacity % 16
    assert last == db.cells[-r:].tobytes() + db.cells[:16 - r].tobytes()


def test_slice_bounds():
    lay, cells = layout.Layout(1000, 2), np.zeros(1000, "<u4")
    count = lay.slice(1)[1]
    for a, n in ((-1, 1), (0, count + 1), (count, 1)):
        with pytest.raises(ValueError, match="outside its slice"):
            L.slice_bytes(cells, lay, 1, a, n)
    with pytest.raises(ValueError, match="capacity"):
        L.slice_bytes(cells[:-1], lay, 1, 0, 1)


# ------------------------------------------------------------------------------------------------ loads

@pytest.mark.parametrize("name", ["tiny", "small", "capped"])
def test_load_full(synth_dbs, vector_cases, monkeypatch, name):
    """A whole table: every line of every slice in the DDR4, sha256 per slice, CSRs, and the readback; in pieces small
    enough that every slice takes several."""
    monkeypatch.setattr(L, "CHUNK_LINES", 50)
    fake = KmFakeCard()
    rec = L.load_full(fake, synth_dbs[name])
    cells, lay = rec.source
    for c in range(4):
        count = lay.slice(c)[1]
        img = L.slice_bytes(cells, lay, c, 0, count)
        assert fake.mem.read(K.ddr4_addr(c), 64 * count) == img
        assert rec.image_sha256[c] == hashlib.sha256(img).hexdigest()
    assert rec.lines == [lay.slice(c)[1] for c in range(4)] and rec.bytes == 64 * sum(rec.lines)
    assert fake.rd(K.CSR_C) == rec.csr["C"] == lay.capacity and rec.csr["BASE3"] == 0
    assert 0 < rec.dma_s <= rec.load_s
    res = L.readback_full(fake, rec)
    assert res.ok and res.sha256 == rec.image_sha256 and res.n_diff == [0] * 4 and not res.diffs
    json.dumps([rec.to_dict(), res.to_dict()])
    # the oracle-built and the Python-built table answer alike: the committed cases of the same preset
    key = {"tiny": ("edge", "db_tiny"), "small": ("synth", "db"), "capped": ("edge", "db_capped")}[name]
    cases = vector_cases(*key)
    got, _info = fake.run_batch(b"".join(bytes.fromhex(c["fragment_hex"]) for c in cases), len(cases), False)
    assert [got[16 * i + 4:16 * i + 16].hex() for i in range(len(cases))] == [c["expected"]["call_hex"][8:] for c in cases]


@pytest.mark.parametrize("key", SOURCES, ids="/".join)
def test_load_sparse(key):
    """Exactly the stored lines are written and read back; the CSRs are tbprep's."""
    d = VECTORS / key[0] / key[1]
    fake = KmFakeCard()
    rec = L.load_sparse(fake, d)
    sdb = vecfmt.SparseDb(d)
    marks = {(c, p * 16384 + int(i)) for (c, p), (_b, m) in fake.mem.pages.items() for i in np.flatnonzero(m)}
    assert marks == {(c, ln) for c, img in enumerate(sdb.images) for ln in img}
    for c, img in enumerate(sdb.images):
        assert rec.image_sha256[c] == hashlib.sha256(b"".join(img[ln] for ln in sorted(img))).hexdigest()
    want = L.tbprep.csr_values(json.loads((d / "opts.json").read_text()), json.loads((d / "layout.json").read_text()))
    assert {n: rec.csr[n] for n in want} == want
    assert rec.nodes == len(sdb.taxonomy.parent) and dict(fake.parent) == sdb.taxonomy.parent
    res = L.readback_sparse(fake, rec)
    assert res.ok and res.bytes == rec.bytes == 64 * len(marks)
    with pytest.raises(ValueError, match="sparse"):
        L.readback_full(fake, rec)


def test_forest_refused(ref_conftest, tmp_path):
    """check_single_root: refused before anything is written."""
    tax = {**ref_conftest.TINY_TAXONOMY, 3: (0, 20)}
    fake = KmFakeCard()
    with pytest.raises(ValueError, match="taxonomy roots"):
        L.load_full(fake, ref_conftest.write_db(tmp_path / "forest", ref_conftest.ac_cells(), 1009, taxonomy=tax))
    assert not fake.log


# ------------------------------------------------------------------------------------------------ faults

@pytest.mark.parametrize("kind", ["full", "sparse"])
def test_readback_finds_flip(synth_dbs, kind):
    fake = KmFakeCard()
    if kind == "full":
        rec, readback = L.load_full(fake, synth_dbs["small"]), L.readback_full
        stored, once = (2, 700), (1, 1135)              # channel 1's last line
    else:
        rec, readback = L.load_sparse(fake, VECTORS / "synth" / "db"), L.readback_sparse
        lines = [(c, ln) for c, ln, _b in rec.source]
        stored, once = next(x for x in lines if x[0] == 2), next(x for x in lines if x[0] == 1)
    fake.flip_line(*stored, bit=52)
    fake.flip_read_once(*once, bit=300)
    n0 = len(fake.log)
    res = readback(fake, rec)
    assert not res.ok and res.n_diff == [0, 1, 1, 0]
    assert [(d.channel, d.line, d.kind, d.rereads_ok, d.bits) for d in res.diffs] == [
        (*once, L.READ_FLIP, 5, [300]), (*stored, L.STORED_FAULT, 0, [52])]
    for c, ln in (stored, once):
        single = [e for e in fake.log[n0:] if e == ("dma_r", K.ddr4_addr(c, ln), 64)]
        assert len(single) >= 5
    assert [a == b for a, b in zip(res.sha256, rec.image_sha256)] == [True, False, False, True]
    again = readback(fake, rec)                          # the flip was in the read, the fault stays
    assert again.n_diff == [0, 0, 1, 0]


def test_many_differences_are_counted_not_listed(synth_dbs, monkeypatch):
    fake = KmFakeCard()
    rec = L.load_full(fake, synth_dbs["small"])
    for ln in range(100):
        fake.flip_line(0, ln)
    res = L.readback_full(fake, rec)
    assert res.n_diff == [100, 0, 0, 0] and len(res.diffs) == L.MAX_DIFFS


def test_unstable_line_is_unresolved(synth_dbs, monkeypatch):
    fake = KmFakeCard()
    rec = L.load_sparse(fake, VECTORS / "edge" / "db_tiny")
    c, ln, _b = rec.source[0]
    real, n = fake._dma_r, [0]

    def noisy(g, k):
        b = bytearray(real(g, k))
        if g == K.ddr4_addr(c, ln):
            n[0] += 1
            b[n[0] % 8] ^= 1
        return bytes(b)
    monkeypatch.setattr(fake, "_dma_r", noisy)
    res = L.readback_sparse(fake, rec)
    assert [d.kind for d in res.diffs] == [L.UNRESOLVED]


# ------------------------------------------------------------------------------------------------ external ids

def test_write_extid(synth_dbs, tmp_path):
    db = K2Db(str(synth_dbs["small"]))
    assert L.write_extid(db, tmp_path / "e.bin") == db.taxonomy.node_count
    assert np.array_equal(np.fromfile(tmp_path / "e.bin", "<u8"), db.taxonomy.external_id)
    sdb = vecfmt.SparseDb(VECTORS / "real" / "db")
    n = L.write_extid(sdb, tmp_path / "s.bin")
    a = np.fromfile(tmp_path / "s.bin", "<u8")
    assert len(a) == n == sdb.taxonomy.node_count
    assert {i: int(a[i]) for i in sdb.taxonomy.external_id} == sdb.taxonomy.external_id
    assert np.count_nonzero(a == L.NO_EXTID) == n - len(sdb.taxonomy.external_id)
    assert sorted(p.name for p in tmp_path.iterdir()) == ["e.bin", "s.bin"]


CSRS = sorted(a + 4 * i for n, (a, bits) in K.CFG_REGS.items() if n not in ("N_FRAGS", "CTRL")
              for i in range(1 + (bits > 32)))


@pytest.mark.parametrize("addr", CSRS, ids=hex)
def test_lost_csr_write_leaves_no_table(addr):
    """A load in which one register does not take its value: C is 0 afterwards, so no batch runs on that table."""
    fake = KmFakeCard()
    real = fake.wr

    def wr(a, v):                               # the register takes another value (0 still arrives: the C = 0 writes)
        real(a, v ^ 66 if a == addr and (v or addr != K.CSR_C) else v)
    fake.wr = wr
    with pytest.raises(K.CardError, match="reads back"):
        L.load_sparse(fake, VECTORS / "synth" / "db")
    fake.wr = real
    assert fake.rd(K.CSR_C) == 0
    with pytest.raises(K.NoTable):
        fake.run_batch(bytes(32), 1, False)


@pytest.mark.parametrize("sig", [signal.SIGINT, signal.SIGTERM], ids=lambda s: s.name)
def test_interrupt_before_the_readback_of_c(tmp_path, sig):
    """C takes a wrong value, ^C (or a SIGTERM with its default action) from
    another process arrives before it is read back and once more before it is cleared: C is 0 when
    the exception appears, or the process ends."""
    with Child(tmp_path, "load", VECTORS / "synth" / "db") as c:
        c.after(1, sig)
        c.after(2, sig)
        rc = c.p.wait(60)
        want = ["C 0", "start", "start", "C 0"]             # the first one is the clearing that every load begins with
        assert (rc, c.log()) == ((0, want + ["KeyboardInterrupt", "done"]) if sig == signal.SIGINT else (-sig, want))


@pytest.mark.parametrize("exc", [KeyboardInterrupt, MemoryError, K.CardError])
def test_any_exception_clears_c(exc):
    fake = KmFakeCard()
    real = fake.write_cfg

    def write_cfg(values):
        real(values)
        if values.get("C"):
            raise exc("injected")
    fake.write_cfg = write_cfg
    with pytest.raises(exc, match="injected"):
        L.load_sparse(fake, VECTORS / "synth" / "db")
    assert fake.rd(K.CSR_C) == 0


@pytest.mark.parametrize("fault", ["lost", "error", "memory"])
def test_c_that_cannot_be_cleared_is_named(fault):
    """C reads back wrong and its clearing is lost, or fails: the error says that C may be left."""
    fake, bad = KmFakeCard(), []
    real = fake.wr

    def wr(a, v):
        if a == K.CSR_C and v:
            bad.append(1)
            v ^= 66
        elif a == K.CSR_C and bad:
            if fault == "error":
                raise K.DeviceError("CSR write", "at 0x110", 5, "EIO")
            if fault == "memory":
                raise MemoryError
            return
        real(a, v)
    fake.wr = wr
    with pytest.raises(K.CardError, match="written but not verified .*reads back.*no batch on this card"):
        L.load_sparse(fake, VECTORS / "synth" / "db")


# ------------------------------------------------------------------------------------------------ the preparation (Gate 3)

def table(cells, value_bits=12):
    return SimpleNamespace(cells=np.asarray(cells, "<u4"), capacity=len(cells), value_bits=value_bits)


@pytest.mark.parametrize("seed", range(6))
def test_one_pass_equals_the_models_max_run(seed, monkeypatch):
    """The threaded walk gives layout.max_run_info's run, length and first cell, for any piece size: runs over piece borders and
    over the table's end, equal runs (the first counts), tables that are nearly empty and nearly full."""
    rng = np.random.default_rng(seed)
    for cap in (1, 2, 5, 16, 17, 100, 1023, 4097):
        for load in (0.0, 0.3, 0.7, 0.97):
            cells = np.where(rng.random(cap) < load, rng.integers(1, 1 << 32, cap) | 1, rng.integers(0, 1 << 20, cap) << 12)
            cells[rng.integers(cap)] = 5 << 12                  # a key without a value is empty
            db = table(cells)
            for piece in (1, 3, 16, 64, 5000):
                monkeypatch.setattr(L, "SCAN_CELLS", piece)
                run, lay, sha = L.prepare(db)
                assert run == layout.max_run_info(db), (cap, load, piece)
                assert lay.ov_lines == layout.ov_lines_for(run.length) and lay.capacity == cap
            assert sha == [hashlib.sha256(L.slice_bytes(db.cells, lay, c, 0, lay.slice(c)[1])).hexdigest() for c in range(4)]


def test_a_full_table_is_refused():
    with pytest.raises(ValueError, match="no empty cell"):
        L.prepare(table([1] * 100))


@pytest.fixture
def cached(synth_dbs, tmp_path):
    """A database of the test's own, its identity, a cache that knows it, and the full load's record."""
    db = tmp_path / "db"
    shutil.copytree(synth_dbs["small"], db)
    cache = L.PrepCache(tmp_path / "cache")
    rec = L.load_full(KmFakeCard(), db, cache=cache, identity=L.identify(db))
    assert rec.prepared == "full" and len(list(cache.root.iterdir())) == 1
    return SimpleNamespace(db=db, cache=cache, rec=rec, entry=next(cache.root.iterdir()))


def no_full(monkeypatch):
    def prepare(db):
        raise AssertionError("the table was prepared in full")
    monkeypatch.setattr(L, "prepare", prepare)


def test_cached_load(cached, monkeypatch):
    """The second load reads no slice before the DMA, writes the same bytes and registers, and is read back against the cache's sha256."""
    no_full(monkeypatch)
    fake = KmFakeCard()
    rec = L.load_full(fake, cached.db, cache=cached.cache, identity=L.identify(cached.db))
    assert rec.prepared == "cached" and rec.cache_entry == str(cached.entry)
    for k in ("image_sha256", "csr", "lines", "bytes", "nodes", "max_run"):
        assert getattr(rec, k) == getattr(cached.rec, k)
    assert L.readback_full(fake, rec).ok
    json.dumps(rec.to_dict())


@pytest.mark.parametrize("name", ["hash.k2d", "opts.k2d", "taxo.k2d"])
def test_a_changed_file_is_another_key(cached, name):
    """One changed byte in any of the three files: nothing is found, the table is prepared anew."""
    ident = L.identify(cached.db)
    other = L.Identity({**ident.sha256, name: "0" * 64}, ident.stat)
    entry, why = cached.cache.get(other, K2Db(str(cached.db)))
    assert entry is None and why == "no entry"
    if name == "hash.k2d":
        flip(cached.db / name, 32 + 4 * 100 + 3)
        rec = L.load_full(KmFakeCard(), cached.db, cache=cached.cache, identity=L.identify(cached.db))
        assert rec.prepared == "full" and rec.image_sha256 != cached.rec.image_sha256 and len(list(cached.cache.root.iterdir())) == 2


def flip(path, at):
    """One bit, in place, with the file's times put back: what no stat() shows."""
    st = path.stat()
    with open(path, "r+b") as f:
        f.seek(at)
        b = f.read(1)[0]
        f.seek(at)
        f.write(bytes([b ^ 1]))
    os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns))


def unseen(ident, db):
    """The identity of before a change, as if stat() had not shown it (a medium that rots, a clock that was set back)."""
    return L.Identity(ident.sha256, {n: L.stat_of(db / n) for n in L.DB_FILES})


def test_files_changed_after_they_were_hashed(cached):
    ident = L.identify(cached.db)
    os.utime(cached.db / "hash.k2d")
    fake = KmFakeCard()
    with pytest.raises(ValueError, match="hash.k2d changed after its sha256 was taken"):
        L.load_full(fake, cached.db, cache=cached.cache, identity=ident)
    assert not fake.log


def test_a_change_that_stat_does_not_show_fails_the_readback(cached):
    """The rest of the argument: the source's bytes go to the card, the cache's sha256 are of the bytes that were hashed. The card
    equals the source here, line for line, and the readback is still not ok."""
    ident = L.identify(cached.db)
    flip(cached.db / "hash.k2d", 32 + 4 * 100 + 3)
    ident = unseen(ident, cached.db)
    fake = KmFakeCard()
    rec = L.load_full(fake, cached.db, cache=cached.cache, identity=ident)
    res = L.readback_full(fake, rec)
    assert rec.prepared == "cached" and not res.ok and res.n_diff == [0] * 4
    assert sum(a != b for a, b in zip(res.sha256, rec.image_sha256)) >= 1


@pytest.mark.parametrize("name", ["layout.py", "k2db.py", "km_load.py"])
def test_other_code_is_another_key(cached, monkeypatch, name):
    monkeypatch.setitem(L.CODE_BLOBS, name, "0" * 40)
    rec = L.load_full(KmFakeCard(), cached.db, cache=cached.cache, identity=L.identify(cached.db))
    assert rec.prepared == "full" and len(list(cached.cache.root.iterdir())) == 2


def test_the_code_blobs_are_gits():
    import subprocess
    for name, rel in (("layout.py", "ref/kmer/layout.py"), ("k2db.py", "ref/kmer/k2db.py"), ("km_load.py", "sw/km_load.py")):
        got = subprocess.run(["git", "-C", str(CORE), "hash-object", rel], capture_output=True, text=True, check=True).stdout.strip()
        assert L.CODE_BLOBS[name] == got


def rewrite(entry, fn, seal=True):
    e = json.loads(entry.read_text())
    fn(e)
    if seal:
        e["seal"] = L.PrepCache.seal(e)
    entry.write_text(json.dumps(e))


BAD = {
    "cut short": (lambda p: p.write_text(p.read_text()[:-20]), "not readable"),
    "a changed digit": (lambda p: rewrite(p, lambda e: e.update(max_run=e["max_run"] + 1), seal=False), "seal"),
    "another key's": (lambda p: rewrite(p, lambda e: e["key"].update({"taxo.k2d": "1" * 64})), "another key"),
    "a longer run": (lambda p: rewrite(p, lambda e: e.update(max_run=e["max_run"] + 1)), "the longest run"),
    "a shorter run": (lambda p: rewrite(p, lambda e: e.update(max_run=e["max_run"] - 1)), "the longest run"),
    "a moved run": (lambda p: rewrite(p, lambda e: e.update(run_start=e["run_start"] + 1)), "the longest run"),
    "other lines": (lambda p: rewrite(p, lambda e: e["lines"].reverse() or e["lines"].append(1)), "layout"),
    "no run": (lambda p: rewrite(p, lambda e: e.pop("max_run")), "not readable"),
}


@pytest.mark.parametrize("what", BAD)
def test_a_damaged_entry_is_not_used(cached, what):
    """Refused by the checks of every load, said in the record, prepared in full, and replaced by a good entry."""
    spoil, why = BAD[what]
    good = json.loads(cached.entry.read_text())
    spoil(cached.entry)
    rec = L.load_full(KmFakeCard(), cached.db, cache=cached.cache, identity=L.identify(cached.db))
    assert rec.prepared == "full" and why in rec.prepare_note and rec.image_sha256 == cached.rec.image_sha256
    now = json.loads(cached.entry.read_text())
    assert {k: now[k] for k in ("key", "max_run", "run_start", "image_sha256")} == {k: good[k] for k in ("key", "max_run", "run_start", "image_sha256")}


def test_wrong_sha256_in_a_sealed_entry_fails_the_readback(cached):
    rewrite(cached.entry, lambda e: e["image_sha256"].__setitem__(2, "2" * 64))
    fake = KmFakeCard()
    rec = L.load_full(fake, cached.db, cache=cached.cache, identity=L.identify(cached.db))
    res = L.readback_full(fake, rec)
    assert rec.prepared == "cached" and not res.ok and res.n_diff == [0] * 4


def second_run(cells, mask):
    """A run of occupied cells that is not the longest one: (first cell, length)."""
    empty = np.flatnonzero((np.asarray(cells) & mask) == 0)
    gaps = np.diff(empty) - 1
    i = int(np.flatnonzero((gaps > 0) & (gaps < gaps.max()))[0])
    return int(empty[i]) + 1, int(gaps[i])


def test_only_the_full_verification_sees_a_sealed_shorter_run(cached):
    """The limit of the cheap checks and of the readback: an entry that names a real but not the longest run, sealed, with the sha256 of
    the slices it leads to. No damage makes one, only code that computes wrongly under the same blobs. verify=True finds it."""
    db = K2Db(str(cached.db))
    start, n = second_run(db.cells, (1 << db.value_bits) - 1)
    lay = layout.Layout(db.capacity, layout.ov_lines_for(n))
    sha = [hashlib.sha256(L.slice_bytes(db.cells, lay, c, 0, lay.slice(c)[1])).hexdigest() for c in range(4)]
    rewrite(cached.entry, lambda e: e.update(max_run=n, run_start=start, image_sha256=sha, lines=[lay.slice(c)[1] for c in range(4)]))
    fake, ident = KmFakeCard(), L.identify(cached.db)
    rec = L.load_full(fake, cached.db, cache=cached.cache, identity=ident)
    assert rec.prepared == "cached" and L.readback_full(fake, rec).ok
    fake = KmFakeCard()
    with pytest.raises(L.StaleCache, match="max_run"):
        L.load_full(fake, cached.db, cache=cached.cache, identity=ident, verify=True)
    assert not fake.log


def test_verified_load(cached):
    ident = L.identify(cached.db)
    assert L.load_full(KmFakeCard(), cached.db, cache=cached.cache, identity=ident, verify=True).prepared == "verified"
    cached.entry.unlink()
    rec = L.load_full(KmFakeCard(), cached.db, cache=cached.cache, identity=ident, verify=True)
    assert rec.prepared == "full" and rec.prepare_note == "no entry" and cached.entry.exists()


def test_a_cache_that_cannot_be_written_does_not_stop_a_load(cached):
    cached.entry.unlink()
    cached.cache.root.rmdir()
    cached.cache.root.write_text("a file")
    rec = L.load_full(KmFakeCard(), cached.db, cache=cached.cache, identity=L.identify(cached.db))
    assert rec.prepared == "full" and "not written" in rec.prepare_note


# ------------------------------------------------------------------------------------------------ the remembered identity

@pytest.fixture
def plain(synth_dbs, tmp_path, monkeypatch):
    """A user's database outside any session, an empty cache, and the files that were hashed since the last look."""
    db = tmp_path / "db"
    shutil.copytree(synth_dbs["small"], db)
    monkeypatch.setattr(L, "SETTLED_NS", 0)
    seen, real = [], L.sha256_file

    def sha256_file(p):
        seen.append(Path(p).name)
        return real(p)
    monkeypatch.setattr(L, "sha256_file", sha256_file)

    def load(path=db, **kw):
        seen.clear()
        fake = KmFakeCard()
        rec = L.load_full(fake, path, cache=L.PrepCache(tmp_path / "cache"), **kw)
        assert L.readback_full(fake, rec).ok
        return rec, sorted(seen)
    return SimpleNamespace(db=db, load=load, cache=L.PrepCache(tmp_path / "cache"), tmp=tmp_path)


ALL = sorted(["hash.k2d", "opts.k2d", "taxo.k2d"])


def test_first_and_later_use(plain):
    rec, hashed = plain.load()
    assert hashed == ALL and (rec.prepared, rec.identity) == ("full", "hashed")
    rec2, hashed = plain.load()
    assert hashed == [] and (rec2.prepared, rec2.identity) == ("cached", "remembered")
    assert rec2.image_sha256 == rec.image_sha256 and rec2.csr == rec.csr


def test_a_given_identity_is_not_looked_up(plain):
    """km_session's way: what it hashed in this session counts, whatever is remembered."""
    plain.load()
    rec, _ = plain.load(identity=L.identify(plain.db))
    assert (rec.prepared, rec.identity) == ("cached", "given")


def test_verify_hashes_again(plain):
    plain.load()
    rec, hashed = plain.load(verify=True)
    assert hashed == ALL and (rec.prepared, rec.identity) == ("verified", "hashed")


def test_a_changed_file(plain):
    """One bit, in place, the mtime put back: ctime shows it."""
    first, _ = plain.load()
    flip(plain.db / "hash.k2d", 32 + 4 * 100 + 3)
    rec, hashed = plain.load()
    assert hashed == ["hash.k2d"] and rec.prepared == "full" and rec.image_sha256 != first.image_sha256


def test_a_replaced_file(plain):
    """Another file under the name, of the same size and mtime."""
    first, _ = plain.load()
    f, new = plain.db / "hash.k2d", plain.db / "new"
    shutil.copy2(f, new)
    flip(new, 32 + 4 * 100 + 3)
    st = f.stat()
    os.utime(new, ns=(st.st_atime_ns, st.st_mtime_ns))
    os.replace(new, f)
    assert f.stat().st_mtime_ns == st.st_mtime_ns and f.stat().st_size == st.st_size
    rec, hashed = plain.load()
    assert hashed == ["hash.k2d"] and rec.prepared == "full" and rec.image_sha256 != first.image_sha256


def test_a_touched_file(plain):
    """The same bytes: hashed again, and then the cache's entry is good."""
    first, _ = plain.load()
    os.utime(plain.db / "hash.k2d")
    rec, hashed = plain.load()
    assert hashed == ["hash.k2d"] and rec.identity == "hashed" and rec.image_sha256 == first.image_sha256
    assert plain.load()[1] == []


def test_a_copied_database(plain):
    """Another path is another file: hashed; its entry is the first one's."""
    plain.load()
    other = plain.tmp / "copy"
    shutil.copytree(plain.db, other)
    rec, hashed = plain.load(other)
    assert hashed == ALL and rec.identity == "hashed" and len(list(plain.cache.root.glob("*.json"))) == 1
    assert plain.load(other)[1] == [] and plain.load()[1] == []


def test_a_change_during_the_hashing(plain, monkeypatch):
    real = L.sha256_file

    def slow(p):
        h = real(p)
        if Path(p).name == "hash.k2d":
            flip(p, 32 + 4 * 100 + 3)
        return h
    monkeypatch.setattr(L, "sha256_file", slow)
    with pytest.raises(ValueError, match="hash.k2d changed"):
        plain.load()


def test_a_file_that_changed_a_moment_ago_is_not_remembered(plain, monkeypatch):
    """Two changes within one tick of the file system's clock look like one."""
    monkeypatch.setattr(L, "SETTLED_NS", 60_000_000_000)
    os.utime(plain.db / "opts.k2d")
    plain.load()
    assert "opts.k2d" in plain.load()[1]


@pytest.mark.parametrize("spoil", [lambda p: p.write_text(p.read_text()[:-9]), lambda p: p.write_text("[]"),
                                   lambda p: p.write_text(p.read_text().replace('"sha256": "', '"sha256": "0'))])
def test_a_damaged_memory(plain, spoil):
    plain.load()
    for p in (plain.cache.root / "identity").iterdir():
        spoil(p)
    rec, hashed = plain.load()
    assert hashed == ALL and rec.identity == "hashed"


def test_what_it_cannot_see_the_readback_does(plain, monkeypatch):
    """The content changed and stat() is as it was: the identity is remembered, wrongly. Without a readback nothing would say so."""
    plain.load()
    old = {n: L.stat_of(plain.db / n) for n in L.DB_FILES}
    flip(plain.db / "hash.k2d", 32 + 4 * 100 + 3)
    monkeypatch.setattr(L, "stat_of", lambda p: old[Path(p).name])
    fake = KmFakeCard()
    rec = L.load_full(fake, plain.db, cache=plain.cache)
    assert (rec.prepared, rec.identity) == ("cached", "remembered") and not L.readback_full(fake, rec).ok
