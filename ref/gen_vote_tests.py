# SPDX-License-Identifier: Apache-2.0
"""Test vectors for tb_km_vote (kmer Gate 1 Task 5; docs/rtl.md §7, arch.md §7 / §10.2).

    kmpy ref/gen_vote_tests.py <out_dir> [--gen tb/gen] [--seed N] [--jobs N] [--n-main N] [--n-small N] ...

Expected CALL fields come from the model: ``classify.resolve_tree`` on a ``k2db.Taxonomy`` (or on the model's own
``SparseTaxonomy`` for a vector set's needed nodes / a synthetic tree), plus the hit-group rule (classify.finish) and
the T_MAX rule (a ninth distinct taxon -> ESCALATE, call 0), in the order of docs/rtl.md §7.1:
MALFORMED / OVERSIZE (counts 0, that flag only) -> a key >= NODE_COUNT (TAXON_ERR, ESCALATE) -> overflow (ESCALATE)
-> D <= 1 (no walk) -> walks (DEPTH_ERR, ESCALATE, when a key's path is not at 0 after MAX_DEPTH + 1 = 32 nodes)
-> resolve_tree -> hit-group rule. The model is never edited (ruling G1-12); the DEPTH_ERR / TAXON_ERR rules are
checked here before the model is called (the model would index outside the taxonomy or loop on a cycle).

Phases (one parent array, NODE_COUNT, MIN_HIT_GROUPS and request list each):
  - directed: taxon_ok / taxon_err (keys at and above NODE_COUNT, 2^18 aliases, garbage beyond D, MALFORMED and
    OVERSIZE with a bad key) and depth_ok / depth_err (a 40-deep chain, depth 31 vs 32, a tie at depth 31, a
    2-cycle and a self-loop), each also in stress mode;
  - vector sets: every case of tb/gen/<set>/stages/tally.txt (Task 2), per database; expected = stages/vote.txt,
    checked here against the case's call_hex (cases.txt) and against the model;
  - random: tallies on the full main and small taxonomies (data/index_{main,small}/db/taxo.k2d): D 0-12 (9-12 =
    overflow), random nodes, lineages, forced sibling and cousin ties, the deepest nodes, clades, large counts,
    random flags, TAXON_ERR keys, garbage beyond D.

Written to <out_dir> (git-ignored under tb/gen/):
  phases.txt   "name idx node_count_hex mhg_hex mode grp n_par n_req" per phase; mode 0 = measure (no input gaps,
               out_ready 1: cycle statistics), 1 = stress (random gaps and back-pressure); grp 1 = random,
               2 = the real set, 0 = other.
  p<idx>.par   "id parent" (8 hex digits each), the parent array to load.
  p<idx>.req   per request, hex: lane d overflow kmer_count hit_groups fl (t c)x8 e_taxon e_kmer e_hg e_flags e_err
               fl = {paired, overrun, malformed, oversize} (km_pkg lane_flags_t, paired bit 3);
               e_err = {depth_err, taxon_err} expected for this request.
  MANIFEST.sha256 over every file written.
"""
from __future__ import annotations

import argparse
import hashlib
import multiprocessing as mp
import random
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))  # python -I does not add the script's directory

from kmer import classify, k2db, vecfmt  # noqa: E402

T_MAX = 8                 # km_pkg::T_MAX
NODE_BITS = 18            # km_pkg::NODE_BITS (ruling G1-3)
MAX_DEPTH = 31            # km_pkg::MAX_DEPTH: a path holds at most 32 nodes
CNT_MAX = (1 << 24) - 1
F_CLASSIFIED, F_ESCALATE, F_PROBE_OVERRUN, F_PAIRED, F_MALFORMED, F_OVERSIZE = 1, 2, 4, 8, 16, 32
FL_PAIRED, FL_OVERRUN, FL_MALFORMED, FL_OVERSIZE = 8, 4, 2, 1          # lane_flags_t bits
CORE = Path(__file__).resolve().parent.parent
SETS = ("synth", "edge", "layout", "paired", "real")
SET_CASES = {"synth": 240, "edge": 70, "layout": 30, "paired": 62, "real": 300}   # 702: a short set is refused


