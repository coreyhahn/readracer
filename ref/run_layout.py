# SPDX-License-Identifier: Apache-2.0
"""Run max_run and the DDR4 layout on one index and print the sizing record (evidence/gate0/sizing/runs_*.txt).

Usage: kmpy ref/run_layout.py <db dir> <label> [reads dir ...]   (run under agentctl for the main index)
Every figure is labelled model or derived with its arithmetic.
"""
import glob
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from kmer.k2db import K2Db  # noqa: E402
from sizing import CALL_BYTES, resident_pairs_per_channel  # noqa: E402
from kmer.vecfmt import frag_bytes  # noqa: E402  (arch.md 10.1 packed size)
from kmer.layout import LINE_BYTES, LINES_PER_CHANNEL, Layout, max_run_info, ov_lines_for  # noqa: E402

GIB = 1 << 30


def fastq_lengths(path):
    with open(path, "rb") as f:
        for i, line in enumerate(f):
            if i % 4 == 1:
                yield len(line.rstrip(b"\r\n"))




def read_sets(root):
    out = {}
    for d in sorted(glob.glob(os.path.join(root, "*"))):
        m1 = glob.glob(os.path.join(d, "*_1000000_1.fastq"))
        if not m1:
            continue
        m2 = m1[0].replace("_1.fastq", "_2.fastq")
        n_pairs = tot_n = tot_b = 0
        for a, b in zip(fastq_lengths(m1[0]), fastq_lengths(m2)):
            n = a + 1 + b  # mate 1, boundary symbol, mate 2
            n_pairs += 1
            tot_n += n
            tot_b += frag_bytes(n)
        out[os.path.basename(d)] = (n_pairs, tot_n / n_pairs, tot_b / n_pairs, os.path.basename(m1[0]))
    return out


def main():
    path, label = sys.argv[1], sys.argv[2]
    db = K2Db(path)
    t0 = time.time()
    info = max_run_info(db)
    dt = time.time() - t0
    ov = ov_lines_for(info.length)
    lay = Layout(db.capacity, ov, strict=False)
    P = print
    P(f"kmer DDR4 layout run, index {label} ({path})")
    P(f"date: {time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())}  host: {os.uname().nodename}  "
      f"max_run walk: {dt:.1f} s, one pass over {db.capacity} cells in chunks of 2^24 cells")
    P("labels: model = computed from the table / the layout formulas; derived = arithmetic on model figures")
    P()
    P(f"capacity            {db.capacity} cells   (model: hash.k2d header)")
    P(f"size                {db.size} occupied cells by the header   (model: hash.k2d header)")
    P(f"load factor         {db.size / db.capacity:.6f}   (derived: size / capacity)")
    P(f"key_bits/value_bits {db.key_bits}/{db.value_bits}")
    P(f"max_run             {info.length} cells   (model: longest cyclic run of cells with nonzero value field)")
    P(f"max_run first cell  {info.start}  (line {info.start // 16}, channel {lay.owner(info.start // 16)})")
    P(f"OV                  {ov} lines   (derived: ceil(({info.length} + 17) / 16) = ceil({info.length + 17} / 16))")
    P(f"n_lines             {lay.n_lines}   (derived: ceil({db.capacity} / 16))")
    P()
    P("slice  first_line   own_lines   lines(+OV)        GiB      limit_2^26   spare_lines   spare_bytes")
    all_fit = lay.fits()
    spare = []
    for c in range(4):
        first, count = lay.slice(c)
        own = lay.own_range(c)
        sp = LINES_PER_CHANNEL - count
        spare.append(sp * LINE_BYTES)
        P(f"{c:>5}  {first:>10}  {own[1] - own[0]:>10}  {count:>10}  {count * LINE_BYTES / GIB:>11.6f}  "
          f"{LINES_PER_CHANNEL:>11}  {sp:>12}  {sp * LINE_BYTES:>12}")
    P("(derived: lines(+OV) = L_{c+1} - L_c + OV, L_c = floor(c * n_lines / 4); GiB = lines * 64 / 2^30; "
      "spare = 2^26 - lines, bytes = spare * 64)")
    P()
    P(f"fits                {'yes' if all_fit else 'NO'}   (derived: every slice <= 2^26 lines)")
    if all_fit:
        P(f"largest slice       {max(lay.slice(c)[1] for c in range(4))} lines against {LINES_PER_CHANNEL}")
    P(f"space left per channel after its slice: {', '.join(str(s) for s in spare)} bytes  (derived)")
    P()
    P("Resident reads: 4-bit-packed fragments (arch.md 10.1: 4-byte header + ceil(n/2) bytes, padded to 8; "
      "n = len1 + 1 + len2) that the smallest spare space holds, per read set (first 1,000,000 pairs).")
    P(f"Each resident fragment also needs its {CALL_BYTES} B CALL record on the card (arch.md 10.2): 'with records' = floor(spare / (padded + {CALL_BYTES})) is the capacity;")
    P("'without records' = floor(spare / padded) is kept to show the earlier, too-high figure:")
    smallest = min(spare)
    for root in sys.argv[3:]:
        for name, (npairs, mean_n, mean_b, fn) in read_sets(root).items():
            n_mean = round(mean_n)
            b_mean = frag_bytes(n_mean)
            P(f"  {name}: {npairs} pairs of {fn}; mean n = {mean_n:.3f} symbols (derived), frag bytes at the mean "
              f"n ({n_mean}) = {b_mean}, mean of the per-pair padded bytes = {mean_b:.3f}")
            if smallest > 0:
                per_ch = int(smallest // mean_b)  # without the CALL records
                with_rec = resident_pairs_per_channel(smallest, mean_b)  # binding: the mean of the per-pair padded sizes + 16 B
                P(f"    fragments per channel in {smallest} bytes, with records: {with_rec} (derived: floor({smallest} / ({mean_b:.3f} + {CALL_BYTES})), the mean of "
                  f"the per-pair padded sizes plus the CALL record, the binding figure); four channels: {4 * with_rec}")
                P(f"    without records: {per_ch} (derived: floor({smallest} / {mean_b:.3f})); four channels: {4 * per_ch}")
            else:
                P("    no space left")


main()
