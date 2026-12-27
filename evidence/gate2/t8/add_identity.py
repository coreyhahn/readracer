# SPDX-License-Identifier: Apache-2.0
"""Gate 2 Task 8, fix round 1 (review M2, M3): add the index and tool identity to the counts.json of the six cuts
generated on 2026-12-21, which recorded only hash.k2d. Nothing is reclassified; no other field and no other file changes.

  db_dir, taxo_k2d_sha256, opts_fields_sha256   from the index directory generate.sh names for the cut, hashed NOW. It is
        the index the run read: the run itself refused a change of size or mtime while it ran, and here hash.k2d,
        taxo.k2d and opts.k2d must have an mtime older than the cut's calls.bin and equal the pins of
        data/index_*/k2d.sha256, and hash.k2d's sha256 must equal the one the run recorded
  expect_cut_py_blob   the blob of ref/expect_cut.py at e738d92e, the clean HEAD that generate.log records
"""
import json
import os
import subprocess
import sys
from pathlib import Path

CORE = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(CORE / "ref"))
from kmer import vecfmt  # noqa: E402

GEN = "e738d92ef69fc1fb6608292295699ab75c3c6823"
assert f"HEAD {GEN}, dirty files under ref/: 0" in Path(__file__).with_name("generate.log").read_text()
BLOB = subprocess.run(["git", "-C", str(CORE), "rev-parse", f"{GEN}:./ref/expect_cut.py"], capture_output=True,
                      text=True, check=True).stdout.strip()
for d in sorted(p for p in (CORE / "data" / "expect").iterdir() if not p.name.startswith(".")):
    path = d / "counts.json"
    c = json.loads(path.read_text())
    index = CORE / "data" / ("index_small" if "_small_" in d.name else "index_main")
    db = index / "db"
    pins = dict(reversed(x.split()) for x in (index / "k2d.sha256").read_text().splitlines())
    for f in ("hash.k2d", "taxo.k2d", "opts.k2d"):
        assert vecfmt.file_sha256(db / f) == pins[f"./{f}"], (db, f)
        assert (db / f).stat().st_mtime_ns < (d / "calls.bin").stat().st_mtime_ns, (db, f)
    assert pins["./hash.k2d"] == c["hash_k2d_sha256"]
    new = {"db_dir": str(db.relative_to(CORE)), "taxo_k2d_sha256": pins["./taxo.k2d"],
           "opts_fields_sha256": vecfmt.opts_fields_digest(db / "opts.k2d"), "expect_cut_py_blob": BLOB}
    if "taxo_k2d_sha256" in c:
        assert {k: c[k] for k in new} == new
        print(f"{d.name}: already there, equal")
        continue
    text = json.dumps({**c, **new}, sort_keys=True, indent=1) + "\n"
    tmp = d / ".counts.json.new"
    tmp.write_text(text)
    os.replace(tmp, path)
    Path(__file__).with_name(f"{d.name}.counts.json").write_text(text)
    print(f"{d.name}: added {json.dumps(new)}")
