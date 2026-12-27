# SPDX-License-Identifier: Apache-2.0
"""The host model behind km_host: classifies the fragments the card gives back (ESCALATE, OVERSIZE, PROBE_OVERRUN).

  kmpy sw/km_escalate.py --db DIR [--minimum-hit-groups 2]        (given to km_host as --escalate-cmd)

Prints READY once the index is open (km_host waits for it before its clock starts). Then one request per line on
standard input, ``id TAB mate1 [TAB mate2]``, and one answer per line: the model's output line, all five columns
(ref/kmer/classify.py output_line, the unbounded vote). Sequences come as A C G T N; the model treats every byte that is
not a base like N (scanner.BASE_CODE), so the line is the one the original bytes give. An id holds no white space.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "ref"))

from kmer.classify import Params, classify_fragment, output_line  # noqa: E402
from kmer.k2db import K2Db  # noqa: E402


def answer(db, params: Params, request: bytes) -> bytes:
    rid, *seqs = request.split(b"\t")
    if len(seqs) not in (1, 2):
        raise ValueError(f"bad request of {len(seqs) + 1} fields")
    return output_line(db, rid.decode("latin-1"), [len(s) for s in seqs],
                       classify_fragment(db, seqs, params)).encode("latin-1")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--db", required=True)
    ap.add_argument("--minimum-hit-groups", type=int, default=Params().minimum_hit_groups)
    a = ap.parse_args(argv)
    db = K2Db(a.db)
    params = Params(minimum_hit_groups=a.minimum_hit_groups)
    out = sys.stdout.buffer
    out.write(b"READY\n")
    out.flush()
    for line in iter(sys.stdin.buffer.readline, b""):
        out.write(answer(db, params, line.removesuffix(b"\n")) + b"\n")
        out.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main())
