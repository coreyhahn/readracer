# SPDX-License-Identifier: Apache-2.0
"""Task 13 Step 1: the throughput-simulation input sets of the kmer core (Gate 1).

  kmpy ref/perf_set.py [--sets hmp,zymo] [--n 10000] [--out tb/gen] [--counts-json FILE] [--no-verify]
  kmpy ref/perf_set.py --single-end mate1|both [--sets ...] --n 20000 ...       (Gate 2: single-end fragments)
  kmpy ref/perf_set.py --name NAME --db DIR --fq1 F1 --fq2 F2 --n N --out DIR   (any paired FASTQ pair and database)

Each set is the first N pairs of a paired FASTQ cut (the pinned 1,000,000-pair cuts of hmp_mock and zymo_mock under
data/reads), classified by the model against the main index, written in the COMMITTED VECTOR-SET FORMAT
(ref/kmer/vecfmt.py: cases.json, db/{opts.json, layout.json, taxonomy.hex, image_c0..3.hex}, MANIFEST.sha256;
taxonomy nodes "needed"), into <out>/perf_hmp and <out>/perf_zymo (tb/gen is git-ignored; nothing here is
committed). ref/tbprep.py converts them like any other set. The sets are built through gen_vectors' own planner
and realiser (SparseDb, touched_lines, expected_for, write_set); the one difference is the per-image size limit
of the committed sets (1 MiB), which does not apply to a throughput set and is lifted.

SINGLE-END (--single-end, Gate 2): the same cuts, --n counts READS, every case is one read (paired false).
"mate1" = mate 1 of the first n pairs (the fragments of arch.md §11's `_se` statistics) -> <out>/perf_<s>_se;
"both" = mates 1 and 2 of the first n / 2 pairs, in that order (n = 20000: exactly the reads of the 10,000-pair
sets) -> <out>/perf_<s>_se12.

NO ORACLE LINE. A throughput set checks the RTL against the model's records, not against Kraken 2 (the oracle
agreement of the model is the committed sets' business), so the sets are written the way
``gen_vectors.py --provisional`` writes them: header ``"oracle": null`` and every case's
``expected.oracle_line`` null. vecfmt.replay_set and check_set accept that (the oracle-line comparison is
skipped when the stored line is null); this script runs replay_set over each written set (the "sparse and
sufficient" test) unless --no-verify is given, and reports its mismatches (must be none).

Memory: the sparse images hold every touched line of the main index (memory-mapped, never read whole); run under
agentctl with --mem 40G.
"""
from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import gen_vectors as gv  # noqa: E402
from kmer import vecfmt  # noqa: E402
from kmer.vecfmt import CORE, GenerationError  # noqa: E402

PRESETS = {  # set name -> (reads dir name, FASTQ stem)
    "hmp": ("perf_hmp", "hmp_mock"),
    "zymo": ("perf_zymo", "zymo_mock"),
}
SE_SUFFIX = {"": "", "mate1": "_se", "both": "_se12"}  # --single-end mode -> set name suffix
FLAG_NAMES = ((1, "CLASSIFIED"), (2, "ESCALATE"), (4, "PROBE_OVERRUN"), (8, "PAIRED"), (16, "MALFORMED"))


def pinned_sha256(fq: Path) -> str:
    """sha256 of the FASTQ, checked against the pinned <file>.sha256 beside it (refuse on mismatch). A file with no
    pin is hashed and recorded as is (the generic --name mode on a test input)."""
    got = vecfmt.sha256_file(fq)
    pin = fq.with_name(fq.name + ".sha256")
    if pin.exists():
        want = pin.read_text().split()[0]
        if want != got:
            raise GenerationError(f"{fq}: sha256 {got} differs from the pinned {want} ({pin.name})")
    return got


def plan_perf(name: str, db_dir: Path, fq1: Path, fq2: Path, n: int, cut: str, se: str = "") -> gv.SetPlan:
    """The first n pairs of fq1 / fq2 against the database at db_dir, one case per pair; with se = "mate1" / "both",
    n single-end reads of them, one case per read (see SINGLE-END above)."""
    if se not in SE_SUFFIX:
        raise GenerationError(f"unknown single-end mode {se!r}")
    if se == "both" and n % 2:
        raise GenerationError(f"--single-end both takes whole pairs: n = {n} is not even")
    n_pairs = n // 2 if se == "both" else n
    shas = {f.name: pinned_sha256(f) for f in (fq1, fq2)}
    pairs = gv.fastq_pairs(fq1, fq2, list(range(n_pairs)))
    if se:
        mates = (0,) if se == "mate1" else (0, 1)
        cases = [gv.CaseSpec(f"{name}_{i:06d}_{m + 1}", "db", False, [pairs[i][m]], note=f"{cut} pair {i} mate {m + 1}")
                 for i in range(n_pairs) for m in mates]
    else:
        cases = [gv.CaseSpec(f"{name}_{i:06d}", "db", True, list(pairs[i]), note=f"{cut} pair {i}") for i in range(n)]
    db = gv.k2db.K2Db(str(db_dir))
    params = {"cut": cut, "first_pairs": n_pairs, "fq1": fq1.name, "fq2": fq2.name, "throughput_set": True,
              "fastq_sha256": shas}
    if se:
        params["single_end"] = se
    return gv.SetPlan(name, {"db": Path(db_dir)}, cases, params,
                      {"db": gv.Bundle("main", Path(db_dir), db, [], {})}, nodes_mode="needed")


