# SPDX-License-Identifier: Apache-2.0
"""Task 5: the vector-set generators (gen_synth_db.py, gen_vectors.py) and the committed sets.

The six tests of the brief's Step 1 that need the committed sets are SKIPPED, with the reason "vector sets not
committed yet (oracle absent)", while tb/vectors holds no set; they FAIL once any set directory exists but the
five are not all there and complete. The machinery is covered on provisional / stand-in-oracle sets written to
tmp_path from Python-written databases (conftest.write_synth_bundle: the presets of gen_synth_db, replayed in
Python, no oracle involved).
"""
import hashlib
import json
import os
import shutil
import stat
import subprocess
import sys
from pathlib import Path

import numpy as np
import pytest

import gen_synth_db as gsd
import gen_vectors as gv
from kmer import edge_cases, vecfmt
from conftest import CORE
from kmer import batch, k2db, layout, reads
from kmer.classify import Params

COMMITTED = CORE / "tb" / "vectors"
SKIP = "vector sets not committed yet (oracle absent)"


def committed_sets():
    return sorted(p.name for p in COMMITTED.iterdir() if p.is_dir()) if COMMITTED.is_dir() else []


def need_committed():
    have = committed_sets()
    if not have:
        pytest.skip(SKIP)
    assert sorted(have) == sorted(gv.SETS), f"tb/vectors holds {have}: all of {list(gv.SETS)} are required"
    return COMMITTED


# --------------------------------------------------------------------------------------- stand-in oracles

def write_exe(path: Path, text: str) -> Path:
    path.write_text(text)
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    return path


def model_oracle(tmp_path, tamper=False, claim=False):
    """A stand-in for sw/oracle.sh whose `run` is the model's own command line (k2model.py): it exercises the
    oracle plumbing of gen_vectors (one run per database and mode, lines compared). Its check line does not start
    with 'ORACLE kraken2 ', so it can never write into tb/vectors."""
    tamper_cmd = ("sed -i '1s/\\t/\\tX/' \"$out\"\n" if tamper else "")
    return write_exe(tmp_path / "oracle_stub.sh", f"""#!/usr/bin/env bash
case "$1" in
check) echo "{"ORACLE kraken2 stub" if claim else "ORACLE stub-model 0"}"; exit 0;;
run) shift; [ "${{1:-}}" = "--" ] && shift
  db=; out=; paired=; files=()
  while [ $# -gt 0 ]; do case "$1" in
    --db) db=$2; shift 2;; --threads) shift 2;; --minimum-hit-groups) shift 2;; --output) out=$2; shift 2;;
    --paired) paired=--paired; shift;; *) files+=("$1"); shift;; esac; done
  "{sys.executable}" "{CORE}/ref/k2model.py" --db "$db" $paired --path reference --out "$out" "${{files[@]}}" > /dev/null || exit 1
  {tamper_cmd}exit 0;;
esac
exit 2
""")


ABSENT_TEXT = """#!/usr/bin/env bash
echo 'ORACLE ABSENT: ask the owner for the oracle (stand-in)'
[ "$1" = check ] && exit 3
exit 3
"""


def use_oracle(monkeypatch, path):
    monkeypatch.setattr(gv, "ORACLE_SH", Path(path))


# ---------------------------------------------------------------------------------------------- fixtures

@pytest.fixture(scope="session")
def src(synth_root, tmp_path_factory):
    """Sources for the tmp sets: the three presets, and a `main` that is the small database with two fake
    1,000,000-named read cuts and their statistics (the real files are 268 MB and a 16 GB index)."""
    root = tmp_path_factory.mktemp("srcs")
    b = gv.load_bundle(gv.Sources(synth_dir=synth_root), "small")
    rng = np.random.default_rng(5)
    stats_dir = root / "stats"
    stats_dir.mkdir()
    for cut in gv.CUTS:
        d = root / "reads" / cut
        d.mkdir(parents=True)
        recs1, recs2, frags = [], [], []
        for i in range(1500):
            o = int(rng.integers(0, len(b.genomes)))
            g = b.genomes[o][1]
            L = int(rng.choice([36, 60, 100, 150]))
            s = int(rng.integers(0, len(g) - 300))
            m1, m2 = g[s:s + L], gv.revcomp(g[s + 120:s + 120 + L])
            if i % 7 == 0:
                m1 = bytes(rng.choice(list(b"ACGT"), size=L).astype(np.uint8))  # unrelated mate
            for recs, m, n in ((recs1, m1, 1), (recs2, m2, 2)):
                recs.append(f"@{cut}.{i} x/{n}\n".encode() + m + b"\n+\n" + b"I" * len(m) + b"\n")
            frags.append([reads.Record(f"{cut}.{i}", m1), reads.Record(f"{cut}.{i}", m2)])
        (d / f"{cut}_1000000_1.fastq").write_bytes(b"".join(recs1))
        (d / f"{cut}_1000000_2.fastq").write_bytes(b"".join(recs2))
        out = batch.classify_batch(b.db, frags, Params(t_max=None))
        np.savez(stats_dir / f"{gv.CUTS[cut]}.npz", **out.stats)
    return gv.Sources(synth_dir=synth_root, real_db=b.path, reads_dir=root / "reads", stats_dir=stats_dir)


def gen_into(tmp_path, src, sets, monkeypatch, provisional=True, oracle=None, out="out"):
    if oracle is not None:
        use_oracle(monkeypatch, oracle)
    args = ["--out", str(tmp_path / out), "--sets", ",".join(sets), "--synth-dir", str(src.synth_dir),
            "--real-db", str(src.real_db), "--reads-dir", str(src.reads_dir), "--stats-dir", str(src.stats_dir)]
    if provisional:
        args.append("--provisional")
    return gv.main(args), tmp_path / out


@pytest.fixture(scope="module")
def prov(src, tmp_path_factory):
    """All five sets, provisional, generated once per module."""
    mp = pytest.MonkeyPatch()
    tmp = tmp_path_factory.mktemp("prov")
    code, out = gen_into(tmp, src, gv.SETS, mp)
    mp.undo()
    assert code == 0
    return out


# ----------------------------------------------------------------------------------- gen_synth_db inputs

def test_synth_inputs_are_deterministic_in_the_seed(tmp_path):
    p = gsd.PRESETS["tiny"]
    a = gsd.write_inputs(tmp_path / "a", p)
    b = gsd.write_inputs(tmp_path / "b", p)
    c = gsd.write_inputs(tmp_path / "c", gsd.SynthParams("tiny", p.seed + 1, p.taxa, p.genome_len, p.mutation))
    assert a == b and len(a) == 3
    assert not set(a.values()) & set(c.values()), "another seed must change every file"
    assert (tmp_path / "a/inputs/taxonomy/nodes.dmp").read_bytes() == (tmp_path / "b/inputs/taxonomy/nodes.dmp").read_bytes()
    lines = (tmp_path / "a/inputs/library.fna").read_text().splitlines()
    assert lines[0] == f">kraken:taxid|1"
    heads = [x for x in lines if x.startswith(">")]
    assert len(heads) == p.taxa and all(h.startswith(">kraken:taxid|") for h in heads)
    # re-running into the same directory with other content is refused (inputs are never overwritten)
    with pytest.raises(FileExistsError):
        gsd.write_inputs(tmp_path / "a", gsd.SynthParams("tiny", p.seed + 1, p.taxa, p.genome_len, p.mutation))


def test_synth_taxonomy_is_a_tree_of_depth_5(tmp_path):
    for p in gsd.PRESETS.values():
        nodes = gsd.make_taxonomy(p.seed, p.taxa)
        parent = {n.taxid: n.parent for n in nodes}
        assert len(nodes) == p.taxa and nodes[0].taxid == 1 and parent[1] == 1
        assert len(parent) == p.taxa

        def depth(t):
            d = 0
            while t != 1:
                t, d = parent[t], d + 1
            return d
        assert max(depth(t) for t in parent) >= 5
    text = gsd.nodes_dmp(gsd.make_taxonomy(1, 8)).decode()
    assert all(line.endswith("\t|") for line in text.splitlines())  # taxonomy.cc:34-35 pops "\t|"
    assert all(line.split("\t|\t")[3 - 1] for line in text.splitlines())  # rank field present


def test_presets_fit_their_limits():
    for name, p in gsd.PRESETS.items():
        plan = gsd.plan_for(p)
        assert plan.table_bytes <= gsd.TABLE_LIMITS[name], (name, plan)
        assert plan.table_bytes <= 0.95 * gsd.TABLE_LIMITS[name] or name == "small", (name, plan)
        if p.max_db_size is None:
            assert plan.min_hash == 0
        else:
            assert plan.min_hash != 0 and p.max_db_size < plan.required_capacity * 4, (name, plan)
    # layout needs capacity % 16 != 0 (and a table whose probes reach every overlap, checked in test_layout_*)
    assert gsd.plan_for(gsd.PRESETS["small"]).capacity % 16 != 0


