# SPDX-License-Identifier: Apache-2.0
"""The checker: what the card returned against the expected values (MEASUREMENT.md "Correctness of every run").

    check_calls(calls, exp)      CALL records, all 128 bits            -> Mismatches       check `call`
    check_trace(trace, exp)      TRACE and END records                 -> Mismatches       check `call`
    check_framing(...)           record count, order, END records, FRAGS_IN / CALLS_OUT    check `framing`
    check_flags(calls, counters) PROBE_OVERRUN / MALFORMED / OVERSIZE, PROBE_OVR[c]  -> {check: reason}
    check_counts(counters, exp)  BASES, LOOKUPS[c], LINES[c]           -> [str]            check `counts`
    check_status(status, buf)    the error bits of STATUS, KB_STATUS   -> [str]            checks `status`, `buffer`
    check_ring(buf)              KB_IN_WR = KB_IN_HEAD at a batch's end -> [str]           check `buffer`
    stamp_rule(transfers)        the transfer-stamp rule                                   check `freeze`
    describe(mismatch, locator)  a mismatch in words; with TRACE, the channel and line it leads to: text, never a verdict

`exp` is expect_cut.Expected: a whole cut (expect_cut.load_expected) or a batch of committed cases (expected_of_cases).
A pass is judged whole: records with read_index counted over the pass, counters added up by aggregate().
A record stream of the wrong length is check_framing's finding; check_calls and check_trace then compare the records that
are there, so that a lost record is not also reported as thousands of wrong ones.
"""
from __future__ import annotations

import statistics
import sys
from dataclasses import dataclass
from pathlib import Path

import numpy as np

