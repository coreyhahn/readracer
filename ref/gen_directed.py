# SPDX-License-Identifier: Apache-2.0
"""Directed cases of tb_km_top (kmer Gate 1 Task 10; docs/rtl.md §9.3, PLAN_GATE1.md Review Focus 2-5).

    kmpy ref/gen_directed.py <vectors_dir> <out_dir>      (make -C tb gen_directed: tb/vectors -> tb/gen/directed)

Each directed case is written as a set directory in tbprep's format (docs/rtl.md §9.1; ref/tbprep.py), so that the
testbench loads it like a committed set:

  <out>/<name>/cases.txt         id db paired n_bytes frag_hex call_hex n_trace trace_hex... n_lookups (ch home cells)...
                                 (paired is the PAIRED flag of the expected CALL; the fragments are in batch order)
  <out>/<name>/<db>/csr.txt      C M MAH VMASK L1 L2 L3 S0 S1 S2 S3 NODE_COUNT (tbprep.csr_values, then the case's
                                 change: S_c lowered by OV for probe_overrun, NODE_COUNT lowered for taxon_err)
  <out>/<name>/<db>/parent.txt   id parent (depth_err: node 1 made its own parent)
  <out>/<name>/<db>/img_c<c>.txt local_line data512 (tbprep's format)
  <out>/<name>/expect.txt        KEY values...: PROBE_OVR c0 c1 c2 c3 (probes ending with overrun per channel),
                                 STATUS_ERR <mask> (sticky STATUS bits expected after the batch, docs/rtl.md §2.3),
                                 HEAD_TRACE <n> (TRACE records of fragment 0, END excluded), HEAD_CELLS <n> (the
                                 longest probe of fragment 0), N_FRAGS <n> (fragments in cases.txt; the TB asserts it)
  <out>/LIST.txt                 the case names
  <out>/MANIFEST.sha256          over every file above

Expected records come from the model (ref/kmer, never edited: ruling G1-12) and arch.md §10.2's table:
  malformed_mix   good synth fragments with, between them: reserved header bits (n 40, and n 0 with 0xFF), a symbol
                  9 mid-fragment, a symbol 15 last, two 5s, one 5 then a symbol 8 (MALFORMED, no PAIRED: carry 7),
                  reserved bits with n = 16,369 (MALFORMED alone, not OVERSIZE: carry 7). A MALFORMED fragment:
                  CALL {0, 0, 0, MALFORMED}, END(0), no lookup.
  oversize        n = 16,369 (single, and with one 5: OVERSIZE alone, no PAIRED) and n = 16,376 between good
                  fragments, and a good n = 16,368 fragment classified by the model (FRAG_MAX_SYM is buffered).
  probe_overrun   the 30 layout cases with S_c = line_count - ov_lines (the slice without its overlap): a probe whose
                  walk passes the lowered slice end stops there with overrun (km_probe, rtl.md §8). The model runs
                  with a lookup that returns (0, home, cells read before the end) when layout.probe_fits fails on the
                  lowered slice; PROBE_OVERRUN is then set on the CALL and every other CALL / TRACE field is the
                  model's.
  long_trace      fragment 0: 16,368 symbols of synth reads joined by N (> 1,024 TRACE records, more than the lane's
                  trace FIFO; Review Focus 3), then 720 synth fragments.
  long_probe      fragment 0: a 35-base read whose one lookup homes on the first cell of the table's longest run
                  (max_run = 38 occupied cells) with an absent key, so it reads max_run + 1 = 39 cells over 3-4 lines
                  (Review Focus 3); then 600 layout / synth fragments with the same read every 50th.
  taxon_err       the 240 synth cases with NODE_COUNT lowered: a fragment whose first 8 distinct taxa (the tally,
                  first-seen order) hold a key >= NODE_COUNT escalates (taxon 0, ESCALATE, counts kept; sticky
                  TAXON_ERR, rtl.md §7.1).
  depth_err       the 240 synth cases with parent[1] = 1 (a cycle at the root): every fragment with 2..8 distinct taxa
                  walks into it and escalates (sticky DEPTH_ERR, rtl.md §7.2).

The synth, layout and paired sets share one database (the same hash.k2d and taxo.k2d sha256, asserted): the directed
cases use the union of their sparse images (every line of the table but five, which no directed lookup reads: a
lookup that would raises MissingLine and the generator chooses another input). Every committed fragment reused here is
re-classified by the model on the union and must give its committed call_hex / trace_hex / lookups (asserted).
"""
from __future__ import annotations