# ------------------------------------------------------------------------------------------ the reference rule

def path_ok(parent, key: int) -> bool:
    """True when key's walk reaches 0 within MAX_DEPTH + 1 nodes (rtl.md §7.2)."""
    n, k = key, 0
    while n and k < MAX_DEPTH + 1:
        n = int(parent[n])
        k += 1
    return n == 0


def expect(tax, node_count: int, mhg: int, keys: list[int], counts: list[int], kmer: int, hg: int, fl: int):
    """(taxon, kmer, hg, flags, err) for a tally whose first-seen keys are `keys` (any number; the card holds the
    first T_MAX). err = depth_err << 1 | taxon_err."""
    if fl & (FL_MALFORMED | FL_OVERSIZE):
        return 0, 0, 0, (F_MALFORMED if fl & FL_MALFORMED else 0) | (F_OVERSIZE if fl & FL_OVERSIZE else 0), 0
    flags = (F_PAIRED if fl & FL_PAIRED else 0) | (F_PROBE_OVERRUN if fl & FL_OVERRUN else 0)
    tally = keys[:T_MAX]
    if any(k >= node_count for k in tally):
        return 0, kmer, hg, flags | F_ESCALATE, 1
    hit_counts = dict(zip(keys, counts))
    escalate = len(hit_counts) > T_MAX          # the T_MAX rule (classify.finish with Params.t_max = 8)
    if escalate:
        return 0, kmer, hg, flags | F_ESCALATE, 0
    if len(tally) >= 2 and not all(path_ok(tax._parent, k) for k in tally):
        return 0, kmer, hg, flags | F_ESCALATE, 2
    call = classify.resolve_tree(tax, hit_counts, kmer, classify.Params(minimum_hit_groups=mhg, t_max=T_MAX))
    if call and hg < mhg:                       # the hit-group rule (classify.finish)
        call = 0
    return call, kmer, hg, flags | (F_CLASSIFIED if call else 0), 0


def n_tied(tax, keys, counts) -> int:
    """Number of taxa at the maximum score (statistics only)."""
    hc = dict(zip(keys, counts))
    sc = [sum(c for k2, c in hc.items() if tax.is_a_ancestor_of_b(k2, k)) for k in hc]
    return sc.count(max(sc)) if sc else 0


def req_line(lane, keys, counts, kmer, hg, fl, garbage, exp) -> str:
    d = min(len(keys), T_MAX)
    ovf = int(len(keys) > T_MAX)
    ents = [(keys[i], counts[i]) if i < d else garbage[i] for i in range(T_MAX)]
    taxon, ek, eh, ef, ee = exp
    return (f"{lane:x} {d:x} {ovf:x} {kmer:06x} {hg:06x} {fl:x} " + " ".join(f"{t:08x} {c:06x}" for t, c in ents)
            + f" {taxon:08x} {ek:06x} {eh:06x} {ef:04x} {ee:x}")


def tax_from_parents(parents: dict[int, int]):
    return vecfmt.SparseTaxonomy({i: (p, 0) for i, p in parents.items()})


# ------------------------------------------------------------------------------------------- random tallies

_W: dict = {}


def _init_worker(path: str, name: str):
    tax = k2db.Taxonomy(path)
    par = tax._parent
    n = tax.node_count
    depth = [int(x) for x in classify.taxon_depths(tax)]
    children: dict[int, list[int]] = {}
    for i in range(2, n):
        children.setdefault(par[i], []).append(i)
    maxd = max(depth)
    multi = [p for p, ch in children.items() if len(ch) >= 2]
    cousin = [g for g in multi if sum(1 for c in children[g] if c in children) >= 2]
    deep = sorted(range(1, n), key=lambda i: -depth[i])[:500]    # the 500 deepest nodes
    _W.update(tax=tax, par=par, n=n, depth=depth, children=children, maxd=maxd, multi=multi, cousin=cousin,
              deep=deep, name=name)


