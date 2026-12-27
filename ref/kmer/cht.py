# SPDX-License-Identifier: Apache-2.0
"""Kraken 2's minimizer hash and compact-hash-table lookup (docs/arch.md sections 4 and 5).

Transcribed from a reading of Kraken 2 (MIT) at tag 2.17.2, commit 8c190b1b668825935dbf6dee5f969227dc8269bb:
src/kv_store.h (MurmurHash3) and src/compact_hash.h (CompactHashCell, CompactHashTable::Get, second_hash). The
release build defines LINEAR_PROBING (src/Makefile:4), so the probe step is 1 (compact_hash.h:493-500); the
double-hashing branch of a build without that define is not modelled.
"""
from __future__ import annotations

_M64 = (1 << 64) - 1


def murmur_hash3(minimizer: int) -> int:
    """MurmurHash3's 64-bit finalizer fmix64 (kv_store.h:59-67)."""
    k = minimizer & _M64
    k ^= k >> 33
    k = (k * 0xFF51AFD7ED558CCD) & _M64
    k ^= k >> 33
    k = (k * 0xC4CEB9FE1A85EC53) & _M64
    k ^= k >> 33
    return k


def lookup(db, minimizer_hash: int) -> tuple[int, int, int]:
    """CompactHashTable<CompactHashCell>::Get (compact_hash.h:354-374), given hc = MurmurHash3(key).

    Returns (taxon, first_index, cells_probed): taxon is the cell's value, 0 for "not found" (an empty cell,
    or every cell read once); first_index = hc % capacity; cells_probed counts every cell read, the
    terminating empty cell included.

    db needs .cells (uint32 per cell), .capacity, .key_bits, .value_bits (a K2Db).
    """
    capacity = db.capacity
    value_bits = db.value_bits
    cells = db.cells
    hc = minimizer_hash & _M64
    compacted_key = hc >> (64 - db.key_bits)  # compact_hash.h:357
    value_mask = (1 << value_bits) - 1  # CompactHashCell::value, compact_hash.h:27-29
    idx = hc % capacity  # compact_hash.h:358
    first_idx = idx
    step = 0
    probed = 0
    while True:
        cell = int(cells[idx])
        probed += 1
        if not (cell & value_mask):  # compact_hash.h:362-363: value 0 = empty cell
            break
        if (cell >> value_bits) == compacted_key:  # CompactHashCell::hashed_key, compact_hash.h:23-25, 364-365
            return cell & value_mask, first_idx, probed
        if step == 0:  # compact_hash.h:366-367, second_hash() = 1 with LINEAR_PROBING
            step = 1
        idx += step  # compact_hash.h:368-369
        idx %= capacity
        if idx == first_idx:  # compact_hash.h:370-371
            break
    return 0, first_idx, probed
