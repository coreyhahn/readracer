# SPDX-License-Identifier: Apache-2.0
"""The numpy batch path: whole read sets through the model, same lines and same Result fields as the reference
path (classify.classify_fragment + classify.output_line), Decision 7.

What is vectorised, per chunk of fragments: the scanner (l-mers, canonical form, spaced seed, toggle, window
minimum and the ambiguity rule of arch.md 3.7, over all mates at once), the token kinds of classify.cc:815-855,
MurmurHash3, the table probes (distinct hashes only; the memmap is gathered, never loaded), the replay of
classify.cc:863-908 and the run-length encoding behind column 5. The vote (ResolveTree) and the line text are
per fragment, with the reference path's own functions.

classify_file(...) also writes the per-fragment statistics file of the controller's ruling K-1 (stats_path).
Long runs are restartable: each chunk's lines and statistics go to <out>.parts/ and are reused on a rerun with
the same inputs; the parts are joined and removed at the end.
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import stat
import subprocess
from collections import Counter
from dataclasses import asdict
from pathlib import Path

import numpy as np

from kmer import reads
from kmer.classify import (AMBIG, MATE, Params, Result, resolve_tree, taxon_depths, trim_pair_info)
from kmer.scanner import BASE_CODE

U64 = np.uint64
_M64 = (1 << 64) - 1
STATS_DTYPES = {
    "bases": np.uint32, "kmers": np.uint32, "minimizer_tokens": np.uint32, "lookups": np.uint32,
    "skipped_minhash": np.uint32, "repeats": np.uint32, "cells_probed": np.uint32, "lines_b1": np.uint32,
    "lines_b2": np.uint32, "max_probe": np.uint16, "distinct_taxa": np.uint16, "max_depth": np.uint16,
    "hit_groups": np.uint32, "call": np.uint32, "escalate": np.uint8,
}
PROBE_BINS = 256  # cells probed per lookup, last bin saturating at 255
LINES_BINS = 16  # lines (BURST 1) per lookup, last bin saturating at 15
DEFAULT_CHUNK = 20000


def murmur_hash3_np(x: np.ndarray) -> np.ndarray:
    """MurmurHash3's 64-bit finalizer (kv_store.h:59-67) over a uint64 array (wrapping arithmetic)."""
    k = x ^ (x >> U64(33))
    k *= U64(0xFF51AFD7ED558CCD)
    k ^= k >> U64(33)
    k *= U64(0xC4CEB9FE1A85EC53)
    k ^= k >> U64(33)
    return k


def _shifted(a: np.ndarray, s: int) -> np.ndarray:
    """a[i + s], zero past the end."""
    out = np.zeros_like(a)
    out[: len(a) - s] = a[s:]
    return out


def _lmers(codes: np.ndarray, l: int) -> tuple[np.ndarray, np.ndarray]:  # noqa: E741
    """Forward l-mer at every position (first base most significant, mmscanner.cc:126-139) and its reverse
    complement (mmscanner.cc:194-216, version 1: the last base complemented is most significant), by doubling.
    Bases past the end read as 0; positions whose l bases are not all clean are garbage and never used."""
    fwd = {1: codes}
    rev = {1: U64(3) - codes}
    s = 1
    while 2 * s <= l:
        fwd[2 * s] = (fwd[s] << U64(2 * s)) | _shifted(fwd[s], s)
        rev[2 * s] = rev[s] | (_shifted(rev[s], s) << U64(2 * s))
        s *= 2
    f = r = None
    length = 0
    for size in sorted(fwd, reverse=True):
        if length + size > l:
            continue
        if f is None:
            f, r = fwd[size], rev[size]
        else:
            f = (f << U64(2 * size)) | _shifted(fwd[size], length)
            r = r | (_shifted(rev[size], length) << U64(2 * length))
        length += size
    assert length == l
    return f, r


