# SPDX-License-Identifier: Apache-2.0
"""The hash and the compact hash table lookup (arch.md sections 4 and 5).

Citations are file:line at Kraken 2 tag 2.17.2 (commit 8c190b1b).
"""
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from kmer.cht import lookup, murmur_hash3
from kmer.k2db import K2Db
from kmer.scanner import minimizers

CORE = Path(__file__).resolve().parents[2]
SMALL = CORE / "data" / "index_small" / "db"
MAIN = CORE / "data" / "index_main" / "db"
ZYMO_1 = CORE / "data" / "reads" / "zymo_mock" / "zymo_mock_1000000_1.fastq"


def test_murmur_known_answers():
    # MurmurHash3's 64-bit finalizer (kv_store.h:59-67), worked step by step:
    #   k ^= k >> 33;  k *= 0xff51afd7ed558ccd;  k ^= k >> 33;
    #   k *= 0xc4ceb9fe1a85ec53;  k ^= k >> 33   (all mod 2^64)
    # 0: every step stays 0.
    assert murmur_hash3(0) == 0
    # 1: 1 -> *c1 = ff51afd7ed558ccd -> ^>>33 = ff51afd792fd5b26
    #      -> *c2 = b456bcfc6ee99552 -> ^>>33 = b456bcfc34c2cb2c
    assert murmur_hash3(1) == 0xB456BCFC34C2CB2C
    # 2^63: ^>>33 = 8000000040000000 -> *c1 = 7b55633340000000
    #      -> ^>>33 = 7b5563337daab199 -> *c2 = 8f780810e88da09b -> ^>>33 = 8f780810af31a493
    assert murmur_hash3(1 << 63) == 0x8F780810AF31A493
    # 2^64-1: ^>>33 = ffffffff80000000 -> *c1 = 0955399980000000
    #      -> ^>>33 = 0955399984aa9ccc -> *c2 = 64b5720b79d8e624 -> ^>>33 = 64b5720b4b825f21
    assert murmur_hash3((1 << 64) - 1) == 0x64B5720B4B825F21
    # a bijection on 64 bits: distinct inputs, distinct outputs
    xs = list(range(1000)) + [(1 << 64) - 1 - i for i in range(1000)]
    assert len({murmur_hash3(x) for x in xs}) == len(xs)
    assert all(0 <= murmur_hash3(x) < 1 << 64 for x in xs)


def _cell(key, value, value_bits):
    return (key << value_bits) | value


def _hash_for(key, home, key_bits, capacity):
    """A 64-bit hash whose top key_bits are key and whose hash % capacity is home."""
    base = key << (64 - key_bits)
    r = (home - base) % capacity
    assert r < 1 << (64 - key_bits)
    h = base + r
    assert h >> (64 - key_bits) == key and h % capacity == home
    return h


def test_probe_wraps_at_capacity():
    # Get(): start at hash % capacity, stop at an empty cell (value 0), return the value
    # of the first cell whose stored key equals the hash's top key_bits, step 1 with
    # LINEAR_PROBING, wrap with idx %= capacity, give up on returning to the start
    # (compact_hash.h:354-374, 493-500; Makefile:4).
    cap, kb, vb = 64, 20, 12
    cells = np.zeros(cap, dtype=np.uint32)
    for i, (key, val) in {60: (5, 100), 61: (6, 101), 62: (7, 102), 63: (8, 103),
                          0: (9, 104), 1: (10, 105), 2: (7, 106)}.items():
        cells[i] = _cell(key, val, vb)
    db = SimpleNamespace(cells=cells, capacity=cap, key_bits=kb, value_bits=vb)
    # found at home
    assert lookup(db, _hash_for(7, 62, kb, cap)) == (102, 62, 1)
    # found after wrapping: 62, 63, 0, 1
    assert lookup(db, _hash_for(10, 62, kb, cap)) == (105, 62, 4)
    # key 7 again from 63: the first match is cell 2, past the wrap (63, 0, 1, 2)
    assert lookup(db, _hash_for(7, 63, kb, cap)) == (106, 63, 4)
    # absent key: 62, 63, 0, 1, 2 occupied, cell 3 empty ends the probe (6 cells read)
    assert lookup(db, _hash_for(11, 62, kb, cap)) == (0, 62, 6)
    # home on an empty cell
    assert lookup(db, _hash_for(5, 30, kb, cap)) == (0, 30, 1)
    # a full table and an absent key: every cell is read once, then "not found"
    full = SimpleNamespace(cells=np.array([_cell(1, 1 + i, vb) for i in range(cap)],
                                          dtype=np.uint32),
                           capacity=cap, key_bits=kb, value_bits=vb)
    assert lookup(full, _hash_for(2, 17, kb, cap)) == (0, 17, cap)
    assert lookup(full, _hash_for(1, 17, kb, cap)) == (18, 17, 1)


