# SPDX-License-Identifier: Apache-2.0
"""The reader (klib kseq as Kraken 2 drives it, arch.md 6) and the 4-bit read framing (arch.md 10.1).

Citations are file:line at Kraken 2 tag 2.17.2 (commit 8c190b1b). Expected records are worked by hand from
kseq.h:182-223 and ks_getuntil2 (kseq.h:99-149).
"""
from pathlib import Path

import pytest

from conftest import run_oracle
from kmer import batch
from kmer.classify import Params, classify_fragment, output_line
from kmer.k2db import K2Db
from kmer.reads import Record, pack4, read_fastx, read_fragments

CORE = Path(__file__).resolve().parents[2]
SMALL = CORE / "data" / "index_small" / "db"
DATA = Path(__file__).resolve().parent / "data"


def _read(tmp_path, data: bytes, name="in.fx"):
    p = tmp_path / name
    p.write_bytes(data)
    return [(r.id, r.seq) for r in read_fastx(str(p))]


CASES = {
    # multi-line FASTA, a blank line skipped (kseq.h:200), comment after the first space not in the ID
    "multiline": (b">r1 comment here\nACGT\n\nAC\nGT\n>r2\nTT\n", [("r1", b"ACGTACGT"), ("r2", b"TT")]),
    # CRLF: the ID stops at the CR (isspace, kseq.h:121-123); each line's CR is dropped (kseq.h:146)
    "crlf": (b">r1\r\nACGT\r\nACGT\r\n", [("r1", b"ACGTACGT")]),
    # the first sequence line only CR: the string is "\r", length 1, so the CR is kept (kseq.h:146)
    "cr_first": (b">r\n\r\nACGT\n", [("r", b"\rACGT")]),
    # ... also after empty lines (they are skipped before anything is appended, kseq.h:200)
    "cr_first_after_blank": (b">r\n\n\r\nAC\n", [("r", b"\rAC")]),
    # a later line "\r\r\n": "AC" + "\r" (first byte) + "\r" (rest), one CR dropped -> "AC\r"
    "double_cr": (b">r\nAC\n\r\r\n", [("r", b"AC\r")]),
    # a CR inside a line is a sequence byte
    "inner_cr": (b">r\nA\rC\n", [("r", b"A\rC")]),
    # ">" then a tab, or a space: empty ID; tabs end the ID; trailing spaces are not in it
    "header_ws": (b">\tname\nAC\n> sp\nGG\n>a\tb c\nTT\n>trail   \nCC\n",
                  [("", b"AC"), ("", b"GG"), ("a", b"TT"), ("trail", b"CC")]),
    # text before the first '>' or '@' is skipped (kseq.h:187-191)
    "leading_text": (b"junk line\n\n>r\nAC\n", [("r", b"AC")]),
    # a sequence line starting with '@' starts the next record (kseq.h:199, 204)
    "at_line": (b">r\nAC\n@s\nGG\n", [("r", b"AC"), ("s", b"GG")]),
    # FASTQ: '+name' rest skipped (kseq.h:216); a quality line starting with '@' is quality (kseq.h:218)
    "fastq": (b"@q1 c\nACGT\n+q1\nIIII\n@q2\nAC\n+\n@I\n@q3\nG\n+\nI\n",
              [("q1", b"ACGT"), ("q2", b"AC"), ("q3", b"G")]),
    "fastq_multiline": (b"@q\nAC\nGT\n+\nII\nII\n", [("q", b"ACGT")]),
    "fastq_crlf": (b"@q\r\nACGT\r\n+\r\nIIII\r\n", [("q", b"ACGT")]),
    # empty records: FASTA (no sequence line) and FASTQ (empty sequence and quality)
    "empty_fasta": (b">e\n>f\nAC\n", [("e", b""), ("f", b"AC")]),
    "empty_fastq": (b"@e\n\n+\n\n@f\nAC\n+\nII\n", [("e", b""), ("f", b"AC")]),
    # no newline at the end of the file
    "no_final_nl": (b">r\nAC\nG", [("r", b"ACG")]),
    "no_final_nl_cr": (b">r\nAC\r", [("r", b"AC")]),
    # duplicate names are separate records
    "duplicates": (b">d\nA\n>d\nC\n", [("d", b"A"), ("d", b"C")]),
    # a quality longer than its sequence: kseq_read -2 (kseq.h:221) ends the block, the record is dropped,
    # the next LoadBlock resumes at the next record (seqreader.h:121-139, classify.cc:527-557)
    "bad_qual_mid": (b"@a\nAC\n+\nII\n@b\nAC\n+\nIII\n@c\nGG\n+\nII\n", [("a", b"AC"), ("c", b"GG")]),
    # ... and when it is the first record of a block, LoadBlock returns false: the input ends (one thread)
    "bad_qual_first": (b"@b\nAC\n+\nIII\n@c\nGG\n+\nII\n", []),
    # '+' line at the end of the file: no quality string, -2 (kseq.h:216-217)
    "plus_at_eof": (b"@a\nAC\n+\nII\n@b\nAC\n+", [("a", b"AC")]),
    # an empty file and a file with no record
    "empty_file": (b"", []),
    "no_record": (b"ACGT\n", []),
}


