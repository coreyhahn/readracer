# SPDX-License-Identifier: Apache-2.0
"""ref/tbprep.py: the flattening of the committed vector sets into the text files the SystemVerilog testbenches read
(kmer Gate 1 Task 1). The vector format is the docstring of ref/kmer/vecfmt.py."""
import json
import random
from pathlib import Path

import pytest

import tbprep

CORE = Path(__file__).resolve().parents[2]
VEC = CORE / "tb" / "vectors"
SETS = ("synth", "edge", "layout", "paired", "real")


def _db_dirs():
    for s in SETS:
        for d in sorted((VEC / s).iterdir()):
            if d.is_dir():
                yield s, d


@pytest.fixture(scope="module")
def prepped(tmp_path_factory):
    out = tmp_path_factory.mktemp("gen")
    for s in SETS:
        tbprep.prep_set(VEC / s, out / s)
    return out


def test_csr_values_barrett():
    rng = random.Random(20261216)
    seen = 0
    for _s, d in _db_dirs():
        opts = json.loads((d / "opts.json").read_text())
        lay = json.loads((d / "layout.json").read_text())
        v = tbprep.csr_values(opts, lay)
        c = v["C"]
        assert c == opts["capacity"] and 1 <= c < 1 << 32
        assert v["M"] == (2**64 - 1) // c
        assert v["VMASK"] == 2 ** opts["value_bits"] - 1
        assert v["MAH"] == int(opts["minimum_acceptable_hash_value"], 16)
        assert [v["L1"], v["L2"], v["L3"]] == [lay["channels"][i]["first_line"] for i in (1, 2, 3)]
        assert [v[f"S{i}"] for i in range(4)] == [lay["channels"][i]["line_count"] for i in range(4)]
        assert v["NODE_COUNT"] == opts["node_count"]
        xs = [0, 1, c - 1, c, 2**64 - 1] + [rng.getrandbits(64) for _ in range(10_000)]
        for x in xs:
            r = x - ((x * v["M"]) >> 64) * c
            assert 0 <= r < 2 * c, (d, x)
        seen += 1
    assert seen == 6  # synth, layout, paired (one db each), edge (db_tiny, db_capped), real


def test_csr_values_refuses_out_of_range():
    d = VEC / "edge" / "db_tiny"
    opts = json.loads((d / "opts.json").read_text())
    lay = json.loads((d / "layout.json").read_text())
    with pytest.raises(ValueError, match="NODE_COUNT"):
        tbprep.csr_values(dict(opts, node_count=(1 << tbprep.NODE_BITS) + 1), lay)
    with pytest.raises(ValueError, match="capacity"):
        tbprep.csr_values(dict(opts, capacity=lay["capacity"] + 1), lay)


@pytest.mark.parametrize("field, value", [
    ("k", 31), ("l", 27),
    ("spaced_seed_mask_scanner", "0x3ffffffffffffff3"), ("toggle_mask_scanner", "0x0000000000000000"),
    ("key_bits", 27),
])
def test_csr_values_refuses_other_scanner_or_cell(field, value):
    d = VEC / "edge" / "db_tiny"
    opts = json.loads((d / "opts.json").read_text())
    lay = json.loads((d / "layout.json").read_text())
    with pytest.raises(ValueError, match=field):
        tbprep.csr_values(dict(opts, **{field: value}), lay)


def test_csr_values_refuses_slice_over_2_26_lines():
    d = VEC / "real" / "db"
    opts = json.loads((d / "opts.json").read_text())
    lay = json.loads((d / "layout.json").read_text())
    for c in range(4):
        big = json.loads(json.dumps(lay))
        big["channels"][c]["line_count"] = (1 << 26) + 1
        with pytest.raises(ValueError, match=f"S{c}"):
            tbprep.csr_values(opts, big)
        big["channels"][c]["line_count"] = 1 << 26          # exactly 4 GiB is allowed
        assert tbprep.csr_values(opts, big)[f"S{c}"] == 1 << 26


def test_prep_replaces_atomically_and_skips_unchanged(prepped, tmp_path):
    out = tmp_path / "edge"
    tbprep.prep_set(VEC / "edge", out)
    st = {p: p.stat() for p in out.rglob("*") if p.is_file()}
    old = (out / "cases.txt").read_bytes()
    (out / "cases.txt").write_bytes(b"stale\n")
    tbprep.prep_set(VEC / "edge", out)
    assert (out / "cases.txt").read_bytes() == old
    for p, s in st.items():
        if p.name != "cases.txt":
            assert p.stat().st_mtime_ns == s.st_mtime_ns and p.stat().st_ino == s.st_ino, p  # not rewritten
    assert not [p for p in out.rglob(".*.tmp")]


