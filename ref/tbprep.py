# SPDX-License-Identifier: Apache-2.0
"""Flatten one committed vector set (tb/vectors/<set>/) into the text files the SystemVerilog testbenches read
(kmer Gate 1 Task 1; docs/rtl.md §9.1). The input format is the docstring of ref/kmer/vecfmt.py; inputs are read
only through vecfmt (SparseDb, parse_fragment) and json.

    kmpy ref/tbprep.py <set_dir> <out_dir>          (make -C tb prep: every set into tb/gen/<set>/)

Written to <out_dir> (one token per field, single spaces, one record per line, "\\n" line ends):

  cases.txt     one line per case, in the set's order:
                  id db paired n_bytes frag_hex call_hex n_trace trace_hex... n_lookups (ch home cells)...
                paired 0|1; n_bytes, n_trace, n_lookups, ch, home, cells are DECIMAL; frag_hex, call_hex and each
                trace_hex are the cases.json strings unchanged: memory order, byte 0 first (call_hex 32 hex digits,
                read_index 0; each trace_hex 16 digits; the last is the END record, so n_trace >= 1). A testbench
                that wants the record as a little-endian word reverses the bytes ({<<8{x}}). The lookups are
                (channel, home cell, cells_probed) in the model's order, which is NOT part of the contract: match
                them as a per-fragment multiset (arch.md §10.4).
  <db>/csr.txt  "NAME value_hex" (16 hex digits) for C M MAH VMASK L1 L2 L3 S0 S1 S2 S3 NODE_COUNT, in that order:
                csr_values() below.
  <db>/parent.txt   "id parent" (8 hex digits each) for every node taxonomy.hex lists, in its order (node 0
                included; a "needed" db lists only the nodes its cases reach). A taxonomy with a root other than
                node 1, or more than one root, is refused (check_single_root; docs/rtl.md §7).
  <db>/img_c<c>.txt "local_line data512" (8 and 128 hex digits) for every stored line of channel c, ascending; the
                line's 64 bytes as one little-endian number, so byte 0 is bits [7:0] (cell j = bits [32j+31:32j]):
                $fscanf "%h %h" into a [25:0] and a [511:0] gives the memory word directly.
  MANIFEST.sha256   "<sha256>  <relative path>" for every file above, sorted by path.

Each file is replaced atomically (a temporary name, then os.replace) and only when its content changed, so a simulation
reading tb/gen/ while another task re-runs prep sees whole files. Nothing else in <out_dir> is touched (Task 2 writes
<out_dir>/stages/ beside these files).
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))  # python -I does not add the script's directory

from kmer import vecfmt  # noqa: E402

NODE_BITS = 18                     # km_pkg::NODE_BITS (ruling G1-3): the parent array's index width
LLINES_MAX = 1 << 26               # lines per channel: 4 GiB of 64 B lines (km_pkg::LLINE_W 26, arch.md §9)
# the scanner constants of the bitstream (km_pkg K, L, SEED, TOGGLE62; ruling G1-5): a database with others is refused
SCANNER = {"k": 35, "l": 31, "spaced_seed_mask_scanner": 0x3ffffffff3333333,
           "toggle_mask_scanner": 0x237e28c4271b5a2d}
CSR_NAMES = ("C", "M", "MAH", "VMASK", "L1", "L2", "L3", "S0", "S1", "S2", "S3", "NODE_COUNT")
_WIDTH = {"C": 32, "M": 64, "MAH": 64, "VMASK": 32, "L1": 28, "L2": 28, "L3": 28,
          "S0": 27, "S1": 27, "S2": 27, "S3": 27, "NODE_COUNT": NODE_BITS + 1}


def csr_values(opts: dict, layout: dict) -> dict[str, int]:
    """The engine CSR values of one database (docs/rtl.md §2.3), from its opts.json and layout.json as parsed dicts.
    The single source of these values for the testbenches and the Gate 2 loader. Barrett: M = floor((2^64-1)/C)
    (docs/rtl.md §4.2). Raises ValueError for a database the card cannot hold (a value wider than its register,
    more than 2^NODE_BITS taxonomy nodes, a slice over 2^26 lines, key_bits + value_bits != 32, scanner constants other
    than the bitstream's, a layout that disagrees with the options); the message names the field."""
    for f, want in SCANNER.items():
        got = opts[f] if isinstance(opts[f], int) else int(opts[f], 16)
        if got != want:
            raise ValueError(f"{f} = {got:#x}: the bitstream scans with {want:#x} only (km_pkg, ruling G1-5)")
    if opts["key_bits"] + opts["value_bits"] != 32:
        raise ValueError(f"key_bits + value_bits = {opts['key_bits']} + {opts['value_bits']}: only 32-bit cells "
                         f"(arch.md §4.2, docs/rtl.md D7)")
    c = opts["capacity"]
    if layout["capacity"] != c:
        raise ValueError(f"capacity: opts.json {c} != layout.json {layout['capacity']}")
    if not 1 <= c < 1 << 32:
        raise ValueError(f"capacity {c} is not in 1 .. 2^32 - 1")
    vb = opts["value_bits"]
    if not 1 <= vb <= 31:
        raise ValueError(f"value_bits {vb} is not in 1 .. 31")
    ch = layout["channels"]
    if [x["channel"] for x in ch] != [0, 1, 2, 3]:
        raise ValueError("layout.json: channels are not 0..3 in order")
    v = {
        "C": c,
        "M": (2**64 - 1) // c,
        "MAH": int(opts["minimum_acceptable_hash_value"], 16),
        "VMASK": (1 << vb) - 1,
        "L1": ch[1]["first_line"], "L2": ch[2]["first_line"], "L3": ch[3]["first_line"],
        "S0": ch[0]["line_count"], "S1": ch[1]["line_count"], "S2": ch[2]["line_count"], "S3": ch[3]["line_count"],
        "NODE_COUNT": opts["node_count"],
    }
    if v["NODE_COUNT"] > 1 << NODE_BITS:
        raise ValueError(f"NODE_COUNT {v['NODE_COUNT']} > 2^{NODE_BITS}: the parent array cannot hold it (G1-3)")
    for k in ("S0", "S1", "S2", "S3"):
        if v[k] > LLINES_MAX:
            raise ValueError(f"{k} = {v[k]} lines > 2^26: a channel holds 4 GiB (local_line is 26 bits)")
    for k in CSR_NAMES:
        if not 0 <= v[k] < 1 << _WIDTH[k]:
            raise ValueError(f"{k} = {v[k]} does not fit its {_WIDTH[k]}-bit register")
    return v


def check_single_root(parent: dict[int, int]) -> None:
    """Refuse a taxonomy that is not single-rooted (Gate 1 ruling T5-m3, docs/rtl.md §7): the vote is defined only
    for a tree whose one root (a node other than 0 whose parent is 0) is node 1, as in every Kraken taxonomy. A forest
    would make the LCA of tied paths with different roots undefined. `parent` maps node -> parent for the nodes listed
    (node 0 included; a "needed" taxonomy lists every ancestor of the nodes it names, so its roots are the tree's).
    Raises ValueError naming the roots."""
    roots = sorted(i for i, p in parent.items() if i != 0 and p == 0)
    if roots != [1]:
        raise ValueError(f"taxonomy roots {roots[:8]}{' ...' if len(roots) > 8 else ''}: the card's vote is defined "
                         f"only for a single-rooted taxonomy with root 1 (docs/rtl.md §7, ruling T5-m3)")


def _db_files(db_dir: Path) -> dict[str, bytes]:
    opts = json.loads((db_dir / "opts.json").read_text())
    lay = json.loads((db_dir / "layout.json").read_text())
    sdb = vecfmt.SparseDb(db_dir)          # validates the layout against the layout rule
    v = csr_values(opts, lay)
    check_single_root(sdb.taxonomy.parent)
    files = {"csr.txt": "".join(f"{k} {v[k]:016x}\n" for k in CSR_NAMES)}
    files["parent.txt"] = "".join(f"{i:08x} {p:08x}\n" for i, p in sdb.taxonomy.parent.items())
    for c, img in enumerate(sdb.images):
        files[f"img_c{c}.txt"] = "".join(f"{ln:08x} {int.from_bytes(img[ln], 'little'):0128x}\n"
                                          for ln in sorted(img))
    return {f"{db_dir.name}/{k}": t.encode() for k, t in files.items()}


def _case_line(case: dict) -> str:
    cid, db = case["id"], case["db"]
    if any(ch.isspace() for ch in cid + db):
        raise ValueError(f"case {cid!r}: white space in id or db")
    mates = vecfmt.parse_fragment(case["fragment_hex"])   # the reference parse: header, symbols, padding
    if [len(m) for m in mates] != case["seq_lens"]:
        raise ValueError(f"case {cid}: seq_lens disagree with fragment_hex")
    e = case["expected"]
    if len(e["lookups"]) != len(e["lookup_home"]):
        raise ValueError(f"case {cid}: lookups and lookup_home differ in length")
    f = [cid, db, str(int(case["paired"])), str(len(case["fragment_hex"]) // 2), case["fragment_hex"],
         e["call_hex"], str(len(e["trace_hex"])), *e["trace_hex"], str(len(e["lookups"]))]
    for (chn, _local, cells), home in zip(e["lookups"], e["lookup_home"]):
        f += [str(chn), str(home), str(cells)]
    return " ".join(f) + "\n"


def prep_set(set_dir: Path, out_dir: Path) -> int:
    """Write set_dir's flattened files into out_dir (created if missing). Returns the number of cases."""
    set_dir, out_dir = Path(set_dir), Path(out_dir)
    cases = json.loads((set_dir / "cases.json").read_text())["cases"]
    files = {"cases.txt": "".join(_case_line(c) for c in cases).encode()}
    for db in sorted({c["db"] for c in cases}):
        files.update(_db_files(set_dir / db))
    files["MANIFEST.sha256"] = vecfmt.manifest_text(files).encode()   # last: written after every file it lists
    for rel, data in files.items():
        _replace(out_dir / rel, data)
    return len(cases)


def _replace(p: Path, data: bytes) -> None:
    """Write p atomically: a reader (a simulation of another task, on another host over NFS) sees the old file or the
    new one, never a truncated one. An unchanged file is not rewritten."""
    if p.is_file() and p.read_bytes() == data:
        return
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(f".{p.name}.{os.uname().nodename}.{os.getpid()}.tmp")
    with open(tmp, "wb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, p)


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        print(__doc__.split("\n\n")[1], file=sys.stderr)
        return 2
    set_dir, out_dir = Path(argv[0]), Path(argv[1])
    n = prep_set(set_dir, out_dir)
    print(f"TBPREP {set_dir.name} {n} cases")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
