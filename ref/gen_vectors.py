# SPDX-License-Identifier: Apache-2.0
"""The vector sets of the kmer core (Gate 0 Task 5): inputs, expected outputs and sparse DDR4 images for the Gate 1
RTL simulations, every case carrying the Kraken 2 oracle's own output line.

  kmpy ref/gen_vectors.py [--out tb/vectors] [--sets synth,edge,layout,paired,real] [--check] [--provisional]
                          [--synth-dir data/synth] [--real-db data/index_ncbi22/db] [--reads-dir data/reads]
                          [--stats-dir data/model_out/stats]

Exit status: 0 ok; 1 drift or a failed case/property; 2 usage; 3 ORACLE ABSENT.

NO VECTOR WITHOUT THE ORACLE. Generation into tb/vectors runs ``sw/oracle.sh run`` once per (database, single-end |
paired) over the set's reads and stores its line in ``oracle_line``; the model's line must equal it or generation
stops naming the case. When ``sw/oracle.sh check`` fails the generator prints ``ORACLE ABSENT: ...`` and exits 3.
``--provisional`` (development and tests only) writes ``"oracle": null`` / ``"oracle_line": null`` and REFUSES a
target under tb/vectors; ``--check`` says PROVISIONAL for such a set. A stand-in oracle (KM_ORACLE_SH, used by the
tests) is accepted anywhere except tb/vectors: only a check line starting ``ORACLE kraken2 `` may write there.

The formats of a set directory and of a case (cases.json) are documented in ref/kmer/vecfmt.py.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))

import gen_synth_db  # noqa: E402
from kmer import batch, k2db, layout, reads, vecfmt  # noqa: E402
from kmer.classify import Params, classify_fragment, output_line  # noqa: E402
from kmer.edge_cases import Recipes, check_expect, check_relation, edge_rows, facts, nspan_search  # noqa: E402
from kmer.vecfmt import (BASES, CORE, GenerationError, MIN_HIT_GROUPS, T_MAX, Realized, cached, cases_json,  # noqa: E402
                         db_files_text, expected_for, fasta_record, file_sha256, fragment_hex, jdump,
                         manifest_text, needed_nodes, patched_lookup, read_manifest, replay_set, revcomp,
                         sha256_bytes, touched_lines, tree_size, under, verify_files, write_set, check_set, leftovers,
                         SparseDb, MissingLine, parse_fragment)

GENERATOR = "gen_vectors.py 1 (format 1)"
ORACLE_SH = Path(os.environ.get("KM_ORACLE_SH", str(CORE / "sw" / "oracle.sh")))
COMMITTED_DIR = CORE / "tb" / "vectors"

IMAGE_LIMIT = 1 << 20
TOTAL_LIMIT = 20 << 20
LINE_MARGIN = 1  # lines stored either side of every touched line
SETS = ("synth", "edge", "layout", "paired", "real")
README = "README.md"  # tb/vectors/README.md: the format reference beside the sets (final review m3); part of no set
MIN_CASES = {"synth": 200, "edge": 40, "layout": 20, "paired": 60, "real": 300}
ABSENT_EXIT = 3
NOTE = ("call, classified, escalate and flags are the bounded CALL record (params.t_max); oracle_call and "
        "oracle_line are the oracle's unbounded vote: an escalated fragment has call 0 and its oracle_line "
        "still carries the oracle's call")


class OracleAbsent(RuntimeError):
    pass


# ----------------------------------------------------------------------------------------- the oracle

def oracle_check() -> tuple[int, str]:
    return vecfmt.oracle_check(ORACLE_SH)  # ORACLE_SH read at call time (the tests replace it)


def oracle_lines(db_dir: Path, files: list[Path], paired: bool, work: Path) -> list[str]:
    """One ``oracle.sh run`` (the kraken2 wrapper, --threads 1, --minimum-hit-groups 2 given explicitly) over the
    files; its output lines, in order, without the newline."""
    out = work / "oracle_out.txt"
    if out.exists():
        out.unlink()
    args = ["bash", str(ORACLE_SH), "run", "--", "--db", str(Path(db_dir).resolve()), "--threads", "1",
            "--minimum-hit-groups", str(MIN_HIT_GROUPS), "--output", str(out)]
    if paired:
        args.append("--paired")
    p = subprocess.run(args + [str(f) for f in files], capture_output=True)
    if p.returncode != 0:
        raise GenerationError(f"oracle run failed (exit {p.returncode}): {p.stderr.decode(errors='replace')[-2000:]}")
    # classify opens --output only after its first block (classify.cc:642-644): no file = no output
    data = out.read_bytes().decode("latin-1") if out.exists() else ""
    lines = data.split("\n")
    if lines and lines[-1] == "":
        lines.pop()
    return lines



# -------------------------------------------------------------------------- databases of a set / sources

@dataclass
class Sources:
    synth_dir: Path = field(default_factory=lambda: CORE / "data" / "synth")
    real_db: Path = field(default_factory=lambda: CORE / "data" / "index_ncbi22" / "db")
    reads_dir: Path = field(default_factory=lambda: CORE / "data" / "reads")
    stats_dir: Path = field(default_factory=lambda: CORE / "data" / "model_out" / "stats")


@dataclass
class Bundle:
    """A database of the synthetic family: the K2Db and the genomes it was built from."""
    name: str
    path: Path
    db: object
    genomes: list  # [(external taxid, sequence)] in library (= tree) order
    ext2int: dict

    def internal(self, ordinal: int) -> int:
        return self.ext2int[self.genomes[ordinal][0]]


def load_bundle(src: Sources, name: str) -> Bundle:
    base = Path(src.synth_dir) / name
    dbp = base / "db"
    if not (dbp / "hash.k2d").exists():
        raise GenerationError(f"database {name!r} not built: {dbp}/hash.k2d is missing "
                              f"(kmpy ref/gen_synth_db.py --name {name} --out {base})")
    db = k2db.K2Db(str(dbp))
    lib = gen_synth_db.read_library(base / "inputs" / "library.fna")
    ext = db.taxonomy.external_id
    e2i = {int(ext[i]): i for i in range(1, db.taxonomy.node_count)}
    return Bundle(name, dbp, db, list(lib.items()), e2i)


@dataclass
class CaseSpec:
    id: str
    db: str  # name of the database directory inside the set ("db" or "db_<name>")
    paired: bool
    fasta: list  # [bytes] or [bytes, bytes]: the raw FASTA text of each mate's record
    note: str = ""
    focus: tuple = ()
    expect: dict = field(default_factory=dict)  # property checks on the model's result, by name
    expect_call: object = None  # None, ["unclassified"], ["ord", O], ["lca", O1, O2, ...] (oracle call)
    bundle: str | None = None  # the synthetic bundle the expectations refer to (for ordinals)
    expect_counts: list = field(default_factory=list)  # [[ordinal, op, ordinal], ...] on the hit tally
    relate: tuple | None = None  # (other case id, kind): see edge_cases.check_relation
    intended: list | None = None  # the mates the reader must return (it sees what the case means)
    intended_id: str | None = None  # mate 1's id as the reader must return it
    printed_id: str | None = None  # column 2 of the oracle line


@dataclass
class SetPlan:
    name: str
    dbs: dict  # dirname -> Path of a Kraken database directory
    cases: list
    params: dict = field(default_factory=dict)  # recorded in cases.json "build"
    bundles: dict = field(default_factory=dict)  # dirname -> Bundle (for expectation checks)
    nodes_mode: str = "auto"




# --------------------------------------------------------------------------------------------- set plans

def make_fasta(spec_id: str, mates: list[bytes], ids: list[str] | None = None, **fmt) -> list:
    ids = ids or ([spec_id] if len(mates) == 1 else [f"{spec_id}/1", f"{spec_id}/2"])
    return [fasta_record(i, m, **fmt) for i, m in zip(ids, mates)]


def plan_synth(src: Sources) -> SetPlan:
    """>= 200 single-end reads simulated from the `small` genomes with seeded substitutions: 240 reads of
    75-250 bases, random strand, 2 % substitutions, a few N, 8 % random (unclassified) reads; against `small`."""
    b = load_bundle(src, "small")
    rng = np.random.default_rng([20261126, 11])
    cases = []
    n = 240
    for i in range(n):
        cid = f"synth_{i:04d}"
        if i % 12 == 11:  # random read: no genome
            L = int(rng.choice([100, 150]))
            seq = BASES[rng.integers(0, 4, size=L)].tobytes()
            note = "random read, no source genome"
        else:
            o = int(rng.integers(0, len(b.genomes)))
            g = b.genomes[o][1]
            L = int(rng.choice([75, 100, 150, 200, 250]))
            start = int(rng.integers(0, len(g) - L + 1))
            arr = bytearray(g[start:start + L])
            subs = rng.random(L) < 0.02
            for p in np.nonzero(subs)[0]:
                arr[p] = int(BASES[(b"ACGT".index(bytes([arr[p]])) + int(rng.integers(1, 4))) % 4])
            if rng.random() < 0.04:
                arr[int(rng.integers(0, L))] = ord("N")
            seq = bytes(arr)
            strand = "-" if rng.random() < 0.5 else "+"
            if strand == "-":
                seq = revcomp(seq)
            note = f"taxon {b.genomes[o][0]} (ordinal {o}) pos {start}+{L} strand {strand}, 2% subs"
        cases.append(CaseSpec(cid, "db", False, make_fasta(cid, [seq]), note=note))
    return SetPlan("synth", {"db": b.path}, cases, {"seed": [20261126, 11], "reads": n, "source": "small"},
                   {"db": b})


# Hand-specified cases: DATA. Each row: (id, database, mates (recipes), focus (Review Focus items), what it
# exercises, expect (model facts that must hold: they are CONSTRUCTED from the database and ASSERTED), call,
# format options). paired rows have two mates; "ids" overrides the record ids.

def longest_read_length(src: Sources) -> int:
    """The longest read of the real sets: the maximum of mate 1's length in Task 4's single-end statistics of the
    cuts when present, else the longest sequence line of the cuts' FASTQ files (every file read once)."""
    best = 0
    for cut, stem in CUTS.items():
        p = Path(src.stats_dir) / f"{stem}_se.npz"
        if p.exists():
            best = max(best, int(np.load(p)["bases"].max()))
            continue
        d = Path(src.reads_dir) / cut
        for m in (1, 2):
            f = d / f"{cut}_1000000_{m}.fastq"
            if f.exists():
                with open(f, "rb") as fh:
                    for i, line in enumerate(fh):
                        if i % 4 == 1:
                            best = max(best, len(line.rstrip(b"\r\n")))
    if best == 0:
        raise GenerationError(f"the longest real read length is unknown: no *_se.npz in {src.stats_dir} and no "
                              f"cut under {src.reads_dir}")
    return best


