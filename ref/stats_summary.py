# SPDX-License-Identifier: Apache-2.0
"""Summarise one per-fragment statistics .npz of kmer.batch.classify_file into the committed JSON
(evidence/gate0/sizing/stats_<set>_<index>[_se].json). Every figure is a **model** figure. The model's output was
proved byte-identical to the Kraken 2 oracle on the read sets and indexes of these runs (Task 3 Step 4, 2026-11-27,
evidence/gate0/model_vs_oracle/); the committed JSONs, written before that proof, still carry the earlier label
(final fix wave, m4: evidence is not rewritten).

Usage: kmpy ref/stats_summary.py --npz F.npz --out-txt MODEL_OUTPUT.txt --json OUT.json --command "..." [--paired] [--force]
(an existing --json is refused, exit 2, nothing written; --force overwrites it)
"""
from __future__ import annotations

import argparse
import json
import os
import sys

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from kmer.vecfmt import frag_bytes, sha256_file  # noqa: E402,F401  (frag_bytes is also used by the tests as stats_summary.frag_bytes)

T_CANDIDATES = (4, 8, 16, 32)






def dist(a: np.ndarray) -> dict:
    a = np.asarray(a, dtype=np.float64)
    return {"mean": float(a.mean()), "p50": float(np.percentile(a, 50, method="higher")),
            "p99": float(np.percentile(a, 99, method="higher")),
            "p99.9": float(np.percentile(a, 99.9, method="higher")), "max": float(a.max())}


def summarise(z, paired: bool) -> dict:
    n = len(z["call"])
    assert n > 0
    # saturation checks (STATS_DTYPES are uint16 for these)
    assert int(z["distinct_taxa"].max()) < 0xFFFF, "distinct_taxa saturated"
    assert int(z["max_depth"].max()) < 0xFFFF, "max_depth saturated"
    assert int(z["max_probe"].max()) < 0xFFFF, "max_probe saturated"
    g = {k: z[k].astype(np.int64) for k in ("bases", "kmers", "minimizer_tokens", "lookups", "skipped_minhash",
                                            "repeats", "cells_probed", "lines_b1", "lines_b2", "max_probe",
                                            "distinct_taxa", "max_depth", "hit_groups")}
    tot = {k: int(v.sum()) for k, v in g.items() if k not in ("max_probe", "distinct_taxa", "max_depth")}
    assert tot["lookups"] + tot["skipped_minhash"] + tot["repeats"] == tot["minimizer_tokens"]
    new = tot["lookups"] + tot["skipped_minhash"]  # tokens that are not repeats of the previous minimizer
    probe_hist = z["probe_hist"].astype(np.int64)
    lines_hist = z["lines_b1_hist"].astype(np.int64)
    assert int(probe_hist.sum()) == tot["lookups"] == int(lines_hist.sum())
    assert int((g["lookups"] * 1).sum()) == tot["lookups"]
    # per-lookup percentiles from the histograms
    def hist_pct(h, q):
        c = np.cumsum(h) / h.sum()
        return int(np.searchsorted(c, q))
    lk = tot["lookups"]
    n_bytes = frag_bytes(g["bases"] + (1 if paired else 0))  # n = len1 + 1 + len2 (pair), n = len (single)
    d = g["distinct_taxa"]
    depth = g["max_depth"]
    vote_cycles = np.where(d <= 1, 2, 4 + d * (depth + 1))  # cycle model, see sizing.py
    out = {
        "label": "model (output proved byte-identical to the Kraken 2 oracle on these cuts and indexes: Task 3 Step 4, "
                 "evidence/gate0/model_vs_oracle/)",
        "fragments": n, "paired": paired,
        "bases_per_fragment": float(g["bases"].mean()),
        "kmers_per_fragment": float(g["kmers"].mean()),
        "clean_kmers_per_fragment": float(g["minimizer_tokens"].mean()),
        "lookups_per_fragment": dist(g["lookups"]),
        "lookups_per_base": lk / tot["bases"],
        "shares_of_clean_kmers": {
            "lookup": tot["lookups"] / tot["minimizer_tokens"],
            "skipped_minimum_acceptable_hash": tot["skipped_minhash"] / tot["minimizer_tokens"],
            "repeat_shortcut": tot["repeats"] / tot["minimizer_tokens"],
        },
        "skipped_share_of_new_minimizers": tot["skipped_minhash"] / new,
        "totals": tot,
        "cells_probed_per_lookup": {"mean": tot["cells_probed"] / lk,
                                    "p50": hist_pct(probe_hist, 0.5), "p99": hist_pct(probe_hist, 0.99),
                                    "p99.9": hist_pct(probe_hist, 0.999),
                                    "max_per_fragment_max": int(g["max_probe"].max())},
        "lines_per_lookup_burst1": tot["lines_b1"] / lk,
        "windows_per_lookup_burst2": tot["lines_b2"] / lk,
        "lines_per_fragment_burst1": dist(g["lines_b1"]),
        "windows_per_fragment_burst2": dist(g["lines_b2"]),
        "probe_hist_cells": {str(i): int(v) for i, v in enumerate(probe_hist) if v},
        "lines_b1_hist": {str(i): int(v) for i, v in enumerate(lines_hist) if v},
        "distinct_taxa_per_fragment": dist(d),
        "escalated_fraction": {str(t): float((d > t).mean()) for t in T_CANDIDATES},
        "escalated_count": {str(t): int((d > t).sum()) for t in T_CANDIDATES},
        "taxon_depth_of_deepest_taxon": dist(depth),
        "hit_groups_per_fragment": dist(g["hit_groups"]),
        "classified_fraction": float((z["call"] != 0).mean()),
        "fragment_bytes_10_1": {"mean_padded_bytes": float(n_bytes.mean()),
                                "mean_symbols_n": float((g["bases"] + (1 if paired else 0)).mean())},
        "vote_cycles_per_fragment": {"mean": float(vote_cycles.mean()),
                                     "model": "2 if distinct <= 1 else 4 + distinct * (max_depth + 1)"},
    }
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--npz", required=True)
    ap.add_argument("--out-txt", required=True)
    ap.add_argument("--json", required=True)
    ap.add_argument("--command", required=True)
    ap.add_argument("--paired", action="store_true")
    ap.add_argument("--force", action="store_true", help="overwrite an existing --json")
    a = ap.parse_args(argv)
    if os.path.exists(a.json) and not a.force:
        print(f"REFUSED: {a.json} exists (an existing output is never overwritten; give a new --json or --force)", file=sys.stderr)
        return 2
    with np.load(a.npz, allow_pickle=False) as z:
        meta = json.loads(str(z["meta"]))
        assert bool(meta["paired"]) == a.paired, "meta paired flag differs from --paired"
        assert meta["params"]["t_max"] is None, "statistics runs must use t_max = None"
        s = summarise(z, a.paired)
    s["inputs"] = {"database": meta["database"], "capacity": meta["capacity"],
                   "minimum_acceptable_hash_value": meta["minimum_acceptable_hash_value"],
                   "read_files": meta["read_files"], "model_commit": meta["model_commit"],
                   "params": meta["params"], "npz": a.npz, "npz_sha256": sha256_file(a.npz),
                   "model_output": a.out_txt, "model_output_sha256": sha256_file(a.out_txt), "command": a.command}
    with open(a.json, "w") as f:
        json.dump(s, f, indent=1, sort_keys=True)
        f.write("\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
