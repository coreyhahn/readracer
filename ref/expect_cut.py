# SPDX-License-Identifier: Apache-2.0
"""The expected values of a whole cut (Gate 2 Task 8; MEASUREMENT.md open item 16): what the card must return for
every fragment, from the frozen model, for the checker (sw/km_check) and the host tool's file: backend.

  kmpy ref/expect_cut.py --db DIR --fq1 F [--fq2 F] --out DIR --jobs N [--trace]

Without --fq2 the fragments are the reads of --fq1 (single-end); with it, the pairs. They are read as Kraken 2 reads
them (kmer.reads), classified by batch.classify_batch with the card's parameters (T_MAX 8, 2 hit groups) and turned
into records by vecfmt.call_record / trace_record. Each lookup's channel is Layout.locate of its home cell; its lines
are counted on the EXTENDED layout (a probe past the last cell goes on in the wrap lines, arch.md 9).

Files of DIR
  calls.bin       16 B per fragment: the CALL records in fragment order, read_index 0 .. n - 1 over the whole cut (a
                  tool that runs the cut in batches subtracts each batch's first fragment)
  chan_mask.npy   uint8 per fragment: bit c set when a lookup of the fragment reads channel c (channels_of)
  trace.bin       (--trace) 8 B records: each fragment's TRACE records and its END record, in fragment order
  trace_off.npy   (--trace) int64, n + 1 entries, in RECORDS (8 B units): fragment i is records off[i] .. off[i+1] - 1
  counts.json     n; bases (BASES), kmers, hit_groups: sums over the fragments; classified: records with CLASSIFIED;
                  escalated: records with ESCALATE; lookups, lines: 4 totals, channel 0 first (LOOKUPS[c], LINES[c]);
                  cum_lookups, cum_lines: row j = the 4 totals over the first min((j + 1) * cum_every, n) fragments,
                  cum_every = 65,536, so the last row is the total;
                  escalated_classified: escalated fragments whose UNBOUNDED call is not 0; oracle_classified: every
                  fragment whose unbounded call is not 0 = the "sequences classified" of Kraken 2 = classified +
                  escalated_classified (+ any classified OVERSIZE fragment, printed from the model by the host);
                  oracle_lines_sha256: sha256 of the model's output lines, to compare with the oracle's output file;
                  oversize: fragments over FRAG_MAX_SYM symbols (CALL with OVERSIZE alone, END(0), no lookup, not in
                  bases / kmers / hit_groups: arch.md 10.1, 10.2);
                  model_identity, layout_py_blob, expect_cut_py_blob (git blob ids; the last names the version that
                  wrote the files), params; db_dir (relative to cores/kmer when inside it), hash_k2d_sha256,
                  taxo_k2d_sha256, opts_fields_sha256 (vecfmt.opts_fields_digest); reads_sha256 {file name: sha256},
                  calls_sha256, chan_mask_sha256, trace_sha256 and trace_off_sha256 (null without --trace); paired,
                  trace. No time stamp: the same inputs give the same bytes whatever --jobs is

DIR appears complete or not at all: the files are written into a sibling .<name>.partial-XXXX that is renamed at the
end. An existing DIR is refused, never replaced. An interrupted run is simply run again (a killed one leaves its
.partial- directory, which nothing reads; remove it). load_expected checks every sha256 above and refuses results
made with another model, layout, parameter set or index than the current ones.

A cut with a fragment of 2^24 symbols or more is REFUSED as a whole: such a fragment does not fit the 24-bit length
field, so the host classifies it itself and never sends it (arch.md 10.1), and it has no expected record.
"""
from __future__ import annotations

import argparse
import ctypes
import hashlib
import json
import os
import shutil
import signal
import sys
import tempfile
import time
from collections import deque
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass, field
from multiprocessing import get_context
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))

from kmer import batch, reads  # noqa: E402
from kmer.classify import Params  # noqa: E402
from kmer.k2db import K2Db  # noqa: E402
from kmer.layout import CELLS_PER_LINE, CHANNELS, Layout  # noqa: E402
from kmer.vecfmt import (FLAG_CLASSIFIED, FLAG_ESCALATE, FLAG_PAIRED, KIND_AMBIG, KIND_END, KIND_MATE,  # noqa: E402
                         KIND_TAXON, MIN_HIT_GROUPS, T_MAX, GenerationError, call_record, file_sha256, opts_fields_digest,
                         sha256_file, trace_record, trace_runs)

