# SPDX-License-Identifier: Apache-2.0
"""The break-even verdict of the whole-sample session, by the rule that MEASUREMENT.md ("A whole sample") fixed beforehand.

  result.py SESSION_DIR BASELINE_DIR BASELINE_16M_DIR     evidence/gate3/sample/<day>, evidence/gate3/cpu_baseline/<day>_cotija and ..._16M

Kraken 2's time is its whole process (wall_s); the card's is sw/big/first_run.py's whole process."""
import csv
import json
import sys
from pathlib import Path
from statistics import median


def verdict(first, kraken, five) -> str:
    """five: the seconds of the card's one run with all five columns, which Kraken 2 always writes."""
    slower = five > median(kraken)
    return f"{by_rule(first, kraken)}; with all five columns, as Kraken 2 writes them, the card took {five:.2f} s (one run), " + \
        (f"SLOWER than Kraken 2's median of {median(kraken):.2f} s" if slower else f"against Kraken 2's median of {median(kraken):.2f} s")


def by_rule(first, kraken) -> str:
    if max(first) < min(kraken):
        return "CONFIRMED at this size: every first run of the card is shorter than every run of Kraken 2"
    if median(first) >= median(kraken):
        return "REFUTED at this size: the card's first run is not shorter than Kraken 2 (medians)"
    return "NOT DECIDED: the card's median is shorter, but the ranges overlap"


def crossing(n, small, first, kraken, kraken_small, card_s_per_pair) -> float | None:
    """Pairs at which both take as long: Kraken 2's line through its two sizes, the card's through its first run. None: parallel lines."""
    slope = (kraken - kraken_small) / (n - small)
    return None if slope <= card_s_per_pair else n - (kraken - first) / (slope - card_s_per_pair)


def rows(d, threads, n):
    r = [x for x in csv.DictReader(open(Path(d) / "runs.csv", newline="")) if int(x["threads"]) == threads]
    if len(r) != 3 or any(int(x["sequences"]) != n or x["frozen"] != "no" for x in r):
        sys.exit(f"{d}: not three good runs of {n} pairs at {threads} threads")
    return [float(x["wall_s"]) for x in r], all(x["quiet"] == "yes" for x in r)


def main(session, big, small) -> int:
    s = Path(session)
    runs = {p.stem: json.loads(p.read_text()) for p in sorted((s / "first_run").glob("*.json"))}
    names = [f"first_{i}" for i in (1, 2, 3)]
    if lost := [x for x in (*names, "first_columns_1_to_5", "later") if x not in runs]:
        sys.exit(f"no {', '.join(lost)}: no verdict")
    if bad := [x for x, r in runs.items() if not r["valid"]]:
        sys.exit(f"not valid: {', '.join(bad)}: no verdict")
    firsts, five = [runs[x] for x in names], runs["first_columns_1_to_5"]
    if not all(r["first"] and not r["trace"] for r in firsts) or not (five["first"] and five["trace"]):
        sys.exit("a first run was not a first run, or not of the columns it is named for: no verdict")
    n, m = firsts[0]["pairs"], 16_000_000
    passes = [r for r in csv.DictReader(open(s / "measure" / "runs.csv", newline=""))]
    if json.loads((s / "measure" / "session.json").read_text())["valid"] != 1 or len(passes) != 4 or any(r["valid"] != "1" for r in passes):
        sys.exit("the measured session is void: no verdict")
    per_pair = [float(r["e2e_s"]) / n for r in passes if r["trace"] == "0"]
    first = [r["whole_s"] for r in firsts]
    (k, q1), (k16, q2), (k32, q3) = rows(big, 16, n), rows(small, 16, m), rows(small, 32, m)
    quiet = q1 and q2 and q3 and all(r["quiet"] for r in firsts) and all(r["quiet"] == "1" for r in passes)

    def line(name, v):
        print(f"{name:44s} {median(v):8.2f} s ({min(v):.2f}-{max(v):.2f})")
    print(f"{n:,} pairs" + ("" if quiet else "; PROVISIONAL: a run was not quiet"))
    line("card, first run, columns 1-4", first)
    line("Kraken 2, 16 threads, whole process", k)
    line("Kraken 2, 16 threads, 16,000,000 pairs", k16)
    line("Kraken 2, 32 threads, 16,000,000 pairs", k32)
    for name in ("first_columns_1_to_5", "later", "disk_first"):
        if name in runs:
            print(f"{'card, ' + name + ', one run':44s} {runs[name]['whole_s']:8.2f} s, {'valid' if runs[name]['valid'] else 'NOT VALID'}")
    if median(k32) < median(k16):
        print("32 threads are faster than 16 on this sample: 16 was not Kraken 2's best setting. NO VERDICT until 32 threads have run on all pairs")
        return 1
    print(("" if quiet and five["quiet"] else "PROVISIONAL: ") + verdict(first, k, five["whole_s"]))
    mid = crossing(n, m, median(first), median(k), median(k16), median(per_pair))
    lo, hi = crossing(n, m, min(first), max(k), max(k16), max(per_pair)), crossing(n, m, max(first), min(k), min(k16), min(per_pair))

    def say(x):
        return "none" if x is None else f"{x / 1e6:.1f} M"
    outside = "" if mid is None or m <= mid <= n else ", EXTRAPOLATED: outside the two sizes measured"
    print(("" if quiet else "PROVISIONAL: ") + f"crossing {say(mid)} pairs ({say(lo)}-{say(hi)}){outside}; the extrapolation from hmp_mock was 102.5 M (83.7-110.0)")
    return 0


if __name__ == "__main__":
    sys.exit(main(*sys.argv[1:4]) if len(sys.argv) == 4 else __doc__)
