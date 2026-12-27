# SPDX-License-Identifier: Apache-2.0
"""Expected values for tb_km_hash and part 4 of tb_km_home (kmer Gate 1 Task 3; docs/rtl.md §4.1, §4.2, §9.2).

    kmpy ref/gen_home_tests.py <vectors_dir> <gen_dir> <out_dir>      e.g. tb/vectors tb/gen tb/gen/t3

writes into <out_dir> (git-ignored under tb/gen/):

  Line 1 of each file is the number of rows that follow (two numbers for home_rows.txt: boundary, stage), so the
  testbench can check that it read every row.
  hash_kat.txt   key hc                          known answers of cht.murmur_hash3 (fmix64): 0, 1, 2^63, 2^64 - 1,
                                                 and 12 more fixed keys; 16 hex digits each
  home_rows.txt  src C M VMASK L1 L2 L3 hc home keyfield channel local_line off
                 one row per check of km_home's whole output, every field hexadecimal:
                   src 0: a boundary home of a vector database's layout (L_c*16 - 1, L_c*16 for c = 1..3, and the
                          homes 0 and C - 1), each reached by three hc values (home, home + C, the largest
                          home + q*C below 2^64); expected channel / local line from layout.Layout.locate (the model)
                   src 1: every row of <gen_dir>/<set>/stages/home.txt (Task 2, ref/dump_stages.py: one per LOOKUP,
                          values from the model), with the CSR values of the case's database
                 The CSR values are tbprep.csr_values (the loader's). Rows of one database are contiguous.

Full-set check: every set's stages/home.txt must exist, hold exactly len(expected.lookups) rows for every case of
the set's cases.json (in case order) and no other case, and the sets must hold SET_CASES cases (702); anything else
exits 1 ("GEN_HOME_TESTS FAILED ..."), so a short or stale stage file never passes as a smaller set. Files are
replaced atomically. Prints "GEN_HOME_TESTS kat <n> boundary <n> stage <n> sets 5 cases 702".
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))  # python -I does not add the script's directory

import tbprep  # noqa: E402
from kmer import vecfmt  # noqa: E402
from kmer.cht import murmur_hash3  # noqa: E402

SETS = ("synth", "edge", "layout", "paired", "real")
SET_CASES = {"synth": 240, "edge": 70, "layout": 30, "paired": 62, "real": 300}     # 702 (tb/mk/fifo.mk)
M64 = (1 << 64) - 1
KAT_KEYS = (0, 1, 1 << 63, M64, 2, 3, 0x3FFFFFFFFFFFFFFF, 0x3FFFFFFFF3333333, 0x237E28C4271B5A2D,
            0xFF51AFD7ED558CCD, 0xC4CEB9FE1A85EC53, 0x8000000000000001, 0x00000000FFFFFFFF, 0xFFFFFFFF00000000,
            0x0123456789ABCDEF, 0xFEDCBA9876543210)
CSR_ROW = ("C", "M", "VMASK", "L1", "L2", "L3")


def csr_fields(v: dict) -> str:
    return " ".join(f"{v[k]:x}" for k in CSR_ROW)


def row(src: int, v: dict, hc: int, home: int, keyfield: int, ch: int, local: int, off: int) -> str:
    return f"{src} {csr_fields(v)} {hc:016x} {home:08x} {keyfield:08x} {ch:x} {local:07x} {off:x}"


def boundary_rows(sdb: vecfmt.SparseDb, v: dict) -> list[str]:
    c = v["C"]
    homes = {0, c - 1}
    for k in ("L1", "L2", "L3"):
        homes |= {v[k] * 16 - 1, v[k] * 16}
    out = []
    for home in sorted(h for h in homes if 0 <= h < c):
        ch, local = sdb.layout.locate(home)               # the model's channel and local line
        for hc in sorted({home, home + c, home + ((M64 - home) // c) * c}):
            if hc > M64 or hc % c != home:
                raise AssertionError(f"hc {hc:#x} does not reach home {home}")
            keyfield = (hc >> 32) & ~v["VMASK"] & 0xFFFFFFFF
            out.append(row(0, v, hc, home, keyfield, ch, local, home % 16))
    return out


def set_dbs(vec_dir: Path, s: str) -> tuple[dict, dict, dict]:
    """(case id -> db name, db name -> (SparseDb, csr values), case id -> number of lookups) of one committed set."""
    hdr = json.loads((vec_dir / s / "cases.json").read_text())
    case_db = {cs["id"]: cs["db"] for cs in hdr["cases"]}
    if len(case_db) != len(hdr["cases"]):
        raise ValueError(f"{s}: duplicate case ids")
    n_look = {cs["id"]: len(cs["expected"]["lookups"]) for cs in hdr["cases"]}
    dbs = {}
    for db in sorted(set(case_db.values())):
        d = vec_dir / s / db
        opts = json.loads((d / "opts.json").read_text())
        lay = json.loads((d / "layout.json").read_text())
        dbs[db] = (vecfmt.SparseDb(d), tbprep.csr_values(opts, lay))
    return case_db, dbs, n_look


def stage_rows(home_txt: Path, case_db: dict, dbs: dict, n_look: dict) -> list[str]:
    """home.txt rows (ref/dump_stages.py: '# ' header, then 'case hc home_cell keyfield channel local_line off'),
    grouped by database in first-appearance order (the TB drains its pipeline only when the CSR values change)."""
    lines = home_txt.read_text().splitlines()
    if not lines or not lines[0].startswith("# "):
        raise ValueError(f"{home_txt}: no header line")
    if lines[0].split()[1:] != ["case", "hc", "home_cell", "keyfield", "channel", "local_line", "off"]:
        raise ValueError(f"{home_txt}: unexpected columns {lines[0]!r}")
    by_db: dict[str, list[str]] = {}
    seen: dict[str, int] = {}
    for ln in lines[1:]:
        f = ln.split()
        if len(f) != 7:
            raise ValueError(f"{home_txt}: bad row {ln!r}")
        if f[0] not in case_db:
            raise ValueError(f"{home_txt}: case {f[0]!r} is not in cases.json")
        seen[f[0]] = seen.get(f[0], 0) + 1
        db = case_db[f[0]]
        hc, home, keyfield, ch, local, off = (int(x, 16) for x in f[1:])
        v = dbs[db][1]
        by_db.setdefault(db, []).append(row(1, v, hc, home, keyfield, ch, local, off))
    bad = {c: (seen.get(c, 0), n) for c, n in n_look.items() if seen.get(c, 0) != n}
    if bad:
        raise ValueError(f"{home_txt}: rows per case differ from cases.json lookups (got, expected): "
                         f"{dict(list(bad.items())[:5])} ({len(bad)} cases)")
    return [r for db in by_db for r in by_db[db]]


def write_atomic(path: Path, text: str) -> None:
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text)
    tmp.replace(path)


def main(argv: list[str]) -> int:
    if len(argv) != 3:
        print(__doc__.split("\n\n")[1], file=sys.stderr)
        return 2
    vec_dir, gen_dir, out_dir = (Path(a) for a in argv)
    out_dir.mkdir(parents=True, exist_ok=True)
    kat = [f"{k:016x} {murmur_hash3(k):016x}" for k in KAT_KEYS]
    bnd: list[str] = []
    stg: list[str] = []
    seen: set[str] = set()
    n_cases = 0
    for s in SETS:
        case_db, dbs, n_look = set_dbs(vec_dir, s)
        if len(case_db) != SET_CASES[s]:
            print(f"GEN_HOME_TESTS FAILED {s}: {len(case_db)} cases, expected {SET_CASES[s]}")
            return 1
        n_cases += len(case_db)
        for db, (sdb, v) in dbs.items():
            key = csr_fields(v)
            if key not in seen:                           # synth, layout and paired share one database
                seen.add(key)
                bnd += boundary_rows(sdb, v)
        ht = gen_dir / s / "stages" / "home.txt"
        if not ht.exists():
            print(f"GEN_HOME_TESTS FAILED {s}: {ht} does not exist (Task 2, ref/dump_stages.py)")
            return 1
        try:
            stg += stage_rows(ht, case_db, dbs, n_look)
        except ValueError as e:
            print(f"GEN_HOME_TESTS FAILED {s}: {e}")
            return 1
    write_atomic(out_dir / "hash_kat.txt", "\n".join([f"{len(kat)}"] + kat) + "\n")
    write_atomic(out_dir / "home_rows.txt", "\n".join([f"{len(bnd)} {len(stg)}"] + bnd + stg) + "\n")
    print(f"GEN_HOME_TESTS kat {len(kat)} boundary {len(bnd)} stage {len(stg)} sets {len(SETS)} cases {n_cases}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