PARAMS = Params(minimum_hit_groups=MIN_HIT_GROUPS, t_max=T_MAX)
CORE = Path(__file__).resolve().parents[1]
FRAG_MAX_SYM = 16368  # km_pkg::FRAG_MAX_SYM (ruling G1-2)
FLAG_OVERSIZE = 32  # arch.md 10.2, bit 5
CUM_EVERY = 65536  # fragments per row of cum_lookups / cum_lines
CHUNK = 16384  # fragments per unit of work; divides CUM_EVERY
SUMS = ("bases", "kmers", "hit_groups", "classified", "escalated", "escalated_classified", "oracle_classified",
        "oversize")


@dataclass
class Chunk:
    """The records and sums of consecutive fragments."""
    calls: bytes
    chan_mask: np.ndarray  # uint8 per fragment
    trace: bytes  # empty without trace
    trace_n: np.ndarray  # int64 per fragment: its records, END included (zeros without trace)
    lookups: list[int]
    lines: list[int]
    sums: dict[str, int]
    oracle_lines: bytes


def mask_channels(mask: int) -> list[int]:
    return [c for c in range(CHANNELS) if mask >> c & 1]


def fragment_trace(taxa: list[int]) -> bytes:
    """The TRACE records of one fragment and its END record (arch.md 10.3)."""
    runs = trace_runs(taxa)
    recs = [trace_record(KIND_AMBIG, 0, n) if code == "A" else trace_record(KIND_MATE, 0, 1) if code == "|"
            else trace_record(KIND_TAXON, code, n) for code, n in runs]
    recs.append(trace_record(KIND_END, 0, len(runs)))
    return b"".join(recs)


def classify_chunk(db, lay: Layout, base: int, frags: list[list[reads.Record]], trace: bool) -> Chunk:
    """The expected records of frags, whose first fragment is number `base` of the cut."""
    out = batch.classify_batch(db, frags, PARAMS, want_results=True)
    calls, traces = [], []
    mask = np.zeros(len(frags), dtype=np.uint8)
    trace_n = np.zeros(len(frags), dtype=np.int64)
    lookups, lines = [0] * CHANNELS, [0] * CHANNELS
    sums = dict.fromkeys(SUMS, 0)
    for i, (frag, res) in enumerate(zip(frags, out.results)):
        paired = len(frag) == 2
        bases = sum(res.lens)
        symbols = bases + paired  # the mate boundary is a symbol (arch.md 10.1)
        if symbols > reads.LEN_MAX:
            raise GenerationError(f"fragment {base + i}: {symbols} symbols do not fit the 24-bit length field")
        sums["oracle_classified"] += res.oracle_call != 0
        if symbols > FRAG_MAX_SYM:
            sums["oversize"] += 1
            calls.append(call_record(base + i, 0, 0, 0, FLAG_OVERSIZE))
            tr = trace_record(KIND_END, 0, 0) if trace else b""
        else:
            flags = (FLAG_CLASSIFIED if res.classified else 0) | (FLAG_ESCALATE if res.escalate else 0) | \
                    (FLAG_PAIRED if paired else 0)
            calls.append(call_record(base + i, res.call, res.minimizer_count, res.hit_groups, flags))
            m = 0
            for home, probed in res.lines_touched:
                ch, _local = lay.locate(home)
                m |= 1 << ch
                lookups[ch] += 1
                lines[ch] += (home + probed - 1) // CELLS_PER_LINE - home // CELLS_PER_LINE + 1
            mask[i] = m
            sums["bases"] += bases
            sums["kmers"] += res.minimizer_count
            sums["hit_groups"] += res.hit_groups
            sums["classified"] += res.classified
            sums["escalated"] += res.escalate
            sums["escalated_classified"] += res.escalate and res.oracle_call != 0
            tr = fragment_trace(res.taxa) if trace else b""
        if trace:
            traces.append(tr)
            trace_n[i] = len(tr) // 8
    return Chunk(b"".join(calls), mask, b"".join(traces), trace_n, lookups, lines,
                 {k: int(v) for k, v in sums.items()}, "".join(out.lines).encode("latin-1"))


# ------------------------------------------------------------------------------------------------- whole cuts

