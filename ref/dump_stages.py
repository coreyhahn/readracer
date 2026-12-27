# SPDX-License-Identifier: Apache-2.0
"""Per-stage vectors of one committed vector set, for the unit testbenches (kmer Gate 1 Task 2; docs/rtl.md §9.1).

    kmpy ref/dump_stages.py <set_dir> <out_dir>      e.g. tb/vectors/synth tb/gen/synth

reads the committed set <set_dir> (format: the docstring of ref/kmer/vecfmt.py; checked against its MANIFEST.sha256
first) and writes <out_dir>/stages/ (git-ignored under tb/gen/): the eight files below and MANIFEST.sha256
("<sha256>  <file>", sorted). Nothing else in <out_dir> is touched (ref/tbprep.py writes beside it).

Every stage is derived by the docs/rtl.md rule for that stage, and the whole case is then replayed and compared with
the reference model (classify.classify_fragment over the set's sparse images) and with the case's stored records. Any
disagreement raises StageMismatch and nothing is written for the set (ruling G1-12: the model is never edited).

File format. Line 1 is "# " + the column names; then one record per line, fields separated by one space, "\\n" line
ends. Column 1 is the case id (cases.json "id"); every other field is lower-case hexadecimal without "0x", zero-padded
to the width given below (a SystemVerilog $fscanf "%s %h %h ..." reads it). Records are in case order (the set's), and
within a case in stream order. Encodings are km_pkg's: event kinds EV_GROUP 0, EV_REP 1, EV_AMBIG 2, EV_MATE 3,
EV_FEND 4; token kinds TK_LOOKUP 0, TK_ZERO 1, TK_REP 2, TK_AMBIG 3, TK_MATE 4, TK_FEND 5; fragment flags
frag_flags_t = {malformed [2], oversize [1], paired [0]}; CALL flags arch.md §10.2 (CLASSIFIED 0x1, ESCALATE 0x2,
PROBE_OVERRUN 0x4, PAIRED 0x8, MALFORMED 0x10, OVERSIZE 0x20).

  scan.txt    case mate pos amb minimizer            one per k-mer item (docs/rtl.md §5.1)
                mate 1 digit (0, 1); pos 6: the item's index in the FRAGMENT, both mates counted, the border not (the
                same numbering as events.txt); amb 1 (1 = ambiguous); minimizer 16: the 62-bit minimizer of a
                non-ambiguous item (toggle removed, = scanner.minimizers), 0 for an ambiguous item (the RTL's mm is
                then don't-care). A case with no items has no line.
  events.txt  case kind pos mm flags                 one per docs/rtl.md §5.3 event
                kind 1; pos 6 (EV_MATE: the index of mate 2's first item; EV_FEND: kmer_count); mm 16 (EV_GROUP
                only, else 0); flags 1: frag_flags_t on EV_FEND, else 0. A segment's length is the next event's pos
                minus its own. Every case ends with exactly one EV_FEND.
  hash.txt    case mm hc skip                         one per EV_GROUP, in event order
                mm 16; hc 16 = fmix64(mm) (cht.murmur_hash3); skip 1 = (hc < MAH), unsigned (docs/rtl.md §4.2, km_tokq)
  home.txt    case hc home_cell keyfield channel local_line off      one per LOOKUP (a GROUP with skip 0), in order
                hc 16; home_cell 8 = hc % C; keyfield 8 = hc[63:32] & ~VMASK; channel 1 and local_line 7 =
                layout.Layout.locate(home_cell); off 1 = home_cell % 16 (docs/rtl.md §4.2, D7)
  probe.txt   case channel local_line off keyfield taxon cells overrun   one per LOOKUP, parallel to home.txt
                the km_probe request (channel 1, local_line 7, off 1, keyfield 8) and its result: taxon 8, cells 4
                (cells read, the terminating one included; the extended index, docs/rtl.md §8), overrun 1
  tokens.txt  case kind len taxon                     one per docs/rtl.md §6.1 token, in token order
                kind 1; len 6 (items; TK_MATE and TK_FEND 0); taxon 8, RESOLVED: the probe result for TK_LOOKUP,
                last_taxon for TK_REP, 0 for the rest. Consecutive SKIP groups are one TK_ZERO.
  tally.txt   case D overflow kmer_count hit_groups (taxon count)xD     one per case: the km_replay -> km_vote request
                D 1 (0..8); overflow 1 (a ninth distinct taxon was seen); kmer_count 6; hit_groups 6; then D pairs
                taxon 8, count 6 in first-seen order (after an overflow the eight held keys keep counting, §6.3)
  vote.txt    case call flags                         one per case: CALL taxon 8 and flags 4 (arch.md §10.2)

The CALL record of a case is vecfmt.call_record(read_index, call, kmer_count, hit_groups, flags) from vote.txt and
tally.txt; its TRACE / END records are tokens.txt replayed with the docs/rtl.md §6.3 merge rule.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))  # python -I does not add the script's directory

import tbprep  # noqa: E402
from kmer import classify, scanner, vecfmt  # noqa: E402
from kmer.cht import murmur_hash3  # noqa: E402

FILES = ("scan", "events", "hash", "home", "probe", "tokens", "tally", "vote")
COLUMNS = {
    "scan": "case mate pos amb minimizer",
    "events": "case kind pos mm flags",
    "hash": "case mm hc skip",
    "home": "case hc home_cell keyfield channel local_line off",
    "probe": "case channel local_line off keyfield taxon cells overrun",
    "tokens": "case kind len taxon",
    "tally": "case D overflow kmer_count hit_groups (taxon count)xD",
    "vote": "case call flags",
}

# km_pkg (docs/rtl.md §2.2) and the scanner constants of ruling G1-5
EV_GROUP, EV_REP, EV_AMBIG, EV_MATE, EV_FEND = range(5)
TK_LOOKUP, TK_ZERO, TK_REP, TK_AMBIG, TK_MATE, TK_FEND = range(6)
RK_TAXON, RK_AMBIG, RK_MATE, RK_END = range(4)
FL_MALFORMED, FL_OVERSIZE, FL_PAIRED = 4, 2, 1  # frag_flags_t
F_CLASSIFIED, F_ESCALATE, F_PROBE_OVERRUN, F_PAIRED, F_MALFORMED, F_OVERSIZE = 1, 2, 4, 8, 16, 32
K, L = 35, 31
SEED, TOGGLE62 = 0x3FFFFFFFF3333333, 0x237E28C4271B5A2D
T_MAX = 8
MAX_DEPTH = 31
_INF = 1 << 62  # an invalid l-mer's candidate: the 63rd bit (docs/rtl.md §5.1)
_M32 = 0xFFFFFFFF


class StageMismatch(RuntimeError):
    """A docs/rtl.md stage rule disagrees with the reference model or with the stored vector (ruling G1-12)."""


# ------------------------------------------------------------------------------------------------ stages

def scan_mate(seq: bytes) -> list[tuple[int, int]]:
    """docs/rtl.md §5.1, the windowed formulation: [(amb, minimizer)] per k-mer item of one mate (minimizer 0 when
    ambiguous)."""
    lmask = (1 << 2 * L) - 1
    run = 0
    fwd = rc = 0
    cand: list[int] = []
    out = []
    for e, ch in enumerate(seq):
        b = scanner.BASE_CODE[ch]
        if b < 4:
            run += 1
            fwd = ((fwd << 2) | b) & lmask
            rc = (rc >> 2) | ((3 - b) << 2 * (L - 1))
        else:
            run = 0
        cand.append(((min(fwd, rc) & SEED) ^ TOGGLE62) if run >= L else _INF)
        if e >= K - 1:
            if run < K - 1:
                out.append((1, 0))
            else:
                m = min(cand[e - (K - L):e + 1])
                if m >= _INF:
                    raise StageMismatch("a non-ambiguous item without a valid l-mer")  # cannot happen if §5.1 holds
                out.append((0, m ^ TOGGLE62))
    return out


def events_of(mates_items: list[list[tuple[int, int]]], flags: int) -> list[tuple[int, int, int, int]]:
    """docs/rtl.md §5.3: (kind, pos, mm, flags) from the items of each mate."""
    ev = []
    pos = 0
    for m, items in enumerate(mates_items):
        if m == 1:
            ev.append((EV_MATE, pos, 0, 0))
        last_mm = None  # last_minimizer = UINT64_MAX at each mate's start (classify.cc:830)
        prev_amb = None  # None: the mate's first item
        for amb, mm in items:
            if amb:
                if prev_amb is None or not prev_amb:
                    ev.append((EV_AMBIG, pos, 0, 0))
            else:
                if mm != last_mm:
                    ev.append((EV_GROUP, pos, mm, 0))
                elif prev_amb:
                    ev.append((EV_REP, pos, 0, 0))
                last_mm = mm
            prev_amb = bool(amb)
            pos += 1
    ev.append((EV_FEND, pos, 0, flags))
    return ev


def home_of(hc: int, v: dict, lay) -> tuple[int, int, int, int, int]:
    """docs/rtl.md §4.2 and D7: (home_cell, keyfield, channel, local_line, off)."""
    home = hc % v["C"]
    keyfield = (hc >> 32) & ~v["VMASK"] & _M32
    ch, local = lay.locate(home)
    line = home // 16
    if ch != (line >= v["L1"]) + (line >= v["L2"]) + (line >= v["L3"]) or \
            local != line - (0, v["L1"], v["L2"], v["L3"])[ch]:
        raise StageMismatch(f"home cell {home}: the L1..L3 compare disagrees with layout.locate")
    return home, keyfield, ch, local, home % 16


def probe_of(sdb: vecfmt.SparseDb, v: dict, ch: int, local: int, off: int, keyfield: int) -> tuple[int, int, int]:
    """docs/rtl.md §8 on the channel's image: (taxon, cells, overrun)."""
    s, vmask = v[f"S{ch}"], v["VMASK"]
    cells = 0
    while True:
        if local >= s:
            return 0, cells, 1
        data = sdb.images[ch].get(local)
        if data is None:
            raise vecfmt.MissingLine(f"channel {ch} local line {local} is not stored")
        for j in range(off, 16):
            cell = int.from_bytes(data[4 * j:4 * j + 4], "little")
            if (cell & vmask) == 0 or (cell & ~vmask & _M32) == keyfield:
                return cell & vmask, cells + j - off + 1, 0
        cells += 16 - off
        local, off = local + 1, 0


