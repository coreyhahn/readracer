# SPDX-License-Identifier: Apache-2.0
"""Evidence (derived): which probe built the published index; occupied-cell count of the small index.

Usage: kmpy evidence/gate0/formats/probe_check.py <ref dir> <main db> <reads fastq> <n reads> <small db>
Looks up the distinct consecutive minimizers of the first n reads (those classify would look up,
classify.cc:830-845) with the modelled linear Get() (compact_hash.h:354-374) and with the double-hash
step of a build without LINEAR_PROBING (compact_hash.h:497-498), and counts hits by cells read.
"""
import collections
import sys

import numpy as np

sys.path.insert(0, sys.argv[1])
from kmer.cht import lookup, murmur_hash3  # noqa: E402
from kmer.k2db import K2Db  # noqa: E402
from kmer.scanner import minimizers  # noqa: E402


def double_walk(db, hc):
    cap, vb = db.capacity, db.value_bits
    key, vm = hc >> (64 - db.key_bits), (1 << vb) - 1
    idx = first = hc % cap
    step = probed = 0
    while True:
        c = int(db.cells[idx])
        probed += 1
        if not c & vm:
            return 0, probed
        if c >> vb == key:
            return c & vm, probed
        if step == 0:
            step = (hc >> 8) | 1
        idx = (idx + step) % cap
        if idx == first:
            return 0, probed


db = K2Db(sys.argv[2])
n = int(sys.argv[4])
lin, lin_miss, dbl = collections.Counter(), collections.Counter(), collections.Counter()
looked = skipped = cells_past = 0
with open(sys.argv[3], "rb") as f:
    for i, line in enumerate(f):
        if i // 4 >= n:
            break
        if i % 4 != 1:
            continue
        last = None
        for m, _ in minimizers(line.rstrip(b"\r\n"), db.opts):
            if m is None or m == last:
                continue
            last = m
            h = murmur_hash3(m)
            if h < db.minimum_acceptable_hash:
                skipped += 1
                continue
            looked += 1
            t, _, p = lookup(db, h)
            cells_past += p - 1
            (lin if t else lin_miss)[min(p, 10)] += 1
            t2, p2 = double_walk(db, h)
            if t2:
                dbl[min(p2, 10)] += 1
print(f"reads {n} from {sys.argv[3].rsplit('/', 1)[-1]}; index {sys.argv[2]}")
print(f"distinct consecutive minimizers below minimum_acceptable_hash_value (not looked up): {skipped}")
print(f"looked up: {looked}")
print(f"linear walk, hits by cells read (10 = 10 or more): {sorted(lin.items())}  total {sum(lin.values())}")
print(f"linear walk, misses by cells read: {sorted(lin_miss.items())}  total {sum(lin_miss.values())}")
print(f"linear walk, cells read past home over all lookups: {cells_past}; "
      f"expected chance matches there: {cells_past / 2 ** db.key_bits:.4f}")
print(f"double-hash walk, hits by cells read: {sorted(dbl.items())}  total {sum(dbl.values())}")
small = K2Db(sys.argv[5])
occ = 0
vm = (1 << small.value_bits) - 1
for s in range(0, small.capacity, 1 << 24):
    occ += int(np.count_nonzero(small.cells[s:s + (1 << 24)] & vm))
print(f"small index: occupied cells (value != 0) = {occ}; header size = {small.size}; equal = {occ == small.size}")
