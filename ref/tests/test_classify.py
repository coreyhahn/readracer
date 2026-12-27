# SPDX-License-Identifier: Apache-2.0
"""Fragment classification, the vote and the output line (arch.md 6-8), on hand-made tiny databases.

Citations are file:line at Kraken 2 tag 2.17.2 (commit 8c190b1b). Expected values are worked by hand from the
rules; the only computed inputs are Task 2's tested functions (scanner, murmur_hash3) used to place a
minimizer's cell in a table.

The reads are homopolymers joined by N, whose minimizers are worked by hand:
- A (or T) run: every l-mer is all-A = 0, its reverse complement all-T = 2^62 - 1, canonical 0, masked 0;
  the minimizer is 0 (mmscanner.cc:151-154, 188). MurmurHash3(0) = 0 (kv_store.h:59-67): home cell 0, key 0.
- C (or G) run: all-C = 0x1555555555555555 (01 x 31) < all-G = 0x2aaa...; masked with 0x3ffffffff3333333:
  M_C = 0x1555555551111111.
- X*36 + N + Y*36 (73 bases, 39 k-mers): k-mers 0, 1 are X; k-mers 2..35 have the N among their last 34 bases:
  AMBIG (arch.md 3.7); k-mer 36 starts at the N and takes its minimizer from its last 34 bases (Y); 37, 38 are Y.
"""
import itertools
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from conftest import CAP, H_C, HOME_C, KB, M_C, VB, ac_cells, run_oracle
from kmer import classify as kc
from kmer.classify import AMBIG, MATE, Params, classify_fragment, output_line, resolve_tree
from kmer.k2db import K2Db
from kmer.reads import read_fastx
from kmer.scanner import minimizers

CORE = Path(__file__).resolve().parents[2]
SMALL = CORE / "data" / "index_small" / "db"
ZYMO_1 = CORE / "data" / "reads" / "zymo_mock" / "zymo_mock_1000000_1.fastq"

A, C, N = b"A" * 36, b"C" * 36, b"N"
_cells = ac_cells


@pytest.fixture
def db(ac_db):
    return ac_db


def test_homopolymer_minimizers_as_worked(db):
    # the hand-worked minimizers above, checked against Task 2's scanner
    assert [m for m, _ in minimizers(A, db.opts)] == [0, 0]
    assert [m for m, _ in minimizers(C, db.opts)] == [M_C, M_C]
    assert [m for m, _ in minimizers(A + N + C, db.opts)] == [0, 0] + [None] * 34 + [M_C] * 3


def test_resolve_tree_tie_is_lca(tiny_db):
    tax = tiny_db({}, 64).taxonomy
    p = Params()
    # classify.cc:748-754: equal scores -> LCA. Leaves 4 and 5 (siblings under 2), 3 hits each: score 3 each.
    for counts, want in (({4: 3, 5: 3}, 2),
                         # 6 (path 6,4) and 5: scores 6 -> 2, 5 -> 2, 4 -> 1: tie of 6 and 5 -> LCA 2
                         ({6: 1, 4: 1, 5: 2}, 2),
                         # 4 and 3 in different subtrees: LCA is the root
                         ({4: 2, 3: 2}, 1),
                         # three-way tie 4, 5, 3 -> LCA(4, 5, 3) = 1
                         ({4: 1, 5: 1, 3: 1}, 1)):
        # the result does not depend on the unordered_map's iteration order
        for perm in itertools.permutations(counts.items()):
            assert resolve_tree(tax, dict(perm), 10, p) == want, (perm, want)
    assert resolve_tree(tax, {}, 0, p) == 0