STOP_SIGNALS = (signal.SIGTERM, signal.SIGHUP)
_W: tuple = ()  # this process's (db, layout, trace)


def _open_db(db_dir: str, trace: bool) -> None:
    global _W
    db = K2Db(db_dir)
    # the home channel (Layout.locate) does not depend on the overlap, and no probe leaves its home slice
    # (kmer/layout.py), so the 16 GB walk for max_run is not needed here
    _W = (db, Layout(db.capacity, 0), trace)


def _init_worker(db_dir: str, trace: bool) -> None:
    # PR_SET_PDEATHSIG: without it the workers of a SIGKILLed run wait for work for ever
    ctypes.CDLL(None).prctl(1, signal.SIGKILL)
    for s in STOP_SIGNALS:  # not main()'s handler, which the fork copied
        if callable(signal.getsignal(s)):
            signal.signal(s, signal.SIG_DFL)
    _open_db(db_dir, trace)


def _work(base: int, frags) -> Chunk:
    db, lay, trace = _W
    return classify_chunk(db, lay, base, frags, trace)


def _numbered_chunks(paths: list[Path], paired: bool):
    base, buf = 0, []
    for f in reads.read_fragments([str(p) for p in paths], paired=paired):
        buf.append(f)
        if len(buf) == CHUNK:
            yield base, buf
            base, buf = base + len(buf), []
    if buf:
        yield base, buf


def _ordered(work, jobs: int, db_dir: str, trace: bool):
    """classify_chunk over the numbered chunks, in order, with at most 2 * jobs + 2 chunks in memory. A worker that
    dies raises BrokenProcessPool here."""
    if jobs == 1:
        _open_db(db_dir, trace)
        for item in work:
            yield _work(*item)
        return
    pool = ProcessPoolExecutor(jobs, mp_context=get_context("fork"), initializer=_init_worker,
                               initargs=(db_dir, trace))
    try:
        window: deque = deque()
        for item in work:
            window.append(pool.submit(_work, *item))
            if len(window) >= 2 * jobs + 2:
                yield window.popleft().result()
        while window:
            yield window.popleft().result()
    finally:
        pool.shutdown(wait=True, cancel_futures=True)


class _HashedFile:
    def __init__(self, path: Path):
        self.f = open(path, "xb")
        self.h = hashlib.sha256()

    def write(self, b: bytes) -> None:
        self.f.write(b)
        self.h.update(b)

    def close(self) -> str:
        self.f.flush()
        os.fsync(self.f.fileno())
        self.f.close()
        return self.h.hexdigest()


def _write_npy(path: Path, a: np.ndarray) -> str:
    with open(path, "xb") as f:
        np.save(f, a)
        f.flush()
        os.fsync(f.fileno())
    return sha256_file(path)


def git_blob(path: Path) -> str:
    data = Path(path).read_bytes()
    return hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()


def _pinned_sha256(path: Path) -> str:
    """sha256 of a read file, refused when it differs from the pin beside it (<file>.sha256, when there is one)."""
    got = sha256_file(path)
    pin = path.with_name(path.name + ".sha256")
    if pin.exists() and pin.read_text().split()[0] != got:
        raise GenerationError(f"{path}: sha256 {got} differs from the pinned {pin.read_text().split()[0]}")
    return got


def identity(db_dir) -> dict:
    """What the records depend on besides the reads: the model, the layout rule, the parameters and the index."""
    db = Path(db_dir)
    return {"model_identity": batch.model_identity(), "layout_py_blob": git_blob(CORE / "ref" / "kmer" / "layout.py"),
            "params": {"t_max": PARAMS.t_max, "minimum_hit_groups": PARAMS.minimum_hit_groups},
            "hash_k2d_sha256": file_sha256(db / "hash.k2d"), "taxo_k2d_sha256": file_sha256(db / "taxo.k2d"),
            "opts_fields_sha256": opts_fields_digest(db / "opts.k2d")}


def _stored_path(path) -> str:
    p = Path(os.path.abspath(path))
    return str(p.relative_to(CORE) if p.is_relative_to(CORE) else p)


def _stamp(paths) -> list[tuple[int, int]]:
    return [(st.st_size, st.st_mtime_ns) for st in map(os.stat, paths)]