@pytest.mark.parametrize("name", sorted(CASES))
def test_reader_corner_cases(tmp_path, name):
    data, want = CASES[name]
    assert _read(tmp_path, data) == want


def test_reader_short_quality_reads_on(tmp_path):
    # a quality shorter than its sequence takes the next line(s) as quality until it is long enough
    # (kseq.h:218): here the next record's header line, so the lengths differ (-2) and record b is lost
    data = b"@a\nACGT\n+\nII\n@b\nGG\n+\nII\n@c\nTT\n+\nII\n"
    # a: quality "II" + "@b" = 4 bytes = sequence length: accepted with quality "II@b"; then "GG", "+", "II"
    # are skipped up to the next '@' (kseq.h:188); c is read
    assert _read(tmp_path, data) == [("a", b"ACGT"), ("c", b"TT")]


def test_read_fragments_paired_lockstep(tmp_path):
    f1 = tmp_path / "m1.fa"
    f2 = tmp_path / "m2.fa"
    f1.write_bytes(b">p1/1\nAC\n>p2/1\nGG\n>p3/1\nTT\n")
    f2.write_bytes(b">p1/2\nCA\n>p2/2\nCC\n")
    frags = list(read_fragments([str(f1), str(f2)], paired=True))
    # mate 2's batch is shorter: the pairing stops there (classify.cc:575-580)
    assert frags == [[Record("p1/1", b"AC"), Record("p1/2", b"CA")], [Record("p2/1", b"GG"), Record("p2/2", b"CC")]]
    single = list(read_fragments([str(f1), str(f2)]))
    assert [f[0].id for f in single] == ["p1/1", "p2/1", "p3/1", "p1/2", "p2/2"]
    with pytest.raises(ValueError):
        list(read_fragments([str(f1)], paired=True))


def test_pack4_framing():
    # arch.md 10.1: 32-bit LE header n in [23:0]; symbol j in byte 4 + j // 2, low nibble for even j; padded to
    # a multiple of 8 bytes. A C G T = 0 1 2 3, other = 4, boundary = 5.
    assert pack4(b"ACGTN") == bytes([5, 0, 0, 0, 0x10, 0x32, 0x04, 0])
    assert pack4(b"acgt") == bytes([4, 0, 0, 0, 0x10, 0x32, 0, 0])
    assert pack4(b"AC", b"g") == bytes([4, 0, 0, 0, 0x10, 0x25, 0, 0])
    assert pack4(b"", b"") == bytes([1, 0, 0, 0, 0x05, 0, 0, 0])
    assert pack4(b"") == bytes(8)
    assert pack4(b"RYKM\r-") == bytes([6, 0, 0, 0, 0x44, 0x44, 0x44, 0])
    # 2 x 150 bp: 4 + ceil(301 / 2) = 155 -> 160 bytes
    assert len(pack4(b"A" * 150, b"C" * 150)) == 160


def test_odd_inputs_are_small():
    for name in ("odd.fa", "odd.fq"):
        assert (DATA / name).stat().st_size <= 4096


def _model_lines(db, paths, paired):
    out = []
    for frag in read_fragments([str(p) for p in paths], paired=paired):
        r = classify_fragment(db, [m.seq for m in frag], Params())
        out.append(output_line(db, frag[0].id, [len(m.seq) for m in frag], r) + "\n")
    return "".join(out).encode("latin-1")


@pytest.mark.oracle
def test_reader_matches_oracle_on_odd_input(tmp_path):
    """Review Focus 6: the oracle's lines for the odd FASTA and FASTQ records, single-end and paired, equal
    the reference path's and the batch path's byte for byte (--threads 1)."""
    db = K2Db(str(SMALL))
    runs = [([DATA / "odd.fa"], False), ([DATA / "odd.fq"], False), ([DATA / "odd.fa", DATA / "odd.fa"], True)]
    for i, (paths, paired) in enumerate(runs):
        got = run_oracle(SMALL, paths, tmp_path / f"oracle{i}.txt", paired=paired)
        assert _model_lines(db, paths, paired) == got, (paths, paired)
        out = tmp_path / f"batch{i}.txt"
        batch.classify_file(db, [str(p) for p in paths], Params(), str(out), paired=paired)
        assert out.read_bytes() == got, (paths, paired)


def test_odd_inputs_batch_equals_reference(tmp_path):
    """Without the oracle: on the odd files the batch path prints what the reference path prints."""
    db = K2Db(str(SMALL))
    runs = [([DATA / "odd.fa"], False), ([DATA / "odd.fq"], False), ([DATA / "odd.fa", DATA / "odd.fa"], True)]
    for i, (paths, paired) in enumerate(runs):
        out = tmp_path / f"batch{i}.txt"
        batch.classify_file(db, [str(p) for p in paths], Params(), str(out), paired=paired, chunk=7)
        assert out.read_bytes() == _model_lines(db, paths, paired), (paths, paired)
    # the reader drops q_badqual and goes on with the next block (seqreader.h:121-139)
    assert [r.id for r in read_fastx(str(DATA / "odd.fq"))][-3:] == ["q_crlf", "q_after_bad", "q_last"]


