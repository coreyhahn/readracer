# SPDX-License-Identifier: Apache-2.0
"""Compare the Python-written database (gen_synth_db.python_build, the stand-in the tests use) with the one the
oracle's kraken2-build wrote for the same inputs: opts fields, hash header, taxonomy arrays, occupied cells, cell
contents. Part B phase 1 evidence.   kmpy ref/compare_pydb.py data/synth/NAME"""
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
import gen_synth_db as g  # noqa: E402
from kmer import k2db  # noqa: E402


def main(base: str) -> int:
    base = Path(base)
    meta = __import__("json").loads((base / "inputs" / "inputs.json").read_text())
    p = g.SynthParams(meta["name"], meta["seed"], meta["taxa"], meta["genome_len"], meta["mutation"],
                      meta["max_db_size"], meta["load_factor"])
    nodes = g.make_taxonomy(p.seed, p.taxa)
    py = g.python_build(nodes, g.read_library(base / "inputs" / "library.fna"), p.max_db_size, p.load_factor)
    real = k2db.K2Db(str(base / "db"))
    r = {}
    r["opts fields equal"] = (real.opts.minimum_acceptable_hash_value == py.min_hash and real.opts.k == 35
                              and real.opts.l == 31)
    r["capacity"] = (real.capacity, py.capacity)
    r["key_bits / value_bits"] = ((real.key_bits, real.value_bits), (py.key_bits, py.value_bits))
    t = real.taxonomy
    r["taxonomy nodes (oracle / python)"] = (t.node_count, len(py.taxo) + 1 if hasattr(py, "taxo") else len(py.taxonomy) + 1)
    same_tax = all(int(t.parent[i]) == py.taxonomy[i][0] and int(t.external_id[i]) == py.taxonomy[i][1]
                   for i in py.taxonomy)
    r["taxonomy parent + external id equal for every node"] = same_tax
    vb = real.value_bits
    cells = np.asarray(real.cells)
    occ = (cells & np.uint32((1 << vb) - 1)) != 0
    pocc = g.occupied_array(py.cells, py.capacity)
    r["occupied cells (oracle / python)"] = (int(occ.sum()), int(pocc.sum()))
    r["occupied sets identical"] = bool(np.array_equal(occ, pocc))
    pyarr = np.zeros(py.capacity, dtype=np.uint32)
    for i, (k, v) in py.cells.items():
        pyarr[i] = (k << vb) | v
    diff = np.nonzero(cells != pyarr)[0]
    r["cells whose (key, value) differ"] = int(len(diff))
    r["whole cell arrays byte-identical"] = bool(len(diff) == 0)  # may be False: cell order depends on insertion order
    r["size field (oracle / python occupied)"] = (real.size, len(py.cells))
    # lookups: every distinct minimizer of the genomes plus 5,000 random 62-bit values, against both tables
    from kmer import cht
    per = g.genome_minimizers(g.read_library(base / "inputs" / "library.fna"))
    mins = np.unique(np.concatenate(list(per.values())))
    rnd = np.random.default_rng(7).integers(0, 1 << 62, size=5000, dtype=np.uint64)
    vbm, kb, cap = (1 << vb) - 1, py.key_bits, py.capacity

    def py_lookup(hc):
        key, idx, probed, first = hc >> (64 - kb), hc % cap, 0, hc % cap
        while True:
            c = py.cells.get(idx)
            probed += 1
            if c is None:
                return 0, probed
            if c[0] == key:
                return c[1], probed
            idx = (idx + 1) % cap
            if idx == first:
                return 0, probed
    tdiff = pdiff = 0
    for m in list(mins) + list(rnd):
        hc = cht.murmur_hash3(int(m))
        t1, _f, p1 = cht.lookup(real, hc)
        t2, p2 = py_lookup(hc)
        tdiff += t1 != t2
        pdiff += p1 != p2
    r["lookups compared (genome minimizers + 5,000 random)"] = len(mins) + len(rnd)
    r["lookups with a different taxon"] = int(tdiff)
    r["lookups with a different cells_probed"] = int(pdiff)
    r["lookup taxa all equal"] = tdiff == 0
    for k, v in r.items():
        print(f"{k}: {v}")
    need = ("opts fields equal", "taxonomy parent + external id equal for every node", "occupied sets identical", "lookup taxa all equal")
    return 0 if all(r[k] for k in need) else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1]))
