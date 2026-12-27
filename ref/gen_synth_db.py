# SPDX-License-Identifier: Apache-2.0
"""Small Kraken 2 databases from seeded synthetic genomes: the inputs (taxonomy + FASTA) are generated here, the
database is built by the oracle's own ``kraken2-build`` (never by this script), fully offline.

  kmpy ref/gen_synth_db.py --name tiny|small|capped [--seed S --taxa T --genome-len L --mutation M
                           --max-db-size BYTES --load-factor F] --out data/synth/NAME [--inputs-only] [--evidence DIR]

``--name`` selects the preset of PRESETS (seed, taxa, genome length, mutation rate, size cap); every option given
on the command line overrides it. The generation of the inputs needs no oracle, is deterministic (numpy
``default_rng``, numpy pinned in pyproject.toml) and is byte-identical for the same parameters (the sha256 of each
file goes to ``<out>/inputs/inputs.sha256``). The build goes only through ``sw/oracle.sh build``; when the oracle
is absent this script writes the inputs, prints ``ORACLE ABSENT: ...`` and exits 3 (nothing else is written); another
refusal of sw/oracle.sh (``ORACLE MISMATCH``, exit 6: the classify binary is not the pinned one, ruling K-21) is printed
and its exit code returned likewise. A build never writes over evidence: when ``<name>.build.log`` or ``<name>.k2d.sha256``
already exists in the --evidence directory (or in --out without it), or --out already holds db/ or db_rebuild/, the
script prints ``REFUSED: ...`` and exits 2 before calling the oracle (final fix wave, I3).
``--load-factor F`` is passed to the ``--build`` call only when given (default: the oracle's 0.7); a denser table needs
it, see evidence/gate0/synth_db/README.md.

Reproducibility of the build (controller's ruling K-19, a deviation from "the same *.k2d sha256"): the second build of
the same inputs must give the SAME raw sha256 for ``hash.k2d`` and ``taxo.k2d`` and the same PARSED FIELDS in
``opts.k2d`` (``kmer.k2db.read_opts``): ``build_db`` writes ``opts.k2d`` from an uninitialised stack struct
(build_db.cc:94-105), so its padding bytes (33-39, 60-63) may differ between identical builds. The raw sha256 of both
``opts.k2d`` are logged, with a line saying whether they happened to be equal.

Files written
  <out>/inputs/taxonomy/nodes.dmp, names.dmp   NCBI dump format; the tree has ``taxa`` nodes, root 1, depth >= 5
  <out>/inputs/library.fna                     ONE FASTA file, all genomes, headers ``>kraken:taxid|<id>``
  <out>/inputs/inputs.json, inputs.sha256      the parameters, and the sha256 of the three files above
  <out>/db/                                    the database (after the build): opts.k2d hash.k2d taxo.k2d + build files
  <out>/db_rebuild/                            a second build of the same inputs (removed after the comparison)

The library is ONE file because ``kraken2-build --add-to-library`` copies each file to a random temporary name
(scripts/add_to_library.sh:27,30, scripts/cp_into_tempfile.pl:32) and ``find`` lists the library in directory
order (scripts/build_kraken2_db.sh:34-36), so several files could be read in an order that changes between builds;
one file gives one fixed order and the second build of the same inputs gives the same ``*.k2d`` sha256.

Offline build: the exact command sequence (kraken2 2.17.2, commit 8c190b1b668825935dbf6dee5f969227dc8269bb; every
line below is a document read from that tag, none was executed)
  0. mkdir -p DB/taxonomy; cp nodes.dmp names.dmp DB/taxonomy/
        build_kraken2_db.sh:49-53 needs DB/taxonomy/ (and :55-59 DB/library/, made by step 1);
        build_db.cc:166-169 and taxonomy.cc:19-26 read exactly DB/taxonomy/nodes.dmp and DB/taxonomy/names.dmp
        (nodes: id, parent, rank = the first three "\\t|\\t" fields, taxonomy.cc:32-66, a line must end in "\\t|",
        taxonomy.cc:34-35; names: id, name, 4th field "scientific name", taxonomy.cc:94-108; root id 1,
        taxonomy.cc:67-68, 145). No merged.dmp, delnodes.dmp, gi or accession2taxid file is read.
  1. oracle.sh build -- --db DB --threads 1 --no-masking --add-to-library inputs/library.fna
        kraken2-build:199-200 -> add_to_library.sh: scan_fasta_file.pl writes "TAXID<TAB>seqid<TAB>taxid" for
        every header (add_to_library.sh:25-28, scan_fasta_file.pl:35-45; kraken2lib.pm:70-72 reads the taxid from
        a ``kraken:taxid|<digits>`` token), then the file is copied to DB/library/added/XXXXXXXXXX.fna
        (add_to_library.sh:30); with --no-masking KRAKEN2_MASK_LC is empty (kraken2-build:183) and
        mask_low_complexity.sh (dustmasker) is never called (add_to_library.sh:32).
  2. oracle.sh build -- --db DB --threads 1 --no-masking [--max-db-size BYTES] --build
        kraken2-build:205-206 -> build_kraken2_db.sh: seqid2taxid.map from the TAXID lines only (:67-96; the
        ACCNUM branch, :82-92 and the accession2taxid files, is not entered because the grep finds no ACCNUM
        line), estimate_capacity (:101; estimate_capacity.cc:185-203 counts the distinct minimizers whose hash has
        (hash & 1023) < 4, :94-99 estimate = (count + 1) * 1024 / 4), +8192 (:104), capacity = int(estimate / 0.7)
        (:105, load factor kraken2-build:34), --max-db-size becomes ``-M int(BYTES / 4)`` only when it is below
        capacity * 4 (:109-117; build_db.cc:77-84: min_clear_hash_value = (1 - M / capacity) * 2^64), then
        build_db (:134-138, deterministic unless --fast-build :123-126, build_db.cc:52). Defaults k 35, l 31, 7 spaces
        (kraken2-build:30-32, 132-134; seed template :342-349).
  Network: none of the scripts above downloads anything (download_taxonomy.sh, download_genomic_library.sh,
  standard_installation.sh and the special-database scripts are the ones that do; kraken2-build:289-300, 307-309,
  319-338). Tools the build needs besides the compiled ``estimate_capacity`` / ``build_db`` (libgomp): perl,
  bash, find, xargs, cat, grep, cut, mv. Not needed: rsync, wget, curl, dustmasker, segmasker.
  The environment is cleaned of every KRAKEN2_* variable before the call (kraken2-build:71-84 reads them as defaults).
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
from dataclasses import asdict, dataclass
from pathlib import Path
from types import SimpleNamespace

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))

from kmer import batch, k2db  # noqa: E402
from kmer.vecfmt import BASES, sha256_file  # noqa: E402
from kmer.vecfmt import oracle_check as vecfmt_oracle_check  # noqa: E402

GENERATOR = "gen_synth_db.py 1"
CORE = Path(__file__).resolve().parents[1]
ORACLE_SH = Path(os.environ.get("KM_ORACLE_SH", str(CORE / "sw" / "oracle.sh")))

# kraken2-build:34 --load-factor default; build_kraken2_db.sh:104-105
LOAD_FACTOR = 0.7
CAPACITY_PAD = 8192
# estimate_capacity.cc:28 RANGE_SECTIONS 1024, :31 DEFAULT_N 4: the sampled sections
RANGE_SECTIONS = 1024
RANGE_N = 4

MAX_DEPTH = 8
RANKS = ["no rank", "superkingdom", "phylum", "class", "order", "family", "genus", "species"]


@dataclass(frozen=True)
class SynthParams:
    name: str
    seed: int
    taxa: int
    genome_len: int
    mutation: float = 0.03
    max_db_size: int | None = None
    load_factor: float | None = None  # kraken2-build --load-factor; None = the oracle's default (0.7)

    def check(self) -> None:
        if self.taxa < 6:
            raise ValueError(f"taxa {self.taxa}: need at least 6 for a tree of depth >= 5")
        if self.genome_len < 200:
            raise ValueError(f"genome_len {self.genome_len}: need at least 200")
        if self.load_factor is not None and not 0 < self.load_factor <= 1:
            raise ValueError(f"load_factor {self.load_factor}: need 0 < f <= 1 (kraken2-build:169-173)")
        if not 0 < self.mutation < 0.5:
            raise ValueError(f"mutation {self.mutation}: need 0 < m < 0.5")


# The three databases of the plan (Task 5). Sizes were chosen with predict_build() (an exact replay of
# estimate_capacity and of the capacity arithmetic, see below); evidence/gate0/synth_db/README.md has the numbers.
# tiny: table <= 64 KiB; small: <= 1 MiB; capped: built with --max-db-size so that minimum_acceptable_hash != 0.
PRESETS = {
    "tiny": SynthParams("tiny", seed=101, taxa=14, genome_len=700, mutation=0.03),
    "small": SynthParams("small", seed=384, taxa=40, genome_len=12000, mutation=0.01),
    "capped": SynthParams("capped", seed=303, taxa=14, genome_len=700, mutation=0.03, max_db_size=18000),
}
TABLE_LIMITS = {"tiny": 64 * 1024, "small": 1024 * 1024, "capped": 64 * 1024}


# ----------------------------------------------------------------------------------------- the inputs

@dataclass(frozen=True)
class Node:
    taxid: int
    parent: int  # the root's parent is itself (NCBI dump format)
    rank: str
    name: str


def make_taxonomy(seed: int, taxa: int) -> list[Node]:
    """A seeded random tree of ``taxa`` nodes, root first, every parent before its children, depth >= 5.
    External ids are a seeded sample of 2..9999 (not in tree order), the root is 1."""
    rng = np.random.default_rng([seed, 1])
    ext = [int(x) for x in rng.choice(np.arange(2, 10000), size=taxa - 1, replace=False)]
    depth = [0]
    parent = [None]
    for i in range(1, 6):  # the spine: depth 5 is guaranteed
        parent.append(i - 1)
        depth.append(i)
    for i in range(6, taxa):
        cands = [j for j in range(i) if depth[j] < MAX_DEPTH - 1]
        p = cands[int(rng.integers(0, len(cands)))]
        parent.append(p)
        depth.append(depth[p] + 1)
    taxids = [1] + ext[:taxa - 1]
    return [Node(taxids[i], taxids[parent[i]] if parent[i] is not None else 1,
                 RANKS[min(depth[i], len(RANKS) - 1)], f"synth_{taxids[i]}") for i in range(taxa)]


def _mutate(rng: np.random.Generator, parent: np.ndarray, mutation: float) -> np.ndarray:
    n = len(parent)
    g = parent.copy()
    sub = rng.random(n) < mutation  # substitutions: always another base
    g[sub] = (g[sub] + rng.integers(1, 4, size=int(sub.sum()), dtype=np.uint8)) % 4
    events = int(rng.poisson(n * mutation / 10))  # indels of 1-3 bases, applied from the right
    pos = sorted((int(p) for p in rng.integers(0, n, size=events)), reverse=True)
    for p in pos:
        width = int(rng.integers(1, 4))
        if rng.random() < 0.5:
            g = np.concatenate([g[:p], rng.integers(0, 4, size=width, dtype=np.uint8), g[p:]])
        else:
            g = np.concatenate([g[:p], g[p + width:]])
    return g


def make_genomes(seed: int, nodes: list[Node], genome_len: int, mutation: float) -> dict[int, bytes]:
    """taxid -> genome. The root's is random; every other node's is its parent's with seeded substitutions and
    short indels, so k-mers are shared up the tree and unique to the nodes where a mutation arose."""
    rng = np.random.default_rng([seed, 2])
    codes: dict[int, np.ndarray] = {}
    for n in nodes:
        if n.taxid == 1:
            codes[n.taxid] = rng.integers(0, 4, size=genome_len, dtype=np.uint8)
        else:
            codes[n.taxid] = _mutate(rng, codes[n.parent], mutation)
    return {t: BASES[c].tobytes() for t, c in codes.items()}


def nodes_dmp(nodes: list[Node]) -> bytes:
    """NCBI nodes.dmp: taxonomy.cc:32-35 splits on "\\t|\\t" after dropping the trailing "\\t|"."""
    rows = []
    for n in nodes:
        fields = [str(n.taxid), str(n.parent), n.rank, "", "0", "0", "0", "0", "0", "0", "0", ""]
        rows.append("\t|\t".join(fields) + "\t|\n")
    return "".join(rows).encode()


def names_dmp(nodes: list[Node]) -> bytes:
    rows = ["\t|\t".join([str(n.taxid), n.name, "", "scientific name"]) + "\t|\n" for n in nodes]
    return "".join(rows).encode()


def library_fna(nodes: list[Node], genomes: dict[int, bytes]) -> bytes:
    out = []
    for n in nodes:
        g = genomes[n.taxid]
        out.append(f">kraken:taxid|{n.taxid}\n".encode())
        out.extend(g[i:i + 70] + b"\n" for i in range(0, len(g), 70))
    return b"".join(out)


def sha256_bytes(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def write_inputs(out_dir, p: SynthParams) -> dict:
    """Write <out>/inputs/{taxonomy/nodes.dmp, taxonomy/names.dmp, library.fna, inputs.json, inputs.sha256};
    returns {relative path: sha256}. Refuses to replace different existing inputs (never overwritten)."""
    p.check()
    out = Path(out_dir)
    nodes = make_taxonomy(p.seed, p.taxa)
    genomes = make_genomes(p.seed, nodes, p.genome_len, p.mutation)
    files = {
        "taxonomy/nodes.dmp": nodes_dmp(nodes),
        "taxonomy/names.dmp": names_dmp(nodes),
        "library.fna": library_fna(nodes, genomes),
    }
    inp = out / "inputs"
    for rel, data in files.items():
        dest = inp / rel
        if dest.exists() and dest.read_bytes() != data:
            raise FileExistsError(f"{dest} exists with other content: inputs are never overwritten")
    for rel, data in files.items():
        dest = inp / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(data)
    sums = {rel: sha256_bytes(data) for rel, data in sorted(files.items())}
    (inp / "inputs.sha256").write_text("".join(f"{s}  {rel}\n" for rel, s in sums.items()))
    meta = dict(asdict(p), generator=GENERATOR, numpy=np.__version__)
    (inp / "inputs.json").write_text(json.dumps(meta, sort_keys=True, indent=1) + "\n")
    return sums


def read_library(path) -> dict[int, bytes]:
    """taxid -> sequence, from a library.fna written by write_inputs (headers kraken:taxid|N)."""
    out: dict[int, list[bytes]] = {}
    cur = None
    for line in Path(path).read_bytes().split(b"\n"):
        if line.startswith(b">"):
            cur = int(line.split(b"|")[1].split()[0])
            out[cur] = []
        elif cur is not None and line:
            out[cur].append(line)
    return {t: b"".join(v) for t, v in out.items()}


# ----------------------------------------------------------------------------- what the build will produce

def scan_opts() -> SimpleNamespace:
    return SimpleNamespace(k=k2db.SUPPORTED_K, l=k2db.SUPPORTED_L, spaced_seed_mask=k2db.SUPPORTED_SPACED_SEED_MASK,
                           toggle_mask=k2db.SUPPORTED_TOGGLE_MASK, dna_db=True, revcom_version=1)


def genome_minimizers(genomes: dict[int, bytes]) -> dict[int, np.ndarray]:
    """taxid -> the distinct minimizers of its sequence (scanner of arch.md section 3; ambiguous k-mers dropped,
    build_db.h:204)."""
    opts = scan_opts()
    out = {}
    for t, g in genomes.items():
        _m, _p, mini, amb = batch.scan(opts, [g])
        out[t] = np.unique(mini[~amb])
    return out


@dataclass(frozen=True)
class BuildPlan:
    distinct: int  # all distinct minimizers (exact; the build does not know this number)
    sampled: int  # estimate_capacity's count: distinct minimizers with (hash & 1023) < 4
    estimate: int  # (sampled + 1) * 1024 / 4
    required_capacity: int  # int((estimate + 8192) / 0.7)
    capacity: int  # the table's capacity (== required_capacity unless --max-db-size caps it)
    min_hash: int  # minimum_acceptable_hash_value written to opts.k2d
    table_bytes: int  # hash.k2d size: 32 + 4 * capacity


def predict_build(per_taxon: dict[int, np.ndarray], max_db_size: int | None = None,
                  load_factor: float | None = None) -> BuildPlan:
    """The arithmetic of build_kraken2_db.sh:101-117 and build_db.cc:77-84, replayed on the genomes' minimizers.
    estimate_capacity counts, in 4 of 1024 hash sections, the distinct minimizers (a set per section), so the
    count is the number of distinct minimizers whose MurmurHash3 has (hash & 1023) < 4."""
    allm = np.unique(np.concatenate(list(per_taxon.values())))
    h = batch.murmur_hash3_np(allm)
    sampled = int(np.count_nonzero((h & np.uint64(RANGE_SECTIONS - 1)) < np.uint64(RANGE_N)))
    estimate = int((sampled + 1) * RANGE_SECTIONS * 1.0 / RANGE_N)  # estimate_capacity.cc:94-99
    required = int((estimate + CAPACITY_PAD) / (load_factor or LOAD_FACTOR))  # perl int(), build_kraken2_db.sh:105
    capacity, min_hash = required, 0
    if max_db_size is not None and max_db_size < required * 4:  # build_kraken2_db.sh:112-114
        capacity = int(max_db_size / 4)
        frac = capacity * 1.0 / required  # build_db.cc:79
        min_hash = int((1 - frac) * 2.0 ** 64)  # build_db.cc:82 ((1 - frac) * UINT64_MAX, a double)
    return BuildPlan(distinct=int(len(allm)), sampled=sampled, estimate=estimate, required_capacity=required,
                     capacity=capacity, min_hash=min_hash, table_bytes=k2db.HASH_HEADER_SIZE + 4 * capacity)


def plan_for(p: SynthParams) -> BuildPlan:
    nodes = make_taxonomy(p.seed, p.taxa)
    return predict_build(genome_minimizers(make_genomes(p.seed, nodes, p.genome_len, p.mutation)), p.max_db_size,
                         p.load_factor)



def bfs_taxonomy(nodes: list[Node]) -> dict[int, tuple[int, int]]:
    """Kraken's internal numbering (taxonomy.cc:142-174): breadth-first from the root, children in ascending
    external id; internal id -> (parent internal id, external id). Every node here carries a sequence, so
    every node is marked."""
    children: dict[int, list[int]] = {}
    for n in nodes:
        if n.taxid != 1:
            children.setdefault(n.parent, []).append(n.taxid)
    internal = {0: 0}
    out: dict[int, tuple[int, int]] = {}
    queue = [1]
    parent_of = {n.taxid: n.parent for n in nodes}
    nxt = 0
    while queue:
        ext = queue.pop(0)
        nxt += 1
        internal[ext] = nxt
        out[nxt] = (internal[parent_of[ext]] if ext != 1 else 0, ext)
        queue.extend(sorted(children.get(ext, [])))
    return out


@dataclass
class PyDb:
    """What the build would write, computed in Python (used by the tests' stand-in for the oracle's build and
    by the sizing / seed choice of the presets)."""
    cells: dict[int, tuple[int, int]]  # cell index -> (key, value), occupied cells only
    capacity: int
    key_bits: int
    value_bits: int
    taxonomy: dict[int, tuple[int, int]]
    min_hash: int
    plan: BuildPlan


def python_build(nodes: list[Node], genomes: dict[int, bytes], max_db_size: int | None = None,
                load_factor: float | None = None) -> PyDb:
    """Replay of build_kraken2_db.sh + build_db: capacity from predict_build, taxonomy numbered as taxonomy.cc,
    every non-skipped minimizer of every genome stored at the first free cell of its linear probe (compact_hash.h
    CompareAndSet), a key found on the way gets the LCA of its taxon and the new one. Only the SET of occupied
    cells is independent of the insertion order (linear probing). Which cell holds which key can depend on the
    order, and with it the taxon found at a cell when two compacted keys meet on one probe path (the stored taxon
    is then the LCA of both): such a collision (2^-26 .. 2^-28 per probe) is the one way the oracle's table could
    differ from this replay in content; the lookups of the vectors are taken from the oracle's table at Part B."""
    per = genome_minimizers(genomes)
    plan = predict_build(per, max_db_size, load_factor)
    taxo = bfs_taxonomy(nodes)
    ext2int = {e: i for i, (_p, e) in taxo.items()}
    vb = 1
    while (1 << vb) < len(taxo) + 1:  # build_db.cc:66-68: node_count includes node 0
        vb += 1
    kb = 32 - vb

    def lca(a: int, b: int) -> int:
        while a != b:
            if a > b:
                a = taxo[a][0]
            else:
                b = taxo[b][0]
        return a

    cap = plan.capacity
    cells: dict[int, tuple[int, int]] = {}
    for n in nodes:
        t = ext2int[n.taxid]
        mini = per[n.taxid]
        h = batch.murmur_hash3_np(mini)
        if plan.min_hash:
            h = h[h >= np.uint64(plan.min_hash)]  # build_db.h:206
        for hc in h.tolist():
            key = hc >> (64 - kb)
            idx = hc % cap
            while True:
                cur = cells.get(idx)
                if cur is None:
                    cells[idx] = (key, t)
                    break
                if cur[0] == key:
                    cells[idx] = (key, lca(cur[1], t))
                    break
                idx = (idx + 1) % cap
    return PyDb(cells, cap, kb, vb, taxo, plan.min_hash, plan)