import json
import os
import random
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))  # python -I does not add the script's directory

import tbprep  # noqa: E402
from kmer import classify, layout, reads, vecfmt  # noqa: E402
from kmer.cht import murmur_hash3  # noqa: E402

FRAG_MAX_SYM = 16368                    # km_pkg::FRAG_MAX_SYM (ruling G1-2)
TRACE_DEPTH = 1024                      # km_pkg::TRACE_DEPTH
F_CLASSIFIED, F_ESCALATE, F_OVERRUN, F_PAIRED, F_MALFORMED, F_OVERSIZE = 1, 2, 4, 8, 16, 32
ST_TAXON_ERR, ST_DEPTH_ERR = 1 << 3, 1 << 4
PARAMS = classify.Params(minimum_hit_groups=2, t_max=8)
SEED62 = 0x3ffffffff3333333 & ((1 << 62) - 1)
TOGGLE62 = 0x237e28c4271b5a2d
NAMES = ("malformed_mix", "oversize", "probe_overrun", "long_trace", "long_probe", "taxon_err", "depth_err")


# ------------------------------------------------------------------------------------------- databases

def load_cases(vec: Path, s: str) -> list[dict]:
    return json.loads((vec / s / "cases.json").read_text())["cases"]


def union_db(vec: Path) -> vecfmt.SparseDb:
    """The synth database with the images of the layout and paired sets merged in (one table, asserted)."""
    hdr = {s: json.loads((vec / s / "cases.json").read_text())["db_sha256"]["db"] for s in ("synth", "layout", "paired")}
    if not hdr["synth"] == hdr["layout"] == hdr["paired"]:
        raise SystemExit(f"synth / layout / paired databases differ: {hdr}")
    for f in ("opts.json", "layout.json", "taxonomy.hex"):
        t = {(vec / s / "db" / f).read_bytes() for s in ("synth", "layout", "paired")}
        if len(t) != 1:
            raise SystemExit(f"synth / layout / paired db/{f} differ")
    db = vecfmt.SparseDb(vec / "synth" / "db")
    for s in ("layout", "paired"):
        other = vecfmt.SparseDb(vec / s / "db")
        for c in range(layout.CHANNELS):
            for ln, data in other.images[c].items():
                if db.images[c].setdefault(ln, data) != data:
                    raise SystemExit(f"{s}: channel {c} line {ln} differs from synth's")
    return db


class Lookup:
    """classify.lookup replaced for a block: sparse_lookup on the images, optionally cut at a lowered slice end
    (probe_overrun). Records per-channel overruns."""

    def __init__(self, lowered: layout.Layout | None = None, full: layout.Layout | None = None):
        self.lowered, self.full = lowered, full
        self.ovr = [0, 0, 0, 0]
        self.any_ovr = False
        self._orig = None

    def __call__(self, sdb, hc):
        taxon, home, probed = vecfmt.sparse_lookup(sdb, hc)
        if self.lowered is not None:
            ch, _local = self.full.locate(home)
            first, count = self.lowered.slice(ch)
            end_line = first + count
            if (home + probed - 1) // 16 >= end_line:      # the walk passes the lowered slice end: km_probe stops
                self.ovr[ch] += 1
                self.any_ovr = True
                return 0, home, end_line * 16 - home
        return taxon, home, probed

    def __enter__(self):
        self._orig = classify.lookup
        classify.lookup = self
        return self

    def __exit__(self, *exc):
        classify.lookup = self._orig


# ------------------------------------------------------------------------------------------ fragments