def plan_edge(src: Sources, longest: int | None = None) -> SetPlan:
    longest = longest_read_length(src) if longest is None else longest
    bundles = {"tiny": load_bundle(src, "tiny"), "capped": load_bundle(src, "capped")}
    rec = {n: Recipes(b, longest) for n, b in bundles.items()}
    cases = []
    for r in edge_rows(longest):
        name = r["db"]
        mates = [rec[name].seq(m) for m in r["mates"]]
        fmt = r.get("fmt", {})
        ids = r.get("ids")
        paired = r.get("paired", False)
        first_id = (ids[0] if ids else (f"{r['id']}/1" if paired else r["id"]))
        cases.append(CaseSpec(r["id"], f"db_{name}", paired,
                              make_fasta(r["id"], mates, ids, **fmt), note=r["note"], focus=tuple(r["focus"]),
                              expect=r.get("expect", {}), expect_call=r.get("expect_call"), bundle=name,
                              expect_counts=r.get("expect_counts", []),
                              relate=tuple(r["relate"]) if r.get("relate") else None, intended=mates,
                              intended_id=re.split(r"[ \t\n\v\f\r]", first_id)[0], printed_id=r.get("printed_id")))
    dbs = {f"db_{n}": b.path for n, b in bundles.items()}
    return SetPlan("edge", dbs, cases, {"rows": len(cases), "longest_real_read": longest},
                   {f"db_{n}": b for n, b in bundles.items()})


