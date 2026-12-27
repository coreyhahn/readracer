# SPDX-License-Identifier: Apache-2.0
"""The index "ncbi22" of the vector set `real`: 22 public RefSeq genomes, built by the oracle's own kraken2-build, with the geometry of the
Standard-16 index (4,000,000,000 cells, 16 bits of key and of value, capped so that
about 14 % of the minimizers are kept), so that its addresses are those of a 16 GB index.

  kmpy ref/gen_ncbi_db.py [--src data/ncbi] [--out data/index_ncbi22] [--rebuild-check]

Inputs (sw/fetch_data.sh ncbi): the genomes listed in ref/ncbi22.tsv and NCBI's taxonomy dump of 2026-11-01, every sha256 checked here. No network. The
library is one FASTA file in the order of the list, so the build is deterministic (gen_synth_db.py, "The library is ONE file"). Needs 17 GB of
disk and of memory, twice with --rebuild-check (a second build of the same inputs, compared and removed). --out/db must not exist. Exit 3: no Kraken 2.

The table is nearly empty (22 genomes in 16 GB): it exercises the address arithmetic, not long probes. Those are in the sets synth, edge and layout."""
import argparse
import gzip
import hashlib
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))
import gen_synth_db as G  # noqa: E402
from kmer import k2db  # noqa: E402

TAXDUMP = "taxdmp_2026-11-01.zip"
TAXDUMP_SHA = "bca3df962e06e9d27bb94aa93d56ed2f0e2190dc32dbb03f4be6ad13153ecc02"
MAX_DB_SIZE, LOAD_FACTOR, TAXID_BITS = 16_000_000_000, 0.000833, 16


def genomes():
    """[(file name, taxon, sha256)] of ref/ncbi22.tsv, in library order."""
    rows = [ln.split("\t") for ln in (HERE / "ncbi22.tsv").read_text().splitlines() if not ln.startswith("#")]
    return [(f"{r[0]}_{r[1]}_genomic.fna.gz", int(r[2]), r[4]) for r in rows]


def pinned(path, sha):
    with open(path, "rb") as f:
        got = hashlib.file_digest(f, "sha256").hexdigest()
    if got != sha:
        sys.exit(f"{path}: sha256 {got}, expected {sha}")
    return path


def write_inputs(src, out):
    (out / "taxonomy").mkdir(parents=True)
    with zipfile.ZipFile(pinned(src / TAXDUMP, TAXDUMP_SHA)) as z:
        for f in ("nodes.dmp", "names.dmp"):
            with z.open(f) as a, open(out / "taxonomy" / f, "wb") as b:
                shutil.copyfileobj(a, b, 1 << 20)
    with open(out / "library.fna", "wb") as lib:
        for name, taxon, sha in genomes():
            for ln in gzip.open(pinned(src / "genomes" / name, sha)):
                lib.write(b">kraken:taxid|%d|%s" % (taxon, ln[1:]) if ln[:1] == b">" else ln)


def build(inputs, db, log):
    (db / "taxonomy").mkdir(parents=True)
    for f in ("nodes.dmp", "names.dmp"):
        shutil.copy2(inputs / "taxonomy" / f, db / "taxonomy" / f)
    args = G.build_commands(db.resolve(), (inputs / "library.fna").resolve(), MAX_DB_SIZE, LOAD_FACTOR)
    args[1][-1:-1] = ["--minimum-bits-for-taxid", str(TAXID_BITS)]
    for a in args:
        r = subprocess.run(["bash", str(G.ORACLE_SH), "build", "--", *a], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, env=G._clean_env())
        log.write("$ sw/oracle.sh build -- " + " ".join(a) + "\n" + r.stdout + f"[exit {r.returncode}]\n")
        if r.returncode:
            sys.exit(f"kraken2-build failed, see {log.name}")
    return G.k2d_sums(db)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--src", type=Path, default=G.CORE / "data" / "ncbi")
    ap.add_argument("--out", type=Path, default=G.CORE / "data" / "index_ncbi22")
    ap.add_argument("--rebuild-check", action="store_true")
    a = ap.parse_args()
    if a.out.exists():
        sys.exit(f"{a.out} exists: an index is never overwritten")
    code, msg = G.oracle_check()
    if code:
        print(msg); return code
    a.out.mkdir(parents=True)
    write_inputs(a.src, a.out / "inputs")
    with open(a.out / "build.log", "x") as log:
        sums = build(a.out / "inputs", a.out / "db", log)
        if a.rebuild_check:
            same, why = G.reproducible(a.out / "db", a.out / "db_rebuild", sums, build(a.out / "inputs", a.out / "db_rebuild", log))
            log.write(f"# second build: {'REPRODUCIBLE' if same else 'DIFFERENT: ' + why}\n")
            print("second build of the same inputs:", "REPRODUCIBLE" if same else why)
            if not same:
                return 1
            shutil.rmtree(a.out / "db_rebuild")
    shutil.rmtree(a.out / "db" / "taxonomy"); shutil.rmtree(a.out / "db" / "library"); shutil.rmtree(a.out / "inputs")
    for f, s in sums.items():
        print(s, f)
    db = k2db.K2Db(str(a.out / "db"))
    print(f"capacity {db.capacity}, value bits {db.value_bits}, minimum acceptable hash {db.minimum_acceptable_hash:#x}, {db.taxonomy.node_count} taxonomy nodes")
    return 0


if __name__ == "__main__":
    sys.exit(main())