def replay(tokens: list[tuple[int, int, int]]) -> dict:
    """docs/rtl.md §6.3 over resolved tokens (kind, len, taxon): TRACE records, the bounded tally, counts, and the
    per-item taxa list (classify's constants) for the model comparison."""
    runs: list[list] = []
    taxa: list[int] = []
    keys: list[int] = []
    cnt: dict[int, int] = {}
    full: dict[int, int] = {}  # the unbounded tally (first-seen order), for the model comparison only
    overflow = kmer_count = hit_groups = 0
    for kind, n, taxon in tokens:
        kmer_count += n
        if kind == TK_FEND:
            break
        if kind == TK_MATE:
            runs.append([(RK_MATE, 0), 1])
            taxa.append(classify.MATE)
            continue
        if kind == TK_AMBIG:
            code = (RK_AMBIG, 0)
            taxa += [classify.AMBIG] * n
        else:
            code = (RK_TAXON, taxon)
            taxa += [taxon] * n
            if kind == TK_LOOKUP and taxon:
                hit_groups += 1
            if taxon:
                full[taxon] = full.get(taxon, 0) + n
                if taxon in cnt:
                    cnt[taxon] += n
                elif len(keys) < T_MAX:
                    keys.append(taxon)
                    cnt[taxon] = n
                else:
                    overflow = 1
        if runs and runs[-1][0] == code:
            runs[-1][1] += n
        else:
            runs.append([code, n])
    recs = [vecfmt.trace_record(k, t, n).hex() for (k, t), n in runs] + \
        [vecfmt.trace_record(RK_END, 0, len(runs)).hex()]
    return {"trace_hex": recs, "tally": [(k, cnt[k]) for k in keys], "overflow": overflow,
            "kmer_count": kmer_count, "hit_groups": hit_groups, "taxa": taxa, "full": full}


