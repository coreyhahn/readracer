# SPDX-License-Identifier: Apache-2.0
"""Reader for the three files of a Kraken 2 database: opts.k2d, hash.k2d, taxo.k2d.

Written from a reading of Kraken 2 (MIT) at tag 2.17.2, commit 8c190b1b668825935dbf6dee5f969227dc8269bb;
every rule cites file:line at that tag. The contract is docs/arch.md section 2.

K2Db refuses (ValueError naming the field) any database the model and the RTL contract do not cover:
a protein index, other k / l / spaced seed / toggle mask, the pre-2.0.8 reverse complement, a newer
db_version or db_type, a cell other than 32 bits, inconsistent sizes, a malformed taxonomy.

Run as a script (``kmpy ref/kmer/k2db.py <db dir>``) it prints the field dump kept in
evidence/gate0/formats/.
"""
from __future__ import annotations

import os
import struct
import sys
from dataclasses import dataclass, fields

import numpy as np

# What the model supports: Kraken 2's nucleotide defaults (scripts/kraken2-build:30-32 k 35, l 31, 7 spaces;
# mmscanner.h:15 DEFAULT_TOGGLE_MASK; mmscanner.h:19 CURRENT_REVCOM_VERSION 1; build_db.cc:101-103 writes
# revcom_version = CURRENT_REVCOM_VERSION, db_version = 0, db_type = 0). The spaced seed of 7 spaces at l 31 is
# the bit string "1" * 17 + "01" * 7 (scripts/kraken2-build:343-348) expanded to 2 bits per base
# (build_db.cc:276-278, utilities.cc:15-28): 0x3ffffffff3333333.
SUPPORTED_K = 35
SUPPORTED_L = 31
SUPPORTED_SPACED_SEED_MASK = 0x3FFFFFFFF3333333
SUPPORTED_TOGGLE_MASK = 0xE37E28C4271B5A2D
SUPPORTED_REVCOM_VERSION = 1
SUPPORTED_DB_VERSION = 0
SUPPORTED_DB_TYPE = 0

# struct IndexOptions (kraken2_data.h:15-25) as g++ lays it out on x86-64: size_t k @0, size_t l @8,
# uint64 spaced_seed_mask @16, uint64 toggle_mask @24, bool dna_db @32 (+7 padding bytes, left uninitialised by
# build_db.cc:94-105: not checked), uint64 minimum_acceptable_hash_value @40, int revcom_version @48,
# int db_version @52, int db_type @56, 4 bytes tail padding; sizeof = 64. build_db.cc:104-105 writes
# sizeof(index_opts) bytes; classify.cc:277-283 reads st_size bytes into a zeroed struct.
OPTS_SIZE = 64
_OPTS_FMT = "<QQQQB7xQiii4x"
assert struct.calcsize(_OPTS_FMT) == OPTS_SIZE

# hash.k2d: size_t capacity, size, key_bits, value_bits, then capacity cells (compact_hash.h:343-352 WriteTable,
# 278-297 LoadTable).
HASH_HEADER_SIZE = 32
CELL_BYTES = 4

# taxo.k2d: "K2TAXDAT", size_t node_count, name_data_len, rank_data_len, node_count TaxonomyNode (seven uint64:
# parent_id, first_child, child_count, name_offset, rank_offset, external_id, godparent_id), name data, rank data
# (taxonomy.cc:274-287 WriteToDisk, 217-237 Init; taxonomy.h:18-26, 90).
TAXO_MAGIC = b"K2TAXDAT"
TAXO_HEADER_SIZE = 8 + 3 * 8
TAXO_NODE_FIELDS = ("parent_id", "first_child", "child_count", "name_offset", "rank_offset",
                    "external_id", "godparent_id")
TAXO_NODE_SIZE = 8 * len(TAXO_NODE_FIELDS)


def _bad(file: str, field: str, value, why: str) -> ValueError:
    return ValueError(f"{file}: field {field} = {value!r}: {why}")


@dataclass(frozen=True)
class IndexOptions:
    """Every field of opts.k2d, named as in struct IndexOptions (kraken2_data.h:15-25)."""

    k: int
    l: int  # noqa: E741 (the source's name)
    spaced_seed_mask: int
    toggle_mask: int
    dna_db: bool
    minimum_acceptable_hash_value: int
    revcom_version: int
    db_version: int
    db_type: int


def read_opts(path: str) -> IndexOptions:
    size = os.path.getsize(path)
    if size != OPTS_SIZE:
        raise _bad("opts.k2d", "opts.k2d size", size,
                   f"struct IndexOptions is {OPTS_SIZE} bytes (kraken2_data.h:15-25); another size is another layout")
    with open(path, "rb") as f:
        raw = f.read(OPTS_SIZE)
    k, l, ssm, tgm, dna, mah, rcv, dbv, dbt = struct.unpack(_OPTS_FMT, raw)
    if dna not in (0, 1):
        raise _bad("opts.k2d", "dna_db", dna, "a C++ bool is stored as 0 or 1")
    return IndexOptions(k=k, l=l, spaced_seed_mask=ssm, toggle_mask=tgm, dna_db=bool(dna),
                        minimum_acceptable_hash_value=mah, revcom_version=rcv, db_version=dbv, db_type=dbt)


