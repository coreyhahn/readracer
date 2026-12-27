# SPDX-License-Identifier: Apache-2.0
"""DDR4 layout (docs/arch.md section 9, plan Decision 4): slices with overlap, max_run, sparse image."""
import random
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from kmer.layout import LINES_PER_CHANNEL, Layout, max_run, max_run_info, ov_lines_for, sparse_image

CORE = Path(__file__).resolve().parents[2]
SMALL = CORE / "data" / "index_small" / "db"
MAIN = CORE / "data" / "index_main" / "db"

CAPS = [1, 5, 15, 16, 17, 63, 64, 65, 100, 1000, 1023, 1024, 4097]


def fake_db(cells, value_bits=8):
    cells = np.asarray(cells, dtype="<u4")
    return SimpleNamespace(cells=cells, capacity=len(cells), value_bits=value_bits)


def py_max_run(cells, value_bits):
    """Plain reference: longest cyclic run of cells whose value field is nonzero."""
    mask = (1 << value_bits) - 1
    occ = [(int(c) & mask) != 0 for c in cells]
    n = len(occ)
    if all(occ):
        raise ValueError("no empty cell")
    start = occ.index(False)
    best = run = 0
    for i in range(1, n + 1):
        if occ[(start + i) % n]:
            run += 1
            best = max(best, run)
        else:
            run = 0
    return best


