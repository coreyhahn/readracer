# SPDX-License-Identifier: Apache-2.0
"""Classification of one fragment, the vote and the output line: the reference path (arch.md 6-8).

Transcribed statement by statement from a reading of Kraken 2 (MIT) at tag 2.17.2, commit
8c190b1b668825935dbf6dee5f969227dc8269bb: src/classify.cc ClassifySequence (791-968), ResolveTree (728-780),
TrimPairInfo (782-789), AddHitlistString (970-1011). Confidence 0, no --quick, nucleotide index (arch.md 1).

Two calls per fragment (Decision 5):
- ``Result.oracle_call`` is the oracle's call: the vote over the unbounded tally, voided by the hit-group rule.
  The output line is always printed from it.
- ``Result.call`` / ``.classified`` / ``.escalate`` are the bounded tally's (the RTL contract, arch.md 10.2): with
  ``Params.t_max = N`` a fragment whose tally holds more than N distinct taxa is escalated and has call 0. With
  ``t_max = None`` (the oracle's behaviour) ``call == oracle_call``.
"""
from __future__ import annotations

import math
import weakref
from dataclasses import dataclass, field

import numpy as np

from kmer.cht import lookup, murmur_hash3
from kmer.scanner import minimizers

_M64 = (1 << 64) - 1
# taxid_t is uint64_t, TAXID_MAX = (taxid_t) -1 (kraken2_data.h:27-28)
MATE = _M64  # MATE_PAIR_BORDER_TAXON = TAXID_MAX (classify.cc:34)
AMBIG = _M64 - 2  # AMBIGUOUS_SPAN_TAXON = TAXID_MAX - 2 (classify.cc:36)

# token kinds of classify.cc:42-43 (TOK_BORDER_FRAME is translated search only)
TOK_LOOKUP, TOK_SKIP, TOK_REPEAT, TOK_AMBIG, TOK_BORDER_MATE = 0, 1, 2, 3, 4


@dataclass(frozen=True)
class Params:
    # The oracle is run through the kraken2 wrapper, whose default is --minimum-hit-groups 2
    # (scripts/kraken2:50, passed as -g at scripts/kraken2:141); bare classify defaults to 0 (classify.cc:105).
    minimum_hit_groups: int = 2
    # Decision 5: the hardware tally's capacity; None = unbounded (the oracle).
    t_max: int | None = None


@dataclass
class Result:
    call: int  # internal taxon of the bounded call, 0 = unclassified (0 when escalate)
    classified: bool  # call != 0
    escalate: bool  # t_max is set and len(hit_counts) > t_max
    taxa: list[int]  # one element per k-mer (taxon, AMBIG) of each mate, MATE between the mates
    hit_counts: dict[int, int]  # nonzero taxon -> k-mers carrying it
    minimizer_count: int  # total_kmers (classify.cc:912-914), passed to ResolveTree as total_minimizers
    hit_groups: int  # minimizer_hit_groups: LOOKUPs that hit (classify.cc:886-887)
    lines_touched: list[tuple[int, int]]  # per lookup made, in order: (first cell index, cells probed)
    oracle_call: int = 0  # the unbounded call; output_line prints this one
    skipped_minhash: int = 0  # SKIP tokens (classify.cc:837-840)
    repeats: int = 0  # REPEAT tokens (classify.cc:846-848)
    lens: list[int] = field(default_factory=list)  # length of each mate (the output line's column 4)


def resolve_tree(taxonomy, hit_counts: dict[int, int], total_minimizers: int, params: Params) -> int:
    """ResolveTree (classify.cc:728-780) with confidence 0."""
    max_taxon = 0
    max_score = 0
    # classify.cc:733: required_score = ceil(confidence * total_minimizers); the wrapper's --confidence 0
    # (scripts/kraken2:45) is the only value in scope (arch.md 1)
    required_score = math.ceil(0.0 * total_minimizers)
    for taxon in hit_counts:  # classify.cc:736-755
        score = 0
        for taxon2, count in hit_counts.items():
            if taxonomy.is_a_ancestor_of_b(taxon2, taxon):
                score += count
        if score > max_score:
            max_score = score
            max_taxon = taxon
        elif score == max_score:
            max_taxon = taxonomy.lca(max_taxon, taxon)
    max_score = hit_counts.get(max_taxon, 0)  # classify.cc:758
    while max_taxon and max_score < required_score:  # classify.cc:760-777, never entered at confidence 0
        max_score = 0
        for taxon, count in hit_counts.items():
            if taxonomy.is_a_ancestor_of_b(max_taxon, taxon):
                max_score += count
        if max_score >= required_score:
            return max_taxon
        max_taxon = int(taxonomy.parent[max_taxon])
    return max_taxon


