# SPDX-License-Identifier: Apache-2.0
"""FASTA / FASTQ input exactly as Kraken 2's classify reads it, and the 4-bit read framing (arch.md 6, 10.1).

Transcribed from a reading of Kraken 2 (MIT) at tag 2.17.2, commit 8c190b1b668825935dbf6dee5f969227dc8269bb:
src/kseq.h (klib kseq_read, ks_getuntil2, ks_getc, as vendored), src/seqreader.h (BatchSequenceReader
LoadBlock / LoadBatch / copy_from_kseq) and src/classify.cc ProcessFiles (how the two are driven, one thread).

The reader works on the whole file (bytes or mmap) instead of kstream's 64 KiB buffer (seqreader.h:19). Every
kstream operation used here gives the same result whatever the buffer size: ks_getuntil2 loops over refills
until it finds its delimiter (kseq.h:104-141), and ks_getc only refills (kseq.h:72-84).
"""
from __future__ import annotations

import mmap
import os
import re
import stat
import struct
from typing import Iterator, NamedTuple

from kmer.scanner import BASE_CODE

_NL, _CR, _GT, _AT, _PLUS = 0x0A, 0x0D, 0x3E, 0x40, 0x2B
# KS_SEP_SPACE: isspace() in the C locale (classify never calls setlocale): \t \n \v \f \r and space (kseq.h:40,
# 121-123). kseq_read's header search: the first '>' or '@' (kseq.h:188).
_SPACE_RE = re.compile(rb"[\t\n\x0b\x0c\r ]")
_HEADER_RE = re.compile(rb"[>@]")

# classify.cc:538: single-end input is read in blocks of at least 3 MiB of sequence; classify.cc:33, 542-544:
# paired input from two files in batches of NUM_FRAGMENTS_PER_THREAD = 10000 records from each.
BLOCK_SIZE = 3 * 1024 * 1024
FRAGMENTS_PER_BATCH = 10000


class Record(NamedTuple):
    """One sequence as copy_from_kseq stores it (seqreader.h:188-204): id = the header up to the first
    whitespace (latin-1, so every byte round-trips), seq = the sequence bytes as the scanner sees them."""

    id: str
    seq: bytes


class Kseq:
    """klib kseq_t over one input (kseq.h:182-223, 225-230). read() returns kseq_read's value: the sequence
    length (>= 0), -1 at the end of the input, -2 for a truncated or mismatched quality string; the record
    is then in name / comment / seq / qual."""

    def __init__(self, data):
        self.data = data
        self.n = len(data)
        self.pos = 0
        self.last_char = 0
        self.name = bytearray()
        self.comment = bytearray()
        self.seq = bytearray()
        self.qual = bytearray()

    def _getc(self) -> int:  # ks_getc (kseq.h:72-84): -1 at EOF
        if self.pos >= self.n:
            return -1
        c = self.data[self.pos]
        self.pos += 1
        return c

    def _getuntil(self, line: bool, buf: bytearray, append: bool) -> tuple[int, int]:
        """ks_getuntil2 (kseq.h:99-149) with delimiter KS_SEP_LINE (line=True) or KS_SEP_SPACE.
        Returns (return value, dret)."""
        if not append:  # kseq.h:103
            buf.clear()
        pos = self.pos
        if pos >= self.n:  # kseq.h:107-113 then 142: nothing read and EOF
            return -1, 0
        if line:  # kseq.h:115-117
            i = self.data.find(b"\n", pos)
            if i < 0:
                i = self.n
        else:  # kseq.h:121-123
            m = _SPACE_RE.search(self.data, pos)
            i = m.start() if m else self.n
        buf += self.data[pos:i]  # kseq.h:134-135
        if i < self.n:  # kseq.h:136-140
            dret = self.data[i]
            self.pos = i + 1
        else:
            dret = 0
            self.pos = self.n
        # kseq.h:146: one trailing '\r' is dropped when the whole string (in append mode: everything accumulated
        # so far) is longer than 1 byte. (The str->s == 0 branch, kseq.h:143-145, is reachable only for the
        # first header comment ever read, which classify never prints.)
        if line and len(buf) > 1 and buf[-1] == _CR:
            del buf[-1]
        return len(buf), dret

    def read(self) -> int:
        """kseq_read (kseq.h:182-223)."""
        if self.last_char == 0:  # kseq.h:187-191: jump to the next header line
            m = _HEADER_RE.search(self.data, self.pos)
            if m is None:
                self.pos = self.n
                return -1
            self.pos = m.start() + 1
            self.last_char = self.data[m.start()]
        self.comment.clear()  # kseq.h:192
        self.seq.clear()
        self.qual.clear()
        r, c = self._getuntil(False, self.name, False)  # kseq.h:193
        if r < 0:
            return r
        if c != _NL:  # kseq.h:194
            self._getuntil(True, self.comment, False)
        seq = self.seq
        while True:  # kseq.h:199-203
            c = self._getc()
            if c < 0 or c == _GT or c == _PLUS or c == _AT:
                break
            if c == _NL:  # kseq.h:200: skip empty lines
                continue
            seq.append(c)  # kseq.h:201
            self._getuntil(True, seq, True)  # kseq.h:202: the rest of the line, appended
        if c == _GT or c == _AT:  # kseq.h:204
            self.last_char = c
        if c != _PLUS:  # kseq.h:211: FASTA
            return len(seq)
        # kseq.h:216: skip the rest of the '+' line
        i = self.data.find(b"\n", self.pos)
        if i < 0:
            self.pos = self.n
            return -2  # kseq.h:217: no quality string
        self.pos = i + 1
        # kseq.h:218: append quality lines while the read succeeds and the quality is shorter than the sequence
        # (the source assigns the && of both tests to c, so the stream-error test of kseq.h:219 never fires)
        qual = self.qual
        while True:
            r, _ = self._getuntil(True, qual, True)
            if not (r >= 0 and len(qual) < len(seq)):
                break
        self.last_char = 0  # kseq.h:220
        if len(seq) != len(qual):  # kseq.h:221
            return -2
        return len(seq)

    def record(self) -> Record:  # copy_from_kseq (seqreader.h:190-192)
        return Record(self.name.decode("latin-1"), bytes(self.seq))


