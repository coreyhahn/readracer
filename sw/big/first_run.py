# SPDX-License-Identifier: Apache-2.0
"""One whole run on a programmed card, from the files to the last output line, timed as one process: what a user waits for.

  cardctl exec pcie --project kmer --no-lock -- .venv-labhost/bin/python -I sw/big/first_run.py --fq1 F --fq2 F --db DIR --expect DIR \\
      --cache DIR --work DIR --out FILE.json [--trace] [--threads 32]

Inside the time: the start of Python, opening the card, the sha256 and the preparation of the index, the table's transfer with its registers,
km_host from start to exit, closing the card. The clock starts at this process's own start (/proc/self/stat) and stops when the card is closed.
A first run has an empty --cache; the second one with the same --cache is a later run. Not inside: programming the FPGA, the readback of
the table, and the comparison of every record with the expected values, which come after the clock and decide `valid`.
The card must be as km_session's last programming left it (its boot, its VERSION); --out has the sha256 of that bitstream. A stop signal ends
km_host first, then this process, as in km_session. Whatever happens, --out is written, and km_host's log, stamps and counters go beside it.
--db and the reads are used where they are: on tmpfs, or on a disk whose cache has been dropped."""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import signal
import sys
import time
from pathlib import Path

CORE = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(CORE / "sw"), str(CORE / "ref")]
import expect_cut  # noqa: E402
import km_card as K  # noqa: E402
import km_check as C  # noqa: E402
import km_load  # noqa: E402
import km_session as S  # noqa: E402
from kmer.k2db import K2Db  # noqa: E402


def since_start() -> float:
    """Seconds since this process was started, to a clock tick (10 ms)."""
    ticks = int(Path("/proc/self/stat").read_text().rsplit(")", 1)[1].split()[19])
    return time.clock_gettime(time.CLOCK_BOOTTIME) - ticks / os.sysconf("SC_CLK_TCK")


def judge(h, exp, files, trace) -> dict:
    counters = C.aggregate(h.per_batch)
    mm = C.check_calls(h.calls, exp) + (C.check_trace(h.trace, exp) if trace else C.Mismatches())
    bad = {"call": mm.total and f"{mm.total} records differ; {C.describe(mm[0])}",
           "status": "; ".join(C.check_status(h.status, h.kb_status)), **C.check_flags(h.calls, counters),
           "framing": "; ".join(C.check_framing(h.calls, h.trace, counters, exp.n)), "counts": "; ".join(C.check_counts(counters, exp)),
           "reader": h.reader != "fast" and f"km_host's reader was {h.reader}"}
    if trace and (got := K.sha256_file(files["out"])) != exp.counts["oracle_lines_sha256"]:
        bad["output"] = f"sha256 {got}"
    return {k: v for k, v in bad.items() if v}


def programmed(site, ident) -> str:
    """The sha256 of the bitstream on the card, by km_session's record of the last programming."""
    r = json.loads(site.programmed.read_text())
    if bad := [f"{k} is {ident[k]}, not {r[k]}" for k in ("boot_id", "version") if ident[k] != r[k]]:
        raise K.CardError(f"not the card as km_session programmed it on {r['utc']}: {'; '.join(bad)}")
    return r["sha256"]


def main(argv=None, site=None, started=since_start) -> int:
    """Stop signals only set a flag: run_host sees it, ends km_host and raises; elsewhere it is looked at between the steps."""
    site, got = site or S.Site(), []
    site.stop_requested = lambda: got[0] if got else None
    old = {s: signal.signal(s, lambda n, _f: got.append(signal.Signals(n).name)) for s in sorted(K.STOP_SIGNALS)}
    try:
        return run(argv, site, started)
    finally:
        for s, h in old.items():
            signal.signal(s, h)