# ---- review round 1, I2: five more reader inputs (each <= 4 KiB), one-thread semantics ----
# Expected lines on the A / C table (conftest.ac_db: A-run minimizer -> taxon 4 = ext 100, C-run -> 5 = ext 101),
# worked by hand: A*40 or C*40 = 6 k-mers of one taxon, 1 hit group -> U (wrapper's -g 2, classify.cc:919-920);
# A*36 + N + C*36 = "100:2 A:34 101:3", 2 groups -> C 101; a pair of A*40 and C*40 = 6 + 6 on two leaves under 2,
# a tie -> LCA 2 = ext 10 (classify.cc:748-754); A*40 + A*40 -> 100; C*36 + C*36 -> 101 with runs of 2.
AC = "100:6 |:| 101:6"
CA = "101:6 |:| 100:6"
AA = "100:6 |:| 100:6"
MORE_RUNS = {
    # (a) no newline at the end of the file: the last line is still read whole (kseq.h:111, 142-148)
    "noeol_fa": (["noeol.fa"], False, ["U\te1\t0\t40\t100:6", "C\te2\t101\t73\t100:2 A:34 101:3"]),
    "noeol_fq": (["noeol.fq"], False, ["U\tf1\t0\t40\t100:6", "C\tf2\t101\t73\t100:2 A:34 101:3"]),
    # (b) unequal record counts: pairs stop at the shorter batch (classify.cc:567-580), surplus records dropped
    "unequal_3_2": (["pairs_3.fa", "pairs_2.fa"], True, [f"C\tu1\t10\t40|40\t{AC}", f"C\tu2\t10\t40|40\t{CA}"]),
    "unequal_2_3": (["pairs_2.fa", "pairs_3.fa"], True, [f"C\tu1\t10\t40|40\t{CA}", f"C\tu2\t10\t40|40\t{AC}"]),
    # (c) FASTA mate 1 with FASTQ mate 2: each file is read by its own kseq (classify.cc:507-508)
    "mixed": (["mix_1.fa", "mix_2.fq"], True, [f"C\tm1\t100\t40|40\t{AA}", "C\tm2\t101\t36|36\t101:2 |:| 101:2"]),
    # (d) a bad quality length in the first record of a block: LoadBlock / LoadBatch come back empty and the
    # input ends there (seqreader.h:124-138, 170-182; classify.cc:556-557): no line at all
    "badfirst_single": (["badfirst.fq"], False, []),
    "badfirst_mate1": (["badfirst.fq", "goodpair.fq"], True, []),
    "badfirst_mate2": (["goodpair.fq", "badfirst.fq"], True, []),
    # (e) TrimPairInfo (classify.cc:782-789, 932-935) on mate 1's ID when paired: "/1" and "/2" dropped when the
    # ID is longer than 2; "/1" itself kept; "/3" kept; mate 2's ID is never printed (t3 vs other)
    "trim_paired": (["trim_1.fa", "trim_2.fa"], True,
                    [f"C\t{i}\t100\t40|40\t{AA}" for i in ("t1", "/1", "t2", "t3", "t4/3", "ab", "a")]),
    # ... and single-end IDs are printed whole (classify.cc:932-933)
    "trim_single": (["trim_1.fa"], False,
                    [f"U\t{i}\t0\t40\t100:6" for i in ("t1/1", "/1", "t2/2", "t3", "t4/3", "ab/1", "a/1")]),
}


def test_more_inputs_are_small():
    for files, _, _ in MORE_RUNS.values():
        for name in files:
            assert (DATA / name).stat().st_size <= 4096


@pytest.mark.parametrize("name", sorted(MORE_RUNS))
def test_more_odd_inputs_model_lines(tmp_path, ac_db, name):
    files, paired, want = MORE_RUNS[name]
    paths = [DATA / f for f in files]
    expected = "".join(line + "\n" for line in want).encode()
    assert _model_lines(ac_db, paths, paired) == expected
    out = tmp_path / "batch.txt"
    batch.classify_file(ac_db, [str(p) for p in paths], Params(), str(out), paired=paired, chunk=2)
    assert out.read_bytes() == expected


@pytest.mark.oracle
@pytest.mark.parametrize("name", sorted(MORE_RUNS))
def test_reader_matches_oracle_on_more_odd_inputs(tmp_path, name):
    """I2 inputs against the oracle on the small index (--threads 1): model == oracle, both paths."""
    files, paired, _ = MORE_RUNS[name]
    paths = [DATA / f for f in files]
    db = K2Db(str(SMALL))
    got = run_oracle(SMALL, paths, tmp_path / "oracle.txt", paired=paired)
    assert _model_lines(db, paths, paired) == got
    out = tmp_path / "batch.txt"
    batch.classify_file(db, [str(p) for p in paths], Params(), str(out), paired=paired)
    assert out.read_bytes() == got
