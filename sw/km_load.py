# SPDX-License-Identifier: Apache-2.0
"""kmer table loader and readback (MEASUREMENT.md "Table load and readback"; docs/arch.md 9; docs/rtl.md 2.3, 13.3).

    rec = load_full(card, "data/index_main/db")          # every line of every slice, taxonomy, CSRs
    res = readback_full(card, rec)                       # whole slices: sha256 and byte comparison
    rec = load_sparse(card, "tb/vectors/synth/db")       # a vector set's sparse image: the stored lines only
    res = readback_sparse(card, rec)                     # exactly those lines

Channel c's slice is the extended line array [L_c, L_(c+1) + OV) from local line 0, cell i of the array being
cell[i mod capacity]. The CSR values come only from tbprep.csr_values, and tbprep.check_single_root is enforced.

A load first writes C = 0, and writes the real C only after every other register has read back right, so a load that fails
or stops at any point leaves a card on which KmCard.run_batch refuses GO (NoTable). `load_s` / `read_s` run from the first DMA call to the last one's completion
(MEASUREMENT 5); `dma_s` is the time inside the DMA calls alone. Reading and hashing the source comes before the load's
clock starts and is `prepare_s`.

THE PREPARATION AND ITS CACHE (Gate 3). prepare() walks the whole table for the longest run (OV follows from it) and hashes the four
slices, both at once on threads. Its result depends on the three database files and on code only, so PrepCache keeps it under the
sha256 of the files and the git blobs of layout.py, k2db.py and this file.

    ident = identify(db)                                 # sha256 of the three files, and what stat() says of them
    rec = load_full(card, db, cache=PrepCache(dir), identity=ident)               # rec.prepared: "full" | "cached"
    rec = load_full(card, db, cache=..., identity=ident, verify=True)             # "verified": prepared anew and compared

What stands against a stale entry. On every load, cheap (milliseconds): the key, i.e. the files' sha256 and the code; the files' device,
inode, size and mtime are still those of the moment they were hashed; the entry's seal over all its fields; its line counts are those of
Layout for this capacity and run; the run it names is there, with an empty cell at both ends. An entry that fails is not used: the
table is prepared in full, `prepare_note` says why, and the entry is replaced. readback_full then compares the bytes on the card with
the entry's sha256. The four slices hold every cell of the table, so equal sha256 mean the very cells the entry was made from, and with
the same code the same longest run. A session that reads the table back whole after the load (km_session always does) therefore needs
nothing more. One case is left to verify=True: an entry that this very code computed wrongly.

    rec = load_full(card, db, cache=PrepCache(dir))      # outside a session: rec.identity "hashed" the first time, then "remembered"

Without an identity from the caller, load_full finds the files' sha256 itself. It takes about a minute for a 16 GB table, longer than the
preparation, so it is remembered per file, under the real path, device, inode, size, mtime_ns and ctime_ns; if any of them differs, or the
file had changed within the last 2 s before it was hashed, the file is hashed again. A remembered identity is a statement about stat(),
not about the bytes. It cannot see content that changed with the same stat(): a medium or a memory that corrupts data, a clock set back
between two writes, a write that went past the file system (the block device, a server whose clock or attributes lie), a writable
mapping not yet flushed. A readback_full after the load finds each of these in hash.k2d; none of opts.k2d and taxo.k2d. So a measured
or published session does not use it: km_session hashes the files itself, passes the identity in, and reads the whole table back.
"""
from __future__ import annotations

import hashlib
import json
import os
import sys
import time
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