def test_build_commands_are_the_documented_offline_sequence(tmp_path):
    add, build = gsd.build_commands(tmp_path / "db", tmp_path / "lib.fna", None)
    assert add == ["--db", str(tmp_path / "db"), "--threads", "1", "--no-masking", "--add-to-library",
                   str(tmp_path / "lib.fna")]
    assert build == ["--db", str(tmp_path / "db"), "--threads", "1", "--no-masking", "--build"]
    assert gsd.build_commands(tmp_path / "db", tmp_path / "lib.fna", 18000)[1][-3:] == ["--max-db-size", "18000", "--build"]


def build_stub(tmp_path, db_src, drift=None):
    """drift: None, 'hash' (hash.k2d differs the second time), 'opts_pad' (a padding byte of opts.k2d differs),
    'opts_field' (the k field of opts.k2d differs)."""
    log = tmp_path / "stub.log"
    counter = tmp_path / "stub.count"
    action = {"hash": 'echo x >> "$db/hash.k2d"',
              "opts_pad": 'printf "\\x5a" | dd of="$db/opts.k2d" bs=1 seek=34 conv=notrunc 2>/dev/null',
              "opts_field": 'printf "\\x24" | dd of="$db/opts.k2d" bs=1 seek=0 conv=notrunc 2>/dev/null'}.get(drift)
    mutate = (f'n=$(cat "{counter}" 2>/dev/null || echo 0); echo $((n+1)) > "{counter}"; '
              f'if [ $n -ge 1 ]; then {action}; fi') if drift else ':'
    text = f"""#!/usr/bin/env bash
case "$1" in
check) echo "ORACLE stub-build 0"; exit 0;;
build) shift; [ "${{1:-}}" = "--" ] && shift
  echo "$@" >> "{log}"
  db=; do_build=0
  for a in "$@"; do [ "$prev" = "--db" ] && db=$a; [ "$a" = "--build" ] && do_build=1; prev=$a; done
  [ -f "$db/taxonomy/nodes.dmp" ] && [ -f "$db/taxonomy/names.dmp" ] || {{ echo "no taxonomy" >&2; exit 1; }}
  if [ $do_build = 1 ]; then
    cp "{db_src}"/opts.k2d "{db_src}"/hash.k2d "{db_src}"/taxo.k2d "$db"/
    {mutate}
  fi
  exit 0;;
esac
exit 2
"""
    return write_exe(tmp_path / "build_stub.sh", text), log


