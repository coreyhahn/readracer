# SPDX-License-Identifier: Apache-2.0
"""Formats of the kmer vector sets: the set directory, the sparse image reader, the records, the manifest and the
checks (moved out of ref/gen_vectors.py; the generators and the oracle plumbing stay there).

A set directory (all JSON deterministic: sorted keys, fixed separators, trailing newline, no timestamps)
  db/ or db_<name>/   one directory per database of the set (a case's "db" names it)
      opts.json       every IndexOptions field the model uses (64-bit masks as 0x... strings), capacity, size,
                      key_bits, value_bits, node_count, "nodes": "all" | "needed". Two masks appear twice:
                      toggle_mask is the raw 64-bit value of opts.k2d (0xe37e28c4271b5a2d); toggle_mask_scanner is
                      the value the scanner XORs with, cut to 2 * l bits (mmscanner.cc:34; arch.md 3:
                      0x237e28c4271b5a2d for l = 31). spaced_seed_mask is as stored, spaced_seed_mask_scanner is
                      the part the 2 * l-bit l-mer is ANDed with (here equal: the stored seed has 62 bits)
      layout.json     capacity, n_lines, ov_lines, max_run, cells_per_line, channels: first_line, line_count
      taxonomy.hex    one line per node: <internal id: 8 hex> <parent internal id: 8 hex> <external id: 16 hex>
                      (``nodes: needed`` lists only the nodes the cases name and their ancestors, node 0 included)
      image_c<c>.hex  channel c's sparse image: for each stored line, in ascending order, ``@<local line, 8 hex>``
                      then a line of 128 hex digits = the 64 bytes of the line in MEMORY ORDER (byte 0 first, i.e.
                      the leftmost pair is the byte at the lowest address; cell j of the line is bytes 4j..4j+3,
                      little-endian, so a readmemh of a 512-bit word must reverse the byte order). An overlap line
                      is stored under every channel that holds it (layout.holders)
  cases.json          header keys, then "cases", one case per line (see CASE below). Header: set, numpy, generator,
                      oracle (the sw/oracle.sh check line, null if provisional), build, params, note, and
                      db_sha256 = {database dir: {"hash.k2d": raw sha256, "taxo.k2d": raw sha256,
                      "opts_fields_sha256": ...}}. opts.k2d is pinned by its PARSED FIELDS, not its bytes: build_db
                      writes it from an uninitialised struct (build_db.cc:94-105), padding bytes 33-39 and 60-63
                      differ on every build (ruling K-19). Canonical serialisation: k2db.read_opts(opts.k2d) ->
                      dataclass IndexOptions (k, l, spaced_seed_mask, toggle_mask, dna_db, minimum_acceptable_hash_value,
                      revcom_version, db_version, db_type) -> dataclasses.asdict -> json.dumps(sort_keys=True,
                      separators=(",", ":")) with Python ints and booleans (masks as decimal integers) -> UTF-8 ->
                      sha256 (vecfmt.opts_fields_digest). A database rebuilt from the same inputs verifies.
  MANIFEST.sha256     sha256 of every other file of the set, sorted by path

CASE
  id, db, paired, record_id (mate 1's header up to the first white space, as the oracle prints it), note, focus
  fragment_hex   the byte stream the card receives for the case (arch.md 10.1: 32-bit LE header = symbol count in
                 bits [23:0], 4-bit symbols low nibble first, 0-3 = ACGT, 4 = other, 5 = mate boundary, zero
                 padding to 8 bytes), as hex, byte 0 first
  seq_lens       [len] or [len1, len2]: the sequence lengths as the reader sees them (column 4 of the line)
  expected
    call, classified, escalate    the BOUNDED values: what the card's CALL record holds with T_MAX = params.t_max;
                                  an escalated fragment has call 0 and classified false
    oracle_call                   the UNBOUNDED vote's internal taxon (what the oracle prints); oracle_line is
                                  always the unbounded line (an escalated fragment still prints its call)
    flags                         arch.md 10.2 bits: CLASSIFIED 1, ESCALATE 2, PROBE_OVERRUN 4 (always 0 here),
                                  PAIRED 8, MALFORMED 16 (always 0 here)
    kmer_count     arch.md 10.2's kmer_count = total_kmers: the number of k-mers of both mates, ambiguous ones
                   included, the mate border excluded. It is NOT a count of minimizers; it equals
                   classify.Result.minimizer_count (the model's attribute keeps that name)
    hit_groups, distinct_taxa
    trace          [[code, run], ...] the per-k-mer taxon runs of arch.md 8 / 10.3; code is the INTERNAL taxon id
                   (an int, 0 = no hit) for a taxon run (TRACE kind 0), "A" for an ambiguous run (kind 1), "|" for
                   the mate border (kind 2, run 1). The END record (kind 3, run_length = len(trace)) always
                   follows and is not listed
    lookups        [[channel, local_line, cells_probed], ...] one per lookup made: layout.locate of the
                   lookup's HOME cell (its first cell). A probe that crosses a line boundary is not listed twice:
                   its lines are home_line .. (home_cell + cells_probed - 1) // 16, which needs the home cell's
                   offset in its line, so lookup_home lists the home cell index of each lookup (the brief's
                   [channel, local_line, cells_probed] alone does not determine the lines)
    lookup_home    [home cell index, ...] parallel to lookups
                   WHAT THE RTL MUST MATCH: per fragment, the MULTISET of lookups (channel, home cell, cells
                   probed) exactly, so that the hardware LOOKUPS / LINES counters equal the model's (the
                   `counts` check of MEASUREMENT.md). The order within a fragment and across fragments is NOT part
                   of the contract (engines may issue lookups in parallel and out of order); the lists are stored in
                   the model's token order for readability only. CALL and TRACE records are matched exactly and in
                   fragment order.
    call_hex       the 128-bit CALL record for this fragment as a batch of one, 16 bytes, byte 0 first (arch.md
                   10.2: read_index [31:0], taxon [63:32], kmer_count [87:64], hit_groups [111:88], flags
                   [127:112], little-endian). read_index is 0: each case is a batch of one. A testbench that sends
                   several cases as one batch replaces bits [31:0] (bytes 0-3) with the case's 0-based position in
                   the batch; TRACE records carry no index
    trace_hex      [8-byte TRACE record hex, ..., END record hex] (arch.md 10.3: taxon [31:0], run_length [55:32],
                   kind [63:56], little-endian, byte 0 first)
    oracle_line    the oracle's output line without the newline, external ids (null in a provisional set)
"""
from __future__ import annotations