def vote(tally: list[tuple[int, int]], overflow: int, hit_groups: int, lane_fl: int, v: dict, parent,
         min_hit_groups: int) -> tuple[int, int]:
    """docs/rtl.md §7 (km_vote): (call, CALL flags). lane_fl uses the CALL flag bits PAIRED / PROBE_OVERRUN /
    MALFORMED / OVERSIZE."""
    flags = lane_fl & (F_PAIRED | F_PROBE_OVERRUN)
    if lane_fl & (F_MALFORMED | F_OVERSIZE):
        return 0, lane_fl & (F_MALFORMED | F_OVERSIZE)
    escalate = False
    call = 0
    if any(t >= v["NODE_COUNT"] for t, _c in tally):  # TAXON_ERR
        escalate = True
    elif overflow:
        escalate = True
    elif len(tally) == 1:
        call = tally[0][0]
    elif len(tally) >= 2:
        paths = []
        for t, _c in tally:
            p = []
            n = t
            while n and len(p) < MAX_DEPTH + 1:
                p.append(n)
                n = int(parent[n])
            if n:  # DEPTH_ERR: not at 0 after 32 nodes
                escalate = True
                break
            paths.append(p)
        if not escalate:
            scores = [sum(c for k, c in tally if k in set(p)) for p in paths]
            best = max(scores)
            tied = [paths[i] for i, s in enumerate(scores) if s == best]
            d = 0  # deepest depth (from the root) common to every tied path
            while all(len(p) > d + 1 for p in tied) and len({p[len(p) - 2 - d] for p in tied}) == 1:
                d += 1
            if len({p[len(p) - 1] for p in tied}) != 1:
                raise StageMismatch("tied paths do not share a root")
            call = tied[0][len(tied[0]) - 1 - d]
    if escalate:
        return 0, flags | F_ESCALATE
    if call and hit_groups < min_hit_groups:
        call = 0
    return call, flags | (F_CLASSIFIED if call else 0)


