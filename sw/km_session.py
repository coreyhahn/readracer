#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
# Provenance: the session shape (identify, continuity of a card that is not reprogrammed, evidence written whole or not at
#   all) follows cores/hbm_sweep/sw/hs_run.py of this repository; the settle, quiet-host and heartbeat rules follow
#   sw/cpu_baseline.sh, whose agentctl parser is called, not copied.
"""The session driver (MEASUREMENT.md "Run protocol" steps 2-6 and "A run is invalid"). Run on labhost, in cores/kmer, inside
the card's checkout (KmCard refuses otherwise), with $HOME/lab/scripts in PATH:

  nice -n 19 cardctl exec pcie --project kmer --no-lock -- .venv-labhost/bin/python -I sw/km_session.py vectors \\
      --bit synth/out_build001/kmer.bit --expect-sha256 S --evd DIR

--no-lock, because this program takes the board lock itself (PLAN_GATE2 "Card sessions" 3) and must own it: under a lock
held by cardctl a ^C frees the lock while the session still drives the card. Started so, it refuses. No shell and no `uv run`
between cardctl and Python: cardctl passes a stop signal to its own child only, and a shell would end on it and leave the
session running unseen. (.venv-labhost is the environment `kmpy` of sw/env.sh makes and uses.)

Card sessions may be started outside `agentctl` (the owner, 2026-12-22); nothing here assumes either. The quiet-host rule is
cpu_baseline.sh's agent_scan (rulings K-26, K-31, K-32): a paused host counts when every agent slice is frozen, and a busy process
outside the slices counts as a competitor unless it is the session's own or on that script's standing list.

Refused before the card is touched: a --bit that its build directory's bitstream.sha256 does not list, a build directory with a
VOID* file or without a netlist gate record (netlist_gate.ok) that fits its files, and a km_host that `make -q` calls out of date. session.json has the sha256 of that record and of km_host and, for the record only, the card's
NUMA node and the session's CPU affinity, which km_host inherits.

  vectors   steps 3V-4V: the five committed sets, each database loaded sparse and read back, its cases run twice with
            TRACE on and off, the written lines read back after every run; then the directed fragments (directed.json)
  measure   steps 3M-4M: one main-table load, three passes of km_host per --config, one TRACE output pass of the first
            --config, the whole table read back after every pass. Needs a passed `vectors` session of the same bitstream
            beside --evd, --threads, and its own programming
  bringup   from small to large, so that a fault shows in the smallest step that has it; each step ends the session on a failure:
              1. identity, SCRATCH, clock, MIG calibration; the time of a register read and of a short pread (information only)
              2. LOOPBACK one way, KB_IN_WR = KB_IN_HEAD after every pwrite
              3. LOOPBACK both ways at the same time (no rate is given)
              4. per index: full load and four full readbacks
              5. one batch, TRACE on, of the first 256 fragments of the index's first --config, through km_card.run_batch
              6. one km_host run, TRACE off, one batch, of the same fragments
              7. every --config ten times and once with TRACE
            5 and 6 are judged like every pass (their rows: <config>_first256, pass "batch" and "host") and give no rate. Their
            expected values are stored beside the cut's, in <expected>_first256, and must be a prefix of the cut's
  rates     the host link through LOOPBACK at five chunk sizes, one transfer at a time and with writes and reads at the same
            time, then every --config three times, per index
  abort     70 ABORTs in five situations, each followed by a bit-exact batch

--bit names the build's kmer.bit: VERSION and checks.log (MIG_DQTERM) are read beside it. --no-program (bringup, rates,
abort) goes on with the card as the last session left it, if it is still that card. The rows of bringup, rates and abort
are labelled "bring-up" and are never quoted.

--batch-ramp N,N,... (bringup, rates, measure; default: none) is km_host's: the fragments of the first batches. One for all
passes of the session, and km_host's own record of it, of its transfer threads and of its FASTQ reader is in every row. A
pass that used the reader `exact` (slow, one thread) is checked like any other and gives no rate: its rate columns are
empty, and session.json lists it in no_rate.

--chunk 524288|1048576 (bringup, rates, measure; default 524288): the size of km_host's host-to-card transfers, one for all passes,
in every row; the transfer-stamp rule judges transfers of that size, and bringup's two loopbacks use it. rows/<pass>.counters.json
has the writer thread's time by phase and every card-to-host read (sw/host/ring.h).

--ring-cut on|off (bringup, rates, measure; default on): km_host ends a transfer at the input ring's end, or writes across it in two
pieces, as in every session until 2026-12-24. One for all passes, in every row.

--prep-cache use|verify|off (default use): the longest run and the sha256 of the slices of an index, kept from an earlier load of
the same files by the same code (km_load's docstring: what is checked). session.json says of each load where they came from.

Exit 0: no check failed. 1: a check failed; the session is void, its rows stay with valid = 0. 2: refused before the card
was touched; nothing was written to --evd.

--evd DIR (new or empty): session.json (kind, start and end readings, failed_checks, failures), session.log, runs.csv
(COLUMNS, MEASUREMENT "CSV schema"), rows/<run>_p<pass>.json (every raw counter, mismatches, derived values) with that
pass's heartbeat, stamps, counters, agentctl samples and km_host output. The first failed check ends the session, but a
missing oracle proof (`oracle`) does not: such a run is recorded and void.

Valid is what is shown, not what is left over: session.json and every row carry valid = 0 until the last act of the session,
which sets 1 only when every planned step ran (steps_planned = steps_done), every expected check ran as often as planned
(checks_run) and passed, every planned pass has a row with a good readback, and the end readings were made. A check that
could not run is a failed check. Any exception, SystemExit included, is a recorded failure. session.json is written last:
it, not runs.csv, says whether the session counts. A pass that ends in an exception has its row, with empty measured
columns. end_state is the card as the session leaves it, with a text for `cardctl release --left`.

The CALL records of a good pass equal expected/calls.bin byte for byte, so their sha256 is kept, not the records; a pass
with a mismatch keeps them (rows/<run>.calls.bin).

Engine rate: the rows here are stream passes. engine_seq_per_s and engine_bases_per_s belong to resident passes and stay
empty; eng_cyc, f_eng_hz, in_starve and out_stall are in every row, and the sidecar's engine_on_stream gives N and bases
over the summed ENG_CYC. Whether that becomes a quoted rate is the owner's open decision (PLAN_GATE2 O1).
"""
from __future__ import annotations

import argparse
import contextlib
import copy
import csv
import hashlib
import io
import itertools
import json
import os
import random
import re
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import traceback
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import NamedTuple

import numpy as np

