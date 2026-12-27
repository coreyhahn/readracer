# SPDX-License-Identifier: Apache-2.0
"""Shared test helpers: a tiny hand-made Kraken 2 database written to disk, and the oracle marker.

Tests marked ``oracle`` run the installed Kraken 2 through sw/oracle.sh. They are SKIPPED, with the reason "oracle
absent: ...", only when ``sw/oracle.sh check`` exits 3 (ORACLE ABSENT). Any other nonzero exit (4: no classify binary;
6: oracle present but not the K-21 pin; 2: usage) makes every ``oracle`` test FAIL with oracle.sh's own message: an
oracle that is there but wrong is never reported as absent (never passed silently).
"""
import functools
import os
import struct
import subprocess
from pathlib import Path

import numpy as np
import pytest

from kmer import vecfmt
from kmer.cht import murmur_hash3

CORE = Path(__file__).resolve().parents[2]
ORACLE_SH = CORE / "sw" / "oracle.sh"


@functools.cache
def oracle_check() -> tuple[int, str]:
    return vecfmt.oracle_check(ORACLE_SH)


ORACLE_ABSENT_EXIT = 3  # sw/oracle.sh: "3 ORACLE ABSENT"


def oracle_verdict(code: int, msg: str) -> tuple[str, str]:
    """('ok'|'skip'|'fail', reason) for an ``oracle.sh check`` result: skip only on exit 3, fail on any other nonzero."""
    if code == 0:
        return "ok", ""
    if code == ORACLE_ABSENT_EXIT:
        return "skip", f"oracle absent: sw/oracle.sh check exit {code}: {msg}"
    return "fail", f"sw/oracle.sh check exit {code} (the oracle is present but not usable): {msg}"


@pytest.fixture
def oracle_usable():
    verdict, reason = oracle_verdict(*oracle_check())
    if verdict == "fail":
        pytest.fail(reason, pytrace=False)


def pytest_collection_modifyitems(config, items):
    marked = [it for it in items if it.get_closest_marker("oracle")]
    if not marked:
        return
    verdict, reason = oracle_verdict(*oracle_check())
    for it in marked:
        if verdict == "skip":
            it.add_marker(pytest.mark.skip(reason=reason))
        elif verdict == "fail":
            it.fixturenames.insert(0, "oracle_usable")  # runs the fixture, which fails the test with oracle.sh's message


def run_oracle(db_dir, reads, out_path, paired=False, threads=1):
    """The installed kraken2 through the wrapper, --minimum-hit-groups 2 (= Params()) given explicitly."""
    args = ["bash", str(ORACLE_SH), "run", "--", "--db", os.path.abspath(db_dir), "--threads", str(threads),
            "--minimum-hit-groups", "2", "--output", str(out_path)]
    if paired:
        args.append("--paired")
    p = subprocess.run(args + [os.path.abspath(r) for r in reads], capture_output=True)
    assert p.returncode == 0, p.stderr.decode(errors="replace")
    # classify opens --output only after it has read a first block (classify.cc:642-644, 1068-1074): an input
    # whose first kseq_read fails leaves no file, which is an empty output
    return Path(out_path).read_bytes() if Path(out_path).exists() else b""


# A hand-made taxonomy (internal ID: parent, external ID), BFS-numbered like taxonomy.cc:147-170:
#   1 root (ext 1) ── 2 (ext 10) ── 4 (ext 100) ── 6 (ext 1000)
#                  │             └─ 5 (ext 101)
#                  └─ 3 (ext 20)
TINY_TAXONOMY = {1: (0, 1), 2: (1, 10), 3: (1, 20), 4: (2, 100), 5: (2, 101), 6: (4, 1000)}

K, L = 35, 31
SPACED_SEED = 0x3FFFFFFFF3333333
TOGGLE = 0xE37E28C4271B5A2D