def _check_opts(o: IndexOptions) -> None:
    # A protein index switches classify to translated search (classify.cc:284, 819-826): out of scope (Decision 3).
    if not o.dna_db:
        raise _bad("opts.k2d", "dna_db", o.dna_db, "protein (translated-search) index: not supported")
    for name, want in (("k", SUPPORTED_K), ("l", SUPPORTED_L),
                       ("spaced_seed_mask", SUPPORTED_SPACED_SEED_MASK),
                       ("toggle_mask", SUPPORTED_TOGGLE_MASK),
                       ("revcom_version", SUPPORTED_REVCOM_VERSION),
                       ("db_version", SUPPORTED_DB_VERSION),
                       ("db_type", SUPPORTED_DB_TYPE)):
        got = getattr(o, name)
        if got != want:
            shown = hex(got) if name.endswith("mask") else got
            raise _bad("opts.k2d", name, shown, f"the model supports {hex(want) if name.endswith('mask') else want}")


class Taxonomy:
    """taxo.k2d. Node 0 is the all-zero node; node 1 the root (taxonomy.cc:123-174)."""

    def __init__(self, path: str):
        total = os.path.getsize(path)
        if total < TAXO_HEADER_SIZE:
            raise _bad("taxo.k2d", "taxo.k2d size", total, "shorter than its header")
        with open(path, "rb") as f:
            head = f.read(TAXO_HEADER_SIZE)
        magic = head[:8]
        # taxonomy.cc:220-224 compares the 8 magic bytes
        if magic != TAXO_MAGIC:
            raise _bad("taxo.k2d", "magic", magic, f"expected {TAXO_MAGIC!r}")
        node_count, name_len, rank_len = struct.unpack_from("<QQQ", head, 8)
        want = TAXO_HEADER_SIZE + TAXO_NODE_SIZE * node_count + name_len + rank_len
        if total != want:
            raise _bad("taxo.k2d", "node_count", node_count,
                       f"header implies {want} bytes, file has {total} (taxonomy.cc:225-235)")
        if node_count < 2:
            raise _bad("taxo.k2d", "node_count", node_count, "needs node 0 and the root, node 1")
        nodes = np.memmap(path, dtype="<u8", mode="r", offset=TAXO_HEADER_SIZE, shape=(node_count, 7))
        self.node_count = int(node_count)
        self.name_data_len = int(name_len)
        self.rank_data_len = int(rank_len)
        self.parent = np.array(nodes[:, 0], dtype=np.uint64)
        self.external_id = np.array(nodes[:, 5], dtype=np.uint64)
        del nodes
        # parent_id "Must be lower-numbered node" (taxonomy.h:19), true by the BFS numbering of
        # taxonomy.cc:147-170; IsAAncestorOfB / LowestCommonAncestor depend on it (taxonomy.cc:249, 260) and
        # would not terminate without it. The source does not check it on load; the model does.
        ids = np.arange(node_count, dtype=np.uint64)
        bad = np.nonzero(self.parent[1:] >= ids[1:])[0]
        if len(bad):
            i = int(bad[0]) + 1
            raise _bad("taxo.k2d", "parent_id", int(self.parent[i]), f"node {i}: a parent must be lower-numbered")
        # node 0 is the all-zero node (taxonomy.cc:125-129); internal ID 0 means "no taxon"
        for col, name in ((self.parent, "parent_id"), (self.external_id, "external_id")):
            if int(col[0]) != 0:
                raise _bad("taxo.k2d", name, int(col[0]), "node 0 must be the zero node")
        self._parent = [int(x) for x in self.parent]

    def is_a_ancestor_of_b(self, a: int, b: int) -> bool:
        """Taxonomy::IsAAncestorOfB (taxonomy.cc:251-258)."""
        if not a or not b:
            return False
        parent = self._parent
        while b > a:
            b = parent[b]
        return b == a

    def lca(self, a: int, b: int) -> int:
        """Taxonomy::LowestCommonAncestor (taxonomy.cc:262-272); LCA(x, 0) = LCA(0, x) = x."""
        if not a or not b:
            return a if a else b
        parent = self._parent
        while a != b:
            if a > b:
                a = parent[a]
            else:
                b = parent[b]
        return a