LAYOUT_QUOTA = [("wrap", 3), ("ov3", 2), ("ov0", 3), ("ov1", 3), ("ov2", 3), ("line_cross", 4),
                ("first_line", 4), ("long_probe", 2)]


def table_occupied(db) -> np.ndarray:
    if db.capacity > (1 << 27):
        raise GenerationError("the layout search reads the whole table: capacity too large")
    return (np.asarray(db.cells) & np.uint32((1 << db.value_bits) - 1)) != 0


def lookup_classes(lay: layout.Layout, first: int, probed: int, capacity: int, longest: int) -> list[str]:
    """Which layout classes one lookup (home cell `first`, `probed` cells read) belongs to."""
    out = []
    last = first + probed - 1  # extended index of the last cell read
    ch, local = lay.locate(first)
    c = lay.owner(first // 16)
    own_end = lay.own_range(c)[1]
    if last >= capacity:
        out.append("wrap")
    if last // 16 >= lay.n_lines:
        out.append("ov3")
    if c < 3 and last // 16 >= own_end:
        out.append(f"ov{c}")
    if last // 16 > first // 16 and last // 16 < own_end:
        out.append("line_cross")
    if local == 0:
        out.append("first_line")
    if probed >= longest:
        out.append("long_probe")
    return out


def plan_layout(src: Sources, db_name: str = "small", read_len: int = 120, chunk: int = 4000,
                max_chunks: int = 60) -> SetPlan:
    """>= 20 cases against `db_name` found by SEARCH over random reads: lookups that wrap at the capacity, that run
    into the overlap lines of each channel (0, 1, 2: the lines past its own range; 3: the lines at or beyond
    n_lines), that cross a line inside a slice, that start in line 0 of a channel, and the longest probes. The
    class counts of the table itself are checked first, so a table in which a class cannot occur fails at once
    (the load factor must be high enough that cells 16*L_{c+1} - 1 are occupied: an oracle-built `tiny` has
    load <= 0.2 and fails this)."""
    b = load_bundle(src, db_name)
    return plan_layout_db(b, read_len, chunk, max_chunks)


HIT_QUOTA = [("wrap_hit", 2), ("ov3_hit", 1), ("ov0_hit", 2), ("ov1_hit", 2), ("ov2_hit", 2)]


def layout_hit_cases(b: Bundle, lay: layout.Layout, read_len: int = 100, step: int = 20) -> dict[str, list]:
    """Genome-derived reads (windows of the library) with a lookup that HITS a stored cell read from a wrapped head
    line (wrap_hit: extended cell >= capacity), from the lines at or beyond n_lines (ov3_hit) or from the overlap
    lines of channel 0 / 1 / 2 (ov<c>_hit). All classes are reported, also when the table has no stored key there
    (the count is then 0: no minimizer of the library is displaced that far)."""
    db = b.db
    mask = np.uint32((1 << db.value_bits) - 1)
    have: dict[str, list] = {k: [] for k, _ in HIT_QUOTA}
    need = dict(HIT_QUOTA)
    seen = set()
    for _t, g in b.genomes:
        wins = [g[s:s + read_len] for s in range(0, max(1, len(g) - read_len + 1), step)]
        for i in range(0, len(wins), 4000):
            chunk = wins[i:i + 4000]
            out = batch.classify_batch(db, [[reads.Record("w", w)] for w in chunk], Params(t_max=T_MAX),
                                       want_results=True)
            for w, res in zip(chunk, out.results):
                if w in seen:
                    continue
                for first, probed in res.lines_touched:
                    last = first + probed - 1
                    if not int(db.cells[last % db.capacity]) & int(mask):
                        continue  # a miss
                    c = lay.owner(first // 16)
                    cls = None
                    if last >= db.capacity:
                        cls = "wrap_hit"
                    elif last // 16 >= lay.n_lines:
                        cls = "ov3_hit"
                    elif c < 3 and last // 16 >= lay.own_range(c)[1]:
                        cls = f"ov{c}_hit"
                    if cls and len(have[cls]) < need[cls]:
                        have[cls].append((w, (first, probed)))
                        seen.add(w)
                        break
    return have


def plan_layout_db(b: Bundle, read_len: int = 120, chunk: int = 4000, max_chunks: int = 60) -> SetPlan:
    db = b.db
    if db.capacity % 16 == 0:
        raise GenerationError(f"database {b.name}: capacity {db.capacity} is a multiple of 16: the layout set "
                              f"needs capacity % 16 != 0")
    occ = table_occupied(db)
    probed_max = gen_synth_db.max_probe_from(occ)
    max_run = int(probed_max.max()) - 1
    lay = layout.Layout(db.capacity, layout.ov_lines_for(max_run))
    table_classes = gen_synth_db.layout_classes(db.capacity, occ)
    missing = [k for k in ("wrap", "ov0", "ov1", "ov2", "ov3") if table_classes[k] == 0]
    if missing:
        raise GenerationError(f"database {b.name} has no home cell whose probe reaches {missing} "
                              f"(table class counts {table_classes}); choose another seed or a denser table")
    need = dict(LAYOUT_QUOTA)
    have: dict[str, list] = {k: [] for k in need}
    longest = int(np.percentile(probed_max, 99.9))
    rng = np.random.default_rng([20261126, 22])
    seen = set()
    for _ in range(max_chunks):
        seqs = [BASES[rng.integers(0, 4, size=read_len)].tobytes() for _ in range(chunk)]
        out = batch.classify_batch(db, [[reads.Record("r", s)] for s in seqs], Params(t_max=T_MAX), want_results=True)
        for s, res in zip(seqs, out.results):
            if s in seen:
                continue
            classes = {}
            for first, probed in res.lines_touched:
                for cl in lookup_classes(lay, first, probed, db.capacity, longest):
                    classes.setdefault(cl, (first, probed))
            for cl, hp in classes.items():
                if cl in need and len(have[cl]) < need[cl] and s not in seen:
                    have[cl].append((s, hp))
                    seen.add(s)
        if all(len(have[k]) >= need[k] for k in need):
            break
    short = {k: (len(have[k]), need[k]) for k in need if len(have[k]) < need[k]}
    if short:
        raise GenerationError(f"layout search did not find enough lookups for {short} (have, need) in "
                              f"{max_chunks * chunk} random reads of {read_len}; table classes {table_classes}")
    cases = []
    for cl in need:
        for i, (s, (first, probed)) in enumerate(have[cl]):
            cid = f"layout_{cl}_{i:02d}"
            cases.append(CaseSpec(cid, "db", False, make_fasta(cid, [s]),
                                  note=f"{cl}: home cell {first} reads {probed} cells (capacity {db.capacity}, "
                                       f"n_lines {lay.n_lines}, ov_lines {lay.ov_lines})", focus=(2,)))
    hit_have = layout_hit_cases(b, lay) if b.genomes else {}
    for cl, lst in hit_have.items():
        for i, (s, (first, probed)) in enumerate(lst):
            cid = f"layout_{cl}_{i:02d}"
            cases.append(CaseSpec(cid, "db", False, make_fasta(cid, [s]),
                                  note=f"{cl}: a genome-derived read whose lookup from home cell {first} reads "
                                       f"{probed} cells and HITS the last one, which lies past the channel's own "
                                       f"range or past the table end", focus=(2,)))
    return SetPlan("layout", {"db": b.path}, cases,
                   {"seed": [20261126, 22], "database": b.name, "read_len": read_len,
                    "table_classes": table_classes, "hit_classes": {k: len(v) for k, v in hit_have.items()}},
                   {"db": b})


def plan_paired(src: Sources) -> SetPlan:
    """>= 60 pairs against `small`: 44 simulated pairs (insert 150-450, reads 60-150, mate 2 reverse
    complemented, 1.5 % substitutions), 6 pairs with overlapping mates (mate 2 starts with mate 1's last k-mer:
    the same minimizer across the border), 6 with an N span in mate 1 (4 followed by a REPEAT, 2 by a new
    minimizer, found by search), 6 with the id forms of
    TrimPairInfo."""
    b = load_bundle(src, "small")
    rng = np.random.default_rng([20261126, 33])
    cases = []

    def sub(seq: bytes, rate: float) -> bytes:
        arr = bytearray(seq)
        for p in np.nonzero(rng.random(len(arr)) < rate)[0]:
            arr[p] = int(BASES[(b"ACGT".index(bytes([arr[p]])) + int(rng.integers(1, 4))) % 4])
        return bytes(arr)

    for i in range(44):
        o = int(rng.integers(0, len(b.genomes)))
        g = b.genomes[o][1]
        ins = int(rng.integers(150, 451))
        rl = int(rng.integers(60, 151))
        start = int(rng.integers(0, len(g) - ins + 1))
        frag = g[start:start + ins]
        m1 = sub(frag[:rl], 0.015)
        m2 = revcomp(sub(frag[-rl:], 0.015))
        if rng.random() < 0.5:
            m1, m2 = m2, m1
        cid = f"pair_{i:03d}"
        cases.append(CaseSpec(cid, "db", True, make_fasta(cid, [m1, m2]),
                              note=f"taxon {b.genomes[o][0]} insert {ins} reads {rl}", focus=(7,)))
    for i in range(6):  # mate 2 begins with mate 1's last k-mer
        o = int(rng.integers(0, len(b.genomes)))
        g = b.genomes[o][1]
        s = int(rng.integers(0, len(g) - 200))
        m1 = g[s:s + 80]
        m2 = g[s + 45:s + 45 + 80]  # the last 35 bases of m1 are the first 35 of m2
        cid = f"pair_shared_{i:02d}"
        cases.append(CaseSpec(cid, "db", True, make_fasta(cid, [m1, m2]),
                              note="mate 1's last k-mer is mate 2's first: same minimizer on both sides of the "
                                   "border, restarted cache", focus=(7,),
                              expect={"border": "==1", "border_same": "==1"}))
    for i in range(6):  # an N span in mate 1: 4 with a REPEAT right after it, 2 with a new minimizer (searched)
        o = int(rng.integers(0, len(b.genomes)))
        g = b.genomes[o][1]
        rep = i < 4
        m1 = nspan_search(b.db, g, rep, int(rng.integers(0, len(g))))
        m2 = g[:100]
        cid = f"pair_nspan_{'repeat' if rep else 'new'}_{i:02d}"
        cases.append(CaseSpec(
            cid, "db", True, make_fasta(cid, [m1, m2]), focus=(6, 7),
            note="the first k-mer after the N span of mate 1 is a REPEAT of the minimizer before it" if rep else
                 "the first k-mer after the N span of mate 1 has a new minimizer (a lookup, not a repeat)",
            expect={"ambig_repeat": ">=1"} if rep else {"ambig_new": ">=1", "ambig_repeat": "==0"}))
    id_forms = [("x/1", "x/2"), ("noslash", "noslash"), ("/1", "/2"), ("ab/1", "ab/2"), ("y/3", "y/4"),
                ("long_read_name_with_underscores/1", "long_read_name_with_underscores/2")]
    for i, ids in enumerate(id_forms):
        o = int(rng.integers(0, len(b.genomes)))
        g = b.genomes[o][1]
        s = int(rng.integers(0, len(g) - 300))
        cid = f"pair_id_{i:02d}"
        fa = [fasta_record(ids[0], g[s:s + 100]), fasta_record(ids[1], revcomp(g[s + 150:s + 250]))]
        printed = ids[0][:-2] if len(ids[0]) > 2 and ids[0][-2:] in ("/1", "/2") else ids[0]  # TrimPairInfo
        cases.append(CaseSpec(cid, "db", True, fa, note=f"ids {ids[0]!r} / {ids[1]!r}", focus=(7,),
                              intended_id=ids[0], printed_id=printed))
    return SetPlan("paired", {"db": b.path}, cases, {"seed": [20261126, 33], "source": "small"}, {"db": b})


REAL_RANDOM = 200
REAL_SELECTED = 100
REAL_SEED = [20261126, 44]
CUTS = {"hmp_mock": "hmp_mock_main", "zymo_mock": "zymo_mock_main"}  # reads dir name -> stats npz stem (paired)


def fastq_pairs(p1: Path, p2: Path, indices: list[int]) -> dict[int, tuple[bytes, bytes]]:
    """The pair at each (0-based) record index of two 4-line-per-record FASTQ files."""
    want = sorted(set(indices))
    out = {}
    with open(p1, "rb") as f1, open(p2, "rb") as f2:
        pos = 0
        for want_i in want:
            while pos <= want_i:
                r1 = [f1.readline() for _ in range(4)]
                r2 = [f2.readline() for _ in range(4)]
                if not r1[0] or not r2[0]:
                    raise GenerationError(f"{p1} / {p2}: fewer than {want_i + 1} records")
                if r1[0][:1] != b"@" or r1[2][:1] != b"+" or r2[0][:1] != b"@" or r2[2][:1] != b"+":
                    raise GenerationError(f"{p1} / {p2}: record {pos} is not a 4-line FASTQ record")
                pos += 1
            out[want_i] = (b"".join(r1), b"".join(r2))
    return out


def real_selection(stats: dict[str, dict], n_total: int, seed) -> dict[str, list]:
    """The 100 reads selected from the statistics, per cut: the longest probes, the most distinct taxa, and the
    unclassified-by-hit-groups (a hit tally but fewer than 2 hit groups). `stats[cut]` has the arrays."""
    rng = np.random.default_rng(seed)
    crit = [("longest_probe", n_total // 3 + (1 if n_total % 3 > 0 else 0)),
            ("most_distinct", n_total // 3 + (1 if n_total % 3 > 1 else 0)),
            ("unclassified_by_hit_groups", n_total // 3)]
    cuts = sorted(stats)
    chosen: dict[str, list] = {c: [] for c in cuts}
    used = {c: set() for c in cuts}
    for name, total in crit:
        for ci, c in enumerate(cuts):
            share = total // len(cuts) + (1 if ci < total % len(cuts) else 0)
            z = stats[c]
            if name == "longest_probe":
                order = np.lexsort((np.arange(len(z["max_probe"])), -z["max_probe"].astype(np.int64)))
            elif name == "most_distinct":
                order = np.lexsort((np.arange(len(z["distinct_taxa"])), -z["distinct_taxa"].astype(np.int64)))
            else:
                elig = np.nonzero((z["call"] == 0) & (z["distinct_taxa"] >= 1) & (z["hit_groups"] < MIN_HIT_GROUPS))[0]
                order = rng.permutation(elig)
            took = 0
            for i in order.tolist():
                if i in used[c]:
                    continue
                used[c].add(i)
                chosen[c].append((i, name))
                took += 1
                if took == share:
                    break
            if took < share:
                raise GenerationError(f"statistics of {c}: only {took} reads for {name}, need {share}")
    return chosen


def plan_real(src: Sources) -> SetPlan:
    """>= 300 real pairs against the index ncbi22 (ref/gen_ncbi_db.py): 200 drawn with a fixed seed from the 1,000,000-pair cuts and
    100 selected from Task 4's statistics (longest probes, most distinct taxa, unclassified-by-hit-groups). Those statistics are of the
    same pairs against Standard-16, which this set used until 2026-12-26: the pairs are the same, the reasons are that index's."""
    stats = {}
    for cut, stem in CUTS.items():
        p = Path(src.stats_dir) / f"{stem}.npz"
        if p.exists():
            z = np.load(p)
            stats[cut] = {k: z[k] for k in ("max_probe", "distinct_taxa", "call", "hit_groups")}
    if not stats:
        raise GenerationError(f"no statistics .npz of {sorted(CUTS.values())} in {src.stats_dir}")
    cuts = sorted(stats)
    rng = np.random.default_rng(REAL_SEED)
    selected = real_selection(stats, REAL_SELECTED, REAL_SEED + [1])
    picks: dict[str, dict[int, str]] = {c: {} for c in cuts}
    for c in cuts:
        for i, why in selected[c]:
            picks[c][i] = why
    for ci, c in enumerate(cuts):
        n = len(stats[c]["call"])
        share = REAL_RANDOM // len(cuts) + (1 if ci < REAL_RANDOM % len(cuts) else 0)
        got = 0
        for i in rng.permutation(n).tolist():
            if i not in picks[c]:
                picks[c][i] = "random"
                got += 1
                if got == share:
                    break
    cases = []
    for c in cuts:
        d = Path(src.reads_dir) / c
        pairs = fastq_pairs(d / f"{c}_1000000_1.fastq", d / f"{c}_1000000_2.fastq", list(picks[c]))
        for i in sorted(picks[c]):
            r1, r2 = pairs[i]
            cid = f"real_{c}_{i:06d}"
            cases.append(CaseSpec(cid, "db", True, [r1, r2], note=f"{c} pair {i}: {picks[c][i]}", focus=()))
    db = k2db.K2Db(str(src.real_db))
    b = Bundle("ncbi22", Path(src.real_db), db, [], {})
    return SetPlan("real", {"db": Path(src.real_db)}, cases,
                   {"seed": REAL_SEED, "random": REAL_RANDOM, "selected": REAL_SELECTED, "cuts": cuts,
                    "stats": [CUTS[c] + ".npz" for c in cuts]}, {"db": b}, nodes_mode="needed")


PLANNERS = {"synth": plan_synth, "edge": plan_edge, "layout": plan_layout, "paired": plan_paired, "real": plan_real}




def realize(plan: SetPlan, provisional: bool, work: Path | None = None) -> Realized:
    """Classify every case with the model, get the oracle's lines (unless provisional), cross-check, and build
    the set's file contents."""
    if not provisional:
        code, oracle_line = oracle_check()
        if code != 0:
            raise OracleAbsent(oracle_line if oracle_line.startswith("ORACLE ") else
                               f"ORACLE ABSENT: sw/oracle.sh check exit {code}: {oracle_line}")
    else:
        oracle_line = None
    own = work is None
    work = Path(tempfile.mkdtemp(prefix=f"vec_{plan.name}_")) if own else Path(work)
    try:
        return _realize(plan, provisional, oracle_line, work)
    finally:
        if own:
            shutil.rmtree(work, ignore_errors=True)


def _realize(plan: SetPlan, provisional: bool, oracle: str | None, work: Path) -> Realized:
    dbs = {name: k2db.K2Db(str(p)) for name, p in plan.dbs.items()}
    layouts, max_runs = {}, {}
    for name, db in dbs.items():
        mr = cached(plan.dbs[name] / "hash.k2d", "max_run", lambda db=db: layout.max_run(db))
        max_runs[name] = mr
        layouts[name] = layout.Layout(db.capacity, layout.ov_lines_for(mr))
    params = Params(minimum_hit_groups=MIN_HIT_GROUPS, t_max=T_MAX)
    # 1. the FASTA the oracle reads, read back through the model's reader
    groups: dict[tuple, list[int]] = {}
    for i, c in enumerate(plan.cases):
        groups.setdefault((c.db, c.paired), []).append(i)
    frags: dict[int, list] = {}
    oline: dict[int, str | None] = {i: None for i in range(len(plan.cases))}
    for (dbname, paired), idxs in sorted(groups.items()):
        tag = f"{dbname}_{'pe' if paired else 'se'}"
        paths = []
        for m in range(2 if paired else 1):
            p = work / f"{tag}_{m + 1}.fa"
            p.write_bytes(b"".join(plan.cases[i].fasta[m] for i in idxs))
            paths.append(p)
        got = list(reads.read_fragments([str(p) for p in paths], paired=paired))
        if len(got) != len(idxs):
            raise GenerationError(f"{tag}: the reader returned {len(got)} fragments for {len(idxs)} cases "
                                  f"(a record was dropped or merged)")
        for i, fr in zip(idxs, got):
            frags[i] = fr
        if not provisional:
            lines = oracle_lines(plan.dbs[dbname], paths, paired, work)
            if len(lines) != len(idxs):
                raise GenerationError(f"{tag}: the oracle printed {len(lines)} lines for {len(idxs)} cases")
            for i, ln in zip(idxs, lines):
                oline[i] = ln
    # 2. the model
    results, cases_out, need_lines, all_seqs = {}, [], {name: set() for name in dbs}, {}
    for i, spec in enumerate(plan.cases):
        db, lay = dbs[spec.db], layouts[spec.db]
        fr = frags[i]
        seqs = [m.seq for m in fr]
        res = classify_fragment(db, seqs, params)
        results[i] = res
        all_seqs[spec.id] = seqs
        if spec.intended is not None and seqs != spec.intended:
            raise GenerationError(f"case {spec.id}: the reader returns {[s[:40] for s in seqs]}..., not the "
                                  f"intended sequences {[s[:40] for s in spec.intended]}...")
        if spec.intended_id is not None and fr[0].id != spec.intended_id:
            raise GenerationError(f"case {spec.id}: the reader returns id {fr[0].id!r}, intended "
                                  f"{spec.intended_id!r}")
        check_expect(spec, db, res, plan.bundles.get(spec.db) if spec.bundle is not None else None, seqs)
        line = output_line(db, fr[0].id, [len(s) for s in seqs], res)
        if spec.printed_id is not None and line.split("\t")[1] != spec.printed_id:
            raise GenerationError(f"case {spec.id}: the printed id is {line.split(chr(9))[1]!r}, intended "
                                  f"{spec.printed_id!r}")
        if not provisional and line != oline[i]:
            raise GenerationError(f"case {spec.id}: the model's line differs from the oracle's\n  model : "
                                  f"{line!r}\n  oracle: {oline[i]!r}")
        need_lines[spec.db].update(touched_lines(res))
        case = {"id": spec.id, "db": spec.db, "paired": spec.paired, "record_id": fr[0].id, "note": spec.note,
                "focus": list(spec.focus), "fragment_hex": fragment_hex(seqs), "seq_lens": [len(s) for s in seqs],
                "expected": expected_for(lay, res, spec.paired, None if provisional else oline[i])}
        cases_out.append(case)
    by_id = {c.id: i for i, c in enumerate(plan.cases)}
    for i, spec in enumerate(plan.cases):
        if spec.relate is not None:
            other, kind = spec.relate
            if other not in by_id:
                raise GenerationError(f"case {spec.id}: related case {other} is not in the set")
            check_relation(kind, spec, dbs[spec.db], all_seqs[spec.id], results[i], all_seqs[other],
                           results[by_id[other]])
    # 3. the databases of the set
    files: dict[str, bytes] = {}
    db_sha = {}
    for name, db in dbs.items():
        lay = layouts[name]
        lines = set()
        for line in need_lines[name]:
            for ln in range(line - LINE_MARGIN, line + LINE_MARGIN + 1):
                if ln >= 0 and lay.holders(ln):
                    lines.add(ln)
        images = layout.sparse_image(db, lay, sorted(lines))
        use_nodes = plan.nodes_mode == "needed" or (plan.nodes_mode == "auto" and db.taxonomy.node_count > 4096)
        node_ids = needed_nodes(db, [results[i] for i, c in enumerate(plan.cases) if c.db == name]) \
            if use_nodes else None
        for rel, text in db_files_text(db, lay, max_runs[name], node_ids, images).items():
            files[f"{name}/{rel}"] = text.encode()
        db_sha[name] = {f: file_sha256(plan.dbs[name] / f) for f in ("hash.k2d", "taxo.k2d")}
        db_sha[name]["opts_fields_sha256"] = vecfmt.opts_fields_digest(plan.dbs[name] / "opts.k2d")
    header = {"set": plan.name, "numpy": np.__version__, "generator": GENERATOR, "oracle": oracle,
              "db_sha256": db_sha, "build": plan.params, "note": NOTE,
              "params": {"minimum_hit_groups": MIN_HIT_GROUPS, "t_max": T_MAX}}
    files["cases.json"] = cases_json(header, cases_out).encode()
    for rel, data in files.items():
        if re.fullmatch(r".*/image_c\d\.hex", rel) and len(data) > IMAGE_LIMIT:
            raise GenerationError(f"{plan.name}/{rel}: {len(data)} bytes exceeds the {IMAGE_LIMIT} byte image limit")
    r = Realized(plan.name, files, len(cases_out), oracle)
    errs = verify_files(files)
    if errs:
        raise GenerationError(f"{plan.name}: the sparse images do not reproduce the model: " + "; ".join(errs[:5]))
    return r




def real_oracle_installed() -> bool:
    """tb/vectors may only be written with the real sw/oracle.sh: no KM_ORACLE_SH override, no patched ORACLE_SH."""
    return "KM_ORACLE_SH" not in os.environ and Path(ORACLE_SH).resolve() == (CORE / "sw" / "oracle.sh").resolve()


def same_cases(committed: bytes, new: bytes | None) -> bool:
    """Equal but for the header's `oracle` line: it holds the path and the sha256 of this host's Kraken 2 build, which sw/oracle.sh has accepted."""
    if new is None:
        return False
    a, b = json.loads(committed), json.loads(new)
    a.pop("oracle", None), b.pop("oracle", None)
    return a == b


def run_check(root: Path, src: Sources, sets: list[str] | None = None) -> tuple[int, list[str]]:
    """--check. Full check (sets None or all five): the directory must hold EXACTLY the five sets (and .gitkeep, and
    README.md, the format reference of tb/vectors, which is part of no set),
    every set's files agree with its MANIFEST, the headers (generator, oracle, numpy) are those of one run, and each
    set is regenerated from the databases and compared file by file. With an explicit subset the sets named are
    checked the same way and the message is VECTORS PARTIAL naming what was not checked (never the plain OK line).
    Without the oracle a set that carries oracle lines is verified against its MANIFEST and replayed against its own
    sparse images and the regeneration is reported skipped. An oracle that sw/oracle.sh refuses for another reason (exit
    6, ORACLE MISMATCH / NOT PINNED, ruling K-21; exit 4, no classify) is a failure, never a skip. A provisional set inside
    tb/vectors is a failure."""
    drift, n_cases, prov, skipped, headers = [], 0, False, [], {}
    oracle = []  # sw/oracle.sh check, run once when a set needs it
    full = sets is None or sorted(sets) == sorted(SETS)
    drift += [f"{x} (a dot-prefixed leftover in {root}: an interrupted write or a stray)" for x in leftovers(root)]
    names = list(SETS) if full else list(sets)
    if full and Path(root).is_dir():
        drift += [f"{x} (not one of the five sets, in {root})" for x in sorted(
            p.name for p in Path(root).iterdir() if not p.name.startswith(".") and p.name not in SETS + (README,))]
    for name in names:
        d = Path(root) / name
        if not (d / "MANIFEST.sha256").exists():
            drift.append(f"{name}/MANIFEST.sha256 (missing: the set is not there)")
            continue
        dr, hdr = check_set(d)
        drift += dr
        if dr:
            continue
        headers[name] = (hdr.get("generator"), hdr.get("oracle"), hdr.get("numpy"))
        provisional = hdr.get("oracle") is None
        prov |= provisional
        if provisional and under(d, COMMITTED_DIR):
            drift.append(f"{name} (a provisional set, oracle null, inside tb/vectors)")
            continue
        if not provisional and not oracle:
            oracle.append(oracle_check())
        if not provisional and oracle[0][0] not in (0, ABSENT_EXIT):  # a refused oracle is not an absent one
            drift.append(f"{name} (the oracle is refused: sw/oracle.sh check exit {oracle[0][0]}: {oracle[0][1]})")
            continue
        if not provisional and oracle[0][0] != 0:  # absent: regeneration needs the oracle's lines
            errs = replay_set(d)
            drift += [f"{name}: {e}" for e in errs]
            n_cases += len(hdr["cases"])
            skipped.append(name)
            continue
        try:
            real = realize(PLANNERS[name](src), provisional)
        except OracleAbsent as e:
            return ABSENT_EXIT, [str(e)]
        except (GenerationError, FileNotFoundError, ValueError) as e:
            drift.append(f"{name} (regeneration failed: {e})")
            continue
        man = read_manifest(d)
        new = {p: sha256_bytes(b) for p, b in real.files.items()}
        for rel in sorted(set(man) | set(new)):
            if rel == "cases.json" and rel in man and same_cases((d / rel).read_bytes(), real.files.get(rel)):
                continue
            if man.get(rel) != new.get(rel):
                drift.append(f"{name}/{rel} (regeneration differs from the committed file)")
        n_cases += real.n_cases
    if len(set(headers.values())) > 1:
        drift.append(f"headers of different runs (generator, oracle, numpy): {headers}")
    if drift:
        return 1, [f"VECTORS DRIFT: {d}" for d in drift]
    tail = f" regeneration skipped: oracle absent ({','.join(skipped)}: MANIFEST and sparse-image replay verified)" \
        if skipped else ""
    prov_s = " PROVISIONAL: no oracle line" if prov else ""
    if full:
        return 0, [f"VECTORS OK ({n_cases} cases)" + prov_s + tail]
    rest = [s for s in SETS if s not in names]
    return 0, [f"VECTORS PARTIAL ({n_cases} cases; checked: {','.join(names)}; not checked: {','.join(rest)})" + prov_s + tail]


# ------------------------------------------------------------------------------------------------- main

def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", default=str(COMMITTED_DIR),
                    help="target; under tb/vectors generation is all-or-nothing (any failed set: nothing written, "
                         "exit 1); elsewhere (provisional or stand-in oracle) the sets that succeed are written")
    ap.add_argument("--sets", default=",".join(SETS))
    ap.add_argument("--check", action="store_true")
    ap.add_argument("--provisional", action="store_true",
                    help="no oracle: oracle / oracle_line are null; never into tb/vectors")
    ap.add_argument("--rehash", action="store_true",
                    help="recompute the sha256 of the 16 GB hash.k2d instead of using the (path, size, mtime) cache")
    ap.add_argument("--synth-dir", default=str(CORE / "data" / "synth"))
    ap.add_argument("--real-db", default=str(CORE / "data" / "index_ncbi22" / "db"))
    ap.add_argument("--reads-dir", default=str(CORE / "data" / "reads"))
    ap.add_argument("--stats-dir", default=str(CORE / "data" / "model_out" / "stats"))
    a = ap.parse_args(argv)
    src = Sources(Path(a.synth_dir), Path(a.real_db), Path(a.reads_dir), Path(a.stats_dir))
    out = Path(a.out)
    vecfmt.REHASH = a.rehash
    sets = [s for s in a.sets.split(",") if s]
    bad = [s for s in sets if s not in SETS]
    if bad:
        ap.error(f"unknown set {bad}")
    if a.check:
        code, msgs = run_check(out, src, None if sorted(sets) == sorted(SETS) else sets)
        print("\n".join(msgs))
        return code
    if a.provisional and under(out, COMMITTED_DIR):
        print(f"--provisional refuses a target under {COMMITTED_DIR}: a committed vector never lacks the "
              f"oracle's line", file=sys.stderr)
        return 2
    if not a.provisional:
        code, line = oracle_check()
        if code != 0:
            print(line if line.startswith("ORACLE ") else
                  f"ORACLE ABSENT: sw/oracle.sh check exit {code}: {line}")
            return code if code in (4, 6) else ABSENT_EXIT
        if under(out, COMMITTED_DIR) and not (line.startswith("ORACLE kraken2 ") and real_oracle_installed()):
            print(f"refusing to write {COMMITTED_DIR}: needs the real sw/oracle.sh (no KM_ORACLE_SH override) whose "
                  f"check line starts 'ORACLE kraken2 '; the oracle here says {line!r}", file=sys.stderr)
            return 2
    status = 0
    done, failed = [], []
    for name in sets:  # nothing is written until every set is built and the limits hold
        try:
            r = realize(PLANNERS[name](src), a.provisional)
        except OracleAbsent as e:
            print(e)
            return ABSENT_EXIT
        except GenerationError as e:
            print(f"{name}: {e}", file=sys.stderr)
            status = 1
            failed.append(name)
            continue
        if r.n_cases < MIN_CASES[name]:
            print(f"{name}: {r.n_cases} cases, the minimum is {MIN_CASES[name]}", file=sys.stderr)
            status = 1
            failed.append(name)
            continue
        done.append(r)
    if failed and under(out, COMMITTED_DIR):  # tb/vectors: all or nothing
        print(f"failed: {', '.join(failed)}: nothing written into {COMMITTED_DIR}", file=sys.stderr)
        return 1
    total = sum(sum(len(b) for b in r.files.values()) + len(manifest_text(r.files)) for r in done)
    if total > TOTAL_LIMIT:
        print(f"the sets total {total} bytes, over the {TOTAL_LIMIT} byte limit: nothing written", file=sys.stderr)
        return 1
    try:  # every requested set is checked for leftovers before the first write
        vecfmt.refuse_leftovers(out, [r.name for r in done])
    except GenerationError as e:
        print(f"{e}: nothing written", file=sys.stderr)
        return 1
    written = []
    for r in done:
        try:
            d = write_set(r, out)
        except (OSError, GenerationError) as e:
            rest = [x.name for x in done if x.name not in written and x.name != r.name]
            print(f"MIXED GENERATION: written: {', '.join(written) or 'none'}; failed: {r.name} ({e}); "
                  f"not written: {', '.join(rest) or 'none'}."
                  + (f" {out} now holds sets of different runs: fix the cause and generate all sets again"
                     if written else ""), file=sys.stderr)
            return 1
        written.append(r.name)
        print(f"{r.name}: {r.n_cases} cases, {tree_size(d)} bytes, MANIFEST sha256 "
              f"{sha256_bytes((d / 'MANIFEST.sha256').read_bytes())}")
    return status


if __name__ == "__main__":
    sys.exit(main())