import hashlib
import json
import shutil
import os
import re
import tempfile
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from kmer import classify, k2db, layout, reads
from kmer.classify import AMBIG, MATE, Params, classify_fragment, output_line

# The core directory (cores/kmer), computed in ONE place: this file is cores/kmer/ref/kmer/vecfmt.py.
CORE = Path(__file__).resolve().parents[2]
CACHE_PATH = Path(os.environ.get("KM_VECTORS_CACHE", str(CORE / "data" / "vectors_provisional" / ".cache.json")))

T_MAX = 8
MIN_HIT_GROUPS = 2
FLAG_CLASSIFIED, FLAG_ESCALATE, FLAG_PAIRED = 1, 2, 8
KIND_TAXON, KIND_AMBIG, KIND_MATE, KIND_END = 0, 1, 2, 3
BASES = np.frombuffer(b"ACGT", dtype=np.uint8)


class GenerationError(RuntimeError):
    """A case does not have the property its name claims, a limit is exceeded, or the oracle disagrees."""


def opts_fields_digest(path) -> str:
    """sha256 of the canonical serialisation of opts.k2d's parsed fields (see the format reference)."""
    from dataclasses import asdict
    o = k2db.read_opts(str(path))
    return hashlib.sha256(json.dumps(asdict(o), sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def sha256_file(path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def frag_bytes(n):
    """arch.md 10.1: the packed size of a fragment of n symbols, a 4-byte header + ceil(n / 2) nibble bytes, zero-padded
    to a multiple of 8. Works for an int and for a numpy integer array (the one copy; m9 of the final review)."""
    return (4 + (n + 1) // 2 + 7) // 8 * 8


def oracle_check(oracle_sh) -> tuple[int, str]:
    """``<oracle_sh> check``: its exit code and its output (stdout + stderr, stripped). The one copy for gen_vectors,
    gen_synth_db and the tests' conftest (m9); each passes its own oracle.sh path."""
    import subprocess
    p = subprocess.run(["bash", str(oracle_sh), "check"], capture_output=True, text=True)
    return p.returncode, (p.stdout + p.stderr).strip()


# ------------------------------------------------------------------------------------------------ utilities

def sha256_bytes(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def _load_cache() -> dict:
    try:
        return json.loads(CACHE_PATH.read_text())
    except (OSError, ValueError):
        return {}


def _store_cache(c: dict) -> None:
    try:
        CACHE_PATH.parent.mkdir(parents=True, exist_ok=True)
        tmp = CACHE_PATH.with_suffix(f".tmp{os.getpid()}")
        tmp.write_text(json.dumps(c, sort_keys=True))
        os.replace(tmp, CACHE_PATH)
    except OSError:
        pass


REHASH = False  # --rehash: ignore the cache (a content change that keeps size and mtime is otherwise missed)


def cached(path: Path, what: str, compute, threshold: int = 256 << 20):
    """compute() cached on (path, size, mtime_ns) for files over `threshold` bytes (the 16 GB index). The key does
    not see a change of content that keeps both size and mtime: REHASH recomputes (and refreshes the cache)."""
    st = os.stat(path)
    if st.st_size < threshold:
        return compute()
    if REHASH:
        key = f"{what}:{Path(path).resolve()}:{st.st_size}:{st.st_mtime_ns}"
        c = _load_cache()
        c[key] = compute()
        _store_cache(c)
        return c[key]
    key = f"{what}:{Path(path).resolve()}:{st.st_size}:{st.st_mtime_ns}"
    c = _load_cache()
    if key not in c:
        c[key] = compute()
        _store_cache(c)
    return c[key]


def file_sha256(path) -> str:
    return cached(Path(path), "sha256", lambda: sha256_file(path))


def jdump(obj) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":")) + "\n"


def cases_json(header: dict, cases: list[dict]) -> str:
    """Header keys sorted, "cases" last-but-sorted position kept: one case per line."""
    parts = []
    for k in sorted(set(header) | {"cases"}):
        if k == "cases":
            body = ",\n".join(json.dumps(c, sort_keys=True, separators=(",", ":")) for c in cases)
            parts.append('"cases":[\n' + body + "\n]")
        else:
            parts.append(json.dumps(k) + ":" + json.dumps(header[k], sort_keys=True, separators=(",", ":")))
    return "{\n" + ",\n".join(parts) + "\n}\n"


def under(path: Path, root: Path) -> bool:
    try:
        Path(path).resolve().relative_to(Path(root).resolve())
        return True
    except ValueError:
        return False

# ------------------------------------------------------------------------------------ fragments and FASTA

LETTER = b"ACGTN"  # symbol 4 ("any other") is written as N; the scanner treats every non-ACGT byte alike


def fragment_hex(seqs: list[bytes]) -> str:
    return reads.pack4(seqs[0], seqs[1] if len(seqs) == 2 else None).hex()


def parse_fragment(hexstr: str) -> list[bytes]:
    """arch.md 10.1 parse: the mates (as ACGTN text) of one fragment; checks header, reserved bits, symbols,
    padding."""
    frag = bytes.fromhex(hexstr)
    if len(frag) < 8 or len(frag) % 8:
        raise ValueError("fragment is not a multiple of 8 bytes")
    word = int.from_bytes(frag[:4], "little")
    n, reserved = word & 0xFFFFFF, word >> 24
    if reserved:
        raise ValueError("reserved header bits set")
    if len(frag) != (4 + (n + 1) // 2 + 7) // 8 * 8:
        raise ValueError("length does not match the header")
    syms = [(frag[4 + j // 2] >> (4 * (j & 1))) & 15 for j in range(n)]
    if any(frag[4 + (n + 1) // 2:]) or (n % 2 and frag[4 + n // 2] >> 4):
        raise ValueError("padding is not zero")
    if any(s > 5 for s in syms) or syms.count(5) > 1:
        raise ValueError("reserved symbol or more than one mate boundary")
    mates, cur = [], bytearray()
    for s in syms:
        if s == 5:
            mates.append(bytes(cur))
            cur = bytearray()
        else:
            cur.append(LETTER[s])
    mates.append(bytes(cur))
    return mates


def fasta_record(header: str, seq: bytes, *, eol: bytes = b"\n", wrap: int | None = None,
                 blank_lines: bool = False, lone_cr: bool = False) -> bytes:
    """One FASTA record as text. lone_cr: a seq that starts with a CR is written as a first sequence line that is
    just CR LF (the one case in which the reader keeps a CR, arch.md 6) followed by the rest."""
    out = b">" + header.encode("latin-1") + eol
    if lone_cr:
        if not seq.startswith(b"\r"):
            raise ValueError("lone_cr needs a sequence starting with CR")
        out += b"\r\n"
        seq = seq[1:]
    if wrap:
        chunks = [seq[i:i + wrap] for i in range(0, len(seq), wrap)]
    else:
        chunks = [seq] if seq else []
    for c in chunks:
        out += c + eol
        if blank_lines:
            out += eol
    return out


def revcomp(s: bytes) -> bytes:
    return s.translate(bytes.maketrans(b"ACGTacgt", b"TGCAtgca"))[::-1]


# ----------------------------------------------------------------------------- the sparse image reader

class SparseTaxonomy:
    """The taxonomy of a set's taxonomy.hex: dict-backed, any node outside the stored ones raises KeyError.
    IsAAncestorOfB and LowestCommonAncestor are the model's own (k2db.Taxonomy's methods, which index ``_parent``), not a
    second transcription: a fix to one is a fix to both (m9 of the final review)."""

    def __init__(self, rows: dict[int, tuple[int, int]]):
        self.parent = {i: p for i, (p, _e) in rows.items()}
        self.external_id = {i: e for i, (_p, e) in rows.items()}
        self.node_count = max(rows) + 1
        self._parent = self.parent  # a dict: a node outside the stored ones raises KeyError

    is_a_ancestor_of_b = k2db.Taxonomy.is_a_ancestor_of_b
    lca = k2db.Taxonomy.lca


class MissingLine(Exception):
    """A lookup read a line the set's image does not hold."""


class SparseDb:
    """A database as a set's db directory stores it: opts.json, layout.json, taxonomy.hex, image_c*.hex. Cells are
    reachable only through the layout (home channel, local line)."""

    def __init__(self, path: Path):
        path = Path(path)
        o = json.loads((path / "opts.json").read_text())
        lj = json.loads((path / "layout.json").read_text())
        self.opts = type("Opts", (), {})()
        self.opts.k, self.opts.l = o["k"], o["l"]
        self.opts.spaced_seed_mask = int(o["spaced_seed_mask"], 16)
        self.opts.toggle_mask = int(o["toggle_mask"], 16)
        self.opts.dna_db = o["dna_db"]
        self.opts.revcom_version = o["revcom_version"]
        self.minimum_acceptable_hash = int(o["minimum_acceptable_hash_value"], 16)
        self.capacity, self.key_bits, self.value_bits = o["capacity"], o["key_bits"], o["value_bits"]
        self.layout = layout.Layout(lj["capacity"], lj["ov_lines"])
        for c, ch in enumerate(lj["channels"]):
            if self.layout.slice(c) != (ch["first_line"], ch["line_count"]):
                raise ValueError(f"{path}/layout.json: channel {c} disagrees with the layout rule")
        rows = {}
        for line in (path / "taxonomy.hex").read_text().splitlines():
            i, p, e = (int(x, 16) for x in line.split())
            rows[i] = (p, e)
        self.taxonomy = SparseTaxonomy(rows)
        self.images: list[dict[int, bytes]] = []
        for c in range(layout.CHANNELS):
            img = {}
            lines = (path / f"image_c{c}.hex").read_text().split("\n")
            if lines and lines[-1] == "":
                lines.pop()
            if len(lines) % 2:
                raise ValueError(f"{path}/image_c{c}.hex: odd number of lines")
            for a, d in zip(lines[0::2], lines[1::2]):
                if not a.startswith("@") or len(d) != 128:
                    raise ValueError(f"{path}/image_c{c}.hex: bad entry {a!r}")
                img[int(a[1:], 16)] = bytes.fromhex(d)
            self.images.append(img)

    def read_cell(self, channel: int, ext_cell: int) -> int:
        """The cell at extended index ext_cell, read from `channel`'s image at its local line."""
        first, count = self.layout.slice(channel)
        local = ext_cell // 16 - first
        if not 0 <= local < count:
            raise MissingLine(f"extended line {ext_cell // 16} is outside channel {channel}'s slice "
                              f"(lines {first}..{first + count - 1}): the probe left its slice")
        data = self.images[channel].get(local)
        if data is None:
            raise MissingLine(f"channel {channel} local line {local} is not stored")
        o = 4 * (ext_cell % 16)
        return int.from_bytes(data[o:o + 4], "little")


def sparse_lookup(sdb: SparseDb, hc: int) -> tuple[int, int, int]:
    """cht.lookup over the images: the probe starts in the home channel and walks the EXTENDED cell index (never
    reduced mod capacity: the overlap and wrap lines hold the head of the table)."""
    cap = sdb.capacity
    key = hc >> (64 - sdb.key_bits)
    mask = (1 << sdb.value_bits) - 1
    home = hc % cap
    ch, _local = sdb.layout.locate(home)
    ext = home
    probed = 0
    while True:
        cell = sdb.read_cell(ch, ext)
        probed += 1
        if not cell & mask:
            return 0, home, probed
        if cell >> sdb.value_bits == key:
            return cell & mask, home, probed
        ext += 1
        if ext - home == cap:
            return 0, home, probed


class patched_lookup:
    """classify.classify_fragment with its table lookup replaced by sparse_lookup, for the duration of a block."""

    def __init__(self):
        self._orig = None

    def __enter__(self):
        self._orig = classify.lookup
        classify.lookup = sparse_lookup
        return self

    def __exit__(self, *exc):
        classify.lookup = self._orig



# --------------------------------------------------------------------------------- expected fields, records

def trace_runs(taxa: list[int]) -> list[list]:
    out: list[list] = []
    for t in taxa:
        code = "A" if t == AMBIG else "|" if t == MATE else int(t)
        if out and out[-1][0] == code and code != "|":
            out[-1][1] += 1
        else:
            out.append([code, 1])
    return out


def call_record(read_index: int, taxon: int, kmers: int, hit_groups: int, flags: int) -> bytes:
    if kmers >= 1 << 24 or hit_groups >= 1 << 24:
        raise GenerationError("count over 24 bits")
    v = read_index | taxon << 32 | kmers << 64 | hit_groups << 88 | flags << 112
    return v.to_bytes(16, "little")


def trace_record(kind: int, taxon: int, run: int) -> bytes:
    if run >= 1 << 24:
        raise GenerationError("run over 24 bits")
    return (taxon | run << 32 | kind << 56).to_bytes(8, "little")


def expected_for(lay: layout.Layout, res, paired: bool, oracle_line: str | None) -> dict:
    flags = (FLAG_CLASSIFIED if res.classified else 0) | (FLAG_ESCALATE if res.escalate else 0) | \
            (FLAG_PAIRED if paired else 0)
    trace = trace_runs(res.taxa)
    recs = []
    for code, run in trace:
        if code == "A":
            recs.append(trace_record(KIND_AMBIG, 0, run))
        elif code == "|":
            recs.append(trace_record(KIND_MATE, 0, 1))
        else:
            recs.append(trace_record(KIND_TAXON, code, run))
    recs.append(trace_record(KIND_END, 0, len(trace)))
    lookups = []
    for first, probed in res.lines_touched:
        ch, local = lay.locate(first)
        lookups.append([ch, local, probed])
    return {
        "call": res.call, "classified": res.classified, "escalate": res.escalate, "oracle_call": res.oracle_call,
        "flags": flags, "kmer_count": res.minimizer_count, "hit_groups": res.hit_groups,
        "distinct_taxa": len(res.hit_counts), "trace": trace, "lookups": lookups,
        "lookup_home": [f for f, _p in res.lines_touched],
        "call_hex": call_record(0, res.call, res.minimizer_count, res.hit_groups, flags).hex(),
        "trace_hex": [r.hex() for r in recs], "oracle_line": oracle_line,
    }


def touched_lines(res) -> set[int]:
    out = set()
    for first, probed in res.lines_touched:
        out.update(range(first // 16, (first + probed - 1) // 16 + 1))
    return out


def db_files_text(db, lay: layout.Layout, max_run: int, node_ids: set[int] | None, images: dict) -> dict[str, str]:
    o = db.opts
    n = db.taxonomy.node_count
    texts = {}
    texts["opts.json"] = jdump({
        "k": o.k, "l": o.l, "spaced_seed_mask": f"0x{o.spaced_seed_mask:016x}",
        "spaced_seed_mask_scanner": f"0x{o.spaced_seed_mask & ((1 << 2 * o.l) - 1):016x}",
        "toggle_mask": f"0x{o.toggle_mask:016x}",
        "toggle_mask_scanner": f"0x{o.toggle_mask & ((1 << 2 * o.l) - 1):016x}", "dna_db": bool(o.dna_db),
        "minimum_acceptable_hash_value": f"0x{o.minimum_acceptable_hash_value:016x}",
        "revcom_version": o.revcom_version, "db_version": o.db_version, "db_type": o.db_type,
        "capacity": db.capacity, "size": db.size, "key_bits": db.key_bits, "value_bits": db.value_bits,
        "node_count": n, "nodes": "all" if node_ids is None else "needed"})
    texts["layout.json"] = jdump({
        "capacity": lay.capacity, "n_lines": lay.n_lines, "ov_lines": lay.ov_lines, "max_run": max_run,
        "cells_per_line": layout.CELLS_PER_LINE, "line_bytes": layout.LINE_BYTES,
        "channels": [{"channel": c, "first_line": lay.slice(c)[0], "line_count": lay.slice(c)[1]}
                     for c in range(layout.CHANNELS)]})
    ids = range(n) if node_ids is None else sorted(node_ids)
    tax = db.taxonomy
    texts["taxonomy.hex"] = "".join(f"{i:08x} {int(tax.parent[i]):08x} {int(tax.external_id[i]):016x}\n"
                                    for i in ids)
    for c in range(layout.CHANNELS):
        entries = sorted((local, raw) for (ch, local), raw in images.items() if ch == c)
        texts[f"image_c{c}.hex"] = "".join(f"@{local:08x}\n{raw.hex()}\n" for local, raw in entries)
    return texts


def needed_nodes(db, results: list) -> set[int]:
    ids = {0}
    tax = db.taxonomy
    for res in results:
        for t in set(res.hit_counts) | {res.call, res.oracle_call}:
            while t and t not in ids:
                ids.add(t)
                t = int(tax.parent[t])
            if t:
                ids.add(t)
    return ids


@dataclass
class Realized:
    name: str
    files: dict  # relpath -> bytes
    n_cases: int
    oracle: str | None


def manifest_text(files: dict[str, bytes]) -> str:
    return "".join(f"{sha256_bytes(files[p])}  {p}\n" for p in sorted(files))


def _write_file(path: Path, data: bytes) -> None:
    with open(path, "wb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())


def write_set(r: Realized, out_root: Path) -> Path:
    """Write the set into a sibling temporary directory (same parent, so the same filesystem), then swap by
    rename (old -> .old, new -> name, remove .old). A failure leaves the previous set intact and removes the
    temporary directory."""
    out_root = Path(out_root)
    out_root.mkdir(parents=True, exist_ok=True)
    d = out_root / r.name
    tmp = out_root / f".{r.name}.new"
    old = out_root / f".{r.name}.old"
    for stale in (tmp, old):  # deterministic names; a leftover means an interrupted generation: never guess
        if stale.exists():
            raise GenerationError(f"leftover {stale} from an interrupted generation: inspect it (it may hold the "
                                  f"previous set), remove it, and run again")
    try:
        for rel, data in r.files.items():
            p = tmp / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            _write_file(p, data)
        _write_file(tmp / "MANIFEST.sha256", manifest_text(r.files).encode())
    except BaseException:
        shutil.rmtree(tmp, ignore_errors=True)
        raise
    try:
        if d.exists():
            os.rename(d, old)
        os.rename(tmp, d)
    except BaseException:
        if old.exists() and not d.exists():
            os.rename(old, d)
        shutil.rmtree(tmp, ignore_errors=True)
        raise
    shutil.rmtree(old, ignore_errors=True)
    return d


def leftovers(root: Path) -> list[str]:
    """Dot-prefixed entries of a vector directory (temporary directories of an interrupted write_set, strays);
    .gitkeep is the one allowed."""
    root = Path(root)
    if not root.is_dir():
        return []
    return sorted(p.name for p in root.iterdir() if p.name.startswith(".") and p.name != ".gitkeep")


def refuse_leftovers(root: Path, names) -> None:
    """Raise before anything is written if a temporary directory of any requested set is left over."""
    for n in names:
        for suffix in ("new", "old"):
            if (Path(root) / f".{n}.{suffix}").exists():
                raise GenerationError(f"leftover {Path(root) / f'.{n}.{suffix}'} from an interrupted generation: "
                                      f"inspect it, remove it, and run again")


def tree_size(root: Path) -> int:
    return sum(p.stat().st_size for p in Path(root).rglob("*") if p.is_file())


# ----------------------------------------------------------------------------------------------- verify

def verify_files(files: dict[str, bytes]) -> list[str]:
    """The `sparse and sufficient` test on in-memory set files: write them to a temp dir and replay."""
    with tempfile.TemporaryDirectory(prefix="vec_verify_") as t:
        for rel, data in files.items():
            p = Path(t) / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(data)
        return replay_set(Path(t))


def replay_set(set_dir: Path) -> list[str]:
    """Re-run the model for every case against the set's own sparse images, through the layout, and compare
    every expected field (and the oracle line when there is one). A lookup that leaves the stored lines raises
    MissingLine and is reported. Returns the list of mismatches (empty = ok)."""
    hdr = json.loads((set_dir / "cases.json").read_text())
    params = Params(minimum_hit_groups=hdr["params"]["minimum_hit_groups"], t_max=hdr["params"]["t_max"])
    dbs: dict[str, SparseDb] = {}
    errs = []
    with patched_lookup():
        for case in hdr["cases"]:
            sdb = dbs.get(case["db"])
            if sdb is None:
                sdb = dbs[case["db"]] = SparseDb(set_dir / case["db"])
            try:
                mates = parse_fragment(case["fragment_hex"])
                if [len(m) for m in mates] != case["seq_lens"]:
                    errs.append(f"{case['id']}: seq_lens disagree with fragment_hex")
                    continue
                res = classify_fragment(sdb, mates, params)
                exp = expected_for(sdb.layout, res, case["paired"], case["expected"]["oracle_line"])
                line = output_line(sdb, case["record_id"], case["seq_lens"], res)
            except MissingLine as e:
                errs.append(f"{case['id']}: {e}")
                continue
            except KeyError as e:  # a taxonomy node the set does not store
                errs.append(f"{case['id']}: taxonomy node {e} is not stored in {case['db']}/taxonomy.hex")
                continue
            got = dict(exp)
            want = case["expected"]
            for k in sorted(want):
                if k == "oracle_line":
                    continue
                if got[k] != want[k]:
                    errs.append(f"{case['id']}: expected.{k} differs: stored {want[k]!r}, replay {got[k]!r}")
            if want["oracle_line"] is not None and line != want["oracle_line"]:
                errs.append(f"{case['id']}: oracle_line differs from the model's line {line!r}")
    return errs


# ------------------------------------------------------------------------------------------------ check

def read_manifest(d: Path) -> dict[str, str]:
    out = {}
    for line in (d / "MANIFEST.sha256").read_text().splitlines():
        s, _, p = line.partition("  ")
        out[p] = s
    return out


def check_set(set_dir: Path) -> tuple[list[str], dict]:
    """Committed files against the committed MANIFEST (drift by editing). Returns (drift lines, header)."""
    drift = []
    man = read_manifest(set_dir)
    on_disk = {str(p.relative_to(set_dir)): p for p in set_dir.rglob("*") if p.is_file()
               and p.name != "MANIFEST.sha256"}
    for rel in sorted(set(man) | set(on_disk)):
        if rel not in on_disk:
            drift.append(f"{set_dir.name}/{rel} (listed in MANIFEST.sha256, missing)")
        elif rel not in man:
            drift.append(f"{set_dir.name}/{rel} (not in MANIFEST.sha256)")
        elif sha256_bytes(on_disk[rel].read_bytes()) != man[rel]:
            drift.append(f"{set_dir.name}/{rel} (differs from its MANIFEST.sha256 line)")
    hdr = json.loads((set_dir / "cases.json").read_text()) if (set_dir / "cases.json").exists() else {}
    return drift, hdr

