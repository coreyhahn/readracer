# SPDX-License-Identifier: Apache-2.0
"""Gate 2 Task 8 Step 5: the generated records of every cut against Kraken 2's own output text, fragment by fragment.

  kmpy evidence/gate2/t8/check_oracle.py [--limit-report 5] [cut ...]        (default: all six; about 5 minutes)

THE RECORDS ARE DECODED HERE FROM THE BIT TABLES OF docs/arch.md 10.2 AND 10.3, and the external ids are read from
taxo.k2d here: no function of ref/ writes or reads anything compared below (load_expected is used only for its refusal of
stale or damaged files). The first version of this script compared text and counts that the generator computes beside the
records, so a fault in the records passed it (task-8-review.md I1). Decoder adapted from the reviewer's.

Per fragment, against data/model_out/compare/<tag>/oracle_t1.txt (its sha256 pinned in evidence/gate0/model_vs_oracle):
read_index; the exact flags; C / U and external taxid from CLASSIFIED and taxon; column 5 rebuilt from the TRACE records and
compared as text; END last, its count; kmer_count = sum of the runs; ESCALATE exactly when the trace holds more than 8
distinct taxa, with taxon 0 and CLASSIFIED 0 (the oracle's call is then not in the record; its hit list is compared).
Per cut: calls.bin sums against counts.json, bases against column 4, classified + the oracle's C lines among the
escalated = the oracle's C lines and its "sequences classified". Against Gate 0's statistics files (five 1 M cuts; the same
batch.py, so consistency and not independent proof): kmers, hit groups, call (unbounded there), distinct taxa > 8 per fragment; lookups, lines in total.
NOT covered by the oracle, which does not print them: hit_groups, lookups, lines, channels.
"""
import argparse
import hashlib
import json
import re
import sys
import time
from pathlib import Path

import numpy as np

CORE = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(CORE / "ref"))
import expect_cut  # noqa: E402  (load_expected only)

ORACLE = CORE / "evidence" / "gate0" / "model_vs_oracle" / "step4_2026-11-27"
CUTS = {  # data/expect/<name>: (oracle tag, Gate 0 statistics file)
    "hmp_mock_1M_small_paired": ("hmp_mock_small_paired", "hmp_mock_small"),
    "hmp_mock_1M_main_paired": ("hmp_mock_main_paired", "hmp_mock_main"),
    "hmp_mock_1M_main_single": ("hmp_mock_main_single", "hmp_mock_main_se"),
    "zymo_mock_1M_main_paired": ("zymo_mock_main_paired", "zymo_mock_main"),
    "zymo_mock_1M_main_single": ("zymo_mock_main_single", "zymo_mock_main_se"),
    "hmp_mock_8M_main_paired": ("hmp_mock_8M_main_paired", None),
}
CLASSIFIED, ESCALATE, PAIRED = 1, 2, 8
BLOCK = 100_000


def external_ids(taxo: Path) -> list[int]:
    """Column 5 of the 7 x u64 nodes after the 32-byte header (magic, node count, two lengths; arch.md 2)."""
    raw = taxo.read_bytes()
    assert raw[:8] == b"K2TAXDAT"
    n = int.from_bytes(raw[8:16], "little")
    return np.frombuffer(raw, dtype="<u8", count=7 * n, offset=32).reshape(n, 7)[:, 5].tolist()


def hit_list(records: list[int], ext: list[int]) -> tuple[str, int, int, str]:
    """(column 5, k-mers, distinct taxa, error) of one fragment's 64-bit records, END included."""
    if not records or records[-1] != 3 << 56 | (len(records) - 1) << 32:
        return "", 0, 0, "END record missing or its count wrong"
    out, kmers, taxa = [], 0, set()
    for r in records[:-1]:
        kind, run, taxon = r >> 56, r >> 32 & 0xFFFFFF, r & 0xFFFFFFFF
        if kind == 0 and run and taxon < len(ext):
            out.append(f"{ext[taxon]}:{run}")
            taxa.add(taxon)
            kmers += run
        elif kind == 1 and run and not taxon:
            out.append(f"A:{run}")
            kmers += run
        elif kind == 2 and run == 1 and not taxon:
            out.append("|:|")
        else:
            return "", 0, 0, f"bad TRACE record {r:016x}"
    text = " ".join(out) if out else "0:0"
    return text + (" " if out and out[-1][0] == "A" else ""), kmers, len(taxa - {0}), ""  # classify.cc:984-1001