def write_db(path: Path, cells: dict[int, tuple[int, int]], capacity: int, key_bits: int = 20,
             value_bits: int = 12, taxonomy=TINY_TAXONOMY, min_hash: int = 0) -> Path:
    """Write opts.k2d, hash.k2d, taxo.k2d (layouts of arch.md 2) into path; cells maps index -> (key, value)."""
    path.mkdir(parents=True, exist_ok=True)
    # struct IndexOptions (kraken2_data.h:15-25): k, l, spaced seed, toggle, dna_db, pad, min hash, revcom 1,
    # db_version 0, db_type 0, pad
    (path / "opts.k2d").write_bytes(struct.pack("<QQQQB7xQiii4x", K, L, SPACED_SEED, TOGGLE, 1, min_hash,
                                                1, 0, 0))
    arr = np.zeros(capacity, dtype="<u4")
    for i, (key, val) in cells.items():
        arr[i] = (key << value_bits) | val
    occupied = int(np.count_nonzero(arr & ((1 << value_bits) - 1)))
    (path / "hash.k2d").write_bytes(struct.pack("<QQQQ", capacity, occupied, key_bits, value_bits)
                                    + arr.tobytes())
    n = max(taxonomy) + 1
    nodes = np.zeros((n, 7), dtype="<u8")
    for t, (parent, ext) in taxonomy.items():
        nodes[t, 0] = parent
        nodes[t, 5] = ext
    names = b"\0" * n
    ranks = b"\0"
    (path / "taxo.k2d").write_bytes(b"K2TAXDAT" + struct.pack("<QQQ", n, len(names), len(ranks))
                                    + nodes.tobytes() + names + ranks)
    return path


# The A / C table of test_classify and test_reads (worked in test_classify's docstring): the A-run minimizer is 0
# (hash 0, home cell 0, key 0); the C-run minimizer is M_C = 0x1555555551111111.
M_C = 0x1555555551111111
H_C = murmur_hash3(M_C)
CAP = 1009
KB, VB = 20, 12
KEY_C = H_C >> (64 - KB)
HOME_C = H_C % CAP


def ac_cells():
    # A's minimizer at its home cell 0 -> taxon 4 (1 cell read); C's home cell holds another key, so C's
    # minimizer is found one cell later -> taxon 5 (2 cells read): compact_hash.h:354-374
    return {0: (0, 4), HOME_C: (KEY_C ^ 1, 3), HOME_C + 1: (KEY_C, 5)}


@pytest.fixture
def ac_db(tiny_db):
    assert 0 < HOME_C < CAP - 1
    return tiny_db(ac_cells(), CAP, name="ac", key_bits=KB, value_bits=VB)


@pytest.fixture
def tiny_db(tmp_path):
    from kmer.k2db import K2Db

    def make(cells, capacity, name="db", **kw):
        return K2Db(str(write_db(tmp_path / name, cells, capacity, **kw)))
    return make


def write_synth_bundle(root: Path, name: str, params=None) -> Path:
    """A synthetic database of the gen_synth_db family WITHOUT the oracle: the inputs of gen_synth_db.write_inputs
    and a database written by gen_synth_db.python_build (a replay of kraken2-build's capacity arithmetic and
    insertion; the SET of occupied cells equals the oracle's, the cell contents are the same lookups), at
    root/<name>/{inputs,db}. Added for Task 5's tests; the oracle-built databases have the same layout."""
    import gen_synth_db as g
    p = params or g.PRESETS[name]
    g.write_inputs(root / name, p)
    nodes = g.make_taxonomy(p.seed, p.taxa)
    genomes = g.read_library(root / name / "inputs" / "library.fna")
    pd = g.python_build(nodes, genomes, p.max_db_size, p.load_factor)
    write_db(root / name / "db", pd.cells, pd.capacity, key_bits=pd.key_bits, value_bits=pd.value_bits,
             taxonomy=pd.taxonomy, min_hash=pd.min_hash)
    return root


@pytest.fixture(scope="session")
def synth_root(tmp_path_factory):
    """tiny, small and capped of the presets, built in Python once per test session."""
    root = tmp_path_factory.mktemp("synth")
    for name in ("tiny", "small", "capped"):
        write_synth_bundle(root, name)
    return root
