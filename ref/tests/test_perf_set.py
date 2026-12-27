# SPDX-License-Identifier: Apache-2.0
"""Task 13 Step 1: ref/perf_set.py on a tiny synthetic input (the `small` synthetic database, a few fragments).
No main index here."""
import json

import numpy as np

import gen_vectors as gv
import perf_set
from kmer import vecfmt


def write_pairs(tmp_path, bundle, n):
    rng = np.random.default_rng(7)
    f1, f2 = [], []
    for i in range(n):
        g = bundle.genomes[int(rng.integers(0, len(bundle.genomes)))][1]
        s = int(rng.integers(0, len(g) - 300))
        m1, m2 = g[s:s + 100], vecfmt.revcomp(g[s + 150:s + 250])
        for f, m, k in ((f1, m1, 1), (f2, m2, 2)):
            f.append(b"@p%d/%d\n%s\n+\n%s\n" % (i, k, m, b"I" * len(m)))
    p1, p2 = tmp_path / "r_1.fastq", tmp_path / "r_2.fastq"
    p1.write_bytes(b"".join(f1))
    p2.write_bytes(b"".join(f2))
    return p1, p2


def test_perf_set_writes_a_replayable_set(tmp_path, synth_root):
    b = gv.load_bundle(gv.Sources(synth_dir=synth_root), "small")
    p1, p2 = write_pairs(tmp_path, b, 12)
    out = tmp_path / "gen"
    limit = gv.IMAGE_LIMIT
    c = perf_set.build_set("perf_test", b.path, p1, p2, 12, out, "synthetic")
    assert gv.IMAGE_LIMIT == limit  # the lifted limit does not leak into the process
    d = out / "perf_test"
    assert set(hdr_of(d)["build"]["fastq_sha256"]) == {"r_1.fastq", "r_2.fastq"}
    assert vecfmt.replay_set(d) == []
    assert vecfmt.check_set(d)[0] == []
    hdr = json.loads((d / "cases.json").read_text())
    assert hdr["oracle"] is None and len(hdr["cases"]) == 12
    assert all(x["expected"]["oracle_line"] is None for x in hdr["cases"])
    assert c["fragments"] == 12 and c["lookups"] > 0 and c["replay_mismatches"] == 0
    assert sum(c["flags_histogram"].values()) == 12
    assert json.loads((d / "db" / "opts.json").read_text())["nodes"] == "needed"
    assert main_rc(tmp_path, b, p1, p2) == 0


def hdr_of(d):
    return json.loads((d / "cases.json").read_text())


def test_perf_set_refuses_a_fastq_that_differs_from_its_pin(tmp_path, synth_root):
    import pytest
    from kmer.vecfmt import GenerationError
    b = gv.load_bundle(gv.Sources(synth_dir=synth_root), "small")
    p1, p2 = write_pairs(tmp_path, b, 3)
    (tmp_path / "r_1.fastq.sha256").write_text("0" * 64 + "  r_1.fastq\n")
    with pytest.raises(GenerationError, match="pinned"):
        perf_set.build_set("perf_bad", b.path, p1, p2, 3, tmp_path / "g", "synthetic")


def main_rc(tmp_path, b, p1, p2):
    return perf_set.main(["--name", "perf_cli", "--db", str(b.path), "--fq1", str(p1), "--fq2", str(p2),
                          "--n", "5", "--out", str(tmp_path / "gen2"), "--counts-json", str(tmp_path / "c.json")])


def test_perf_set_single_end(tmp_path, synth_root):
    """Gate 2: mate1 = mate 1 of the first n pairs; both = every mate of the first n / 2 pairs, 1 then 2."""
    import pytest
    from kmer.vecfmt import GenerationError
    b = gv.load_bundle(gv.Sources(synth_dir=synth_root), "small")
    p1, p2 = write_pairs(tmp_path, b, 12)
    seqs = [[ln for i, ln in enumerate(p.read_text().split("\n")) if i % 4 == 1] for p in (p1, p2)]
    want = {"mate1": seqs[0], "both": [seqs[k][i] for i in range(6) for k in (0, 1)]}
    for se, reads in want.items():
        c = perf_set.build_set(f"perf_{se}", b.path, p1, p2, 12, tmp_path / "gen", "synthetic", se=se)
        d = tmp_path / "gen" / f"perf_{se}"
        assert vecfmt.replay_set(d) == [] and vecfmt.check_set(d)[0] == []
        hdr = hdr_of(d)
        assert hdr["build"]["single_end"] == se and len(hdr["cases"]) == 12
        assert not any(x["paired"] for x in hdr["cases"])
        assert all(int(f) & 8 == 0 for f in c["flags_histogram"])
        plan = perf_set.plan_perf("x", b.path, p1, p2, 12, "synthetic", se)
        assert [x.fasta[0].decode().split("\n")[1] for x in plan.cases] == reads
        assert all(len(x.fasta) == 1 for x in plan.cases)
    with pytest.raises(GenerationError, match="even"):
        perf_set.plan_perf("x", b.path, p1, p2, 11, "synthetic", "both")
    with pytest.raises(GenerationError, match="single-end"):
        perf_set.plan_perf("x", b.path, p1, p2, 12, "synthetic", "mate2")