# ------------------------------------------------------------------------------------------------ one case

def stage_case(sdb: vecfmt.SparseDb, v: dict, case: dict, params: classify.Params) -> dict[str, list[str]]:
    """The stage rows of one case (without the case id), checked against classify_fragment and the stored vector."""
    cid = case["id"]

    def bad(what):
        raise StageMismatch(f"{case.get('_set', '')}/{cid}: {what}")

    mates = vecfmt.parse_fragment(case["fragment_hex"])
    paired = len(mates) == 2
    if paired != case["paired"]:
        bad("paired disagrees with fragment_hex")
    # the reference model first: a MissingLine here is the vector's problem; one in the stages below is a stage
    # rule reading a line the model never reads, i.e. a disagreement
    with vecfmt.patched_lookup():
        res = classify.classify_fragment(sdb, mates, params)
    try:
        return _stages(sdb, v, case, params, mates, res, bad)
    except vecfmt.MissingLine as e:
        bad(f"a stage rule read a line the model does not: {e}")


def _stages(sdb, v, case, params, mates, res, bad) -> dict[str, list[str]]:
    paired = len(mates) == 2
    rows: dict[str, list[str]] = {f: [] for f in FILES}

    # scan (§5.1), checked item by item against the reference scanner
    items = []
    for m, seq in enumerate(mates):
        mine = scan_mate(seq)
        ref = [(int(mm is None), 0 if mm is None else mm) for mm, _p in scanner.minimizers(seq, sdb.opts)]
        if mine != ref:
            i = next((j for j, (a, b) in enumerate(zip(mine, ref)) if a != b), min(len(mine), len(ref)))
            bad(f"mate {m}: the §5.1 windowed scan disagrees with scanner.minimizers at item {i} "
                f"({len(mine)} vs {len(ref)} items)")
        items.append(ref)
    pos = 0
    for m, its in enumerate(items):
        for amb, mm in its:
            rows["scan"].append(f"{m:x} {pos:06x} {amb:x} {mm:016x}")
            pos += 1

    # events (§5.3)
    ev = events_of(items, FL_PAIRED if paired else 0)
    rows["events"] = [f"{k:x} {p:06x} {mm:016x} {fl:x}" for k, p, mm, fl in ev]

    # hash, home, probe, tokens (§4, §6.1, §8)
    tokens: list[tuple[int, int, int]] = []
    lookups: list[tuple[int, int]] = []  # (home cell, cells) in token order
    overrun = 0
    last_taxon = 0
    groups = skips = 0
    for i, (kind, p, mm, fl) in enumerate(ev):
        n = ev[i + 1][1] - p if kind != EV_FEND else 0
        if kind == EV_GROUP:
            groups += 1
            hc = murmur_hash3(mm)
            skip = int(hc < v["MAH"])
            rows["hash"].append(f"{mm:016x} {hc:016x} {skip:x}")
            if skip:
                skips += 1
                last_taxon = 0
                if tokens and tokens[-1][0] == TK_ZERO:
                    tokens[-1] = (TK_ZERO, tokens[-1][1] + n, 0)
                else:
                    tokens.append((TK_ZERO, n, 0))
                continue
            home, keyfield, ch, local, off = home_of(hc, v, sdb.layout)
            taxon, cells, ovr = probe_of(sdb, v, ch, local, off, keyfield)
            if cells >= 1 << 16:
                bad(f"a probe of {cells} cells exceeds the 16-bit cells field")
            rows["home"].append(f"{hc:016x} {home:08x} {keyfield:08x} {ch:x} {local:07x} {off:x}")
            rows["probe"].append(f"{ch:x} {local:07x} {off:x} {keyfield:08x} {taxon:08x} {cells:04x} {ovr:x}")
            overrun |= ovr
            last_taxon = taxon
            lookups.append((home, cells))
            tokens.append((TK_LOOKUP, n, taxon))
        elif kind == EV_REP:
            tokens.append((TK_REP, n, last_taxon))
        elif kind == EV_AMBIG:
            tokens.append((TK_AMBIG, n, 0))
        elif kind == EV_MATE:
            if n:
                bad("a MATE event with a nonzero length")
            tokens.append((TK_MATE, 0, 0))
        else:
            tokens.append((TK_FEND, 0, 0))
    rows["tokens"] = [f"{k:x} {n:06x} {t:08x}" for k, n, t in tokens]

    # replay (§6.3) and vote (§7)
    r = replay(tokens)
    d = len(r["tally"])
    rows["tally"] = [f"{d:x} {r['overflow']:x} {r['kmer_count']:06x} {r['hit_groups']:06x}" +
                     "".join(f" {t:08x} {c:06x}" for t, c in r["tally"])]
    lane_fl = (F_PAIRED if paired else 0) | (F_PROBE_OVERRUN if overrun else 0)
    call, flags = vote(r["tally"], r["overflow"], r["hit_groups"], lane_fl, v, sdb.taxonomy.parent,
                       params.minimum_hit_groups)
    rows["vote"] = [f"{call:08x} {flags:04x}"]

    # G1-12: the reference model, then the stored vector
    checks = [
        ("per-item taxa", r["taxa"], res.taxa),
        ("kmer_count", r["kmer_count"], res.minimizer_count),
        ("kmer_count = FEND pos", r["kmer_count"], ev[-1][1]),
        ("hit_groups", r["hit_groups"], res.hit_groups),
        ("unbounded tally (first-seen order)", list(r["full"].items()), list(res.hit_counts.items())),
        ("lookups (home cell, cells) in token order", lookups, list(res.lines_touched)),
        ("GROUP events = classify's LOOKUP + SKIP tokens", groups, len(res.lines_touched) + res.skipped_minhash),
        ("SKIP groups", skips, res.skipped_minhash),
        ("REPEAT items", sum(1 for its in items for a, _ in its if not a) - groups, res.repeats),
        ("escalate", bool(flags & F_ESCALATE), res.escalate),
        ("call", call, res.call),
        ("probe overrun", overrun, 0),
    ]
    for what, got, want in checks:
        if got != want:
            bad(f"{what}: stage rule {got!r}, model {want!r}")
    e = case["expected"]
    if r["trace_hex"] != e["trace_hex"]:
        bad(f"TRACE / END records differ from the vector: {r['trace_hex']} vs {e['trace_hex']}")
    call_hex = vecfmt.call_record(0, call, r["kmer_count"], r["hit_groups"], flags).hex()
    if call_hex != e["call_hex"]:
        bad(f"CALL record {call_hex} differs from the vector's {e['call_hex']}")
    return rows