def test_resolve_tree_path_score(tiny_db):
    tax = tiny_db({}, 64).taxonomy
    p = Params()
    # score(t) = sum of hit_counts[t2] over t2 in the tally with IsAAncestorOfB(t2, t) (classify.cc:736-746)
    # {1:1, 2:1, 4:1, 3:1}: 1 -> 1, 2 -> 2, 4 -> 3 (4, 2, 1), 3 -> 2 (3, 1): 4 wins with fewer own hits
    assert resolve_tree(tax, {1: 1, 2: 1, 4: 1, 3: 1}, 4, p) == 4
    # {1:1, 2:1, 4:1, 3:2}: 4 -> 3, 3 -> 3: tie -> LCA(4, 3) = 1
    assert resolve_tree(tax, {1: 1, 2: 1, 4: 1, 3: 2}, 5, p) == 1
    # {6:1, 4:1, 2:1, 3:2}: 6 -> 3 (6, 4, 2; the root is not in the tally), 3 -> 2: 6
    assert resolve_tree(tax, {6: 1, 4: 1, 2: 1, 3: 2}, 5, p) == 6
    # a lone taxon is the call whatever its count
    assert resolve_tree(tax, {5: 1}, 1, p) == 5
    # an ancestor with many hits wins over its leaf only by its own path: {2: 5, 4: 1}: 2 -> 5, 4 -> 6: 4
    assert resolve_tree(tax, {2: 5, 4: 1}, 6, p) == 4


def test_min_hit_groups(db):
    # A*40: 6 k-mers, one LOOKUP (hits 4) and 5 REPEATs (classify.cc:846-848, 892-897): hit_counts {4: 6} but
    # minimizer_hit_groups 1 (classify.cc:886-887); the wrapper's -g 2 voids the call (classify.cc:919-920)
    r = classify_fragment(db, [b"A" * 40], Params())
    assert r.hit_counts == {4: 6} and r.hit_groups == 1
    assert (r.oracle_call, r.call, r.classified) == (0, 0, False)
    for g, want in ((1, 4), (0, 4), (2, 0)):
        r = classify_fragment(db, [b"A" * 40], Params(minimum_hit_groups=g))
        assert (r.oracle_call, r.call, r.classified) == (want, want, want != 0)
    # a pair of A*36: each mate's first k-mer is a LOOKUP (last_minimizer restarts, classify.cc:830): 2 groups
    pair = [A, A]
    assert classify_fragment(db, pair, Params()).call == 4
    assert classify_fragment(db, pair, Params(minimum_hit_groups=3)).call == 0


def test_escalate_over_t_max(db):
    # A*36 + N + C*36: taxa [4, 4, A x 34, 5, 5, 5]; hit_counts {4: 2, 5: 3}: scores 2 and 3 -> 5; 2 groups
    seqs = [A + N + C]
    free = classify_fragment(db, seqs, Params())
    assert (free.call, free.oracle_call, free.classified, free.escalate) == (5, 5, True, False)
    assert free.hit_counts == {4: 2, 5: 3} and free.hit_groups == 2 and free.minimizer_count == 39
    # Decision 5: more than t_max distinct taxa -> ESCALATE, no call; the rest is unchanged
    bounded = classify_fragment(db, seqs, Params(t_max=1))
    assert (bounded.call, bounded.classified, bounded.escalate) == (0, False, True)
    assert bounded.oracle_call == 5
    assert (bounded.taxa, bounded.hit_counts, bounded.minimizer_count, bounded.hit_groups) == \
        (free.taxa, free.hit_counts, free.minimizer_count, free.hit_groups)
    # exactly t_max distinct taxa is not escalated
    assert classify_fragment(db, seqs, Params(t_max=2)) == free
    # the output line is the oracle's, from the unbounded call, also for the escalated fragment
    want = "C\tr\t101\t73\t100:2 A:34 101:3"
    assert output_line(db, "r", [73], free) == want
    assert output_line(db, "r", [73], bounded) == want
    # the API offers no way to print a call of one's choosing
    with pytest.raises(TypeError):
        output_line(db, "r", [73], bounded, call=0)