def _run_bounds(cells, i, cap, vmask):
    """First and last index (cyclic) of the run of occupied cells holding i.

    Occupied = nonzero value field, the source's emptiness test (compact_hash.h:362-363)."""
    s = i
    while int(cells[(s - 1) % cap]) & vmask:
        s = (s - 1) % cap
        assert s != i
    e = i
    while int(cells[(e + 1) % cap]) & vmask:
        e = (e + 1) % cap
    return s, e


def test_lookup_agrees_with_stored_cells():
    db = K2Db(str(SMALL))
    cap, kb, vb = db.capacity, db.key_bits, db.value_bits
    vmask = (1 << vb) - 1
    rng = np.random.default_rng(2017)
    found = absent = 0
    longest = 0
    while found < 10_000:
        i = int(rng.integers(0, cap))
        c = int(db.cells[i])
        if c & vmask == 0:
            continue
        key, val = c >> vb, c & vmask
        s, e = _run_bounds(db.cells, i, cap, vmask)
        span = (i - s) % cap  # cells between the run start and i
        # the earliest home from which cell i is the first with this key
        lo = 0
        for d in range(span, 0, -1):
            if int(db.cells[(i - d) % cap]) >> vb == key:
                lo = span - d + 1
        back = int(rng.integers(lo, span + 1))
        home = (i - span + back) % cap
        probed = (i - home) % cap + 1
        assert lookup(db, _hash_for(key, home, kb, cap)) == (val, home, probed)
        found += 1
        longest = max(longest, probed)
        # negative case: a key no cell of [home, run end] holds -> 0 after the empty cell
        run = [(int(db.cells[(home + d) % cap]) >> vb) for d in range((e - home) % cap + 1)]
        missing = next(x for x in range(1 << kb) if x not in run)
        assert lookup(db, _hash_for(missing, home, kb, cap)) == (0, home, len(run) + 1)
        absent += 1
    assert found == absent == 10_000
    assert longest > 1  # the sample did exercise probes past the home cell


def _fastq_seqs(path, n):
    with open(path, "rb") as f:
        for i, line in enumerate(f):
            if i // 4 >= n:
                return
            if i % 4 == 1:
                yield line.rstrip(b"\r\n")


def _double_hash_walk(db, hc):
    """Get() of a build WITHOUT LINEAR_PROBING: step (hc >> 8) | 1 (compact_hash.h:497-498).

    Only here to tell the two builds apart; the model does not use it."""
    cap, vb = db.capacity, db.value_bits
    key, vmask = hc >> (64 - db.key_bits), (1 << vb) - 1
    idx = first = hc % cap
    step = probed = 0
    while True:
        c = int(db.cells[idx])
        probed += 1
        if not c & vmask:
            return 0, probed
        if c >> vb == key:
            return c & vmask, probed
        if step == 0:
            step = (hc >> 8) | 1
        idx = (idx + step) % cap
        if idx == first:
            return 0, probed


@pytest.mark.main_index
def test_published_index_is_linear_probed():
    # The release Makefile defines LINEAR_PROBING (Makefile:4; compact_hash.h:493-500);
    # build_db inserts with the same probe as classify looks up (CompareAndSet,
    # compact_hash.h:416-462; build_db.h:186-194). Which one built the published index?
    # Real minimizers of real reads, looked up in the main index both ways: a key found
    # past its home cell by a walk is evidence for that walk, because a match by chance
    # needs a 2^-key_bits coincidence per cell read.
    db = K2Db(str(MAIN))
    lin_hits = lin_past = lin_cells_past = dbl_past = 0
    for seq in _fastq_seqs(ZYMO_1, 1500):
        last = None
        for m, _ in minimizers(seq, db.opts):
            if m is None or m == last:
                continue
            last = m
            h = murmur_hash3(m)
            if h < db.minimum_acceptable_hash:  # not looked up (classify.cc:837-840)
                continue
            taxon, _, probed = lookup(db, h)
            lin_cells_past += probed - 1
            if taxon:
                lin_hits += 1
                lin_past += probed > 1
            dtaxon, dprobed = _double_hash_walk(db, h)
            if dtaxon and dprobed > 1:
                dbl_past += 1
            if taxon and probed == 1:  # both walks read the home cell first
                assert dtaxon == taxon
    assert lin_hits > 1000
    chance = lin_cells_past / 2 ** db.key_bits  # expected chance matches past home
    assert lin_past > 20 and lin_past > 100 * chance
    # nothing found past home by the double-hash walk (a chance match is << 1 expected)
    assert dbl_past <= 2