@pytest.mark.parametrize("cap", CAPS)
@pytest.mark.parametrize("ov", [0, 1, 3])
def test_slices_cover_and_overlap(cap, ov):
    lay = Layout(cap, ov)
    n = -(-cap // 16)
    assert lay.n_lines == n
    firsts, counts = zip(*(lay.slice(c) for c in range(4)))
    assert firsts[0] == 0
    for c in range(4):
        own_end = firsts[c + 1] if c < 3 else n
        assert firsts[c] == c * n // 4
        assert counts[c] == own_end - firsts[c] + ov  # own range plus the overlap
    # every line of E in [0, n) is held by at least one channel; the overlap lines by the next channel too
    for line in range(n):
        holders = [c for c in range(4) if firsts[c] <= line < firsts[c] + counts[c]]
        assert holders
    # the overlap of channel c is the head of channel c+1's own range
    for c in range(3):
        for k in range(ov):
            if firsts[c + 1] + k < n:
                assert firsts[c + 1] + k < firsts[c] + counts[c]
    assert lay.fits()


def test_locate_roundtrip():
    for cap in CAPS + [10_000_019]:
        lay = Layout(cap, 2)
        rnd = random.Random(cap)
        cells = list(range(min(cap, 300))) + [rnd.randrange(cap) for _ in range(300)] + [cap - 1]
        for cell in cells:
            ch, local = lay.locate(cell)
            first, count = lay.slice(ch)
            assert 0 <= local < count
            assert first + local == cell // 16
            # the located channel is the one whose own range holds the line
            assert first <= cell // 16 < first + count - 2


def test_layout_no_probe_leaves_slice():
    rnd = random.Random(20261126)
    for trial in range(6):
        cap = rnd.choice([997, 2048, 4001, 6400, 10_007])
        occ = np.array([rnd.random() < 0.7 for _ in range(cap)])
        cells = occ.astype("<u4")  # value 1 = occupied, 0 = empty (value_bits 8)
        mr = max_run(fake_db(cells))
        assert mr == py_max_run(cells, 8)
        lay = Layout(cap, ov_lines_for(mr))
        for start in np.flatnonzero(occ):
            # probe reads every cell of the run from `start`, plus the empty cell that ends it (arch.md section 5)
            reads, i = 1, int(start)
            while occ[(i + 1) % cap]:
                i += 1
                reads += 1
            reads += 1
            assert lay.probe_fits(int(start), reads), (cap, start, reads)


def test_probe_overrun_is_detected_with_ov_too_small():
    # A table with one long run starting in the last cell of slice 0: ov_lines one too small for the probe
    # must be detected, the formula's OV must not.
    cap = 4096  # 256 lines, slices of 64 lines
    run = 200
    start = 64 * 16 - 1  # last cell of slice 0's own range
    cells = np.zeros(cap, dtype="<u4")
    cells[start:start + run] = 1
    mr = max_run(fake_db(cells))
    assert mr == run
    reads = run + 1  # the run, then its terminating empty cell
    ov = ov_lines_for(mr)
    assert Layout(cap, ov).probe_fits(start, reads)
    # the exact boundary: the last cell read is start + run, in extended line (start + run) // 16
    last_line = (start + run) // 16
    need = last_line - 64 + 1  # lines past slice 0's own range that the probe touches
    assert need <= ov
    assert not Layout(cap, need - 1).probe_fits(start, reads)
    assert Layout(cap, need).probe_fits(start, reads)
    # and the formula keeps a margin over that exact need
    assert ov >= need


def test_refuses_oversize():
    with pytest.raises(ValueError):
        Layout(2**32 + 16, 4)
    lay = Layout(2**32 + 16, 4, strict=False)
    assert not lay.fits()
    with pytest.raises(ValueError):
        Layout(2**32, 4)  # 2^26 own lines per channel plus the overlap: one line over
    assert Layout(2**32 - 64, 0).fits()  # 2^26 lines per channel exactly, no overlap


def test_ov_formula():
    assert ov_lines_for(0) == 2  # ceil(17 / 16)
    assert ov_lines_for(15) == 2
    assert ov_lines_for(16) == 3
    assert ov_lines_for(1000) == -(-1017 // 16)
    assert LINES_PER_CHANNEL == 2**26


@pytest.mark.parametrize("chunk", [1, 2, 3, 7, 16, 100, 10_000])
def test_max_run_chunked_equals_reference(chunk):
    rnd = random.Random(chunk)
    for _ in range(25):
        n = rnd.randrange(2, 400)
        p = rnd.choice([0.3, 0.7, 0.95])
        cells = [rnd.randrange(1, 255) if rnd.random() < p else 0 for _ in range(n)]
        if all(cells):
            cells[rnd.randrange(n)] = 0
        # a nonzero upper (key) part with a zero value field is still empty
        cells = [(c if c else rnd.randrange(0, 1 << 24) << 8) for c in cells]
        assert max_run(fake_db(cells), chunk=chunk) == py_max_run(cells, 8)


def test_max_run_across_chunk_boundary_and_wrap():
    # run crossing a chunk boundary
    cells = [0] * 20
    cells[6:13] = [1] * 7
    for chunk in (4, 5, 6, 7, 8, 13):
        assert max_run(fake_db(cells), chunk=chunk) == 7
    # run wrapping the end of the table: cells 17..19 and 0..3 (length 7), empty at 4
    cells = [1] * 4 + [0] * 13 + [1] * 3
    for chunk in (1, 3, 4, 5, 20):
        assert max_run(fake_db(cells), chunk=chunk) == 7
    info = max_run_info(fake_db(cells), chunk=5)
    assert (info.length, info.start) == (7, 17)
    # one empty cell only: the run is capacity - 1
    cells = [1] * 9 + [0]
    assert max_run(fake_db(cells), chunk=4) == 9
    # all empty
    assert max_run(fake_db([0] * 10), chunk=3) == 0


def test_max_run_no_empty_cell_is_error():
    with pytest.raises(ValueError):
        max_run(fake_db([1, 2, 3, 4]))
    with pytest.raises(ValueError):
        max_run(fake_db([1, 2, 3, 4]), chunk=2)


def test_sparse_image_bytes_and_overlap_and_tail_wrap():
    cap = 100  # 7 lines (6 full + 4 cells); E[100..111] = cell[0..11]
    cells = np.arange(1000, 1000 + cap, dtype="<u4")
    db = fake_db(cells)
    lay = Layout(cap, 2)
    n = lay.n_lines
    assert n == 7
    img = sparse_image(db, lay, range(0, n + 2))
    # channel starts: 0, 1, 3, 5 ; slice sizes own+2
    assert [lay.slice(c)[0] for c in range(4)] == [0, 1, 3, 5]
    # line 5 is the last line? line 6 holds cells 96..99 then wrap to cells 0..11
    last = img[(3, 1)]  # channel 3 local line 1 = extended line 6
    vals = np.frombuffer(last, dtype="<u4")
    assert list(vals[:4]) == [1096, 1097, 1098, 1099]
    assert list(vals[4:]) == [1000 + j for j in range(12)]
    assert len(last) == 64
    # extended line 7 = cells 112.. -> mod 100 = 12..27, only in channel 3 (local 2)
    vals = np.frombuffer(img[(3, 2)], dtype="<u4")
    assert list(vals) == [1000 + 12 + j for j in range(16)]
    # an overlap line appears under every channel holding it: line 1 and 2 are channel 0's overlap and
    # channel 1's own lines 0, 1
    assert img[(0, 1)] == img[(1, 0)]
    assert img[(0, 2)] == img[(1, 1)]
    # byte order: cell 16*line + j at bytes 4j..4j+3, little endian
    raw = img[(0, 0)]
    for j in range(16):
        assert raw[4 * j:4 * j + 4] == int(1000 + j).to_bytes(4, "little")


def test_sparse_image_rejects_line_outside_extended_range():
    db = fake_db(np.arange(32, dtype="<u4"))
    lay = Layout(32, 2)
    with pytest.raises(ValueError):
        sparse_image(db, lay, [-1])


def test_small_index_layout_fits_and_probes_stay():
    from kmer.k2db import K2Db
    db = K2Db(str(SMALL))
    mr = max_run(db)
    lay = Layout(db.capacity, ov_lines_for(mr))
    assert lay.fits()
    assert mr >= 1
    # the first, a middle and the last lines of E, and an overlap line, match the stored cells
    n = lay.n_lines
    lines = [0, n // 2, n - 1, n, n + 1, lay.slice(1)[0], lay.slice(1)[0] + lay.slice(0)[1] - 1]
    img = sparse_image(db, lay, [l for l in lines if l < n + lay.ov_lines])
    for (ch, local), raw in img.items():
        line = lay.slice(ch)[0] + local
        want = np.array([db.cells[(16 * line + j) % db.capacity] for j in range(16)], dtype="<u4").tobytes()
        assert raw == want


@pytest.mark.main_index
def test_main_index_fits():
    from kmer.k2db import K2Db
    db = K2Db(str(MAIN))
    mr = max_run(db)
    lay = Layout(db.capacity, ov_lines_for(mr))
    assert lay.fits()


@pytest.mark.parametrize("m", list(range(1, 70)) + [254, 255, 256, 257])
def test_ov_exact_need_at_slice_boundary(m):
    """A run of exactly m occupied cells starting at the last own cell of slice 0: OV = ceil(m/16) is the exact
    need (probe_fits true), one line fewer fails, and Decision 4's formula carries 1-2 lines of margin."""
    cap = 4096  # 256 lines, slices of 64 lines; slice 0's last own cell is 1023
    start = 64 * 16 - 1
    cells = np.zeros(cap, dtype="<u4")
    cells[start:start + m] = 1  # cell start - 1 and the cell after the run are empty
    assert max_run(fake_db(cells)) == m
    reads = m + 1  # the run, then the empty cell that ends the probe
    need = -(-m // 16)
    assert Layout(cap, need).probe_fits(start, reads)
    assert not Layout(cap, need - 1).probe_fits(start, reads)
    margin = ov_lines_for(m) - need
    assert margin in (1, 2)
    assert Layout(cap, ov_lines_for(m)).probe_fits(start, reads)