_SW = Path(__file__).resolve().parent
GATES = _SW.parent / "synth" / "scripts" / "gates.sh"
CORE = _SW.parent
for _p in (str(_SW), str(CORE / "ref")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import expect_cut  # noqa: E402
import km_card as K  # noqa: E402
import km_check as C  # noqa: E402
import km_load  # noqa: E402
from kmer import batch, vecfmt  # noqa: E402
from kmer.classify import classify_fragment  # noqa: E402
from kmer.k2db import K2Db  # noqa: E402
from kmer.reads import pack4, read_fragments  # noqa: E402

CHECKS = ("call", "overrun", "malformed", "oversize", "status", "buffer", "aborted", "framing", "counts", "readback",
          "calib", "clock", "bitstream", "host", "dma", "oracle", "model", "layout", "resident", "output", "identity",
          "freeze", "kernel")
DEFERRED = ("dma", "resident")          # they judge resident passes, which do not exist (PLAN_GATE2 O1, G2-7)
RECORDED = ("oracle",)                  # voids the session without ending it
CARD_SAYS = ("status", "buffer")        # the card's own error bits: put on record before what follows from them

# The identities recorded with the model-versus-oracle proof and with the committed vector sets (MEASUREMENT)
MODEL_IDENTITY = "0fe48014b544be9d94cbeb983069966dfa16498019b8eff29610ffa94037c589"
LAYOUT_BLOB = "79d05ad03e85711e5b7e21d1327eafb8a50c2356"

VOTE_ENGINES, KCTX = 8, 64              # the build: NV 8; 64 probe contexts on each of the four channels
SETS = {"synth": ("db",), "edge": ("db_tiny", "db_capped"), "layout": ("db",), "paired": ("db",), "real": ("db",)}
CHUNK = C.STAMP_BYTES                   # the default; --chunk
CHUNKS = (CHUNK, 1 << 20)               # 1 MiB is half the input ring, the most km_host takes
CLOCK_TOL = 0.01
UPTIME_TOL_S = 1.0
HEARTBEAT_GAP_S = 1.0
N_CASES = 702                           # the committed vector cases (MEASUREMENT "Vector sets")
LOCK_FD_ENV = "KM_BOARD_LOCK_FD"    # board_lock.py INHERIT_FD_ENV: set under board_lock.py --exec

# What every pass must have judged, by kind of step. close_pass and conclude() hold a session to it.
BATCH_CHECKS = ("call", "overrun", "malformed", "oversize", "status", "buffer", "framing", "counts")
PASS_CHECKS = (*BATCH_CHECKS, "aborted", "readback", "calib", "host", "freeze")
STEP_CHECKS = {"step": (), "link": ("host",), "load": ("readback",), "vector": PASS_CHECKS, "host": (*PASS_CHECKS, "oracle"),
               "output": (*PASS_CHECKS, "oracle", "output"), "abort": BATCH_CHECKS}
SESSION_CHECKS = {"bitstream": 1, "model": 1, "layout": 1, "calib": 1, "clock": 2, "host": 1, "identity": 1, "kernel": 1}

ABORT_KINDS = ("random",) * 50 + ("input_cut",) * 5 + ("output_full",) * 5 + ("idle",) * 5 + ("host_killed",) * 5
# ABORT_TAIL = 0 after BUSY = 1 is right only if the batch's own tlast beat was taken or already held in u_mout when the ABORT
# came (rtl.md 2.5, step 3). u_mout is a km_skid: two beats. A CALL is 16 B, so at most two end in one 32 B beat (km_rec's
# 2-bit m_ncall). km_csr counts CALLS_OUT at u_mout's output and freezes it at the ABORT: then CALLS_OUT >= N - 4.
HELD_CALLS = 4
MAX_NATURAL_ENDS = 3                    # of the 50 random ABORTs: the batch must end within microseconds of the ABORT
MIN_RANDOM_BUSY = 40                    # of the 50 random cases must have met a running batch
# An ABORT that came after its batch shows nothing of the ABORT, and on a loaded host up to 6 % of the sessions of a correct
# card had more than ten. Such a case is drawn again. With three draws the chance is about 5e-9, and 2e-5 in the worst of
# 6,000 modelled sessions (evidence/gate2/t9/fix5_random_model.py, from the jitter measured on labhost at load 62).
RANDOM_DRAWS = 3
TIME_BASE_RUNS = 5                      # whole batches, every one judged; the random ABORTs fall into their median time
# A batch stands still when neither ring has moved for this long and over so many looks at them: a host that lost its CPU
# makes the time long, not the looks many, and finds on its next look what the card did meanwhile.
STALL_NS, STALL_LOOKS = 100_000_000, 200
RECOVERY_S = 1.0
STALL_GAP_S = 0.1                       # between the two readings of a batch that made no progress (Session.diagnose)
# km_host's own timeouts on the card; the one of its --escalate-cmd process says nothing of the card
HOST_STALL = re.compile(r"^km_host: error: timeout: (?!the --escalate-cmd)", re.M)
# After a pass with wrong records, which is the session's last: at most this many fragments are led back to a channel and a line
# (km_check.Locator), within this time. A single one takes up to 2 s: its reads are looked for from the start of the file.
LOCATE_MAX, LOCATE_S, LOCATE_STEP = 100, 20.0, 1000      # STEP: fragments read between two looks at the clock and the signal
KILL_BASES = 1000                       # the reads of the killed km_host, filled up with N
RAW_LIMIT = 64 << 20                    # B kept of a km_host exit 5's records: any whole batch of 262,144 short reads with
                                        # TRACE; those of a whole 8 M cut with TRACE are about 1 GB
CALLS_LIMIT = 160 << 20                 # B kept of a pass's CALL records when some are wrong: whole up to 10 M fragments
KILL_TRIES = 3                          # kills of km_host until one meets its first batch running
KERNEL = re.compile(r"xdma|BUG:|Oops|\bAER\b|PCIe Bus Error|Link Down")
CARD_PCI = Path("/sys/bus/pci/devices") / os.environ.get("KM_CARD_PCI", "0000:82:00.0")


def _c4(*names):
    return [f"{n}_c{c}" for n in names for c in range(4)]


COLUMNS = [
    "session_id", "run_id", "pass", "label", "host", "utc", "git",
    "card", "bitstream_sha256", "programmed_utc", "version_csr", "calib_before", "calib_after",
    "model_identity", "layout_py_blob", "f_aclk_hz", "f_eng_hz", "vote_engines", "lookups_in_flight",
    "index", "hash_k2d_sha256", *_c4("image_sha256"),
    "read_set", "cut", "reads_sha256", "paired", "mode", "trace", "fragments", "bases", "kmers", "hit_groups",
    *_c4("lookups", "lines", "other_lines"), "eng_cyc", "in_starve", "out_stall",
    *_c4("probe_ovr", "probe_hwm", "ar_stall", "inflight"), "batch_frags", "batches",
    "batch_ramp", "io_threads", "reader", "chunk", "ring_cut",
    "engine_seq_per_s", "engine_bases_per_s", "e2e_s", "e2e_seq_per_s", "e2e_bases_per_s", "host_threads",
    "loadavg_before", "loadavg_after", "agentctl_before", "agentctl_after", "quiet", "nice", "waited_s",
    "max_heartbeat_gap_s", "host_minus_engine_s", "max_stamp_gap_s", "median_stamp_gap_s",
    "boot_id", "uptime_start", "uptime_end", "go_count_start", "go_count_end", "session_start_utc",
    "resident_readback_ok", "output_ok", "kernel_lines",
    "escalated", "overrun", "malformed", "classified", "unclassified", "call_mismatches", "mismatch_channels",
    "load_s", "readback_s", "readback_ok", "comparable", "valid", "failed_checks"]


class Refused(Exception):
    """A precondition does not hold: exit 2, the card was not touched."""


class SessionStop(Exception):
    """A check failed (already recorded): the session goes to its end."""


class Interrupted(Exception):
    """A stop signal arrived; raised at the next place where the card is between two operations."""


class HostHung(RuntimeError):
    """The host tool did not exit after SIGTERM. It holds the lock's fd, so the lock is kept; it is not killed."""

    def __init__(self, msg, pid):
        super().__init__(msg)
        self.pid = pid


COTIJA_PAIRS = 133_229_485


class Config(NamedTuple):
    """One cut on one index."""
    name: str
    read_set: str
    cut: str
    fq: tuple                           # one file: single-end; two: paired
    index: str
    db: Path                            # the Kraken 2 database directory
    expected: Path                      # ref/expect_cut.py's output, with --trace
    proof: Path                         # committed; names the sha256 of the oracle's output on this cut and index
    index_label: str | None

    @property
    def paired(self):
        return len(self.fq) == 2


class Step(NamedTuple):
    """One planned step; kind is a key of STEP_CHECKS."""
    name: str
    kind: str = "step"


def pass_name(run, p, trace):
    return f"{run} pass {p} trace {int(trace)}"


def first_name(name, n):
    """The first n fragments of a cut: the run's name, and the folder of their expected values beside the cut's."""
    return f"{name}_first{n}"


def planned(command, cfgs=(), first=0) -> list[Step]:
    """Every step of a session, in order. first: fragments in the small steps of bringup."""
    def host(c, passes, output=False):
        return [Step(pass_name(c.name, p, 0), "host") for p in passes] + \
            [Step(pass_name(c.name, "output", 1), "output")] * output

    def by_index(steps):
        return [s for db in dict.fromkeys(c.db for c in cfgs)
                for s in (Step(f"load {db}", "load"), *steps([c for c in cfgs if c.db == db]))]
    if command == "vectors":
        return [s for name, dbs in SETS.items() for db in dbs for s in (
            Step(f"load {name}/{db}", "load"),
            *(Step(pass_name(f"vectors/{name}/{db}", p, t), "vector") for p in (1, 2) for t in (1, 0)))] + [Step("directed")]
    if command == "measure":
        return by_index(lambda cs: [s for c in cs for s in host(c, (1, 2, 3))] + host(cs[0], (), True))
    if command == "bringup":
        return [Step("access"), Step("loopback", "link"), Step("loopback both ways", "link")] + by_index(lambda cs: [
            *(Step(f"readback {i}", "load") for i in (1, 2, 3)),
            Step(pass_name(first_name(cs[0].name, first), "batch", 1), "vector"),
            Step(pass_name(first_name(cs[0].name, first), "host", 0), "host"),
            *(s for c in cs for s in host(c, range(1, 11), True))])
    if command == "rates":
        return [Step(f"link {how} {1 << k}") for how in ("one way", "both ways") for k in range(16, 21)] + by_index(
            lambda cs: [s for c in cs for s in host(c, (1, 2, 3))])
    return [Step("load synth/db", "load"), *(Step(f"abort {i} {k}", "abort") for i, k in enumerate(ABORT_KINDS)),
            Step("readback", "load")]


def expected_checks(command, plan) -> Counter:
    """How often each check must have run in a complete session."""
    n = Counter(SESSION_CHECKS)
    n.update(c for s in plan for c in STEP_CHECKS[s.kind])
    if command != "abort":
        n["aborted"] += 1
    return n


def vector_session_problem(path, sha, label) -> str | None:
    """Why the folder of this session.json is not a complete, passed vector-set session of the bitstream: its steps, rows,
    cases and check counts are looked at, not its flag."""
    try:
        d, plan = json.loads(path.read_text()), planned("vectors")
        if d["command"] != "vectors" or d["bitstream_sha256"] != sha:
            return "not a vectors session of this bitstream"
        names, passes = [s.name for s in plan], [s.name for s in plan if s.kind == "vector"]
        want = {"valid": 1, "closed": True, "label": label, "failed_checks": [], "failures": [], "steps_planned": names,
                "steps_done": names, "rows": len(passes), "cases": N_CASES}
        if bad := [k for k, v in want.items() if d[k] != v]:
            return f"{', '.join(bad)} not as in a passed session"
        if bad := [c for c, n in expected_checks("vectors", plan).items() if d["checks_run"].get(c, 0) < n]:
            return f"checks not run as often as planned: {', '.join(bad)}"
        with open(path.parent / "runs.csv", newline="") as f:
            rows = list(csv.DictReader(f))
        if [pass_name(r["run_id"], r["pass"], r["trace"]) for r in rows] != passes:
            return f"runs.csv has {len(rows)} rows, not the {len(passes)} planned ones"
        want = {"valid": "1", "failed_checks": "", "readback_ok": "1", "call_mismatches": "0", "bitstream_sha256": sha,
                "model_identity": MODEL_IDENTITY, "layout_py_blob": LAYOUT_BLOB}
        for r in rows:
            if bad := [k for k, v in want.items() if r[k] != v]:
                return f"the row {r['run_id']} pass {r['pass']} trace {r['trace']}: {', '.join(bad)}"
        if json.loads((path.parent / "directed.json").read_text())["ok"] is not True:
            return "directed.json is not ok"
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as e:
        return f"not readable as one: {type(e).__name__}: {e}"
    return None


def listed_problem(bit, sha) -> str | None:
    """Why this bitstream is not the one its build directory records: launch_build.sh and launch_rolls.sh write bitstream.sha256
    ("<sha256>  <path>", # comments) after the checks have passed. A file named VOID* withdraws the build."""
    if void := sorted(p.name for p in bit.parent.glob("VOID*")):
        return f"{bit.parent} is void: see {', '.join(void)}"
    path = bit.parent / "bitstream.sha256"
    try:
        lines = [ln.split(maxsplit=1) for ln in path.read_text().splitlines() if ln.strip() and not ln.startswith("#")]
    except OSError as e:
        return f"{path}: {e.strerror}"
    if not any(len(x) == 2 and x[0] == sha and Path(x[1].strip()).name == bit.name for x in lines):
        return f"{path} does not list {bit.name} with sha256 {sha}"
    return None


def netlist_gate_record(build_dir) -> dict:
    """The netlist gate's record of this build, for session.json: {path, sha256}. Refused unless the build is not VOID and its
    netlist_gate.ok fits its own files. The rule is synth/scripts/gates.sh's, by which the launchers release a bitstream; it is
    called, not copied, and anything but its exit 0 refuses (no script, no bash function, an unreadable file)."""
    p = subprocess.run(["bash", "-c", 'source "$1" && refuse_void "$2" && check_netlist_record "$2"', "_", str(GATES), str(build_dir)],
                       stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    if p.returncode:
        raise Refused(f"netlist gate: {p.stdout.strip() or f'the check ended with exit {p.returncode}'}: this bitstream must not be used")
    ok = Path(build_dir) / "netlist_gate.ok"
    return {"path": str(ok), "sha256": K.sha256_file(ok)}


def hide_url_hosts(text) -> str:
    """As cpu_baseline.sh's hide_url_hosts: no address of the lab goes into evidence."""
    return re.sub(r"://[^/\s]+", "://<host>", text)


def mig_problem(text) -> str | None:
    """What is wrong with mig_margins_by_serial.tcl's output: it must show four MIGs, each calibrated."""
    if "MIG_DONE" not in text:
        return "no MIG_DONE"
    part = re.split(r"^MIG (\S+)\s*$", text, flags=re.M)
    migs = dict(zip(part[1::2], part[2::2]))
    if len(migs) != K.NCH:
        return f"{len(migs)} MIGs, not {K.NCH}"
    for name, body in migs.items():
        fail = re.findall(r"^\s*CALIBRATION_FAIL\.STATUS\b.*?(\w+)\s*$", body, re.M)
        if not fail or set(fail) != {"FALSE"}:
            return f"{name}: CALIBRATION_FAIL.STATUS {' '.join(fail) or 'not reported'}"
        stages = re.findall(r"^\s*(CAL_STATUS\.\S+).*?(\w+)\s*$", body, re.M)
        bad = sorted({f"{n} {v}" for n, v in stages if v not in ("PASS", "SKIP")})
        if bad or not any(v == "PASS" for _n, v in stages):
            return f"{name}: {', '.join(bad) or 'no calibration stage reported'}"
    return None


def _configs():
    data, proof = CORE / "data", CORE / "evidence" / "gate0" / "model_vs_oracle"
    label = {"main": "main Standard-16 2026-10-22", "small": "small Viral 2026-10-22"}
    out = {}
    for rs, n, index, mode in (("hmp_mock", 8_000_000, "main", "paired"), ("zymo_mock", 1_000_000, "main", "paired"),
                               ("hmp_mock", 1_000_000, "main", "single"), ("zymo_mock", 1_000_000, "main", "single"),
                               ("hmp_mock", 1_000_000, "main", "paired"), ("hmp_mock", 1_000_000, "small", "paired"),
                               ("hmp_mock", 100_000, "main", "paired"), ("zymo_mock", 100_000, "main", "paired")):
        size = {8_000_000: "8M", 1_000_000: "1M", 100_000: "100k"}[n]
        reads = data / "subsets" if n == 100_000 else data / "reads" / rs
        tag = f"{rs}_{'8M_' if n == 8_000_000 else ''}{index}_{mode}"
        name = f"{rs}_{size}_{index}_{mode}"
        out[name] = Config(name, rs, f"first_{n}", tuple(reads / f"{rs}_{n}_{m}.fastq" for m in (1, 2)[:1 + (mode == "paired")]),
                           index, data / f"index_{index}" / "db", data / "expect" / name,
                           # the first 100,000 lines of the 1 M outputs: their sha256 are in the README's table
                           proof / "README.md" if n == 100_000 else proof / "step4_2026-11-27" / f"{tag}.sha256", label[index])
    # a whole real sample (MEASUREMENT.md, "A whole sample"): SRR2081070, all pairs; it is in no default list
    name = "cotija_full_main_paired"
    out[name] = Config(name, "cotija", f"all_{COTIJA_PAIRS}", tuple(data / "reads" / "cotija" / f"cotija_{COTIJA_PAIRS}_{m}.fastq" for m in (1, 2)), "main",
                       data / "index_main" / "db", data / "expect" / name, CORE / "evidence" / "gate3" / "sample" / "oracle" / f"{name}.sha256", label["main"])
    return out


# ------------------------------------------------------------------------------------------------ the host's side

class Site:
    """Everything a session needs beside the card and the model: host tools, clocks, logs. The tests replace parts."""
    label = "silicon"
    backend = "xdma:/dev/xdma0"
    km_host = CORE / "sw" / "host" / "build" / "km_host"
    vectors = CORE / "tb" / "vectors"
    baselines = CORE / "evidence"       # every read_cuts.sha256 below it is a CPU baseline's
    lab = Path.home() / "lab" / "scripts"
    settle_s, settle_poll_s, settle_cap_s, quiet_load = 60, 5, 600, 4.0
    host_timeout_s, host_grace_s = 3600.0, 60.0
    reserve_bytes = 8 << 30             # memory left to everything else
    link_bytes = 64 << 20               # `rates`: per chunk size and direction
    first_pairs = 256                   # `bringup`: fragments of its small steps
    kill_copies = 1092                  # of the 240 synth reads, for the km_host that is killed: 262,080 fragments, 132 MB
    measure_default = ("hmp_mock_8M_main_paired", "zymo_mock_1M_main_paired", "hmp_mock_1M_main_single",
                       "zymo_mock_1M_main_single")
    bringup_default = ("hmp_mock_100k_main_paired", "zymo_mock_100k_main_paired")
    rates_default = ("hmp_mock_1M_small_paired", "hmp_mock_1M_main_paired", "zymo_mock_1M_main_paired",
                     "hmp_mock_1M_main_single", "zymo_mock_1M_main_single")

    def __init__(self):
        self.shm = Path("/dev/shm")
        self.programmed = CORE / "data" / "programmed.json"    # the last programming, for --no-program
        self.prep_cache = CORE / "data" / "prep_cache"         # km_load.PrepCache, git-ignored
        self.evidence = CORE / "evidence" / "gate2"
        self.configs = _configs()
        self.rng = random.Random()
        self.heartbeat_pid = None
        self.stop_requested = lambda: None      # the session puts its flag here: the name of the signal that arrived

    def need_checkout(self):
        """KmCard's own check, made before 16 GB are copied. Opening the card makes it again."""
        K.KmCard._need_checkout()

    def open_card(self, bit, sha, program_log, log):
        return K.KmCard(bit=bit, expect_sha256=sha, program_log=program_log, log=log)

    def host_problem(self) -> str | None:
        """Why km_host is not the build of its sources, by `make -q` in sw/host, which builds nothing."""
        d = self.km_host.parent.parent
        target = self.km_host.relative_to(d)
        if not self.km_host.is_file():
            return f"no {self.km_host}: make -C {d}"
        p = subprocess.run(["make", "-q", "-C", str(d), str(target)], capture_output=True, text=True)
        if p.returncode == 1:
            return f"{self.km_host} is out of date: make -C {d}"
        return f"make -q -C {d} {target}: exit {p.returncode}: {p.stderr.strip()[:300]}" if p.returncode else None

    def card_numa_node(self) -> int | None:
        try:
            return int((CARD_PCI / "numa_node").read_text())
        except (OSError, ValueError):
            return None

    # -- children ----------------------------------------------------------------------------------------------
    def run_host(self, cmd, card, log, stop=None) -> int:
        """cmd as a child that inherits the board lock; its exit status. stop(), polled, ends it with SIGTERM. Whatever
        happens here, the child is gone on return, or HostHung is raised and the lock stays taken."""
        card._keep_lock, p = True, None     # as km_card does around program_fpga.sh: never released under a live child
        try:
            with open(log, "ab") as lf:
                try:                        # our signal handlers only set a flag: none can lose the child in here
                    p = subprocess.Popen([str(x) for x in cmd], env=card.lock.child_env(), pass_fds=card.lock.pass_fds(),
                                         stdin=subprocess.DEVNULL, stdout=lf, stderr=subprocess.STDOUT,
                                         start_new_session=True)
                except OSError as e:
                    raise K.CardError(f"{cmd[0]} did not start: {e}") from e
            t_end = time.monotonic() + self.host_timeout_s
            while time.monotonic() < t_end:
                try:
                    return p.wait(0.0002 if stop else 1.0)
                except subprocess.TimeoutExpired:
                    if self.stop_requested():
                        self._end(p, cmd)
                        raise Interrupted(self.stop_requested()) from None
                    if stop and stop():
                        break
            self._end(p, cmd)
            if not stop:
                raise K.CardError(f"{Path(cmd[0]).name} ran for more than {self.host_timeout_s:.0f} s and was stopped")
            return p.returncode
        finally:
            if p is not None and p.poll() is None:
                self._end(p, cmd)
            card._keep_lock = False

    def _end(self, p, cmd):
        with contextlib.suppress(ProcessLookupError):
            os.killpg(p.pid, signal.SIGTERM)
        try:
            p.wait(self.host_grace_s)
        except subprocess.TimeoutExpired:
            raise HostHung(f"{Path(cmd[0]).name} pid {p.pid} did not exit within {self.host_grace_s:.0f} s of SIGTERM: "
                           "lock kept, it was not killed; see the kernel log", p.pid) from None

    def mig_readback(self, ltx, card, log) -> str | None:
        """The MIG calibration over JTAG, read-only (hbm_sweep's script, the PCIe card's serial). -> what went wrong."""
        tcl = CORE / "tools" / "mig_margins_by_serial.tcl"
        if not ltx.is_file():
            return f"no probes file {ltx}"
        ltx = ltx.resolve()                 # Vivado runs in cwd, not here
        cwd = tempfile.mkdtemp(prefix="km_mig.", dir=self.shm)
        try:
            rc = self.run_host(["bash", "-c", 'cd "$1" && source "${VIVADO_SETTINGS:-/opt/Xilinx/Vivado/2024.2/settings64.sh}" && '
                                'exec vivado -mode batch -nojournal -nolog -source "$2" -tclargs "$3" "${KM_JTAG_SERIAL:?set it to the JTAG serial of your card}"',
                                "mig", cwd, tcl, ltx], card, log)
        finally:
            shutil.rmtree(cwd, ignore_errors=True)
        why = f"exit {rc}" if rc else mig_problem(log.read_text(errors="replace"))
        return why and f"{why}; see {log}"

    def reader_of(self, card):
        """A second handle on the card for reads in one thread while `card` writes in another: the same descriptors and
        registers, its own page-aligned buffer (KmCard has one for both directions). The caller closes that buffer."""
        r = copy.copy(card)
        r._map_bounce()
        return r

    # -- the quiet-host rule -----------------------------------------------------------------------------------
    def sleep(self, s):
        t_end = time.monotonic() + s
        while (left := t_end - time.monotonic()) > 0 and not self.stop_requested():
            time.sleep(min(left, 0.5))

    def monotonic(self) -> float:
        return time.monotonic()

    def mem_available(self) -> int:
        return int(re.search(r"^MemAvailable:\s+(\d+) kB", Path("/proc/meminfo").read_text(), re.M)[1]) << 10

    def loadavg(self) -> float:
        return float(Path("/proc/loadavg").read_text().split()[0])

    def agentctl_status(self) -> str:
        try:
            p = subprocess.run([str(self.lab / "agentctl"), "status", socket.gethostname().split(".")[0]],
                               capture_output=True, text=True, timeout=30)
            return p.stdout + p.stderr + (f"(agentctl status failed: rc={p.returncode})\n" if p.returncode else "")
        except (OSError, subprocess.SubprocessError) as e:
            return f"(agentctl status failed: {e})\n"

    def own_unit(self) -> str:
        """This process's agentctl scope, as cpu_baseline.sh finds its own."""
        for ln in Path("/proc/self/cgroup").read_text().splitlines():
            parts = ln.split("/")
            if ln.startswith("0::") and any(x.startswith("agents") for x in parts):
                return next((x for x in reversed(parts) if x.endswith(".scope")), "")
        return ""

    def scan_agentctl(self, text, own, pids=()) -> str:
        """OTHERS=<n> or UNPARSEABLE, by cpu_baseline.sh's agent_scan; anything unexpected is UNPARSEABLE. own and pids: this
        session's scope and processes."""
        with tempfile.NamedTemporaryFile("w", dir=self.shm, prefix="km_agentctl.") as f:
            f.write(text)
            f.flush()
            p = subprocess.run(["bash", str(_SW / "cpu_baseline.sh"), "--parse-agentctl-status", f.name, own,
                                " ".join(map(str, pids))], capture_output=True, text=True)
        out = p.stdout.strip()
        return out if p.returncode == 0 and re.fullmatch(r"OTHERS=\d+", out) else "UNPARSEABLE"

    # -- logs ----------------------------------------------------------------------------------------------------
    def kernel_cursor(self) -> str:
        m = re.search(r"^-- cursor: (\S+)", self._out(["journalctl", "-k", "-n", "0", "--show-cursor"]), re.M)
        if not m:
            raise K.CardError("journalctl gives no cursor: the kernel log cannot be watched")
        return m[1]

    def kernel_lines(self, cursor) -> list[str]:
        return self._out(["journalctl", "-k", "--no-pager", "-o", "short-iso", f"--after-cursor={cursor}"]).splitlines()

    def card_history(self) -> list[str]:
        return self._out([str(self.lab / "cardctl"), "history", "pcie", "-n", "1000000"]).splitlines()

    @staticmethod
    def _out(cmd) -> str:
        try:
            p = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
        except (OSError, subprocess.SubprocessError) as e:
            raise K.CardError(f"{cmd[0]}: {e}") from None
        if p.returncode:
            raise K.CardError(f"{' '.join(cmd[:2])}: exit {p.returncode}: {p.stderr.strip()[:300]}")
        return p.stdout

    def committed(self, path) -> bool:
        """In git and unchanged since."""
        def git(*a):
            return subprocess.run(["git", "-C", str(CORE), *a, "--", str(path)], capture_output=True, text=True)
        return git("ls-files", "--error-unmatch").returncode == 0 and git("diff", "--quiet", "HEAD").returncode == 0


_SAMPLER = ("import os,sys,time\np=os.getppid()\nf=open(sys.argv[1],'w',buffering=1)\n"
            "while os.getppid()==p:\n f.write('%d\\n'%time.monotonic_ns())\n time.sleep(0.1)\n")


class Heartbeat:
    """CLOCK_MONOTONIC every 100 ms from a process in this scope into a file on tmpfs (check `freeze`)."""

    def __init__(self, path):
        self.path = path
        self.p = subprocess.Popen([sys.executable, "-I", "-S", "-c", _SAMPLER, str(path)], stdin=subprocess.DEVNULL,
                                  start_new_session=True)
        self._wait(1)

    @property
    def pid(self):
        return self.p.pid

    def stamps(self) -> list[int]:
        text = self.path.read_text() if self.path.exists() else ""
        return [int(x) for x in text[:text.rfind("\n") + 1].split()]

    def _wait(self, after_ns):
        t_end = time.monotonic() + 5
        while time.monotonic() < t_end:
            s = self.stamps()
            if s and s[-1] >= after_ns:
                return
            time.sleep(0.02)

    def window(self, t0, t1) -> tuple[list[int], float]:
        """The stamps from the last one before t0 to the first one after t1, and the largest gap in seconds, a missing
        stamp at either end counting from t0 or up to now."""
        self._wait(t1)
        s = self.stamps()
        lo = max((i for i, x in enumerate(s) if x <= t0), default=0)
        hi = next((i for i, x in enumerate(s) if x >= t1), len(s) - 1)
        w = s[lo:hi + 1]
        ends = ([] if w and w[0] <= t0 else [t0]) + w + ([] if w and w[-1] >= t1 else [time.monotonic_ns()])
        return w, max(b - a for a, b in zip(ends, ends[1:])) / 1e9

    def stop(self):
        self.p.terminate()
        self.p.wait()


# ------------------------------------------------------------------------------------------------ km_host

def host_files(d, name, trace):
    return {"out": d / f"{name}.txt" if trace else Path("/dev/null"), "calls": d / f"{name}.calls",
            "stamps": d / f"{name}.stamps", "counters": d / f"{name}.counters"}


def pass_bytes(counts, trace_bytes) -> int:
    """What an output pass writes, at most: the TRACE records, the CALL records, and the lines, whose five columns were shorter
    than the TRACE part and 64 B a fragment on every cut so far."""
    return 2 * trace_bytes + (64 + C.CALL) * counts["n"]


def pass_memory(counts, trace_bytes) -> int:
    """What the comparison of an output pass holds beside the files: the records, the expected CALL records and the arrays that compare
    them. Measured: 37 GB resident, 11 of them the mapped expected TRACE, for 104 M pairs with 11.2 GB of TRACE. km_host needs less."""
    return trace_bytes * 5 // 2 + 3 * C.CALL * counts["n"]


def ramp_of(text) -> tuple[int, ...]:
    """--batch-ramp, by km_host's own rule: numbers from 1, of nine digits at most, separated by commas."""
    if not re.fullmatch(r"[0-9]{1,9}(,[0-9]{1,9})*", text) or 0 in (r := tuple(map(int, text.split(",")))):
        raise argparse.ArgumentTypeError(f"{text!r}: numbers from 1, separated by commas")
    return r


def host_command(site, fq, db, extid, files, *, threads, batch_frags, trace, ramp=(), chunk=CHUNK, cut=True):
    """db None: no model behind the tool (a run that will not finish)."""
    cmd = [site.km_host, "classify"]
    for i, f in enumerate(fq):
        cmd += [f"--fq{i + 1}", f]
    cmd += ["--extid", extid, "--threads", threads, "--batch-frags", batch_frags, "--chunk", chunk, "--ring-cut", int(cut)]
    if ramp:
        cmd += ["--batch-ramp", ",".join(map(str, ramp))]
    if trace:
        cmd.append("--trace")
    for k, f in files.items():
        cmd += [f"--{k}", f]
    if db is not None:
        cmd += ["--escalate-cmd", f"exec {sys.executable} -I {_SW / 'km_escalate.py'} --db {db}"]
    return [str(x) for x in (*cmd, "--backend", site.backend)]


def read_host(files, trace):
    """The files of a km_host run that completed."""
    st, co = (json.loads(files[k].read_text()) for k in ("stamps", "counters"))
    b = co["batches"]
    status = kb = 0
    for x in b:                         # a missing value is an error, not a 0
        status, kb = status | x["status"], kb | x["kb_status"]
    return SimpleNamespace(calls=files["calls"].read_bytes(), batches=b, status=status, kb_status=kb,
                           trace=Path(f"{files['calls']}.trace").read_bytes() if trace else None,
                           per_batch=[C.host_counters(x) for x in b], t0_ns=st["t0_ns"], t1_ns=st["t1_ns"],
                           threads=st["threads"], batch_frags=st["batch_frags"], batch_ramp=st["batch_ramp"],
                           io_threads=st["io_threads"], reader=st["reader"], transfers=st["transfers"],
                           chunk=st["chunk"], ring_cut=st["ring_cut"], pwrites=co["writer"]["pwrites"], written=len(co["writer"]["chunks"]), largest_c2h_read=co["reads"]["largest"], stamps=st)


# ------------------------------------------------------------------------------------------------ files

def utc():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def write_atomic(path, data):
    """path appears whole or stays as it was, and nothing is left beside it."""
    tmp = path.with_name(f".{path.name}.tmp{os.getpid()}")
    try:
        with open(tmp, "wb") as f:
            f.write(data if isinstance(data, bytes) else data.encode())
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            tmp.unlink()
        raise


def jdump(o):
    return json.dumps(o, indent=1, default=str) + "\n"


def copy_hashed(src, dst) -> str:
    """Plain read and write: copy_file_range can hang on this NFS mount (synth/scripts/gates.sh)."""
    h = hashlib.sha256()
    with open(src, "rb") as f, open(dst, "wb") as g:
        while b := f.read(16 << 20):
            h.update(b)
            g.write(b)
    return h.hexdigest()


def copy_part(src, dst, first, n):
    """Bytes [first, first + n) of src as dst, which appears whole or not at all -> (sha256 of src, of dst, bytes in dst)."""
    whole, part, at = hashlib.sha256(), hashlib.sha256(), 0
    tmp, wrote = dst.with_name(f".{dst.name}.tmp{os.getpid()}"), 0
    try:
        with open(src, "rb") as f, open(tmp, "wb") as g:
            while b := f.read(16 << 20):
                whole.update(b)
                b, at = b[max(0, first - at):max(0, first + n - at)], at + len(b)
                part.update(b)
                wrote += g.write(b)
            g.flush()
            os.fsync(g.fileno())
        os.replace(tmp, dst)
    except BaseException:
        with contextlib.suppress(OSError):
            tmp.unlink()
        raise
    return whole.hexdigest(), part.hexdigest(), wrote


def host_exit(rc, text) -> tuple[str, str]:
    """The check that a km_host run without output fails, and why. Exit 5 is "km_host: records: CHECK: ..." (its USAGE), CHECK
    framing or call; every other code, or a message that is not that one, is `host`."""
    m = re.findall(r"^km_host: records: ((framing|call): .*)$", text, re.M) if rc == 5 else []
    return (m[-1][1], f"km_host exit 5: {m[-1][0]}") if m else ("host", f"km_host exit {rc}: {text[-500:]}")


def told_bits(text) -> tuple[dict[str, str], str]:
    """({check: why}, the lines that could not be read) of what a km_host that ended early says, after its message, of the error
    bits that its complete batches left: the next GO has cleared those of STATUS on the card. text: its whole output. A name that
    is not known here counts too."""
    out, odd = {}, []
    for line in re.findall(r"km_host: the card's error bits.*", text):
        m = re.fullmatch(r"km_host: the card's error bits in the (\d+) complete batches: (.*)", line)
        items = [re.fullmatch(r"(KB_)?STATUS\.\w+ first in batch \d+", x) for x in m[2].split(", ")] if m else [None]
        if None in items:
            odd.append(line)
            continue
        for c, kb in (("status", None), ("buffer", "KB_")):
            if mine := [x[0] for x in items if x[1] == kb]:
                also(out, c, f"km_host, of its {m[1]} complete batches: {', '.join(mine)}")
    return out, "; ".join(odd)


def also(bad, check, why):
    """One more reason for a check, beside those it has."""
    bad[check] = "; ".join(filter(None, (bad.get(check), why)))


def bit_errors(status, buf) -> dict[str, str]:
    """{check: the error bits that are set} of STATUS and KB_STATUS, raw or decoded; empty if none is."""
    st = C.check_status(status, buf)
    out = {c: ", ".join(x for x in st if x.startswith(p)) for c, p in (("status", "STATUS."), ("buffer", "KB_STATUS."))}
    return {c: why for c, why in out.items() if why}


def card_errors(counters) -> dict[str, str]:
    """{check: why} for the errors that km_host's --counters file reports: what makes it exit with 4."""
    bits = counters["error_bits"]       # STATUS below, KB_STATUS above
    return {**bit_errors(bits & 0xFFFF, bits >> 16), **{c: f"{counters[k]} records with {k.upper()}" for c, k in (
        ("overrun", "probe_overrun"), ("malformed", "malformed"), ("oversize", "oversize")) if counters[k]}}


class Places:
    """What km_check.describe() asks for the place of a pass's wrong records. Reads nothing itself: Session.locate() fills in
    `found`, and until then `why` says that it has not."""

    def __init__(self, trace_mismatches):
        self.locator = C.Locator(None, trace_mismatches)        # knows the reasons that need no file
        self.wrong, self.found, self.why = self.locator.wrong or {}, {}, "locating had not run when this was written"

    def of(self, frag):
        if frag not in self.wrong:
            return self.locator.of(frag)
        return self.found.get(frag) or C.Place(why=self.why)


def live64(card, off) -> int:
    """A 64-bit counter while it moves: HI, LO, HI until both HI agree. A dead card gives all ones at once."""
    hi = card.rd(off + 4)
    for _ in range(3):
        lo, again = card.rd(off), card.rd(off + 4)
        if hi == again:
            break
        hi = again
    return hi << 32 | lo


def read_stalled(card, into) -> bool:
    """One reading of a batch that stands still, into `into` as it comes in -> does the card answer? K.CardError if a read
    fails. Reads only."""
    into["t_ns"] = card.monotonic_ns()
    if card.rd(K.CSR_MAGIC) != K.KM_MAGIC:
        return False
    into["STATUS"] = card.status()["raw"]
    buf = card.buf_status()
    into.update(KB_STATUS=buf.pop("raw"), **{k: v for k, v in buf.items() if k not in K.KBUF_STATUS_BITS})
    into.update({n: live64(card, K.COUNTERS64[n]) for n in ("ENG_CYC", "IN_STARVE", "OUT_STALL")})
    into.update({n: card.rd(K.COUNTERS32[n]) for n in ("FRAGS_IN", "CALLS_OUT")})
    into.update({n: [live64(card, o + 8 * c) for c in range(K.NCH)] for n, o in K.CHAN_COUNTERS64.items()})
    into["PROBE_OVR"] = [card.rd(K.CSR_PROBE_OVR0 + 4 * c) for c in range(K.NCH)]
    return card.rd(K.CSR_MAGIC) == K.KM_MAGIC


def what_moved(a, b) -> str:
    """Two readings of a batch that stands still -> what that says of the cause (rtl.md 2.3). INFLIGHT adds up the reads
    outstanding in every cycle of ENG_CYC: if it rises while the channel's LINES does not, by one or more a cycle, reads that
    were sent do not come back. A read under way when a reading was made adds some 100 cycles only."""
    if not a["STATUS"] & 1:
        return f"the engine was idle at the first reading (BUSY 0, STATUS {a['STATUS']:#x})"
    if not b["STATUS"] & 1:
        return f"the batch ended between the readings (STATUS {b['STATUS']:#x})"
    d = {}
    for k in a:
        if k not in ("t_ns", "STATUS", "KB_STATUS"):
            if isinstance(a[k], list):
                d.update({f"{k}[{c}]": y - x for c, (x, y) in enumerate(zip(a[k], b[k]))})
            else:
                d[k] = b[k] - a[k]
    cyc, up = d["ENG_CYC"], {k for k, v in d.items() if v}
    said, stuck = [], []
    for c in range(K.NCH):
        if f"LINES[{c}]" in up:
            continue
        if 2 * d[f"INFLIGHT[{c}]"] >= cyc > 0:
            n = max(1, round(d[f"INFLIGHT[{c}]"] / cyc))
            stuck.append(f"{n} read{'s' * (n > 1)} in flight on channel {c} that never return{'s' * (n == 1)}")
        elif 2 * d[f"AR_STALL[{c}]"] >= cyc > 0:
            stuck.append(f"channel {c} takes no read address")
    if stuck:
        said.append("the memory side: " + ", ".join(stuck))
    work = [k for k in d if k in up and k.split("[")[0] in ("LOOKUPS", "FRAGS_IN", "CALLS_OUT", "IN_TAIL", "OUT_HEAD")]
    walk = [k for k in d if k in up and k.startswith("LINES[")]
    if work:
        said.append(f"still working: {', '.join(work)} rising")
    elif walk:
        said.append(f"a long walk: {', '.join(walk)} still rising, LOOKUPS still")
    if "OUT_STALL" in up:
        held = (b["OUT_HEAD"] - b["OUT_TAIL"]) & K.M32
        said.append(f"the records are not taken: OUT_STALL rising, {held} beats in the output ring")
    if not said:
        left = f"{(b['IN_HEAD'] - b['IN_TAIL']) & K.M32} beats in the input ring"
        if "IN_STARVE" in up:
            said.append(f"nothing moved but IN_STARVE: the engine waits for input, a lost doorbell or a dead stream; {left}")
        elif not b["ENG_CYC"]:
            said.append(f"nothing moved: a lost doorbell or a dead stream; no beat of the batch reached the engine, {left}")
        elif cyc:
            said.append(f"nothing moved but the clock: the engine waits neither for input nor for the memory; {left}")
        else:
            said.append(f"nothing moved: a lost doorbell or a dead stream; {left}")
    raised = ", ".join(f"{k} {v:+d}" for k, v in d.items() if v)
    return "; ".join(said) + (f" ({raised})" if raised else "")


def kill_reads(cases) -> list[bytes]:
    """The reads of the km_host that is to be killed: it has no model to ask, so none that escalates."""
    return [vecfmt.parse_fragment(c["fragment_hex"])[0].ljust(KILL_BASES, b"N") for c in cases if not c["expected"]["escalate"]]


class Session:
    def __init__(self, args, site):
        self.a, self.site = args, site
        if getattr(args, "quiet_load", None) is not None:
            site.quiet_load = args.quiet_load
        self.evd = Path(args.evd).absolute()
        self.id = self.evd.name
        self.figures = args.command in ("vectors", "measure")
        self.label = site.label if self.figures else f"{site.label}, bring-up"
        self.card = self.hb = self.tmp = None
        self.rows, self.sidecars = [], []
        self.failures = []                  # {"check", "run", "detail"} in the order found
        self.steps, self.start, self.end = {}, None, None
        self.gos, self.aborts = 0, 0        # accepted GOs (None: not known any more); ABORTs after the first GO
        self.f_aclk = self.f_end = None
        self.programmed_utc = ""
        self.lines = []
        self.exp = {}
        self.first = {}                     # bringup: per index, its first configuration cut to the first fragments
        self.nice = os.nice(0)
        self.of_kill = None                 # kill_expected()
        self.excused = 0                    # ABORT writes of the recovery after a km_host exit 5
        self.old_bits = 0                   # STATUS bits an earlier session left (--no-program): there until the first GO
        self.closed, self.valid = False, 0  # valid: set in conclude(), nowhere else
        self.plan, self.done = [], []       # Steps; names
        self.checks_run = Counter()         # how often each check was made, passed or not
        self.host_tool = []                 # how each km_host run was made, in its own words
        self.no_rate = []                   # the passes that give none: read by km_host's exact reader
        self.traced = None                  # judge(): the TRACE parts that are wrong, None without TRACE
        self.stalls = []                    # diagnose()
        self.kept = []                      # what was kept of the records of km_host runs that ended with 5
        self.cases = 0                      # committed vector cases that passed
        self.where = None                   # the step in hand: an exception is recorded against it
        self.recorded = self.raised = None  # the last exception recorded; the first that must leave run()
        self.state, self.loaded, self.table_label = None, "none", "none"
        self.touched = False
        self.host_sha = self.placement = self.netlist_gate = None      # preflight(), open()
        self.signal = None                  # set by the handler; acted on in check_signal()
        site.stop_requested = lambda: self.signal

    # -- records -----------------------------------------------------------------------------------------------
    def log(self, s):
        print(s, flush=True)
        self.lines.append(f"{utc()} {s}")
        if self.evd.is_dir():
            try:
                write_atomic(self.evd / "session.log", "\n".join(self.lines) + "\n")
            except OSError as e:            # a failure must reach session.json even when its log line cannot be written
                print(f"session.log not written: {e}", file=sys.stderr, flush=True)

    def fail(self, check, detail, run=None):
        assert check in CHECKS
        self.failures.append({"check": check, "run": run, "detail": detail})
        self.log(f"CHECK FAILED {check}{f' in {run}' if run else ''}: {detail}")

    def stop(self, check, detail, run=None):
        self.fail(check, detail, run)
        raise SessionStop

    def stop_on(self, bad, what=""):
        """bad: {check: why}. Every one of them recorded, the card's own error bits first; none: nothing happens."""
        for c in sorted(bad, key=lambda c: c not in CARD_SAYS):
            self.fail(c, what + bad[c], self.where)
        if bad:
            raise SessionStop

    def record(self, e, run=None):
        """An exception as a failed check, once. Any exception voids the session: a stop signal, a driver error, a hung child,
        an exit from a library, a defect of this tool."""
        if e is self.recorded:
            return
        self.recorded = e
        self.steps.setdefault("traceback", "".join(traceback.format_exception(e)))
        self.fail("calib" if isinstance(e, K.NotCalibrated) else "host", f"{type(e).__name__}: {e}", run or self.where)

    def count(self, *checks):
        self.checks_run.update(checks)

    def did(self, step):
        self.done.append(step)
        self.where = None

    def check_signal(self):
        """The handlers only set a flag: a DMA, a batch, the programming always run to their end, in this thread."""
        if self.signal:
            raise Interrupted(self.signal)

    @property
    def failed_checks(self):
        return [c for c in CHECKS if any(f["check"] == c for f in self.failures)]

    def write(self):
        """The sidecars, runs.csv, then session.json: it is what `measure` reads, so it never says more than the rows."""
        ok = self.valid
        s, e = self.start or {}, self.end or {}
        text = io.StringIO()
        w = csv.DictWriter(text, COLUMNS, lineterminator="\n")
        w.writeheader()
        for row, (path, side) in zip(self.rows, self.sidecars, strict=True):
            row.update(valid=ok, uptime_start=s.get("uptime", ""), go_count_start=s.get("go_count", ""),
                       uptime_end=e.get("uptime", ""), go_count_end=e.get("go_count", ""),
                       kernel_lines=e.get("kernel_matches", ""))
            w.writerow(row)
            side.update(valid=ok, session_failed_checks=self.failed_checks, row=row)
            write_atomic(path, jdump(side))
        if self.rows:
            write_atomic(self.evd / "runs.csv", text.getvalue())
        write_atomic(self.evd / "session.json", jdump({
            "session_id": self.id, "command": self.a.command, "label": self.label, "valid": ok, "closed": self.closed,
            "failed_checks": self.failed_checks, "failures": self.failures, "bit": self.a.bit,
            "bitstream_sha256": self.sha, "netlist_gate": self.netlist_gate, "programmed_utc": self.programmed_utc, "nice": self.nice, "quiet_load": self.site.quiet_load, "git": self.git,
            "git_dirty": self.dirty, "f_aclk_hz": [self.f_aclk, self.f_end], "start": self.start, "end": self.end,
            "end_state": self.state, "accepted_gos": self.gos, "aborts_after_first_go": self.aborts,
            "aborts_of_recoveries": self.excused, "rows": len(self.rows),
            "cases": self.cases, "steps_planned": [x.name for x in self.plan], "steps_done": self.done,
            "checks_run": dict(self.checks_run), "kept_records": self.kept, "stalls": self.stalls,
            "batch_ramp": list(self.a.batch_ramp), "chunk": self.a.chunk, "ring_cut": int(self.a.ring_cut != "off"), "prep_cache": self.a.prep_cache,
            "km_host": self.host_sha, "placement": self.placement,
            "host_tool": self.host_tool, "no_rate": self.no_rate, "steps": self.steps}))

    # -- before the card -----------------------------------------------------------------------------------------
    def preflight(self):
        a, site = self.a, self.site
        if self.evd.exists() and (not self.evd.is_dir() or any(self.evd.iterdir())):
            raise Refused(f"{self.evd} exists and is not empty: evidence is never overwritten")
        if self.figures and a.no_program:
            raise Refused(f"a {a.command} session starts with its own programming (MEASUREMENT, \"How a figure is formed\")")
        if a.command == "measure" and a.threads is None:
            raise Refused("measure needs --threads: the host tool's thread count is part of every end-to-end figure")
        a.threads = a.threads or 8
        if a.batch_ramp and a.command in ("vectors", "abort"):
            raise Refused(f"--batch-ramp: {a.command} has no km_host pass that would use it")
        if a.chunk and a.command in ("vectors", "abort"):
            raise Refused(f"--chunk: {a.command} has no km_host pass that would be judged by it")
        if a.ring_cut and a.command in ("vectors", "abort"):
            raise Refused(f"--ring-cut: {a.command} has no km_host pass that would use it")
        a.chunk = a.chunk or CHUNK
        if os.environ.get(LOCK_FD_ENV):
            raise Refused("the board lock is held by an ancestor (cardctl exec without --no-lock, or board_lock.py --exec): a "
                          "^C would free it under this session; start it as the docstring says, with --no-lock")
        try:
            site.need_checkout()
        except K.NoCheckout as e:
            raise Refused(str(e)) from None
        old = [str(p) for p in site.shm.glob("km_session.*")]
        if old:
            raise Refused(f"a killed or running session's files are in {', '.join(old)}: remove them by hand")
        self.names = a.config or list(getattr(site, f"{a.command}_default", ()))
        unknown = [n for n in self.names if n not in site.configs]
        if unknown:
            raise Refused(f"no configuration {', '.join(unknown)}; there are {', '.join(site.configs)}")
        if len(set(self.names)) != len(self.names):
            raise Refused("a --config is given twice")
        self.cfgs = [site.configs[n] for n in self.names]
        if a.command == "measure" and len({c.db for c in self.cfgs}) != 1:
            raise Refused("a measurement session holds one table: every --config must use the same index")
        bit = Path(a.bit)
        if not bit.is_file():
            raise Refused(f"no bitstream {bit}")
        checks = [p for p in (bit.parent / "checks.log", bit.parent / "checks_finish.log") if p.is_file()]
        if not checks or not re.search(r"^MIG_DQTERM: 4 channels 352 ports OK", checks[-1].read_text(), re.M):
            raise Refused(f"no passed MIG_DQTERM beside {bit}: this bitstream must not be used")
        try:
            self.version = int((bit.parent / "VERSION").read_text().strip(), 16)
        except (OSError, ValueError):
            raise Refused(f"no VERSION beside {bit}") from None
        self.sha = a.expect_sha256.lower()
        self.bit_sha = K.sha256_file(bit)
        if why := listed_problem(bit, self.bit_sha):
            raise Refused(f"{why}: this bitstream must not be used")
        self.netlist_gate = netlist_gate_record(bit.parent)
        if a.command == "measure" and self.bit_sha == self.sha:         # else check_inputs voids the session
            found = {p: vector_session_problem(p, self.sha, site.label) for p in sorted(self.evd.parent.glob("*/session.json"))}
            passed = [p for p, why in found.items() if why is None]
            if not passed:
                raise Refused(f"no passed vectors session of this bitstream in {self.evd.parent}" + "".join(
                    f"; {p.parent.name}: {why}" for p, why in found.items()))
            self.steps["vector_session"] = str(passed[-1])
        self.programming = None
        if a.no_program:
            if not site.programmed.is_file():
                raise Refused(f"--no-program needs the record of the last programming, {site.programmed}")
            self.programming = json.loads(site.programmed.read_text())
            if "uptime" not in self.programming:
                raise Refused(f"{site.programmed}: the card was programmed but never read after it: program it again")
        self.git = subprocess.run(["git", "-C", str(CORE), "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
        self.dirty = subprocess.run(["git", "-C", str(CORE), "status", "--porcelain", "--", "sw", "ref", "tb/vectors"],
                                    capture_output=True, text=True).stdout.splitlines()
        self.counts, k = {}, site.first_pairs
        if a.command == "bringup":
            for c in self.cfgs:
                self.first.setdefault(c.db, c._replace(name=first_name(c.name, k), cut=f"first_{k}",
                                                       expected=c.expected.with_name(first_name(c.expected.name, k))))
        for c in (*self.cfgs, *self.first.values()):
            for p in (*c.fq, c.db / "hash.k2d", c.expected / "counts.json"):
                if not p.is_file():
                    fq, cut = c.fq, ""
                    if c in self.first.values():
                        fq = [Path("HEAD") / f.name for f in c.fq]      # the same names: counts.json lists the reads by name
                        cut = "mkdir HEAD; " + "".join(f"head -n {4 * k} {f} > {h}; " for f, h in zip(c.fq, fq))
                    raise Refused(f"{c.name}: no {p}" + (
                        f"; make it: {cut}kmpy ref/expect_cut.py --trace --jobs 8 --db {c.db} --out {c.expected} "
                        + " ".join(f"--fq{i + 1} {f}" for i, f in enumerate(fq)) if p.name == "counts.json" else ""))
            self.counts[c.name] = json.loads((c.expected / "counts.json").read_text())
            if self.counts[c.name]["paired"] != c.paired or not self.counts[c.name]["trace"]:
                raise Refused(f"{c.expected} is not a --trace result of this configuration")
            n = self.counts[c.name]
            if (n["model_identity"], n["layout_py_blob"]) != (MODEL_IDENTITY, LAYOUT_BLOB):
                continue                    # the checks `model` and `layout` void the session, also before the card
            try:
                self.exp[c.name] = expect_cut.load_expected(c.expected, db_dir=c.db)
            except (ValueError, OSError) as e:      # StaleExpected, a changed file, a missing one
                raise Refused(f"{c.name}: {type(e).__name__}: {e}") from None
        for c in self.cfgs:
            small = self.first.get(c.db)
            if small and small.name == first_name(c.name, k) and {c.name, small.name} <= self.exp.keys() and \
                    (why := self.not_the_first(self.exp[small.name], self.exp[c.name], k)):
                raise Refused(f"{small.expected} is not the first {k} fragments of {c.expected}: {why}")
        if a.command in ("vectors", "abort"):
            self.vector_sets()
        if (self.cfgs or a.command == "abort") and (why := site.host_problem()):
            raise Refused(why)
        if site.km_host.is_file():
            self.host_sha = {"path": str(site.km_host), "sha256": K.sha256_file(site.km_host)}

    @staticmethod
    def not_the_first(small, whole, k):
        """Why the small expected values are not the cut's own first k: every stored record is compared. The per-channel sums
        exist in counts.json only, and are held to the cut's as far as those go."""
        if small.n != min(k, whole.n):
            return f"{small.n} fragments"
        end = int(small.trace_off[-1])
        for what, same in (("calls.bin", small.calls == whole.calls[:16 * small.n]),
                           ("chan_mask.npy", np.array_equal(small.chan_mask, whole.chan_mask[:small.n])),
                           ("trace_off.npy", np.array_equal(small.trace_off, whole.trace_off[:small.n + 1])),
                           ("trace.bin", np.array_equal(small.trace_bin, whole.trace_bin[:8 * end]))):
            if not same:
                return f"{what} differs"
        for n in ("lookups", "lines"):
            if any(a > b for a, b in zip(small.counts[n], whole.counts[n])):
                return f"{n} {small.counts[n]} of {whole.counts[n]}"
        return None

    def stage(self):
        """Reads and indexes into tmpfs, hashed on the way; refused when they are not what the expected values are of."""
        self.tmp = Path(tempfile.mkdtemp(prefix="km_session.", dir=self.site.shm))
        self.db, self.reads = {}, {}
        dbs = {c.db for c in self.cfgs}
        files = [db / f for db in dbs for f in km_load.DB_FILES] + \
            list({f for c in self.cfgs for f in c.fq})
        need = sum(f.stat().st_size for f in files) * 1.1
        held = [(self.counts[c.name], (c.expected / "trace.bin").stat().st_size) for c in self.cfgs]
        need += (out := max((pass_bytes(*x) for x in held), default=0))
        if need > shutil.disk_usage(self.tmp).free:
            raise Refused(f"{self.tmp} needs {need / 1e9:.1f} GB, {out / 1e9:.1f} of it for the files of the output pass")
        need += max((pass_memory(*x) for x in held), default=0) + self.site.reserve_bytes
        if need > (have := self.site.mem_available()):
            raise Refused(f"the session needs {need / 1e9:.1f} GB of memory, its files on tmpfs included; {have / 1e9:.1f} GB are available")
        dirs = {db: self.tmp / f"db{i}" for i, db in enumerate(sorted(dbs))} | {c.name: self.tmp / f"reads_{c.name}" for c in self.cfgs}
        for d in dirs.values():
            d.mkdir()
        jobs = [(db / f, dirs[db] / f) for db in sorted(dbs) for f in km_load.DB_FILES] + [(f, dirs[c.name] / f.name) for c in self.cfgs for f in c.fq]
        with ThreadPoolExecutor(4) as pool:             # one file a thread: sha256 is what takes the time
            done = dict(zip((dst for _src, dst in jobs), pool.map(lambda j: copy_hashed(*j), jobs)))
        for db in sorted(dbs):
            d = dirs[db]
            sha = {f: done[d / f] for f in km_load.DB_FILES}
            ident = km_load.Identity(sha, {f: km_load.stat_of(d / f) for f in km_load.DB_FILES})
            km_load.write_extid(K2Db(str(d)), d / "extid.bin")
            self.db[db] = SimpleNamespace(path=d, sha=sha["hash.k2d"], ident=ident, extid=d / "extid.bin")
        for c in self.cfgs:
            want, d = self.counts[c.name], dirs[c.name]
            sha = {f.name: done[d / f.name] for f in c.fq}
            self.reads[c.name] = SimpleNamespace(fq=[d / f.name for f in c.fq], sha=sha)
            if sha != want["reads_sha256"]:
                raise Refused(f"{c.name}: the reads are not those of {c.expected}")
            if self.db[c.db].sha != want["hash_k2d_sha256"]:
                raise Refused(f"{c.name}: {c.db} is not the index of {c.expected}")
        for c in self.first.values():       # cut out of the staged reads here, before the card is touched
            d = self.tmp / f"reads_{c.name}"
            d.mkdir()
            whole = next(self.reads[w.name] for w in self.cfgs if first_name(w.name, self.site.first_pairs) == c.name)
            for f in whole.fq:
                with open(f, "rb") as g:
                    (d / f.name).write_bytes(b"".join(itertools.islice(g, 4 * self.site.first_pairs)))
            fq = [d / f.name for f in whole.fq]
            sha = {f.name: K.sha256_file(f) for f in fq}
            if sha != self.counts[c.name]["reads_sha256"]:
                raise Refused(f"{c.name}: the first {self.site.first_pairs} fragments are not the reads of {c.expected}")
            if self.db[c.db].sha != self.counts[c.name]["hash_k2d_sha256"]:
                raise Refused(f"{c.name}: {c.db} is not the index of {c.expected}")
            self.reads[c.name] = SimpleNamespace(fq=fq, sha=sha, packed=b"".join(
                pack4(*(m.seq for m in frag)) for frag in read_fragments([str(f) for f in fq], paired=c.paired)))

    def check_inputs(self):
        """`bitstream`, `model`, `layout`, `oracle`: what can be judged without the card."""
        if self.bit_sha != self.sha:
            self.stop("bitstream", f"sha256 of {self.a.bit} is {self.bit_sha}, not {self.sha}: nothing programmed")
        model, blob = batch.model_identity(), expect_cut.git_blob(CORE / "ref" / "kmer" / "layout.py")
        for what, m, b in (("ref/kmer", model, blob),
                           *((c.name, self.counts[c.name]["model_identity"], self.counts[c.name]["layout_py_blob"])
                             for c in (*self.cfgs, *self.first.values()))):
            if m != MODEL_IDENTITY:
                self.stop("model", f"{what}: model identity {m}, not the proof's {MODEL_IDENTITY}")
            if b != LAYOUT_BLOB:
                self.stop("layout", f"{what}: layout.py blob {b}, not the vector sets' {LAYOUT_BLOB}")
        self.count("model", "layout")
        self.proved = {}
        for c in self.cfgs:
            sha = self.counts[c.name]["oracle_lines_sha256"]
            self.proved[c.name] = c.proof.is_file() and sha in c.proof.read_text() and self.site.committed(c.proof)
            # the small cut's records are the first of these: proved with them
            self.proved[first_name(c.name, self.site.first_pairs)] = self.proved[c.name]

    # -- start ---------------------------------------------------------------------------------------------------
    def readings(self):
        c = self.card
        t0 = c.monotonic_ns()
        up = c.uptime()
        t1 = c.monotonic_ns()
        return {"utc": utc(), "monotonic_ns": (t0 + t1) // 2, "boot_id": c.host_boot_id(), "magic": c.rd(K.CSR_MAGIC),
                "version": c.rd(K.CSR_VERSION), "uptime": up, "go_count": c.rd(K.CSR_GO_COUNT)}

    def open(self):
        a, site = self.a, self.site
        if a.no_program and self.programming["sha256"] != self.sha:
            self.stop("bitstream", f"the card was last programmed with {self.programming['sha256']}, not {self.sha}")
        self.touched = True
        if a.no_program:
            self.loaded = "unknown (what an earlier session left)"
            self.programmed_utc = self.programming["utc"]
            self.card = card = site.open_card(None, None, None, self.log)
        else:
            plog = self.evd / "program.log"
            try:
                self.card = card = site.open_card(str(a.bit), self.sha, str(plog), self.log)
            finally:                    # programmed, even if the devices then did not open: on record at once
                text = plog.read_text(errors="replace") if plog.is_file() else ""
                if self.card or re.search(r"^PROGRAM_OK", text, re.M):      # the FPGA is configured, whatever came after
                    self.programmed_utc = utc()
                    self.save_programming({})
        self.cursor = site.kernel_cursor()
        self.history = site.card_history()
        ident = card.identify()
        self.start = self.readings()
        if ident["version"] != self.version:
            self.stop("bitstream", f"VERSION reads {ident['version']:#010x}, not the build's {self.version:#010x}")
        if a.no_program and (why := self.not_that_card()):
            self.stop("bitstream", f"not the card as programmed on {self.programming['utc']}: {'; '.join(why)}")
        if (v := card.wait_calib()) != 0xF:
            self.stop("calib", f"CALIB reads {v:#x} at the session's start")
        self.count("bitstream", "calib")
        self.placement = {"card_numa_node": site.card_numa_node(), "cpu_affinity": sorted(os.sched_getaffinity(0)),
                          "basis": "recorded, nothing is pinned; km_host inherits the affinity"}
        self.watch_writes()
        self.start["cleanup"] = seen = {}
        bad = self.recovery(seen, natural=True)
        if a.no_program:                # what an earlier session left is on record; only the recovery itself is judged
            self.old_bits = seen["status_after"]
            bad = {c: why for c, why in bad.items() if c not in CARD_SAYS}
        elif seen["busy"]:
            bad["host"] = "; ".join(filter(None, ("BUSY reads 1", bad.get("host"))))
        self.where = "the session's start"
        self.stop_on(bad, "after the programming: " if not a.no_program else "the cleanup: ")
        self.where = None
        if not card.scratch_ok():
            self.stop("host", "SCRATCH does not read back")
        self.f_aclk = self.clock("start")
        if not a.no_program:
            self.save_programming({"f_aclk": self.f_aclk, **{
                k: self.start[k] for k in ("boot_id", "version", "uptime", "monotonic_ns", "go_count")}})
            if (why := site.mig_readback(Path(a.bit).parent / "proj/kmer.runs/impl_1/bd_wrapper.ltx", card,
                                         self.evd / "mig_calibration.log")):
                self.stop("host", f"MIG calibration readback: {why}")
        self.count("host")

    def save_programming(self, readings):
        write_atomic(self.site.programmed, jdump({"sha256": self.sha, "bit": str(Path(self.a.bit).resolve()),
                                                  "utc": self.programmed_utc, **readings}))

    def not_that_card(self):
        r, s = self.programming, self.start
        if s["boot_id"] != r["boot_id"]:
            return ["the host rebooted"]
        dt = (s["monotonic_ns"] - r["monotonic_ns"]) / 1e9
        off = (s["uptime"] - r["uptime"]) / r["f_aclk"] - dt
        out = []
        if abs(off) > UPTIME_TOL_S + 5e-5 * dt:         # the recorded f_aclk's error grows with the days
            out.append(f"UPTIME is {off:+.3f} s off")
        if s["version"] != r["version"]:
            out.append("VERSION changed")
        if s["go_count"] < r["go_count"]:
            out.append("GO_COUNT went back")
        return out

    def watch_writes(self):
        wr = self.card.wr

        def watched(addr, v):
            if addr == K.CSR_ABORT and self.gos != 0:
                self.aborts += 1
            # a km_buf register written during a flush is lost with an OKAY response. Only an ABORT starts one, and only this
            # process writes that, so the reading holds until the write
            if addr >= K.KBUF_BAR and self.card.kb_rd(K.KB_STATUS) & 1:
                raise K.CardError(f"write of km_buf register {addr - K.KBUF_BAR:#x} refused: FLUSHING is 1")
            return wr(addr, v)
        self.card.wr = watched

    def clock(self, when):
        f = self.card.measure_f_aclk(1.0)
        self.log(f"f_aclk {f:.1f} Hz at the session's {when}")
        self.count("clock")
        if abs(f / K.F_ACLK_NOM - 1) > CLOCK_TOL:
            self.fail("clock", f"f_aclk {f:.1f} Hz at the {when} is outside 1 % of 250 MHz")
            if when == "start":
                raise SessionStop
        return f

    # -- end -----------------------------------------------------------------------------------------------------
    def finish(self):
        """The end readings and the checks that span the session. The kernel log is read even when the card is not readable."""
        self.end = {}
        self.guarded(self.finish_card)
        self.guarded(self.finish_kernel)

    def finish_card(self):
        self.end.update(self.readings())
        s, e, bad = self.start, self.end, []
        self.f_end = self.clock("end")
        for k in ("boot_id", "magic", "version"):
            if e[k] != s[k]:
                bad.append(f"{k} changed from {s[k]} to {e[k]}")
        if self.f_aclk:
            off = (e["uptime"] - s["uptime"]) / self.f_aclk - (e["monotonic_ns"] - s["monotonic_ns"]) / 1e9
            if abs(off) > UPTIME_TOL_S:
                bad.append(f"UPTIME is {off:+.3f} s from where the start reading puts it")
        n = (e["go_count"] - s["go_count"]) & K.M32
        if self.gos is None:
            bad.append(f"GO_COUNT rose by {n}; how many GOs the session made is not known, so this was not evaluated")
        elif n != self.gos:
            bad.append(f"GO_COUNT rose by {n}, the session made {self.gos} accepted GOs")
        e["cardctl_history"] = bad_history = self.new_history()
        for ln in bad_history if isinstance(bad_history, list) else ():
            m = re.match(r"\S+ +\S+ +(\S+) *(.*)", ln)
            ours = m and re.search(r"(^| )project=kmer( |$)", m[2])
            if ln.strip() and not m:
                bad.append(f"a line of the cardctl history that cannot be read: {ln!r}")
            if m and (m[1] in ("checkout", "takeover", "release") and not ours
                      or m[1] == "exec" and ours and "program_fpga.sh" in m[2]):
                bad.append(f"cardctl history: {ln}")
        if not isinstance(bad_history, list):
            bad.append(bad_history)
        self.count("identity")
        if bad:
            self.fail("identity", "; ".join(bad))
        if self.a.command != "abort":
            self.count("aborted")
            if self.aborted() and not any(f["check"] == "aborted" for f in self.failures):
                self.fail("aborted", self.aborted())

    def aborted(self) -> str | None:
        """The ABORTs of the recovery after a km_host exit 5 are this session's answer to a failure, and on record as such."""
        n = self.aborts - self.excused
        return f"{n} ABORT writes after the session's first GO" if n else None

    def finish_kernel(self):
        try:
            new = self.site.kernel_lines(self.cursor)
        except K.CardError as x:
            self.stop("kernel", f"{type(x).__name__}: {x}")
        hits = [ln for ln in new if KERNEL.search(ln)]
        self.end["kernel_matches"], self.end["kernel_excerpt"] = len(hits), hits[:50]
        self.count("kernel")
        if hits:
            self.fail("kernel", f"{len(hits)} new kernel lines, first: {hits[0]}")

    def end_state(self):
        """The card as the session leaves it, for the record and for `cardctl release --left`. Read only: no ABORT here."""
        self.state = e = {"utc": utc(), "table": self.loaded, "errors": []}
        name = f"kmer {self.version:#010x} (sha256 {self.sha[:8]})"
        if self.card is None:
            e["left"] = "the session did not touch the card" if not self.touched else \
                f"{name}, programmed {self.programmed_utc}, not read since; table: none" if self.programmed_utc and \
                not self.a.no_program else "unknown: the card could not be opened" + (
                    "" if self.a.no_program else ", and no programming is shown to have succeeded; see program.log")
            return
        card = self.card
        for k, read in (("calib", lambda: f"{card.rd(K.CSR_CALIB):#x}"), ("status", card.status), ("km_buf", card.buf_status),
                        ("csr_c", lambda: card.rd(K.CSR_C)), ("go_count", lambda: card.rd(K.CSR_GO_COUNT))):
            try:
                e[k] = read()
            except Exception as x:          # noqa: BLE001  each reading on its own: the others may still work
                e[k] = None
                e["errors"].append(f"{k}: {type(x).__name__}: {x}")
        st, b = e["status"], e["km_buf"]
        engine = "engine unknown" if st is None else \
            f"engine {'BUSY' if st['BUSY'] else 'idle'} (STATUS {st['raw']:#x})"
        rings = "rings unknown" if b is None else "km_buf FLUSHING" if b["FLUSHING"] else \
            "rings empty" if b["IN_EMPTY"] and b["OUT_EMPTY"] and not b["QUEUED"] else "rings not empty"
        if b is not None and b["LOOPBACK"]:
            rings += ", LOOPBACK on"
        wrong = [f"it cannot be read: {'; '.join(e['errors'])}"] * bool(e["errors"])
        e["dead_link"] = K.M32 in ((st or {}).get("raw"), (b or {}).get("raw"))      # neither register has all its bits
        if e["dead_link"]:
            e["left"] = f"{name}, programmed {self.programmed_utc}; the PCIe link is dead (registers read all ones): the state " \
                        f"of the engine, the rings and the table is unknown; table loaded before: {self.table_label}"
            wrong.append("the PCIe link is dead (registers read all ones)")
        else:
            e["left"] = f"{name}, programmed {self.programmed_utc}; CALIB {e['calib'] or 'unknown'}; {engine}; {rings}; " \
                        f"table: {self.loaded}"
            # after the last check nothing is due any more: whatever the card still shows was seen by none
            if b is not None:
                wrong += [w for w, on in (("FLUSHING is 1", b["FLUSHING"]), ("LOOPBACK is on", b["LOOPBACK"]), (
                    rings, not b["FLUSHING"] and rings.startswith("rings not empty"))) if on]
            if st is not None and st["BUSY"]:
                wrong.append("BUSY is 1")
        if not self.failures:           # else the session is void already, and all this is on record above
            bad = {"host": "; ".join(wrong)} if wrong else {}
            if not e["dead_link"]:
                bad.update(bit_errors(st or 0, b or 0))
                if e["calib"] not in (None, "0xf"):
                    bad["calib"] = f"CALIB reads {e['calib']}"
            for c, why in bad.items():
                self.fail(c, f"the card's end state: {why}")

    def new_history(self):
        try:
            now = self.site.card_history()
        except K.CardError as x:
            return str(x)
        if not now or now[:len(self.history)] != self.history:
            return "the cardctl history is not the one of the session's start with lines added"
        return now[len(self.history):]

    # -- one table -------------------------------------------------------------------------------------------------
    def load(self, how, path, label):
        """label names the table in the plan and in the end state (path may be a copy on tmpfs)."""
        self.check_signal()
        self.where = f"load {label}"
        self.loaded = f"unknown: the load of {label} did not finish"
        self.table = how(self.card, path)
        self.table_label = f"{label} ({self.table.kind} image, {self.table.bytes} B)"
        self.loaded = f"{self.table_label}, not read back"
        self.log(f"loaded {path}: {self.table.bytes} B in {self.table.load_s:.3f} s; preparation {self.table.prepared}, "
                 f"{self.table.prepare_s:.3f} s" + f" ({self.table.prepare_note})" * bool(self.table.prepare_note))
        self.good_readback()
        self.did(self.where)

    def load_index(self, db):
        """load_full with the cache of --prep-cache. The readback that load() makes next is what a cached preparation rests on
        (km_load's docstring)."""
        a, ident = self.a.prep_cache, self.db[db].ident

        def how(card, path):
            if a == "off":
                return km_load.load_full(card, path)
            try:
                return km_load.load_full(card, path, cache=km_load.PrepCache(self.site.prep_cache), identity=ident, verify=a == "verify")
            except km_load.StaleCache as e:
                self.stop("layout", f"the preparation's cache: {e}", self.where)
        return how

    def good_readback(self):
        r = self.readback()
        self.count("readback")
        if not r.ok:
            self.stop("readback", self.readback_text(r), self.where)
        self.stop_on(self.look()[2], "after the readback: ")

    def readback(self):
        f = km_load.readback_full if self.table.kind == "full" else km_load.readback_sparse
        r = f(self.card, self.table)
        self.loaded = f"{self.table_label}, last readback {'ok' if r.ok else 'DIFFERS'}"
        self.steps.setdefault("readbacks" if self.a.command == "bringup" else "load_readbacks", []).append(
            {"path": self.table.path, "load": self.table.to_dict(), **r.to_dict()}) if self.in_load else None
        return r

    in_load = True                      # a readback after a load or a bring-up repeat; the passes' go to their sidecars

    @staticmethod
    def readback_text(r):
        return f"differing lines per channel {r.n_diff}; first: " + "; ".join(
            f"channel {d.channel} line {d.line} {d.kind} bits {d.bits[:8]}" for d in r.diffs[:4])

    # -- judging ---------------------------------------------------------------------------------------------------
    def look(self):
        """-> (STATUS, km_buf's status, {check: error bits that are set}). The next GO clears those of STATUS and an ABORT all
        of them, so this comes first."""
        buf, st = self.card.buf_status(), self.card.status()
        return st, buf, bit_errors(st["raw"] & ~(self.old_bits if self.gos == 0 else 0), buf)

    def recovery(self, into, natural=False) -> dict[str, str]:
        """recover(), judged -> {check: why}, empty if all was as it must be. What the card showed before, and the result, go
        into `into`. natural: ABORT_TAIL = 0 after BUSY = 1 may be the batch's own end (HELD_CALLS)."""
        n0 = self.aborts
        st, buf, bad = self.look()
        into.update(status=st["raw"], kb_status=buf["raw"])
        try:
            r = self.card.recover()
        except BaseException:
            for c, why in bad.items():      # what the card said goes on record beside the error that is on its way
                self.fail(c, f"before the recovery: {why}", self.where)
            raise
        finally:
            into["aborts"] = self.aborts - n0
        busy, tail, calls_out = r["before"]["BUSY"], r["abort_tail"], self.card.counters()["CALLS_OUT"]
        n = self.card.rd(K.CSR_N_FRAGS)     # CALLS_OUT: frozen by the first ABORT, kept by the second
        own_end = natural and busy == 1 and tail == 0 and n - HELD_CALLS <= calls_out <= n
        into.update(busy=busy, abort_tail=tail, calls_out=calls_out, seconds=r["seconds"], n_frags=n, natural_end=own_end,
                    status_before=r["before"]["raw"], status_after=r["status"]["raw"], kb_status_after=r["buf"]["raw"])
        bad = bit_errors(st["raw"] | r["before"]["raw"] | r["status"]["raw"], buf["raw"] | r["buf"]["raw"])
        why = []
        if tail != busy and not own_end:
            why.append(f"ABORT_TAIL {tail} with BUSY {busy} before, CALLS_OUT {calls_out} of {n}")
        if r["seconds"] > RECOVERY_S:
            why.append(f"recovery took {r['seconds']:.3f} s")
        return {**bad, "host": "; ".join(why)} if why else bad

    def judge(self, calls, trace, counters, status, buf, ring, exp):
        """-> ({check: None or what is wrong}, mismatches): a check that is not in it was not made. ring: km_buf's pointers
        after the batch (buf_status)."""
        self.traced = None
        st = C.check_status(status, buf)
        kb = [", ".join(x for x in st if x.startswith("KB_STATUS."))] + C.check_ring(ring)
        res = {"status": ", ".join(x for x in st if x.startswith("STATUS.")) or None,
               "buffer": "; ".join(filter(None, kb)) or None}
        if "KB_STATUS.WR_LAG" in st:
            # the engine may have read input before it had landed: these records say nothing, right or wrong
            res["buffer"] += "; the records are discarded, not compared"
            return res, C.Mismatches()
        self.traced = C.check_trace(trace, exp) if trace is not None else None
        mm = C.check_calls(calls, exp) + (self.traced or C.Mismatches())
        res["call"] = f"{mm.total} records differ from the model's; " + C.describe(mm[0]) if mm else None
        flags = C.check_flags(calls, counters)
        res.update({c: flags.get(c) for c in C.FLAGS})
        res["framing"] = "; ".join(C.check_framing(calls, trace, counters, exp.n)) or None
        res["counts"] = "; ".join(C.check_counts(counters, exp)) or None
        return res, mm

    def base_row(self, run, p, trace, exp):
        t = self.table
        return {**dict.fromkeys(COLUMNS, ""), "session_id": self.id, "run_id": run, "pass": p, "label": self.label,
                "host": socket.gethostname().split(".")[0], "utc": utc(), "git": self.git, "card": "CARD0",
                "bitstream_sha256": self.sha, "programmed_utc": self.programmed_utc,
                "version_csr": f"{self.start['version']:#010x}", "model_identity": MODEL_IDENTITY, "layout_py_blob": LAYOUT_BLOB,
                "f_aclk_hz": self.f_aclk, "f_eng_hz": self.f_aclk, "vote_engines": VOTE_ENGINES,
                "lookups_in_flight": KCTX * K.NCH, **{f"image_sha256_c{c}": t.image_sha256[c] for c in range(4)},
                "mode": "stream", "trace": int(trace), "nice": self.nice, "boot_id": self.start["boot_id"],
                "session_start_utc": self.start["utc"], "load_s": t.load_s, "comparable": 0}

    def fill(self, row, calls, counters, exp, mm, res):
        row.update(fragments=exp.n, bases=counters["BASES"], eng_cyc=counters["ENG_CYC"], in_starve=counters["IN_STARVE"],
                   out_stall=counters["OUT_STALL"], overrun=counters["OVERRUN"], malformed=counters["MALFORMED"])
        if "call" in res:                   # else the records were discarded, and the columns that come from them stay empty
            s = C.record_sums(calls)
            # the card leaves the call of an escalated fragment to the host: those are counted from the expected values
            done = s["classified"] + exp.counts["escalated_classified"]
            row.update(kmers=s["kmers"], hit_groups=s["hit_groups"], escalated=s["escalated"], classified=done,
                       unclassified=exp.n - done, call_mismatches=mm.total,
                       mismatch_channels=" ".join(map(str, mm.channels)))
        for n in (*K.CHAN_COUNTERS64, *K.CHAN_COUNTERS32):
            row.update({f"{n.lower()}_c{c}": counters[n][c] for c in range(4)})

    def derived(self, counters, exp, rated):
        cyc, f, lines, looks = counters["ENG_CYC"], self.f_aclk, counters["LINES"], counters["LOOKUPS"]
        def per(a, b):
            return [x / y if y else None for x, y in zip(a, b)]
        return {
            "engine_on_stream": {
                "basis": "stream pass: N and bases over the sum of ENG_CYC of its batches; the reads came over PCIe, so "
                         "in_starve and out_stall belong beside it; not a resident pass",
                "seconds": cyc / f, "seq_per_s": exp.n * f / cyc if cyc and rated else None,
                "bases_per_s": counters["BASES"] * f / cyc if cyc and rated else None,
                "in_starve_fraction": counters["IN_STARVE"] / cyc if cyc else None,
                "out_stall_fraction": counters["OUT_STALL"] / cyc if cyc else None},
            "per_channel": {"lines_per_lookup": per(lines, looks), "lines_per_cycle": per(lines, [cyc] * 4),
                            "mean_read_latency_cycles": per(counters["INFLIGHT"], lines),
                            "ar_stall_fraction": per(counters["AR_STALL"], [cyc] * 4), "probe_hwm": counters["PROBE_HWM"]},
            "lookups_per_fragment": sum(looks) / exp.n if exp.n else None,
            "classified_basis": "the card's records with CLASSIFIED, plus the escalated fragments that the expected values "
                                "(the model) classify; the host's lines are compared in the output pass only"}

    @contextlib.contextmanager
    def attempt(self, name, step, row, side):
        """One pass. Whatever ends it before close_pass has written its row, it has one: failed, with the columns that were
        not measured empty."""
        n, self.where = len(self.rows), step
        try:
            yield
        except BaseException as e:
            if len(self.rows) == n:
                if not isinstance(e, SessionStop):
                    self.record(e, step)
                bad = {}
                for f in self.failures:
                    if f["run"] == step:
                        bad[f["check"]] = "; ".join(filter(None, (bad.get(f["check"]), f["detail"])))
                with contextlib.suppress(Exception):
                    row["calib_after"] = f"{self.card.rd(K.CSR_CALIB):#x}"
                self.add_row(name, row, side, bad)
                self.log(f"{step}: ended by {type(e).__name__}")
            raise

    def add_row(self, name, row, side, res):
        failed = [c for c in CHECKS if res.get(c)]
        row["failed_checks"] = " ".join(failed)
        side.update(name=name, failed_checks=failed, failures={c: res[c] for c in failed}, checks={
            c: "not run" if c not in res else "failed" if res[c] else "ok" for c in CHECKS if c not in DEFERRED})
        self.rows.append(row)
        self.sidecars.append((self.evd / "rows" / f"{name}.json", side))
        self.write()
        return failed

    def fail_all(self, res, step):
        for c in (*CARD_SAYS, *(c for c in CHECKS if c not in CARD_SAYS)):
            if res.get(c) and (c not in RECORDED or not any(f["check"] == c for f in self.failures)):
                self.fail(c, res[c], step)

    def after_pass(self, row, side, res):
        card = self.card
        calib = card.rd(K.CSR_CALIB)
        row["calib_after"] = f"{calib:#x}"
        res["calib"] = None if calib == 0xF else f"CALIB reads {calib:#x} after the run"
        res["aborted"] = self.aborted()
        res.setdefault("host", None)
        if card.status()["BUSY"]:
            res["host"] = "; ".join(filter(None, (res["host"], "BUSY reads 1 after the run: no readback made")))
        elif calib == 0xF:
            self.in_load = False
            try:
                r = self.readback()
                row.update(readback_s=r.read_s, readback_ok=int(r.ok))
                side["readback"] = r.to_dict()
                res["readback"] = None if r.ok else self.readback_text(r)
            except K.CardError as e:        # the row stays, with this error in it
                c = "calib" if isinstance(e, K.NotCalibrated) else "host"
                res[c] = "; ".join(filter(None, (res[c], f"the readback: {type(e).__name__}: {e}")))
            finally:
                self.in_load = True
        for c, why in self.look()[2].items():       # also what came after the last batch's status was read
            res[c] = res.get(c) or f"after the pass: {why}"

    def close_pass(self, name, step, row, side, res, mm, calls, kind, ref):
        """The checks after the run, the row, the end of the session if one failed. ref: km_check.Reference, for locate()."""
        places = Places(self.traced)
        if mm:
            res["call"] = res["call"].replace(C.describe(mm[0]), C.describe(mm[0], places))
        try:
            self.after_pass(row, side, res)
        except BaseException:
            self.fail_all(res, step)        # a card that dies here does not take along what was found before
            raise
        if mm:
            first = max(0, min(C.CALL * mm[0].frag, len(calls) - CALLS_LIMIT)) // C.CALL * C.CALL
            write_atomic(self.evd / "rows" / f"{name}.calls.bin", calls[first:first + CALLS_LIMIT])
            if len(calls) > CALLS_LIMIT:
                side["calls_bin"] = {"first_byte": first, "bytes": CALLS_LIMIT, "source_bytes": len(calls),
                                     "source_sha256": hashlib.sha256(calls).hexdigest()}
            side["mismatches"] = [{"frag": m.frag, "got": m.got.hex(), "want": m.want.hex(), "channels": m.channels,
                                   "text": C.describe(m, places)} for m in mm[:1000]]
        self.count(*res)
        if not any(v for c, v in res.items() if c not in RECORDED):     # else some could not be made, and the pass has failed
            res.update({c: "the check did not run" for c in STEP_CHECKS[kind] if c not in res})
        self.fail_all(res, step)
        failed = self.add_row(name, row, side, res)
        if mm:
            self.locate(ref, places, mm, step, side)            # the failure is on record and on disk
        self.log(f"{step}: {' '.join(failed) or 'ok'}" + (f" e2e_s={row['e2e_s']:.6f}" if row["e2e_s"] else ""))
        if set(failed) - set(RECORDED):
            raise SessionStop
        self.did(step)
        self.check_signal()

    def locate(self, ref, places, mm, step, side):
        """The channels and lines that the pass's wrong TRACE parts lead to, put into the text of its failure and of its
        mismatches. It reads the index and the reads, never the card, and changes text only: what failed has failed before."""
        if not places.wrong:
            return
        t0, old, stop = time.monotonic(), C.describe(mm[0], places), None

        def over():
            return f"a stop signal came ({self.signal})" if self.signal else \
                f"the limit of {LOCATE_S:g} s was reached" if time.monotonic() - t0 >= LOCATE_S else None

        def tell(why):
            places.why = why
            hits = [(f, p) for f, p in places.found.items() if p.channel is not None]
            n = Counter(p.channel for _f, p in hits)
            text = f"; of {len(places.wrong)} fragments with a wrong TRACE {len(places.found)} were looked at, " \
                   f"{len(hits)} located" + \
                "".join(f", {k} in channel {c}" for c, k in sorted(n.items()))
            if hits and places.of(mm[0].frag).channel is None:
                text += f"; the first: fragment {hits[0][0]} at {hits[0][1]}"
            if stop:
                text += f"; locating ended early: {stop}"
            new = C.describe(mm[0], places)
            mine = [f for f in self.failures if (f["check"], f["run"]) == ("call", step)]
            for d, k in ((side["failures"], "call"), *((f, "detail") for f in mine)):
                d[k] = d[k].replace(old, new) + text
            for x, m in zip(side["mismatches"], mm):
                x["text"] = C.describe(m, places)
            side["located"] = {"wrong_trace": len(places.wrong), "looked_at": len(places.found), "ended_early": stop,
                               "channels": {str(c): k for c, k in sorted(n.items())}, "seconds": time.monotonic() - t0}
            self.log(f"LOCATED in {step}: {new}{text}")

        try:
            for f in sorted(places.wrong, key=lambda f: (f != mm[0].frag, f)):
                stop = f"the limit of {LOCATE_MAX} fragments was reached" if len(places.found) >= LOCATE_MAX else over()
                for i in range(0, f if f < C.Reference.READS_MAX else 0, LOCATE_STEP):
                    if stop:
                        break
                    ref.seqs_of(i)
                    stop = over()
                if stop:
                    break
                p = places.found[f] = C.locate(ref, f, places.wrong[f].got, places.wrong[f].want)
                if p.why.startswith("no usable reference data"):
                    stop = p.why
                    break
            tell(stop or "")
            self.write()
        except Exception as e:              # the wrong records are the failure, not this
            if "located" not in side:
                stop = f"no usable reference data: {type(e).__name__}: {e}"
                with contextlib.suppress(Exception):
                    tell(stop)

    # -- a pass of km_host -------------------------------------------------------------------------------------------
    def settle(self):
        """Ruling K-27: 60 s, then until the 1-minute load is <= quiet_load (4.0), at most 600 s of polling. -> the seconds that passed, by
        the clock: a sleep can be late, and a frozen one takes as long as the freeze."""
        s = self.site
        t0 = s.monotonic()
        s.sleep(s.settle_s)
        t1 = s.monotonic()
        while s.loadavg() > s.quiet_load and s.monotonic() - t1 < s.settle_cap_s and not s.stop_requested():
            s.sleep(s.settle_poll_s)
        return round(s.monotonic() - t0, 1)

    def sample(self, name, when):
        text = hide_url_hosts(self.site.agentctl_status())
        pids = [os.getpid()] + ([self.hb.pid] if self.hb else [])
        (self.evd / "rows" / f"{name}.agentctl_{when}.txt").write_text(text)
        return " | ".join(text.split("\n")).strip(" |"), \
            self.site.scan_agentctl(text, self.site.own_unit(), pids)

    def recount(self, go0):
        """After a GO whose fate the caller does not know: GO_COUNT says how many were accepted. Nothing else runs on the
        card then: a km_host is gone, or HostHung was raised."""
        try:
            self.gos += (self.card.rd(K.CSR_GO_COUNT) - go0) & K.M32
        except (K.CardError, TypeError):
            self.gos = None                 # finish() reports it

    def host_pass(self, c, p, trace=False):
        """c may be a small cut of self.first: one batch, no ramp, no rate."""
        waited = self.settle() if self.a.command == "measure" else 0
        self.check_signal()
        name, step, side = f"{c.name}_p{p}", pass_name(c.name, p, trace), {}
        row = self.base_row(c.name, p, trace, self.exp[c.name])
        row["waited_s"] = waited
        with self.attempt(name, step, row, side):
            self.host_run(c, name, step, row, side, trace)

    def host_failed(self, rc, log, files, base) -> dict[str, str]:
        """A km_host run without output -> {check: why}: the card's own errors, and the check that the exit names. Exit 5: its
        records and counters go beside `base` in the evidence before the tmpfs is cleared, and an engine that still runs is
        recovered. What goes wrong with that is said after the check's own reason, never in place of it."""
        text = log.read_text(errors="replace") if log.exists() else "no output"
        check, why = host_exit(rc, text)
        bad, card = {}, {}
        try:
            st, buf, bad = self.look()
            card = {"status": st["raw"], "kb_status": buf["raw"], "busy": st["BUSY"]}
        except K.CardError as e:
            why += f"; the card's status could not be read: {e}"
        told, odd = told_bits(text)
        for c, x in told.items():
            also(bad, c, x)
        if odd and odd not in why:          # host_exit() keeps the end of a long output only
            why += f"; {odd}"
        if rc == 1 and HOST_STALL.search(text):
            why = self.diagnose(check, why, bad)
        if rc == 5:
            why = self.keep(check, why, files, base, card, bad)
            if card.get("busy"):        # it stopped at the first wrong record; a later batch was running
                why += "; the engine was still running (BUSY = 1)"
                try:
                    wrong = self.recovery(card.setdefault("recovery", {}), natural=True)
                    why += " and was recovered"
                except K.CardError as e:
                    wrong = {"host": f"{type(e).__name__}: {e}"}
                finally:
                    self.excused += card["recovery"].get("aborts", 0)
                for c, x in wrong.items():
                    also(bad, c, f"the recovery of the engine that was still running: {x}")
        if "WR_LAG" in bad.get("buffer", ""):
            bad["buffer"] += "; the engine may have read input before it had landed: these records prove nothing"
        bad[check] = "; ".join(filter(None, (why, bad.get(check))))
        return bad

    def diagnose(self, check, why, bad=()) -> str:
        """A batch made no progress -> why, with what still moves on the card: the registers read twice, STALL_GAP_S apart, before
        any ABORT. Diagnosis only: `check` has failed with `why` and stays failed, whatever is read here or cannot be. The first
        read that fails or that a dead card answers is the last. bad: what else was found, {check: why}."""
        x = {"run": self.where, "check": check, "readings": [], "moved": None}
        self.stalls.append(x)
        try:
            for k in range(2):
                if k:
                    self.card.sleep(STALL_GAP_S)
                x["readings"].append({})
                if not read_stalled(self.card, x["readings"][-1]):
                    x["moved"] = f"the card does not answer (MAGIC is not there at reading {k + 1})"
                    break
            else:
                x["moved"] = what_moved(*x["readings"])
        except Exception as e:              # a defect of this diagnosis must not hide the failure either
            x["moved"] = f"the registers could not be read: {type(e).__name__}: {e}"
        except BaseException:
            for c, text in (*dict(bad).items(), (check, why)):      # on record beside the signal that is on its way
                self.fail(c, text, self.where)
            raise
        return f"{why}; before any ABORT, two readings {STALL_GAP_S * 1000:.0f} ms apart: {x['moved']}"

    def keep(self, check, why, files, base, card, bad) -> str:
        """The records and counters of an exit 5, kept -> why, with what was kept. The counters' errors are added to bad."""
        dst, raw = base.with_name(f"{base.name}.calls.raw"), Path(f"{files['calls']}.raw")
        k = {"run": self.where, "check": check, "file": None, "bytes": 0, "sha256": None, "first_byte": 0, "source_bytes": None,
             "source_sha256": None, "limit": RAW_LIMIT, "cut": None, "error": None, "counters_error": None, "card": card,
             "batches": None}
        self.kept.append(k)
        first, errors, j, counters = 0, [], None, None
        try:
            j = files["counters"].read_bytes()
            counters = json.loads(j)
            # out_bytes_exact false: the batch was still arriving, and up to 24 B of padding may follow its last record
            k["batches"] = [{x: b.get(x) for x in ("batch", "out_bytes", "out_bytes_exact")} for b in counters["batches"]]
            if m := re.search(r"batch (\d+)", why):     # the records are batch after batch: where the one it names begins
                first = sum(b["out_bytes"] for b in counters["batches"][:int(m[1])])
        except (OSError, ValueError, KeyError, TypeError) as e:
            errors.append(f"not read: {type(e).__name__}: {e}")
        try:
            for c, x in card_errors(counters).items() if counters is not None else ():
                also(bad, c, f"km_host's counters: {x}")
        except (KeyError, TypeError) as e:
            errors.append(f"not judged: {type(e).__name__}: {e}")
        try:                            # last: a copy that fails changes nothing of the above
            if j is not None:
                write_atomic(base.with_name(f"{base.name}.counters.json"), j)
        except OSError as e:
            errors.append(f"not kept: {type(e).__name__}: {e}")
        if errors:
            k["counters_error"] = "; ".join(errors)
            why += f"; its counters: {k['counters_error']}"
        try:
            size = k["source_bytes"] = raw.stat().st_size
            first = min(first, max(0, size - RAW_LIMIT))
            k["source_sha256"], k["sha256"], k["bytes"] = copy_part(raw, dst, first, RAW_LIMIT)
            k.update(file=str(dst.relative_to(self.evd)), first_byte=first, cut=k["bytes"] < size)
            why += f"; its records: {k['file']}" + f", cut to {k['bytes']} of {size} bytes from byte {first} on" * k["cut"]
        except OSError as e:
            k["error"] = f"{type(e).__name__}: {e}"
            why += f"; its records could not be kept: {k['error']}"
        return why

    def host_run(self, c, name, step, row, side, trace):
        site, card, exp = self.site, self.card, self.exp[c.name]
        db, reads, small = self.db[c.db], self.reads[c.name], c in self.first.values()
        ramp = () if small else self.a.batch_ramp
        row.update(index=c.index_label or c.index, hash_k2d_sha256=db.sha, read_set=c.read_set, cut=c.cut,
                   reads_sha256=" ".join(reads.sha.values()), paired=int(c.paired), batch_frags=self.a.batch_frags,
                   host_threads=self.a.threads, comparable=int(self.is_baseline_cut(reads.sha)))
        row["loadavg_before"] = site.loadavg()
        row["agentctl_before"], scan0 = self.sample(name, "before")
        calib = card.rd(K.CSR_CALIB)
        row["calib_before"] = f"{calib:#x}"
        files = host_files(self.tmp, name, trace)
        cmd = host_command(site, reads.fq, db.path, db.extid, files, threads=self.a.threads,
                           batch_frags=self.a.batch_frags, trace=trace, ramp=ramp, chunk=self.a.chunk, cut=self.a.ring_cut != "off")
        side.update(command=cmd)
        log = self.evd / "rows" / f"{name}.km_host.log"
        go0, t_start = card.rd(K.CSR_GO_COUNT), time.monotonic_ns()
        if calib != 0xF:
            self.stop("calib", f"CALIB reads {calib:#x} before GO", step)
        try:
            rc = site.run_host(cmd, card, log)
            t_stop = time.monotonic_ns()
            h = read_host(files, trace) if rc in (0, 4) else None
        except HostHung:
            self.gos = None                 # it may still make some
            raise
        except BaseException:
            self.recount(go0)
            raise
        row["loadavg_after"] = site.loadavg()
        row["agentctl_after"], scan1 = self.sample(name, "after")
        row["quiet"] = int(row["loadavg_before"] <= site.quiet_load and scan0 == scan1 == "OTHERS=0")
        side.update(exit=rc, agentctl_scans=[scan0, scan1], t_start_ns=t_start, t_stop_ns=t_stop, go_count_before=go0)
        res, mm, calls = {}, C.Mismatches(), b""
        res["oracle"] = None if self.proved[c.name] else f"{c.proof} does not hold the committed proof for this cut and index"
        if h is None:
            self.recount(go0)
            res.update(self.host_failed(rc, log, files, self.evd / "rows" / name))
        else:
            self.gos += len(h.batches)
            calls, counters = h.calls, C.aggregate(h.per_batch)
            st, buf, _bad = self.look()         # km_host read them after each batch; the card's bits stay until the next GO
            verdict, mm = self.judge(calls, h.trace, counters, h.status | st["raw"], h.kb_status | buf["raw"], buf, exp)
            res.update(verdict)
            how = {"io_threads": h.io_threads, "batch_ramp": h.batch_ramp, "reader": h.reader, "chunk": h.chunk, "ring_cut": h.ring_cut}
            self.host_tool.append({"run": step, **how, "in_starve": counters["IN_STARVE"], "out_stall": counters["OUT_STALL"],
                                   "largest_c2h_read": h.largest_c2h_read})
            row.update(how, batch_ramp=" ".join(map(str, h.batch_ramp)))
            why = [f"{k} is {got} in km_host's stamps, not {want}" for k, got, want in (
                ("threads", h.threads, self.a.threads), ("batch_frags", h.batch_frags, self.a.batch_frags),
                ("batch_ramp", h.batch_ramp, list(ramp)), ("chunk", h.chunk, self.a.chunk),
                ("ring_cut", h.ring_cut, int(self.a.ring_cut != "off"))) if got != want]
            if h.ring_cut and h.pwrites != h.written:
                why.append(f"{h.pwrites} writes for {h.written} transfers, with the cut at the ring's end")
            if h.reader not in ("fast", "exact"):
                why.append(f"reader is {h.reader!r} in km_host's stamps, neither fast nor exact")
            if rc == 4 and not any(res.get(k) for k in ("status", "buffer", "malformed", "oversize", "overrun")):
                why.append("km_host exit 4 (the card reported an error), and none is in its counters")
            res["host"] = "; ".join(why) or None
            rated = h.reader == "fast" and not small
            if small:
                side["no_rate"] = "a small run: no rate"
            if h.reader != "fast":
                side["no_rate"] = f"km_host read this input with its reader `{h.reader}` (one thread, slow): no rate"
                self.no_rate.append(step)
                self.log(f"{step}: {side['no_rate']}")
            self.fill(row, calls, counters, exp, mm, res)
            e2e = (h.t1_ns - h.t0_ns) / 1e9
            beats, gap = self.hb.window(h.t0_ns, h.t1_ns)
            st, eng = C.stamp_rule(h.transfers, self.a.chunk, h.t1_ns - h.t0_ns), counters["ENG_CYC"] / self.f_aclk
            row.update(batches=len(h.batches), e2e_s=e2e, max_heartbeat_gap_s=gap,
                       max_stamp_gap_s="" if st.max_gap_s is None else st.max_gap_s,
                       median_stamp_gap_s="" if st.median_gap_s is None else st.median_gap_s)
            if rated and not trace:         # the output pass gives a time, never a rate
                row.update(e2e_seq_per_s=exp.n / e2e, e2e_bases_per_s=counters["BASES"] / e2e)
            unstamped = sorted(set(range(len(h.batches))) - {t["batch"] for t in h.transfers})
            why = [f"heartbeat gap {gap:.3f} s"] * (gap > HEARTBEAT_GAP_S) + \
                  [f"transfer gap {st.max_gap_s} s against a median of {st.median_gap_s} s"] * (not st.ok) + \
                  ["no two consecutive full transfers: the transfer-stamp rule could not be judged"] * \
                  (not st.gaps and not small) + \
                  [f"no transfer stamps for batches {unstamped[:8]}"] * bool(unstamped) + \
                  [f"engine time {eng:.6f} s is longer than the pass, {e2e:.6f} s"] * (eng > e2e)
            res["freeze"] = "; ".join(why) or None
            if small and not st.gaps:
                side["stamp_rule"] = "not judged: a small run has no two consecutive full transfers; the heartbeat was judged"
            if trace and "call" in res:
                row["output_ok"], res["output"] = self.check_output(c, files["out"])
            side.update(counters=counters, counters_per_batch=h.batches, calls_sha256=hashlib.sha256(calls).hexdigest(),
                        stamp_gaps=st.gaps, **self.derived(counters, exp, rated))
            (self.evd / "rows" / f"{name}.heartbeat.txt").write_text("".join(f"{x}\n" for x in beats))
            for k in ("stamps", "counters"):
                (self.evd / "rows" / f"{name}.{k}.json").write_bytes(files[k].read_bytes())
        self.close_pass(name, step, row, side, res, mm, calls, "output" if trace else "host",
                        C.Reference.of_reads(db.path, reads.fq))
        for f in (*files.values(), Path(f"{files['calls']}.trace")):
            if f.is_relative_to(self.tmp):
                f.unlink(missing_ok=True)

    def check_output(self, c, path):
        """The output file against the oracle's: the sha256 that the committed proof names."""
        got, want = K.sha256_file(path), self.counts[c.name]["oracle_lines_sha256"]
        if got == want:
            return 1, None
        write_atomic(self.evd / "rows" / f"{c.name}.output_head.txt", path.open("rb").read(1 << 20))
        return 0, f"sha256 of the five-column output is {got}, the oracle's is {want}"

    def is_baseline_cut(self, sha):
        return any(set(sha.items()) == {tuple(reversed(ln.split())) for ln in p.read_text().splitlines()}
                   for p in self.site.baselines.glob("gate*/cpu_baseline/*/read_cuts.sha256"))

    # -- a batch from here --------------------------------------------------------------------------------------------
    def run_batch(self, packed, n, trace):
        self.check_signal()
        go0 = self.card.rd(K.CSR_GO_COUNT)
        try:
            rec, info = self.card.run_batch(packed, n, trace)
        except K.BatchTimeout as e:
            self.recount(go0)
            raise K.BatchTimeout(self.diagnose("host", str(e))) from e
        except BaseException:
            self.recount(go0)
            raise
        self.gos += 1
        return (*C.split_stream(rec, trace), info)

    def set_cases(self, name, db):
        """The cases of one database, from files that are the committed ones: MANIFEST.sha256 is in git unchanged, it lists
        every file of the set, and each has its sha256."""
        d = self.site.vectors / name
        manifest = d / "MANIFEST.sha256"
        if not self.site.committed(manifest):
            raise Refused(f"{manifest} is not the committed file")
        listed = {f: sha for sha, f in (ln.split(maxsplit=1) for ln in manifest.read_text().splitlines()
                                        if not ln.startswith("#"))}
        there = {p.relative_to(d).as_posix() for p in d.rglob("*") if p.is_file()} - {manifest.name}
        if there != set(listed):
            raise Refused(f"{d}: its files are not those of MANIFEST.sha256: {', '.join(sorted(there ^ set(listed)))}")
        for f, sha in listed.items():
            if K.sha256_file(d / f) != sha:
                raise Refused(f"{d / f} is not the committed file (MANIFEST.sha256)")
        j = json.loads((d / "cases.json").read_text())
        cases = [c for c in j["cases"] if c["db"] == db]
        meta = j["db_sha256"].get(db, j["db_sha256"])
        return cases, b"".join(bytes.fromhex(c["fragment_hex"]) for c in cases), C.expected_of_cases(cases), {
            "hash_k2d_sha256": meta["hash.k2d"], "reads_sha256": K.sha256_file(d / "cases.json")}

    def vector_sets(self):
        """What this command uses of them. Asked in the preflight, so that a wrong set costs no programming, and again before
        the first load: the tables are read from the same files."""
        if self.a.command == "abort":
            return [("synth", "db", *self.set_cases("synth", "db"))]
        sets = [(name, db, *self.set_cases(name, db)) for name, dbs in SETS.items() for db in dbs]
        n = sum(len(x[2]) for x in sets)
        if n != N_CASES:
            raise Refused(f"the committed sets hold {n} cases, not {N_CASES}")
        return sets

    # -- the commands ---------------------------------------------------------------------------------------------------
    def vectors(self):
        sets = self.vector_sets()
        for name, db, cases, packed, exp, meta in sets:
            self.load(km_load.load_sparse, self.site.vectors / name / db, f"{name}/{db}")
            for p in (1, 2):
                for trace in (True, False):
                    self.vector_pass(f"vectors/{name}/{db}", p, trace, name, db, packed, exp, meta,
                                     cases)
            self.cases += len(cases)
        self.log(f"VECTORS {len(SETS)}/{len(SETS)} sets x 2 runs PASS, {self.cases} cases")
        self.directed()

    def vector_pass(self, run, p, trace, name, db, packed, exp, meta, cases):
        row, side, step = self.base_row(run, p, trace, exp), {}, pass_name(run, p, trace)
        file = f"{run.replace('/', '_')}_t{int(trace)}_p{p}"
        paired = any(c["paired"] for c in cases)
        row.update(index=f"sparse {name}/{db}", read_set=name, cut=db, paired=int(paired), **meta)
        self.card_pass(file, step, row, side, trace, packed, exp, C.Reference.of_cases(self.table.path, cases))

    def small_batch(self, c):
        """One batch of the cut's first fragments through km_card, TRACE on: the engine on the full index without km_host."""
        reads, db, exp = self.reads[c.name], self.db[c.db], self.exp[c.name]
        row = self.base_row(c.name, "batch", True, exp)
        row.update(index=c.index_label or c.index, hash_k2d_sha256=db.sha, read_set=c.read_set, cut=c.cut,
                   reads_sha256=" ".join(reads.sha.values()), paired=int(c.paired))
        self.card_pass(f"{c.name}_pbatch", pass_name(c.name, "batch", True), row, {}, True, reads.packed, exp,
                       C.Reference.of_reads(db.path, reads.fq))

    def card_pass(self, file, step, row, side, trace, packed, exp, ref):
        """One batch through km_card.run_batch, judged as a pass."""
        row.update(waited_s=0, quiet=0)
        with self.attempt(file, step, row, side):
            row.update(loadavg_before=self.site.loadavg(), calib_before=f"{self.card.rd(K.CSR_CALIB):#x}")
            t0 = time.monotonic_ns()
            calls, tr, info = self.run_batch(packed, exp.n, trace)
            t1 = time.monotonic_ns()
            beats, gap = self.hb.window(t0, t1)
            row.update(loadavg_after=self.site.loadavg(), max_heartbeat_gap_s=gap, batch_frags=exp.n, batches=1)
            res, mm = self.judge(calls, tr, info["counters"], info["status"], info["buf"], info["buf"], exp)
            res["freeze"] = f"heartbeat gap {gap:.3f} s" if gap > HEARTBEAT_GAP_S else None
            self.fill(row, calls, info["counters"], exp, mm, res)
            side.update(counters=info["counters"], status=info["status"], buf=info["buf"], heartbeat=beats,
                        calls_sha256=hashlib.sha256(calls).hexdigest())
            self.close_pass(file, step, row, side, res, mm, calls, "vector", ref)

    def directed(self):
        """Fragments of 16,368 (the limit) and 16,369 symbols and one with reserved header bits, in one batch. The first two
        are all N and the third is not scanned: no lookup, no line, so any table serves. Not a row: OVERSIZE and MALFORMED are
        what they must give."""
        self.where = "directed"
        sdb = vecfmt.SparseDb(self.table.path)
        ns = [b"N" * expect_cut.FRAG_MAX_SYM, b"N" * (expect_cut.FRAG_MAX_SYM + 1)]
        e = vecfmt.expected_for(sdb.layout, classify_fragment(sdb, ns[:1], expect_cut.PARAMS), False, None)
        end = vecfmt.trace_record(vecfmt.KIND_END, 0, 0)
        want = bytes.fromhex(e["call_hex"]) + vecfmt.call_record(1, 0, 0, 0, C.FLAGS["oversize"]) + \
            vecfmt.call_record(2, 0, 0, 0, C.FLAGS["malformed"])
        wtr = b"".join(map(bytes.fromhex, e["trace_hex"])) + end + end
        bad = bytearray(pack4(b"ACGT" * 10))
        bad[3] = 1
        packed, runs, wrong = b"".join(map(pack4, ns)) + bytes(bad), [], []
        for trace in (True, False):
            calls, tr, info = self.run_batch(packed, 3, trace)
            cnt = info["counters"]
            got = {k: cnt[k] for k in ("FRAGS_IN", "CALLS_OUT", "BASES", "OVERSIZE", "MALFORMED", "OVERRUN",
                                      "PROBE_OVR", "LOOKUPS", "LINES")}
            exp = {"FRAGS_IN": 3, "CALLS_OUT": 3, "BASES": len(ns[0]), "OVERSIZE": 1, "MALFORMED": 1, "OVERRUN": 0,
                   "PROBE_OVR": [0] * 4, "LOOKUPS": [0] * 4, "LINES": [0] * 4}
            st = C.check_status(info["status"], info["buf"]) + C.check_ring(info["buf"])
            runs.append({"trace": trace, "counters": got, "status": st, "records": [
                {"hex": calls[i:i + 16].hex(), "flags": int.from_bytes(calls[i + 14:i + 16], "little")}
                for i in range(0, len(calls), 16)]})
            if calls != want or (trace and tr != wtr) or got != exp or st:
                wrong.append(f"trace={int(trace)}: {runs[-1]}")
        write_atomic(self.evd / "directed.json", jdump({"ok": not wrong, "want_calls": want.hex(), "runs": runs}))
        if wrong:
            self.stop("call", f"directed fragments (16,368 / 16,369 symbols, MALFORMED): {'; '.join(wrong)}", self.where)
        if (v := self.card.rd(K.CSR_CALIB)) != 0xF:
            self.stop("calib", f"CALIB reads {v:#x} after the directed fragments", self.where)
        self.good_readback()
        self.log("DIRECTED 3 fragments x TRACE on / off as the model")
        self.did("directed")

    def measure(self):
        self.load(self.load_index(self.cfgs[0].db), self.db[self.cfgs[0].db].path, self.cfgs[0].db)
        for c in self.cfgs:
            for p in (1, 2, 3):
                self.host_pass(c, p)
        self.host_pass(self.cfgs[0], "output", trace=True)

    def by_index(self, then):
        for db in dict.fromkeys(c.db for c in self.cfgs):
            self.load(self.load_index(db), self.db[db].path, db)
            then([c for c in self.cfgs if c.db == db])

    def access(self, n=1000):
        """The time of one register read and of one short pread, for the record: no verdict. The simulation takes 16 cycles for
        an access. The pread is of the DDR4, whatever it holds: the output ring is not to be read past KB_OUT_HEAD."""
        def times(fn, n):
            t = []
            for _ in range(n):
                t0 = self.card.monotonic_ns()
                fn()
                t.append(self.card.monotonic_ns() - t0)
            med = float(np.median(t))
            return {"n": n, "median_us": med / 1e3, "max_us": max(t) / 1e3, "median_cycles": med * self.f_aclk / 1e9}
        return {"basis": "monotonic clock around single calls from Python; a pread is of the DDR4 (channel 0, line 0) and "
                         "includes the CALIB read before it",
                "register_read": times(lambda: self.card.rd(K.CSR_SCRATCH), n),
                "short_pread": {str(b): times(lambda: self.card.dma_r(0, b), n // 5) for b in (64, 4096)}}    # noqa: B023

    def bringup(self):
        self.where = "access"
        self.steps["access"] = r = self.access()
        self.log(f"access: register read {r['register_read']['median_us']:.2f} us, pread " + ", ".join(
            f"{b} B {x['median_us']:.2f} us" for b, x in r["short_pread"].items()) + " (medians, information only)")
        self.did(self.where)
        for key, run, nbytes in (("loopback", self.loopback, 64 << 20),
                                 ("loopback_both_ways", self.loopback_both, self.site.link_bytes)):
            self.where = key.replace("_", " ")
            r = run(nbytes, self.a.chunk)
            if key != "loopback":           # what was moved and how it arrived; its times stay out: no rate comes from here
                r = {k: r[k] for k in ("bytes", "chunk", "equal", "write_lag", "ring", "sticky", "tlasts", "write_calls",
                                       "read_calls")}
            self.steps[key] = r
            self.count("host")
            if not r["equal"] or r["sticky"] or r["write_lag"] or r["ring"]:
                self.stop("host", f"{self.where.upper().replace('BOTH WAYS', 'both ways')}: {r}", self.where)
            self.did(self.where)

        def body(cfgs):
            for i in (1, 2, 3):
                self.check_signal()
                self.where = f"readback {i}"
                self.good_readback()
                self.did(self.where)
            small = self.first[cfgs[0].db]
            self.small_batch(small)
            self.host_pass(small, "host")
            for c in cfgs:
                for p in range(1, 11):
                    self.host_pass(c, p)
                self.host_pass(c, "output", trace=True)
        self.by_index(body)

    def rates(self):
        for key, how, run in (("link", "one way", self.loopback), ("link_both_ways", "both ways", self.loopback_both)):
            self.steps[key] = link = []
            for k in range(16, 21):
                self.where = f"link {how} {1 << k}"
                link.append(r := run(self.site.link_bytes, 1 << k))
                self.log(f"link {how}, chunk {r['chunk']}: write {r['write_gb_s']:.3f} GB/s, read {r['read_gb_s']:.3f} GB/s "
                         "in the calls")
                if not r["equal"] or r["sticky"] or r["write_lag"] or r["ring"]:
                    self.stop("host", f"LOOPBACK {how}: {r}", self.where)
                self.did(self.where)
        self.by_index(lambda cfgs: [self.host_pass(c, p) for c in cfgs for p in (1, 2, 3)])

    @staticmethod
    def link_result(card, nbytes, chunk, equal, lag, end, tw, tr):
        """tw, tr: seconds x 1e9 in each write call and (that, beats) in each read call."""
        return {"bytes": nbytes, "chunk": chunk, "equal": equal, "write_lag": lag, "ring": C.check_ring(end),
                "sticky": [n for n in K.KBUF_STICKY if card.buf_status()[n]], "tlasts": end["TLASTS"],
                "write_calls": len(tw), "write_gb_s": nbytes / sum(tw), "write_call_us_median": float(np.median(tw)) / 1e3,
                "read_calls": len(tr), "read_gb_s": nbytes / sum(tr), "read_call_us_median": float(np.median(tr)) / 1e3}

    def loopback(self, nbytes, chunk):
        """nbytes through both rings, one transfer at a time: write, doorbell, read. The rates are bytes over the time inside
        the calls, the CALIB read of each included; a transfer never overlaps another, so nothing here is a two-way rate."""
        card = self.card
        data = np.random.default_rng(nbytes + chunk).integers(0, 256, nbytes, dtype=np.uint8).tobytes()
        b = card.buf_status()
        head, tail = b["IN_HEAD"], b["OUT_TAIL"]
        card.kb_wr(K.KB_CTRL, 1)
        card.kb_wr(K.KB_BATCH_BEATS, nbytes // K.BEAT)
        tw, tr, lag, equal, k = [], [], 0, True, chunk // K.BEAT
        for at in range(0, nbytes, chunk):
            self.check_signal()
            piece, sent, got = data[at:at + chunk], 0, []
            while sent < k:                 # a transfer ends at the ring's end
                n = min(k - sent, K.IN_BEATS - head % K.IN_BEATS)
                t = card.monotonic_ns()
                card.dma_w(K.IN_RING + head % K.IN_BEATS * K.BEAT, piece[sent * K.BEAT:(sent + n) * K.BEAT])
                tw.append(card.monotonic_ns() - t)
                head, sent = (head + n) & K.M32, sent + n
                lag += card.kb_rd(K.KB_IN_WR) != head       # P2-4: the write is counted when pwrite has returned
                card.kb_wr(K.KB_IN_HEAD, head)
            while k:
                if not card._poll(lambda: card.kb_rd(K.KB_OUT_HEAD) != tail, 1.0):
                    raise K.CardError(f"LOOPBACK: no output at beat {tail}; {card.buf_status()}")
                n = min((card.kb_rd(K.KB_OUT_HEAD) - tail) & K.M32, K.OUT_BEATS - tail % K.OUT_BEATS)
                t = card.monotonic_ns()
                got.append(card.dma_r(K.OUT_RING + tail % K.OUT_BEATS * K.BEAT, n * K.BEAT))
                tr.append(card.monotonic_ns() - t)
                tail = (tail + n) & K.M32
                card.kb_wr(K.KB_OUT_TAIL, tail)
                if sum(map(len, got)) >= chunk:
                    break
            equal = equal and b"".join(got) == piece
        end = card.buf_status()
        card.kb_wr(K.KB_CTRL, 0)
        return self.link_result(card, nbytes, chunk, equal, lag, end, tw, tr)

    def loopback_both(self, nbytes, chunk):
        """nbytes through both rings with writes and reads at the same time, as km_host moves them: a second thread writes, this
        one reads, each through its own buffer. LOOPBACK makes the output out of the input, so over the whole time both
        directions move the same bytes: wall_gb_s is that rate for each. write_gb_s and read_gb_s are bytes over the time
        inside the calls, while the other direction is loaded; overlap is the part of the shorter side's call time during which
        a call of the other side ran as well. Python threads: a lower bound on the link, not its limit."""
        card = self.card
        data = np.random.default_rng(nbytes + chunk + 1).integers(0, 256, nbytes, dtype=np.uint8).tobytes()
        b = card.buf_status()
        beats, k, tail, end_beat = nbytes // K.BEAT, chunk // K.BEAT, b["OUT_TAIL"], (b["OUT_TAIL"] + nbytes // K.BEAT) & K.M32
        card.kb_wr(K.KB_CTRL, 1)
        card.kb_wr(K.KB_BATCH_BEATS, beats)
        stop, errors, lag, writes, reads, got = threading.Event(), [], [0], [], [], []

        def space(head, n):
            return K.IN_BEATS - ((head - card.kb_rd(K.KB_IN_TAIL)) & K.M32) >= n

        def write():
            head, sent = b["IN_HEAD"], 0
            try:
                while sent < beats:
                    n = min(k, beats - sent, K.IN_BEATS - head % K.IN_BEATS)
                    if not card._poll(lambda: stop.is_set() or space(head, n), 1.0):    # noqa: B023  called at once
                        raise K.CardError(f"LOOPBACK: the input ring stays full at beat {head}; {card.buf_status()}")
                    if stop.is_set():
                        return
                    t = card.monotonic_ns()
                    card.dma_w(K.IN_RING + head % K.IN_BEATS * K.BEAT, memoryview(data)[sent * K.BEAT:(sent + n) * K.BEAT])
                    writes.append((t, card.monotonic_ns()))
                    head, sent = (head + n) & K.M32, sent + n
                    lag[0] += card.kb_rd(K.KB_IN_WR) != head
                    card.kb_wr(K.KB_IN_HEAD, head)
            except BaseException as e:      # noqa: BLE001  raised again by the reading thread
                errors.append(e)
                stop.set()
        reader, failed = self.site.reader_of(card), False
        thread = threading.Thread(target=write, name="km_session link writer")
        try:
            thread.start()
            while tail != end_beat:
                self.check_signal()
                if not reader._poll(lambda: stop.is_set() or reader.kb_rd(K.KB_OUT_HEAD) != tail, 1.0):     # noqa: B023
                    raise K.CardError(f"LOOPBACK: no output at beat {tail}; {reader.buf_status()}")
                if stop.is_set():
                    break
                n = min((reader.kb_rd(K.KB_OUT_HEAD) - tail) & K.M32, K.OUT_BEATS - tail % K.OUT_BEATS, k)
                t = card.monotonic_ns()
                got.append(reader.dma_r(K.OUT_RING + tail % K.OUT_BEATS * K.BEAT, n * K.BEAT))
                reads.append((t, card.monotonic_ns()))
                tail = (tail + n) & K.M32
                reader.kb_wr(K.KB_OUT_TAIL, tail)
        except BaseException:
            failed = True
            stop.set()
            raise
        finally:
            # km_card "Signals": Python runs our stop handler while the other thread is inside a transfer. It only sets the
            # flag, check_signal() above turns that into an exception, and nothing is raised, closed or released before the
            # writer's last transfer has returned
            if thread.ident is not None:
                thread.join()
            if reader is not card:
                reader._bounce.close()
            if failed and errors:           # beside the reader's error, which is on its way: often the cause of it
                e = errors[0]
                self.fail("calib" if isinstance(e, K.NotCalibrated) else "host",
                          f"the writing thread: {type(e).__name__}: {e}", self.where)
        if errors:
            raise errors[0]
        end = card.buf_status()
        card.kb_wr(K.KB_CTRL, 0)
        tw, tr = ([t1 - t0 for t0, t1 in x] for x in (writes, reads))
        both = sum(max(0, min(w1, r1) - max(w0, r0)) for w0, w1 in writes for r0, r1 in reads if r0 < w1 and w0 < r1)
        wall = max(writes[-1][1], reads[-1][1]) - min(writes[0][0], reads[0][0])
        return {**self.link_result(card, nbytes, chunk, b"".join(got) == data, lag[0], end, tw, tr),
                "wall_gb_s": nbytes / wall, "overlap": both / min(sum(tw), sum(tr))}

    # -- ABORT ------------------------------------------------------------------------------------------------------------
    def partial(self, many, trace, r, *, beats_in=None, read=True, until_ns=None):
        """A batch as run_batch moves it, left at until_ns, or when nothing moves any more: STALL_NS and STALL_LOOKS. Its end is
        "whole", "cut" (at until_ns) or "stalled". A whole batch is judged here like any other, and so is where a stalled one
        stopped: that is never a host stall, because a batch that a slow host made late still comes to its end. r: its record,
        filled in; `seconds`, from GO to the last record, if whole. -> the records of a batch that is not over: the caller
        judges them (start_of()) after its ABORT, which must not wait for that."""
        card, packed, n, out = self.card, many.packed, many.exp.n, []
        b = card.buf_status()
        beats = len(packed) // K.BEAT
        head, tail, sent, limit = b["IN_HEAD"], b["OUT_TAIL"], 0, beats if beats_in is None else beats_in
        card.write_cfg({"N_FRAGS": n, "CTRL": int(trace)})
        go0 = card.rd(K.CSR_GO_COUNT)
        card.wr(K.CSR_GO, 1)
        if card.rd(K.CSR_GO_COUNT) != (go0 + 1) & K.M32:
            raise K.CardError(f"the card refused GO (STATUS {card.status()['raw']:#x})")
        self.gos += 1
        card.kb_wr(K.KB_BATCH_BEATS, beats)
        t0 = moved = still = card.monotonic_ns()        # the last transfer; the last change that was seen in a ring
        until, looks, end, rings = None if until_ns is None else moved + until_ns, 0, "cut", None
        while True:
            if until is not None and card.monotonic_ns() >= until:
                if card.status()["BUSY"]:
                    break
                until, looks, still = None, 0, card.monotonic_ns()      # it was over in time: brought to its end and judged
            now = card.kb_rd(K.KB_IN_TAIL), card.kb_rd(K.KB_OUT_HEAD)
            if now != rings:
                rings, looks, still = now, 0, card.monotonic_ns()
            k = min(1024, limit - sent, K.IN_BEATS - head % K.IN_BEATS)
            if K.IN_BEATS - ((head - now[0]) & K.M32) < k:
                k = 0
            if k:
                card.dma_w(K.IN_RING + head % K.IN_BEATS * K.BEAT, packed[sent * K.BEAT:(sent + k) * K.BEAT])
                head, sent, moved = (head + k) & K.M32, sent + k, card.monotonic_ns()
                card.kb_wr(K.KB_IN_HEAD, head)
            avail = (now[1] - tail) & K.M32 if read else 0
            if avail:
                avail = min(avail, K.OUT_BEATS - tail % K.OUT_BEATS)
                out.append(card.dma_r(K.OUT_RING + tail % K.OUT_BEATS * K.BEAT, avail * K.BEAT))
                tail, moved = (tail + avail) & K.M32, card.monotonic_ns()
                card.kb_wr(K.KB_OUT_TAIL, tail)
            if k or avail:
                looks, still = 0, moved
                continue
            # BUSY = 0 is the engine's word; the batch's tlast beat in the ring, and nothing after it, shows the end
            if read and sent == beats and not card.status()["BUSY"] and \
                    card.kb_rd(K.KB_TLASTS) == (b["TLASTS"] + 1) & K.M32 and card.kb_rd(K.KB_LAST_HEAD) == tail:
                end = "whole"
                break
            looks += 1
            if looks > STALL_LOOKS and card.monotonic_ns() - still > STALL_NS:
                end = "stalled"
                break
            card.sleep(20e-6)
        r.update(end=end, seconds=(moved - t0) / 1e9 if end == "whole" else None, beats_sent=sent)
        rec = b"".join(out)
        if end == "whole":
            return self.whole(many, trace, rec, r)
        return rec if end == "cut" else self.stalled(many, trace, rec, r, limit < beats, read, tail)

    def whole(self, many, trace, rec, r):
        """A batch that came to its end, judged as one of a pass; its counters say whose time it was."""
        st, buf, _bad = self.look()
        counters = self.card.counters()
        r.update(status=st["raw"], kb_status=buf["raw"], calls_out=counters["CALLS_OUT"],
                 **{k.lower(): counters[k] for k in ("ENG_CYC", "IN_STARVE", "OUT_STALL")})
        calls, tr = C.split_stream(rec[:len(rec) - K.BEAT + buf["LAST_BYTES"]], trace)
        res, _mm = self.judge(calls, tr, counters, st, buf, buf, many.exp)
        self.stop_on({c: why for c, why in res.items() if why}, "a whole batch: ")

    def stalled(self, many, trace, rec, r, input_cut, read, tail):
        """A batch in which nothing moves any more -> its records. It must have stopped where it had to: with its input cut, all
        of that taken and every whole beat of the whole fragments out (tb_km_top, "cut stream"); with
        nobody reading, at a full output ring; and else it never may. BUSY stays 1."""
        st, buf, bad = self.look()
        r.update(status=st["raw"], kb_status=buf["raw"])
        held, why = (buf["OUT_HEAD"] - tail) & K.M32, None
        if not read and held <= K.OUT_BEATS:            # where they lie; OUT_TAIL stays, and with it the ring full
            k = min(held, K.OUT_BEATS - tail % K.OUT_BEATS)
            for at, m in ((tail % K.OUT_BEATS, k), (0, held - k)):
                rec += self.card.dma_r(K.OUT_RING + at * K.BEAT, m * K.BEAT) if m else b""
        if not st["BUSY"]:
            why = "the engine dropped BUSY"
        elif not read:
            why = None if held == K.OUT_BEATS else f"it stopped with {held} of {K.OUT_BEATS} beats in the output ring"
        elif input_cut:
            n = int(np.searchsorted(many.in_ends, r["beats_sent"] * K.BEAT, "right"))       # whole fragments sent
            want = (int(many.out_ends[trace][n - 1]) if n else 0) // K.BEAT
            r.update(beats_out=len(rec) // K.BEAT, beats_out_rtl=want)
            if buf["IN_TAIL"] != buf["IN_HEAD"] or len(rec) // K.BEAT != want:
                why = f"it stopped with {len(rec) // K.BEAT} beats of records out, not {want}"
        else:
            why = f"{r['beats_sent']} of {len(many.packed) // K.BEAT} beats of its input sent, all of its output read"
        if why is None:
            return rec                  # error bits: recovery() finds them
        r["why"] = why = f"a batch never came to its end: {why}; BUSY {st['BUSY']}, STATUS {st['raw']:#x}, km_buf {buf}"
        r["why"] = why = self.diagnose("status", why, bad)
        bad["status"] = "; ".join(filter(None, (bad.get("status"), why)))
        if "buffer" not in bad and (wrong := self.start_of(many, trace, rec)):
            bad["call"] = wrong
        for c in sorted(bad, key=lambda c: c not in CARD_SAYS):
            self.fail(c, bad[c], self.where)
        for c, x in self.recovery(r.setdefault("recovery", {}), natural=True).items():      # the card is not left like that
            if c not in bad:
                self.fail(c, f"the recovery after it: {x}", self.where)
        raise SessionStop

    @staticmethod
    def start_of(many, trace, rec) -> str | None:
        """The records of a batch that was cut off must be the start of the model's stream (rtl.md 2.5; km_mon's partial mode)."""
        want = many.stream[trace]
        m = min(len(rec), len(want))
        if rec[:m] == want[:m] and len(rec) - m < K.BEAT:
            return None
        at = next((i for i in range(m) if rec[i] != want[i]), m) // 8 * 8
        return f"the records of the batch that was cut off differ from the model's at byte {at}: got " \
               f"{rec[at:at + 16].hex()} want {want[at:at + 16].hex()}"

    def time_base(self, many, trace, runs):
        """How long a whole batch takes, moved as partial() moves it -> the median. All of them must come to their end, right in
        every respect. One that a host standing still made late is on record, and counts only by its place in the order."""
        for _ in range(TIME_BASE_RUNS):
            self.check_signal()
            runs.append(r := {"end": None})     # on record also when it ends the session
            self.partial(many, trace, r)
        return float(np.median([r["seconds"] for r in runs]))

    @staticmethod
    def many(cases, times):
        """The cases, `times` over, as one batch: its bytes, what is expected of it, the output stream of either TRACE setting
        and where each fragment ends in both."""
        cases = cases * times
        exp, frags = C.expected_of_cases(cases), [bytes.fromhex(c["fragment_hex"]) for c in cases]
        out = {t: [(exp.trace(f) if t else b"") + exp.call(f) for f in range(exp.n)] for t in (False, True)}
        packed = b"".join(frags)
        return SimpleNamespace(exp=exp, packed=packed + bytes(-len(packed) % K.BEAT), in_ends=np.cumsum([len(f) for f in frags]),
                               stream={t: b"".join(x) for t, x in out.items()},
                               out_ends={t: np.cumsum([len(b) for b in x]) for t, x in out.items()})

    def abort(self):
        [(_name, _db, cases, packed, exp, _m)] = self.vector_sets()
        self.load(km_load.load_sparse, self.site.vectors / "synth" / "db", "synth/db")
        many = self.many(cases, 40)
        self.where = "the time base"
        base, whole = {}, {"trace_0": [], "trace_1": []}        # by TRACE: twice the output and more
        rec = {"time_base_s": {}, "seconds_of_whole_batches": {}, "whole_batches": whole, "runs": (runs := [])}

        def save():
            rec["seconds_of_whole_batches"] = {t: [r.get("seconds") for r in v] for t, v in whole.items()}
            write_atomic(self.evd / "abort.json", jdump(rec))
        try:
            for trace, (t, v) in enumerate(whole.items()):
                base[trace] = rec["time_base_s"][t] = self.time_base(many, bool(trace), v)
        finally:
            save()
        fq, extid = self.tmp / "abort.fastq", self.tmp / "abort_extid.bin"
        km_load.write_extid(vecfmt.SparseDb(self.table.path), extid)
        one = b"".join(b"@r%d\n%s\n+\n%s\n" % (i, s, b"I" * len(s)) for i, s in enumerate(kill_reads(cases)))
        with open(fq, "wb") as f:           # 0.5 GB on tmpfs
            for _ in range(self.site.kill_copies):
                f.write(one)

        def start(run):
            """-> the records of a batch moved from here and not over, else None."""
            i, kind = run["i"], run["kind"]
            run["batch"] = r = {"end": None}
            if kind == "random":
                return self.partial(many, bool(i % 2), r, until_ns=int(self.site.rng.random() * base[i % 2] * 1e9))
            if kind == "input_cut":
                return self.partial(many, False, r, beats_in=len(many.packed) // K.BEAT * (i % 5 + 1) // 7)
            if kind == "output_full":
                return self.partial(many, True, r, read=False)
            if kind == "host_killed":
                self.kill_host(run, fq, extid, cases)
            return None
        for i, kind in enumerate(ABORT_KINDS):
            self.where = step = f"abort {i} {kind}"
            try:
                for draw in range(1, 1 + (RANDOM_DRAWS if kind == "random" else 1)):
                    run = {"i": i, "kind": kind, "draw": draw, "natural_end": False}
                    runs.append(run)
                    got, trace = start(run), kind == "output_full" or kind == "random" and bool(i % 2)
                    self.one_abort(run, runs, packed, exp, lambda: got and self.start_of(many, trace, got))     # noqa: B023
                    if run["busy"]:
                        break
                if i + 1 == ABORT_KINDS.count("random") and (k := sum(x["busy"] for x in runs)) < MIN_RANDOM_BUSY:
                    self.stop("host", f"only {k} of {i + 1} random ABORTs met a running batch in {RANDOM_DRAWS} draws, not "
                                      f"{MIN_RANDOM_BUSY}", step)
            except BaseException as e:
                run["ended_by"] = f"{type(e).__name__}: {e}"
                self.log(f"ABORT {i}/{len(ABORT_KINDS)} recovered")
                raise
            finally:
                save()
            self.did(step)
        self.log(f"ABORT {len({x['i'] for x in runs})}/{len(ABORT_KINDS)} recovered, in {len(runs)} draws")
        self.where = "readback"
        self.good_readback()
        self.did("readback")

    def one_abort(self, run, runs, packed, exp, records):
        """The recovery, judged, then the records that came before it, and the batch after it."""
        i, kind = run["i"], run["kind"]
        bad = self.recovery(run, natural=kind == "random")
        if kind == "random" and not run["busy"]:        # no batch was running: then this one is over, all of it
            done = run["status_before"] >> K.STATUS_BITS["DONE"] & 1
            if not done or run["calls_out"] != run["n_frags"]:
                bad["status"] = "; ".join(filter(None, (bad.get("status"), f"the engine is idle and its batch is not over: DONE "
                                                        f"{done}, CALLS_OUT {run['calls_out']} of {run['n_frags']}")))
        if "WR_LAG" not in bad.get("buffer", "") and (wrong := records()):      # else they say nothing
            bad["call"] = wrong
        why = [bad["host"]] if "host" in bad else []
        if run["natural_end"] and (k := sum(x["natural_end"] for x in runs)) > MAX_NATURAL_ENDS:
            why.append(f"{k} random ABORTs with ABORT_TAIL 0 at the batch's own end: more than {MAX_NATURAL_ENDS} is not chance")
        if kind in ("input_cut", "output_full", "host_killed") and not run["busy"]:
            why.append(f"nothing was running ({kind})")
        calls, tr, info = self.run_batch(packed, exp.n, bool(i % 2))
        res, _mm = self.judge(calls, tr, info["counters"], info["status"], info["buf"], info["buf"], exp)
        self.count(*res)
        verdict = {c: d for c, d in res.items() if d}
        if not verdict:
            verdict = {c: "the check did not run" for c in BATCH_CHECKS if c not in res}
        run.update(problems=[*(bad[c] for c in (*CARD_SAYS, "call") if c in bad), *why], next_batch=verdict)
        for c in (*CARD_SAYS, "call"):
            if c in bad:
                self.fail(c, f"before the ABORT: {bad[c]}", self.where)
        for c, d in verdict.items():
            self.fail(c, f"the batch after it: {d}", self.where)
        if why:
            self.fail("host", "; ".join(why), self.where)
        if run["problems"] or verdict:
            raise SessionStop

    def kill_host(self, run, fq, extid, cases):
        """km_host stopped by SIGTERM just after its first GO. It has 132 MB to send, in two batches (it closes one at a quarter
        of its 256 MB ring): the first, 67 MB, takes 12 ms and more on the link, and only 2 MB of it can be in the card's ring
        before GO. The kill counts only in that first batch, still running. It is made again, KILL_TRIES times at most, if this
        process came too late: the batch is over, all of it (BUSY 0, DONE 1, every CALL out), or a later GO was made. Such a GO
        clears what STATUS said of the batch before it, and km_host may not have told what it saw there, so that try can
        never pass. Every try is judged in all the rest: error bits, recovery, and the records if km_host finished. The BUSY
        that counts at the last try is the one recover() reads next."""
        run["kills"] = kills = []
        for k in range(KILL_TRIES):
            self.check_signal()
            kills.append(this := {})
            this["exit"], gos = self.kill_once(f"abort_{run['i']}" + f"_try{k + 1}" * bool(k), fq, extid, this, cases)
            st, buf, bad = self.look()
            this.update(gos=gos, busy=st["BUSY"], status=st["raw"], kb_status=buf["raw"])
            if st["BUSY"] and gos == 1:
                return
            if not st["BUSY"]:
                c = self.card.counters()        # not against N_FRAGS: km_host may have written the next batch's already
                this.update(frags_in=c["FRAGS_IN"], calls_out=c["CALLS_OUT"])
                if not st["DONE"] or c["FRAGS_IN"] != c["CALLS_OUT"]:
                    bad["status"] = "; ".join(filter(None, (
                        bad.get("status"), f"the engine is idle and its batch is not over: DONE {st['DONE']}, FRAGS_IN "
                        f"{c['FRAGS_IN']}, CALLS_OUT {c['CALLS_OUT']}")))
            if not bad and k + 1 == KILL_TRIES and gos == 1:
                return                  # one_abort: nothing was running
            this["recovery"] = {}
            bad = {**self.recovery(this["recovery"]), **bad}
            self.stop_on(bad, "after a kill that came too late: ")
        self.stop("host", f"{KILL_TRIES} kills, and the last came after {gos} GOs of km_host, not one: what the card reported of "
                          "the batches before is lost", self.where)

    def kill_once(self, name, fq, extid, this, cases) -> tuple[int, int]:
        """-> (km_host's exit, the GOs it made)."""
        go0 = self.card.rd(K.CSR_GO_COUNT)
        files = host_files(self.tmp, name, False)
        cmd = host_command(self.site, [fq], None, extid, files, threads=self.a.threads, batch_frags=262_144, trace=False)
        log = self.evd / f"{name}.km_host.log"
        try:
            rc = self.site.run_host(cmd, self.card, log, lambda: self.card.rd(K.CSR_GO_COUNT) != go0)
        except HostHung:
            self.gos = None
            raise
        except BaseException:
            self.recount(go0)
            raise
        gos = (self.card.rd(K.CSR_GO_COUNT) - go0) & K.M32
        self.gos += gos
        said = f"km_host was to be stopped in mid-run and ended with {rc}; see {log}"
        busy = self.card.status()["BUSY"]
        if rc == 0 and not busy:        # it had finished, too late as well: judged as any finished run
            self.finished_kill(files, cases, gos, this, said)
        if rc == -signal.SIGTERM:
            text = log.read_text(errors="replace") if log.exists() else ""
            told, odd = told_bits(text)
            if odd:
                also(told, "host", odd)
            if told:                    # of the batches before the one it was stopped in: no further try may drop that
                for c, x in self.look()[2].items():
                    also(told, c, x)
                self.stop_on(told, f"{said}: ")
        if rc == -signal.SIGTERM or rc == 0 and not busy:
            for f in files.values():    # a finished run's files: 4 MB and more on tmpfs
                if f.is_relative_to(self.tmp):
                    f.unlink(missing_ok=True)
            return rc, gos
        said += f" (BUSY {busy})"
        errors = {}
        if rc == 4:
            with contextlib.suppress(OSError, ValueError, KeyError, TypeError):     # then its exit has no reason: `host`
                errors = card_errors(json.loads(files["counters"].read_text()))
        if errors:
            self.stop_on({**errors, **self.look()[2]}, f"{said}: ")
        self.stop_on(self.host_failed(rc, log, files, self.evd / name), f"{said}: ")
        raise AssertionError("host_failed names a check")

    def finished_kill(self, files, cases, gos, this, said):
        h, exp = read_host(files, False), self.kill_expected(cases)
        st, buf, _bad = self.look()
        res, _mm = self.judge(h.calls, None, C.aggregate(h.per_batch), h.status | st["raw"], h.kb_status | buf["raw"], buf, exp)
        if len(h.batches) != gos:
            res["host"] = f"it reports {len(h.batches)} batches, and GO_COUNT rose by {gos}"
        this["checks"] = {c: why or "ok" for c, why in res.items()}
        self.stop_on({c: why for c, why in res.items() if why}, f"{said}: ")

    def kill_expected(self, cases):
        """The model on the reads of the killed km_host, which are the same few over and over: computed once, if ever needed."""
        if self.of_kill is None:
            sdb, few = vecfmt.SparseDb(self.table.path), []
            with vecfmt.patched_lookup():       # the lookup in a sparse image; the N after a read add no lookup to it
                for s in kill_reads(cases):
                    res = classify_fragment(sdb, [s], expect_cut.PARAMS)
                    few.append({"expected": vecfmt.expected_for(sdb.layout, res, False, None), "seq_lens": [len(s)]})
            one, times = C.expected_of_cases(few), self.site.kill_copies
            calls = np.tile(np.frombuffer(one.calls, "<u4").reshape(-1, 4), (times, 1))
            calls[:, 0] = np.arange(len(calls))
            self.of_kill = expect_cut.Expected(
                one.n * times, {k: [x * times for x in v] if isinstance(v, list) else v * times for k, v in one.counts.items()},
                calls.tobytes(), np.tile(one.chan_mask, times))
        return self.of_kill

    # -- the session --------------------------------------------------------------------------------------------------------
    def guarded(self, fn):
        """Run fn; every way it can end becomes a recorded failure. What is not an Exception (and not SystemExit, which some
        library's refusal raises) leaves run() again, after the record is written."""
        try:
            fn()
        except SessionStop:
            pass
        except BaseException as e:          # noqa: BLE001
            self.record(e)
            if not isinstance(e, (Exception, SystemExit)):
                self.raised = self.raised or e

    def missing(self) -> list[tuple[str, str]]:
        """What a session without a failed check still lacks to be complete: [(check, why)]."""
        names = [s.name for s in self.plan]
        if self.done != names:
            left = list((Counter(names) - Counter(self.done)).elements())
            extra = list((Counter(self.done) - Counter(names)).elements())
            return [("host", f"{len(self.done)} steps ran of {len(names)} planned; not run: {', '.join(left) or '-'}; "
                             f"not planned: {', '.join(extra) or '-'}")]
        out = [(c, f"the check did not run as often as planned: {self.checks_run[c]} of {n}" if self.checks_run[c]
                else "the check did not run") for c, n in expected_checks(self.a.command, self.plan).items()
               if self.checks_run[c] < n]
        passes = [s.name for s in self.plan if s.kind in ("vector", "host", "output")]
        rows = [pass_name(r["run_id"], r["pass"], r["trace"]) for r in self.rows]
        if rows != passes:
            out.append(("host", f"{len(rows)} rows for {len(passes)} planned passes"))
        out += [("host", f"the row {n} has readback_ok {r['readback_ok']!r}, failed_checks {r['failed_checks']!r}")
                for n, r in zip(rows, self.rows) if r["readback_ok"] != 1 or r["failed_checks"]]
        if self.a.command == "vectors" and self.cases != N_CASES:
            out.append(("host", f"{self.cases} cases passed, not {N_CASES}"))
        return out

    def conclude(self):
        """The last act. Until here valid is 0; it becomes 1 only for a session shown to be complete."""
        if not self.failures and self.signal:
            self.fail("host", f"Interrupted: {self.signal} arrived before the session's end")
        if not self.failures:
            for check, why in self.missing():
                self.fail(check, why)
        if not self.failures:
            self.valid = 1
            try:
                self.write()
            except BaseException:
                self.valid = 0
                raise

    def run(self) -> int:
        self.evd.mkdir(parents=True, exist_ok=True)
        (self.evd / "rows").mkdir()
        self.plan = planned(self.a.command, self.cfgs, self.site.first_pairs)

        def body():
            self.write()
            self.check_inputs()
            self.hb = Heartbeat(self.tmp / "heartbeat")
            self.site.heartbeat_pid = self.hb.pid
            self.open()
            getattr(self, self.a.command)()
        self.guarded(body)
        self.where = "the session's end"
        if self.card is not None and self.start is not None:
            self.guarded(self.finish)
        self.guarded(self.end_state)
        if self.card is not None:
            self.guarded(self.card.close)       # keeps the lock under a child that hangs
        if self.hb:
            self.guarded(self.hb.stop)
        self.closed = True
        self.guarded(self.conclude)
        if not self.valid:
            self.guarded(self.write)
        verdict = "PASS" if self.valid else "VOID: " + " ".join(self.failed_checks)
        self.log(f"SESSION {self.a.command} {verdict} rows={len(self.rows)}")
        if self.state:
            self.log(f"LEFT ON THE CARD: {self.state.get('left')}")
        if self.raised:
            raise self.raised
        return 0 if self.valid else 1


def parse(argv):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("command", choices=("bringup", "vectors", "rates", "abort", "measure"))
    ap.add_argument("--bit", required=True)
    ap.add_argument("--expect-sha256", required=True)
    ap.add_argument("--evd", required=True)
    ap.add_argument("--no-program", action="store_true")
    ap.add_argument("--config", action="append", metavar="NAME", help="repeatable; default: the command's own list")
    ap.add_argument("--threads", type=int, help="km_host's threads (measure: required; else 8)")
    ap.add_argument("--batch-frags", type=int, default=262_144)
    ap.add_argument("--batch-ramp", type=ramp_of, default=(), metavar="N,N,...", help="the fragments of km_host's first "
                    "batches, the same for every pass (default: no ramp)")
    ap.add_argument("--chunk", type=int, choices=CHUNKS, help=f"bytes of km_host's host-to-card transfers, the same for every pass (default {CHUNK})")
    ap.add_argument("--ring-cut", choices=("on", "off"), help="km_host ends a transfer at the input ring's end (default: on); off: "
                    "it writes across it in two pieces, as until 2026-12-24")
    ap.add_argument("--quiet-load", type=float, help="the 1-minute load up to which the host counts as quiet, for the settle rule and the "
                    "column `quiet` (default 4.0, ruling K-26); recorded in session.json")
    ap.add_argument("--prep-cache", choices=("use", "verify", "off"), default="use", help="the kept preparation of an index "
                    "(km_load): use it, prepare anew and compare, or neither read nor write it")
    return ap.parse_args(argv)


def main(argv=None, site=None) -> int:
    s = Session(parse(argv), site or Site())

    def flag(sig, _frame):
        s.signal = signal.Signals(sig).name
    old = {sig: signal.signal(sig, flag) for sig in sorted(K.STOP_SIGNALS)}
    try:
        try:
            s.preflight()
            s.stage()
            s.check_signal()
        except (Refused, Interrupted, OSError, ValueError, KeyError, K.CardError) as e:
            what = "" if isinstance(e, Refused) else f"{type(e).__name__}: "
            print(f"km_session: refused: {what}{e}", file=sys.stderr, flush=True)
            return 2
        return s.run()
    finally:
        if s.tmp:
            shutil.rmtree(s.tmp, ignore_errors=True)
        for sig, h in old.items():
            signal.signal(sig, h)


if __name__ == "__main__":
    sys.exit(main())