_SW = Path(__file__).resolve().parent
for _p in (str(_SW), str(_SW.parent / "ref")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import tbprep  # noqa: E402
from expect_cut import git_blob  # noqa: E402
from km_card import CSR_C, DMA_CHUNK, CardError, HeldSignals, ddr4_addr, sha256_file  # noqa: E402
from kmer import k2db, layout, vecfmt  # noqa: E402
from kmer.k2db import K2Db  # noqa: E402

LINE = layout.LINE_BYTES
NCH = layout.CHANNELS
CHUNK_LINES = DMA_CHUNK // LINE        # one DMA call
REREADS = 5
MAX_DIFFS = 64                         # differing lines described (and read again) per channel; all are counted
NO_EXTID = (1 << 64) - 1               # write_extid: a node the taxonomy does not list
SCAN_CELLS, SCAN_THREADS = 1 << 20, 12  # prepare(): cells per step of the walk; its threads, beside the four that hash
SETTLED_NS = 2_000_000_000             # a file changed less than this before it was hashed is not remembered
DB_FILES = ("hash.k2d", "opts.k2d", "taxo.k2d")
# read at import: the code that runs, whatever happens to the files later
CODE_BLOBS = {Path(f).name: git_blob(f) for f in (layout.__file__, k2db.__file__, __file__)}
STORED_FAULT, READ_FLIP, UNRESOLVED = "stored fault", "read flip", "unresolved"


# ------------------------------------------------------------------------------------------------ results

@dataclass
class LoadRecord:
    kind: str                          # "full" | "sparse"
    path: str
    image_sha256: list[str]            # per channel; sparse: the written lines, ascending, concatenated
    csr: dict[str, int]                # as written (and read back)
    lines: list[int]                   # lines written per channel
    bytes: int
    nodes: int                         # parent-array entries written
    prepare_s: float
    load_s: float
    dma_s: float
    max_run: int | None = None         # full load: the longest occupied run, from which OV follows
    prepared: str = "full"             # "full" | "cached" | "verified" (prepared in full and equal to the cache's entry)
    prepare_note: str | None = None    # with a cache: why its entry was not used, or that none could be written
    cache_entry: str | None = None     # its file
    identity: str | None = None        # with a cache, the files' sha256: "given" | "hashed" | "remembered"
    source: object = field(default=None, repr=False)   # (cells, Layout) | [(channel, first line, bytes)]

    def to_dict(self) -> dict:
        return {k: v for k, v in self.__dict__.items() if k != "source"}


@dataclass
class LineDiff:
    """One line that read back wrong, and what REREADS further reads of it returned."""
    channel: int
    line: int                          # local line
    kind: str                          # STORED_FAULT: every re-read returned the same wrong bytes; READ_FLIP: a re-read
    #                                    returned the image; UNRESOLVED: wrong every time, and not the same each time
    rereads_ok: int                    # of REREADS
    bits: list[int]                    # differing bit positions (0..511) of the first read
    want: str
    got: str
    rereads: list[str] = field(repr=False, default_factory=list)


@dataclass
class ReadbackResult:
    ok: bool
    sha256: list[str]                  # of what was read
    n_diff: list[int]                  # differing lines per channel
    diffs: list[LineDiff]
    bytes: int
    read_s: float
    dma_s: float

    def to_dict(self) -> dict:
        return {**self.__dict__, "diffs": [d.__dict__ for d in self.diffs]}


# ------------------------------------------------------------------------------------------------ images

def _slice_parts(cells, lay: layout.Layout, c: int, line0: int, n: int):
    """Local lines line0 .. line0 + n - 1 of channel c's slice as pieces of the table: 16 cells a line, E[i] = cell[i mod capacity]."""
    first, count = lay.slice(c)
    if not (0 <= line0 and 0 <= n and line0 + n <= count):
        raise ValueError(f"channel {c}: lines {line0}..{line0 + n - 1} are outside its slice of {count}")
    cap = lay.capacity
    if len(cells) != cap:
        raise ValueError(f"layout capacity {cap} != table capacity {len(cells)}")
    i, left, parts = (first + line0) * layout.CELLS_PER_LINE % cap, n * layout.CELLS_PER_LINE, []
    while left:
        k = min(left, cap - i)
        parts.append(np.asarray(cells[i:i + k], dtype="<u4"))
        i, left = (i + k) % cap, left - k
    return parts


def slice_bytes(cells, lay: layout.Layout, c: int, line0: int, n: int) -> bytes:
    """Local lines line0 .. line0 + n - 1 of channel c's slice."""
    parts = [p.tobytes() for p in _slice_parts(cells, lay, c, line0, n)]
    return parts[0] if len(parts) == 1 else b"".join(parts)


def _chunks(count: int):
    for line0 in range(0, count, CHUNK_LINES):
        yield line0, min(CHUNK_LINES, count - line0)


def _hash_lines(h, cells, lay, c, line0, n) -> None:
    for at, k in _chunks(n):
        for part in _slice_parts(cells, lay, c, line0 + at, k):
            h.update(part)


def _walk(cells, mask, base, n) -> tuple[int, int, int, int]:
    """Cells base .. base + n - 1: (first empty, last empty, longest run between two empty cells here, its first cell); (-1, -1, 0, 0)
    without an empty cell."""
    empties = np.flatnonzero((np.asarray(cells[base:base + n]) & mask) == 0)
    if not empties.size:
        return -1, -1, 0, 0
    best = start = 0
    if empties.size > 1:
        gaps = np.diff(empties)
        i = int(np.argmax(gaps))                        # the first of the longest
        best, start = int(gaps[i]) - 1, base + int(empties[i]) + 1
    return base + int(empties[0]), base + int(empties[-1]), best, start


def prepare(db) -> tuple[layout.RunInfo, layout.Layout, list[str]]:
    """-> (layout.max_run_info(db), the layout that follows from it, the sha256 of the four slices). One thread per slice hashes its
    own lines while SCAN_THREADS walk the table; the OV lines at each slice's end are hashed once the run is known."""
    cap = int(db.capacity)
    own, mask = layout.Layout(cap, 0), np.uint32((1 << db.value_bits) - 1)
    hashes = [hashlib.sha256() for _ in range(NCH)]
    with ThreadPoolExecutor(NCH) as hashers, ThreadPoolExecutor(SCAN_THREADS) as walkers:
        hashing = [hashers.submit(_hash_lines, hashes[c], db.cells, own, c, 0, own.slice(c)[1]) for c in range(NCH)]
        first = prev = -1
        best = start = 0
        for f, last, inner, at in walkers.map(lambda base: _walk(db.cells, mask, base, min(SCAN_CELLS, cap - base)), range(0, cap, SCAN_CELLS)):
            if f < 0:
                continue
            if first < 0:
                first = f
            elif f - prev - 1 > best:                   # the run that comes over from the pieces before
                best, start = f - prev - 1, prev + 1
            if inner > best:
                best, start = inner, at
            prev = last
        for h in hashing:
            h.result()
    if first < 0:
        raise ValueError(f"no empty cell in {cap} cells: every probe would walk the whole table")
    if first + cap - 1 - prev > best:                   # over the table's end
        best, start = first + cap - 1 - prev, (prev + 1) % cap
    lay = layout.Layout(cap, layout.ov_lines_for(best))
    for c in range(NCH):
        _hash_lines(hashes[c], db.cells, lay, c, own.slice(c)[1], lay.ov_lines)
    return layout.RunInfo(best, start), lay, [h.hexdigest() for h in hashes]


def _runs(images: list[dict[int, bytes]]) -> list[tuple[int, int, bytes]]:
    """The stored lines as runs of consecutive lines, (channel, first line, bytes), ascending."""
    out = []
    for c, img in enumerate(images):
        start, parts = None, []
        for ln in sorted(img):
            if start is None or ln != start + len(parts):
                if parts:
                    out.append((c, start, b"".join(parts)))
                start, parts = ln, []
            parts.append(img[ln])
        if parts:
            out.append((c, start, b"".join(parts)))
    return out


# ------------------------------------------------------------------------------------------------ the preparation's cache

class StaleCache(ValueError):
    """verify=True: the preparation made anew differs from the cache's entry."""


@dataclass(frozen=True)
class Identity:
    """The three files of a database: the sha256 of each, and what stat() said of it when that was taken."""
    sha256: dict[str, str]
    stat: dict[str, tuple[int, ...]]

    def changed(self, db_path) -> list[str]:
        return [n for n in DB_FILES if stat_of(Path(db_path) / n) != self.stat[n]]


def stat_of(path) -> tuple[int, int, int, int, int]:
    with open(path, "rb") as f:         # NFS asks the server at an open(); a bare stat() may answer from its cache
        st = os.fstat(f.fileno())
    return st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns


def identify(db_path) -> Identity:
    """Reads and hashes all three files. stat() comes first: a file that changes meanwhile is seen as changed."""
    st = {n: stat_of(Path(db_path) / n) for n in DB_FILES}
    return Identity({n: sha256_file(Path(db_path) / n) for n in DB_FILES}, st)


class PrepCache:
    """One JSON file per key in a directory; the module's docstring says what is checked and why that is enough."""

    def __init__(self, root):
        self.root = Path(root)

    @staticmethod
    def key(identity: Identity) -> dict:
        return {**{n: identity.sha256[n] for n in DB_FILES}, **CODE_BLOBS}

    @staticmethod
    def seal(entry: dict) -> str:
        return hashlib.sha256(json.dumps({k: v for k, v in entry.items() if k != "seal"}, sort_keys=True).encode()).hexdigest()

    def path(self, identity: Identity) -> Path:
        return self.root / f"{hashlib.sha256(json.dumps(self.key(identity), sort_keys=True).encode()).hexdigest()}.json"

    def get(self, identity: Identity, db) -> tuple[tuple | None, str | None]:
        """-> (what prepare(db) would give, None), or (None, why not)."""
        p = self.path(identity)
        try:
            e = json.loads(p.read_text())
            if e["seal"] != self.seal(e):
                return None, f"{p}: its seal does not fit its fields"
            if e["key"] != self.key(identity):
                return None, f"{p}: the entry of another key"
            run, sha, cap = layout.RunInfo(int(e["max_run"]), int(e["run_start"])), [str(x) for x in e["image_sha256"]], db.capacity
            lay = layout.Layout(cap, layout.ov_lines_for(run.length))
            if e["lines"] != [lay.slice(c)[1] for c in range(NCH)] or len(sha) != NCH:
                return None, f"{p}: not the layout of {cap} cells with runs of {run.length}"
            around = np.asarray(db.cells[np.arange(run.start - 1, run.start + run.length + 1) % cap]) & np.uint32((1 << db.value_bits) - 1)
            if around[0] or around[-1] or not around[1:-1].all():
                return None, f"{p}: the longest run it names, {run.length} cells from {run.start}, is not there"
        except FileNotFoundError:
            return None, "no entry"
        except (OSError, ValueError, KeyError, TypeError, IndexError) as x:
            return None, f"{p}: not readable: {type(x).__name__}: {x}"
        return (run, lay, sha), None

    def _memory(self, path) -> Path:
        return self.root / "identity" / f"{hashlib.sha256(os.path.realpath(path).encode()).hexdigest()}.json"

    def recall(self, path, stat) -> str | None:
        """The sha256 of a file that was hashed when stat() said the same of it."""
        try:
            e = json.loads(self._memory(path).read_text())
            if e["seal"] == self.seal(e) and e["path"] == os.path.realpath(path) and e["stat"] == list(stat):
                return e["sha256"]
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            pass
        return None

    def identify(self, db_path, *, afresh=False) -> tuple[Identity, str]:
        """identify(), but a file whose stat() is the remembered one is not read. -> (identity, "remembered" | "hashed": any file)."""
        t0, sha, stat, how = time.time_ns(), {}, {}, "remembered"
        for n in DB_FILES:
            p = Path(db_path) / n
            stat[n] = stat_of(p)
            if afresh or (known := self.recall(p, stat[n])) is None:
                known, how = sha256_file(p), "hashed"
                if stat_of(p) != stat[n]:
                    raise ValueError(f"{db_path}: {n} changed while it was hashed")
                if t0 - stat[n][4] >= SETTLED_NS:
                    e = {"path": os.path.realpath(p), "stat": list(stat[n]), "sha256": known}
                    self._write(self._memory(p), {**e, "seal": self.seal(e)})
            sha[n] = known
        return Identity(sha, stat), how

    def _write(self, p: Path, entry: dict) -> str | None:
        """Whole or not at all. -> None, or why not: a load does not fail for that."""
        tmp = p.with_name(f".{p.name}.{os.getpid()}.tmp")
        try:
            p.parent.mkdir(parents=True, exist_ok=True)
            tmp.write_text(json.dumps(entry, indent=1) + "\n")
            os.replace(tmp, p)
        except OSError as x:
            return f"{p}: not written: {x}"
        return None

    def put(self, identity: Identity, prepared, seconds: float) -> str | None:
        run, lay, sha = prepared
        e = {"key": self.key(identity), "max_run": run.length, "run_start": run.start, "lines": [lay.slice(c)[1] for c in range(NCH)],
             "image_sha256": sha, "made_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "made_in_s": seconds}
        e["seal"] = self.seal(e)
        return self._write(self.path(identity), e)


def _prepared(db, db_path, cache, identity, verify, now) -> tuple[tuple, dict]:
    """-> (prepare(db)'s result, the LoadRecord fields that say where it came from)."""
    if cache is None:
        return prepare(db), {}
    how, made, t0 = "given", None, now()
    if identity is None and not verify and cache.recall(Path(db_path) / DB_FILES[0], stat_of(Path(db_path) / DB_FILES[0])):
        identity, how = cache.identify(db_path)
    elif identity is None:              # hashing takes longer than the preparation: both at once, and the entry is then a check
        with ThreadPoolExecutor(1) as pool:
            f = pool.submit(cache.identify, db_path, afresh=verify)
            made = prepare(db)
            took = (now() - t0) / 1e9
            identity, how = f.result()
    if gone := identity.changed(db_path):
        raise ValueError(f"{db_path}: {', '.join(gone)} changed after its sha256 was taken")
    said = {"cache_entry": str(cache.path(identity)), "identity": how}
    kept, why = cache.get(identity, db)
    if kept and not verify and made is None:
        return kept, {**said, "prepared": "cached"}
    if made is None:
        t0 = now()
        made = prepare(db)
        took = (now() - t0) / 1e9
    if kept:
        for what, a, b in (("max_run", kept[0], made[0]), ("image_sha256", kept[2], made[2])):
            if a != b:
                raise StaleCache(f"{said['cache_entry']}: {what} is {a}, prepared anew it is {b}: nothing loaded; remove the entry")
        return made, {**said, "prepared": "verified"}
    return made, {**said, "prepare_note": "; ".join(filter(None, (why, cache.put(identity, made, took))))}


# ------------------------------------------------------------------------------------------------ load

class _Clock:
    """First call to last completion, and the time inside the calls, on the card's host clock."""

    def __init__(self, card):
        self.card, self.first, self.last, self.inside = card, None, None, 0

    def __call__(self, fn, *a):
        t0 = self.card.monotonic_ns()
        r = fn(*a)
        self.last = self.card.monotonic_ns()
        self.first = t0 if self.first is None else self.first
        self.inside += self.last - t0
        return r

    @property
    def wall_s(self) -> float:
        return 0.0 if self.first is None else (self.last - self.first) / 1e9

    @property
    def inside_s(self) -> float:
        return self.inside / 1e9


def _write_c(card, c: int) -> None:
    """C written and read back, or C = 0 (read back too) and the exception, whatever it was. The stop signals wait until
    one of the two is done: neither the first ^C nor a second one gets in between."""
    with HeldSignals():
        try:
            card.write_cfg({"C": c})
        except BaseException as e:
            try:
                card.wr(CSR_C, 0)
                left = card.rd(CSR_C)
            except BaseException as e2:
                raise CardError(f"C was written but not verified ({e!r}), and clearing it failed ({e2!r}): no batch on this card "
                                "before it is loaded again") from e
            if left:
                raise CardError(f"C was written but not verified ({e!r}), and reads {left:#x} after it was cleared: no batch on "
                                "this card before it is loaded again") from e
            raise


def _write_table(card, csr: dict[str, int], parent: dict[int, int], pieces) -> tuple[dict, int, _Clock]:
    """The common load: C = 0, the pieces (channel, first line, bytes), the taxonomy, the CSRs, C last."""
    if card.wait_calib() != 0xF:
        raise CardError("load refused: CALIB did not reach 0xF")
    card.write_cfg({"C": 0})
    clk = _Clock(card)
    for c, line, data in pieces:
        clk(card.dma_w, ddr4_addr(c, line), data)
    nodes = card.write_taxonomy(parent)
    cfg = {**{k: v for k, v in csr.items() if k != "C"}, "MIN_HIT_GROUPS": vecfmt.MIN_HIT_GROUPS,
           **{f"BASE{c}": 0 for c in range(NCH)}}
    card.write_cfg(cfg)                 # verified before C makes the table usable
    _write_c(card, csr["C"])
    return {**cfg, "C": csr["C"]}, nodes, clk


def load_full(card, db_path, *, cache: PrepCache | None = None, identity: Identity | None = None, verify: bool = False) -> LoadRecord:
    """The whole table of a Kraken 2 database directory. Without a cache, or when it has no good entry, prepare() reads the 16 GB main
    table before the first DMA: put hash.k2d in /dev/shm or warm the page cache first. With a cache and no identity the files' sha256
    are remembered (see the top; not for measured sessions, whose identity is of bytes hashed in the session)."""
    t0 = card.monotonic_ns()
    db = K2Db(str(db_path))
    (run, lay, sha), said = _prepared(db, db_path, cache, identity, verify, card.monotonic_ns)
    mr = run.length
    texts = vecfmt.db_files_text(db, lay, mr, set(), {})       # the same opts / layout fields as a vector set's
    csr = tbprep.csr_values(json.loads(texts["opts.json"]), json.loads(texts["layout.json"]))
    parent = dict(enumerate(db.taxonomy.parent.tolist()))
    tbprep.check_single_root(parent)
    prepare_s = (card.monotonic_ns() - t0) / 1e9
    counts = [lay.slice(c)[1] for c in range(NCH)]
    pieces = ((c, line0, slice_bytes(db.cells, lay, c, line0, n)) for c in range(NCH) for line0, n in _chunks(counts[c]))
    cfg, nodes, clk = _write_table(card, csr, parent, pieces)
    return LoadRecord("full", str(db_path), sha, cfg, counts, LINE * sum(counts), nodes, prepare_s, clk.wall_s,
                      clk.inside_s, mr, source=(db.cells, lay), **said)


def load_sparse(card, set_db_dir) -> LoadRecord:
    """A vector set's database directory (ref/kmer/vecfmt.py): exactly the lines its image_c<c>.hex files store. What an
    earlier load left between them stays, and no lookup of the set reads it. Parent entries of nodes that a "needed"
    taxonomy does not list stay too."""
    t0 = card.monotonic_ns()
    d = Path(set_db_dir)
    sdb = vecfmt.SparseDb(d)
    csr = tbprep.csr_values(json.loads((d / "opts.json").read_text()), json.loads((d / "layout.json").read_text()))
    tbprep.check_single_root(sdb.taxonomy.parent)
    for c, img in enumerate(sdb.images):
        if img and max(img) >= sdb.layout.slice(c)[1]:
            raise ValueError(f"{d}/image_c{c}.hex: line {max(img)} is outside channel {c}'s slice")
    runs = _runs(sdb.images)
    sha = [hashlib.sha256(b"".join(b for ch, _l, b in runs if ch == c)).hexdigest() for c in range(NCH)]
    prepare_s = (card.monotonic_ns() - t0) / 1e9
    cfg, nodes, clk = _write_table(card, csr, sdb.taxonomy.parent, runs)
    counts = [len(img) for img in sdb.images]
    return LoadRecord("sparse", str(d), sha, cfg, counts, LINE * sum(counts), nodes, prepare_s, clk.wall_s,
                      clk.inside_s, None, source=runs)


# ------------------------------------------------------------------------------------------------ readback

def _diff_lines(c: int, line0: int, got: bytes, want: bytes) -> list[tuple[int, int, bytes, bytes]]:
    if got == want:
        return []
    a = np.frombuffer(got, dtype="<u8").reshape(-1, LINE // 8)
    b = np.frombuffer(want, dtype="<u8").reshape(-1, LINE // 8)
    bad = np.flatnonzero((a != b).any(axis=1)).tolist()
    return [(c, line0 + i, got[LINE * i:LINE * (i + 1)], want[LINE * i:LINE * (i + 1)]) for i in bad]


def _reread(card, c: int, line: int, got: bytes, want: bytes) -> LineDiff:
    again = [card.dma_r(ddr4_addr(c, line), LINE) for _ in range(REREADS)]
    ok = sum(r == want for r in again)
    kind = READ_FLIP if ok else STORED_FAULT if all(r == got for r in again) else UNRESOLVED
    x = int.from_bytes(got, "little") ^ int.from_bytes(want, "little")
    return LineDiff(c, line, kind, ok, [b for b in range(8 * LINE) if x >> b & 1], want.hex(), got.hex(),
                    [r.hex() for r in again])


def _readback(card, rec: LoadRecord, pieces) -> ReadbackResult:
    """pieces: (channel, first line, lines, want()) with ascending lines per channel. The reads are made here, in order;
    hashing and comparing run on one worker per channel, at most two pieces behind."""
    clk = _Clock(card)
    sha = [hashlib.sha256() for _ in range(NCH)]
    n_diff, found = [0] * NCH, [[] for _ in range(NCH)]

    def check(c, line0, got, want):
        sha[c].update(got)
        d = _diff_lines(c, line0, got, want())
        n_diff[c] += len(d)
        found[c] += d[:MAX_DIFFS - len(found[c])]
    pools = [ThreadPoolExecutor(1) for _ in range(NCH)]
    waiting = [deque() for _ in range(NCH)]
    try:
        for c, line0, n, want in pieces:
            got = clk(card.dma_r, ddr4_addr(c, line0), LINE * n)
            waiting[c].append(pools[c].submit(check, c, line0, got, want))
            if len(waiting[c]) > 2:
                waiting[c].popleft().result()
        for w in waiting:
            for f in w:
                f.result()
    finally:
        for p in pools:
            p.shutdown()
    digests = [h.hexdigest() for h in sha]
    diffs = [_reread(card, *d) for ch in found for d in ch]
    return ReadbackResult(not any(n_diff) and digests == rec.image_sha256, digests, n_diff, diffs, rec.bytes,
                          clk.wall_s, clk.inside_s)


def readback_full(card, rec: LoadRecord) -> ReadbackResult:
    """Every slice read back whole; the channels are read in turn, one piece each."""
    if rec.kind != "full":
        raise ValueError(f"readback_full of a {rec.kind} load")
    cells, lay = rec.source
    per = [list(_chunks(rec.lines[c])) for c in range(NCH)]
    pieces = [(c, *per[c][i], lambda c=c, p=per[c][i]: slice_bytes(cells, lay, c, *p))
              for i in range(max(map(len, per))) for c in range(NCH) if i < len(per[c])]
    return _readback(card, rec, pieces)


def readback_sparse(card, rec: LoadRecord) -> ReadbackResult:
    """Exactly the lines the sparse load wrote."""
    if rec.kind != "sparse":
        raise ValueError(f"readback_sparse of a {rec.kind} load")
    return _readback(card, rec, [(c, line, len(b) // LINE, lambda b=b: b) for c, line, b in rec.source])


# ------------------------------------------------------------------------------------------------ external ids

def write_extid(db, path) -> int:
    """The external id of every internal id 0 .. node_count - 1, little-endian u64, for km_host. db is a K2Db or a
    vecfmt.SparseDb; a node that a sparse taxonomy does not list gets NO_EXTID. Written to a temporary name, then renamed.
    Returns the number of entries."""
    tax = db.taxonomy
    if isinstance(tax.external_id, dict):
        a = np.full(tax.node_count, NO_EXTID, dtype="<u8")
        for i, e in tax.external_id.items():
            a[i] = e
    else:
        a = np.asarray(tax.external_id, dtype="<u8")
    path = Path(path)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_bytes(a.tobytes())
    os.replace(tmp, path)
    return len(a)
