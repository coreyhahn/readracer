# SPDX-License-Identifier: Apache-2.0
"""Seeded random fragments and their expected scanner items and events, for tb_km_scan (kmer Gate 1 Task 7;
docs/rtl.md §5.1-§5.3, §9.2).

    kmpy ref/gen_scan_tests.py <out_dir> [--n 100000] [--scan-n 5000] [--seed 7] [--jobs 8]      e.g. tb/gen/t7

writes into <out_dir> (git-ignored under tb/gen/), each file replaced atomically (tbprep._replace):

  rand_in.txt      case flags n drive syms                one per fragment
                     flags 1 hex digit, frag_flags_t {malformed [2], oversize [1], paired [0]}; n 6: the header's
                     symbol count; drive 1 digit: 1 = the testbench presents syms as symbol beats, 0 = the fragment is
                     the single empty beat km_lbuf gives a fragment with nothing to scan; syms: one hex digit per
                     symbol in order (0-3 bases, 4 non-base, 5 the mate boundary; a MALFORMED fragment's garbage may
                     hold any digit), "-" when there are none.
  rand_scan.txt    case mate pos amb minimizer            one per k-mer item of the first --scan-n fragments (the
                                                          format of Task 2's stages/scan.txt; the item rows of all
                                                          10^5 fragments would be ~0.7 GB, and the events of every
                                                          fragment already carry what leaves the scanner)
  rand_events.txt  case kind pos mm flags                 one per event (the format of Task 2's stages/events.txt)

Expected values: the items are the reference scanner's (scanner.minimizers, per mate), each also checked against
dump_stages.scan_mate (the docs/rtl.md §5.1 windowed rule); the events are dump_stages.events_of (§5.3) of those items.
A MALFORMED or OVERSIZE fragment has no item and the single event FEND(0, that flag alone). A disagreement between scan_mate
and the scanner is a model mismatch (ruling G1-12): the script stops with exit status 1 and writes nothing.

Fragment mix (each fragment seeded by (seed, index), so the files do not depend on --jobs):
  - 1 % MALFORMED (flags 4; half of them arrive with paired set too, a quarter with oversize set too), half as a
    symbol stream of garbage (any digit, several 5s), half as the empty beat; 0.5 % OVERSIZE (flags 2 or 3, n
    16,369 .. 2^24 - 1), mostly the empty beat. Their expected FEND flags are the MALFORMED (else OVERSIZE) bit alone
    (arch.md §10.2: no other flag);
  - 0.5 % n = 0 (single-end, no symbol); 0.5 % the lone 5 (a pair of empty mates);
  - the rest: paired (one 5) or single-end, 50 / 50; each mate 0-40 symbols (30 %) or 100-300 (70 %), in one of the
    styles below.
Mate styles: random bases with a non-base density drawn from 0-10 % (10 % of them exactly 0 %); single non-bases 35-60
apart, so k-mers start on a non-base with 34 clean bases after it (`n_at_0`); non-base runs of length 1, 33, 34, 35;
a segment S, a non-base run, S again (equal minimizers across an AMBIG span); low-complexity tandem repeats with
non-bases. The script prints the counts it reached ("GEN_SCAN_TESTS ...") and exits 1 if any category is missing.
"""
from __future__ import annotations

import argparse
import multiprocessing as mp
import random
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))  # python -I does not add the script's directory

import dump_stages  # noqa: E402
import tbprep  # noqa: E402
from kmer import k2db, scanner  # noqa: E402

OPTS = k2db.IndexOptions(k=k2db.SUPPORTED_K, l=k2db.SUPPORTED_L,
                         spaced_seed_mask=k2db.SUPPORTED_SPACED_SEED_MASK,
                         toggle_mask=k2db.SUPPORTED_TOGGLE_MASK, dna_db=True, minimum_acceptable_hash_value=0,
                         revcom_version=k2db.SUPPORTED_REVCOM_VERSION, db_version=k2db.SUPPORTED_DB_VERSION,
                         db_type=k2db.SUPPORTED_DB_TYPE)