def check(name: str, limit: int) -> bool:
    t0 = time.monotonic()
    tag, stats = CUTS[name]
    d = CORE / "data" / "expect" / name
    c = expect_cut.load_expected(d).counts
    ext = external_ids(CORE / c["db_dir"] / "taxo.k2d")
    w = np.fromfile(d / "calls.bin", dtype="<u4").reshape(-1, 4)
    kmers, flags = w[:, 2] & 0xFFFFFF, w[:, 3] >> 16
    groups = w[:, 2] >> 24 | (w[:, 3] & 0xFFFF) << 8
    trace, off = np.fromfile(d / "trace.bin", dtype="<u8"), np.load(d / "trace_off.npy")
    n = len(w)
    bad: list[str] = []
    nbad = oracle_c = escalated = escalated_c = bases = 0

    def whole(ok, what):
        if not ok:
            bad.append(f"  cut: {what}")

    whole(n == c["n"] and len(off) == n + 1 and off[0] == 0 and off[-1] == len(trace) and (np.diff(off) > 0).all(),
          "file sizes or trace offsets")
    if bad:  # the records cannot be assigned to fragments
        print(f"FAIL {name}: not compared", *bad, sep="\n", flush=True)
        return False
    whole(np.array_equal(w[:, 0], np.arange(n)), "read_index is not 0 .. n - 1")
    path = CORE / "data" / "model_out" / "compare" / tag / "oracle_t1.txt"
    sha = hashlib.sha256()
    with open(path, "rb") as f:
        for b in range(0, n, BLOCK):
            e = min(n, b + BLOCK)
            recs, at = trace[off[b]:off[e]].tolist(), (off[b:e + 1] - off[b]).tolist()
            rows = zip(range(b, e), w[b:e, 1].tolist(), kmers[b:e].tolist(), flags[b:e].tolist(), at, at[1:])
            for i, taxon, km, fl, lo, hi in rows:
                line = f.readline()
                sha.update(line)
                cu, _id, taxid, lens, hits = line.decode("latin-1").removesuffix("\n").split("\t")
                got, k, distinct, err = hit_list(recs[lo:hi], ext)
                esc = distinct > 8
                oracle_c += cu == "C"
                escalated += esc
                escalated_c += esc and cu == "C"
                bases += sum(map(int, lens.split("|")))
                want_flags = (PAIRED if "|" in lens else 0) | (ESCALATE if esc else CLASSIFIED if cu == "C" else 0)
                if not err:
                    err = ("column 5" if got != hits else "kmer_count" if k != km else
                           "flags" if fl != want_flags else "taxon" if taxon >= len(ext) or
                           (taxon != 0 if esc else str(ext[taxon]) != taxid) else "")
                if err:
                    nbad += 1
                    if nbad <= limit:
                        bad.append(f"  fragment {i}: {err}: CALL {w[i].tobytes().hex()} trace {got!r}; oracle {line!r}")
        whole(f.read(1) == b"", "the oracle has more lines")
    pinned = next(x.split()[0] for x in (ORACLE / f"{tag}.sha256").read_text().splitlines() if x.endswith("oracle_t1.txt"))
    whole(sha.hexdigest() == pinned, "oracle_t1.txt is not the pinned file")
    err = (ORACLE / f"{tag}.oracle_t1.stderr.txt").read_text()
    said = int(re.search(r"(\d+) sequences classified", err)[1])
    n_c = int(np.count_nonzero(flags & CLASSIFIED))
    whole(n_c + escalated_c == oracle_c == said, f"classified {n_c} + {escalated_c}, oracle lines {oracle_c}, log {said}")
    for key, val in (("classified", n_c), ("escalated", escalated), ("escalated_classified", escalated_c),
                     ("oracle_classified", oracle_c), ("bases", bases), ("kmers", int(kmers.sum(dtype=np.int64))),
                     ("hit_groups", int(groups.sum(dtype=np.int64))), ("oversize", 0),
                     ("oracle_lines_sha256", sha.hexdigest())):
        whole(c[key] == val, f"counts.json {key} {c[key]}, from the records and the oracle {val}")
    whole(c["cum_lookups"][-1] == c["lookups"] and c["cum_lines"][-1] == c["lines"], "last cumulative row")
    mask = np.load(d / "chan_mask.npy")
    whole(not np.any((mask == 0) & (groups > 0)), "a fragment with hits and no channel")
    gate0 = "no Gate 0 statistics for this cut"
    if stats:
        with np.load(CORE / "data" / "model_out" / "stats" / f"{stats}.npz") as z:
            assert json.loads(str(z["meta"]))["params"]["t_max"] is None  # an unbounded tally: no fragment escalates
            over = z["distinct_taxa"] > 8
            for key, want, val in (("kmers", z["kmers"], kmers), ("hit_groups", z["hit_groups"], groups),
                                   ("distinct_taxa > 8", over, flags >> 1 & 1),
                                   ("call where not escalated", np.where(over, 0, z["call"]), w[:, 1])):
                whole(np.array_equal(want, val), f"Gate 0 {key} per fragment")
            whole(np.array_equal(z["lookups"] > 0, mask > 0), "Gate 0 lookups > 0 where a channel is read")
            for key, val in (("lookups", c["lookups"]), ("lines_b1", c["lines"])):
                whole(int(z[key].sum(dtype=np.int64)) == sum(val), f"Gate 0 {key} total")
        gate0 = "Gate 0 statistics equal"
    print(f"{'FAIL' if bad or nbad else 'OK  '} {name}: {n} fragments, {nbad} mismatches; {len(trace)} TRACE/END records; "
          f"classified {n_c} + {escalated_c} of {escalated} escalated = oracle {said}; "
          f"{gate0 if not (bad or nbad) else 'see below'}; {time.monotonic() - t0:.0f} s", *bad, sep="\n", flush=True)
    return not (bad or nbad)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("cuts", nargs="*", default=list(CUTS))
    ap.add_argument("--limit-report", type=int, default=5)
    a = ap.parse_args()
    ok = [check(name, a.limit_report) for name in a.cuts]
    print(f"ORACLE CHECK {sum(ok)}/{len(ok)} {'PASS' if all(ok) else 'FAIL'} (records decoded from calls.bin, trace.bin)")
    return 0 if all(ok) else 1


if __name__ == "__main__":
    sys.exit(main())