def test_repeat_minimizer_cache_boundaries(db, tiny_db):
    # across an AMBIG span: last_minimizer is not changed by AMBIG (classify.cc:832-834), so the A after the N
    # is a REPEAT of the A before it: one lookup, 5 k-mers carrying taxon 4, one hit group
    r = classify_fragment(db, [A + N + A], Params())
    assert r.taxa == [4, 4] + [AMBIG] * 34 + [4, 4, 4]
    assert r.lines_touched == [(0, 1)] and r.repeats == 4 and r.hit_groups == 1
    assert r.hit_counts == {4: 5} and r.minimizer_count == 39
    # across the mate border: each mate restarts with last_minimizer = UINT64_MAX (classify.cc:830), so mate 2's
    # first k-mer is looked up again; MATE between the mates (classify.cc:853-854, 876-878)
    r = classify_fragment(db, [A, A], Params())
    assert r.taxa == [4, 4, MATE, 4, 4]
    assert r.lines_touched == [(0, 1), (0, 1)] and r.repeats == 2 and r.hit_groups == 2
    assert r.minimizer_count == 4  # total_kmers excludes the border (classify.cc:912-914)
    # only consecutive equal minimizers are shortcut: A, C, A looks A up twice
    r = classify_fragment(db, [A + N + C + N + A], Params())
    assert r.taxa == [4, 4] + [AMBIG] * 34 + [5, 5, 5] + [AMBIG] * 34 + [4, 4, 4]
    assert r.lines_touched == [(0, 1), (HOME_C, 2), (0, 1)] and r.hit_groups == 3
    assert r.hit_counts == {4: 5, 5: 3}
    # a REPEAT of a miss carries taxon 0 and is not tallied; lower case and the reverse strand are the same
    # minimizer (G run = C's, t run = A's)
    nothing = tiny_db({}, 64, name="empty")
    r = classify_fragment(nothing, [A + N + A], Params())
    assert r.taxa == [0, 0] + [AMBIG] * 34 + [0, 0, 0]
    assert r.lines_touched == [(0, 1)] and r.hit_counts == {} and r.hit_groups == 0
    r = classify_fragment(db, [b"G" * 36 + N + b"t" * 36], Params())
    assert r.taxa == [5, 5] + [AMBIG] * 34 + [4, 4, 4]


def test_min_acceptable_hash_skip(tiny_db):
    # minimum_acceptable_hash_value = H_C: A's hash 0 < H_C is SKIPped (classify.cc:837-840), never looked up,
    # and resets last_taxon to 0 (classify.cc:879-882) so its REPEATs carry 0; C's hash equals the value and is
    # looked up (the test is strict <)
    db = tiny_db(_cells(), CAP, key_bits=KB, value_bits=VB, min_hash=H_C)
    r = classify_fragment(db, [A + N + C], Params())
    assert r.taxa == [0, 0] + [AMBIG] * 34 + [5, 5, 5]
    assert r.lines_touched == [(HOME_C, 2)] and r.skipped_minhash == 1 and r.repeats == 3
    assert r.hit_counts == {5: 3} and r.hit_groups == 1 and r.oracle_call == 0
    # a SKIP after a hit: last_taxon becomes 0, the A k-mers after it carry 0
    r = classify_fragment(db, [C + N + A], Params())
    assert r.taxa == [5, 5] + [AMBIG] * 34 + [0, 0, 0]
    assert r.lines_touched == [(HOME_C, 2)] and r.skipped_minhash == 1
    # one above C's hash: both skipped, no lookup at all
    db2 = tiny_db(_cells(), CAP, name="db2", key_bits=KB, value_bits=VB, min_hash=H_C + 1)
    r = classify_fragment(db2, [A + N + C], Params())
    assert r.taxa == [0, 0] + [AMBIG] * 34 + [0, 0, 0] and r.lines_touched == [] and r.skipped_minhash == 2
    assert r.hit_counts == {} and r.hit_groups == 0
    # 0 means "no cap": hash 0 is looked up (idx_opts.minimum_acceptable_hash_value && ..., classify.cc:837)
    db0 = tiny_db(_cells(), CAP, name="db0", key_bits=KB, value_bits=VB, min_hash=0)
    r = classify_fragment(db0, [A + N + C], Params())
    assert r.lines_touched == [(0, 1), (HOME_C, 2)] and r.skipped_minhash == 0