def scan(db_opts, mates: list[bytes]):
    """The scanner over many sequences at once. Returns (item_mate, item_pos, minimizer, ambiguous): one item per
    k-mer of each mate in order, as scanner.minimizers yields them (arch.md 3)."""
    k, l = int(db_opts.k), int(db_opts.l)  # noqa: E741
    lmer_mask = (1 << (2 * l)) - 1
    toggle = U64(int(db_opts.toggle_mask) & lmer_mask)  # mmscanner.cc:34
    spaced = int(db_opts.spaced_seed_mask)
    lens = np.fromiter((len(s) for s in mates), dtype=np.int64, count=len(mates))
    starts = np.zeros(len(mates), dtype=np.int64)
    if len(mates):
        starts[1:] = np.cumsum(lens)[:-1]
    nitems = np.maximum(lens - k + 1, 0)  # mmscanner.cc:105-106, 146-150: n - k + 1 items, none for n < k
    total = int(nitems.sum())
    item_mate = np.repeat(np.arange(len(mates), dtype=np.int64), nitems)
    item_off = np.zeros(len(mates), dtype=np.int64)
    if len(mates):
        item_off[1:] = np.cumsum(nitems)[:-1]
    item_pos = np.arange(total, dtype=np.int64) - item_off[item_mate]
    if total == 0:
        return item_mate, item_pos, np.zeros(0, dtype=U64), np.zeros(0, dtype=bool)
    raw = np.frombuffer(b"".join(mates).translate(BASE_CODE), dtype=np.uint8)
    pad = k
    codes8 = np.concatenate([raw, np.full(pad, 4, dtype=np.uint8)])
    bad = codes8 == 4  # a non-base resets the scanner (mmscanner.cc:129-136)
    cum = np.zeros(len(codes8) + 1, dtype=np.int64)
    np.cumsum(bad, out=cum[1:])
    codes = np.where(bad, 0, codes8).astype(U64)
    f, r = _lmers(codes, l)
    del codes
    cand = np.minimum(f, r)  # canonical l-mer (mmscanner.cc:151, 218-221)
    del f, r
    if spaced:  # mmscanner.cc:152-153
        cand &= U64(spaced)
    cand ^= toggle  # mmscanner.cc:154
    q = starts[item_mate] + item_pos  # the k-mer's first base, in the concatenation
    # arch.md 3.7: ambiguous iff a non-base lies among the k-mer's last k - 1 bases; a k-mer whose first base is
    # the only non-base takes the minimum over the k - l l-mers of its last k - 1 bases; otherwise the minimum
    # over its k - l + 1 l-mers (mmscanner.cc:159-188; the monotonic deque's front is the window minimum)
    ambiguous = (cum[q + k] - cum[q + 1]) > 0
    m_rest = cand[q + 1]
    for d in range(2, k - l + 1):
        np.minimum(m_rest, cand[q + d], out=m_rest)
    minimizer = np.where(bad[q], m_rest, np.minimum(m_rest, cand[q]))
    minimizer ^= toggle  # mmscanner.cc:188
    return item_mate, item_pos, minimizer, ambiguous


def probe(db, hashes: np.ndarray):
    """CompactHashTable::Get (compact_hash.h:354-374, linear probing) for many hashes at once, as cht.lookup:
    returns (taxon, first index, cells probed) arrays."""
    n = len(hashes)
    cap = U64(db.capacity)
    vb = int(db.value_bits)
    key = (hashes >> U64(64 - int(db.key_bits))).astype(np.uint32)  # compact_hash.h:357
    home = hashes % cap  # compact_hash.h:358
    taxon = np.zeros(n, dtype=np.uint32)
    probed = np.zeros(n, dtype=np.int64)
    vmask = np.uint32((1 << vb) - 1)
    cells = db.cells
    active = np.arange(n, dtype=np.int64)
    idx = home.copy()
    while active.size:
        cur = idx[active]
        order = np.argsort(cur, kind="stable")  # gather in address order (page locality)
        cell = np.empty(len(cur), dtype=np.uint32)
        cell[order] = cells[cur[order]]
        probed[active] += 1
        v = cell & vmask
        empty = v == 0  # compact_hash.h:362-363
        match = ~empty & ((cell >> np.uint32(vb)) == key[active])  # compact_hash.h:364-365
        taxon[active[match]] = v[match]
        cont = ~(empty | match)
        nxt = cur[cont] + U64(1)  # step 1 with LINEAR_PROBING (compact_hash.h:366-369, 493-500)
        nxt[nxt == cap] = U64(0)
        keep = nxt != home[active[cont]]  # compact_hash.h:370-371: back at the start
        active = active[cont][keep]
        idx[active] = nxt[keep]
    return taxon, home.astype(np.int64), probed


