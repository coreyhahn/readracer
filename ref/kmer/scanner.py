# SPDX-License-Identifier: Apache-2.0
"""Kraken 2's minimizer scanner, statement by statement (docs/arch.md section 3).

Transcribed from a reading of Kraken 2 (MIT) at tag 2.17.2, commit 8c190b1b668825935dbf6dee5f969227dc8269bb:
src/mmscanner.cc (MinimizerScanner::LoadSequence, NextMinimizer, reverse_complement, canonical_representation)
and src/mmscanner.h (is_ambiguous). Only the nucleotide path with revcom_version 1 is modelled.

minimizers(seq, db_opts) yields one item per k-mer of seq, in the order NextMinimizer returns them, as
(minimizer, pos): pos is the k-mer's first base (0-based), minimizer is None where the scanner reports the
k-mer ambiguous (classify.cc:831-834 tests is_ambiguous() after every NextMinimizer()).
"""
from __future__ import annotations

from collections import deque
from typing import Iterator

BITS_PER_CHAR_DNA = 2  # mmscanner.h:17
_M64 = (1 << 64) - 1
OTHER = 4  # Decision 6's code for "any other character"


def _base_code_table() -> bytes:
    # mmscanner.cc:39-46 with set_lookup_table_character (mmscanner.cc:15-18): every byte "not a base"
    # (UINT8_MAX in the source), then A C G T and their lower case -> 0 1 2 3.
    t = bytearray([OTHER] * 256)
    for ch, val in ((b"A", 0), (b"C", 1), (b"G", 2), (b"T", 3)):
        t[ch[0]] = val
        t[ch.lower()[0]] = val
    return bytes(t)


# BASE_CODE[byte] is 0-3 for A C G T (either case) and 4 for every other byte. Bytes >= 0x80 index the source's
# table with a negative (signed char) subscript at mmscanner.cc:129: undefined there, "other" here (arch.md 12).
BASE_CODE: bytes = _base_code_table()


def reverse_complement(kmer: int, n: int) -> int:
    """MinimizerScanner::reverse_complement, revcom_version 1 (mmscanner.cc:194-216)."""
    kmer = ((kmer & 0xCCCCCCCCCCCCCCCC) >> 2) | ((kmer & 0x3333333333333333) << 2)
    kmer = ((kmer & 0xF0F0F0F0F0F0F0F0) >> 4) | ((kmer & 0x0F0F0F0F0F0F0F0F) << 4)
    kmer = ((kmer & 0xFF00FF00FF00FF00) >> 8) | ((kmer & 0x00FF00FF00FF00FF) << 8)
    kmer = ((kmer & 0xFFFF0000FFFF0000) >> 16) | ((kmer & 0x0000FFFF0000FFFF) << 16)
    kmer = ((kmer >> 32) | (kmer << 32)) & _M64
    return ((~kmer & _M64) >> (64 - n * 2)) & ((1 << (n * 2)) - 1)


def canonical_representation(kmer: int, n: int) -> int:
    """mmscanner.cc:218-221: the smaller of the l-mer and its reverse complement."""
    revcom = reverse_complement(kmer, n)
    return kmer if kmer < revcom else revcom


def minimizers(seq: bytes, db_opts) -> Iterator[tuple[int | None, int]]:
    k = int(db_opts.k)
    l = int(db_opts.l)  # noqa: E741
    if not db_opts.dna_db:
        raise ValueError("dna_db = False: the protein scanner (mmscanner.cc:47-95) is not modelled")
    if int(db_opts.revcom_version) != 1:
        raise ValueError(f"revcom_version = {db_opts.revcom_version}: only version 1 (mmscanner.cc:215) is modelled")
    bits_per_char = BITS_PER_CHAR_DNA
    if l > (64 - 1) // bits_per_char:  # mmscanner.cc:28-30
        raise ValueError(f"l = {l} exceeds the 64-bit l-mer")
    if not 1 <= l <= k:
        raise ValueError(f"need 1 <= l <= k, got k = {k}, l = {l}")
    lmer_mask = (1 << (l * bits_per_char)) - 1  # mmscanner.cc:31-33
    toggle_mask = int(db_opts.toggle_mask) & lmer_mask  # mmscanner.cc:34
    spaced_seed_mask = int(db_opts.spaced_seed_mask)
    ambig_code = (1 << bits_per_char) - 1  # mmscanner.cc:120
    code = BASE_CODE

    # LoadSequence(seq) with start 0, finish = size (mmscanner.cc:98-113; classify.cc:828)
    start = 0
    finish = len(seq)
    str_pos = start
    if (finish - start) + 1 < l:  # mmscanner.cc:105-106
        str_pos = finish
    queue: deque[list[int]] = deque()  # MinimizerData {candidate, pos} (mmscanner.h:21-24)
    queue_pos = 0
    loaded_ch = 0
    last_minimizer = _M64  # ~0
    last_ambig = 0
    lmer = 0

    while True:  # one iteration = one call of NextMinimizer() (mmscanner.cc:115-190)
        if str_pos >= finish:  # mmscanner.cc:116-117
            return
        changed_minimizer = False
        returned = False
        while not changed_minimizer:  # mmscanner.cc:121
            if loaded_ch == l:  # mmscanner.cc:123-124
                loaded_ch -= 1
            early = False
            while loaded_ch < l and str_pos < finish:  # char loading loop, mmscanner.cc:125-148
                loaded_ch += 1
                lmer <<= bits_per_char
                last_ambig <<= bits_per_char
                lookup_code = code[seq[str_pos]]
                str_pos += 1
                if lookup_code == OTHER:  # mmscanner.cc:130-136
                    queue.clear()
                    queue_pos = 0
                    lmer = 0
                    loaded_ch = 0
                    last_ambig |= ambig_code
                else:
                    lmer |= lookup_code
                lmer &= lmer_mask  # mmscanner.cc:139-140
                last_ambig &= lmer_mask
                if (str_pos - start) >= k and loaded_ch < l:  # mmscanner.cc:146-147
                    early = True
                    break
            if early:
                returned = True
                break
            if loaded_ch < l:  # mmscanner.cc:149-150
                return
            canonical_lmer = canonical_representation(lmer, l)  # mmscanner.cc:151
            if spaced_seed_mask:  # mmscanner.cc:152-153
                canonical_lmer &= spaced_seed_mask
            candidate_lmer = canonical_lmer ^ toggle_mask  # mmscanner.cc:154
            if k == l:  # mmscanner.cc:155-158
                last_minimizer = candidate_lmer ^ toggle_mask
                returned = True
                break
            while queue and queue[-1][0] > candidate_lmer:  # mmscanner.cc:160-161
                queue.pop()
            data = [candidate_lmer, queue_pos]  # mmscanner.cc:162
            if not queue and queue_pos >= k - l:  # mmscanner.cc:163-167
                changed_minimizer = True
            queue.append(data)  # mmscanner.cc:168
            if queue[0][1] < queue_pos - k + l:  # mmscanner.cc:170-175
                queue.popleft()
                changed_minimizer = True
            if queue_pos == k - l:  # mmscanner.cc:178-179
                changed_minimizer = True
            queue_pos += 1  # mmscanner.cc:180
            if str_pos >= k:  # mmscanner.cc:183-185
                break
        if not returned:  # mmscanner.cc:187-189
            assert queue
            last_minimizer = queue[0][0] ^ toggle_mask
        # is_ambiguous() (mmscanner.h:47-49), evaluated by the caller after the return
        ambiguous = (queue_pos < k - l) or (last_ambig != 0)
        yield (None if ambiguous else last_minimizer, str_pos - k)