def counts_of(set_dir: Path) -> dict:
    """Fragments, lookups, touched lines and the flags histogram of a written set (derived from its cases.json)."""
    hdr = json.loads((set_dir / "cases.json").read_text())
    flags, per_ch, lines, n_lookups = Counter(), Counter(), set(), 0
    lines_total = 0
    for c in hdr["cases"]:
        e = c["expected"]
        flags[e["flags"]] += 1
        for (ch, local, probed), home in zip(e["lookups"], e["lookup_home"]):
            n_lookups += 1
            per_ch[ch] += 1
            for ln in range(home // 16, (home + probed - 1) // 16 + 1):
                lines.add(ln)
            lines_total += (home + probed - 1) // 16 - home // 16 + 1
    stored = sum(1 for c in range(4) for ln in (set_dir / "db" / f"image_c{c}.hex").read_text().split("\n")
                 if ln.startswith("@"))
    return {"set": hdr["set"], "fragments": len(hdr["cases"]), "lookups": n_lookups,
            "lookups_per_channel": {str(c): per_ch[c] for c in sorted(per_ch)},
            "lines_read_total": lines_total, "touched_lines_distinct": len(lines), "stored_lines": stored,
            "flags_histogram": {str(f): flags[f] for f in sorted(flags)},
            "flags_names": {str(f): "|".join(nm for b, nm in FLAG_NAMES if f & b) or "none" for f in sorted(flags)},
            "classified": sum(v for f, v in flags.items() if f & 1)}


def build_set(name: str, db_dir: Path, fq1: Path, fq2: Path, n: int, out: Path, cut: str, verify: bool = True,
              se: str = "") -> dict:
    plan = plan_perf(name, db_dir, fq1, fq2, n, cut, se)
    saved = gv.IMAGE_LIMIT
    gv.IMAGE_LIMIT = 1 << 62  # a throughput set is git-ignored: the committed sets' 1 MiB image limit does not apply
    try:
        r = gv.realize(plan, provisional=True)  # realize replays (verify_files)
    finally:
        gv.IMAGE_LIMIT = saved
    vecfmt.refuse_leftovers(out, [name])
    d = vecfmt.write_set(r, out)
    errs = vecfmt.replay_set(d) if verify else []
    if errs:
        raise GenerationError(f"{name}: replay_set of the written set: {len(errs)} mismatches, first: {errs[:3]}")
    drift, _hdr = vecfmt.check_set(d)
    if drift:
        raise GenerationError(f"{name}: check_set drift: {drift[:3]}")
    c = counts_of(d)
    c["replay_mismatches"] = len(errs) if verify else None
    c["bytes"] = vecfmt.tree_size(d)
    return c


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--sets", default="hmp,zymo", help="presets: hmp, zymo (ignored with --name)")
    ap.add_argument("--n", type=int, default=10000, help="pairs per set (reads per set with --single-end)")
    ap.add_argument("--single-end", choices=("mate1", "both"), default="", help="one case per read (see above)")
    ap.add_argument("--out", default=str(CORE / "tb" / "gen"))
    ap.add_argument("--main-db", default=str(CORE / "data" / "index_main" / "db"))
    ap.add_argument("--reads-dir", default=str(CORE / "data" / "reads"))
    ap.add_argument("--name"), ap.add_argument("--db"), ap.add_argument("--fq1"), ap.add_argument("--fq2")
    ap.add_argument("--counts-json", help="write the per-set counts here")
    ap.add_argument("--no-verify", action="store_true", help="skip the replay_set pass over the written set")
    a = ap.parse_args(argv)
    jobs = []
    if a.name:
        if not (a.db and a.fq1 and a.fq2):
            ap.error("--name needs --db, --fq1 and --fq2")
        jobs.append((a.name, Path(a.db), Path(a.fq1), Path(a.fq2), a.name))
    else:
        for s in [x for x in a.sets.split(",") if x]:
            if s not in PRESETS:
                ap.error(f"unknown set {s!r}")
            nm, stem = PRESETS[s]
            d = Path(a.reads_dir) / stem
            jobs.append((nm + SE_SUFFIX[a.single_end], Path(a.main_db), d / f"{stem}_1000000_1.fastq", d / f"{stem}_1000000_2.fastq", stem))
    out, allc = Path(a.out), []
    for nm, db, f1, f2, cut in jobs:
        try:
            c = build_set(nm, db, f1, f2, a.n, out, cut, not a.no_verify, a.single_end)
        except GenerationError as e:
            print(f"{nm}: {e}", file=sys.stderr)
            return 1
        print(json.dumps(c, sort_keys=True), flush=True)
        allc.append(c)
    if a.counts_json:
        Path(a.counts_json).write_text(json.dumps(allc, indent=1, sort_keys=True) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
