# SPDX-License-Identifier: Apache-2.0
"""Byte-for-byte proof of the model against the installed Kraken 2 (Task 3 Step 4).

  kmpy ref/compare_oracle.py --db D [--paired] --reads R1 [R2 ...] --evd DIR [--tag NAME] [--work DIR]

Runs the oracle through sw/oracle.sh run (the kraken2 wrapper, so --minimum-hit-groups is its default 2) with
--threads 1 and then --threads 8 (the two outputs must be identical: input order), runs the model's batch path on
the same files, and compares the model's output with the oracle's byte for byte. Prints
`MODEL == ORACLE (<n> lines, sha256 <...>)` and exits 0, or prints the first ten differing lines and exits 1.
Exits with sw/oracle.sh check's own code and message when it fails (3 = ORACLE ABSENT, 4 = kraken2 without a
classify binary). Exits 2, before running anything, when an output of the tag (<tag>.txt, <tag>.sha256,
<tag>.oracle_t*) already exists in DIR: evidence is never overwritten, a re-run takes a new --tag or --evd.
The oracle gets absolute --db and read paths and an explicit --minimum-hit-groups 2 (= Params()).

Exits 2 too when --work and --evd are the same directory or one contains the other.
Large outputs go to --work (default data/model_out/compare/<tag>, git-ignored); DIR receives <tag>.txt (command
lines, `date` timestamps, wall times, line counts, result, the first differences) and <tag>.sha256.
"""
from __future__ import annotations

import argparse
import glob
import os
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from kmer import batch  # noqa: E402
from kmer.classify import Params  # noqa: E402
from kmer.k2db import K2Db  # noqa: E402
from kmer.vecfmt import sha256_file  # noqa: E402

CORE = Path(__file__).resolve().parents[1]
ORACLE_SH = CORE / "sw" / "oracle.sh"


def now() -> str:
    return subprocess.run(["date", "-u", "+%Y-%m-%dT%H:%M:%SZ"], capture_output=True, text=True).stdout.strip()


def write_new(path: Path, text: str) -> None:
    """Evidence files are created, never replaced (mode "x" fails if the file exists)."""
    with open(path, "x") as f:
        f.write(text)