def test_output_line_forms(db, tiny_db):
    p = Params()
    # classified, single-end: C, ID, external ID, length, runs (classify.cc:928-965, 970-1011)
    r = classify_fragment(db, [A + N + C], p)
    assert output_line(db, "read1", [73], r) == "C\tread1\t101\t73\t100:2 A:34 101:3"
    # unclassified: misses print as taxon 0 (node 0's external ID is 0)
    nothing = tiny_db({}, 64, name="empty")
    r = classify_fragment(nothing, [b"A" * 40], p)
    assert output_line(nothing, "u", [40], r) == "U\tu\t0\t40\t0:6"
    # paired with the mate marker: TrimPairInfo drops "/1" (classify.cc:782-789, 932-935), lengths len1|len2
    r = classify_fragment(db, [A, b"C" * 40], p)
    assert r.taxa == [4, 4, MATE] + [5] * 6
    assert output_line(db, "pair/1", [36, 40], r) == "C\tpair\t101\t36|40\t100:2 |:| 101:6"
    assert output_line(db, "pair/2", [36, 40], r).split("\t")[1] == "pair"
    assert output_line(db, "pair/3", [36, 40], r).split("\t")[1] == "pair/3"
    assert output_line(db, "/1", [36, 40], r).split("\t")[1] == "/1"  # size <= 2: kept
    # single-end IDs are printed whole (classify.cc:932-933)
    r = classify_fragment(db, [b""], p)
    assert output_line(db, "x/1", [0], r) == "U\tx/1\t0\t0\t0:0"  # empty taxa -> "0:0"
    # an all-ambiguous read: the final A run keeps its trailing space (classify.cc:1000-1001)
    r = classify_fragment(db, [b"N" * 40], p)
    assert output_line(db, "amb", [40], r) == "U\tamb\t0\t40\tA:6 "
    # a pair ending in an ambiguous run; one hit group only -> U
    r = classify_fragment(db, [A, b"N" * 36], p)
    assert output_line(db, "q", [36, 36], r) == "U\tq\t0\t36|36\t100:2 |:| A:2 "
    # a pair of empty mates: taxa = [MATE] -> "|:|" alone
    r = classify_fragment(db, [b"", b""], p)
    assert r.taxa == [MATE] and r.minimizer_count == 0
    assert output_line(db, "e", [0, 0], r) == "U\te\t0\t0|0\t|:|"
    # an exactly empty mate 2: mate 1's runs, then the border as the final run "|:|" (classify.cc:1008-1009);
    # A*36 gives 2 k-mers of taxon 4, one hit group -> U
    r = classify_fragment(db, [A, b""], p)
    assert r.taxa == [4, 4, MATE] and r.minimizer_count == 2 and r.hit_groups == 1
    assert output_line(db, "m2e", [36, 0], r) == "U\tm2e\t0\t36|0\t100:2 |:|"
    # an exactly empty mate 1: the border first, then mate 2's runs; mate 2 = A*36 + N + C*36 -> 2 groups -> C
    r = classify_fragment(db, [b"", A + N + C], p)
    assert r.taxa == [MATE, 4, 4] + [AMBIG] * 34 + [5, 5, 5] and r.minimizer_count == 39
    assert output_line(db, "m1e", [0, 73], r) == "C\tm1e\t101\t0|73\t|:| 100:2 A:34 101:3"
    # mates shorter than k contribute nothing; 34 and 35 bases: 0 and 1 k-mer
    r = classify_fragment(db, [b"A" * 34, b"A" * 35], p)
    assert output_line(db, "s", [34, 35], r) == "U\ts\t0\t34|35\t|:| 100:1"