def run(db_dir, paths, out, *, jobs: int, trace: bool, progress=None) -> dict:
    """Write the expected values of the cut `paths` ([fq1] or [fq1, fq2]) into `out`; returns counts.json's object."""
    out, paths = Path(out).absolute(), [Path(p) for p in paths]
    if len(paths) not in (1, 2) or len({p.name for p in paths}) != len(paths):
        raise ValueError("one read file, or two with different names")
    if jobs < 1 or CUM_EVERY % CHUNK:
        raise ValueError(f"jobs {jobs}, chunk {CHUNK}, cum_every {CUM_EVERY}")
    if out.exists():
        raise GenerationError(f"{out} exists: expected values are never replaced; remove it or name another --out")
    inputs = [*paths, *(Path(db_dir) / n for n in ("hash.k2d", "taxo.k2d", "opts.k2d"))]
    before = _stamp(inputs)
    info = {**identity(db_dir), "db_dir": _stored_path(db_dir), "expect_cut_py_blob": git_blob(Path(__file__)),
            "reads_sha256": {p.name: _pinned_sha256(p) for p in paths}}
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = Path(tempfile.mkdtemp(prefix=f".{out.name}.partial-", dir=out.parent))
    fcalls = ftrace = None
    try:
        n = 0
        sums = dict.fromkeys(SUMS, 0)
        lookups, lines = [0] * CHANNELS, [0] * CHANNELS
        cum_lookups, cum_lines, masks, trace_n = [], [], [], [np.zeros(1, dtype=np.int64)]
        olines = hashlib.sha256()
        fcalls = _HashedFile(tmp / "calls.bin")
        ftrace = _HashedFile(tmp / "trace.bin") if trace else None
        for c in _ordered(_numbered_chunks(paths, len(paths) == 2), jobs, str(db_dir), trace):
            fcalls.write(c.calls)
            olines.update(c.oracle_lines)
            masks.append(c.chan_mask)
            if ftrace:
                ftrace.write(c.trace)
                trace_n.append(c.trace_n)
            n += len(c.chan_mask)
            lookups = [a + b for a, b in zip(lookups, c.lookups)]
            lines = [a + b for a, b in zip(lines, c.lines)]
            for k in SUMS:
                sums[k] += c.sums[k]
            if n % CUM_EVERY == 0:
                cum_lookups.append(lookups)
                cum_lines.append(lines)
            if progress:
                progress(n)
        if n % CUM_EVERY:
            cum_lookups.append(lookups)
            cum_lines.append(lines)
        counts = {"n": n, **sums, "lookups": lookups, "lines": lines, "cum_every": CUM_EVERY,
                  "cum_lookups": cum_lookups, "cum_lines": cum_lines, **info,
                  "calls_sha256": fcalls.close(),
                  "chan_mask_sha256": _write_npy(tmp / "chan_mask.npy",
                                                 np.concatenate(masks) if masks else np.zeros(0, dtype=np.uint8)),
                  "trace_sha256": ftrace.close() if ftrace else None,
                  "trace_off_sha256": _write_npy(tmp / "trace_off.npy", np.cumsum(np.concatenate(trace_n)))
                  if trace else None,
                  "oracle_lines_sha256": olines.hexdigest(), "paired": len(paths) == 2, "trace": trace}
        if _stamp(inputs) != before or batch.model_identity() != info["model_identity"]:
            raise GenerationError("the reads, the index or the model changed during the run")
        with open(tmp / "counts.json", "x") as f:
            f.write(json.dumps(counts, sort_keys=True, indent=1) + "\n")
            f.flush()
            os.fsync(f.fileno())
        tmp.chmod(0o775)  # mkdtemp's 0700 would hide the result from other accounts
        os.rename(tmp, out)  # fails if a concurrent run published first
    except BaseException:
        for hf in (fcalls, ftrace):
            if hf:
                hf.f.close()  # NFS keeps an open file as .nfsXXXX, and the directory with it
        shutil.rmtree(tmp, ignore_errors=True)
        raise
    return counts


# ---------------------------------------------------------------------------------------------------- reading