class K2Db:
    """A Kraken 2 database directory holding opts.k2d, hash.k2d and taxo.k2d (scripts/kraken2:90-92)."""

    def __init__(self, path: str):
        self.path = path
        self.opts = read_opts(os.path.join(path, "opts.k2d"))
        _check_opts(self.opts)
        o = self.opts
        self.k = o.k
        self.l = o.l  # noqa: E741
        self.spaced_seed_mask = o.spaced_seed_mask
        self.toggle_mask = o.toggle_mask
        self.minimum_acceptable_hash = o.minimum_acceptable_hash_value
        self.dna_db = o.dna_db

        hpath = os.path.join(path, "hash.k2d")
        hsize = os.path.getsize(hpath)
        if hsize < HASH_HEADER_SIZE:
            raise _bad("hash.k2d", "hash.k2d size", hsize, "shorter than its header")
        with open(hpath, "rb") as f:
            capacity, size, key_bits, value_bits = struct.unpack("<QQQQ", f.read(HASH_HEADER_SIZE))
        # the cell type is chosen from key_bits + value_bits: 32 -> CompactHashCell, 40 -> CompactHashCell40
        # (kv_store.h:35-57, classify.cc:291-300); the model and the RTL take the 32-bit cell only
        if key_bits + value_bits != 32:
            raise _bad("hash.k2d", "key_bits + value_bits", key_bits + value_bits,
                       "only the 32-bit cell (CompactHashCell, compact_hash.h:22-48) is supported")
        if key_bits == 0 or value_bits == 0:  # compact_hash.h:171-174
            raise _bad("hash.k2d", "key_bits" if key_bits == 0 else "value_bits", 0, "must be nonzero")
        if capacity == 0:
            raise _bad("hash.k2d", "capacity", 0, "must be positive")
        if HASH_HEADER_SIZE + CELL_BYTES * capacity != hsize:  # compact_hash.h:293-297
            raise _bad("hash.k2d", "capacity", capacity,
                       f"needs {HASH_HEADER_SIZE + CELL_BYTES * capacity} bytes, file has {hsize}")
        if size > capacity:
            raise _bad("hash.k2d", "size", size, f"exceeds capacity {capacity}")
        self.capacity = int(capacity)
        self.size = int(size)
        self.key_bits = int(key_bits)
        self.value_bits = int(value_bits)
        self.cells = np.memmap(hpath, dtype="<u4", mode="r", offset=HASH_HEADER_SIZE, shape=(self.capacity,))

        self.taxonomy = Taxonomy(os.path.join(path, "taxo.k2d"))
        # build_db.cc:66-75: value_bits is at least the smallest b with 2^b >= node_count, so every internal
        # taxon ID (< node_count) fits a cell's value field
        if (1 << self.value_bits) < self.taxonomy.node_count:
            raise _bad("hash.k2d", "value_bits", self.value_bits,
                       f"too narrow for {self.taxonomy.node_count} taxonomy nodes")


def fields_text(db: K2Db) -> str:
    """The field dump kept in evidence/gate0/formats/<index>_fields.txt (no timestamps: tests compare it)."""
    o = db.opts
    t = db.taxonomy
    p = db.path
    lines = ["# fields of a Kraken 2 index, read by ref/kmer/k2db.py (layout: docs/arch.md section 2)"]
    lines.append(f"opts.k2d  bytes {os.path.getsize(os.path.join(p, 'opts.k2d'))}")
    for fld in fields(o):
        v = getattr(o, fld.name)
        if isinstance(v, bool):
            lines.append(f"  {fld.name} = {int(v)}")
        elif fld.name.endswith(("mask", "hash_value")):
            lines.append(f"  {fld.name} = 0x{v:016x}")
        else:
            lines.append(f"  {fld.name} = {v}")
    mah = o.minimum_acceptable_hash_value
    lines.append(f"  minimum_acceptable_hash_value / 2^64 = {mah / 2.0 ** 64:.9f}")
    lines.append(f"hash.k2d  bytes {os.path.getsize(os.path.join(p, 'hash.k2d'))}")
    lines.append(f"  capacity = {db.capacity}")
    lines.append(f"  size = {db.size}")
    lines.append(f"  key_bits = {db.key_bits}")
    lines.append(f"  value_bits = {db.value_bits}")
    lines.append(f"  header bytes + 4 * capacity = {HASH_HEADER_SIZE + CELL_BYTES * db.capacity}")
    lines.append(f"  load factor size / capacity = {db.size / db.capacity:.6f}")
    lines.append(f"taxo.k2d  bytes {os.path.getsize(os.path.join(p, 'taxo.k2d'))}")
    lines.append(f"  magic = {TAXO_MAGIC.decode()}")
    lines.append(f"  node_count = {t.node_count}")
    lines.append(f"  name_data_len = {t.name_data_len}")
    lines.append(f"  rank_data_len = {t.rank_data_len}")
    lines.append(f"  smallest b with 2^b >= node_count = {(t.node_count - 1).bit_length()}")
    lines.append(f"  max external_id = {int(t.external_id.max())}")
    return "\n".join(lines) + "\n"


if __name__ == "__main__":
    sys.stdout.write(fields_text(K2Db(sys.argv[1])))
