# SPDX-License-Identifier: Apache-2.0
"""The minimizer scanner (arch.md section 3).

Citations are file:line at Kraken 2 tag 2.17.2 (commit 8c190b1b).
"""
import random
from dataclasses import dataclass

import pytest

from kmer import scanner
from kmer.scanner import BASE_CODE, minimizers


@dataclass(frozen=True)
class Opts:  # the fields of opts.k2d the scanner reads, as both indexes store them
    k: int = 35
    l: int = 31
    spaced_seed_mask: int = 0x3FFFFFFFF3333333
    toggle_mask: int = 0xE37E28C4271B5A2D
    dna_db: bool = True
    revcom_version: int = 1


OPTS = Opts()
K, L = OPTS.k, OPTS.l
TOGGLE = OPTS.toggle_mask & ((1 << 2 * L) - 1)  # mmscanner.cc:31-34
COMP = {"A": "T", "C": "G", "G": "C", "T": "A"}
ENC = {"A": 0, "C": 1, "G": 2, "T": 3}


def _rc(s: str) -> str:
    return "".join(COMP[c] for c in reversed(s))


def _candidate(lmer: str) -> int:
    """Independent string form of mmscanner.cc:151-154 (canonical, seed mask, toggle)."""
    f = int("".join(str(ENC[c]) for c in lmer), 4)
    r = int("".join(str(ENC[c]) for c in _rc(lmer)), 4)
    return (min(f, r) & OPTS.spaced_seed_mask) ^ TOGGLE


def _naive_min(window: str) -> int:
    return min(_candidate(window[j:j + L]) for j in range(len(window) - L + 1)) ^ TOGGLE


def test_base_code_table():
    # mmscanner.cc:15-18 and 39-46: A C G T (either case) -> 0..3, every other byte
    # -> "not a base" (UINT8_MAX in the source, 4 here: Decision 6's "other")
    assert len(BASE_CODE) == 256
    for ch, v in zip(b"ACGT", range(4)):
        assert BASE_CODE[ch] == v and BASE_CODE[ch + 32] == v
    assert sum(1 for v in BASE_CODE if v != 4) == 8
    for ch in b"NnUuRYKMSWBDHVX-.*\r\n \t\0\xff":
        assert BASE_CODE[ch] == 4


def test_scanner_known_answer():
    # One k-mer (35 bases) has k - l + 1 = 5 l-mers. Each l-mer is 2 bits per base,
    # first base most significant (mmscanner.cc:126-139); canonical = min(fwd, revcomp)
    # (mmscanner.cc:218-221); masked by the spaced seed 0x3ffffffff3333333
    # (mmscanner.cc:152-153; seven 00 base pairs among the last 14 bases); XORed with
    # the toggle mask cut to 62 bits, 0xe37e28c4271b5a2d & (2^62-1) = 0x237e28c4271b5a2d
    # (mmscanner.cc:34, 154). The smallest candidate wins (mmscanner.cc:160-175) and
    # the minimizer is that candidate XOR the toggle again (mmscanner.cc:188).
    #
    # j  l-mer (31)                      revcomp                         canonical
    # 0  GATTACACGTTGCAAGGCTTAACCGGTACAT ATGTACCGGTTAAGCCTTGCAACGTGTAATC rev
    #    fwd 23c46f90a7c16b13  rev 0ec5af097e41bb0d  masked 0ec5af0972013301
    #    candidate 2dbb87cd551a692c
    # 1  ATTACACGTTGCAAGGCTTAACCGGTACATG CATGTACCGGTTAAGCCTTGCAACGTGTAAT fwd
    #    fwd 0f11be429f05ac4e  rev 13b16bc25f906ec3  masked 0f11be4293012002
    #    candidate 2c6f9686b41a7a2f
    # 2  TTACACGTTGCAAGGCTTAACCGGTACATGC GCATGTACCGGTTAAGCCTTGCAACGTGTAA rev
    #    fwd 3c46f90a7c16b139  rev 24ec5af097e41bb0  masked 24ec5af093201330
    #    candidate 07927234b43b491d   <- smallest
    # 3  TACACGTTGCAAGGCTTAACCGGTACATGCA TGCATGTACCGGTTAAGCCTTGCAACGTGTA fwd
    #    fwd 311be429f05ac4e4  rev 393b16bc25f906ec  masked 311be429f0120020
    #    candidate 1265ccedd7095a0d
    # 4  ACACGTTGCAAGGCTTAACCGGTACATGCAT ATGCATGTACCGGTTAAGCCTTGCAACGTGT fwd
    #    fwd 046f90a7c16b1393  rev 0e4ec5af097e41bb  masked 046f90a7c1231313
    #    candidate 2711b863e638493e
    # minimizer = 07927234b43b491d ^ 237e28c4271b5a2d = 24ec5af093201330
    seq = "GATTACACGTTGCAAGGCTTAACCGGTACATGCAT"
    assert len(seq) == 35
    candidates = [0x2DBB87CD551A692C, 0x2C6F9686B41A7A2F, 0x07927234B43B491D,
                  0x1265CCEDD7095A0D, 0x2711B863E638493E]
    for j, c in enumerate(candidates):
        assert _candidate(seq[j:j + L]) == c  # the comment's arithmetic, re-done
    assert list(minimizers(seq.encode(), OPTS)) == [(0x24EC5AF093201330, 0)]
    assert list(minimizers(seq.lower().encode(), OPTS)) == [(0x24EC5AF093201330, 0)]
    # one base more: two k-mers; the second window drops l-mer 0 and adds l-mer 5
    seq2 = seq + "G"
    got = list(minimizers(seq2.encode(), OPTS))
    assert got == [(0x24EC5AF093201330, 0), (_naive_min(seq2[1:]), 1)]