def test_build_without_oracle_writes_inputs_only_and_exits_3(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(gsd, "ORACLE_SH", write_exe(tmp_path / "absent.sh", ABSENT_TEXT))
    out = tmp_path / "o"
    code = gsd.main(["--name", "tiny", "--out", str(out)])
    assert code == 3
    assert capsys.readouterr().out.count("ORACLE ABSENT") == 1
    assert sorted(p.name for p in out.iterdir()) == ["inputs"]  # nothing else written
    assert (out / "inputs/library.fna").exists()


def test_build_runs_the_sequence_twice_and_checks_reproducibility(tmp_path, monkeypatch, synth_root, capsys):
    stub, log = build_stub(tmp_path, synth_root / "tiny" / "db")
    monkeypatch.setattr(gsd, "ORACLE_SH", stub)
    out, ev = tmp_path / "o", tmp_path / "ev"
    assert gsd.main(["--name", "tiny", "--out", str(out), "--evidence", str(ev)]) == 0
    calls = [line.split() for line in log.read_text().splitlines()]
    assert len(calls) == 4  # (add, build) for db and for db_rebuild
    assert calls[0][-2:] == ["--add-to-library", str((out / "inputs/library.fna").resolve())]
    assert calls[1][-1] == "--build" and "--no-masking" in calls[1] and calls[1][calls[1].index("--threads") + 1] == "1"
    assert not (out / "db_rebuild").exists() and (out / "db/hash.k2d").exists()
    sums = (ev / "tiny.k2d.sha256").read_text().splitlines()
    assert [s.split()[1] for s in sums] == ["hash.k2d", "opts.k2d", "taxo.k2d"]
    text = (ev / "tiny.build.log").read_text()
    assert "REPRODUCIBLE" in text and "opts.k2d raw sha256 equal" in text
    assert "WARNING" not in capsys.readouterr().err


# ------------------------------------------- final fix wave (I3): a producer never writes over existing evidence

MISMATCH_TEXT = """#!/usr/bin/env bash
echo 'ORACLE MISMATCH: /x/classify sha256=0000 is not the pinned oracle (stand-in)'
exit 6
"""


@pytest.mark.parametrize("existing", ["tiny.build.log", "tiny.k2d.sha256"])
def test_build_refuses_an_existing_evidence_file(tmp_path, monkeypatch, synth_root, capsys, existing):
    """gen_synth_db --evidence D with D/<name>.build.log or D/<name>.k2d.sha256 already there: exit 2, REFUSED naming
    the file, before the oracle is called; the file is left as it was and no database is built."""
    stub, log = build_stub(tmp_path, synth_root / "tiny" / "db")
    monkeypatch.setattr(gsd, "ORACLE_SH", stub)
    ev = tmp_path / "ev"
    ev.mkdir()
    (ev / existing).write_text("earlier evidence\n")
    out = tmp_path / "o"
    assert gsd.main(["--name", "tiny", "--out", str(out), "--evidence", str(ev)]) == 2
    msg = capsys.readouterr().out
    assert msg.count("REFUSED") == 1 and str(ev / existing) in msg, msg
    assert (ev / existing).read_text() == "earlier evidence\n"
    assert not log.exists() and not (out / "db").exists()
    assert sorted(p.name for p in ev.iterdir()) == [existing]


def test_build_refuses_a_second_build_into_the_same_out(tmp_path, monkeypatch, synth_root, capsys):
    """Without --evidence the log goes beside the database: a second build into the same --out is refused (exit 2)
    before anything is written, so the first build's log is not truncated."""
    stub, log = build_stub(tmp_path, synth_root / "tiny" / "db")
    monkeypatch.setattr(gsd, "ORACLE_SH", stub)
    out = tmp_path / "o"
    assert gsd.main(["--name", "tiny", "--out", str(out)]) == 0
    first = (out / "tiny.build.log").read_text()
    n_calls = len(log.read_text().splitlines())
    capsys.readouterr()
    assert gsd.main(["--name", "tiny", "--out", str(out)]) == 2
    assert "REFUSED" in capsys.readouterr().out
    assert (out / "tiny.build.log").read_text() == first and len(log.read_text().splitlines()) == n_calls


def test_build_passes_a_mismatched_oracle_through(tmp_path, monkeypatch, capsys):
    """sw/oracle.sh's ORACLE MISMATCH (exit 6, ruling K-21) is printed as it is, not relabelled ABSENT, and its exit
    code is returned; only the inputs are written."""
    monkeypatch.setattr(gsd, "ORACLE_SH", write_exe(tmp_path / "mismatch.sh", MISMATCH_TEXT))
    out = tmp_path / "o"
    assert gsd.main(["--name", "tiny", "--out", str(out)]) == 6
    msg = capsys.readouterr().out  # the inputs' sha256 lines, then the oracle's message
    assert msg.splitlines()[-1].startswith("ORACLE MISMATCH") and "ABSENT" not in msg, msg
    assert sorted(p.name for p in out.iterdir()) == ["inputs"]


def test_check_fails_with_a_mismatched_oracle(prov, src, tmp_path, monkeypatch, capsys):
    """--check with an oracle that sw/oracle.sh refuses (exit 6) is a failure naming the mismatch, never the
    'oracle absent, regeneration skipped' pass."""
    code, out = gen_into(tmp_path, src, ["paired"], monkeypatch, provisional=False, oracle=model_oracle(tmp_path))
    assert code == 0
    use_oracle(monkeypatch, write_exe(tmp_path / "mismatch.sh", MISMATCH_TEXT))
    capsys.readouterr()
    assert gv.main(["--check", "--out", str(out), "--sets", "paired", "--synth-dir", str(src.synth_dir)]) == 1
    msg = capsys.readouterr().out
    assert "VECTORS DRIFT" in msg and "ORACLE MISMATCH" in msg and "skipped" not in msg, msg


@pytest.mark.parametrize("mode,exit_code,word", [("hash", 1, "hash.k2d differs"), ("opts_field", 1, "opts.k2d fields differ"),
                                                 ("opts_pad", 0, "NOT equal")])
def test_build_reproducibility_is_raw_for_hash_and_taxo_and_by_fields_for_opts(tmp_path, monkeypatch, synth_root,
                                                                                capsys, mode, exit_code, word):
    """Ruling K-19: a differing padding byte of opts.k2d (an uninitialised struct) is not a failure; a differing
    field or any difference of hash.k2d / taxo.k2d is."""
    stub, _ = build_stub(tmp_path, synth_root / "tiny" / "db", drift=mode)
    monkeypatch.setattr(gsd, "ORACLE_SH", stub)
    ev = tmp_path / "ev"
    assert gsd.main(["--name", "tiny", "--out", str(tmp_path / "o"), "--evidence", str(ev)]) == exit_code
    seen = (ev / "tiny.build.log").read_text() + capsys.readouterr().err
    assert word in seen


def test_load_factor_is_passed_through_only_when_given(tmp_path):
    base = gsd.build_commands(tmp_path / "db", tmp_path / "l.fna", None)[1]
    assert "--load-factor" not in base
    lf = gsd.build_commands(tmp_path / "db", tmp_path / "l.fna", None, 0.95)[1]
    assert lf[-3:] == ["--load-factor", "0.95", "--build"]
    # a denser table: the same genomes with load factor 0.95 give a smaller capacity, not a larger one
    p = gsd.PRESETS["tiny"]
    dense = gsd.plan_for(gsd.SynthParams("tiny", p.seed, p.taxa, p.genome_len, p.mutation, None, 0.95))
    assert dense.capacity < gsd.plan_for(p).capacity and dense.table_bytes < gsd.TABLE_LIMITS["tiny"]
    with pytest.raises(ValueError):
        gsd.SynthParams("tiny", 1, 14, 700, 0.03, None, 1.5).check()


def test_capped_build_passes_max_db_size(tmp_path, monkeypatch, synth_root):
    stub, log = build_stub(tmp_path, synth_root / "capped" / "db")
    monkeypatch.setattr(gsd, "ORACLE_SH", stub)
    assert gsd.main(["--name", "capped", "--out", str(tmp_path / "o"), "--evidence", str(tmp_path / "ev")]) == 0
    assert "--max-db-size 18000 --build" in log.read_text()


def test_python_built_tables_are_what_the_build_would_make(synth_root):
    """Independent statements (not the code under test): capacity from estimate_capacity's rule applied to the
    REFERENCE scanner's minimizers, and every minimizer of every genome found by the reference lookup in its
    taxon or a descendant-of-LCA (the table stores the LCA of the genomes sharing it)."""
    from kmer import cht, scanner
    from kmer.k2db import K2Db
    p = gsd.PRESETS["tiny"]
    db = K2Db(str(synth_root / "tiny" / "db"))
    genomes = gsd.read_library(synth_root / "tiny" / "inputs" / "library.fna")
    ext2int = {int(db.taxonomy.external_id[i]): i for i in range(1, db.taxonomy.node_count)}
    sampled, seen = set(), {}
    for tid, g in genomes.items():
        for m, _pos in scanner.minimizers(g, db.opts):
            if m is None:
                continue
            seen.setdefault(m, set()).add(ext2int[tid])
            if cht.murmur_hash3(m) & 1023 < 4:
                sampled.add(m)
    est = (len(sampled) + 1) * 1024 // 4
    assert db.capacity == int((est + 8192) / 0.7) and db.minimum_acceptable_hash == 0
    assert db.size == len(seen) == int(np.count_nonzero(np.asarray(db.cells) & ((1 << db.value_bits) - 1)))
    for m, taxa in list(seen.items())[:600]:
        want = None
        for t in taxa:
            want = t if want is None else db.taxonomy.lca(want, t)
        assert cht.lookup(db, cht.murmur_hash3(m))[0] == want
    assert p.genome_len == 700


# ------------------------------------------------------------------------------- sets from provisional

def load_cases(d):
    return json.loads((d / "cases.json").read_text())


def test_all_sets_generated_with_the_minimum_counts_and_limits(prov):
    total = 0
    for name in gv.SETS:
        d = prov / name
        h = load_cases(d)
        assert len(h["cases"]) >= gv.MIN_CASES[name], name
        assert h["oracle"] is None and h["set"] == name and h["params"] == {"minimum_hit_groups": 2, "t_max": 8}
        assert all(c["expected"]["oracle_line"] is None for c in h["cases"])
        for img in d.glob("*/image_c*.hex"):
            assert img.stat().st_size <= gv.IMAGE_LIMIT, img
        total += gv.tree_size(d)
        assert h["numpy"] == np.__version__ and h["generator"] == gv.GENERATOR
    assert total <= gv.TOTAL_LIMIT


def test_manifest_covers_every_file_on_tmp_sets(prov):
    for name in gv.SETS:
        d = prov / name
        man = gv.read_manifest(d)
        files = {str(p.relative_to(d)) for p in d.rglob("*") if p.is_file() and p.name != "MANIFEST.sha256"}
        assert set(man) == files
        for rel, s in man.items():
            assert hashlib.sha256((d / rel).read_bytes()).hexdigest() == s


def test_a_set_is_replaced_when_generated_again_into_the_same_directory(src, tmp_path, monkeypatch):
    code, out = gen_into(tmp_path, src, ["paired"], monkeypatch)
    first = (out / "paired" / "MANIFEST.sha256").read_text()
    (out / "paired" / "stale_file.txt").write_text("x")
    code, out = gen_into(tmp_path, src, ["paired"], monkeypatch)
    assert code == 0 and not (out / "paired" / "stale_file.txt").exists()
    assert (out / "paired" / "MANIFEST.sha256").read_text() == first


def test_generation_is_deterministic(src, prov, tmp_path, monkeypatch):
    code, out = gen_into(tmp_path, src, ["edge", "paired"], monkeypatch)
    assert code == 0
    for name in ("edge", "paired"):
        assert (out / name / "MANIFEST.sha256").read_text() == (prov / name / "MANIFEST.sha256").read_text()


def test_fragment_hex_round_trip_with_the_reader_rule(prov):
    """fragment_hex parses back (arch.md 10.1) to the reads, and equals reads.pack4 of them."""
    for name in gv.SETS:
        for c in load_cases(prov / name)["cases"]:
            mates = gv.parse_fragment(c["fragment_hex"])
            assert [len(m) for m in mates] == c["seq_lens"] and len(mates) == (2 if c["paired"] else 1)
            assert gv.fragment_hex(mates) == c["fragment_hex"]
            assert c["expected"]["call_hex"] and len(bytes.fromhex(c["expected"]["call_hex"])) == 16


def test_image_hex_round_trip_gives_the_cells(prov, src, synth_root):
    d = prov / "layout"
    sdb = gv.SparseDb(d / "db")
    db = k2db.K2Db(str(gv.load_bundle(gv.Sources(synth_dir=synth_root), "small").path))
    lay = sdb.layout
    n = 0
    for c in range(4):
        text = (d / "db" / f"image_c{c}.hex").read_text().split("\n")
        keys = [int(t[1:], 16) for t in text[0::2] if t]
        assert keys == sorted(keys) and len(set(keys)) == len(keys)
        for local, raw in sdb.images[c].items():
            first, count = lay.slice(c)
            assert 0 <= local < count
            line = first + local
            for j in range(16):
                want = int(db.cells[(16 * line + j) % db.capacity])
                assert int.from_bytes(raw[4 * j:4 * j + 4], "little") == want
            n += 1
    assert n > 0
    # an overlap line appears under every channel that holds it
    found = False
    for ch0, img in enumerate(sdb.images[:3]):
        first, count = lay.slice(ch0)
        last_own_end = lay.own_range(ch0)[1]
        for local in img:
            ext = first + local
            if ext >= last_own_end:
                assert ext - lay.slice(ch0 + 1)[0] in sdb.images[ch0 + 1], "overlap line missing under the next channel"
                found = True
    assert found, "the layout set stores no overlap line"


def test_expected_fields_of_an_escalated_case(prov):
    cases = {c["id"]: c for c in load_cases(prov / "edge")["cases"]}
    e = cases["distinct_9_escalated"]["expected"]
    assert e["escalate"] and e["call"] == 0 and not e["classified"] and e["flags"] & 2 and not e["flags"] & 1
    assert e["distinct_taxa"] == 9
    n = cases["distinct_8_not_escalated"]["expected"]
    assert not n["escalate"] and n["distinct_taxa"] == 8
    # the TRACE list maps one to one onto the 8-byte records, END last
    for c in cases.values():
        t = c["expected"]["trace"]
        recs = [bytes.fromhex(h) for h in c["expected"]["trace_hex"]]
        assert len(recs) == len(t) + 1
        for (code, run), r in zip(t, recs):
            v = int.from_bytes(r, "little")
            kind, rl, tax = v >> 56, (v >> 32) & 0xFFFFFF, v & 0xFFFFFFFF
            assert rl == run
            assert (kind, tax) == ((1, 0) if code == "A" else (2, 0) if code == "|" else (0, code))
        end = int.from_bytes(recs[-1], "little")
        assert end >> 56 == 3 and (end >> 32) & 0xFFFFFF == len(t) and end & 0xFFFFFFFF == 0
        call = int.from_bytes(bytes.fromhex(c["expected"]["call_hex"]), "little")
        assert call >> 32 & 0xFFFFFFFF == c["expected"]["call"] and call >> 112 == c["expected"]["flags"]
    assert cases["pe_both_empty"]["expected"]["trace"] == [["|", 1]]
    assert cases["empty_read"]["expected"]["trace"] == []


def test_edge_set_covers_the_review_focus_items(prov):
    h = load_cases(prov / "edge")
    assert len(h["cases"]) >= 40
    focus = {f for c in h["cases"] for f in c["focus"]}
    assert {1, 3, 4, 5, 6, 7} <= focus
    assert all(c["note"] for c in h["cases"])
    assert {c["db"] for c in h["cases"]} == {"db_tiny", "db_capped"}
    assert (prov / "edge/db_tiny/image_c0.hex").exists() and (prov / "edge/db_capped/opts.json").exists()
    # one read of 2 x the longest real length, one read with every minimizer skipped
    byid = {c["id"]: c for c in h["cases"]}
    assert byid["very_long_read"]["seq_lens"] == [2 * 150]  # 150 = the longest read of the fixture's cuts
    assert byid["capped_all_skipped"]["expected"]["lookups"] == []
    assert json.loads((prov / "edge/db_capped/opts.json").read_text())["minimum_acceptable_hash_value"] != "0x" + "0" * 16


def test_edge_expectations_are_asserted_not_assumed(src, tmp_path, monkeypatch):
    """A case whose intended property fails stops generation, naming the case."""
    bad = [dict(id="no_hit", db="tiny", mates=[["rnd", 3, 100]], focus=[5], note="random: cannot hit",
                expect={"hit_groups": ">=2"})]
    monkeypatch.setattr(gv, "edge_rows", lambda longest: bad)
    plan = gv.plan_edge(src)
    with pytest.raises(gv.GenerationError, match="no_hit.*hit_groups"):
        gv.realize(plan, provisional=True)


def test_layout_set_probes_wrap_and_reach_every_overlap(prov, src, synth_root):
    h = load_cases(prov / "layout")
    assert len(h["cases"]) >= 20
    sdb = gv.SparseDb(prov / "layout/db")
    lay = sdb.layout
    assert lay.capacity % 16 != 0
    seen = set()
    for c in h["cases"]:
        for first, probed in zip(c["expected"]["lookup_home"], [x[2] for x in c["expected"]["lookups"]]):
            seen.update(gv.lookup_classes(lay, first, probed, lay.capacity, 10 ** 9))
    assert {"wrap", "ov0", "ov1", "ov2", "ov3", "line_cross", "first_line"} <= seen, seen


def test_layout_search_on_python_written_table(tiny_db):
    """The search works on any table: a Python-written one with capacity % 16 != 0 and the boundary cells filled."""
    cap = 2003
    assert cap % 16 != 0
    rng = np.random.default_rng(1)
    cells = {i: (int(rng.integers(0, 1 << 20)), int(rng.integers(1, 7))) for i in range(cap) if rng.random() < 0.6}
    lay0 = layout.Layout(cap, 4, strict=False)
    for c in range(3):  # make the cell before every channel boundary, the table's last cell and its head occupied
        for k in (1, 2):
            cells[16 * lay0.own_range(c)[1] - k] = (7, 1)
    for i in list(range(cap - 3, cap)) + list(range(0, 24)):
        cells[i] = (int(rng.integers(0, 1 << 20)), 2)
    db = tiny_db(cells, cap, name="lay")
    b = gv.Bundle("lay", Path(db.path), db, [], {})
    plan = gv.plan_layout_db(b, read_len=100, chunk=2000, max_chunks=40)
    assert len(plan.cases) >= 20
    r = gv.realize(plan, provisional=True)
    h = json.loads(r.files["cases.json"])
    lay = layout.Layout(cap, json.loads(r.files["db/layout.json"])["ov_lines"])
    seen = set()
    for c in h["cases"]:
        assert c["expected"]["lookups"], c["id"]
        for first, ln in zip(c["expected"]["lookup_home"], c["expected"]["lookups"]):
            seen.update(gv.lookup_classes(lay, first, ln[2], cap, 10 ** 9))
            assert lay.locate(first)[0] == ln[0] and lay.locate(first)[1] == ln[1]
    assert {"wrap", "ov0", "ov1", "ov2", "ov3", "line_cross", "first_line"} <= seen, seen
    assert not gv.verify_files(r.files)


def test_layout_refuses_a_multiple_of_16_and_a_table_without_overlap_reach(tiny_db):
    db = tiny_db({i: (i, 1) for i in range(0, 3000, 7)}, 3008, name="m16")  # capacity % 16 == 0
    with pytest.raises(gv.GenerationError, match="multiple of 16"):
        gv.plan_layout_db(gv.Bundle("m16", Path(db.path), db, [], {}))
    db2 = tiny_db({i: (i, 1) for i in range(0, 2000, 40)}, 2003, name="sparse")  # no run reaches any boundary
    with pytest.raises(gv.GenerationError, match="no home cell whose probe reaches"):
        gv.plan_layout_db(gv.Bundle("sparse", Path(db2.path), db2, [], {}))


def test_paired_set_has_the_border_and_ambiguity_cases(prov):
    h = load_cases(prov / "paired")
    assert len(h["cases"]) >= 60 and all(c["paired"] for c in h["cases"])
    ids = {c["id"]: c for c in h["cases"]}
    # record_id is mate 1's header word as read; the printed id (TrimPairInfo) is in the oracle line
    assert [ids[f"pair_id_0{i}"]["record_id"] for i in range(5)] == ["x/1", "noslash", "/1", "ab/1", "y/3"]
    assert all(any(t == ["|", 1] for t in c["expected"]["trace"]) for c in h["cases"])


def test_real_set_selection_and_counts(prov):
    h = load_cases(prov / "real")
    assert len(h["cases"]) >= 300
    why = [c["note"].split(": ")[-1] for c in h["cases"]]
    assert why.count("random") == 200
    assert {w for w in why if w != "random"} == {"longest_probe", "most_distinct", "unclassified_by_hit_groups"}
    assert sum(w != "random" for w in why) == 100
    opts = json.loads((prov / "real/db/opts.json").read_text())
    assert opts["nodes"] in ("all", "needed")


# ---------------------------------------------------------------------------- sparse and sufficient

def test_sparse_images_reproduce_every_expected_field(prov):
    for name in gv.SETS:
        assert gv.replay_set(prov / name) == [], name


def test_a_lookup_that_leaves_the_stored_lines_raises(prov, tmp_path):
    d = tmp_path / "s"
    shutil.copytree(prov / "layout", d)
    img = d / "db/image_c0.hex"
    lines = img.read_text().split("\n")
    img.write_text("\n".join(lines[2:]))  # drop the first stored line of channel 0
    errs = gv.replay_set(d)
    assert errs and any("not stored" in e or "outside" in e for e in errs)
    sdb = gv.SparseDb(d / "db")
    with pytest.raises(gv.MissingLine):
        sdb.read_cell(0, 10 ** 6)


def test_replay_detects_a_changed_cell(prov, tmp_path):
    d = tmp_path / "s"
    shutil.copytree(prov / "synth", d)
    img = d / "db/image_c1.hex"
    lines = img.read_text().split("\n")
    digits = lines[1]
    lines[1] = ("0" if digits[:1] != "0" else "f") + digits[1:]
    img.write_text("\n".join(lines))
    # the first cell of the first stored line of channel 1 may not be read by any case; flip every cell
    lines2 = img.read_text().split("\n")
    for k in range(1, len(lines2), 2):
        if lines2[k]:
            lines2[k] = "".join("0" if (i // 8) % 2 else ch for i, ch in enumerate(lines2[k]))
    img.write_text("\n".join(lines2))
    assert gv.replay_set(d)


def test_size_limits_are_enforced(src, monkeypatch, tmp_path):
    plan = gv.plan_paired(src)
    monkeypatch.setattr(gv, "IMAGE_LIMIT", 2000)
    with pytest.raises(gv.GenerationError, match="image limit"):
        gv.realize(plan, provisional=True)
    monkeypatch.setattr(gv, "IMAGE_LIMIT", 1 << 20)
    args = ["--provisional", "--sets", "paired", "--synth-dir", str(src.synth_dir)]
    monkeypatch.setattr(gv, "MIN_CASES", {**gv.MIN_CASES, "paired": 10 ** 6})
    assert gv.main(args + ["--out", str(tmp_path / "x")]) == 1  # too few cases: refused, nothing written
    assert not (tmp_path / "x" / "paired").exists()
    monkeypatch.setattr(gv, "MIN_CASES", {**gv.MIN_CASES, "paired": 60})
    monkeypatch.setattr(gv, "TOTAL_LIMIT", 100)
    assert gv.main(args + ["--out", str(tmp_path / "y")]) == 1
    assert not (tmp_path / "y").exists(), "an over-limit set must not be left behind (nothing written)"


# ----------------------------------------------------------------------------------- oracle refusals

def test_generation_refused_without_the_oracle(src, tmp_path, monkeypatch, capsys):
    use_oracle(monkeypatch, write_exe(tmp_path / "absent.sh", ABSENT_TEXT))
    code, out = gen_into(tmp_path, src, ["paired"], monkeypatch, provisional=False)
    assert code == 3
    assert "ORACLE ABSENT" in capsys.readouterr().out
    assert not out.exists()


def fake_committed(tmp_path, monkeypatch):
    """A temporary stand-in for tb/vectors: the guards are tested against it, never against the real directory."""
    vec = tmp_path / "tbvec"
    vec.mkdir()
    monkeypatch.setattr(gv, "COMMITTED_DIR", vec)
    return vec


def tree_snapshot(root):
    return sorted((str(p.relative_to(root)), p.read_bytes()) for p in Path(root).rglob("*") if p.is_file())


def test_provisional_refuses_a_target_under_tb_vectors(src, tmp_path, monkeypatch, capsys):
    vec = fake_committed(tmp_path, monkeypatch)
    code = gv.main(["--provisional", "--out", str(vec / "paired_x"), "--sets", "paired"])
    assert code == 2 and "refuses" in capsys.readouterr().err
    assert gv.main(["--provisional", "--out", str(vec), "--sets", "paired"]) == 2
    assert list(vec.iterdir()) == []


def test_stand_in_oracle_cannot_write_into_tb_vectors(src, tmp_path, monkeypatch, capsys):
    vec = fake_committed(tmp_path, monkeypatch)
    use_oracle(monkeypatch, model_oracle(tmp_path))
    assert gv.main(["--out", str(vec), "--sets", "paired", "--synth-dir", str(src.synth_dir)]) == 2
    assert "refusing to write" in capsys.readouterr().err
    assert list(vec.iterdir()) == []


def test_a_stand_in_that_claims_to_be_kraken2_still_cannot_write_into_tb_vectors(src, tmp_path, monkeypatch, capsys):
    """KM_ORACLE_SH exists for the tests: tb/vectors needs the real sw/oracle.sh, whatever the check line says.
    The liar DELEGATES its runs to the model stub, so without the guard it would write the set: the snapshot
    assertion can fail."""
    vec = fake_committed(tmp_path, monkeypatch)
    real = model_oracle(tmp_path, claim=True)
    use_oracle(monkeypatch, real)  # its check line starts 'ORACLE kraken2 ' and its runs work
    before = tree_snapshot(vec)
    assert gv.main(["--out", str(vec), "--sets", "paired", "--synth-dir", str(src.synth_dir)]) == 2
    assert "needs the real sw/oracle.sh" in capsys.readouterr().err
    assert tree_snapshot(vec) == before == []
    monkeypatch.setenv("KM_ORACLE_SH", str(real))
    assert gv.real_oracle_installed() is False


@pytest.fixture(autouse=True, scope="module")
def real_tb_vectors_is_never_written():
    """After this module the real tb/vectors is byte-identical to before it (a regression of any guard that made a
    test write there is caught, though a concurrent generation by another process would also trip it)."""
    before = tree_snapshot(COMMITTED) if COMMITTED.is_dir() else []
    yield
    assert (tree_snapshot(COMMITTED) if COMMITTED.is_dir() else []) == before, "a test changed the real tb/vectors"


def test_oracle_lines_are_stored_and_compared(src, tmp_path, monkeypatch):
    code, out = gen_into(tmp_path, src, ["paired", "edge"], monkeypatch, provisional=False,
                         oracle=model_oracle(tmp_path))
    assert code == 0
    for name in ("paired", "edge"):
        h = load_cases(out / name)
        assert h["oracle"] == "ORACLE stub-model 0"
        assert all(c["expected"]["oracle_line"] for c in h["cases"])
        assert gv.replay_set(out / name) == []
    # the mixed edge set: one oracle run per (database, mode)
    p = {c["id"]: c for c in load_cases(out / "paired")["cases"]}
    printed = [p[f"pair_id_0{i}"]["expected"]["oracle_line"].split("\t")[1] for i in range(6)]
    assert printed == ["x", "noslash", "/1", "ab", "y/3", "long_read_name_with_underscores"]  # TrimPairInfo
    e = {c["id"]: c for c in load_cases(out / "edge")["cases"]}
    assert e["pe_both_empty"]["expected"]["oracle_line"].split("\t")[3] == "0|0"
    assert e["escalated" if "escalated" in e else "distinct_9_escalated"]["expected"]["oracle_line"].startswith("C\t")


def test_a_differing_oracle_line_stops_generation_naming_the_case(src, tmp_path, monkeypatch):
    use_oracle(monkeypatch, model_oracle(tmp_path, tamper=True))
    with pytest.raises(gv.GenerationError, match="differs from the oracle's"):
        gv.realize(gv.plan_paired(src), provisional=False)


# ------------------------------------------------------------------------------------------ --check

def test_check_passes_on_a_provisional_set_and_says_so(prov, src, capsys):
    code = gv.main(["--check", "--out", str(prov), "--sets", "synth,edge,layout,paired,real",
                    "--synth-dir", str(src.synth_dir), "--real-db", str(src.real_db),
                    "--reads-dir", str(src.reads_dir), "--stats-dir", str(src.stats_dir)])
    out = capsys.readouterr().out
    assert code == 0 and out.startswith("VECTORS OK (") and "PROVISIONAL" in out


def test_check_detects_drift(prov, src, tmp_path, capsys):
    root = tmp_path / "vec"
    shutil.copytree(prov / "paired", root / "paired")
    f = root / "paired" / "cases.json"
    data = bytearray(f.read_bytes())
    i = data.index(b'"paired"') + 3
    data[i] ^= 0x01  # one byte
    f.write_bytes(bytes(data))
    args = ["--check", "--out", str(root), "--sets", "paired", "--synth-dir", str(src.synth_dir)]
    code = gv.main(args)
    out = capsys.readouterr().out
    assert code == 1 and "DRIFT" in out and "paired/cases.json" in out


def test_only_the_oracle_line_of_cases_json_may_differ():
    """Another host's Kraken 2 has another path and sha256; anything else that differs is drift."""
    old = b'{"set":"x","oracle":"ORACLE kraken2 /a/classify 11","cases":[{"id":1}]}'
    assert gv.same_cases(old, old.replace(b"/a/classify 11", b"/b/classify 22"))
    assert not gv.same_cases(old, old.replace(b'"id":1', b'"id":2')) and not gv.same_cases(old, old.replace(b'"x"', b'"y"')) and not gv.same_cases(old, None)


def test_check_detects_a_changed_regeneration(prov, src, tmp_path, capsys):
    """A set whose files and MANIFEST agree but which the databases no longer reproduce is drift too."""
    root = tmp_path / "vec"
    shutil.copytree(prov / "paired", root / "paired")
    f = root / "paired" / "db" / "opts.json"
    f.write_text(f.read_text().replace('"size":', '"size":1,"zz":'))
    (root / "paired" / "MANIFEST.sha256").write_text(gv.manifest_text(
        {str(p.relative_to(root / "paired")): p.read_bytes() for p in (root / "paired").rglob("*")
         if p.is_file() and p.name != "MANIFEST.sha256"}))
    code = gv.main(["--check", "--out", str(root), "--sets", "paired", "--synth-dir", str(src.synth_dir)])
    out = capsys.readouterr().out
    assert code == 1 and "DRIFT" in out and "paired/db/opts.json" in out and "regeneration differs" in out


def test_check_without_oracle_verifies_manifest_and_replay_and_skips_regeneration(src, tmp_path, monkeypatch, capsys):
    code, out = gen_into(tmp_path, src, ["paired"], monkeypatch, provisional=False, oracle=model_oracle(tmp_path))
    assert code == 0
    use_oracle(monkeypatch, write_exe(tmp_path / "absent.sh", ABSENT_TEXT))
    capsys.readouterr()
    args = ["--check", "--out", str(out), "--sets", "paired", "--synth-dir", str(src.synth_dir)]
    assert gv.main(args) == 0
    msg = capsys.readouterr().out
    assert msg.startswith("VECTORS PARTIAL (") and "regeneration skipped: oracle absent" in msg
    # still a real check: a changed stored oracle line is found by the replay
    f = out / "paired" / "cases.json"
    f.write_text(f.read_text().replace('"oracle_line":"', '"oracle_line":"X', 1))
    (out / "paired" / "MANIFEST.sha256").write_text(gv.manifest_text(
        {str(p.relative_to(out / "paired")): p.read_bytes() for p in (out / "paired").rglob("*")
         if p.is_file() and p.name != "MANIFEST.sha256"}))
    assert gv.main(args) == 1
    assert "oracle_line differs" in capsys.readouterr().out


def test_check_fails_on_a_provisional_set_inside_tb_vectors(prov, monkeypatch, capsys):
    monkeypatch.setattr(gv, "COMMITTED_DIR", prov)  # pretend the provisional sets were put in tb/vectors
    assert gv.main(["--check", "--out", str(prov), "--sets", "paired"]) == 1
    assert "provisional set" in capsys.readouterr().out


def test_check_names_a_regeneration_failure_and_a_missing_taxonomy_node(prov, src, tmp_path, capsys):
    root = tmp_path / "vec"
    shutil.copytree(prov / "paired", root / "paired")
    # regeneration failure: the synthetic database is not there -> a DRIFT line, not a traceback
    code = gv.main(["--check", "--out", str(root), "--sets", "paired", "--synth-dir", str(tmp_path / "nowhere")])
    out = capsys.readouterr().out
    assert code == 1 and "regeneration failed" in out
    # a taxonomy node missing from taxonomy.hex is a named replay error
    d = tmp_path / "s"
    shutil.copytree(prov / "synth", d)
    tx = d / "db" / "taxonomy.hex"
    tx.write_text("".join(tx.read_text().splitlines(True)[:3]))
    errs = gv.replay_set(d)
    assert errs and any("taxonomy node" in e for e in errs)


def test_rehash_recomputes_the_cached_sha256(tmp_path, monkeypatch):
    f = tmp_path / "big.bin"
    f.write_bytes(b"a" * 1024)
    monkeypatch.setattr(vecfmt, "CACHE_PATH", tmp_path / "cache.json")
    calls = []
    compute = lambda: calls.append(1) or "x" * len(calls)  # noqa: E731
    assert vecfmt.cached(f, "sha256", compute, threshold=10) == "x"
    assert vecfmt.cached(f, "sha256", compute, threshold=10) == "x" and len(calls) == 1  # cached
    monkeypatch.setattr(vecfmt, "REHASH", True)
    assert vecfmt.cached(f, "sha256", compute, threshold=10) == "xx" and len(calls) == 2


# ------------------------------------------------------ the committed sets (skipped until they exist)

def test_committed_tests_fail_not_skip_when_a_set_dir_exists_but_is_incomplete(tmp_path, monkeypatch):
    monkeypatch.setattr(sys.modules[__name__], "COMMITTED", tmp_path / "vectors")
    with pytest.raises(pytest.skip.Exception, match="vector sets not committed yet"):
        need_committed()  # no set directory: a skip with the stated reason
    (tmp_path / "vectors" / "synth").mkdir(parents=True)
    with pytest.raises(AssertionError, match="all of"):
        need_committed()  # one set only: a failure, not a skip


def test_sets_present_and_sizes():
    d = need_committed()
    total = 0
    for name in gv.SETS:
        h = json.loads((d / name / "cases.json").read_text())
        assert len(h["cases"]) >= gv.MIN_CASES[name], name
        for img in (d / name).glob("*/image_c*.hex"):
            assert img.stat().st_size <= 1 << 20, img
        total += gv.tree_size(d / name)
    assert total <= 20 << 20


def test_manifest_covers_every_file():
    d = need_committed()
    for name in gv.SETS:
        drift, _ = gv.check_set(d / name)
        assert drift == [], drift


def test_check_passes_on_committed_small_sets(capsys):
    """Light (standard suite, < 1 GB): the four sets that do not touch the 16 GB index, regenerated with the oracle.
    It prints PARTIAL, never the plain OK line (the full check is the main_index twin below)."""
    need_committed()
    code = gv.main(["--check", "--sets", "synth,edge,layout,paired"])
    out = capsys.readouterr().out
    assert code == 0 and out.startswith("VECTORS PARTIAL ("), out
    assert "VECTORS OK" not in out and "real" in out and "PROVISIONAL" not in out


@pytest.mark.main_index
def test_check_passes_on_committed(capsys):
    """The documented gate: all five sets, `real` regenerated through the 16 GB index (agentctl --mem 40G)."""
    need_committed()
    code = gv.main(["--check"])
    out = capsys.readouterr().out
    assert code == 0 and out.startswith("VECTORS OK (702 cases)"), out
    assert "PROVISIONAL" not in out and "PARTIAL" not in out


def test_every_case_equals_oracle_line():
    d = need_committed()
    for name in gv.SETS:
        h = json.loads((d / name / "cases.json").read_text())
        assert h["oracle"] and h["oracle"].startswith("ORACLE kraken2 "), name
        assert all(c["expected"]["oracle_line"] for c in h["cases"]), name
        assert gv.replay_set(d / name) == [], name  # replay compares the model's line with oracle_line


def test_real_images_are_sparse_and_sufficient():
    d = need_committed()
    real = d / "real"
    assert gv.replay_set(real) == []
    opts = json.loads((real / "db/opts.json").read_text())
    lay = json.loads((real / "db/layout.json").read_text())
    stored = sum(len(gv.SparseDb(real / "db").images[c]) for c in range(4))
    assert stored < lay["n_lines"] / 100, "the real images must be sparse"
    assert opts["capacity"] > 10 ** 9


@pytest.mark.main_index
def test_real_set_provisional_against_its_16_gb_index(tmp_path):
    """Opens data/index_ncbi22, 16 GB (run under agentctl --mem 40G, -m main_index): the real set generates, replays from
    its sparse images and stays inside the size limits."""
    src_main = gv.Sources()
    r = gv.realize(gv.plan_real(src_main), provisional=True)
    assert r.n_cases >= 300
    assert max(len(b) for k, b in r.files.items() if k.endswith(".hex") and "image" in k) <= gv.IMAGE_LIMIT


# ---------------------------------------------------------------- the split's hazards (ref/kmer/vecfmt.py)

def test_committed_dir_is_the_cores_tb_vectors():
    """Hazard 1: CORE is computed in one module under ref/kmer/; a wrong parents[] would point the tb/vectors
    refusals at another directory with every other test green."""
    assert gv.COMMITTED_DIR == vecfmt.CORE / "tb" / "vectors" == CORE / "tb" / "vectors"
    assert vecfmt.CORE == CORE and gv.CORE == CORE
    assert (vecfmt.CORE / "docs" / "arch.md").exists() and (vecfmt.CORE / "ref" / "gen_vectors.py").exists()
    assert vecfmt.CACHE_PATH.parent.parent == CORE / "data" or "KM_VECTORS_CACHE" in os.environ


def test_modules_under_ref_kmer_import_no_top_level_script():
    """Hazard 3: nothing in the package ref/kmer imports gen_synth_db / gen_vectors."""
    for f in (CORE / "ref" / "kmer").glob("*.py"):
        text = f.read_text()
        assert "import gen_" not in text and "from gen_" not in text, f


def test_replay_goes_through_the_patched_lookup(prov, monkeypatch):
    """Hazard 5: the sparse-and-sufficient replay is not vacuous: classify_fragment's lookup is the sparse one."""
    calls = []
    orig = vecfmt.sparse_lookup

    def counting(sdb, hc):
        calls.append(hc)
        return orig(sdb, hc)
    monkeypatch.setattr(vecfmt, "sparse_lookup", counting)
    assert vecfmt.replay_set(prov / "paired") == []
    n_expected = sum(len(c["expected"]["lookups"]) for c in load_cases(prov / "paired")["cases"])
    assert n_expected > 0 and len(calls) == n_expected


# ------------------------------------------------------------------- review round 1: what the rows assert

def test_every_edge_row_asserts_its_property():
    rows = gv.edge_rows(151)
    assert len(rows) >= 40 and len({r["id"] for r in rows}) == len(rows)
    for r in rows:
        assert r.get("expect") or r.get("expect_call") or r.get("printed_id"), r["id"]
    named = {r["id"]: r for r in rows}
    # the names that claim a relation or a count carry it
    assert named["revcomp_rev"]["relate"] == ["revcomp_fwd", "revcomp_equal"]
    assert named["homopolymer_T"]["relate"] == ["homopolymer_A", "same_minimizers"]
    assert named["path_score_beats_count"]["expect_counts"] and named["pe_same_minimizer_across_border"]["expect"]["border_same"]


def test_n_span_cases_follow_the_ambiguity_rule(prov):
    """The first non-ambiguous k-mer after an N span is a REPEAT (pair_nspan_repeat_*, repeat_across_n) or a new
    minimizer (pair_nspan_new_*, lookup_after_n): recomputed from the stored fragments, independent of the model."""
    for setname, want in (("paired", None), ("edge", None)):
        h = load_cases(prov / setname)
        sdb = gv.SparseDb(prov / setname / ("db" if setname == "paired" else "db_tiny"))
        for c in h["cases"]:
            tf = edge_cases.token_facts(sdb, gv.parse_fragment(c["fragment_hex"]))
            if c["id"].startswith("pair_nspan_repeat_") or c["id"] == "repeat_across_n":
                assert tf["ambig_repeat"] >= 1, c["id"]
            if c["id"].startswith("pair_nspan_new_") or c["id"] == "lookup_after_n":
                assert tf["ambig_new"] >= 1 and tf["ambig_repeat"] == 0, c["id"]
    assert sum(c["id"].startswith("pair_nspan_repeat_") for c in load_cases(prov / "paired")["cases"]) == 4
    assert sum(c["id"].startswith("pair_nspan_new_") for c in load_cases(prov / "paired")["cases"]) == 2


def test_relations_fail_when_the_property_does_not_hold(synth_root):
    from kmer.classify import Params, classify_fragment
    sdb = k2db.K2Db(str(synth_root / "tiny" / "db"))
    a, b = b"A" * 100, b"C" * 100
    ra, rb = classify_fragment(sdb, [a], Params()), classify_fragment(sdb, [b], Params())
    spec = gv.CaseSpec("x", "db", False, [], relate=("y", "same_minimizers"))
    with pytest.raises(gv.GenerationError, match="same_minimizers to y fails"):
        edge_cases.check_relation("same_minimizers", spec, sdb, [a], ra, [b], rb)
    with pytest.raises(gv.GenerationError, match="to y fails"):
        edge_cases.check_relation("revcomp_equal", spec, sdb, [a], ra, [b], rb)


def test_reader_must_return_what_the_case_means(prov, src, monkeypatch):
    """lone CR / CRLF / header rows state their intended sequences and ids; a mismatch stops generation."""
    h = {c["id"]: c for c in load_cases(prov / "edge")["cases"]}
    lone = h["lone_cr_first_line"]
    assert gv.parse_fragment(lone["fragment_hex"])[0][:1] == b"N" and lone["seq_lens"] == [81]
    assert h["header_with_tab"]["record_id"] == "header_with_tab"
    plan = gv.plan_edge(src)
    spec = next(c for c in plan.cases if c.id == "crlf_record")
    spec.intended = [b"ACGT"]
    with pytest.raises(gv.GenerationError, match="crlf_record.*intended"):
        gv.realize(plan, provisional=True)


def test_longest_real_read_length_is_derived_not_assumed(src, tmp_path):
    assert gv.longest_read_length(src) == 150
    with pytest.raises(gv.GenerationError, match="longest real read length is unknown"):
        gv.longest_read_length(gv.Sources(stats_dir=tmp_path / "a", reads_dir=tmp_path / "b"))


def test_opts_json_carries_both_toggle_masks(prov):
    o = json.loads((prov / "paired/db/opts.json").read_text())
    assert o["toggle_mask"] == "0xe37e28c4271b5a2d" and o["toggle_mask_scanner"] == "0x237e28c4271b5a2d"
    assert o["spaced_seed_mask"] == o["spaced_seed_mask_scanner"] == "0x3ffffffff3333333"
    c = load_cases(prov / "paired")["cases"][0]["expected"]
    assert "kmer_count" in c and "minimizer_count" not in c


# ------------------------------------------------------------------------------ re-review round (R1-R3)

def test_homopolymer_junction_asserts_the_shared_minimizer_and_a_control_fails(synth_root):
    """R1: A60+T60 has the same minimizer for its first (all A) and last (all T) k-mer; A60+C60 and A60+G60 pass
    the old repeats / dup thresholds but NOT first_last_same."""
    db = k2db.K2Db(str(synth_root / "tiny" / "db"))
    f = lambda seq: edge_cases.token_facts(db, [seq])  # noqa: E731
    at = f(b"A" * 60 + b"T" * 60)
    assert at["first_last_same"] == 1 and at["distinct_min"] <= 8
    for other in (b"C", b"G"):
        ctl = f(b"A" * 60 + other * 60)
        assert ctl["repeats_indep"] >= 50 and ctl["minimizer_dup"] >= 50  # the old facts would pass
        assert ctl["first_last_same"] == 0 and ctl["distinct_min"] > 8
    row = next(r for r in gv.edge_rows(151) if r["id"] == "homopolymer_A_then_T")
    assert row["expect"]["first_last_same"] == "==1"
    # the control through the generator's own check: a spec with the C control read raises
    from kmer.classify import Params, classify_fragment
    seq = b"A" * 60 + b"C" * 60
    spec = gv.CaseSpec("ctl", "db", False, [], expect=row["expect"])
    with pytest.raises(gv.GenerationError, match="first_last_same"):
        edge_cases.check_expect(spec, db, classify_fragment(db, [seq], Params()), None, [seq])


def test_repeat_rows_do_not_pass_for_an_unrelated_read(synth_root):
    """R1 sweep: the threshold-style facts of the repeat rows fail for a random genome read."""
    db = k2db.K2Db(str(synth_root / "tiny" / "db"))
    g = gsd.read_library(synth_root / "tiny" / "inputs" / "library.fna")
    rnd = list(g.values())[3][:160]
    tf = edge_cases.token_facts(db, [rnd])
    rows = {r["id"]: r for r in gv.edge_rows(151)}
    assert tf["minimizer_dup"] >= 80  # the old dinucleotide / trinucleotide threshold: passes for a random read
    for rid in ("dinucleotide_repeat", "trinucleotide_repeat", "tandem_genome_unit", "homopolymer_A_then_T"):
        ok = all(edge_cases.pred_ok(tf, {k: v}) for k, v in rows[rid]["expect"].items())
        assert not ok, rid


def test_write_set_failure_leaves_the_previous_set_intact(src, tmp_path, monkeypatch):
    code, out = gen_into(tmp_path, src, ["paired"], monkeypatch)
    d = out / "paired"
    before = {str(p.relative_to(d)): p.read_bytes() for p in d.rglob("*") if p.is_file()}
    r = gv.realize(gv.plan_paired(src), provisional=True)
    n = [0]
    orig = vecfmt._write_file

    def failing(path, data):
        n[0] += 1
        if n[0] == 4:
            raise OSError("injected")
        orig(path, data)
    monkeypatch.setattr(vecfmt, "_write_file", failing)
    with pytest.raises(OSError, match="injected"):
        vecfmt.write_set(r, out)
    after = {str(p.relative_to(d)): p.read_bytes() for p in d.rglob("*") if p.is_file()}
    assert after == before
    assert sorted(p.name for p in out.iterdir()) == ["paired"], "the temporary directory must be removed"


def test_generation_into_tb_vectors_is_all_or_nothing(src, tmp_path, monkeypatch, capsys):
    """R3: one failing set means nothing is written under the committed directory and exit 1 names the set."""
    vec = tmp_path / "vec"
    monkeypatch.setattr(gv, "COMMITTED_DIR", vec)
    monkeypatch.setattr(gv, "real_oracle_installed", lambda: True)
    use_oracle(monkeypatch, model_oracle(tmp_path, claim=True))
    monkeypatch.setattr(gv, "MIN_CASES", {**gv.MIN_CASES, "paired": 10 ** 6})
    args = ["--out", str(vec), "--sets", "synth,paired", "--synth-dir", str(src.synth_dir)]
    assert gv.main(args) == 1
    assert "failed: paired" in capsys.readouterr().err
    assert not vec.exists() or not any(vec.iterdir())
    # outside tb/vectors the sets that succeed are still written (documented in --help)
    assert gv.main(["--out", str(tmp_path / "other"), "--sets", "synth,paired", "--synth-dir",
                    str(src.synth_dir)]) == 1
    assert (tmp_path / "other" / "synth" / "MANIFEST.sha256").exists()


# ------------------------------------------------------------------------------------ K-20 (Part B phase 1)

def test_write_set_leftover_names_are_deterministic_and_refused(src, tmp_path, monkeypatch):
    code, out = gen_into(tmp_path, src, ["paired"], monkeypatch)
    r = gv.realize(gv.plan_paired(src), provisional=True)
    for name in (".paired.new", ".paired.old"):
        (out / name).mkdir()
        with pytest.raises(gv.GenerationError, match="leftover"):
            vecfmt.write_set(r, out)
        (out / name).rmdir()
    # a failing write removes its own temporary directory under the deterministic name
    orig = vecfmt._write_file
    seen = []

    def failing(path, data):
        seen.append(str(path))
        raise OSError("injected")
    monkeypatch.setattr(vecfmt, "_write_file", failing)
    with pytest.raises(OSError):
        vecfmt.write_set(r, out)
    assert ".paired.new" in seen[0] and not (out / ".paired.new").exists()
    monkeypatch.setattr(vecfmt, "_write_file", orig)
    vecfmt.write_set(r, out)  # and the next write works


def test_check_flags_any_dot_prefixed_leftover(prov, src, tmp_path, capsys):
    root = tmp_path / "vec"
    shutil.copytree(prov / "paired", root / "paired")
    (root / ".gitkeep").write_text("")
    assert vecfmt.leftovers(root) == []
    (root / ".paired.old").mkdir()
    (root / ".stray").write_text("x")
    assert sorted(vecfmt.leftovers(root)) == [".paired.old", ".stray"]
    code = gv.main(["--check", "--out", str(root), "--sets", "paired", "--synth-dir", str(src.synth_dir)])
    out = capsys.readouterr().out
    assert code == 1 and "leftover" in out and ".paired.old" in out


def test_no_dot_prefixed_leftover_under_tb_vectors():
    assert vecfmt.leftovers(COMMITTED) == []


def test_an_oserror_between_two_sets_is_reported_as_a_mixed_generation(src, tmp_path, monkeypatch, capsys):
    real = vecfmt.write_set
    n = [0]

    def second_fails(r, root):
        n[0] += 1
        if n[0] == 2:
            raise OSError("disk full (injected)")
        return real(r, root)
    monkeypatch.setattr(gv, "write_set", second_fails)
    code = gv.main(["--provisional", "--out", str(tmp_path / "o"), "--sets", "synth,paired",
                    "--synth-dir", str(src.synth_dir)])
    err = capsys.readouterr().err
    assert code == 1 and "MIXED GENERATION" in err and "written: synth" in err and "failed: paired" in err
    assert (tmp_path / "o" / "synth" / "MANIFEST.sha256").exists() and not (tmp_path / "o" / "paired").exists()


def test_empirical_bounds_are_stated_as_such():
    rows = {r["id"]: r for r in gv.edge_rows(151)}
    assert "empirical" in rows["homopolymer_A_then_T"]["note"] and "observed 6" in rows["homopolymer_A_then_T"]["note"]
    assert "empirical" in rows["tandem_genome_unit"]["note"] and "observed 13" in rows["tandem_genome_unit"]["note"]
    assert "derived" in rows["dinucleotide_repeat"]["note"] and "derived" in rows["trinucleotide_repeat"]["note"]


# --------------------------------------------------------------------------- Part B fix round 1 (K-25)

def check_args(root, src, *extra):
    return ["--check", "--out", str(root), "--synth-dir", str(src.synth_dir), "--real-db", str(src.real_db),
            "--reads-dir", str(src.reads_dir), "--stats-dir", str(src.stats_dir), *extra]


def full_copy(prov, tmp_path):
    root = tmp_path / "vec"
    shutil.copytree(prov, root)
    return root


def test_check_requires_exactly_the_five_sets_and_nothing_else(prov, src, tmp_path, capsys):
    root = full_copy(prov, tmp_path)
    assert gv.main(check_args(root, src)) == 0
    assert capsys.readouterr().out.startswith("VECTORS OK (")
    shutil.rmtree(root / "real")
    assert gv.main(check_args(root, src)) == 1
    out = capsys.readouterr().out  # read once: a second readouterr() is empty (parked V1)
    assert "VECTORS DRIFT" in out and "real/MANIFEST.sha256 (missing" in out, out
    root = full_copy(prov, tmp_path / "b")
    (root / "paired_old").mkdir()
    (root / "notes.txt").write_text("x")
    assert gv.main(check_args(root, src)) == 1
    out = capsys.readouterr().out
    assert "paired_old" in out and "notes.txt" in out


def test_check_accepts_the_format_readme_and_nothing_else_beside_the_sets(prov, src, tmp_path, capsys):
    """tb/vectors/README.md (the format reference for the RTL engineer, m3 of the final review) is the one file allowed
    beside the five sets; any other stray file still fails the check."""
    root = full_copy(prov, tmp_path)
    (root / "README.md").write_text("# format\n")
    assert gv.main(check_args(root, src)) == 0
    assert capsys.readouterr().out.startswith("VECTORS OK (")
    (root / "README.txt").write_text("x")
    assert gv.main(check_args(root, src)) == 1
    out = capsys.readouterr().out
    assert "README.txt (not one of the five sets" in out and "README.md" not in out, out


def test_committed_vectors_readme_exists_and_points_at_the_format():
    text = (COMMITTED / "README.md").read_text()
    assert "ref/kmer/vecfmt.py" in text and "MULTISET" in text and "lookup_home" in text


def test_a_subset_check_prints_partial_and_never_plain_ok(prov, src, capsys):
    code = gv.main(check_args(prov, src, "--sets", "synth,paired"))
    out = capsys.readouterr().out
    assert code == 0 and out.startswith("VECTORS PARTIAL (") and "synth,paired" in out
    assert "not checked: edge,layout,real" in out and "VECTORS OK" not in out


def test_headers_of_different_runs_are_drift(prov, src, tmp_path, capsys):
    root = full_copy(prov, tmp_path)
    f = root / "paired" / "cases.json"
    f.write_text(f.read_text().replace(gv.GENERATOR, "gen_vectors.py 0 (older)", 1))
    (root / "paired" / "MANIFEST.sha256").write_text(gv.manifest_text(
        {str(p.relative_to(root / "paired")): p.read_bytes() for p in (root / "paired").rglob("*")
         if p.is_file() and p.name != "MANIFEST.sha256"}))
    assert gv.main(check_args(root, src)) == 1
    assert "different runs" in capsys.readouterr().out


def test_opts_are_pinned_by_parsed_fields_not_raw_bytes(prov, src, synth_root, tmp_path, capsys):
    """I2: a rebuild changes the padding bytes of opts.k2d (33-39, 60-63) and must still verify; a changed field must not."""
    h = load_cases(prov / "paired")["db_sha256"]["db"]
    assert set(h) == {"hash.k2d", "taxo.k2d", "opts_fields_sha256"} and "opts.k2d" not in h
    copy = tmp_path / "synth"
    shutil.copytree(synth_root, copy)
    opts = copy / "small" / "db" / "opts.k2d"
    raw = bytearray(opts.read_bytes())
    for i in (33, 34, 39, 60, 63):
        raw[i] ^= 0x5A
    opts.write_bytes(bytes(raw))
    args = ["--check", "--out", str(prov), "--sets", "paired", "--synth-dir", str(copy)]
    assert gv.main(args) == 0, capsys.readouterr().out
    raw[40] ^= 0x01  # minimum_acceptable_hash_value
    opts.write_bytes(bytes(raw))
    assert gv.main(args) == 1
    assert "DRIFT" in capsys.readouterr().out
    assert vecfmt.opts_fields_digest(synth_root / "small" / "db" / "opts.k2d") == h["opts_fields_sha256"]


def test_leftovers_of_every_set_are_refused_before_the_first_write(src, tmp_path, monkeypatch, capsys):
    vec = fake_committed(tmp_path, monkeypatch)
    (vec / ".paired.new").mkdir()
    monkeypatch.setattr(gv, "real_oracle_installed", lambda: True)
    use_oracle(monkeypatch, model_oracle(tmp_path, claim=True))
    assert gv.main(["--out", str(vec), "--sets", "synth,paired", "--synth-dir", str(src.synth_dir)]) == 1
    err = capsys.readouterr().err
    assert "leftover" in err and "nothing written" in err
    assert not (vec / "synth").exists()


def test_layout_set_has_hits_in_the_overlap_regions(prov, synth_root):
    """m5: lookups that HIT a cell read from a channel's overlap lines (genome-derived, found by search)."""
    h = load_cases(prov / "layout")
    db = k2db.K2Db(str(synth_root / "small" / "db"))
    mask = (1 << db.value_bits) - 1
    sdb = gv.SparseDb(prov / "layout" / "db")
    lay = sdb.layout
    got = set()
    for c in h["cases"]:
        for first, ln in zip(c["expected"]["lookup_home"], c["expected"]["lookups"]):
            last = first + ln[2] - 1
            if int(db.cells[last % db.capacity]) & mask:
                got.update(x for x in gv.lookup_classes(lay, first, ln[2], db.capacity, 10 ** 9)
                           if x in ("ov0", "ov1", "ov2", "ov3", "wrap"))
    assert {"ov0", "ov1", "ov2"} <= got, got
    classes = h["build"]["hit_classes"]
    assert classes["ov0_hit"] >= 2 and classes["ov1_hit"] >= 2 and classes["ov2_hit"] >= 2
    assert "wrap_hit" in classes and "ov3_hit" in classes  # reported, 0 when no stored key sits there


def test_capped_has_a_multi_cell_probe_case(prov):
    h = {c["id"]: c for c in load_cases(prov / "edge")["cases"]}
    c = h["capped_multicell_probe"]
    assert max(x[2] for x in c["expected"]["lookups"]) >= 3