_SW = Path(__file__).resolve().parent
for _p in (str(_SW), str(_SW.parent / "ref")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import km_card as K  # noqa: E402
from expect_cut import Expected, mask_channels  # noqa: E402
from kmer import layout, reads, vecfmt  # noqa: E402
from kmer.cht import lookup, murmur_hash3  # noqa: E402
from kmer.k2db import K2Db  # noqa: E402
from kmer.scanner import minimizers  # noqa: E402

CALL, REC = 16, 8                       # bytes of a CALL, of a TRACE or END record
FLAGS = {"overrun": 1 << 2, "malformed": 1 << 4, "oversize": 1 << 5}     # docs/arch.md 10.2
SUSPECTS = (1, 2)                       # the PCIe card's channels with a history of read-side flips (ruling K-26)
STAMP_BYTES = 512 << 10                 # U of the transfer-stamp rule
KEEP = 100_000                          # mismatches kept as objects; every one is counted
STEP = 1 << 20                          # fragments compared at a time by check_trace


@dataclass(frozen=True)
class Mismatch:
    frag: int                           # over the whole cut
    got: bytes
    want: bytes
    channels: list[int]                 # every channel the fragment's lookups read, per the model

    @property
    def suspects(self) -> list[int]:
        return [c for c in self.channels if c in SUSPECTS]


class Mismatches(list):
    """The first KEEP mismatches of a pass, in its order. total: all of them; channels: those that any of them lists. A pass of over
    100 million fragments can be wrong in every one."""

    def __init__(self, kept=(), total: int = 0, channels=()):
        super().__init__(kept)
        self.total, self.channels = total, sorted(channels)

    def __add__(self, other):
        return Mismatches([*self, *other], self.total + other.total, {*self.channels, *other.channels})

    @classmethod
    def of(cls, frags: np.ndarray, exp: Expected, make):
        """frags: every wrong fragment; make(k): the Mismatch of frags[k]."""
        masks = np.unique(exp.chan_mask[frags]).tolist()
        return cls([make(k) for k in range(min(len(frags), KEEP))], len(frags), {c for m in masks for c in mask_channels(m)})


def describe(m: Mismatch, where: "Locator | None" = None) -> str:
    """One mismatch in words. With the pass's Locator: the channel and line that the fragment's wrong TRACE leads to. Otherwise
    "not located", with every channel the fragment's lookups read. Text only: no check looks at it."""
    p = where.of(m.frag) if where is not None else Place(why="no TRACE or no reference data given")
    listed = f"channels {', '.join(map(str, m.channels))}"
    if p.channel is not None:
        what = f"located at {p}; its lookups read {listed}"
    elif not m.channels:
        what = "its lookups read no channel; first an RTL or host bug"
    else:
        what = f"not located ({p.why}); its lookups read {listed}"
        if m.suspects:
            what += f" (known history of read errors, not a finding: channel{'s' * (len(m.suspects) > 1)} " \
                    f"{' and '.join(map(str, m.suspects))} of the PCIe card, CARD0)"
    return f"fragment {m.frag}: {what}; got {m.got[:64].hex()} want {m.want[:64].hex()}"


# ------------------------------------------------------------------------------------------------ where a wrong TRACE went wrong

class NotLocated(Exception):
    """Why a mismatch has no place. Never leaves locate()."""


@dataclass(frozen=True)
class Place:
    """The lookup that gave the first wrong k-mer its taxon, and where it reads. channel None: not located, `why` says why."""
    channel: int | None = None
    first_line: int = 0                 # local lines of the channel
    last_line: int = 0
    lookup: int = 0                     # in the model's order within the fragment
    kmer: int = 0                       # in the fragment's list, the mate border counted
    why: str = ""

    def __str__(self) -> str:
        if self.channel is None:
            return f"no place ({self.why})"
        more = f"-{self.last_line}" if self.last_line > self.first_line else ""
        return f"channel {self.channel} line {self.first_line}{more} (lookup {self.lookup}, first wrong k-mer {self.kmer})"


class Reference:
    """What locating needs besides the records: the index and the fragments' sequences. Nothing is opened before the first use,
    so a missing file only means "not located"."""
    READS_MAX = 100_000                 # of_reads: the Python reader has to pass every fragment before the wanted one

    def __init__(self, open_db, seqs_of):
        self._open, self.seqs_of, self._db = open_db, seqs_of, None

    @property
    def db(self):
        if self._db is None:
            self._db = self._open()
        return self._db

    @classmethod
    def of_cases(cls, db_dir, cases: list[dict]) -> "Reference":
        """Committed cases (cases.json) sent as one pass, and the set's sparse database."""
        return cls(lambda: vecfmt.SparseDb(Path(db_dir)), lambda f: vecfmt.parse_fragment(cases[f]["fragment_hex"]))

    @classmethod
    def of_reads(cls, db_dir, paths, limit: int = READS_MAX) -> "Reference":
        """A cut's FASTQ files (one, or the two mates') and the full index. Only the first `limit` fragments can be located."""
        got, it = [], []

        def seqs_of(f):
            if f >= limit:
                raise NotLocated(f"only the first {limit} fragments are read back")
            if not it:
                it.append(reads.read_fragments([str(p) for p in paths], paired=len(paths) == 2))
            while len(got) <= f:
                got.append([r.seq for r in next(it[0])])
            return got[f]
        return cls(lambda: K2Db(str(db_dir)), seqs_of)


def lookup_of_kmer(db, seqs: list[bytes]) -> tuple[list[int | None], list[tuple[int, int, int]]]:
    """-> (for every entry of the fragment's per-k-mer list, the mate border included, the number of the lookup it takes its taxon
    from, None where there is none; (home cell, cells probed, taxon) of every lookup, in the model's order). The token walk of
    ref/kmer/classify.py classify_fragment. db: a K2Db or a vecfmt.SparseDb."""
    look = vecfmt.sparse_lookup if isinstance(db, vecfmt.SparseDb) else lookup
    owner, looks, cur = [], [], None
    for mate, seq in enumerate(seqs):
        if mate:
            owner.append(None)
        last = (1 << 64) - 1
        for minimizer, _pos in minimizers(seq, db.opts):
            if minimizer is None:
                owner.append(None)
                continue
            if minimizer != last:
                last, h = minimizer, murmur_hash3(minimizer)
                if db.minimum_acceptable_hash and h < db.minimum_acceptable_hash:
                    cur = None
                else:
                    taxon, home, probed = look(db, h)
                    cur = len(looks)
                    looks.append((int(home), int(probed), int(taxon)))
            owner.append(cur)
    return owner, looks


def per_kmer(trace: bytes, n: int) -> list[tuple[int, int]]:
    """(kind, taxon) of the n k-mers of a fragment's TRACE part (docs/arch.md 10.3). Anything but whole TRACE records for exactly
    n k-mers and an END record that counts them is refused, before a wrong run length can ask for memory."""
    if len(trace) < REC or len(trace) % REC:
        raise NotLocated(f"a TRACE part of {len(trace)} B")
    *recs, end = [(w >> 56, w & 0xFFFFFFFF, w >> 32 & 0xFFFFFF) for w in np.frombuffer(trace, "<u8").tolist()]
    if end[0] != vecfmt.KIND_END or end[2] != len(recs) or any(k >= vecfmt.KIND_END for k, _, _ in recs):
        raise NotLocated("the TRACE part is damaged")
    if sum(x for _, _, x in recs) != n:
        raise NotLocated(f"the TRACE part holds {sum(x for _, _, x in recs)} k-mers, not {n}")
    return [(k, t) for k, t, x in recs for _ in range(x)]


def locate(ref: Reference, frag: int, got: bytes, want: bytes) -> Place:
    """The first k-mer whose taxon is wrong in the returned TRACE part, the lookup that gave it, and the channel and lines of that
    lookup. Only the position is the card's; which lookup a k-mer uses, and where it reads, is the model's. The first wrong
    lookup only. Never raises: whatever is missing or damaged gives a Place without a channel."""
    try:
        owner, looks = lookup_of_kmer(ref.db, ref.seqs_of(frag))
        w = per_kmer(want, len(owner))
        if any(x[1] if j is None else x != (vecfmt.KIND_TAXON, looks[j][2]) for j, x in zip(owner, w)):
            raise NotLocated("the reference data does not fit the expected TRACE")
        g = per_kmer(got, len(owner))
        k = next((i for i, (a, b) in enumerate(zip(g, w)) if a != b), None)
        if k is None:
            raise NotLocated("no k-mer of its TRACE is wrong")
        if owner[k] is None or g[k][0] != vecfmt.KIND_TAXON:
            raise NotLocated(f"k-mer {k} is wrong, but not as a lookup's taxon")
        home, probed, _taxon = looks[owner[k]]
        lay = getattr(ref.db, "layout", None) or layout.Layout(ref.db.capacity, 0)      # as in ref/expect_cut.py
        ch, line = lay.locate(home)
        n = layout.CELLS_PER_LINE
        return Place(int(ch), int(line), int(line) + (home % n + probed - 1) // n, owner[k], k)
    except NotLocated as e:
        return Place(why=str(e))
    except Exception as e:              # the mismatch is the failure, not this
        return Place(why=f"no usable reference data: {type(e).__name__}: {e}")


class Locator:
    """The places of one pass's mismatches, for describe(). trace_mismatches: check_trace's list, None when TRACE was off; ref: None
    when there is no reference data."""

    def __init__(self, ref: Reference | None, trace_mismatches: list[Mismatch] | None):
        self.ref, self.found = ref, {}
        self.all_kept = trace_mismatches is None or getattr(trace_mismatches, "total", 0) <= len(trace_mismatches)
        self.wrong = None if trace_mismatches is None else {m.frag: m for m in trace_mismatches}

    def of(self, frag: int) -> Place:
        if self.wrong is None:
            return Place(why="no TRACE to locate it with")
        if frag not in self.wrong:
            return Place(why="its TRACE is right" if self.all_kept else f"not among the {len(self.wrong)} wrong TRACE parts kept; the rest were not kept")
        if self.ref is None:
            return Place(why="no reference data")
        if frag not in self.found:
            m = self.wrong[frag]
            self.found[frag] = locate(self.ref, frag, m.got, m.want)
        return self.found[frag]


# ------------------------------------------------------------------------------------------------ records

def split_stream(rec: bytes, trace: bool) -> tuple[bytes, bytes | None]:
    """run_batch's record stream -> (CALL records, TRACE and END records). With trace the stream is, per fragment, its
    TRACE records, END, CALL. What follows the last whole fragment goes to the TRACE part."""
    if not trace:
        return rec, None
    kind = np.frombuffer(rec, np.uint8)[REC - 1::REC][:len(rec) // REC]
    ends = np.flatnonzero(kind == vecfmt.KIND_END).tolist()      # a CALL's bytes may look like one: skipped below
    calls, tr, at = [], [], 0
    for e in ends:
        if e < at:
            continue
        stop = REC * (e + 1)
        if stop + CALL > len(rec):
            break
        tr.append(rec[REC * at:stop])
        calls.append(rec[stop:stop + CALL])
        at = e + 3
    tr.append(rec[REC * at:])
    return b"".join(calls), b"".join(tr)


def _u32(b: bytes) -> np.ndarray:
    return np.frombuffer(b, "<u4", count=len(b) // CALL * 4).reshape(-1, 4)


def check_calls(got: bytes, exp: Expected) -> Mismatches:
    if got == exp.calls:
        return Mismatches()
    g, w = _u32(got), _u32(exp.calls)
    if len(g) == len(w):
        frag = rec = np.arange(len(g))
    else:                               # records are missing or surplus: compare by read_index
        rec = np.flatnonzero(g[:, 0] < len(w))
        frag = g[rec, 0]
    bad = np.flatnonzero((g[rec] != w[frag]).any(axis=1))
    frag, rec = frag[bad], rec[bad]

    def make(k):
        f, r = int(frag[k]), int(rec[k])
        return Mismatch(f, got[CALL * r:CALL * r + CALL], exp.call(f), exp.channels_of(f))
    return Mismatches.of(frag, exp, make)


def _ends(trace: bytes) -> tuple[np.ndarray, np.ndarray]:
    """(kinds, index of every END record) of a TRACE part."""
    kind = np.frombuffer(trace, np.uint8, count=len(trace) // REC * REC)[REC - 1::REC]
    return kind, np.flatnonzero(kind == vecfmt.KIND_END)


def check_trace(got: bytes, exp: Expected) -> Mismatches:
    """got: the TRACE and END records of all fragments, in order, without the CALL records. Fragment f's part ends at the f-th END."""
    if exp.trace_off is None:
        raise ValueError("these expected values were generated without --trace")
    if len(got) == len(exp.trace_bin) and np.array_equal(np.frombuffer(got, np.uint8), exp.trace_bin):
        return Mismatches()
    g, w = np.frombuffer(got, "<u8", count=len(got) // REC), np.frombuffer(exp.trace_bin, "<u8")
    end = _ends(got)[1][:exp.n] + 1
    start, first = np.concatenate([[0], end[:-1]]).astype(np.int64)[:len(end)], exp.trace_off[:len(end)]
    size = end - start
    same = size == exp.trace_off[1:len(end) + 1] - first
    wrong = [np.zeros(0, np.int64)]
    for at in range(0, len(end), STEP):
        f = at + np.flatnonzero(same[at:at + STEP])
        wrong.append(at + np.flatnonzero(~same[at:at + STEP]))
        n = size[f]                     # at least 1, the END
        if len(f):
            part = np.cumsum(n) - n
            k = np.arange(int(n.sum())) - np.repeat(part, n)
            wrong.append(f[np.add.reduceat(g[np.repeat(start[f], n) + k] != w[np.repeat(first[f], n) + k], part, dtype=np.int64) > 0])
    bad = np.sort(np.concatenate(wrong))

    def make(k):
        f = int(bad[k])
        return Mismatch(f, got[REC * int(start[f]):REC * int(end[f])], exp.trace(f), exp.channels_of(f))
    return Mismatches.of(bad, exp, make)


def check_framing(calls: bytes, trace: bytes | None, counters: dict | None, n: int) -> list[str]:
    """counters None: they are not looked at."""
    out = []
    g = _u32(calls)
    if len(calls) != CALL * n:
        out.append(f"{len(g)} CALL records ({len(calls)} B), not {n}")
    else:
        bad = np.flatnonzero(g[:, 0] != np.arange(n))
        if len(bad):
            out.append(f"read_index {g[bad[0], 0]} at record {bad[0]} ({len(bad)} out of order)")
    if trace is not None:
        kind, ends = _ends(trace)
        if len(trace) % REC or len(ends) != n or (n and ends[-1] != len(kind) - 1) or (not n and trace):
            out.append(f"TRACE part of {len(trace)} B with {len(ends)} END records, not {n}, or bytes after the last")
        if len(kind) and kind.max() > vecfmt.KIND_END:
            out.append(f"a TRACE record of unknown kind {kind.max()}")
        if len(ends):
            count = np.frombuffer(trace, "<u4", count=len(kind) * 2)[1::2][ends] & 0xFFFFFF
            bad = np.flatnonzero(count != np.diff(ends, prepend=-1) - 1)
            if len(bad):
                out.append(f"END of fragment {bad[0]} counts {count[bad[0]]} TRACE records, not "
                           f"{np.diff(ends, prepend=-1)[bad[0]] - 1} ({len(bad)} such)")
    for name in ("FRAGS_IN", "CALLS_OUT") if counters is not None else ():
        if counters[name] != n:
            out.append(f"{name} is {counters[name]}, not {n}")
    return out


def check_flags(calls: bytes, counters: dict) -> dict[str, str]:
    flags = _u32(calls)[:, 3] >> 16
    out = {}
    for name, bit in FLAGS.items():
        k = int(np.count_nonzero(flags & bit))
        if k or counters[name.upper()]:
            out[name] = f"{name.upper()} counts {counters[name.upper()]}, {k} records carry the flag"
    # the per-channel counters expect 0 as well: a probe that overran while its flag was lost on the way to the record
    ovr = [f"PROBE_OVR[{c}] is {v}, not 0" for c, v in enumerate(counters["PROBE_OVR"]) if v]
    if ovr:
        out["overrun"] = "; ".join(filter(None, [out.get("overrun"), *ovr]))
    return out


def record_sums(calls: bytes) -> dict[str, int]:
    g = _u32(calls)
    flags = g[:, 3] >> 16
    return {"kmers": int((g[:, 2] & 0xFFFFFF).sum(dtype=np.int64)),
            "hit_groups": int(((g[:, 2] >> 24) | (g[:, 3] & 0xFFFF) << 8).sum(dtype=np.int64)),
            "classified": int(np.count_nonzero(flags & vecfmt.FLAG_CLASSIFIED)),
            "escalated": int(np.count_nonzero(flags & vecfmt.FLAG_ESCALATE))}


# ------------------------------------------------------------------------------------------------ counters, status

_CHAN = (*K.CHAN_COUNTERS64, *K.CHAN_COUNTERS32)


def host_counters(batch: dict) -> dict:
    """One batch of km_host's --counters file (LINES0 .. LINES3) in KmCard.counters()'s form (lists of four)."""
    r = {n: batch[n] for n in (*K.COUNTERS64, *K.COUNTERS32)}          # a KeyError if one is missing
    r.update({n: [batch[f"{n}{c}"] for c in range(K.NCH)] for n in _CHAN})
    return r


def aggregate(batches: list[dict]) -> dict:
    """A pass's counters: the sums over its batches, PROBE_HWM the maximum (MEASUREMENT "Batches")."""
    out = {}
    for n in batches[0]:
        v = [b[n] for b in batches]
        if n in _CHAN:
            out[n] = [(max if n == "PROBE_HWM" else sum)(x) for x in zip(*v)]
        else:
            out[n] = sum(v)
    return out


def check_counts(counters: dict, exp: Expected) -> list[str]:
    pairs = [("BASES", counters["BASES"], exp.counts["bases"])]
    for n in ("LOOKUPS", "LINES"):
        pairs += [(f"{n}[{c}]", counters[n][c], exp.counts[n.lower()][c]) for c in range(K.NCH)]
    return [f"{n} is {got}, not {want}" for n, got, want in pairs if got != want]


def check_status(status: dict | int, buf: dict | int) -> list[str]:
    """The error bits that are set, "STATUS.<name>" and "KB_STATUS.<name>"; raw values or km_card's decoded dicts."""
    def on(v, bits, n):
        return v >> bits[n] & 1 if isinstance(v, int) else v[n]
    return [f"STATUS.{n}" for n in K.STATUS_ERRORS if on(status, K.STATUS_BITS, n)] + \
           [f"KB_STATUS.{n}" for n in K.KBUF_STICKY if on(buf, K.KBUF_STATUS_BITS, n)]


def check_ring(buf: dict) -> list[str]:
    """km_buf after a batch: every beat handed over by the doorbell has been written. Both pointers run on over the
    batches of a session, so one reading after a pass covers every batch before it."""
    if buf["IN_WR"] == buf["IN_HEAD"]:
        return []
    return [f"KB_IN_WR is {buf['IN_WR']} and KB_IN_HEAD {buf['IN_HEAD']} at the end of the batch"]


# ------------------------------------------------------------------------------------------------ the stamp rule

@dataclass(frozen=True)
class StampResult:
    ok: bool
    max_gap_s: float | None             # None: no two consecutive full transfers in one batch
    median_gap_s: float | None
    gaps: int


def stamp_rule(transfers: list[dict], size: int = STAMP_BYTES, pass_ns: int = 0) -> StampResult:
    """transfers: km_host's {batch, bytes, t_ns} in order of completion. A gap counts between consecutive completions,
    both of full transfers (size: km_host's --chunk), inside one batch; the largest must be <= 4 x the median + 10 ms, or + 1 % of the
    pass (pass_ns) where that is more, so from 1 s on. gaps = 0: nothing was
    judged, and the caller must not take ok for a pass."""
    gaps = [b["t_ns"] - a["t_ns"] for a, b in zip(transfers, transfers[1:])
            if a["bytes"] == b["bytes"] == size and a["batch"] == b["batch"]]
    if not gaps:
        return StampResult(True, None, None, 0)
    med = statistics.median(gaps)
    return StampResult(max(gaps) <= 4 * med + max(10_000_000, pass_ns / 100), max(gaps) / 1e9, med / 1e9, len(gaps))


# ------------------------------------------------------------------------------------------------ expected values

def expected_of_cases(cases: list[dict]) -> Expected:
    """Committed vector cases (cases.json) sent as one batch."""
    lookups, lines, masks, calls, tr, off = [0] * K.NCH, [0] * K.NCH, [], [], [], [0]
    for i, c in enumerate(cases):
        e, mask = c["expected"], 0
        for (ch, _line, probed), home in zip(e["lookups"], e["lookup_home"], strict=True):
            lookups[ch] += 1
            lines[ch] += (home + probed - 1) // layout.CELLS_PER_LINE - home // layout.CELLS_PER_LINE + 1
            mask |= 1 << ch
        masks.append(mask)
        calls.append(i.to_bytes(4, "little") + bytes.fromhex(e["call_hex"])[4:])
        tr += [bytes.fromhex(t) for t in e["trace_hex"]]
        off.append(off[-1] + len(e["trace_hex"]))
    b = b"".join(calls)
    counts = {"n": len(cases), "bases": sum(sum(c["seq_lens"]) for c in cases), "lookups": lookups, "lines": lines,
              **record_sums(b), "escalated_classified": sum(c["expected"]["escalate"] and c["expected"]["oracle_call"] != 0
                                                            for c in cases)}
    return Expected(len(cases), counts, b, np.array(masks, np.uint8), np.frombuffer(b"".join(tr), np.uint8),
                    np.array(off, np.int64))