def lines_per_lookup(first: np.ndarray, probed: np.ndarray, capacity: int) -> np.ndarray:
    """classify.lookup_lines over arrays."""
    end = first + probed
    plain = (end - 1) // 16 - first // 16 + 1
    wrap = ((capacity - 1) // 16 - first // 16 + 1) + ((end - capacity - 1) // 16 + 1)
    return np.where(end <= capacity, plain, wrap)


class ChunkOut:
    """One chunk's lines, per-fragment statistics, histograms and (on request) Results."""

    def __init__(self, lines, stats, probe_hist, lines_hist, oracle_classified, results=None):
        self.lines = lines
        self.stats = stats
        self.probe_hist = probe_hist
        self.lines_hist = lines_hist
        self.oracle_classified = oracle_classified
        self.results = results


def classify_batch(db, frags: list[list[reads.Record]], params: Params, want_results: bool = False) -> ChunkOut:
    """Classify a list of fragments ([mate] or [mate1, mate2] Records) at once."""
    nf = len(frags)
    mates = [m.seq for f in frags for m in f]
    per_frag = np.fromiter((len(f) for f in frags), dtype=np.int64, count=nf)
    if np.any((per_frag < 1) | (per_frag > 2)):
        raise ValueError("a fragment is one sequence or a pair")
    paired = per_frag == 2
    mate_frag = np.repeat(np.arange(nf, dtype=np.int64), per_frag)
    mate_first = np.ones(len(mates), dtype=bool)
    mate_first[1:] = mate_frag[1:] != mate_frag[:-1]
    has_marker = mate_first & paired[mate_frag]  # MATE token after mate 1 (classify.cc:853-854)
    mlen = np.fromiter((len(s) for s in mates), dtype=np.int64, count=len(mates))

    item_mate, _pos, minimizer, ambiguous = scan(db.opts, mates)
    n_items = len(item_mate)
    nitems_m = np.bincount(item_mate, minlength=len(mates))
    # event positions: items in order with one marker slot after each paired mate 1
    markers_before = np.cumsum(has_marker) - has_marker
    ev_item = np.arange(n_items, dtype=np.int64) + markers_before[item_mate]
    n_ev = n_items + int(has_marker.sum())
    slots = nitems_m + has_marker
    ev_frag = np.repeat(mate_frag, slots)

    # token kinds (classify.cc:831-848): AMBIG; else a minimizer different from the previous non-ambiguous one of
    # the same mate (last_minimizer restarts at UINT64_MAX per mate, classify.cc:830) is new: SKIP or LOOKUP
    clean = np.nonzero(~ambiguous)[0]
    cm = minimizer[clean]
    cmate = item_mate[clean]
    new = np.ones(len(clean), dtype=bool)
    new[1:] = (cmate[1:] != cmate[:-1]) | (cm[1:] != cm[:-1])
    h = murmur_hash3_np(cm[new])
    mah = int(db.minimum_acceptable_hash)
    skip = (h < U64(mah)) if mah else np.zeros(len(h), dtype=bool)  # classify.cc:837-840
    lk_h = h[~skip]
    uniq, inv = np.unique(lk_h, return_inverse=True)
    u_taxon, u_first, u_probed = probe(db, uniq)
    lk_taxon = u_taxon[inv]
    lk_first = u_first[inv]
    lk_probed = u_probed[inv]

    # replay (classify.cc:863-908): SKIP -> 0; LOOKUP -> its value; REPEAT -> last_taxon, which is the value of
    # the latest SKIP / LOOKUP (the first clean k-mer of a mate is always one, so the fill never crosses a mate)
    new_idx = np.nonzero(new)[0]
    new_taxon = np.zeros(len(new_idx), dtype=np.uint64)
    new_taxon[~skip] = lk_taxon
    fill = np.where(new, np.cumsum(new) - 1, 0)
    fill = np.maximum.accumulate(fill) if len(fill) else fill
    c_taxon = new_taxon[fill] if len(new_idx) else np.zeros(0, dtype=np.uint64)

    ev_val = np.full(n_ev, MATE, dtype=np.uint64)
    item_val = np.full(n_items, AMBIG, dtype=np.uint64)
    item_val[clean] = c_taxon
    ev_val[ev_item] = item_val  # the marker slots keep MATE

    frag_of_item = mate_frag[item_mate]
    c_frag = frag_of_item[clean]
    lk_frag = c_frag[new_idx[~skip]]
    hit = lk_taxon != 0
    hit_groups = np.bincount(lk_frag[hit], minlength=nf)  # classify.cc:886-887
    total_kmers = np.bincount(frag_of_item, minlength=nf)  # = len(taxa) - paired (classify.cc:912-914)
    # tally: (fragment, taxon) pairs of the nonzero k-mers (classify.cc:899-901)
    tallied = c_taxon != 0
    keys = (c_frag[tallied].astype(np.uint64) << U64(32)) | c_taxon[tallied]
    ukeys, ucounts = np.unique(keys, return_counts=True)
    u_frag = (ukeys >> U64(32)).astype(np.int64)
    u_tax = (ukeys & U64(0xFFFFFFFF)).astype(np.int64)
    distinct = np.bincount(u_frag, minlength=nf)
    bounds = np.concatenate([[0], np.cumsum(distinct)])

    # the vote, per fragment (classify.cc:917-920) and Decision 5
    tax = db.taxonomy
    oracle_call = np.zeros(nf, dtype=np.int64)
    u_tax_l = u_tax.tolist()
    u_cnt_l = ucounts.tolist()
    hit_counts_l: list[dict[int, int]] = [{} for _ in range(nf)] if want_results else []
    for f in np.nonzero(distinct)[0].tolist():
        a, b = int(bounds[f]), int(bounds[f + 1])
        hc = dict(zip(u_tax_l[a:b], u_cnt_l[a:b]))
        if want_results:
            hit_counts_l[f] = hc
        # a lone taxon is ResolveTree's answer (its score is its count > 0); otherwise the reference vote
        vote = u_tax_l[a] if b - a == 1 else resolve_tree(tax, hc, int(total_kmers[f]), params)
        if vote and hit_groups[f] < params.minimum_hit_groups:  # classify.cc:919-920
            vote = 0
        oracle_call[f] = vote
    escalate = (distinct > params.t_max) if params.t_max is not None else np.zeros(nf, dtype=bool)
    call = np.where(escalate, 0, oracle_call)

    # column 5: runs of equal elements of taxa (classify.cc:970-1011)
    ext = tax.external_id
    run_start = np.ones(n_ev, dtype=bool)
    run_start[1:] = (ev_frag[1:] != ev_frag[:-1]) | (ev_val[1:] != ev_val[:-1])
    rs = np.nonzero(run_start)[0]
    rlen = np.diff(np.append(rs, n_ev))
    rval = ev_val[rs]
    rfrag = ev_frag[rs]
    is_tax = (rval != U64(MATE)) & (rval != U64(AMBIG))
    rext = np.zeros(len(rs), dtype=np.uint64)
    rext[is_tax] = ext[rval[is_tax].astype(np.int64)]
    texts = [("|:|" if v == MATE else f"A:{n}" if v == AMBIG else f"{e}:{n}")
             for v, e, n in zip(rval.tolist(), rext.tolist(), rlen.tolist())]
    runs_per_frag = np.bincount(rfrag, minlength=nf)
    rb = np.concatenate([[0], np.cumsum(runs_per_frag)]).tolist()
    rval_l = rval.tolist()
    lines = []
    for f in range(nf):
        frag = frags[f]
        a, b = rb[f], rb[f + 1]
        if a == b:
            hl = "0:0"  # classify.cc:959-960
        else:
            hl = " ".join(texts[a:b]) + (" " if rval_l[b - 1] == AMBIG else "")
        oc = int(oracle_call[f])
        rid = frag[0].id
        if len(frag) == 2:
            rid = trim_pair_info(rid)
            lens = f"{len(frag[0].seq)}|{len(frag[1].seq)}"
        else:
            lens = str(len(frag[0].seq))
        lines.append(f"{'C' if oc else 'U'}\t{rid}\t{int(ext[oc])}\t{lens}\t{hl}\n")

    # statistics (ruling K-1)
    lk_lines = lines_per_lookup(lk_first, lk_probed, db.capacity)
    depth = taxon_depths(tax)
    max_probe = np.zeros(nf, dtype=np.int64)
    np.maximum.at(max_probe, lk_frag, lk_probed)
    max_depth = np.zeros(nf, dtype=np.int64)
    np.maximum.at(max_depth, u_frag, depth[u_tax])

    def isum(fr, w=None):
        if w is None:
            return np.bincount(fr, minlength=nf).astype(np.int64)
        return np.bincount(fr, weights=w.astype(np.float64), minlength=nf).round().astype(np.int64)

    skipped = isum(c_frag[new_idx[skip]])
    repeats = isum(c_frag[~new])
    raw = {
        "bases": np.bincount(mate_frag, weights=mlen.astype(np.float64), minlength=nf).round().astype(np.int64),
        "kmers": total_kmers,
        "minimizer_tokens": isum(c_frag),
        "lookups": isum(lk_frag),
        "skipped_minhash": skipped,
        "repeats": repeats,
        "cells_probed": isum(lk_frag, lk_probed),
        "lines_b1": isum(lk_frag, lk_lines),
        "lines_b2": isum(lk_frag, (lk_lines + 1) // 2),
        "max_probe": np.minimum(max_probe, 0xFFFF),
        "distinct_taxa": np.minimum(distinct, 0xFFFF),
        "max_depth": np.minimum(max_depth, 0xFFFF),
        "hit_groups": hit_groups,
        "call": call,
        "escalate": escalate.astype(np.int64),
    }
    stats = {name: raw[name].astype(dt) for name, dt in STATS_DTYPES.items()}
    probe_hist = np.bincount(np.minimum(lk_probed, PROBE_BINS - 1), minlength=PROBE_BINS).astype(np.uint64)
    lines_hist = np.bincount(np.minimum(lk_lines, LINES_BINS - 1), minlength=LINES_BINS).astype(np.uint64)

    results = None
    if want_results:
        results = []
        ev_b = np.concatenate([[0], np.cumsum(np.bincount(ev_frag, minlength=nf))]).tolist()
        lk_b = np.concatenate([[0], np.cumsum(np.bincount(lk_frag, minlength=nf))]).tolist()
        ev_val_l = ev_val.tolist()
        lk_pairs = list(zip(lk_first.tolist(), lk_probed.tolist()))
        for f in range(nf):
            results.append(Result(
                call=int(call[f]), classified=bool(call[f] != 0), escalate=bool(escalate[f]),
                taxa=ev_val_l[ev_b[f]:ev_b[f + 1]], hit_counts=hit_counts_l[f],
                minimizer_count=int(total_kmers[f]), hit_groups=int(hit_groups[f]),
                lines_touched=lk_pairs[lk_b[f]:lk_b[f + 1]], oracle_call=int(oracle_call[f]),
                skipped_minhash=int(skipped[f]), repeats=int(repeats[f]),
                lens=[len(m.seq) for m in frags[f]]))
    return ChunkOut(lines, stats, probe_hist, lines_hist, int(np.count_nonzero(oracle_call)), results)


def _git_commit() -> str:
    here = Path(__file__).resolve().parent
    try:
        head = subprocess.run(["git", "-C", str(here), "rev-parse", "HEAD"], capture_output=True, text=True,
                              timeout=30).stdout.strip()
        dirty = subprocess.run(["git", "-C", str(here), "status", "--porcelain", "--", str(here.parent)],
                               capture_output=True, text=True, timeout=30).stdout.strip()
        return head + ("+uncommitted" if dirty else "") if head else "unknown"
    except (OSError, subprocess.SubprocessError):
        return "unknown"


_EDGE = 1 << 20  # bytes hashed at each end of an input


def input_identity(path: str) -> dict:
    """What a finished chunk of an interrupted run depends on in one input: size, mtime (ns) and the sha256 of
    its first and last MiB (of the whole file when it is smaller than 2 MiB). A pipe cannot be read twice, so it
    is identified by its path only (and a rerun on a pipe never matches parts written by a run on a file)."""
    st = os.stat(path)
    if not stat.S_ISREG(st.st_mode):
        return {"regular": False}
    h = hashlib.sha256()
    with open(path, "rb") as f:
        if st.st_size <= 2 * _EDGE:
            h.update(f.read())
        else:
            h.update(f.read(_EDGE))
            f.seek(st.st_size - _EDGE)
            h.update(f.read(_EDGE))
    return {"regular": True, "size": st.st_size, "mtime_ns": st.st_mtime_ns, "edges_sha256": h.hexdigest()}


def model_identity() -> str:
    """sha256 over the model's source files (reader, scanner, hash table, classification, batch path)."""
    here = Path(__file__).resolve().parent
    h = hashlib.sha256()
    for name in ("reads.py", "scanner.py", "cht.py", "k2db.py", "classify.py", "batch.py"):
        h.update(name.encode() + b"\0" + (here / name).read_bytes())
    return h.hexdigest()


def _chunks(frags, size):
    buf = []
    for f in frags:
        buf.append(f)
        if len(buf) == size:
            yield buf
            buf = []
    if buf:
        yield buf


def classify_file(db, paths: list[str], params: Params, out_path, stats_path=None, *, paired: bool = False,
                  chunk: int = DEFAULT_CHUNK, progress=None) -> Counter:
    """Classify the read files as `kraken2 [--paired] paths...` would, writing the oracle's standard output to
    out_path and (when stats_path is given) the statistics .npz of ruling K-1. Returns a Counter of fragments,
    classified / unclassified (the output lines' C / U), escalated and bounded_classified (Result.call != 0).

    paired: the files are taken two by two as mate 1 / mate 2 (scripts/kraken2:99-101, classify.cc:333-338).
    A rerun after an interruption reuses the finished chunks in <out_path>.parts/ when inputs (input_identity),
    database, parameters, chunk size and model source (model_identity) are the same; otherwise it refuses."""
    out_path = Path(out_path)
    parts = Path(str(out_path) + ".parts")
    ident = {"db": os.path.abspath(db.path), "paths": [os.path.abspath(p) for p in paths], "paired": paired,
             "params": asdict(params), "chunk": chunk, "inputs": [input_identity(p) for p in paths],
             "model": model_identity(), "stats": stats_path is not None}
    parts.mkdir(parents=True, exist_ok=True)
    ident_file = parts / "ident.json"
    if ident_file.exists():
        if json.loads(ident_file.read_text()) != ident:
            raise RuntimeError(f"{parts} holds parts of another run (other inputs, database, parameters, chunk "
                               f"size or model source); remove it and rerun")
    else:
        ident_file.write_text(json.dumps(ident, sort_keys=True))

    counts = Counter()
    n_chunks = 0
    for i, frs in enumerate(_chunks(reads.read_fragments(list(paths), paired=paired), chunk)):
        n_chunks = i + 1
        txt = parts / f"part_{i:06d}.txt"
        npz = parts / f"part_{i:06d}.npz"
        if txt.exists() and npz.exists():
            continue
        out = classify_batch(db, frs, params)
        tmp = parts / f".part_{i:06d}.npz.tmp"
        with open(tmp, "wb") as f:
            np.savez(f, probe_hist=out.probe_hist, lines_b1_hist=out.lines_hist, **out.stats)
        os.replace(tmp, npz)
        tmp = parts / f".part_{i:06d}.txt.tmp"
        tmp.write_bytes("".join(out.lines).encode("latin-1"))
        os.replace(tmp, txt)
        if progress:
            progress(i, len(frs))

    # join the parts
    tmp_out = Path(str(out_path) + ".tmp")
    cols = {name: [] for name in STATS_DTYPES}
    probe_hist = np.zeros(PROBE_BINS, dtype=np.uint64)
    lines_hist = np.zeros(LINES_BINS, dtype=np.uint64)
    with open(tmp_out, "wb") as fo:
        for i in range(n_chunks):
            data = (parts / f"part_{i:06d}.txt").read_bytes()
            fo.write(data)
            for line in data.split(b"\n")[:-1]:
                counts["classified" if line[:1] == b"C" else "unclassified"] += 1
            with np.load(parts / f"part_{i:06d}.npz") as z:
                for name in STATS_DTYPES:
                    cols[name].append(z[name])
                probe_hist += z["probe_hist"]
                lines_hist += z["lines_b1_hist"]
    os.replace(tmp_out, out_path)
    stats = {name: (np.concatenate(v) if v else np.zeros(0, dtype=STATS_DTYPES[name])) for name, v in cols.items()}
    nfr = len(stats["call"])
    counts["fragments"] = nfr
    counts["escalated"] = int(np.count_nonzero(stats["escalate"]))
    counts["bounded_classified"] = int(np.count_nonzero(stats["call"]))
    if stats_path is not None:
        meta = {"database": os.path.abspath(db.path), "capacity": db.capacity, "size": db.size, "k": db.k,
                "l": db.l, "minimum_acceptable_hash_value": int(db.minimum_acceptable_hash),
                "params": asdict(params), "paired": paired, "read_files": [os.path.abspath(p) for p in paths],
                "fragments": nfr, "model_commit": _git_commit()}
        tmp = Path(str(stats_path) + ".tmp")
        with open(tmp, "wb") as f:
            np.savez(f, probe_hist=probe_hist, lines_b1_hist=lines_hist, meta=np.array(json.dumps(meta)), **stats)
        os.replace(tmp, stats_path)
    shutil.rmtree(parts)
    return counts