def occupied_array(cells: dict[int, tuple[int, int]], capacity: int) -> np.ndarray:
    occ = np.zeros(capacity, dtype=bool)
    if cells:
        occ[np.fromiter(cells.keys(), dtype=np.int64, count=len(cells))] = True
    return occ


def max_probe_from(occ: np.ndarray) -> np.ndarray:
    """For every home cell, the cells a probe reads before it must stop: the run of occupied cells from there
    (cyclic) plus the empty cell that ends it."""
    cap = len(occ)
    if occ.all():
        return np.full(cap, cap, dtype=np.int64)
    out = np.zeros(cap, dtype=np.int64)
    nxt = 0
    # walk backwards twice around so the run that crosses the table end is right
    for i in range(2 * cap - 1, -1, -1):
        c = i % cap
        out[c] = 1 + (nxt if occ[c] else 0)
        nxt = out[c]
    return out


def layout_classes(capacity: int, occ: np.ndarray) -> dict[str, int]:
    """Home cells whose longest probe (a miss reads to the end of the run) enters each region the `layout`
    vector set needs: ``ov0``..``ov2`` = the overlap lines of channel 0..2 (extended line >= L_{c+1}), ``wrap`` =
    a read of the extended cell >= capacity (index wrap), ``ov3`` = a read of an extended line >= n_lines (channel
    3's overlap). Uses the same Layout as the vectors (ov_lines from the run length)."""
    from kmer.layout import CELLS_PER_LINE, Layout, ov_lines_for
    probed = max_probe_from(occ)
    run = int(probed.max()) - 1
    lay = Layout(capacity, ov_lines_for(run), strict=False)
    home = np.arange(capacity, dtype=np.int64)
    last = home + probed - 1  # extended index of the last cell read
    out = {"wrap": int(np.count_nonzero(last >= capacity)),
           "ov3": int(np.count_nonzero(last // CELLS_PER_LINE >= lay.n_lines))}
    for c in range(3):
        first, end = lay.own_range(c)
        mine = (home // CELLS_PER_LINE >= first) & (home // CELLS_PER_LINE < end)
        out[f"ov{c}"] = int(np.count_nonzero(mine & (last // CELLS_PER_LINE >= end)))
    return out


# --------------------------------------------------------------------------------------- the oracle build

ABSENT_EXIT = 3


def oracle_check(oracle_sh=None) -> tuple[int, str]:
    return vecfmt_oracle_check(oracle_sh or ORACLE_SH)


def build_commands(db: Path, library: Path, max_db_size: int | None,
                   load_factor: float | None = None) -> list[list[str]]:
    """The arguments of the two ``oracle.sh build --`` calls (docstring steps 1 and 2). --load-factor (kraken2-build:111,
    169-173, 187; build_kraken2_db.sh:105) is passed only when given: the default is the oracle's own 0.7."""
    base = ["--db", str(db), "--threads", "1", "--no-masking"]
    cap = ["--max-db-size", str(max_db_size)] if max_db_size is not None else []
    lf = ["--load-factor", str(load_factor)] if load_factor is not None else []
    return [base + ["--add-to-library", str(library)], base + cap + lf + ["--build"]]


def _clean_env() -> dict[str, str]:
    return {k: v for k, v in os.environ.items() if not k.startswith("KRAKEN2_")}


def k2d_sums(db: Path) -> dict[str, str]:
    return {f: sha256_file(db / f) for f in ("opts.k2d", "hash.k2d", "taxo.k2d")}


def build_one(out: Path, tag: str, p: SynthParams, oracle_sh, log) -> dict[str, str]:
    db = (out / tag).resolve()
    if db.exists():
        raise FileExistsError(f"{db} exists: a build output is never overwritten or reused")
    (db / "taxonomy").mkdir(parents=True)
    for f in ("nodes.dmp", "names.dmp"):
        shutil.copy2(out / "inputs" / "taxonomy" / f, db / "taxonomy" / f)
    for args in build_commands(db, (out / "inputs" / "library.fna").resolve(), p.max_db_size, p.load_factor):
        cmd = ["bash", str(oracle_sh), "build", "--"] + args
        log.write("$ " + " ".join(cmd) + "\n")
        log.flush()
        r = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, env=_clean_env())
        log.write(r.stdout + f"[exit {r.returncode}]\n")
        log.flush()
        if r.returncode != 0:
            raise RuntimeError(f"kraken2-build {' '.join(args[-2:])} exited {r.returncode}; see the build log")
    return k2d_sums(db)


def reproducible(db1: Path, db2: Path, sums1: dict, sums2: dict) -> tuple[bool, str]:
    """Ruling K-19: raw sha256 equal for hash.k2d and taxo.k2d; opts.k2d equal by PARSED FIELDS (build_db writes it
    from an uninitialised stack struct, build_db.cc:94-105: padding bytes 33-39 and 60-63 are indeterminate)."""
    for f in ("hash.k2d", "taxo.k2d"):
        if sums1[f] != sums2[f]:
            return False, f"{f} differs ({sums1[f][:12]} / {sums2[f][:12]})"
    o1, o2 = k2db.read_opts(str(db1 / "opts.k2d")), k2db.read_opts(str(db2 / "opts.k2d"))
    if o1 != o2:
        return False, f"opts.k2d fields differ ({o1} / {o2})"
    return True, ""


def build(out: Path, p: SynthParams, evidence: Path | None, oracle_sh=None) -> int:
    """0 on success; 2 when an output exists already; 3 when the oracle is absent (sw/oracle.sh's other refusals, e.g.
    6 = ORACLE MISMATCH, are passed through with their message); 1 on a failed or non-reproducible build."""
    oracle_sh = oracle_sh or ORACLE_SH
    log_path = (evidence or out) / f"{p.name}.build.log"
    sums_path = (evidence or out) / f"{p.name}.k2d.sha256"
    # evidence is created, never replaced (the compare_oracle.py rule; final fix wave, I3): an existing log, sha256 file
    # or database stops the build before the oracle is called and before anything is opened for writing
    for f in (log_path, sums_path, out / "db", out / "db_rebuild"):
        if f.exists():
            print(f"REFUSED: {f} exists: a build log, a .k2d.sha256 file or a database is never overwritten or reused; "
                  f"give a new --evidence directory (and a new --out)")
            return 2
    code, msg = oracle_check(oracle_sh)
    if code != 0:
        print(msg if msg.startswith("ORACLE ") else f"ORACLE ABSENT: sw/oracle.sh check exit {code}: {msg}")
        return code
    out.mkdir(parents=True, exist_ok=True)
    log_path.parent.mkdir(parents=True, exist_ok=True)
    plan = plan_for(p)
    with open(log_path, "x") as log:
        log.write(f"# {GENERATOR}; oracle: {msg}\n# params: {json.dumps(asdict(p), sort_keys=True)}\n")
        log.write(f"# predicted: {json.dumps(asdict(plan), sort_keys=True)}\n")
        a = build_one(out, "db", p, oracle_sh, log)
        b = build_one(out, "db_rebuild", p, oracle_sh, log)
        same, why = reproducible(out / "db", out / "db_rebuild", a, b)
        log.write(f"# second build of the same inputs: {'REPRODUCIBLE' if same else 'DIFFERENT: ' + why}\n")
        for f in a:
            log.write(f"# {f} first {a[f]} second {b[f]}\n")
        log.write(f"# opts.k2d raw sha256 {'equal' if a['opts.k2d'] == b['opts.k2d'] else 'NOT equal (padding bytes of an uninitialised struct)'}\n")
    print(f"{p.name}: build log {log_path}")
    if not same:
        print(f"{p.name}: BUILD NOT REPRODUCIBLE: {why}", file=sys.stderr)
        return 1
    shutil.rmtree(out / "db_rebuild")
    with open(sums_path, "x") as fh:  # "x": refused above, and never replaced if it appeared meanwhile
        fh.write("".join(f"{s}  {f}\n" for f, s in sorted(a.items())))
    db = k2db.K2Db(str(out / "db"))
    size = k2db.HASH_HEADER_SIZE + 4 * db.capacity
    print(f"{p.name}: capacity {db.capacity} (predicted {plan.capacity}), hash.k2d {size} B, "
          f"minimum_acceptable_hash {db.minimum_acceptable_hash} (predicted {plan.min_hash})")
    if (db.capacity, db.minimum_acceptable_hash) != (plan.capacity, plan.min_hash):
        print(f"{p.name}: WARNING the oracle's table differs from the replay of build_kraken2_db.sh", file=sys.stderr)
    else:  # linear probing: the SET of occupied cells does not depend on the insertion order
        nodes = make_taxonomy(p.seed, p.taxa)
        pred = occupied_array(python_build(nodes, make_genomes(p.seed, nodes, p.genome_len, p.mutation),
                                           p.max_db_size, p.load_factor).cells, plan.capacity)
        built = (np.asarray(db.cells) & np.uint32((1 << db.value_bits) - 1)) != 0
        same = bool(np.array_equal(pred, built))
        print(f"{p.name}: occupied cells predicted by the replay {int(pred.sum())}, built {int(built.sum())}, "
              f"{'IDENTICAL' if same else 'DIFFERENT'}; layout classes of the built table "
              f"{layout_classes(db.capacity, built)}")
        if not same:
            print(f"{p.name}: WARNING the occupied cells differ from the replay: the layout set may not find "
                  f"its probe classes", file=sys.stderr)
    limit = TABLE_LIMITS.get(p.name)
    if limit is not None and size > limit:
        print(f"{p.name}: hash.k2d is {size} B, over the {limit} B limit of this database", file=sys.stderr)
        return 1
    if p.max_db_size is not None and db.minimum_acceptable_hash == 0:
        print(f"{p.name}: --max-db-size {p.max_db_size} did not cap the table (minimum_acceptable_hash 0)",
              file=sys.stderr)
        return 1
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--name", required=True)
    ap.add_argument("--seed", type=int)
    ap.add_argument("--taxa", type=int)
    ap.add_argument("--genome-len", type=int)
    ap.add_argument("--mutation", type=float)
    ap.add_argument("--max-db-size", type=int)
    ap.add_argument("--load-factor", type=float, help="kraken2-build --load-factor (default: the oracle's 0.7)")
    ap.add_argument("--out", required=True)
    ap.add_argument("--evidence", default=None, help="directory for the build log and the *.k2d.sha256")
    ap.add_argument("--inputs-only", action="store_true", help="write the inputs, do not call the oracle")
    ap.add_argument("--plan", action="store_true", help="print the predicted capacity and table size, then exit")
    a = ap.parse_args(argv)
    base = PRESETS.get(a.name)
    p = SynthParams(
        name=a.name,
        seed=a.seed if a.seed is not None else (base.seed if base else None),
        taxa=a.taxa if a.taxa is not None else (base.taxa if base else None),
        genome_len=a.genome_len if a.genome_len is not None else (base.genome_len if base else None),
        mutation=a.mutation if a.mutation is not None else (base.mutation if base else 0.03),
        max_db_size=a.max_db_size if a.max_db_size is not None else (base.max_db_size if base else None),
        load_factor=a.load_factor if a.load_factor is not None else (base.load_factor if base else None))
    if None in (p.seed, p.taxa, p.genome_len):
        ap.error(f"--name {a.name} is not a preset: --seed, --taxa and --genome-len are required")
    out = Path(a.out)
    sums = write_inputs(out, p)
    for rel, s in sums.items():
        print(f"{s}  {out / 'inputs' / rel}")
    if a.plan:
        print(json.dumps(asdict(plan_for(p)), sort_keys=True))
        return 0
    if a.inputs_only:
        return 0
    return build(out, p, Path(a.evidence) if a.evidence else None)


if __name__ == "__main__":
    sys.exit(main())
