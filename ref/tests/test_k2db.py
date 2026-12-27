# SPDX-License-Identifier: Apache-2.0
"""K2Db: the three index files of a Kraken 2 database (arch.md section 2).

Citations are file:line at Kraken 2 tag 2.17.2 (commit 8c190b1b).
"""
import os
import struct
from pathlib import Path

import numpy as np
import pytest

from kmer import k2db
from kmer.k2db import K2Db

CORE = Path(__file__).resolve().parents[2]
INDEXES = {
    "index_main": CORE / "data" / "index_main" / "db",
    "index_small": CORE / "data" / "index_small" / "db",
}
EVIDENCE = CORE / "evidence" / "gate0" / "formats"
# opening data/index_main maps its 16 GB hash.k2d: those cases carry the main_index marker (ruling K-9) and run
# under agentctl --mem 40G with -m main_index; the standard command deselects them (pyproject.toml addopts)
BOTH = [pytest.param("index_main", marks=pytest.mark.main_index), "index_small"]


@pytest.mark.parametrize("name", BOTH)
def test_opens_both_indexes(name):
    path = INDEXES[name]
    db = K2Db(str(path))
    # hash.k2d = four size_t then capacity cells (compact_hash.h:343-352, 278-297)
    assert db.capacity * 4 + 32 == os.path.getsize(path / "hash.k2d")
    assert 0 < db.size <= db.capacity
    assert db.key_bits + db.value_bits == 32
    assert db.k == db.opts.k == 35 and db.l == db.opts.l == 31
    assert db.dna_db is True
    assert db.toggle_mask == 0xE37E28C4271B5A2D
    assert db.spaced_seed_mask == 0x3FFFFFFFF3333333
    assert db.minimum_acceptable_hash == db.opts.minimum_acceptable_hash_value
    assert isinstance(db.cells, np.memmap)
    assert db.cells.dtype == np.uint32 and db.cells.shape == (db.capacity,)
    assert not db.cells.flags.writeable
    # the first cell of the table is the 33rd byte of the file
    with open(path / "hash.k2d", "rb") as f:
        f.seek(32)
        assert int(db.cells[0]) == struct.unpack("<I", f.read(4))[0]
        f.seek(32 + 4 * (db.capacity - 1))
        assert int(db.cells[-1]) == struct.unpack("<I", f.read(4))[0]
    # value_bits is the smallest b with 2**b >= node_count (build_db.cc:66-68)
    n = db.taxonomy.node_count
    assert 2 ** db.value_bits >= n > 2 ** (db.value_bits - 1)
    # the committed field dump is what the reader prints for this index now
    committed = (EVIDENCE / f"{name}_fields.txt").read_text()
    assert committed == k2db.fields_text(db)


def _tampered_opts(raw: bytes, offset: int, fmt: str, value) -> bytes:
    b = bytearray(raw)
    struct.pack_into(fmt, b, offset, value)
    return bytes(b)


def _make_db(tmp_path, opts=None, hash_header=None, taxo=None):
    """A copy of the small index in tmp_path; hash.k2d is a symlink unless replaced."""
    src = INDEXES["index_small"]
    d = tmp_path / "db"
    d.mkdir()
    (d / "opts.k2d").write_bytes(opts if opts is not None else (src / "opts.k2d").read_bytes())
    (d / "taxo.k2d").write_bytes(taxo if taxo is not None else (src / "taxo.k2d").read_bytes())
    if hash_header is None:
        (d / "hash.k2d").symlink_to(src / "hash.k2d")
    else:
        header, ncells = hash_header
        (d / "hash.k2d").write_bytes(header + b"\0" * (4 * ncells))
    return str(d)


# offsets in opts.k2d: struct IndexOptions on x86-64 (kraken2_data.h:15-25)
OPTS_CASES = [
    ("protein", 32, "<B", 0, "dna_db"),
    ("dna_db_not_bool", 32, "<B", 2, "dna_db"),
    ("k", 0, "<Q", 31, "k"),
    ("l", 8, "<Q", 27, "l"),
    ("spaced_seed", 16, "<Q", 0, "spaced_seed_mask"),
    ("toggle", 24, "<Q", 0, "toggle_mask"),
    ("revcom_v0", 48, "<i", 0, "revcom_version"),
    ("db_version", 52, "<i", 1, "db_version"),
    ("db_type", 56, "<i", 1, "db_type"),
]