# ---- oracle-backed (skipped with "oracle absent" until the owner installs Kraken 2) ----

def _classified_real_read(db, limit=20000):
    """The first zymo_mock mate-1 read the model classifies on the small index (deterministic)."""
    for i, rec in enumerate(read_fastx(str(ZYMO_1))):
        if i >= limit:
            break
        r = classify_fragment(db, [rec.seq], Params())
        if r.oracle_call and len(rec.seq) >= 120:
            return rec
    pytest.fail("no classified read among the first reads of zymo_mock")


def _short_and_ambiguous(seq: bytes) -> list[tuple[str, bytes]]:
    k, l = 35, 31
    out = []
    for n in (0, 1, l - 1, l, k - 2, k - 1, k, k + 1, 2 * k):
        out.append((f"len{n}", seq[:n]))
    for pos in (0, 1, k - 2, k - 1, k, len(seq) // 2, len(seq) - l + 1, len(seq) - 2, len(seq) - 1):
        out.append((f"n_at_{pos}", seq[:pos] + b"N" + seq[pos + 1:]))
    for gap in (1, 2, l - 1, l, k - 1, k):
        a = len(seq) // 3
        s = bytearray(seq)
        s[a] = s[a + gap] = ord("N")
        out.append((f"two_n_gap{gap}", bytes(s)))
    out.append(("no_clean_window", b"N".join(seq[i:i + k - 1] for i in range(0, len(seq), k - 1))))
    out.append(("exact_k_then_n", seq[:k] + b"N" + seq[k + 1:2 * k + 1]))
    out.append(("lower", seq.lower()))
    out.append(("iupac", seq.replace(b"A", b"R", 3).replace(b"C", b"Y", 2)))
    out.append(("all_n", b"N" * len(seq)))
    return out


@pytest.mark.oracle
def test_short_and_ambiguous_reads(tmp_path):
    """Review Focus 1: reads with no complete k-mer, exactly k, and cut by Ns; the oracle prints a line for
    each and the model prints the same line, byte for byte (single-end and paired)."""
    db = K2Db(str(SMALL))
    base = _classified_real_read(db)
    cases = _short_and_ambiguous(base.seq)
    fa = tmp_path / "short.fa"
    fa.write_bytes(b"".join(b">" + name.encode() + b"\n" + s + b"\n" for name, s in cases))
    got = run_oracle(SMALL, [fa], tmp_path / "oracle.txt")
    model = "".join(output_line(db, name, [len(s)], classify_fragment(db, [s], Params())) + "\n"
                    for name, s in cases).encode("latin-1")
    assert model == got
    # paired: each case against the unmodified read as the other mate
    fb = tmp_path / "base.fa"
    fb.write_bytes(b"".join(b">" + name.encode() + b"\n" + base.seq + b"\n" for name, _ in cases))
    got = run_oracle(SMALL, [fa, fb], tmp_path / "oracle_p.txt", paired=True)
    model = "".join(output_line(db, name, [len(s), len(base.seq)],
                                classify_fragment(db, [s, base.seq], Params())) + "\n"
                    for name, s in cases).encode("latin-1")
    assert model == got


def test_stats_row_lines(db):
    # ruling K-1: per lookup (first + probed - 1) // 16 - first // 16 + 1 lines of 16 cells; a wrap past
    # capacity counts the lines of both pieces; BURST 2 = ceil(lines / 2)
    assert kc.lookup_lines(0, 1, 1009) == 1
    assert kc.lookup_lines(15, 2, 1009) == 2  # cells 15, 16: lines 0 and 1
    assert kc.lookup_lines(16, 16, 1009) == 1  # cells 16..31: line 1
    assert kc.lookup_lines(1000, 20, 1009) == 3  # 1000..1008 (lines 62, 63) + 0..10 (line 0)
    assert kc.lookup_lines(1008, 1, 1009) == 1
    assert kc.lookup_lines(1008, 2, 1009) == 2  # 1008 (line 63) + 0 (line 0)
    r = classify_fragment(db, [A + N + C + N + A], Params())
    s = kc.stats_row(db, r)
    # lookups (0, 1): line 0; (799, 2): cells 799 = 16 * 49 + 15 and 800: lines 49 and 50; (0, 1): line 0
    assert HOME_C == 799
    assert s["lookups"] == 3 and s["cells_probed"] == 4 and s["lines_b1"] == 1 + 2 + 1
    assert s["lines_b2"] == 1 + 1 + 1
    assert s["max_probe"] == 2 and s["distinct_taxa"] == 2
    assert s["max_depth"] == 2  # taxon 4 and 5: 4 -> 2 -> 1
    assert s["bases"] == 110 and s["kmers"] == 76 and s["minimizer_tokens"] == 76 - 68
    assert s["repeats"] == 5 and s["skipped_minhash"] == 0 and s["hit_groups"] == 3
    assert s["call"] == r.call and s["escalate"] == 0


def test_compare_oracle_exits_3_when_absent(tmp_path):
    """compare_oracle.py stops with the ORACLE ABSENT message and exit 3 when sw/oracle.sh finds no kraken2.
    Absence is simulated even with an oracle installed: an empty KM_KRAKEN2_DIR, a HOME without opt/kraken2-*,
    and a PATH holding only the tools oracle.sh needs (sw/oracle.sh find_dir's three places)."""
    empty = tmp_path / "empty"
    empty.mkdir()
    tools = tmp_path / "bin"
    tools.mkdir()
    for t in ("bash", "ls", "sort", "dirname", "readlink", "head", "sha256sum", "cut", "date"):
        w = shutil.which(t)
        if w:
            (tools / t).symlink_to(w)
    env = dict(os.environ, KM_KRAKEN2_DIR=str(empty), HOME=str(tmp_path), PATH=str(tools))
    p = subprocess.run([sys.executable, str(CORE / "ref" / "compare_oracle.py"), "--db", str(SMALL), "--reads",
                        str(Path(__file__).parent / "data" / "odd.fa"), "--evd", str(tmp_path / "evd")],
                       capture_output=True, text=True, env=env)
    assert p.returncode == 3 and p.stdout.startswith("ORACLE ABSENT"), (p.returncode, p.stdout, p.stderr)
    assert not (tmp_path / "evd").exists()


def _compare(tmp_path, *extra, env=None):
    return subprocess.run([sys.executable, str(CORE / "ref" / "compare_oracle.py"), "--db", str(SMALL), "--reads",
                           str(Path(__file__).parent / "data" / "odd.fa"), *extra],
                          capture_output=True, text=True, env=env)


def test_compare_oracle_never_overwrites_evidence(tmp_path):
    """Review I1: an existing output of the tag in --evd stops compare_oracle (exit 2, naming the file) before
    anything runs, whether or not the oracle is installed; the file is left as it was."""
    evd = tmp_path / "evd"
    evd.mkdir()
    for name in ("t1.txt", "t2.sha256", "t3.oracle_t8.stderr.txt"):
        f = evd / name
        f.write_text("earlier verdict\n")
        tag = name.split(".")[0]
        p = _compare(tmp_path, "--evd", str(evd), "--tag", tag)
        assert p.returncode == 2 and p.stdout.startswith("REFUSED") and str(f) in p.stdout, (p.stdout, p.stderr)
        assert f.read_text() == "earlier verdict\n"
    # another tag in the same directory is not refused on that ground (it goes on to the oracle check)
    # (--work and --evd point into tmp_path, so that once an oracle is installed this branch cannot write under data/model_out)
    p = _compare(tmp_path, "--evd", str(evd), "--work", str(tmp_path / "work"), "--tag", "t4", "--threads", "1")
    assert p.returncode != 2


def test_compare_oracle_refuses_work_inside_evd(tmp_path):
    """Review P2: --work equal to, inside or around --evd would let a working file replace evidence: exit 2 before anything runs."""
    evd = tmp_path / "evd"
    evd.mkdir()
    keep = evd / "earlier.txt"
    keep.write_text("evidence\n")
    for work in (evd, evd / "work", tmp_path, tmp_path / "evd" / ".." / "evd"):
        p = _compare(tmp_path, "--evd", str(evd), "--work", str(work), "--tag", "w1")
        assert p.returncode == 2 and p.stdout.startswith("REFUSED") and "--work" in p.stdout, (work, p.stdout, p.stderr)
    assert keep.read_text() == "evidence\n" and sorted(x.name for x in evd.iterdir()) == ["earlier.txt"]
    # a sibling directory is fine (it goes on to the oracle check, whose exit is not 2)
    p = _compare(tmp_path, "--evd", str(evd), "--work", str(tmp_path / "work"), "--tag", "w2", "--threads", "1")
    assert p.returncode != 2


def test_compare_oracle_passes_check_exit_4(tmp_path):
    """Review M2: sw/oracle.sh check's exit 4 (kraken2 found, no classify binary) is passed through with its
    message, not turned into 3. The 'kraken2' here is a two-line shell script, not Kraken 2."""
    # the same places sw/oracle.sh find_classify searches outside the (fake) kraken2 directory: the system locations and PATH
    # (the relative ../libexec and ../lib/kraken2 of the fake directory under tmp_path do not exist)
    for c in ("/usr/lib/kraken2/classify", "/usr/libexec/kraken2/classify"):
        if os.access(c, os.X_OK):
            pytest.skip(f"{c} exists: the exit-4 path is not reachable")
    if shutil.which("classify"):
        pytest.skip("a classify binary is on PATH: the exit-4 path is not reachable")
    fake = tmp_path / "fake"
    fake.mkdir()
    (fake / "kraken2").write_text("#!/bin/sh\necho 'not kraken'\n")
    (fake / "kraken2").chmod(0o755)
    env = dict(os.environ, KM_KRAKEN2_DIR=str(fake))
    p = _compare(tmp_path, "--evd", str(tmp_path / "evd"), env=env)
    assert p.returncode == 4, (p.stdout, p.stderr)
    assert "no classify binary" in p.stdout
    assert not (tmp_path / "evd").exists()


@pytest.mark.oracle
def test_oracle_sh_found_path():
    """sw/oracle.sh with an installed oracle: check prints one ORACLE line naming the classify binary with its
    sha256 and exits 0; --files lists kraken2, kraken2-build and classify with their sha256; run execs kraken2.
    The oracle is identified by its classify sha256 and source commit, not by the version string (ruling K-21:
    tag 2.17.2 reports 2.17.1)."""
    import hashlib
    sh = str(CORE / "sw" / "oracle.sh")
    p = subprocess.run(["bash", sh, "check", "--files"], capture_output=True, text=True)
    assert p.returncode == 0, p.stderr
    lines = p.stdout.strip().split("\n")
    head = lines[0].split()
    assert head[:3] == ["ORACLE", "kraken2", "Kraken"] and head[-1].startswith("sha256=")
    classify = head[-2]
    with open(classify, "rb") as f:
        assert head[-1] == "sha256=" + hashlib.sha256(f.read()).hexdigest()
    listed = {Path(ln.split()[1]).name: ln.split()[0] for ln in lines[1:]}
    assert set(listed) >= {"kraken2", "kraken2-build", "classify"} and listed["classify"] == head[-1][7:]
    r = subprocess.run(["bash", sh, "run", "--", "--version"], capture_output=True, text=True)
    assert r.returncode == 0 and r.stdout.startswith("Kraken version"), (r.stdout, r.stderr)