def finish(db, taxa, hit_counts, hit_groups, paired, params, lines_touched, skipped, repeats, lens) -> Result:
    """classify.cc:910-920 and Decision 5, shared by the reference and the batch path."""
    total_kmers = len(taxa) - (1 if paired else 0)  # classify.cc:912-914
    oracle_call = resolve_tree(db.taxonomy, hit_counts, total_kmers, params)  # classify.cc:917
    if oracle_call and hit_groups < params.minimum_hit_groups:  # classify.cc:919-920
        oracle_call = 0
    escalate = params.t_max is not None and len(hit_counts) > params.t_max
    call = 0 if escalate else oracle_call
    return Result(call=call, classified=call != 0, escalate=escalate, taxa=taxa, hit_counts=hit_counts,
                  minimizer_count=total_kmers, hit_groups=hit_groups, lines_touched=lines_touched,
                  oracle_call=oracle_call, skipped_minhash=skipped, repeats=repeats, lens=lens)


def classify_fragment(db, seqs: list[bytes], params: Params) -> Result:
    """ClassifySequence (classify.cc:791-968) for one fragment: seqs = [mate] single-end, [mate1, mate2]
    paired. db is a K2Db (or an object with its attributes)."""
    if len(seqs) not in (1, 2):
        raise ValueError("a fragment is one sequence or a pair")
    paired = len(seqs) == 2
    mah = db.minimum_acceptable_hash
    # Phase 1: the token stream (classify.cc:815-855)
    tokens: list[tuple[int, int]] = []
    for mate_num in range(2):
        if mate_num == 1 and not paired:  # classify.cc:816-817
            break
        last_minimizer = _M64  # classify.cc:830
        for minimizer, _pos in minimizers(seqs[mate_num], db.opts):  # classify.cc:828, 831
            if minimizer is None:  # scanner.is_ambiguous(), classify.cc:832-834
                tokens.append((TOK_AMBIG, 0))
            elif minimizer != last_minimizer:  # classify.cc:835-845
                last_minimizer = minimizer
                if mah and murmur_hash3(minimizer) < mah:
                    tokens.append((TOK_SKIP, 0))
                else:
                    tokens.append((TOK_LOOKUP, minimizer))
            else:  # classify.cc:846-848
                tokens.append((TOK_REPEAT, 0))
        if paired and mate_num == 0:  # classify.cc:853-854
            tokens.append((TOK_BORDER_MATE, 0))
    # Phase 2 (classify.cc:857-861, GetBatch = Get per key, compact_hash.h:379-392) and phase 3, the replay
    # (classify.cc:863-908), merged: each LOOKUP is resolved when it is replayed, in token order.
    taxa: list[int] = []
    hit_counts: dict[int, int] = {}
    lines_touched: list[tuple[int, int]] = []
    hit_groups = 0
    skipped = repeats = 0
    last_taxon = 0  # classify.cc:865, once per fragment
    for kind, minimizer in tokens:
        if kind == TOK_AMBIG:  # classify.cc:870-872
            taxa.append(AMBIG)
            continue
        if kind == TOK_BORDER_MATE:  # classify.cc:876-878
            taxa.append(MATE)
            continue
        if kind == TOK_SKIP:  # classify.cc:879-882
            taxon = 0
            last_taxon = 0
            skipped += 1
        elif kind == TOK_LOOKUP:  # classify.cc:883-891
            taxon, first, probed = lookup(db, murmur_hash3(minimizer))
            lines_touched.append((first, probed))
            last_taxon = taxon
            if taxon:
                hit_groups += 1
        else:  # TOK_REPEAT, classify.cc:892-897
            taxon = last_taxon
            repeats += 1
        taxa.append(taxon)  # classify.cc:899-901
        if taxon:
            hit_counts[taxon] = hit_counts.get(taxon, 0) + 1
    return finish(db, taxa, hit_counts, hit_groups, paired, params, lines_touched, skipped, repeats,
                  [len(s) for s in seqs])


def trim_pair_info(record_id: str) -> str:
    """TrimPairInfo (classify.cc:782-789)."""
    if len(record_id) <= 2:
        return record_id
    if record_id[-2] == "/" and record_id[-1] in "12":
        return record_id[:-2]
    return record_id