@pytest.mark.parametrize("case", OPTS_CASES, ids=[c[0] for c in OPTS_CASES])
def test_rejects_unsupported_index(tmp_path, case):
    _, offset, fmt, value, field = case
    raw = (INDEXES["index_small"] / "opts.k2d").read_bytes()
    path = _make_db(tmp_path, opts=_tampered_opts(raw, offset, fmt, value))
    with pytest.raises(ValueError, match=rf"\bfield {field}\b"):
        K2Db(path)


def test_rejects_unsupported_index_files(tmp_path):
    src = INDEXES["index_small"]
    opts = (src / "opts.k2d").read_bytes()
    # an opts.k2d of an older layout (shorter) or a longer one: classify reads st_size
    # bytes into the 64-byte struct (classify.cc:277-283)
    for i, raw in enumerate((opts[:48], opts + b"\0" * 8)):
        d = tmp_path / f"short{i}"
        d.mkdir()
        p = _make_db(d, opts=raw)
        with pytest.raises(ValueError, match=r"\bfield opts\.k2d size\b"):
            K2Db(p)
    # a 40-bit cell (key_bits + value_bits = 40, kv_store.h:48-52)
    d = tmp_path / "cell40"
    d.mkdir()
    p = _make_db(d, hash_header=(struct.pack("<QQQQ", 16, 0, 25, 15), 20))
    with pytest.raises(ValueError, match=r"\bfield key_bits \+ value_bits\b"):
        K2Db(p)
    # capacity that does not match the file size (compact_hash.h:293-297)
    d = tmp_path / "capacity"
    d.mkdir()
    p = _make_db(d, hash_header=(struct.pack("<QQQQ", 17, 0, 17, 15), 16))
    with pytest.raises(ValueError, match=r"\bfield capacity\b"):
        K2Db(p)
    # value_bits too narrow for the taxonomy (build_db.cc:66-68)
    d = tmp_path / "narrow"
    d.mkdir()
    p = _make_db(d, hash_header=(struct.pack("<QQQQ", 16, 0, 18, 14), 16))
    with pytest.raises(ValueError, match=r"\bfield value_bits\b"):
        K2Db(p)
    # taxo.k2d magic (taxonomy.cc:220-224)
    taxo = bytearray((src / "taxo.k2d").read_bytes())
    taxo[0:8] = b"K2TAXDAX"
    d = tmp_path / "magic"
    d.mkdir()
    with pytest.raises(ValueError, match=r"\bfield magic\b"):
        K2Db(_make_db(d, taxo=bytes(taxo)))
    # a parent that is not lower-numbered (taxonomy.h:19; the loops of
    # taxonomy.cc:251-272 would not terminate)
    taxo = bytearray((src / "taxo.k2d").read_bytes())
    struct.pack_into("<Q", taxo, 32 + 56 * 5, 7)  # parent_id of node 5 := 7
    d = tmp_path / "parent"
    d.mkdir()
    with pytest.raises(ValueError, match=r"\bfield parent_id\b"):
        K2Db(_make_db(d, taxo=bytes(taxo)))


# hash.k2d headers of a 16-cell table: (capacity, size, key_bits, value_bits)
HASH_CASES = [
    ("key_bits_zero", (16, 0, 0, 32), r"\bfield key_bits = 0\b"),      # compact_hash.h:171-172
    ("value_bits_zero", (16, 0, 32, 0), r"\bfield value_bits = 0\b"),  # compact_hash.h:173-174
    ("size_over_capacity", (16, 17, 17, 15), r"\bfield size = 17\b"),  # size counts occupied cells
]


@pytest.mark.parametrize("case", HASH_CASES, ids=[c[0] for c in HASH_CASES])
def test_rejects_bad_hash_header(tmp_path, case):
    _, header, pattern = case
    with pytest.raises(ValueError, match=pattern):
        K2Db(_make_db(tmp_path, hash_header=(struct.pack("<QQQQ", *header), 16)))


def _tiny_taxo(node_count, nodes=None, extra=b""):
    """A taxo.k2d with node_count nodes (all zero unless given), no names, no ranks (taxonomy.cc:274-287)."""
    body = b"".join(struct.pack("<7Q", *n) for n in (nodes or [(0,) * 7] * node_count))
    return b"K2TAXDAT" + struct.pack("<QQQ", node_count, 0, 0) + body + extra