def run(argv, site, started) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    for o in ("--fq1", "--fq2", "--db", "--expect", "--cache", "--work", "--out"):
        ap.add_argument(o, required=True, type=Path)
    ap.add_argument("--trace", action="store_true")
    ap.add_argument("--threads", type=int, default=32)
    ap.add_argument("--quiet-load", type=float, default=site.quiet_load)
    a = ap.parse_args(argv)
    site.quiet_load = a.quiet_load
    if a.out.exists() or a.work.exists():
        print(f"first_run: refused: {a.out} or {a.work} exists", file=sys.stderr)
        return 2
    a.work.mkdir(parents=True)
    try:
        doc = measure(a, site, started)
    except Exception as e:              # noqa: BLE001  no result, but a record of why
        doc = {"utc": S.utc(), "trace": a.trace, "valid": False, "failed": {"host": f"{type(e).__name__}: {e}"}}
    for f in ("km_host.log", "run.stamps", "run.counters"):
        if (a.work / f).is_file():
            shutil.copyfile(a.work / f, a.out.with_name(f"{a.out.stem}.{f}"))
    S.write_atomic(a.out, S.jdump(doc))
    print(f"FIRST_RUN {'OK' if doc['valid'] else 'FAIL ' + str(doc['failed'])[:600]} whole_s={doc.get('whole_s')} quiet={doc.get('quiet')}", flush=True)
    return int(not doc["valid"])


def measure(a, site, started) -> dict:
    def going():
        if why := site.stop_requested():
            raise S.Interrupted(why)
    cached, t = a.cache.is_dir() and any(a.cache.iterdir()), {"python": started()}
    load0, cursor = site.loadavg(), site.kernel_cursor()
    others0 = site.scan_agentctl(site.agentctl_status(), site.own_unit(), (os.getpid(),))
    outside = started() - t["python"]                       # the two looks at the host are this measurement's, not the user's
    card = site.open_card(None, None, None, print)
    try:
        ident = card.identify()
        sha = programmed(site, ident)
        if (v := card.wait_calib()) != 0xF:
            raise K.CardError(f"CALIB reads {v:#x}")
        card.recover()                                  # as km_session starts: rings empty, their pointers at 0
        t["open"] = started()
        rec = km_load.load_full(card, a.db, cache=km_load.PrepCache(a.cache))
        km_load.write_extid(K2Db(str(a.db)), a.work / "extid.bin")
        t["loaded"] = started()
        going()
        files = S.host_files(a.work, "run", a.trace)
        cmd = S.host_command(site, [a.fq1, a.fq2], a.db, a.work / "extid.bin", files, threads=a.threads, batch_frags=262144, trace=a.trace,
                             chunk=1 << 20)
        rc = site.run_host(cmd, card, a.work / "km_host.log")
        t["classified"] = started()
    finally:
        card.close()
    t["closed"] = started()
    going()
    load1 = site.loadavg()
    others1 = site.scan_agentctl(site.agentctl_status(), site.own_unit(), (os.getpid(),))
    doc = {"utc": S.utc(), "whole_s": t["closed"] - outside, "host_looks_s": outside, "at_s": t, "trace": a.trace, "first": not cached,
           "bitstream_sha256": sha, "version": f"{ident['version']:#010x}",
           "identity": rec.identity, "prepared": rec.prepared, "prepare_s": rec.prepare_s, "load_s": rec.load_s, "km_host_exit": rc,
           "loadavg": [load0, load1], "others": [others0, others1],
           "quiet": load0 <= site.quiet_load and others0 == others1 == "OTHERS=0", "nice": os.nice(0), "quiet_load": site.quiet_load, "threads": a.threads,
           "reads": [f.name for f in (a.fq1, a.fq2)]}
    print(f"whole run {doc['whole_s']:.2f} s; now checking", flush=True)
    if rc != 0:
        bad = {"host": f"km_host exit {rc}: " + (a.work / "km_host.log").read_text(errors="replace")[-500:]}
    else:
        h, exp = S.read_host(files, a.trace), expect_cut.load_expected(a.expect, db_dir=a.db)
        doc.update(pairs=exp.n, e2e_s=(h.t1_ns - h.t0_ns) / 1e9)
        bad = judge(h, exp, files, a.trace)
        card = site.open_card(None, None, None, print)
        try:
            if (v := card.wait_calib()) != 0xF:
                bad["calib"] = f"CALIB reads {v:#x} after the run"
            back = km_load.readback_full(card, rec)
        finally:
            card.close()
        doc["readback_s"] = back.read_s
        if not back.ok:
            bad["readback"] = S.Session.readback_text(back)
    if kernel := [x for x in site.kernel_lines(cursor) if re.search(S.KERNEL, x)]:
        bad["kernel"] = "; ".join(kernel[:5])
    doc.update(valid=not bad, failed=bad)
    return doc


if __name__ == "__main__":
    sys.exit(main())
