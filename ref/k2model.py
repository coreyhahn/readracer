# SPDX-License-Identifier: Apache-2.0
"""The model's command line: classify read files as `kraken2 --db D [--paired] reads...` would and write the
oracle's standard output (arch.md 8) to --out.

  kmpy ref/k2model.py --db D [--paired] [--t-max N] [--minimum-hit-groups G] [--stats S.npz]
                      [--path batch|reference] [--chunk N] --out F reads...

--path batch (default) is the numpy path (kmer.batch, restartable: rerun the same command after an
interruption); --path reference runs classify.classify_fragment + output_line per fragment (slow, the
definition). --t-max changes only the escalation flags and the bounded calls in the statistics; the output lines
are the oracle's in every case. Prints one summary line: fragments, C / U, wall time, fragments/s, sha256.
"""
from __future__ import annotations

import argparse
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from kmer import batch  # noqa: E402
from kmer.classify import Params, classify_fragment, output_line  # noqa: E402
from kmer.k2db import K2Db  # noqa: E402
from kmer.reads import read_fragments  # noqa: E402
from kmer.vecfmt import sha256_file  # noqa: E402




def run_reference(db, paths, params, out_path, paired) -> dict:
    n = c = 0
    tmp = Path(str(out_path) + ".tmp")
    with open(tmp, "wb") as fo:
        for frag in read_fragments(paths, paired=paired):
            r = classify_fragment(db, [m.seq for m in frag], params)
            fo.write((output_line(db, frag[0].id, [len(m.seq) for m in frag], r) + "\n").encode("latin-1"))
            n += 1
            c += r.oracle_call != 0
    os.replace(tmp, out_path)
    return {"fragments": n, "classified": c, "unclassified": n - c}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--db", required=True)
    ap.add_argument("--paired", action="store_true")
    ap.add_argument("--t-max", type=int, default=None)
    ap.add_argument("--minimum-hit-groups", type=int, default=Params().minimum_hit_groups)
    ap.add_argument("--stats", default=None, help="write the per-fragment statistics .npz (batch path only)")
    ap.add_argument("--path", choices=("batch", "reference"), default="batch")
    ap.add_argument("--chunk", type=int, default=batch.DEFAULT_CHUNK)
    ap.add_argument("--out", required=True)
    ap.add_argument("reads", nargs="+")
    a = ap.parse_args(argv)
    if a.paired and len(a.reads) % 2:
        ap.error("--paired requires an even number of files")
    db = K2Db(a.db)
    params = Params(minimum_hit_groups=a.minimum_hit_groups, t_max=a.t_max)
    t0 = time.monotonic()
    if a.path == "batch":
        counts = batch.classify_file(db, a.reads, params, a.out, a.stats, paired=a.paired, chunk=a.chunk)
    else:
        if a.stats:
            ap.error("--stats needs --path batch")
        counts = run_reference(db, a.reads, params, a.out, a.paired)
    wall = time.monotonic() - t0
    n = counts["fragments"]
    rate = n / wall if wall > 0 else float("nan")
    print(f"MODEL path={a.path} fragments={n} C={counts['classified']} U={counts['unclassified']} "
          f"escalated={counts.get('escalated', 0)} wall_s={wall:.1f} fragments_per_s={rate:.1f} "
          f"sha256={sha256_file(a.out)} out={a.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