@dataclass
class Expected:
    n: int
    counts: dict  # counts.json
    calls: bytes  # calls.bin
    chan_mask: np.ndarray
    trace_bin: np.ndarray | None = field(default=None, repr=False)  # trace.bin as mapped uint8
    trace_off: np.ndarray | None = None

    def call(self, frag: int) -> bytes:
        """The 16-byte CALL record of a fragment (read_index = frag)."""
        self._in_range(frag)
        return self.calls[16 * frag:16 * frag + 16]

    def trace(self, frag: int) -> bytes:
        """The TRACE records of a fragment, END record included."""
        self._in_range(frag)
        if self.trace_off is None:
            raise ValueError("these expected values were generated without --trace")
        return self.trace_bin[8 * int(self.trace_off[frag]):8 * int(self.trace_off[frag + 1])].tobytes()

    def channels_of(self, frag: int) -> list[int]:
        """Every channel the fragment's lookups read, ascending. A probe stays in its home channel's slice."""
        self._in_range(frag)
        return mask_channels(int(self.chan_mask[frag]))

    def _in_range(self, frag: int) -> None:
        if not 0 <= frag < self.n:
            raise IndexError(f"fragment {frag} outside 0..{self.n - 1}")


class StaleExpected(ValueError):
    """The expected values were made with another model, layout, parameter set or index than the current ones."""


def load_expected(d, db_dir=None) -> Expected:
    """The files run() wrote. Raises
      StaleExpected (a ValueError)  a field of identity() differs from the current one, is missing, or cannot be
                                    checked because the index is not where counts.json says
      ValueError                    a file does not match its sha256 in counts.json (the message names it)
      FileNotFoundError             no counts.json or a missing file: not a result
    db_dir: the index in use, by default the db_dir counts.json records (a relative one is inside cores/kmer)."""
    d = Path(d)
    c = json.loads((d / "counts.json").read_text())
    db = db_dir if db_dir is not None else c.get("db_dir")
    if db is None:
        raise StaleExpected(f"{d / 'counts.json'} names no db_dir")
    try:
        now = identity(CORE / db if db_dir is None else db)
    except FileNotFoundError as e:
        raise StaleExpected(f"{d}: its index cannot be checked: {e}") from e
    for k, v in now.items():
        if c.get(k) != v:
            raise StaleExpected(f"{d}: made with {k} {c.get(k)}, the current one is {v}")
    names = {"calls.bin": "calls_sha256", "chan_mask.npy": "chan_mask_sha256"}
    if c["trace"]:
        names |= {"trace.bin": "trace_sha256", "trace_off.npy": "trace_off_sha256"}
    for name, key in names.items():
        if sha256_file(d / name) != c[key]:
            raise ValueError(f"{d / name}: sha256 differs from counts.json's {key}")
    e = Expected(c["n"], c, (d / "calls.bin").read_bytes(), np.load(d / "chan_mask.npy"))
    if c["trace"]:
        e.trace_off = np.load(d / "trace_off.npy")
        size = os.path.getsize(d / "trace.bin")
        e.trace_bin = np.memmap(d / "trace.bin", dtype=np.uint8, mode="r") if size else np.zeros(0, dtype=np.uint8)
    return e


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--db", required=True)
    ap.add_argument("--fq1", required=True)
    ap.add_argument("--fq2")
    ap.add_argument("--out", required=True)
    ap.add_argument("--jobs", type=int, required=True)
    ap.add_argument("--trace", action="store_true")
    a = ap.parse_args(argv)
    for s in STOP_SIGNALS:  # so that the partial directory is removed
        if signal.getsignal(s) != signal.SIG_IGN:  # nohup's choice stands
            signal.signal(s, lambda signum, _frame: sys.exit(128 + signum))
    t0 = time.monotonic()
    shown = 0

    def progress(n):
        nonlocal shown
        if n - shown >= 1 << 19:
            shown = n
            print(f"  {n} fragments, {time.monotonic() - t0:.0f} s", flush=True)

    try:
        c = run(a.db, [a.fq1] + ([a.fq2] if a.fq2 else []), a.out, jobs=a.jobs, trace=a.trace, progress=progress)
    except GenerationError as e:
        print(f"REFUSED: {e}", file=sys.stderr)
        return 1
    print(f"EXPECTED {a.out}: n {c['n']} classified {c['classified']} escalated {c['escalated']} "
          f"(classified by the unbounded vote {c['escalated_classified']}) oracle_classified {c['oracle_classified']} "
          f"calls_sha256 {c['calls_sha256']} in {time.monotonic() - t0:.0f} s")
    return 0


if __name__ == "__main__":
    sys.exit(main())