def _random_seq(rng, n):
    return "".join(rng.choice("ACGT") for _ in range(n))


def test_scanner_revcomp_invariant():
    # canonical l-mers (mmscanner.cc:151, 218-221) make a k-mer and its reverse
    # complement give the same minimizer; with no ambiguous base the scanner's
    # sequence for revcomp(seq) is the reverse of the sequence for seq. l = 31 is odd,
    # so no l-mer equals its own reverse complement (no canonical tie).
    rng = random.Random(35)
    for n in [35, 36, 40, 64, 100, 151, 250, 301]:
        for _ in range(4):
            s = _random_seq(rng, n)
            fwd = list(minimizers(s.encode(), OPTS))
            rev = list(minimizers(_rc(s).encode(), OPTS))
            assert len(fwd) == len(rev) == n - K + 1
            assert [m for m, _ in rev] == [m for m, _ in reversed(fwd)]
            assert [p for _, p in fwd] == list(range(n - K + 1))
            assert all(m is not None for m, _ in fwd)
            # and every value is the plain minimum over the k-mer's l-mers
            assert [m for m, _ in fwd] == [_naive_min(s[p:p + K]) for p in range(n - K + 1)]
    # a read built from a k-mer and its own reverse complement is symmetric
    s = _random_seq(rng, 50)
    pal = s + _rc(s)
    got = [m for m, _ in minimizers(pal.encode(), OPTS)]
    assert got == got[::-1]


def _source_rule(s: str):
    """What mmscanner.cc yields per k-mer start p, stated from the source.

    The char loop resets on a non-ACGT byte (mmscanner.cc:129-136) and the scanner
    reports a k-mer as ambiguous while queue_pos_ < k - l or an ambiguous base is
    still among the last l loaded (mmscanner.h:47-49). queue_pos_ is compared after
    its increment (mmscanner.cc:180), so the k-mer whose FIRST base is the ambiguous
    one is reported as unambiguous, with the minimum over the k - l l-mers of its last
    k - 1 bases. Every k-mer with an ambiguous base among its last k - 1 bases is
    ambiguous.
    """
    out = []
    for p in range(len(s) - K + 1):
        tail = s[p + 1:p + K]
        if any(c not in ENC for c in tail):
            out.append((None, p))
        elif s[p] in ENC:
            out.append((_naive_min(s[p:p + K]), p))
        else:
            out.append((_naive_min(tail), p))
    return out


def test_scanner_ambiguous_reset():
    rng = random.Random(31)
    base = _random_seq(rng, 160)
    cases = []
    for a in [0, 1, 3, 4, 5, K - 2, K - 1, K, K + 1, 80, 159]:
        cases.append(base[:a] + "N" + base[a + 1:])
    cases.append(base[:60] + "NN" + base[62:])
    cases.append(base[:40] + "N" + base[41:40 + K] + "N" + base[41 + K:])
    cases.append(base[:40] + "n" + base[41:70] + "R" + base[71:90] + "." + base[91:])
    cases.append(base[:50] + "N" * 40 + base[90:])
    cases.append(base[:100].replace("A", "N"))
    for s in cases:
        upper = s.upper().replace("n", "N")
        got = list(minimizers(s.encode(), OPTS))
        assert got == _source_rule(upper.replace("R", "N").replace(".", "N"))
    # explicitly: N at position 80 -> k-mers 46..79 contain it at a later base
    # (ambiguous); k-mer 80 starts with it and still gets a minimizer
    s = base[:80] + "N" + base[81:]
    got = dict((p, m) for m, p in minimizers(s.encode(), OPTS))
    assert all(got[p] is None for p in range(80 - K + 1, 80))
    assert got[80 - K] == _naive_min(s[80 - K:80])
    assert got[80] == _naive_min(s[81:80 + K]) and got[80] is not None
    assert got[81] == _naive_min(s[81:81 + K])


def test_scanner_short_reads():
    # one item per k-mer: none below k bases (mmscanner.cc:105-106, 149-150), one at k
    rng = random.Random(7)
    for n in [0, 1, L - 2, L - 1, L, K - 1]:
        assert list(minimizers(_random_seq(rng, n).encode(), OPTS)) == []
    assert len(list(minimizers(_random_seq(rng, K).encode(), OPTS))) == 1
    assert list(minimizers(b"N" * 100, OPTS)) == [(None, p) for p in range(100 - K + 1)]


def test_scanner_rejects_protein_and_old_revcom():
    with pytest.raises(ValueError, match="dna_db"):
        list(minimizers(b"ACGT" * 10, Opts(dna_db=False)))
    with pytest.raises(ValueError, match="revcom_version"):
        list(minimizers(b"ACGT" * 10, Opts(revcom_version=0)))
    assert scanner.BASE_CODE is BASE_CODE