def test_image_byte_reversal(prepped):
    src = (VEC / "edge" / "db_tiny" / "image_c0.hex").read_text().split()
    stored = {int(a[1:], 16): bytes.fromhex(b) for a, b in zip(src[0::2], src[1::2])}
    rows = (prepped / "edge" / "db_tiny" / "img_c0.txt").read_text().splitlines()
    assert len(rows) == len(stored)
    first_line, first_data = int(rows[0].split()[0], 16), rows[0].split()[1]
    assert first_line == min(stored)
    assert len(first_data) == 128
    assert int(first_data, 16).to_bytes(64, "little") == stored[first_line]
    # every line, and the byte order on a line that is not all zero: byte 0 is bits [7:0]
    nonzero = 0
    for r in rows:
        a, b = r.split()
        data = int(b, 16).to_bytes(64, "little")
        assert data == stored[int(a, 16)]
        if any(data):
            nonzero += 1
            assert int(b, 16) & 0xFF == data[0]
    assert nonzero > 0


def _parse_cases(path):
    out = {}
    for line in path.read_text().splitlines():
        f = line.split()
        cid, db, paired, n_bytes, frag, call = f[0], f[1], int(f[2]), int(f[3]), f[4], f[5]
        n_trace = int(f[6])
        trace = f[7:7 + n_trace]
        i = 7 + n_trace
        n_lk = int(f[i])
        lk = [(int(f[i + 1 + 3 * j]), int(f[i + 2 + 3 * j]), int(f[i + 3 + 3 * j])) for j in range(n_lk)]
        assert len(f) == i + 1 + 3 * n_lk, cid
        assert n_bytes * 2 == len(frag), cid
        out[cid] = dict(db=db, paired=paired, frag=frag, call=call, trace=trace, lookups=lk)
    return out


def test_cases_roundtrip(prepped):
    total = 0
    for s in SETS:
        cases = json.loads((VEC / s / "cases.json").read_text())["cases"]
        got = _parse_cases(prepped / s / "cases.txt")
        assert list(got) == [c["id"] for c in cases]  # one line per case, in the set's order
        for c in cases:
            g, e = got[c["id"]], c["expected"]
            assert g["db"] == c["db"] and g["paired"] == int(c["paired"])
            assert g["frag"] == c["fragment_hex"]
            assert g["call"] == e["call_hex"]
            assert g["trace"] == e["trace_hex"]
            want = sorted((lk[0], h, lk[2]) for lk, h in zip(e["lookups"], e["lookup_home"]))
            assert sorted(g["lookups"]) == want
        total += len(cases)
    assert total == 702


def test_db_files(prepped):
    for s, d in _db_dirs():
        out = prepped / s / d.name
        opts = json.loads((d / "opts.json").read_text())
        lay = json.loads((d / "layout.json").read_text())
        csr = dict(line.split() for line in (out / "csr.txt").read_text().splitlines())
        assert list(csr) == list(tbprep.CSR_NAMES)
        assert {k: int(v, 16) for k, v in csr.items()} == tbprep.csr_values(opts, lay)
        tax = [line.split() for line in (d / "taxonomy.hex").read_text().splitlines()]
        par = [line.split() for line in (out / "parent.txt").read_text().splitlines()]
        assert [(int(i, 16), int(p, 16)) for i, p in par] == [(int(i, 16), int(p, 16)) for i, p, _e in tax]


def test_deterministic(prepped, tmp_path):
    for s in SETS:
        tbprep.prep_set(VEC / s, tmp_path / s)
        a = (prepped / s / "MANIFEST.sha256").read_text()
        assert a == (tmp_path / s / "MANIFEST.sha256").read_text()
        # the manifest lists every file written and each file matches its line
        names = sorted(str(p.relative_to(tmp_path / s)) for p in (tmp_path / s).rglob("*")
                       if p.is_file() and p.name != "MANIFEST.sha256")
        assert [line.split("  ", 1)[1] for line in a.splitlines()] == names


def test_single_root_accepted_on_every_db():
    for _s, d in _db_dirs():
        rows = [ln.split() for ln in (d / "taxonomy.hex").read_text().splitlines()]
        tbprep.check_single_root({int(i, 16): int(p, 16) for i, p, _e in rows})


@pytest.mark.parametrize("parent", [
    {0: 0, 1: 0, 2: 1, 3: 0},          # two roots: a forest
    {0: 0, 1: 1, 2: 1},                # no root reaches 0 (root 1 is its own parent)
    {0: 0, 2: 0, 3: 2},                # one root, but not node 1
])
def test_single_root_refuses_other_taxonomies(parent):
    with pytest.raises(ValueError, match="single-rooted"):
        tbprep.check_single_root(parent)


def test_prep_refuses_a_forest(tmp_path):
    import shutil
    src = VEC / "edge" / "db_tiny"
    set_dir = tmp_path / "forest"
    shutil.copytree(src, set_dir / "db_tiny")
    tx = set_dir / "db_tiny" / "taxonomy.hex"
    rows = tx.read_text().splitlines()
    i, _p, e = rows[-1].split()
    rows[-1] = f"{i} {0:08x} {e}"                  # the last node becomes a second root
    tx.write_text("\n".join(rows) + "\n")
    with pytest.raises(ValueError, match="single-rooted"):
        tbprep._db_files(set_dir / "db_tiny")