def hitlist_string(taxa: list[int], external_id) -> str:
    """Column 5: "0:0" for an empty list (classify.cc:959-960), else AddHitlistString (classify.cc:970-1011).
    external_id[t] is taxonomy node t's external ID."""
    if not taxa:
        return "0:0"
    out: list[str] = []
    last_code = taxa[0]
    code_count = 1

    def run(code: int, count: int, final: bool) -> str:
        if code == MATE:  # classify.cc:992-993, 1008-1009
            return "|:|" if final else "|:| "
        if code == AMBIG:  # classify.cc:984-985, 1000-1001: always followed by a space, also when final
            return f"A:{count} "
        return f"{int(external_id[code])}:{count}" + ("" if final else " ")

    for code in taxa[1:]:
        if code == last_code:
            code_count += 1
        else:
            out.append(run(last_code, code_count, False))
            code_count = 1
            last_code = code
    out.append(run(last_code, code_count, True))
    return "".join(out)


def output_line(db, record_id: str, lens: list[int], result: Result) -> str:
    """The oracle's standard output line for the fragment, without the newline (classify.cc:928-965).

    It is printed from ``result.oracle_call``, the unbounded vote, never from ``result.call``: an escalated
    fragment (Decision 5) still prints what the oracle prints. There is deliberately no parameter through which
    a call could be passed in; to print a bounded-tally CALL record use ``result.call`` with arch.md 10.2.

    record_id: mate 1's ID (Record.id); lens: [len] single-end, [len1, len2] paired.
    """
    paired = len(lens) == 2
    call = result.oracle_call
    ext = db.taxonomy.external_id
    cols = [
        "C" if call else "U",  # classify.cc:928-931
        trim_pair_info(record_id) if paired else record_id,  # classify.cc:932-935
        str(int(ext[call])),  # classify.cc:937, 946
        "|".join(str(n) for n in lens),  # classify.cc:950-953
        hitlist_string(result.taxa, ext),  # classify.cc:959-962
    ]
    return "\t".join(cols)


_DEPTHS: "weakref.WeakKeyDictionary" = weakref.WeakKeyDictionary()


def taxon_depths(taxonomy) -> np.ndarray:
    """depth[t] = number of parent steps from t to the root (node 1, depth 0); parents are lower-numbered
    (taxonomy.h:19), so one pass in ID order suffices."""
    d = _DEPTHS.get(taxonomy)
    if d is None:
        parent = taxonomy.parent
        d = np.zeros(len(parent), dtype=np.int64)
        for t in range(2, len(parent)):
            d[t] = d[int(parent[t])] + 1
        _DEPTHS[taxonomy] = d
    return d


def lookup_lines(first: int, probed: int, capacity: int) -> int:
    """64-byte lines (16 cells) touched by one lookup; a probe that wraps past the last cell counts the lines
    of both pieces (controller's ruling K-1)."""
    end = first + probed
    if end <= capacity:
        return (end - 1) // 16 - first // 16 + 1
    return ((capacity - 1) // 16 - first // 16 + 1) + ((end - capacity - 1) // 16 + 1)


def stats_row(db, result: Result) -> dict[str, int]:
    """The per-fragment statistics of the stats file (ruling K-1), from a reference Result."""
    lines = [lookup_lines(f, p, db.capacity) for f, p in result.lines_touched]
    depth = taxon_depths(db.taxonomy)
    ambiguous = sum(1 for t in result.taxa if t == AMBIG)
    return {
        "bases": sum(result.lens),
        "kmers": result.minimizer_count,
        "minimizer_tokens": result.minimizer_count - ambiguous,
        "lookups": len(result.lines_touched),
        "skipped_minhash": result.skipped_minhash,
        "repeats": result.repeats,
        "cells_probed": sum(p for _, p in result.lines_touched),
        "lines_b1": sum(lines),
        "lines_b2": sum((n + 1) // 2 for n in lines),
        "max_probe": min(max((p for _, p in result.lines_touched), default=0), 0xFFFF),
        "distinct_taxa": min(len(result.hit_counts), 0xFFFF),
        "max_depth": min(max((int(depth[t]) for t in result.hit_counts), default=0), 0xFFFF),
        "hit_groups": result.hit_groups,
        "call": result.call,
        "escalate": int(result.escalate),
    }