TAXO_CASES = [
    # size against its header (taxonomy.cc:225-235 reads exactly that much): one byte too many, one too few
    ("size_long", lambda src: src + b"\0", r"\bfield node_count\b.*header implies"),
    ("size_short", lambda src: src[:-1], r"\bfield node_count\b.*header implies"),
    # node 0 alone, no root (taxonomy.cc:125-129, 150)
    ("one_node", lambda src: _tiny_taxo(1), r"\bfield node_count = 1\b.*node 0 and the root"),
    # node 0 must be all zero (taxonomy.cc:125-129)
    ("node0_parent", lambda src: _tiny_taxo(2, [(3, 0, 0, 0, 0, 0, 0), (0, 0, 0, 0, 0, 1, 0)]),
     r"\bfield parent_id = 3\b.*node 0"),
    ("node0_external", lambda src: _tiny_taxo(2, [(0, 0, 0, 0, 0, 9, 0), (0, 0, 0, 0, 0, 1, 0)]),
     r"\bfield external_id = 9\b.*node 0"),
]


@pytest.mark.parametrize("case", TAXO_CASES, ids=[c[0] for c in TAXO_CASES])
def test_rejects_bad_taxonomy(tmp_path, case):
    _, make, pattern = case
    taxo = make((INDEXES["index_small"] / "taxo.k2d").read_bytes())
    with pytest.raises(ValueError, match=pattern):
        K2Db(_make_db(tmp_path, taxo=taxo))


def test_tiny_taxonomy_is_accepted(tmp_path):
    # the control for test_rejects_bad_taxonomy: a well-formed two-node taxonomy (node 0, root 1) opens, with a
    # 16-cell table whose value_bits (15) are ample; so each refusal above is caused by its one tampered field
    taxo = _tiny_taxo(2, [(0,) * 7, (0, 0, 0, 0, 0, 1, 0)])
    db = K2Db(_make_db(tmp_path, taxo=taxo, hash_header=(struct.pack("<QQQQ", 16, 0, 17, 15), 16)))
    assert db.taxonomy.node_count == 2 and db.taxonomy.lca(1, 1) == 1 and db.capacity == 16


@pytest.mark.parametrize("name", BOTH)
def test_taxonomy_root_and_parents(name):
    tax = K2Db(str(INDEXES[name])).taxonomy
    n = tax.node_count
    assert tax.parent.shape == (n,) and tax.external_id.shape == (n,)
    # node 0 is the all-zero node, "0 is illegal value" (taxonomy.cc:125-129)
    assert int(tax.parent[0]) == 0 and int(tax.external_id[0]) == 0
    # node 1 is the root, external ID 1, parent 0 (taxonomy.cc:67-68, 144-158)
    assert int(tax.external_id[1]) == 1 and int(tax.parent[1]) == 0
    # BFS numbering: every node's parent is lower-numbered (taxonomy.cc:147-170,
    # taxonomy.h:19); guaranteed by construction, relied on by taxonomy.cc:249-272
    i = np.arange(1, n, dtype=np.uint64)
    assert np.all(tax.parent[1:] < i)
    assert np.all(tax.parent[2:] >= 1)  # only the root hangs off node 0
    # external IDs are distinct: the BFS visits each NCBI node once, from its one parent's child set, and stores
    # the visited node's ID (taxonomy.cc:69-70, 149-170, 159)
    assert len(np.unique(tax.external_id[1:])) == n - 1
    # IsAAncestorOfB and LowestCommonAncestor, transcribed (taxonomy.cc:251-272)
    rng = np.random.default_rng(20261126)
    for b in rng.integers(1, n, size=200):
        b = int(b)
        p = int(tax.parent[b])
        assert tax.is_a_ancestor_of_b(1, b)
        assert tax.is_a_ancestor_of_b(b, b)
        assert not tax.is_a_ancestor_of_b(0, b) and not tax.is_a_ancestor_of_b(b, 0)
        assert tax.lca(b, 0) == b and tax.lca(0, b) == b
        assert tax.lca(b, b) == b and tax.lca(1, b) == 1
        if p:
            assert tax.is_a_ancestor_of_b(p, b) and not tax.is_a_ancestor_of_b(b, p)
            assert tax.lca(p, b) == p
    # LCA of two siblings is their parent: the root's children (node 1's first_child
    # block, taxonomy.cc:162-169) are 2 and 3 when the root has >= 2 children
    kids = np.nonzero(tax.parent == 1)[0]
    if len(kids) >= 2:
        assert tax.lca(int(kids[0]), int(kids[1])) == 1
        assert not tax.is_a_ancestor_of_b(int(kids[0]), int(kids[1]))