def pack_syms(syms: list[int], reserved: int = 0) -> bytes:
    """arch.md 10.1 framing of an arbitrary symbol list (symbols 0-15), header bits [31:24] = reserved."""
    n = len(syms)
    body = bytearray((n + 1) // 2)
    for j, s in enumerate(syms):
        body[j // 2] |= (s & 15) << (4 * (j & 1))
    out = (n | reserved << 24).to_bytes(4, "little") + bytes(body)
    return out + b"\x00" * (-len(out) % 8)


def syms_of(mates: list[bytes]) -> list[int]:
    code = {c: i for i, c in enumerate(b"ACGTN")}
    out = [code[b] for b in mates[0]]
    if len(mates) == 2:
        out += [5] + [code[b] for b in mates[1]]
    return out


class Frag:
    def __init__(self, cid: str, frag: bytes, call: bytes, trace: list[bytes], lookups: list[tuple[int, int, int]],
                 head_cells: int = 0):
        self.cid, self.frag, self.call, self.trace, self.lookups = cid, frag, call, trace, lookups
        self.head_cells = head_cells

    def line(self, db: str) -> str:
        flags = int.from_bytes(self.call, "little") >> 112
        f = [self.cid, db, str((flags >> 3) & 1), str(len(self.frag)), self.frag.hex(), self.call.hex(),
             str(len(self.trace)), *[t.hex() for t in self.trace], str(len(self.lookups))]
        for ch, home, cells in self.lookups:
            f += [str(ch), str(home), str(cells)]
        return " ".join(f) + "\n"


def flagged(cid: str, frag: bytes, flag: int) -> Frag:
    """A MALFORMED or OVERSIZE fragment: CALL {0, 0, 0, flag}, END(0), no lookup (arch.md §10.2 / §10.3)."""
    return Frag(cid, frag, vecfmt.call_record(0, 0, 0, 0, flag), [vecfmt.trace_record(vecfmt.KIND_END, 0, 0)], [])


def classified(db, cid: str, mates: list[bytes], lk: Lookup | None = None) -> tuple[Frag, classify.Result]:
    lk = lk or Lookup()
    lk.any_ovr = False
    with lk:
        res = classify.classify_fragment(db, mates, PARAMS)
    e = vecfmt.expected_for(db.layout, res, len(mates) == 2, None)
    call = bytes.fromhex(e["call_hex"])
    if lk.any_ovr:
        v = int.from_bytes(call, "little") | F_OVERRUN << 112
        call = v.to_bytes(16, "little")
    looks = [(ch, home, cells) for (ch, _l, cells), home in zip(e["lookups"], e["lookup_home"])]
    head = max((c for _ch, _h, c in looks), default=0)
    return Frag(cid, reads.pack4(*mates) if len(mates) == 2 else reads.pack4(mates[0]), call,
                [bytes.fromhex(t) for t in e["trace_hex"]], looks, head), res


def committed(db, case: dict, lk: Lookup | None = None, check: bool = True) -> tuple[Frag, classify.Result]:
    """A committed case re-classified on `db`; with check, it must give its committed records and lookups."""
    mates = vecfmt.parse_fragment(case["fragment_hex"])
    if not case["paired"]:
        mates = mates[:1]
    fr, res = classified(db, case["id"], mates, lk)
    if fr.frag.hex() != case["fragment_hex"]:
        raise SystemExit(f"{case['id']}: repacked fragment differs")
    if check:
        e = case["expected"]
        want = [(ch, home, cells) for (ch, _l, cells), home in zip(e["lookups"], e["lookup_home"])]
        if fr.call.hex() != e["call_hex"] or [t.hex() for t in fr.trace] != e["trace_hex"] or fr.lookups != want:
            raise SystemExit(f"{case['id']}: the model on the union images disagrees with the committed case")
    return fr, res


def joined_reads(cases: list[dict], n: int, rng: random.Random) -> bytes:
    """n symbols of committed single-end reads joined by N (no k-mer spans a join, so every lookup is one of a
    committed read's and its line is stored)."""
    out = b""
    order = list(range(len(cases)))
    rng.shuffle(order)
    i = 0
    while len(out) < n:
        c = cases[order[i % len(order)]]
        i += 1
        if c["paired"]:
            continue
        out += vecfmt.parse_fragment(c["fragment_hex"])[0] + b"N"
    return out[:n]


# ---------------------------------------------------------------------------------------- long probe

def longest_run(db) -> tuple[int, int]:
    """(first cell, length) of the longest run of occupied cells on the extended index, all its lines stored."""
    cap, vm = db.capacity, (1 << db.value_bits) - 1
    best = (0, 0)
    start, length = None, 0
    for cell in range(cap):
        ch, _ = db.layout.locate(cell)
        try:
            v = db.read_cell(ch, cell)
        except vecfmt.MissingLine:
            start, length = None, 0
            continue
        if v & vm:
            if start is None:
                start, length = cell, 0
            length += 1
            if length > best[1]:
                best = (start, length)
        else:
            start, length = None, 0
    return best


def rc62(x: int) -> int:
    y = 0
    for _ in range(31):
        y = (y << 2) | (3 - (x & 3))
        x >>= 2
    return y


def long_probe_read(db, rng: random.Random) -> tuple[bytes, int, int]:
    """A 35-base read whose single k-mer's minimizer homes on the first cell of the longest run, key absent."""
    run0, run_len = longest_run(db)
    want_cells = run_len + 1
    cap = db.capacity
    for _attempt in range(50):
        while True:
            m = rng.getrandbits(62) & SEED62
            hc = murmur_hash3(m)
            if hc % cap == run0 and m < rc62(m):
                break
        x = "".join("ACGT"[(m >> (2 * (30 - i))) & 3] for i in range(31))
        for _t in range(2000):
            read = (x + "".join(rng.choice("ACGT") for _ in range(4))).encode()
            try:
                with Lookup():
                    res = classify.classify_fragment(db, [read], PARAMS)
            except vecfmt.MissingLine:
                break
            if res.lines_touched == [(run0, want_cells)]:
                return read, run0, want_cells
    raise SystemExit("long_probe: no read found")


# --------------------------------------------------------------------------------------------- writers

def db_files(db, csr: dict[str, int], parent: dict[int, int]) -> dict[str, bytes]:
    files = {"csr.txt": "".join(f"{k} {csr[k]:016x}\n" for k in tbprep.CSR_NAMES)}
    files["parent.txt"] = "".join(f"{i:08x} {p:08x}\n" for i, p in parent.items())
    for c, img in enumerate(db.images):
        files[f"img_c{c}.txt"] = "".join(f"{ln:08x} {int.from_bytes(img[ln], 'little'):0128x}\n" for ln in sorted(img))
    return {f"db/{k}": t.encode() for k, t in files.items()}


def base_csr(vec: Path, s: str) -> dict[str, int]:
    d = vec / s / "db"
    return tbprep.csr_values(json.loads((d / "opts.json").read_text()), json.loads((d / "layout.json").read_text()))


def set_files(frags: list[Frag], db, csr, parent, expect: dict[str, list[int]]) -> dict[str, bytes]:
    files = {"cases.txt": "".join(f.line("db") for f in frags).encode()}
    files.update(db_files(db, csr, parent))
    files["expect.txt"] = "".join(f"{k} {' '.join(str(v) for v in vs)}\n" for k, vs in expect.items()).encode()
    return files


def escalated(fr: Frag) -> Frag:
    v = int.from_bytes(fr.call, "little")
    flags = (v >> 112) & (F_PAIRED | F_OVERRUN) | F_ESCALATE
    kmers, hg = (v >> 64) & 0xFFFFFF, (v >> 88) & 0xFFFFFF
    return Frag(fr.cid, fr.frag, vecfmt.call_record(0, 0, kmers, hg, flags), fr.trace, fr.lookups, fr.head_cells)


def first_seen(taxa: list[int]) -> list[int]:
    out: list[int] = []
    for t in taxa:
        if t and t not in (classify.AMBIG, classify.MATE) and t not in out:
            out.append(t)
    return out


# ------------------------------------------------------------------------------------------------ cases

def build(vec: Path) -> dict[str, dict[str, bytes]]:
    rng = random.Random(20261216)
    db = union_db(vec)
    synth, lay_cases = load_cases(vec, "synth"), load_cases(vec, "layout")
    csr0 = base_csr(vec, "synth")
    parent0 = dict(db.taxonomy.parent)
    tbprep.check_single_root(parent0)
    out: dict[str, dict[str, bytes]] = {}
    sfr = [committed(db, c) for c in synth]          # (Frag, Result) of every synth case, checked
    no_ovr = {"PROBE_OVR": [0, 0, 0, 0], "STATUS_ERR": [0]}

    # malformed_mix ------------------------------------------------------------------------------------
    def good(i):
        return sfr[i][0]
    bases = syms_of(vecfmt.parse_fragment(synth[10]["fragment_hex"]))
    f = [good(0)]
    f.append(flagged("mal_res_n40", pack_syms(bases[:40], reserved=0x01), F_MALFORMED)); f.append(good(1))
    f.append(flagged("mal_res_n0_ff", pack_syms([], reserved=0xFF), F_MALFORMED)); f.append(good(2))
    s = list(bases); s[len(s) // 2] = 9
    f.append(flagged("mal_sym9_mid", pack_syms(s), F_MALFORMED)); f.append(good(3))
    s = list(bases); s[-1] = 15
    f.append(flagged("mal_sym15_last", pack_syms(s), F_MALFORMED)); f.append(good(4))
    s = list(bases); s[20] = 5; s[60] = 5
    f.append(flagged("mal_two5", pack_syms(s), F_MALFORMED)); f.append(good(5))
    s = list(bases[:50]) + [5] + list(bases[50:]); s[90] = 8          # one 5 seen, then a reserved symbol
    f.append(flagged("mal_one5_then_sym8", pack_syms(s), F_MALFORMED)); f.append(good(6))
    s = [rng.randrange(4) for _ in range(FRAG_MAX_SYM + 1)]
    f.append(flagged("mal_res_n16369", pack_syms(s, reserved=0x02), F_MALFORMED)); f.append(good(7))
    for i in range(8, 24):                            # more good ones after, so the lanes are busy around them
        f.append(good(i))
    out["malformed_mix"] = set_files(f, db, csr0, parent0, no_ovr)

    # oversize -----------------------------------------------------------------------------------------
    f = [good(30)]
    f.append(flagged("ovs_n16369", pack_syms([rng.randrange(4) for _ in range(FRAG_MAX_SYM + 1)]), F_OVERSIZE))
    f.append(good(31))
    s = [rng.randrange(4) for _ in range(FRAG_MAX_SYM + 1)]; s[8000] = 5
    f.append(flagged("ovs_n16369_one5", pack_syms(s), F_OVERSIZE)); f.append(good(32))
    s = [rng.randrange(5) for _ in range(FRAG_MAX_SYM + 8)]; s[100] = 12   # symbols of an OVERSIZE are not examined
    f.append(flagged("ovs_n16376_sym12", pack_syms(s), F_OVERSIZE)); f.append(good(33))
    seq = joined_reads(synth, FRAG_MAX_SYM, rng)
    big, _ = classified(db, "good_n16368", [seq])
    if len(big.frag) != 8192:
        raise SystemExit("good_n16368 is not 8,192 bytes")
    f.append(big)
    for i in range(34, 44):
        f.append(good(i))
    out["oversize"] = set_files(f, db, csr0, parent0, no_ovr)

    # probe_overrun ------------------------------------------------------------------------------------
    ldb = vecfmt.SparseDb(vec / "layout" / "db")
    lj = json.loads((vec / "layout" / "db" / "layout.json").read_text())
    lowered = layout.Layout(lj["capacity"], 0)
    lk = Lookup(lowered, ldb.layout)
    f = [committed(ldb, c, lk, check=False)[0] for c in lay_cases]
    csr = dict(base_csr(vec, "layout"))
    for c in range(4):
        csr[f"S{c}"] = lowered.slice(c)[1]
        if csr[f"S{c}"] != ldb.layout.slice(c)[1] - lj["ov_lines"]:
            raise SystemExit("probe_overrun: lowered slice")
    if sum(lk.ovr) < 4 or sum(1 for x in lk.ovr if x) < 3:
        raise SystemExit(f"probe_overrun: too few overruns {lk.ovr}")
    nflag = sum(1 for x in f if int.from_bytes(x.call, "little") >> 112 & F_OVERRUN)
    lfiles = {"cases.txt": "".join(x.line("db") for x in f).encode()}
    lfiles.update(db_files(ldb, csr, dict(ldb.taxonomy.parent)))
    lfiles["expect.txt"] = (f"PROBE_OVR {' '.join(map(str, lk.ovr))}\nSTATUS_ERR 0\nOVR_CALLS {nflag}\n").encode()
    out["probe_overrun"] = lfiles

    # long_trace ---------------------------------------------------------------------------------------
    for attempt in range(20):
        seq = joined_reads(synth, FRAG_MAX_SYM, rng)
        head, _ = classified(db, "long_trace_head", [seq])
        if len(head.trace) - 1 >= TRACE_DEPTH + 100:
            break
    else:
        raise SystemExit("long_trace: no fragment with enough TRACE records")
    f = [head] + [sfr[i % 240][0] for i in range(720)]
    out["long_trace"] = set_files(f, db, csr0, parent0,
                                  dict(no_ovr, HEAD_TRACE=[len(head.trace) - 1], HEAD_CELLS=[head.head_cells]))

    # long_probe ---------------------------------------------------------------------------------------
    read, run0, cells = long_probe_read(db, rng)
    lp, _ = classified(db, "long_probe_head", [read])
    lfr = [committed(db, c)[0] for c in lay_cases]
    f = [lp]
    for i in range(1, 601):
        f.append(lp if i % 50 == 0 else (lfr[i % len(lfr)] if i % 2 else sfr[i % 240][0]))
    out["long_probe"] = set_files(f, db, csr0, parent0,
                                  dict(no_ovr, HEAD_CELLS=[cells], RUN=[run0, cells - 1]))

    # taxon_err ----------------------------------------------------------------------------------------
    keys = [first_seen(res.taxa)[:8] for _fr, res in sfr]
    best = None
    for nc in range(2, csr0["NODE_COUNT"]):
        bad = sum(1 for k in keys if k and max(k) >= nc)
        okd = sum(1 for k in keys if k and max(k) < nc)
        if bad >= 30 and okd >= 30 and (best is None or abs(bad - okd) < best[1]):
            best = (nc, abs(bad - okd))
    if best is None:
        raise SystemExit("taxon_err: no NODE_COUNT splits the synth cases")
    nc = best[0]
    f = [escalated(fr) if k and max(k) >= nc else fr for (fr, _r), k in zip(sfr, keys)]
    out["taxon_err"] = set_files(f, db, dict(csr0, NODE_COUNT=nc), parent0,
                                 {"PROBE_OVR": [0, 0, 0, 0], "STATUS_ERR": [ST_TAXON_ERR],
                                  "ESC_CALLS": [sum(1 for k in keys if k and max(k) >= nc)]})

    # depth_err ----------------------------------------------------------------------------------------
    par = dict(parent0)
    par[1] = 1
    nd = [len(res.hit_counts) for _fr, res in sfr]
    f = [escalated(fr) if 2 <= d <= 8 else fr for (fr, _r), d in zip(sfr, nd)]
    if sum(1 for d in nd if 2 <= d <= 8) < 30:
        raise SystemExit("depth_err: too few fragments walk")
    out["depth_err"] = set_files(f, db, csr0, par,
                                 {"PROBE_OVR": [0, 0, 0, 0], "STATUS_ERR": [ST_DEPTH_ERR],
                                  "ESC_CALLS": [sum(1 for d in nd if 2 <= d <= 8)]})
    return out


def write(out_dir: Path, sets: dict[str, dict[str, bytes]]) -> None:
    files = {f"{name}/{rel}": data for name, fs in sets.items() for rel, data in fs.items()}
    files["LIST.txt"] = "".join(f"{n}\n" for n in sets).encode()
    for rel, data in files.items():
        tbprep._replace(out_dir / rel, data)
    tbprep._replace(out_dir / "MANIFEST.sha256", vecfmt.manifest_text(files).encode())


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        print(__doc__.split("\n\n")[1], file=sys.stderr)
        return 2
    vec, out = Path(argv[0]), Path(argv[1])
    sets = build(vec)
    if tuple(sets) != NAMES:
        raise SystemExit(f"case list {tuple(sets)} != {NAMES}")
    for fs in sets.values():
        n = fs["cases.txt"].count(b"\n")
        fs["expect.txt"] += f"N_FRAGS {n}\n".encode()
    write(out, sets)
    for name, fs in sets.items():
        n = fs["cases.txt"].count(b"\n")
        exp = fs["expect.txt"].decode().strip().replace("\n", "; ")
        print(f"GEN_DIRECTED {name} {n} fragments ({exp})")
    print(f"GEN_DIRECTED OK {len(sets)} cases")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