def first_differences(a: Path, b: Path, limit: int = 10) -> tuple[int, int, list[str]]:
    """Line counts of a and b and up to `limit` differing lines (1-based line number, both texts)."""
    la = a.read_bytes().split(b"\n")
    lb = b.read_bytes().split(b"\n")
    diffs = []
    for i in range(max(len(la), len(lb))):
        x = la[i] if i < len(la) else None
        y = lb[i] if i < len(lb) else None
        if x != y:
            diffs.append(f"line {i + 1}:\n  oracle: {x!r}\n  model:  {y!r}")
            if len(diffs) == limit:
                break
    count = lambda v: len(v) - (1 if v and v[-1] == b"" else 0)  # noqa: E731
    return count(la), count(lb), diffs


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--db", required=True)
    ap.add_argument("--paired", action="store_true")
    ap.add_argument("--reads", nargs="+", required=True)
    ap.add_argument("--evd", required=True)
    ap.add_argument("--tag", default=None)
    ap.add_argument("--work", default=None)
    ap.add_argument("--threads", nargs="+", type=int, default=[1, 8])
    a = ap.parse_args(argv)
    if a.paired and len(a.reads) % 2:
        ap.error("--paired requires an even number of files")
    # absolute paths: the wrapper resolves --db through kraken2lib::find_db (not read here), and the logged
    # commands then name the files unambiguously
    a.db = os.path.abspath(a.db)
    a.reads = [os.path.abspath(r) for r in a.reads]
    tag = a.tag or "_".join([Path(a.db).parent.name, Path(a.reads[0]).stem, "paired" if a.paired else "single"])
    evd = Path(a.evd)
    # evidence is never overwritten: any earlier output of this tag in --evd stops the run (exit 2) before
    # anything is run or written; a re-run takes a new --tag or a new --evd
    clash = [p for p in (evd / f"{tag}.txt", evd / f"{tag}.sha256") if p.exists()]
    clash += sorted(evd.glob(f"{glob.escape(tag)}.oracle_t*")) if evd.is_dir() else []
    if clash:
        print(f"REFUSED: {clash[0]} exists (evidence is never overwritten; use a new --tag or --evd)")
        return 2

    # --work holds working copies that are deleted and rewritten (out.unlink below); --evd holds evidence. They must not be the same
    # directory nor nested, or a working file could replace evidence: refused (exit 2) before anything runs
    work = Path(a.work) if a.work else CORE / "data" / "model_out" / "compare" / tag
    rw, re_ = work.resolve(), evd.resolve()
    if rw == re_ or rw in re_.parents or re_ in rw.parents:
        print(f"REFUSED: --work {work} and --evd {evd} are the same directory or one contains the other "
              "(working files would be deleted or rewritten among the evidence)")
        return 2

    chk = subprocess.run(["bash", str(ORACLE_SH), "check", "--files"], capture_output=True, text=True)
    if chk.returncode != 0:
        # 3 = ORACLE ABSENT, 4 = kraken2 found but no classify binary (sw/oracle.sh); passed through as is
        print((chk.stdout + chk.stderr).strip())
        return chk.returncode
    work.mkdir(parents=True, exist_ok=True)
    evd.mkdir(parents=True, exist_ok=True)
    log = [f"# compare_oracle {tag}", f"started {now()}", "oracle check:", chk.stdout.strip(), ""]

    outs = {}
    for t in a.threads:
        out = work / f"oracle_t{t}.txt"
        out.unlink(missing_ok=True)  # a working copy under --work, not evidence
        cmd = ["bash", str(ORACLE_SH), "run", "--", "--db", a.db, "--threads", str(t),
               "--minimum-hit-groups", str(Params().minimum_hit_groups), "--output", str(out)]
        cmd += (["--paired"] if a.paired else []) + a.reads
        log.append(f"oracle --threads {t}: {' '.join(cmd)}")
        log.append(f"  start {now()}")
        t0 = time.monotonic()
        p = subprocess.run(cmd, capture_output=True, text=True)
        wall = time.monotonic() - t0
        write_new(evd / f"{tag}.oracle_t{t}.stderr.txt", p.stderr)
        log.append(f"  end {now()} exit {p.returncode} wall_s {wall:.1f}")
        if p.returncode != 0:
            log.append("ORACLE FAILED (stderr kept)")
            write_new(evd / f"{tag}.txt", "\n".join(log) + "\n")
            print(f"ORACLE FAILED (--threads {t}, exit {p.returncode}); see {evd}/{tag}.oracle_t{t}.stderr.txt")
            return 1
        if not out.exists():
            # classify opens --output only when it has read a first block (classify.cc:642-644, 1068-1074):
            # an input with no record before the first failing kseq_read leaves no file; that is an empty output
            log.append("  no output file written (no block read): taken as empty")
            out.write_bytes(b"")
        outs[t] = out

    db = K2Db(a.db)
    model_out = work / "model.txt"
    log.append(f"model: batch.classify_file(db={a.db}, paths={a.reads}, Params(), paired={a.paired})")
    log.append(f"  start {now()}")
    t0 = time.monotonic()
    batch.classify_file(db, a.reads, Params(), model_out, paired=a.paired)
    log.append(f"  end {now()} wall_s {time.monotonic() - t0:.1f}")

    shas = {f"oracle_t{t}.txt": sha256_file(o) for t, o in outs.items()}
    shas["model.txt"] = sha256_file(model_out)
    write_new(evd / f"{tag}.sha256", "".join(f"{v}  {k}\n" for k, v in shas.items()))
    rc = 0
    ref_t = a.threads[0]
    for t in a.threads[1:]:
        if shas[f"oracle_t{t}.txt"] != shas[f"oracle_t{ref_t}.txt"]:
            log.append(f"ORACLE ORDER DIFFERS: --threads {ref_t} and --threads {t} outputs are not identical")
            rc = 1
    n_or, n_mo, diffs = first_differences(outs[ref_t], model_out)
    if not diffs:
        verdict = f"MODEL == ORACLE ({n_or} lines, sha256 {shas['model.txt']})"
    else:
        verdict = f"MODEL != ORACLE (oracle {n_or} lines, model {n_mo} lines); first differences:\n" + "\n".join(diffs)
        rc = 1
    log += ["", verdict, f"finished {now()}"]
    write_new(evd / f"{tag}.txt", "\n".join(log) + "\n")
    print(verdict)
    return rc


if __name__ == "__main__":
    sys.exit(main())