def _taxonomy_facts(path: str) -> dict:
    _init_worker(path, "")
    hist = Counter(_W["depth"][1:])
    return {"node_count": _W["n"], "max_depth": _W["maxd"], "multi": len(_W["multi"]), "cousin": len(_W["cousin"]),
            "deep": len(_W["deep"]), "depth_hist": dict(sorted(hist.items()))}


def _descend(rng, node: int, steps: int) -> int:
    ch = _W["children"]
    for _ in range(steps):
        if node not in ch:
            break
        node = rng.choice(ch[node])
    return node


def _ancestors(node: int) -> list[int]:
    par, out = _W["par"], []
    while node:
        out.append(node)
        node = par[node]
    return out


PATTERNS = (("rand", 20), ("lineage", 14), ("sibling", 14), ("cousin", 14), ("deep", 12), ("clade", 10),
            ("big", 4), ("fast", 12))


def _gen_one(rng: random.Random, mhg: int):
    n = _W["n"]
    pat = rng.choices([p for p, _ in PATTERNS], [w for _, w in PATTERNS])[0]
    cmode = rng.random()
    big = pat == "big"

    def cnt():
        if big:
            return rng.randint(1, 1 << 20)
        if cmode < 0.6:
            return rng.randint(1, 3)
        return rng.randint(1, 100)

    keys: list[int] = []
    counts: list[int] = []

    def add(k, c=None):
        if 0 < k < n and k not in keys:
            keys.append(k)
            counts.append(cnt() if c is None else c)

    if pat in ("rand", "big"):
        for k in rng.sample(range(1, n), rng.choices(range(1, 13), [6, 10, 10, 9, 8, 7, 6, 6, 3, 2, 1, 1])[0]):
            add(k)
    elif pat == "fast":
        if rng.random() < 0.6:
            add(rng.randrange(1, n))
    elif pat == "lineage":
        anc = _ancestors(rng.choice(_W["deep"]) if rng.random() < 0.5 else rng.randrange(2, n))
        for k in rng.sample(anc, min(len(anc), rng.randint(2, 8))):
            add(k)
        for _ in range(rng.randint(0, 3)):
            add(rng.randrange(1, n))
    elif pat == "sibling":
        p = rng.choice(_W["multi"])
        ch = _W["children"][p]
        c = cnt()
        for k in rng.sample(ch, min(len(ch), rng.randint(2, 8))):
            add(_descend(rng, k, rng.choice((0, 0, 1, 3))), c)
        if rng.random() < 0.5:
            add(rng.choice(_ancestors(p)))
        if rng.random() < 0.3:
            add(rng.randrange(1, n), 1)
    elif pat == "cousin":
        g = rng.choice(_W["cousin"])
        mids = [c for c in _W["children"][g] if c in _W["children"]]
        mids = rng.sample(mids, min(len(mids), rng.randint(2, 4)))
        c, c2 = cnt(), cnt()
        for m in mids:
            add(_descend(rng, rng.choice(_W["children"][m]), rng.choice((0, 0, 2))), c)
        if rng.random() < 0.5:
            for m in mids:
                add(m, c2)
        if rng.random() < 0.3:
            add(g)
    elif pat == "deep":
        for k in rng.sample(_W["deep"], min(len(_W["deep"]), rng.randint(2, 8))):
            add(k)
        if rng.random() < 0.5 and keys:
            add(rng.choice(_ancestors(keys[0])))
    elif pat == "clade":
        r = rng.randrange(1, n)
        for _ in range(rng.randint(2, 8)):
            add(_descend(rng, r, rng.randint(0, 6)))
    if rng.random() < 0.08:                      # overflow: 9-12 distinct taxa
        while len(keys) < rng.randint(9, 12):
            add(rng.randrange(1, n))
    perm = list(range(len(keys)))
    if pat not in ("fast",):
        rng.shuffle(perm)
    keys = [keys[i] for i in perm]
    counts = [counts[i] for i in perm]
    terr = False
    if keys and rng.random() < 0.006:            # a key >= NODE_COUNT
        j = rng.randrange(min(len(keys), T_MAX))
        bad = rng.choice((n, n + rng.randint(1, 1000), (1 << NODE_BITS) + rng.randrange(1, n),
                          0xFFFFFFFF, rng.randint(n, 0xFFFFFFFF)))
        if bad not in keys:
            keys[j] = bad
            terr = True
    fl = (FL_PAIRED if rng.random() < 0.5 else 0) | (FL_OVERRUN if rng.random() < 0.05 else 0)
    r = rng.random()
    if r < 0.01:
        fl |= FL_MALFORMED
    elif r < 0.02:
        fl |= FL_OVERSIZE
    tot = sum(counts)
    kmer = min(tot + rng.choice((0, 0, rng.randint(1, 200))), CNT_MAX)
    hg = rng.choice((0, 1, max(mhg - 1, 0), mhg, mhg + 1, rng.randint(0, max(kmer, 1)), rng.randint(0, CNT_MAX)))
    garbage = [(rng.getrandbits(32), rng.getrandbits(24)) if rng.random() < 0.5 else (0, 0) for _ in range(T_MAX)]
    lane = rng.randrange(16)
    exp = expect(_W["tax"], n, mhg, keys, counts, kmer, hg, fl)
    ties = n_tied(_W["tax"], keys, counts) if (not terr and 2 <= len(keys) <= T_MAX and not fl & 3) else 0
    return req_line(lane, keys, counts, kmer, hg, fl, garbage, exp), pat, min(len(keys), 9), ties, exp