def _open(path: str):
    """A regular file is mapped; anything else (a pipe, /dev/fd/N) is read whole."""
    with open(path, "rb") as f:
        st = os.fstat(f.fileno())
        if not stat.S_ISREG(st.st_mode):
            return f.read()
        if st.st_size == 0:
            return b""
        return mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ)


class BatchReader:
    """BatchSequenceReader (seqreader.h:85-214), one thread."""

    def __init__(self, path: str):
        self.kseq = Kseq(_open(path))

    def load_block(self, block_size: int = BLOCK_SIZE) -> list[Record]:
        """LoadBlock (seqreader.h:121-139): records until their sequences total >= block_size, or the first
        kseq_read < 0 (that record is dropped)."""
        out: list[Record] = []
        total = 0
        ks = self.kseq
        while total < block_size:
            if ks.read() >= 0:
                out.append(ks.record())
                total += len(ks.seq)
            else:
                break
        return out

    def load_batch(self, record_count: int = FRAGMENTS_PER_BATCH) -> list[Record]:
        """LoadBatch (seqreader.h:166-183): up to record_count records, stopping at the first kseq_read < 0."""
        out: list[Record] = []
        ks = self.kseq
        for _ in range(record_count):
            if ks.read() >= 0:
                out.append(ks.record())
            else:
                break
        return out


def read_fastx(path: str) -> Iterator[Record]:
    """The records classify takes from one single-end input file, in order (classify.cc:536-538, 556-557,
    567): blocks of LoadBlock until one comes back empty. A record with a bad quality string (kseq_read -2)
    ends its block and is dropped; if it is the first record of a block, the input ends there. This is the
    behaviour with --threads 1; with several threads another thread may read on past it (not modelled)."""
    r = BatchReader(path)
    while True:
        block = r.load_block()
        if not block:
            return
        yield from block


def read_fragments(paths: list[str], paired: bool = False) -> Iterator[list[Record]]:
    """Fragments as classify forms them (classify.cc:326-343, 536-580): single-end, each file in turn, one
    record per fragment; paired (--paired, two files per pair of arguments), [mate 1, mate 2] taken in
    lockstep from batches of 10,000 records of each file. A batch of mate 2 shorter than mate 1's ends that
    batch (classify.cc:575-580): the surplus mate-1 records are dropped, as are surplus mate-2 records."""
    if not paired:
        for p in paths:
            for rec in read_fastx(p):
                yield [rec]
        return
    if len(paths) % 2:
        raise ValueError("--paired needs an even number of files (scripts/kraken2:99-101)")
    for i in range(0, len(paths), 2):
        r1, r2 = BatchReader(paths[i]), BatchReader(paths[i + 1])
        while True:
            b1 = r1.load_batch()
            if not b1:  # classify.cc:542, 556
                break
            b2 = r2.load_batch()
            if not b2:  # classify.cc:543-544, 556
                break
            for s1, s2 in zip(b1, b2):
                yield [s1, s2]


# Decision 6 / arch.md 10.1: 0-3 = A C G T, 4 = any other byte, 5 = mate boundary.
SYM_OTHER = 4
SYM_MATE = 5
LEN_MAX = (1 << 24) - 1


def pack4(seq: bytes, mate2: bytes | None = None) -> bytes:
    """One fragment in the read framing of arch.md 10.1: a little-endian 32-bit header holding the symbol
    count n in bits [23:0] (bits [31:24] zero), then n 4-bit symbols, symbol j in byte 4 + j // 2 (low nibble
    for even j), zero-padded to a multiple of 8 bytes. Single-end: seq's symbols. Paired (mate2 given): mate 1,
    one boundary symbol 5, mate 2. Bytes map through scanner.BASE_CODE (the oracle's table, mmscanner.cc:39-46).
    """
    syms = seq.translate(BASE_CODE)
    if mate2 is not None:
        syms += bytes([SYM_MATE]) + mate2.translate(BASE_CODE)
    n = len(syms)
    if n > LEN_MAX:
        raise ValueError(f"fragment of {n} symbols exceeds the 24-bit length field (arch.md 10.1)")
    if n % 2:
        syms += b"\x00"
    body = bytes(lo | (hi << 4) for lo, hi in zip(syms[0::2], syms[1::2]))
    out = struct.pack("<I", n) + body
    return out + b"\x00" * (-len(out) % 8)