# ------------------------------------------------------------------------------------------------ one set

def dump_set(set_dir: Path, out_dir: Path) -> int:
    """Write set_dir's stage files into out_dir/stages/. Returns the number of cases. Raises StageMismatch (nothing
    written) if any case disagrees."""
    set_dir, out_dir = Path(set_dir), Path(out_dir)
    drift, hdr = vecfmt.check_set(set_dir)
    if drift:
        raise StageMismatch(f"{set_dir}: files differ from MANIFEST.sha256: {drift}")
    p = hdr["params"]
    if p["t_max"] != T_MAX:
        raise ValueError(f"{set_dir}: t_max {p['t_max']} is not the RTL's T_MAX {T_MAX}")
    params = classify.Params(minimum_hit_groups=p["minimum_hit_groups"], t_max=p["t_max"])
    dbs: dict[str, tuple] = {}
    out = {f: [f"# {COLUMNS[f]}"] for f in FILES}
    for case in hdr["cases"]:
        cid = case["id"]
        if not cid or any(ch.isspace() for ch in cid) or cid.startswith("#"):
            raise ValueError(f"case id {cid!r} cannot be the first field of a stage line")
        if case["db"] not in dbs:
            d = set_dir / case["db"]
            opts = json.loads((d / "opts.json").read_text())
            sdb = vecfmt.SparseDb(d)
            o = sdb.opts
            if (o.k, o.l, o.spaced_seed_mask & ((1 << 2 * L) - 1), o.toggle_mask & ((1 << 2 * L) - 1)) != \
                    (K, L, SEED, TOGGLE62) or opts["key_bits"] + opts["value_bits"] != 32:
                raise ValueError(f"{d}: not a database the RTL takes (k, l, seed, toggle of G1-5; key + value bits 32)")
            dbs[case["db"]] = (sdb, tbprep.csr_values(opts, json.loads((d / "layout.json").read_text())))
        sdb, v = dbs[case["db"]]
        rows = stage_case(sdb, v, dict(case, _set=set_dir.name), params)
        for f in FILES:
            out[f] += [f"{cid} {r}" for r in rows[f]]
    files = {f"{f}.txt": ("\n".join(out[f]) + "\n").encode() for f in FILES}
    sd = out_dir / "stages"
    sd.mkdir(parents=True, exist_ok=True)
    for name, data in files.items():
        (sd / name).write_bytes(data)
    (sd / "MANIFEST.sha256").write_text(vecfmt.manifest_text(files))
    return len(hdr["cases"])


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        print(__doc__.split("\n\n")[1], file=sys.stderr)
        return 2
    set_dir, out_dir = Path(argv[0]), Path(argv[1])
    n = dump_set(set_dir, out_dir)
    counts = " ".join(f"{f}={len((out_dir / 'stages' / f'{f}.txt').read_text().splitlines()) - 1}" for f in FILES)
    print(f"DUMP_STAGES {set_dir.name} {n} cases {counts}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