K = dump_stages.K
FL_MALFORMED, FL_OVERSIZE, FL_PAIRED = dump_stages.FL_MALFORMED, dump_stages.FL_OVERSIZE, dump_stages.FL_PAIRED
EV_GROUP, EV_REP, EV_AMBIG, EV_MATE, EV_FEND = (dump_stages.EV_GROUP, dump_stages.EV_REP, dump_stages.EV_AMBIG,
                                                dump_stages.EV_MATE, dump_stages.EV_FEND)
FRAG_MAX_SYM = 16368
STYLES = ("random", "n_at_0", "runs", "rep_span", "lowcomp")
LETTER = b"ACGTN"


class ModelMismatch(RuntimeError):
    pass


# ------------------------------------------------------------------------------------------------ generators

def _bases(rng: random.Random, n: int) -> list[int]:
    return [rng.randrange(4) for _ in range(n)]


def _fit(rng: random.Random, s: list[int], length: int) -> list[int]:
    """Cut s to length, or extend it with random bases."""
    return s[:length] if len(s) >= length else s + _bases(rng, length - len(s))


def mate(rng: random.Random, style: str, length: int) -> list[int]:
    if style == "random":
        d = 0.0 if rng.random() < 0.1 else rng.uniform(0.0, 0.10)
        return [4 if rng.random() < d else rng.randrange(4) for _ in range(length)]
    if style == "n_at_0":
        s = _bases(rng, length)
        p = rng.randrange(0, 40)
        while p < length:
            s[p] = 4
            p += rng.randint(35, 60)
        return s
    if style == "runs":
        s = _bases(rng, length)
        for _ in range(rng.randint(1, 3)):
            r = rng.choice((1, 1, 33, 34, 35))
            p = rng.randrange(0, max(1, length))
            for q in range(p, min(length, p + r)):
                s[q] = 4
        return s
    if style == "rep_span":
        head = _bases(rng, rng.randint(0, 20))
        if rng.random() < 0.5:
            seg = _bases(rng, rng.randint(35, 45))
        else:                                   # low complexity: every l-mer of the segment is equal or near
            unit = _bases(rng, rng.randint(1, 3))
            seg = (unit * 50)[:rng.randint(35, 60)]
        r = rng.choice((1, 1, 2, 33, 34, 35, rng.randint(3, 40)))
        s = head + seg + [4] * r + seg
        if rng.random() < 0.5:
            s += [4] * rng.choice((1, 34)) + seg
        return _fit(rng, s, length)
    if style == "lowcomp":
        unit = _bases(rng, rng.randint(1, 6))
        s = (unit * (length // len(unit) + 1))[:length]
        for q in range(length):
            if rng.random() < 0.02:
                s[q] = 4
        return s
    raise ValueError(style)


def fragment(seed: int, idx: int) -> dict:
    """One random fragment: {'flags', 'n', 'drive', 'syms', 'kind', 'styles'}."""
    rng = random.Random(seed * 1_000_003 + idx)
    u = rng.random()
    if u < 0.010:
        syms = [rng.randrange(16) for _ in range(rng.randint(0, 60))] + [5, 5]
        rng.shuffle(syms)
        drive = int(rng.random() < 0.5)
        # the paired bit may come set from upstream (a 5 seen before the fragment was found MALFORMED): FEND drops it
        # and OVERSIZE too (a quarter): FEND keeps MALFORMED alone
        fl = FL_MALFORMED | (FL_PAIRED if rng.random() < 0.5 else 0) | (FL_OVERSIZE if rng.random() < 0.25 else 0)
        return {"flags": fl, "n": len(syms), "drive": drive, "syms": syms if drive else [],
                "kind": "malformed", "styles": ()}
    if u < 0.015:
        drive = int(rng.random() < 0.2)
        return {"flags": FL_OVERSIZE | (FL_PAIRED if rng.random() < 0.5 else 0), "n": rng.randint(FRAG_MAX_SYM + 1, (1 << 24) - 1), "drive": drive,
                "syms": [rng.randrange(16) for _ in range(rng.randint(1, 12))] if drive else [],
                "kind": "oversize", "styles": ()}
    if u < 0.020:
        return {"flags": 0, "n": 0, "drive": 1, "syms": [], "kind": "empty", "styles": ()}
    if u < 0.025:
        return {"flags": FL_PAIRED, "n": 1, "drive": 1, "syms": [5], "kind": "lone5", "styles": ()}
    paired = rng.random() < 0.5
    mates, styles = [], []
    for _ in range(2 if paired else 1):
        length = rng.randint(0, 40) if rng.random() < 0.3 else rng.randint(100, 300)
        style = rng.choice(STYLES)
        mates.append(mate(rng, style, length))
        styles.append(style)
    syms = mates[0] + ([5] + mates[1] if paired else [])
    return {"flags": FL_PAIRED if paired else 0, "n": len(syms), "drive": 1, "syms": syms,
            "kind": "paired" if paired else "single", "styles": tuple(styles)}


# ------------------------------------------------------------------------------------------------ expected values

def expect(fr: dict) -> tuple[list[list[tuple[int, int]]], list[tuple[int, int, int, int]]]:
    """(items per mate, events) of one fragment."""
    if fr["flags"] & (FL_MALFORMED | FL_OVERSIZE):
        # that flag alone (arch.md §10.2); MALFORMED wins over OVERSIZE (the check order of arch.md §10.1)
        return [], [(EV_FEND, 0, 0, FL_MALFORMED if fr["flags"] & FL_MALFORMED else FL_OVERSIZE)]
    seqs, cur = [], bytearray()
    for s in fr["syms"]:
        if s == 5:
            seqs.append(bytes(cur))
            cur = bytearray()
        else:
            cur.append(LETTER[s])
    seqs.append(bytes(cur))
    items = []
    for seq in seqs:
        ref = [(int(mm is None), 0 if mm is None else mm) for mm, _p in scanner.minimizers(seq, OPTS)]
        if dump_stages.scan_mate(seq) != ref:
            raise ModelMismatch(f"scan_mate disagrees with scanner.minimizers on {seq!r}")
        items.append(ref)
    return items, dump_stages.events_of(items, fr["flags"])


def _work(args: tuple[int, int, int, int]) -> tuple[list[str], list[str], list[str], dict]:
    seed, lo, hi, scan_n = args
    rin, rscan, rev = [], [], []
    st = {"frags": 0, "items": 0, "amb_items": 0, "n_at_0_items": 0, "ev": [0] * 5, "kind": {}, "style": {},
          "rep_style_rep": 0, "skip_paired": 0, "mal_ovs": 0, "run_1": 0, "run_33_35": 0, "max_mate": 0}
    for idx in range(lo, hi):
        fr = fragment(seed, idx)
        cid = f"r{idx:06d}"
        items, ev = expect(fr)
        syms = "".join(f"{s:x}" for s in fr["syms"]) or "-"
        rin.append(f"{cid} {fr['flags']:x} {fr['n']:06x} {fr['drive']} {syms}")
        pos = 0
        for m, its in enumerate(items):
            for amb, mm in its:
                if idx < scan_n:
                    rscan.append(f"{cid} {m:x} {pos:06x} {amb:x} {mm:016x}")
                pos += 1
        rev += [f"{cid} {k:x} {p:06x} {mm:016x} {fl:x}" for k, p, mm, fl in ev]
        # statistics
        st["frags"] += 1
        st["kind"][fr["kind"]] = st["kind"].get(fr["kind"], 0) + 1
        if fr["flags"] & (FL_MALFORMED | FL_OVERSIZE) and fr["flags"] & FL_PAIRED:
            st["skip_paired"] += 1
        if fr["flags"] & FL_MALFORMED and fr["flags"] & FL_OVERSIZE:
            st["mal_ovs"] += 1
        for s in fr["styles"]:
            st["style"][s] = st["style"].get(s, 0) + 1
        for k, *_ in ev:
            st["ev"][k] += 1
        if "rep_span" in fr["styles"]:
            st["rep_style_rep"] += sum(1 for k, *_ in ev if k == EV_REP)
        if items:
            mates_syms, cur = [], []
            for s in fr["syms"]:
                if s == 5:
                    mates_syms.append(cur)
                    cur = []
                else:
                    cur.append(s)
            mates_syms.append(cur)
            for ms, its in zip(mates_syms, items):
                st["max_mate"] = max(st["max_mate"], len(ms))
                for j, (amb, _mm) in enumerate(its):
                    st["items"] += 1
                    st["amb_items"] += amb
                    if not amb and ms[j] == 4:      # item j covers ms[j .. j + K - 1]: a non-base first base
                        st["n_at_0_items"] += 1
                r = 0
                for s in ms + [0]:
                    if s == 4:
                        r += 1
                        continue
                    if r == 1:
                        st["run_1"] += 1
                    elif 33 <= r <= 35:
                        st["run_33_35"] += 1
                    r = 0
    return rin, rscan, rev, st


def _merge(a: dict, b: dict) -> dict:
    for k, v in b.items():
        if k == "ev":
            a[k] = [x + y for x, y in zip(a[k], v)]
        elif k == "max_mate":
            a[k] = max(a[k], v)
        elif isinstance(v, dict):
            for kk, vv in v.items():
                a[k][kk] = a[k].get(kk, 0) + vv
        else:
            a[k] += v
    return a


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("out_dir")
    ap.add_argument("--n", type=int, default=100_000)
    ap.add_argument("--scan-n", type=int, default=5_000)
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--jobs", type=int, default=8)
    a = ap.parse_args(argv)
    chunk = 1000
    tasks = [(a.seed, lo, min(a.n, lo + chunk), a.scan_n) for lo in range(0, a.n, chunk)]
    rin = ["# case flags n drive syms"]
    rscan = ["# case mate pos amb minimizer"]
    rev = ["# case kind pos mm flags"]
    st = None
    try:
        with mp.Pool(max(1, a.jobs)) as pool:
            for i, s, e, t in pool.imap(_work, tasks):
                rin += i
                rscan += s
                rev += e
                st = t if st is None else _merge(st, t)
    except ModelMismatch as e:
        print(f"GEN_SCAN_TESTS FAILED: model mismatch (G1-12): {e}")
        return 1
    if st is None:
        print("GEN_SCAN_TESTS FAILED: --n 0")
        return 1
    need = {"malformed": st["kind"].get("malformed", 0), "oversize": st["kind"].get("oversize", 0),
            "empty": st["kind"].get("empty", 0), "lone5": st["kind"].get("lone5", 0),
            "paired": st["kind"].get("paired", 0), "single": st["kind"].get("single", 0),
            "REP": st["ev"][EV_REP], "AMBIG": st["ev"][EV_AMBIG], "MATE": st["ev"][EV_MATE],
            "rep_span REP": st["rep_style_rep"], "MALFORMED / OVERSIZE with paired set": st["skip_paired"],
            "MALFORMED with oversize set": st["mal_ovs"],
            "n_at_0 items": st["n_at_0_items"], "run 1": st["run_1"],
            "runs 33-35": st["run_33_35"]}
    need.update({f"style {s}": st["style"].get(s, 0) for s in STYLES})
    missing = [k for k, v in need.items() if v == 0]
    out = Path(a.out_dir)
    for name, rows in (("rand_in.txt", rin), ("rand_scan.txt", rscan), ("rand_events.txt", rev)):
        tbprep._replace(out / name, ("\n".join(rows) + "\n").encode())
    ev = st["ev"]
    print(f"GEN_SCAN_TESTS fragments {st['frags']} seed {a.seed} (item rows for the first {min(a.n, a.scan_n)}) "
          f"items {st['items']} (ambiguous {st['amb_items']}, n_at_0 {st['n_at_0_items']}) events {sum(ev)} "
          f"(GROUP {ev[EV_GROUP]} REP {ev[EV_REP]} AMBIG {ev[EV_AMBIG]} MATE {ev[EV_MATE]} FEND {ev[EV_FEND]})")
    print("GEN_SCAN_TESTS kinds " + " ".join(f"{k} {v}" for k, v in sorted(st["kind"].items())) +
          " | styles " + " ".join(f"{k} {v}" for k, v in sorted(st["style"].items())) +
          f" | MALFORMED / OVERSIZE arriving with paired {st['skip_paired']}, MALFORMED with oversize {st['mal_ovs']}"
          f" | REP in rep_span mates {st['rep_style_rep']} | non-base runs of 1: {st['run_1']}, of 33-35: "
          f"{st['run_33_35']} | longest mate {st['max_mate']}")
    if missing:
        print("GEN_SCAN_TESTS FAILED: categories not reached: " + ", ".join(missing))
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