def _gen_chunk(args):
    seed, count, mhg = args
    rng = random.Random(seed)
    lines, st = [], Counter()
    for _ in range(count):
        line, pat, d, ties, exp = _gen_one(rng, mhg)
        lines.append(line)
        st[f"pat_{pat}"] += 1
        st[f"d_{d}"] += 1
        st["ties_ge2"] += ties >= 2
        st["classified"] += bool(exp[3] & F_CLASSIFIED)
        st["escalate"] += bool(exp[3] & F_ESCALATE)
        st["taxon_err"] += exp[4] & 1
        st["depth_err"] += exp[4] >> 1
        st["malformed_oversize"] += bool(exp[3] & (F_MALFORMED | F_OVERSIZE))
    return lines, st


def random_phase(path: Path, name: str, n: int, mhg: int, seed: int, jobs: int):
    chunk = 5000
    tasks = [(seed * 1_000_003 + i, min(chunk, n - i * chunk), mhg) for i in range((n + chunk - 1) // chunk)]
    with mp.Pool(jobs, initializer=_init_worker, initargs=(str(path), name)) as pool:
        res = pool.map(_gen_chunk, tasks)
    lines, st = [], Counter()
    for ln, s in res:
        lines += ln
        st.update(s)
    return lines, st


# --------------------------------------------------------------------------------------------- directed

def directed_taxon():
    """A 100-node binary tree (parent i // 2), NODE_COUNT 100."""
    par = {0: 0, 1: 0, **{i: i // 2 for i in range(2, 100)}}
    tax = tax_from_parents(par)
    nc, mhg = 100, 2
    z = [(0, 0)] * T_MAX
    g = [(0xFFFFFFFF, 0xFFFFFF), (100, 5), ((1 << NODE_BITS) + 5, 1)] + [(0xDEADBEEF, 7)] * 5
    ok, err = [], []

    def put(lst, keys, counts, kmer=50, hg=5, fl=0, garbage=z, lane=3):
        e = expect(tax, nc, mhg, keys, counts, kmer, hg, fl)
        lst.append(req_line(lane, keys, counts, kmer, hg, fl, garbage, e))
        return e

    # no TAXON_ERR
    put(ok, [99], [3])                                  # NODE_COUNT - 1: a valid key (fast path)
    put(ok, [98, 99], [2, 2])                           # valid pair (walk, tie)
    put(ok, [12, 13], [1, 1], garbage=[(0, 0), (0, 0)] + g[:6])   # bad values beyond D: ignored
    put(ok, [], [], kmer=0, hg=0, garbage=g)            # D 0 with garbage
    put(ok, [100], [3], fl=FL_MALFORMED)                # MALFORMED first: no TAXON_ERR
    put(ok, [0xFFFFFFFF, 5], [3, 1], fl=FL_OVERSIZE | FL_PAIRED)   # OVERSIZE first (PAIRED dropped)
    # TAXON_ERR
    put(err, [100], [3])                                # = NODE_COUNT, D = 1 (ruling T1-c)
    put(err, [(1 << NODE_BITS) + 5, 7], [2, 1])         # 2^18 + 5 must not alias node 5
    put(err, [3, 4, 0xFFFFFFFF], [1, 1, 1], fl=FL_PAIRED | FL_OVERRUN)
    put(err, list(range(40, 47)) + [100, 50], [1] * 9)  # overflow and a bad key: TAXON_ERR still set
    put(err, [101, 9], [1, 1], hg=0)                    # escalated whatever the hit groups
    put(err, [5, 200], [1, 1], lane=15)
    return par, nc, mhg, ok, err


def directed_depth():
    """A chain 1..40 (node i at depth i - 1), node 41 under 31 (depth 31), 42 under 32 (depth 32), a 2-cycle
    43 <-> 44 and a self-loop 45."""
    par = {0: 0, 1: 0, **{i: i - 1 for i in range(2, 41)}, 41: 31, 42: 32, 43: 44, 44: 43, 45: 45}
    tax = tax_from_parents(par)
    nc, mhg = 46, 2
    z = [(0, 0)] * T_MAX
    ok, err = [], []

    def put(lst, keys, counts, kmer=50, hg=5, fl=0):
        e = expect(tax, nc, mhg, keys, counts, kmer, hg, fl)
        lst.append(req_line(1, keys, counts, kmer, hg, fl, z, e))
        return e

    put(ok, [32, 20], [1, 1])                           # depth 31 (32 nodes): fine
    put(ok, [32, 41], [2, 2])                           # a tie at depth 31: LCA 31
    put(ok, [41, 32], [1, 1])
    put(ok, list(range(25, 33)), [1] * 8)               # 8 walks on one deep lineage
    put(ok, [40], [4])                                  # D = 1: no walk, no DEPTH_ERR
    put(ok, [44], [4])                                  # D = 1 on the cycle: no walk
    put(ok, [41, 2], [3, 3])
    put(err, [33, 20], [1, 1])                          # depth 32: DEPTH_ERR
    put(err, [40, 2], [1, 1])                           # the 40-deep chain
    put(err, [20, 40], [1, 1])                          # the second walk is the deep one
    put(err, [42, 41], [1, 1])                          # 42 at depth 32
    put(err, [43, 5], [1, 1], fl=FL_PAIRED)             # the 2-cycle
    put(err, [3, 45], [1, 1])                           # the self-loop
    put(err, list(range(33, 41)), [1] * 8)              # 8 walks, all too deep
    return par, nc, mhg, ok, err


# ------------------------------------------------------------------------------------------- vector sets

def read_cases(set_dir: Path) -> dict[str, tuple[str, int, str]]:
    out = {}
    for line in (set_dir / "cases.txt").read_text().splitlines():
        f = line.split()
        out[f[0]] = (f[1], int(f[2]), f[5])
    return out


def rows(path: Path) -> list[list[str]]:
    return [ln.split() for ln in path.read_text().splitlines() if ln and not ln.startswith("#")]


def vector_phases(gen: Path) -> tuple[list, list[str]]:
    """One phase per (set, db) from tb/gen/<set>/{cases.txt, <db>/parent.txt, <db>/csr.txt, stages/tally.txt,
    stages/vote.txt}. Expected = vote.txt, asserted equal to the case's call_hex and to the model."""
    phases, notes = [], []
    for s in SETS:
        sd = gen / s
        tally_p, vote_p = sd / "stages" / "tally.txt", sd / "stages" / "vote.txt"
        if not (tally_p.exists() and vote_p.exists()):
            raise SystemExit(f"{s}: no stages/tally.txt + vote.txt (Task 2: make -C tb stages)")
        cases = read_cases(sd)
        if len(cases) != SET_CASES[s]:
            raise SystemExit(f"{s}: {len(cases)} cases, expected {SET_CASES[s]}")
        notes.append(f"VECTOR {s} {len(cases)} cases, tally.txt sha256 {vecfmt.sha256_file(tally_p)}, "
                     f"vote.txt sha256 {vecfmt.sha256_file(vote_p)}")
        tal = {r[0]: r[1:] for r in rows(tally_p)}
        vot = {r[0]: r[1:] for r in rows(vote_p)}
        if set(tal) != set(cases) or set(vot) != set(cases):
            raise SystemExit(f"{s}: tally.txt / vote.txt cases differ from cases.txt")
        by_db: dict[str, list[str]] = {}
        for cid, (db, paired, call_hex) in cases.items():
            by_db.setdefault(db, []).append(cid)
        for db, cids in sorted(by_db.items()):
            par = {int(a, 16): int(b, 16) for a, b in rows(sd / db / "parent.txt")}
            csr = {r[0]: int(r[1], 16) for r in rows(sd / db / "csr.txt")}
            nc, mhg = csr["NODE_COUNT"], 2
            tax = tax_from_parents(par)
            lines = []
            for cid in cids:
                _db, paired, call_hex = cases[cid]
                d, ovf, kmer, hg, *tv = (int(x, 16) for x in tal[cid])
                keys, counts = tv[0::2], tv[1::2]
                if len(keys) != d:
                    raise SystemExit(f"{s} {cid}: D {d} but {len(keys)} entries")
                if ovf:   # the bounded tally: a ninth distinct taxon (any) beyond the 8 held
                    keys, counts = keys + [None], counts + [1]
                call, flags = (int(x, 16) for x in vot[cid])
                fl = FL_PAIRED if paired else 0
                if ovf:
                    e = (0, kmer, hg, (F_PAIRED if paired else 0) | F_ESCALATE, 0)
                else:
                    e = expect(tax, nc, mhg, keys, counts, kmer, hg, fl)
                v = int.from_bytes(bytes.fromhex(call_hex), "little")
                ref = ((v >> 32) & 0xFFFFFFFF, (v >> 64) & CNT_MAX, (v >> 88) & CNT_MAX, v >> 112)
                if (e[0], e[1], e[2], e[3]) != ref or (call, flags) != (e[0], e[3]):
                    raise SystemExit(f"STOP {s} {cid}: model {e[:4]} call_hex {ref} vote.txt {(call, flags)}")
                garbage = [(0, 0)] * T_MAX
                lines.append(req_line(int(hashlib.sha256(cid.encode()).hexdigest(), 16) % 16, keys, counts,
                                      kmer, hg, fl, garbage, e))
            phases.append((f"vec_{s}_{db}", par, nc, mhg, 2 if s == "real" else 0, lines))
    return phases, notes


# ------------------------------------------------------------------------------------------------- main

def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("out_dir", type=Path)
    ap.add_argument("--gen", type=Path, default=CORE / "tb" / "gen")
    ap.add_argument("--main-taxo", type=Path, default=CORE / "data" / "index_main" / "db" / "taxo.k2d")
    ap.add_argument("--small-taxo", type=Path, default=CORE / "data" / "index_small" / "db" / "taxo.k2d")
    ap.add_argument("--seed", type=int, default=5)
    ap.add_argument("--jobs", type=int, default=16)
    ap.add_argument("--n-main", type=int, default=500_000)
    ap.add_argument("--n-small", type=int, default=400_000)
    ap.add_argument("--n-stress", type=int, default=50_000)
    a = ap.parse_args(argv)
    out = a.out_dir
    out.mkdir(parents=True, exist_ok=True)
    files: dict[str, bytes] = {}
    plines: list[str] = []

    def emit(name, par: dict[int, int], nc, mhg, mode, grp, lines):
        idx = len(plines)
        if any(i >= 1 << NODE_BITS or p >= 1 << NODE_BITS for i, p in par.items()):
            raise SystemExit(f"{name}: parent array over NODE_BITS")
        files[f"p{idx}.par"] = "".join(f"{i:08x} {p:08x}\n" for i, p in sorted(par.items())).encode()
        files[f"p{idx}.req"] = "".join(ln + "\n" for ln in lines).encode()
        plines.append(f"{name} {idx} {nc:x} {mhg:x} {mode} {grp} {len(par)} {len(lines)}")
        print(f"PHASE {name} idx {idx} node_count {nc} mhg {mhg} mode {mode} grp {grp} parents {len(par)} "
              f"requests {len(lines)}")

    for fn in (directed_taxon, directed_depth):
        par, nc, mhg, ok, err = fn()
        base = fn.__name__.replace("directed_", "dir_")
        for mode in (0, 1):
            sfx = "" if mode == 0 else "_stress"
            emit(f"{base}_ok{sfx}", par, nc, mhg, mode, 0, ok)
            emit(f"{base}_err{sfx}", par, nc, mhg, mode, 0, err)

    vph, notes = vector_phases(a.gen)
    for n in notes:
        print(n)
    for name, par, nc, mhg, grp, lines in vph:
        emit(name, par, nc, mhg, 0, grp, lines)
        emit(name + "_stress", par, nc, mhg, 1, 0, lines)

    total = 0
    for tname, path, n, mhg, mode, seed_off in (("main", a.main_taxo, a.n_main, 2, 0, 1),
                                                ("small", a.small_taxo, a.n_small, 2, 0, 2),
                                                ("main", a.main_taxo, a.n_stress, 5, 1, 3),
                                                ("small", a.small_taxo, a.n_stress, 0, 1, 4)):
        facts = _taxonomy_facts(str(path))
        print(f"TAXONOMY {tname} {path} sha256 {vecfmt.sha256_file(path)} " +
              " ".join(f"{k} {v}" for k, v in facts.items()))
        lines, st = random_phase(path, tname, n, mhg, a.seed * 10 + seed_off, a.jobs)
        par = {i: int(p) for i, p in enumerate(_W["par"])}
        name = f"rand_{tname}_mhg{mhg}" + ("_stress" if mode else "")
        emit(name, par, facts["node_count"], mhg, mode, 1 if mode == 0 else 0, lines)
        print(f"STATS {name} " + " ".join(f"{k} {v}" for k, v in sorted(st.items())))
        total += len(lines)

    files["phases.txt"] = "".join(ln + "\n" for ln in plines).encode()
    for name, data in files.items():
        (out / name).write_bytes(data)
    man = vecfmt.manifest_text(files)
    (out / "MANIFEST.sha256").write_text(man)
    print(f"MANIFEST sha256 {hashlib.sha256(man.encode()).hexdigest()}")
    print(f"GEN_VOTE OK {len(plines)} phases, {total} random tallies, "
          f"{sum(int(p.split()[7]) for p in plines)} requests")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
