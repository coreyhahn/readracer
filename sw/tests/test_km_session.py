# SPDX-License-Identifier: Apache-2.0
"""sw/km_session.py on the fake card. The host tool is played by FakeHost, which reads and writes km_host's files and
drives the fake; test_real_km_host runs the real binary on its own stub back end. Nothing here is a measurement: the rows
carry the label `fake`."""
import csv
import gc
import hashlib
import itertools
import json
import os
import random
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

import expect_cut
import km_card as K
import km_session as S
from km_fake_card import KmFakeCard
from kmer import vecfmt
from kmer.classify import Params, classify_fragment, output_line
from kmer.k2db import K2Db
from kmer.reads import pack4, read_fragments

CORE = Path(__file__).resolve().parents[2]
MD = (CORE / "MEASUREMENT.md").read_text()
QUIET = "labhost: running\n  agents.slice           active   3 processes  100 MiB\n      agents-fpga.slice/{own}  python\n"
OWN = "run-u1.scope"
OUTSIDE = "  outside the agent slices, over 50 % of a thread averaged over their life (pid, %cpu, command):\n"
CAPTURE = "ffmpeg -loglevel warning -fflags +discardcorrupt -rtsp_transport tcp -i rtsp://<redacted>@192.0.2.7:554/h26"
BATCH = 100


# ------------------------------------------------------------------------------------------------ the stand-ins

class FakeHost:
    """km_host classify: same options, same files, same exit codes."""

    def __init__(self):
        self.calls = 0
        self.before = self.after = lambda k, card, files: None      # hooks; k counts the runs from 1
        self.cmds = []
        self.rc = 0

    def __call__(self, cmd, card, log, stop=None):
        self.calls += 1
        self.cmds.append(cmd)
        assert Path(cmd[0]).name == "km_host" and cmd[1] == "classify" and cmd[cmd.index("--backend") + 1] == "xdma:/dev/xdma0"
        o, i = {}, 2
        while i < len(cmd):
            if cmd[i] == "--trace":
                o["trace"], i = True, i + 1
            else:
                o[cmd[i][2:]], i = cmd[i + 1], i + 2
        trace, files = o.get("trace", False), {k: Path(o[k]) for k in ("out", "calls", "stamps", "counters")}
        self.before(self.calls, card, files)
        if stop:                                                    # killed by the session in mid-run
            frags = list(itertools.islice(read_fragments([o["fq1"]]), 50))
            packed = b"".join(pack4(f[0].seq) for f in frags)
            card.write_cfg({"N_FRAGS": 50})
            card.wr(K.CSR_GO, 1)
            card.kb_wr(K.KB_BATCH_BEATS, -(-len(packed) // 32))
            head = card.kb_rd(K.KB_IN_HEAD)
            card.dma_w(K.IN_RING + 32 * (head % K.IN_BEATS), packed[:32])
            card.kb_wr(K.KB_IN_HEAD, head + 1)
            assert stop()
            return -signal.SIGTERM
        if self.rc not in (0, 4):
            return self.rc
        paths = [o["fq1"]] + ([o["fq2"]] if "fq2" in o else [])
        frags = list(read_fragments(paths, paired=len(paths) == 2))
        t0, calls, tr, batches, transfers = time.monotonic_ns(), [], [], [], []
        ramp, at = [int(x) for x in o.get("batch-ramp", "").split(",") if x], 0
        for b in itertools.count():
            size = ramp[b] if b < len(ramp) else int(o["batch-frags"])
            if not (part := frags[at:at + size]):
                break
            rec, info = card.run_batch(b"".join(pack4(*(m.seq for m in f)) for f in part), len(part), trace)
            c, t = S.C.split_stream(rec, trace)
            calls += [(at + i).to_bytes(4, "little") + c[16 * i + 4:16 * i + 16] for i in range(len(part))]
            tr.append(t or b"")
            flat = {}
            for n, v in info["counters"].items():
                flat.update({f"{n}{i}": x for i, x in enumerate(v)} if isinstance(v, list) else {n: v})
            batches.append({"batch": b, "n_frags": len(part), "status": info["status"]["raw"],
                            "kb_status": info["buf"]["raw"], **flat})
            at += len(part)
            transfers += [{"batch": b, "bytes": int(o["chunk"]), "full": True, "t_ns": t0 + 1_000_000 * b + 91_000 * i}
                          for i in range(4)] + [{"batch": b, "bytes": 640, "full": False, "t_ns": t0 + 1_000_000 * b + 280_000}]
        time.sleep(0.01)
        t1 = time.monotonic_ns()
        files["calls"].write_bytes(b"".join(calls))
        if trace:
            Path(f"{files['calls']}.trace").write_bytes(b"".join(tr))
            db = K2Db(re.search(r"--db (\S+)", o["escalate-cmd"])[1])
            files["out"].write_bytes(b"".join(
                output_line(db, f[0].id, [len(m.seq) for m in f],
                            classify_fragment(db, [m.seq for m in f], Params())).encode("latin-1") + b"\n" for f in frags))
        else:
            assert str(files["out"]) == "/dev/null"
        files["counters"].write_text(json.dumps({"n_frags": len(frags), "batches": batches,
                                                 "writer": {"pwrites": len(transfers) + (o["ring-cut"] == "0"), "chunks": [[]] * len(transfers)},
                                                 "reads": {"calls": 3, "largest": 4096}}))
        files["stamps"].write_text(json.dumps({"t0_ns": t0, "t1_ns": t1, "threads": int(o["threads"]),
                                               "batch_frags": int(o["batch-frags"]), "batch_ramp": ramp, "io_threads": 2,
                                               "reader": "fast", "chunk": int(o["chunk"]), "ring_cut": int(o["ring-cut"]),
                                               "transfers": transfers}))
        self.after(self.calls, card, files)
        return self.rc


def memoised(card):
    """The fake keeps no model results across batches; for one table and constant parameters they do not change."""
    real, memo = card._classify, {}

    def classify(frag):
        k = (bytes(frag), card.cfg.get(K.CSR_CTRL, 0))
        if k not in memo:
            memo[k] = real(frag)
        return memo[k]
    card._classify = classify
    return card


def changed(site, fn):
    """fn(card) on every card the site opens."""
    opened = site.open_card

    def open_card(*a):
        card = opened(*a)
        fn(card)
        return card
    site.open_card = open_card


class FakeSite(S.Site):
    label = "fake"
    link_bytes = 4 << 20
    kill_copies = 2
    first_pairs = 20

    def __init__(self, root, configs=(), **fake):
        super().__init__()
        self.root, self.configs, self.fake_args = root, {c.name: c for c in configs}, fake
        self.measure_default = self.bringup_default = self.rates_default = tuple(self.configs)
        self.shm = root / "shm"
        self.shm.mkdir(exist_ok=True)
        self.programmed = root / "programmed.json"
        self.evidence = root / "evidence"
        self.prep_cache = root / "prep_cache"
        self.card = None
        self.programmings, self.slept, self.host = 0, [], FakeHost()
        self.load, self.status_text = [0.5], QUIET.format(own=OWN)
        self.kernel, self.history = [], ["2026-12-21T00:00:00Z pcie checkout  project=kmer"]
        self.rng = random.Random(1)
        self.now, self.stale = 0.0, None

    def monotonic(self):
        return self.now

    def host_problem(self):
        return self.stale

    def card_numa_node(self):
        return 1

    def need_checkout(self):
        pass

    def open_card(self, bit, sha, program_log, log):
        if bit is not None:
            self.programmings += 1
            old, self.card = self.card, KmFakeCard(version=0xABCD0123, **self.fake_args)
            Path(program_log).write_text("PROGRAM_OK\n")
        assert self.card is not None
        self.card.closed = False
        return self.card

    def run_host(self, cmd, card, log, stop=None):
        return self.host(cmd, card, log, stop)

    def sleep(self, s):
        self.slept.append(s)
        self.now += s

    def loadavg(self):
        return self.load.pop(0) if len(self.load) > 1 else self.load[0]

    def agentctl_status(self):
        return self.status_text

    def own_unit(self):
        return OWN

    def kernel_cursor(self):
        return "cursor"

    def kernel_lines(self, cursor):
        assert cursor == "cursor"
        return self.kernel

    def card_history(self):
        return list(self.history)

    def committed(self, path):
        return Path(path).is_file()

    def mig_readback(self, ltx, card, log):
        log.write_text("MIG_DONE\n")
        return None

    def reader_of(self, card):
        """The fake is one object without threads: every primitive of it under one lock."""
        lock = threading.RLock()
        for name in ("rd", "wr", "_dma_w", "_dma_r"):
            def locked(*a, _fn=getattr(card, name)):
                with lock:
                    return _fn(*a)
            setattr(card, name, locked)
        return card


@pytest.fixture(scope="session")
def small_cut(tmp_path_factory, synth_dbs, vector_cases):
    """120 pairs and the same mates 1 as a single-end cut, on the `small` synthetic database."""
    d = tmp_path_factory.mktemp("cut")
    seqs = [vecfmt.parse_fragment(c["fragment_hex"])[0] for c in vector_cases("synth", "db")]
    for m, part in ((1, seqs[:120]), (2, seqs[120:240])):
        (d / f"c_{m}.fastq").write_bytes(b"".join(b"@r%d/%d\n%s\n+\n%s\n" % (i, m, s, b"I" * len(s))
                                                  for i, s in enumerate(part)))
    out = {}
    for name, fq in (("pairs", (d / "c_1.fastq", d / "c_2.fastq")), ("singles", (d / "c_1.fastq",))):
        c = expect_cut.run(synth_dbs["small"], fq, d / name, jobs=1, trace=True)
        n = FakeSite.first_pairs                                    # the small steps of `bringup`: the same files, cut short
        (d / f"head_{name}").mkdir()
        for f in fq:
            (d / f"head_{name}" / f.name).write_bytes(b"".join(f.read_bytes().splitlines(True)[:4 * n]))
        expect_cut.run(synth_dbs["small"], [d / f"head_{name}" / f.name for f in fq], d / f"{name}_first{n}", jobs=1, trace=True)
        proof = d / f"{name}.sha256"
        proof.write_text(f"{c['oracle_lines_sha256']}  oracle_t1.txt\n")
        out[name] = S.Config(name, "synthetic", "first_120", fq, "small", synth_dbs["small"], d / name, proof, None)
    return out


IP = "proj/kmer.gen/sources_1/bd/bd/ip"
GATED = [f"{IP}/{b}/{b}{end}" for b in ("bd_kmer_0_0", "bd_kbuf_0_0") for end in ("_sim_netlist.v", ".dcp")]


def gate_record(d):
    """netlist_gate.ok as synth/scripts/gates.sh's write_netlist_record writes it."""
    def sha(f):
        return hashlib.sha256((d / f).read_bytes()).hexdigest()
    return ("NETLIST_GATE OK\nformat: 1\n" + "".join(f"{sha(f)}  {f}\n" for f in GATED) + "parts: rams sets batch buf\n"
            f"rtl_snapshot: {sha('inputs/rtl.sha256')}\nbuild: out_build\nwritten: now\nscripts: x\nbasis: a test\n")


def make_build(root):
    """A build directory as launch_build.sh leaves it."""
    d = root / "out_build"
    d.mkdir()
    (d / "kmer.bit").write_bytes(b"bits")
    (d / "VERSION").write_text("abcd0123\n")
    (d / "checks.log").write_text("MIG_DQTERM: 4 channels 352 ports OK (RTT_60)\nCHECKS_OK\n")
    (d / "bitstream.sha256").write_text(f"{hashlib.sha256(b'bits').hexdigest()}  /x/out_build/kmer.bit\n# copy of bd_wrapper.bit\n")
    for f in [*GATED, "inputs/rtl.sha256"]:
        (d / f).parent.mkdir(parents=True, exist_ok=True)
        (d / f).write_text(f"{f}\n")
    (d / "netlist_gate.ok").write_text(gate_record(d))
    return SimpleNamespace(bit=d / "kmer.bit", sha=hashlib.sha256(b"bits").hexdigest(), dir=d)


@pytest.fixture
def build(tmp_path):
    return make_build(tmp_path)


@pytest.fixture(scope="session")
def passed_vectors(tmp_path_factory):
    """The folder of a vector-set session that ran and passed, with this build's bitstream."""
    d = tmp_path_factory.mktemp("vec")
    r = session(FakeSite(d), make_build(d), "vectors", name="vec")
    assert r.rc == 0, r.rec["failures"]
    return r.evd


@pytest.fixture
def site(tmp_path, small_cut, build, passed_vectors):
    s = FakeSite(tmp_path, small_cut.values())
    shutil.copytree(passed_vectors, s.evidence / "vec")             # an earlier, passed vector-set session of this bit
    yield s
    s.card = None
    gc.collect()                        # a fake card with its log and rings hangs in cycles of patched methods: 100 MB and more


def session(site, build, command, *extra, name="s", sha=None):
    evd = site.evidence / name
    argv = [command, "--bit", str(build.bit), "--expect-sha256", sha or build.sha, "--evd", str(evd),
            "--batch-frags", str(BATCH), "--threads", "4", *extra]
    rc = S.main(argv, site)
    rec = json.loads((evd / "session.json").read_text()) if (evd / "session.json").exists() else None
    rows = list(csv.DictReader(open(evd / "runs.csv", newline=""))) if (evd / "runs.csv").exists() else []
    return SimpleNamespace(rc=rc, rec=rec, rows=rows, evd=evd)


# ------------------------------------------------------------------------------------------------ the documents

def table(head):
    """The rows of MEASUREMENT.md's table under the given header line, as lists of cells."""
    lines = MD[MD.index(head):].splitlines()[2:]
    out = []
    for ln in lines:
        if not ln.startswith("|"):
            break
        out.append([x.strip() for x in ln.strip("|").split(" | ")])
    return out


def test_checks_are_the_documents():
    names = [n for row in table("| Check | Fails when |") for n in re.findall(r"`(\w+)`", row[0])]
    assert sorted(names) == sorted(S.CHECKS) and set(S.DEFERRED) == {"dma", "resident"}


def test_csv_columns(site, build):
    want = []
    for row in table("| column | meaning |"):
        for a, b in re.findall(r"`(\w+)`(…`c3`)?", row[0]):
            want += [f"{a[:-1]}{c}" for c in range(4)] if b else [a]
    assert len(want) > 80 and list(S.COLUMNS) == want
    r = session(site, build, "measure", "--config", "pairs")
    assert (r.evd / "runs.csv").read_text().splitlines()[0].split(",") == want


# ------------------------------------------------------------------------------------------------ a clean session

def test_measure(site, build):
    r = session(site, build, "measure")
    assert r.rc == 0 and r.rec["failed_checks"] == [] and r.rec["valid"] == 1 and site.programmings == 1
    assert [(x["run_id"], x["pass"], x["trace"]) for x in r.rows] == [
        *(("pairs", p, "0") for p in "123"), *(("singles", p, "0") for p in "123"), ("pairs", "output", "1")]
    assert site.card.closed and not list(site.shm.iterdir())
    exp = expect_cut.load_expected(site.configs["pairs"].expected)
    for x in r.rows[:3]:
        assert (x["valid"], x["failed_checks"], x["label"], x["mode"], x["card"]) == ("1", "", "fake", "stream", "CARD0")
        assert int(x["fragments"]) == 120 and int(x["bases"]) == exp.counts["bases"] and int(x["batches"]) == 2
        assert [int(x[f"lines_c{c}"]) for c in range(4)] == exp.counts["lines"]
        assert [int(x[k]) for k in ("kmers", "hit_groups", "call_mismatches")] == [exp.counts["kmers"], exp.counts["hit_groups"], 0]
        assert int(x["classified"]) == exp.counts["oracle_classified"] == 120 - int(x["unclassified"])
        # the engine rate waits for the owner (O1): the resident columns stay empty, the cycles are in every row
        assert x["engine_seq_per_s"] == x["engine_bases_per_s"] == x["host_minus_engine_s"] == "" and int(x["eng_cyc"]) > 0
        assert float(x["e2e_seq_per_s"]) == pytest.approx(120 / float(x["e2e_s"]))
        assert float(x["f_eng_hz"]) == float(x["f_aclk_hz"]) == pytest.approx(250e6, rel=1e-4)
        assert (x["quiet"], x["readback_ok"], x["calib_before"], x["calib_after"]) == ("1", "1", "0xf", "0xf")
        assert float(x["max_heartbeat_gap_s"]) < 1 and float(x["median_stamp_gap_s"]) == pytest.approx(91e-6)
        assert x["version_csr"] == "0xabcd0123" and x["bitstream_sha256"] == build.sha
        assert x["model_identity"] == S.MODEL_IDENTITY and x["resident_readback_ok"] == x["output_ok"] == ""
    assert (r.rows[6]["output_ok"], r.rows[6]["e2e_seq_per_s"]) == ("1", "") and float(r.rows[6]["e2e_s"]) > 0
    side = json.loads((r.evd / "rows" / "pairs_p1.json").read_text())
    e = side["engine_on_stream"]
    assert e["seq_per_s"] == pytest.approx(120 / (int(r.rows[0]["eng_cyc"]) / float(r.rows[0]["f_eng_hz"])))
    assert side["valid"] == 1 and side["failed_checks"] == [] and len(side["counters_per_batch"]) == 2
    assert not re.search(r"figure\s*2", "".join(p.read_text(errors="replace") for p in r.evd.rglob("*") if p.is_file()), re.I)
    assert sum(s >= 60 for s in site.slept) == 7                    # the settle rule before every pass
    for f in ("heartbeat.txt", "agentctl_before.txt", "agentctl_after.txt", "stamps.json", "counters.json"):
        assert (r.evd / "rows" / f"pairs_p1.{f}").stat().st_size > 0
    cmd = site.host.cmds[0]
    assert cmd[cmd.index("--chunk") + 1] == "524288" and cmd[cmd.index("--fq1") + 1].startswith(str(site.shm))


# ------------------------------------------------------------------------------------------------ every check

def edit(path, fn):
    d = json.loads(path.read_text())
    fn(d)
    path.write_text(json.dumps(d))


def on_pass(k, fn, when="after"):
    def arm(site):
        setattr(site.host, when, lambda i, card, files: fn(site, card, files) if i == k else None)
    return arm


def counter(name, by=1):
    return on_pass(2, lambda s, c, f: edit(f["counters"], lambda d: d["batches"][0].update({name: d["batches"][0][name] + by})))


def bits(name, v):
    def go(s, c, f):
        edit(f["counters"], lambda d: d["batches"][1].update({name: d["batches"][1][name] | v}))
        s.host.rc = 4
    return on_pass(2, go)


def wrong_call(s, c, f):
    b = bytearray(f["calls"].read_bytes())
    b[16 * 7 + 4] ^= 1
    f["calls"].write_bytes(b)


def lost_call(s, c, f):
    b = f["calls"].read_bytes()
    f["calls"].write_bytes(b[:16 * 7] + b[16 * 8:])


def wrong_line(s, c, f):
    b = f["out"].read_bytes()
    f["out"].write_bytes(b.replace(b"\t0:", b"\t1:", 1))


def frozen(s, c, f):
    """The sampler stands still for 1.3 s inside the pass."""
    os.kill(s.heartbeat_pid, signal.SIGSTOP)
    time.sleep(1.3)
    os.kill(s.heartbeat_pid, signal.SIGCONT)
    edit(f["stamps"], lambda d: d.update(t1_ns=time.monotonic_ns()))


def late_stamp(s, c, f):
    def late(d):
        d["transfers"][3]["t_ns"] += 11_000_000
        d["transfers"][4]["t_ns"] += 11_000_000
        d["t1_ns"] += 50_000_000
    time.sleep(0.05)
    edit(f["stamps"], late)


def bad_expected(key):
    def arm(site):
        c = site.configs["pairs"]
        d = site.root / "exp"
        shutil.copytree(c.expected, d)
        edit(d / "counts.json", lambda x: x.update({key: "0" * len(x[key])}))
        site.configs["pairs"] = c._replace(expected=d)
    return arm


def no_proof(site):
    p = site.root / "proof"
    p.write_text("0" * 64 + "  oracle_t1.txt\n")
    site.configs["pairs"] = site.configs["pairs"]._replace(proof=p)


FAULTS = {
    "call": on_pass(2, wrong_call), "overrun": counter("OVERRUN"), "malformed": counter("MALFORMED"),
    "oversize": counter("OVERSIZE"), "status": bits("status", 1 << K.ST_READ_ERR), "buffer": bits("kb_status", 1 << 10),
    "aborted": on_pass(2, lambda s, c, f: c.recover(), "before"), "framing": on_pass(2, lost_call),
    "counts": counter("LINES2"), "readback": on_pass(2, lambda s, c, f: c.flip_line(3, 5)),
    "calib": on_pass(2, lambda s, c, f: c.calib(0x7)), "clock": lambda s: s.fake_args.update(f_aclk=240e6),
    "bitstream": lambda s: None, "host": on_pass(2, lambda s, c, f: setattr(s.host, "rc", 1), "before"),
    "oracle": no_proof, "model": bad_expected("model_identity"), "layout": bad_expected("layout_py_blob"),
    "output": on_pass(4, wrong_line), "identity": on_pass(2, lambda s, c, f: setattr(c, "boot_id", "another")),
    "freeze": on_pass(2, frozen), "kernel": lambda s: s.kernel.append("Dec 21 labhost kernel: xdma:engine_status_read: failed"),
}
BEFORE_THE_CARD = ("bitstream", "model", "layout")


def test_every_check_has_a_fault():
    assert set(FAULTS) == set(S.CHECKS) - set(S.DEFERRED)


@pytest.mark.parametrize("check", FAULTS)
def test_every_check_fails_once(site, build, check):
    """One fault, that check alone, the session void, its rows kept with valid = 0."""
    FAULTS[check](site)
    r = session(site, build, "measure", "--config", "pairs", sha="1" * 64 if check == "bitstream" else None)
    assert r.rc == 1 and r.rec["failed_checks"] == [check] and r.rec["valid"] == 0
    assert all(x["valid"] == "0" for x in r.rows)
    if check in BEFORE_THE_CARD:
        assert not r.rows and site.programmings == 0
        return
    assert site.card.closed and not list(site.shm.iterdir())
    named = [x["failed_checks"] for x in r.rows]
    if check in ("clock", "identity", "kernel"):                    # found at the session's start or end
        assert not any(named) and len(r.rows) in (0, 4)
    elif check == "oracle":
        assert named == ["oracle"] * 4                              # recorded, never published
    elif check == "output":
        assert named == ["", "", "", "output"] and r.rows[3]["output_ok"] == "0"
    else:                                                           # pass 2, and the session stops there
        assert named == ["", check] and site.host.calls == 2
    if check == "call":
        exp = expect_cut.load_expected(site.configs["pairs"].expected)
        assert r.rows[1]["call_mismatches"] == "1"
        assert r.rows[1]["mismatch_channels"] == " ".join(map(str, exp.channels_of(7)))
        assert (r.evd / "rows" / "pairs_p2.calls.bin").stat().st_size == 16 * 120
        assert json.loads((r.evd / "rows" / "pairs_p2.json").read_text())["mismatches"][0]["frag"] == 7


@pytest.mark.parametrize("fault", ["go_count", "uptime", "version", "foreign", "programmed", "history_gone", "ours_is_fine"])
def test_identity(site, build, fault):
    def go(s, c, f):
        if fault == "go_count":
            c.go_count += 1
        elif fault == "uptime":
            up = c._up
            c._up = lambda: up() + 400_000_000
        elif fault == "version":
            c.version += 1
        elif fault == "foreign":
            s.history.append("2026-12-21T01:00:00Z pcie takeover  host=labhost project=lz4")
        elif fault == "programmed":
            s.history.append("2026-12-21T01:00:00Z pcie exec      cmd=x/program_fpga.sh b.bit host=labhost project=kmer")
        elif fault == "history_gone":
            s.history.clear()
        else:
            s.history.append("2026-12-21T01:00:00Z pcie exec      cmd=sw/km_session.py host=labhost project=kmer")
    on_pass(2, go)(site)
    r = session(site, build, "measure", "--config", "pairs")
    assert r.rec["failed_checks"] == ([] if fault == "ours_is_fine" else ["identity"])


@pytest.mark.parametrize("fault", ["stamp", "engine_longer"])
def test_freeze_second_checks(site, build, fault):
    if fault == "stamp":
        on_pass(1, late_stamp)(site)
    else:                                                           # 250 M cycles are 1 s, more than the pass took
        counter("ENG_CYC", 250_000_000)(site)
    r = session(site, build, "measure", "--config", "pairs")
    assert r.rec["failed_checks"] == ["freeze"] and r.rows[-1]["failed_checks"] == "freeze"


def test_unexplained_exit_4_is_a_host_error(site, build):
    on_pass(1, lambda s, c, f: setattr(s.host, "rc", 4))(site)
    assert session(site, build, "measure", "--config", "pairs").rec["failed_checks"] == ["host"]


def test_card_error_mid_session(site, build):
    """A DMA error in the readback: recorded as `host`, the session closed properly."""
    def go(s, c, f):
        def dies(g, n):
            raise K.CardError("C2H short read")
        c._dma_r = dies
    on_pass(1, go)(site)
    r = session(site, build, "measure", "--config", "pairs")
    assert r.rc == 1 and r.rec["failed_checks"] == ["host"] and "C2H short read" in json.dumps(r.rec) and site.card.closed
    assert [x["valid"] for x in r.rows] == ["0"]


@pytest.mark.parametrize("sig", [signal.SIGINT, signal.SIGTERM, signal.SIGHUP])
def test_interrupted_session_is_void(site, build, sig):
    """The handler only sets a flag: the pass in hand is finished and judged, then the session ends, void."""
    on_pass(3, lambda s, c, f: os.kill(os.getpid(), sig), "before")(site)
    old = signal.getsignal(sig)
    r = session(site, build, "measure", "--config", "pairs")
    assert r.rc == 1 and r.rec["failed_checks"] == ["host"] and sig.name in r.rec["failures"][0]["detail"]
    assert [(x["valid"], x["failed_checks"], x["readback_ok"]) for x in r.rows] == [("0", "", "1")] * 3
    assert site.host.calls == 3 and site.card.closed and not list(site.shm.iterdir()) and signal.getsignal(sig) == old


def test_late_input_discards_the_records(site, build):
    """WR_LAG with records that look wrong: `buffer` alone, and nothing is said from the records."""
    def go(s, c, f):
        wrong_call(s, c, f)
        edit(f["counters"], lambda d: d["batches"][1].update(kb_status=d["batches"][1]["kb_status"] | 1 << 11))
        s.host.rc = 4
    on_pass(2, go)(site)
    r = session(site, build, "measure", "--config", "pairs")
    assert r.rec["failed_checks"] == ["buffer"] and "WR_LAG" in r.rec["failures"][0]["detail"]
    assert [r.rows[1][k] for k in ("kmers", "classified", "call_mismatches")] == ["", "", ""]


def test_late_input_on_the_card(site, build):
    """The same from the card layer: the fake lets one input write land late."""
    n = []

    def arm(card):
        real = card.run_batch

        def run_batch(*a, **kw):
            n.append(1)
            if len(n) == 2:
                card.write_lag()
            return real(*a, **kw)
        card.run_batch = run_batch
    changed(site, arm)
    r = session(site, build, "vectors")
    assert r.rc == 1 and r.rec["failed_checks"][-1:] == ["buffer"] and "call" not in r.rec["failed_checks"] and len(n) == 2


def test_failed_table_write_ends_the_session(site, build):
    """What landed is unknown: no pass runs on that table, and the card holds none (C = 0) until the next load."""
    changed(site, lambda card: card.dma_error(5))
    r = session(site, build, "measure", "--config", "pairs")
    assert r.rc == 1 and r.rec["failed_checks"] == ["host"] and "errno 5" in r.rec["failures"][0]["detail"]
    assert not r.rows and site.host.calls == 0
    with pytest.raises(K.NoTable):
        site.card.closed = False
        site.card.run_batch(pack4(b"ACGT" * 10), 1, False)


def test_no_checkout_no_session(site, build, monkeypatch, capsys):
    monkeypatch.delenv("CARDCTL_CARD", raising=False)
    monkeypatch.delenv("CARDCTL_PROJECT", raising=False)
    site.need_checkout = S.Site().need_checkout
    r = session(site, build, "measure")
    assert r.rc == 2 and "no checkout, no card" in capsys.readouterr().err and site.card is None and not r.rec


def test_rows_are_invalid_until_the_session_closes(site, build):
    """What a killed session leaves behind must not look valid."""
    seen = []
    def look(s, c, f):
        seen.append([x["valid"] for x in csv.DictReader(open(s.evidence / "s" / "runs.csv", newline=""))])
    on_pass(3, look)(site)
    assert session(site, build, "measure", "--config", "pairs").rc == 0 and seen == [["0", "0"]]


# ------------------------------------------------------------------------------------------------ refusals

@pytest.mark.parametrize("why", ["evd", "no_vectors", "void_vectors", "no_program", "reads", "index", "dqterm",
                                 "two_indexes", "stale_shm", "threads", "unlisted", "listed_as_another", "commented", "no_list", "void",
                                 "stale_host"])
def test_refused_before_the_card(site, build, why, small_cut, capsys):
    extra = []
    if why == "evd":
        (site.evidence / "s").mkdir()
        (site.evidence / "s" / "runs.csv").write_text("x\n")
    elif why == "no_vectors":
        shutil.rmtree(site.evidence / "vec")
    elif why == "void_vectors":
        edit(site.evidence / "vec" / "session.json", lambda d: d.update(valid=0))
    elif why == "no_program":
        extra = ["--no-program"]
    elif why in ("reads", "index"):
        d = site.root / "exp"
        shutil.copytree(site.configs["pairs"].expected, d)
        edit(d / "counts.json", lambda x: x.update(hash_k2d_sha256="0" * 64) if why == "index"
             else x["reads_sha256"].update({"c_1.fastq": "0" * 64}))
        site.configs["pairs"] = site.configs["pairs"]._replace(expected=d)
    elif why == "dqterm":
        (build.dir / "checks.log").write_text("MIG_DQTERM: FAIL 3 of 352 ports\n")
    elif why == "unlisted":
        (build.dir / "bitstream.sha256").write_text(f"{'0' * 64}  /x/kmer.bit\n")
    elif why == "listed_as_another":
        (build.dir / "bitstream.sha256").write_text(f"{build.sha}  /x/other.bit\n")
    elif why == "commented":
        (build.dir / "bitstream.sha256").write_text(f"# {build.sha}  /x/kmer.bit\n")
    elif why == "no_list":
        (build.dir / "bitstream.sha256").unlink()
    elif why == "void":
        (build.dir / "VOID.md").write_text("wrong hash\n")
    elif why == "stale_host":
        site.stale = "km_host is out of date"
    elif why == "two_indexes":
        site.configs["singles"] = site.configs["singles"]._replace(index="main", db=site.root)
    elif why == "stale_shm":
        (site.shm / "km_session.old").mkdir()
    elif why == "threads":
        assert S.main(["measure", "--bit", str(build.bit), "--expect-sha256", build.sha, "--evd",
                       str(site.evidence / "t")], site) == 2
        return
    r = session(site, build, "measure", *extra)
    assert r.rc == 2 and site.programmings == 0 and site.card is None and not r.rec
    said = {"unlisted": "bitstream.sha256", "listed_as_another": "bitstream.sha256", "commented": "bitstream.sha256",
            "no_list": "bitstream.sha256", "void": "VOID.md", "stale_host": "out of date"}.get(why, "")
    assert said in capsys.readouterr().err


@pytest.mark.parametrize("command", ["bringup", "vectors"])
def test_an_unlisted_bitstream_is_refused_by_every_command(site, build, command):
    (build.dir / "bitstream.sha256").write_text("")
    r = session(site, build, command)
    assert r.rc == 2 and site.card is None


def test_the_host_tool_and_the_placement_are_on_record(site, build, tmp_path):
    site.km_host = tmp_path / "km_host"
    site.km_host.write_bytes(b"tool")
    r = session(site, build, "measure", "--config", "pairs")
    assert r.rc == 0 and r.rec["km_host"] == {"path": str(site.km_host), "sha256": hashlib.sha256(b"tool").hexdigest()}
    p = r.rec["placement"]
    assert p["card_numa_node"] == 1 and p["cpu_affinity"] == sorted(os.sched_getaffinity(0))
    ok = build.dir / "netlist_gate.ok"
    assert r.rec["netlist_gate"] == {"path": str(ok), "sha256": hashlib.sha256(ok.read_bytes()).hexdigest()}


def swap(name, old, new):
    def do(d):
        text = (d / name).read_text()
        assert text.count(old) == 1
        (d / name).write_text(text.replace(old, new))
    return do


def without(f):
    """The record without its line of this file."""
    def do(d):
        r = d / "netlist_gate.ok"
        r.write_text("".join(ln for ln in r.read_text().splitlines(True) if not ln.endswith(f"  {f}\n")))
    return do


GATE_FAULTS = {
    "missing": (lambda d: (d / "netlist_gate.ok").unlink(), "no netlist_gate.ok"),
    "empty": (lambda d: (d / "netlist_gate.ok").write_text(""), "no netlist_gate.ok"),
    "partial": (swap("netlist_gate.ok", "GATE OK", "GATE PARTIAL"), "first line"),
    "not_first": (lambda d: (d / "netlist_gate.ok").write_text("\n" + gate_record(d)), "first line"),
    "format": (swap("netlist_gate.ok", "format: 1", "format: 2"), "format 1"),
    "parts_less": (swap("netlist_gate.ok", " buf\n", "\n"), "parts"),
    "parts_more": (swap("netlist_gate.ok", " buf\n", " buf x\n"), "parts"),
    "snapshot": (swap("inputs/rtl.sha256", "rtl", "RTL"), "inputs/rtl.sha256"),
    "no_snapshot": (lambda d: (d / "inputs/rtl.sha256").unlink(), "inputs/rtl.sha256"),
    "void": (lambda d: (d / "VOID").write_text("wrong hash\n"), "VOID"),
    **{f"hash_{Path(f).name}": (lambda d, f=f: (d / f).write_text("another"), "is not the file of the gate") for f in GATED},
    **{f"gone_{Path(f).name}": (lambda d, f=f: (d / f).unlink(), "is not the file of the gate") for f in GATED},
    **{f"entry_{Path(f).name}": (without(f), "does not name") for f in GATED}}


@pytest.mark.parametrize("fault", GATE_FAULTS)
def test_no_bitstream_without_the_netlist_gates_record(site, build, fault, capsys):
    plant, said = GATE_FAULTS[fault]
    S.netlist_gate_record(build.dir)
    plant(build.dir)
    with pytest.raises(S.Refused, match=said):
        S.netlist_gate_record(build.dir)
    r = session(site, build, "bringup")
    assert r.rc == 2 and site.programmings == 0 and site.card is None and not r.rec
    assert said in capsys.readouterr().err


@pytest.mark.parametrize("command", ["vectors", "measure"])
def test_the_netlist_gate_is_asked_by_every_command(site, build, command):
    (build.dir / "netlist_gate.ok").unlink()
    r = session(site, build, command, *(["--config", "pairs"] if command == "measure" else []))
    assert r.rc == 2 and site.card is None


def test_without_the_checking_script_nothing_is_accepted(build, tmp_path, monkeypatch):
    monkeypatch.setattr(S, "GATES", tmp_path / "gates.sh")
    with pytest.raises(S.Refused):
        S.netlist_gate_record(build.dir)


@pytest.mark.parametrize("name, good", [("out_build002_r_Explore", True), ("out_build001_r_ExtraNetDelay_high", False)])
def test_the_real_builds(name, good):
    d = CORE / "synth" / name
    if not (d / "kmer.bit").is_file():
        pytest.skip(f"no {d}: build directories are not committed")
    if good:
        assert S.listed_problem(d / "kmer.bit", hashlib.sha256((d / "kmer.bit").read_bytes()).hexdigest()) is None
        assert S.netlist_gate_record(d)["sha256"] == hashlib.sha256((d / "netlist_gate.ok").read_bytes()).hexdigest()
    else:
        with pytest.raises(S.Refused, match="VOID"):
            S.netlist_gate_record(d)


def test_make_says_whether_km_host_is_current(tmp_path):
    (tmp_path / "Makefile").write_text("build/km_host: main.cc\n\ttouch $@\n")
    (tmp_path / "main.cc").write_text("x")
    (tmp_path / "build").mkdir()
    s = S.Site()
    s.km_host = tmp_path / "build" / "km_host"
    assert "make -C" in s.host_problem()                            # not built
    s.km_host.write_text("")
    os.utime(tmp_path / "main.cc", (1, 1))
    assert s.host_problem() is None
    os.utime(s.km_host, (0, 0))
    assert "out of date" in s.host_problem() and s.km_host.stat().st_mtime == 0         # asked, not built
    (tmp_path / "Makefile").write_text("nonsense\n")
    assert "make -q" in s.host_problem()


@pytest.mark.parametrize("why, error", [("params", "StaleExpected"), ("index", "StaleExpected"), ("calls", "ValueError"),
                                        ("trace", "ValueError"), ("missing", "FileNotFoundError")])
def test_unusable_expected_values_are_refused(site, build, synth_dbs, capsys, why, error):
    """load_expected's three errors, before the card is opened. The index is the one the session loads, not the one that
    counts.json names. (Another model or layout: the checks `model` and `layout`, test_every_check_fails_once.)"""
    d, c = site.root / "exp", site.configs["pairs"]
    shutil.copytree(c.expected, d)
    if why == "params":
        edit(d / "counts.json", lambda x: x.update(params={**x["params"], "minimum_hit_groups": 3}))
    elif why == "index":
        c = c._replace(db=synth_dbs["tiny"])
    elif why == "missing":
        (d / "chan_mask.npy").unlink()
    else:
        b = bytearray((d / f"{why}.bin").read_bytes())
        b[40] ^= 1
        (d / f"{why}.bin").write_bytes(b)
    site.configs["pairs"] = c._replace(expected=d)
    r = session(site, build, "measure", "--config", "pairs")
    assert r.rc == 2 and site.programmings == 0 and site.card is None and not r.rec
    assert f"refused: pairs: {error}" in capsys.readouterr().err and not list(site.shm.iterdir())


# ------------------------------------------------------------------------------------------------ quiet host, settle

@pytest.mark.parametrize("text", [
    "", "(agentctl status failed: rc=1)\n", QUIET.format(own=OWN).replace("running", "PAUSED since x"),
    QUIET.format(own=OWN) + "something new\n", QUIET.format(own=OWN) + OUTSIDE + "      5 87.7  python3 pool.py\n",
    QUIET.format(own=OWN) + OUTSIDE + "(agentctl status failed: rc=1)\n", "labhost: running\n", QUIET.format(own="run-u2.scope")])
def test_agentctl_unparseable_is_not_quiet(site, build, text):
    """Fails closed: valid rows, all of them provisional."""
    site.status_text = text
    r = session(site, build, "measure", "--config", "pairs")
    assert r.rc == 0 and [x["quiet"] for x in r.rows] == ["0"] * 4 and [x["valid"] for x in r.rows] == ["1"] * 4


def test_quiet_needs_both_samples_and_the_load(site, build):
    on_pass(1, lambda s, c, f: setattr(s, "status_text", QUIET.format(own="run-u9.scope")))(site)
    r = session(site, build, "measure", "--config", "pairs")
    assert r.rows[0]["quiet"] == "0"                                # a competitor that started during the pass


def test_the_run_itself_and_the_standing_list_do_not_count(site, build):
    """Ruling K-32. And no host name of a URL reaches the evidence."""
    site.status_text = QUIET.format(own=OWN) + OUTSIDE + f"      {os.getpid()} 60.5  python sw/km_session.py\n      34180 95.1  {CAPTURE}\n"
    r = session(site, build, "measure", "--config", "pairs")
    assert r.rc == 0 and [x["quiet"] for x in r.rows] == ["1"] * 4
    texts = [p.read_text() for p in r.evd.rglob("*") if p.is_file()]
    assert not any("192.0.2.7" in t for t in texts) and sum("rtsp://<host>/h26" in t for t in texts) >= 8


@pytest.mark.parametrize("text, want", [
    ("a rtsp://<redacted>@192.0.2.7:554/h26 b", "a rtsp://<host>/h26 b"), ("http://box.lan", "http://<host>"),
    ("x https://u:p@h/p?u=ftp://k/z y", "x https://<host>/p?u=ftp://<host>/z y"), ("a//b c://", "a//b c://"), ("tcp://10.1", "tcp://<host>")])
def test_hosts_of_urls_are_hidden_alike_by_both_tools(text, want):
    p = subprocess.run(["bash", str(CORE / "sw" / "cpu_baseline.sh"), "--hide-url-hosts"], input=text + "\n", capture_output=True, text=True)
    assert S.hide_url_hosts(text) == want and p.stdout == want + "\n"


def test_settle_counts_the_time_that_passed(site, build):
    """A frozen or late sleep is in waited_s, and in the cap."""
    real = site.sleep

    def slow(s):
        real(s)
        site.now += 295 if s == 5 else 7.25
    site.sleep, site.load = slow, [9.0]
    r = session(site, build, "measure", "--config", "pairs")
    assert site.slept[:4] == [60, 5, 5, 60] and float(r.rows[0]["waited_s"]) == 667.2


def test_a_stop_signal_ends_the_settle(site, build):
    site.load = [9.0]
    s = S.Session(S.parse(["measure", "--bit", str(build.bit), "--expect-sha256", build.sha, "--evd", str(site.root / "e")]), site)
    s.signal, site.sleep = "SIGTERM", lambda _s: None               # Site.sleep returns at once after a signal
    t = threading.Thread(target=s.settle, daemon=True)
    t.start()
    t.join(5)
    assert not t.is_alive()


def test_settle_rule(site, build):
    """60 s, then a poll every 5 s until the load is <= 4.0, for 600 s at most; at the cap the pass runs, provisional."""
    site.load = [9.0, 5.0, 4.0, 4.0]
    r = session(site, build, "measure", "--config", "pairs")
    assert site.slept[:3] == [60, 5, 5] and float(r.rows[0]["waited_s"]) == 70 and r.rows[0]["quiet"] == "1"
    site.load, site.slept = [4.1], []
    site.host = FakeHost()
    r = session(site, build, "measure", "--config", "pairs", name="s2")
    assert site.slept[:121] == [60] + [5] * 120 and site.slept[121] == 60
    assert float(r.rows[0]["waited_s"]) == 660 and r.rows[0]["quiet"] == "0" and r.rows[0]["valid"] == "1"


def test_the_quiet_load_is_an_option_and_is_recorded(site, build):
    site.load = [9.0, 8.0, 7.9, 7.9]
    r = session(site, build, "measure", "--config", "pairs", "--quiet-load", "8.0")
    assert float(r.rows[0]["waited_s"]) == 65 and r.rows[0]["quiet"] == "1"
    assert json.loads((r.evd / "session.json").read_text())["quiet_load"] == 8.0


def test_real_agentctl_sample():
    """The status text of a real host goes through cpu_baseline.sh's parser."""
    own = "run-u28848.scope"
    text = ("labhost: running\n  agents.slice           active   85 processes  155892 MiB\n"
            f"      agents-fpga.slice/{own}       /bin/bash x\n{OUTSIDE}      5 87.7  {CAPTURE}\n")
    assert S.Site().scan_agentctl(text, own) == "OTHERS=0" and S.Site().scan_agentctl(text, "x.scope") == "OTHERS=1"
    assert S.Site().scan_agentctl("", own) == "UNPARSEABLE"
    other = text + "      77 60.0  python x.py\n"
    assert S.Site().scan_agentctl(other, own) == "OTHERS=1" and S.Site().scan_agentctl(other, own, (5, 77)) == "OTHERS=0"


@pytest.mark.parametrize("line, hit", [
    ("labhost kernel: pcieport 0000:80:02.0: AER: Corrected error received", True), ("labhost kernel: PCIe Bus Error: severity=Corrected", True),
    ("labhost kernel: pcieport 0000:80:02.0: pciehp: Slot(2): Link Down", True), ("labhost kernel: xdma:engine_status_read: failed", True),
    ("labhost kernel: igb eno1: NIC Link is Up 1000 Mbps", False), ("labhost kernel: LASERJET ready", False)])
def test_kernel_lines_that_name_the_link(line, hit):
    assert bool(S.KERNEL.search(line)) is hit


# ------------------------------------------------------------------------------------------------ vector sets

def test_vectors_run_twice_no_reprogram(site, build, capsys):
    r = session(site, build, "vectors")
    assert r.rc == 0 and r.rec["failed_checks"] == [] and site.programmings == 1
    assert "VECTORS 5/5 sets x 2 runs PASS, 702 cases" in capsys.readouterr().out
    dbs = ["synth/db", "edge/db_tiny", "edge/db_capped", "layout/db", "paired/db", "real/db"]
    assert [(x["run_id"], x["pass"], x["trace"]) for x in r.rows] == [
        (f"vectors/{d}", p, t) for d in dbs for p in "12" for t in "10"]
    assert sum(int(x["fragments"]) for x in r.rows) == 4 * 702 and {x["valid"] for x in r.rows} == {"1"}
    assert {x["readback_ok"] for x in r.rows} == {"1"} and {x["e2e_s"] for x in r.rows} == {""}
    d = json.loads((r.evd / "directed.json").read_text())           # 16,368 and 16,369 symbols, MALFORMED
    assert [x["flags"] for x in d["runs"][0]["records"]] == [0, 32, 16] and d["ok"]


def test_vectors_engine_read_flip(site, build, vector_cases):
    """One wrong bit in a line as the engine reads it, in one run: `call` alone, the fragment and its channels; the
    readback after it finds the store right."""
    at, n = [], []

    def victim(card):
        """The first lookup on channel 1 that hits its home cell, in a line no earlier lookup has read."""
        seen = set()
        for f, c in enumerate(vector_cases("synth", "db")):
            for (ch, line, probed), home in zip(c["expected"]["lookups"], c["expected"]["lookup_home"]):
                cell = home % 16
                if ch == 1 and probed == 1 and (ch, line) not in seen and any(card.mem.line(ch, line)[4 * cell:4 * cell + 4]):
                    return f, line, 32 * cell
                seen.add((ch, line))

    def arm(card):
        run_batch = card.run_batch

        def flipped(*a, **kw):
            n.append(1)
            if len(n) == 3:
                at.append(victim(card))
                card.flip_read_once(1, *at[0][1:])
            return run_batch(*a, **kw)
        card.run_batch = flipped
    changed(site, arm)
    r = session(site, build, "vectors")
    assert r.rc == 1 and r.rec["failed_checks"] == ["call"] and len(n) == 3
    bad = r.rows[-1]
    assert (bad["run_id"], bad["pass"], bad["trace"], bad["readback_ok"]) == ("vectors/synth/db", "2", "1", "1")
    m = json.loads((r.evd / "rows" / "vectors_synth_db_t1_p2.json").read_text())["mismatches"]
    assert {x["frag"] for x in m} == {at[0][0]} and all(
        1 in x["channels"] and f"located at channel 1 line {at[0][1]} " in x["text"] for x in m)


# ------------------------------------------------------------------------------------------------ the other commands

def test_start_after_dead_host(site, build, vector_cases):
    """The last host tool died in mid-batch: input in the ring, a count queued, records unread. The next session cleans the
    card and is bit-exact, without programming (Review Focus 1)."""
    assert session(site, build, "rates", name="first").rc == 0 and site.programmings == 1
    card = site.card
    frags = b"".join(bytes.fromhex(c["fragment_hex"]) for c in vector_cases("synth", "db")).ljust(1 << 16, b"\0")
    card.write_cfg({"N_FRAGS": 5000})
    card.wr(K.CSR_GO, 1)
    card.kb_wr(K.KB_BATCH_BEATS, 9000)
    card.kb_wr(K.KB_BATCH_BEATS, 7)
    head = card.kb_rd(K.KB_IN_HEAD)
    card.dma_w(K.IN_RING + 32 * (head % K.IN_BEATS), frags[:32 * 400])
    card.kb_wr(K.KB_IN_HEAD, head + 400)
    card.err |= {"BUSY_ERR", "READ_ERR"}                            # the first survives an ABORT, until the next GO
    card.sticky.add("DB_ERR")
    assert card.status()["BUSY"] == 1
    site.host = FakeHost()
    r = session(site, build, "rates", "--no-program", name="second")
    assert r.rc == 0 and r.rec["failed_checks"] == [] and site.programmings == 1 and site.card is card
    seen = r.rec["start"]["cleanup"]                                # on record, and not held against this session
    assert seen["busy"] == 1 and S.bit_errors(seen["status"], seen["kb_status"]) == {
        "status": "STATUS.BUSY_ERR, STATUS.READ_ERR", "buffer": "KB_STATUS.DB_ERR"}
    assert {x["valid"] for x in r.rows} == {"1"} and r.rows[0]["programmed_utc"]


@pytest.mark.parametrize("why", ["none", "other_sha", "reset", "reboot"])
def test_no_program_needs_the_recorded_card(site, build, why):
    if why != "none":
        assert session(site, build, "rates", name="first").rc == 0
        if why == "other_sha":
            edit(site.programmed, lambda d: d.update(sha256="2" * 64))
        elif why == "reset":
            card, t0 = site.card, site.card._vt              # somebody else's programming: UPTIME starts again
            card._vt += 60e9
            card._up = lambda: int((card._vt - t0 - 50e9) * card.f_aclk / 1e9)
        else:
            site.card.boot_id = "another"
    r = session(site, build, "rates", "--no-program", name="second")
    if why == "none":
        assert r.rc == 2 and site.card is None
    else:
        assert r.rc == 1 and r.rec["failed_checks"] == ["bitstream"] and not r.rows


def test_bringup(site, build):
    r = session(site, build, "bringup")
    assert r.rc == 0 and r.rec["failed_checks"] == []
    assert [(x["run_id"], x["trace"]) for x in r.rows] == [
        ("pairs_first20", "1"), ("pairs_first20", "0"),
        *[("pairs", "0")] * 10, ("pairs", "1"), *[("singles", "0")] * 10, ("singles", "1")]
    s = r.rec["steps"]
    assert s["loopback"]["bytes"] == 64 << 20 and s["loopback"]["write_lag"] == 0 and s["loopback"]["equal"]
    assert len(s["readbacks"]) == 4 and all(x["ok"] for x in s["readbacks"])
    assert {x["label"] for x in r.rows} == {"fake, bring-up"} and (r.evd / "mig_calibration.log").exists()
    assert not any(x >= 60 for x in site.slept)


@pytest.mark.parametrize("fault", ["version", "scratch", "loopback", "calib"])
def test_bringup_stops_at_the_first_failure(site, build, fault):
    def arm(card):
        if fault == "scratch":
            card.scratch_ok = lambda: False
        elif fault == "calib":
            card.calib(0x7)
        elif fault == "loopback":
            real = card._dma_r
            card._dma_r = lambda g, n: (lambda b: b[:9] + bytes([b[9] ^ 4]) + b[10:])(real(g, n))
    changed(site, arm)
    if fault == "version":
        (build.dir / "VERSION").write_text("deadbeef\n")
    r = session(site, build, "bringup")
    assert r.rc == 1 and r.rec["failed_checks"] == [
        {"version": "bitstream", "scratch": "host", "loopback": "host", "calib": "calib"}[fault]]
    assert not r.rows and site.host.calls == 0


def test_rates(site, build):
    r = session(site, build, "rates")
    link = r.rec["steps"]["link"]
    assert [x["chunk"] for x in link] == [64 << 10, 128 << 10, 256 << 10, 512 << 10, 1 << 20]
    assert all(x["write_gb_s"] > 0 and x["read_gb_s"] > 0 and x["equal"] for x in link)
    both = r.rec["steps"]["link_both_ways"]
    assert [x["chunk"] for x in both] == [x["chunk"] for x in link]
    assert all(x["equal"] and x["write_gb_s"] > 0 and x["read_gb_s"] > 0 and x["write_lag"] == 0 for x in both)
    assert [(x["run_id"], x["pass"]) for x in r.rows] == [(n, p) for n in ("pairs", "singles") for p in "123"]
    per = json.loads((r.evd / "rows" / "pairs_p1.json").read_text())["per_channel"]
    assert len(per["lines_per_cycle"]) == len(per["mean_read_latency_cycles"]) == 4 and per["mean_read_latency_cycles"][0] == 70


def test_abort(site, build, capsys):
    changed(site, memoised)
    r = session(site, build, "abort")
    out = capsys.readouterr().out
    assert r.rc == 0 and "ABORT 70/70 recovered" in out, r.rec["failures"]
    assert r.rec["stalls"] == []            # a batch that had to stop where it did is no stall
    runs = json.loads((r.evd / "abort.json").read_text())["runs"]
    kinds = ("random", "input_cut", "output_full", "idle", "host_killed")
    assert {k: len({x["i"] for x in runs if x["kind"] == k}) for k in kinds} == {
        "random": 50, "input_cut": 5, "output_full": 5, "idle": 5, "host_killed": 5}
    assert all(x["abort_tail"] == 1 for x in runs if x["kind"] in ("input_cut", "output_full", "host_killed"))
    assert all(x["abort_tail"] == 0 for x in runs if x["kind"] == "idle")
    rnd = [x for x in runs if x["kind"] == "random"]
    assert sum(x["busy"] for x in rnd) >= 40 and all(x["abort_tail"] == x["busy"] or x["natural_end"] for x in rnd)
    assert [x["batch"]["beats_out"] for x in runs if x["kind"] == "input_cut"] == [685, 1371, 2057, 2742, 3428]
    assert all(isinstance(x["calls_out"], int) for x in runs) and r.rec["accepted_gos"] >= 70 + 60


def test_abort_reports_a_card_that_does_not_recover(site, build):
    def arm(card):
        real, n = card.recover, [0]

        def recover(*a, **kw):
            n[0] += 1
            r = real(*a, **kw)
            return {**r, "abort_tail": 1 - r["abort_tail"]} if n[0] == 52 else r      # the first cut-short input
        card.recover = recover
        memoised(card)
    changed(site, arm)
    site.rng = SimpleNamespace(random=lambda: 0.5)
    r = session(site, build, "abort")
    assert r.rc == 1 and r.rec["failed_checks"] == ["host"] and "ABORT_TAIL" in json.dumps(r.rec["failures"])


# ------------------------------------------------------------------------------------------------ the real host tool

class Lock:
    def __init__(self, fd):
        self.fd = fd

    def child_env(self):
        return {**os.environ, "KM_BOARD_LOCK_FD": str(self.fd)}

    def pass_fds(self):
        return (self.fd,)


def card_with_lock(tmp_path):
    f = open(tmp_path / "lockfile", "w")
    return SimpleNamespace(lock=Lock(f.fileno()), _keep_lock=False, f=f)


def test_run_host_passes_the_lock(tmp_path):
    card = card_with_lock(tmp_path)
    log = tmp_path / "log"
    rc = S.Site().run_host(["bash", "-c", 'echo x >&"$KM_BOARD_LOCK_FD" && echo said; exit 4'], card, log)
    assert rc == 4 and log.read_text() == "said\n" and (tmp_path / "lockfile").read_text() == "x\n"
    assert card._keep_lock is False


def test_run_host_stops_its_child(tmp_path):
    """stop() and a stop signal both end the child with SIGTERM, and it is gone when run_host returns."""
    card, seen = card_with_lock(tmp_path), []

    def stop():
        seen.append(card._keep_lock)
        return len(seen) > 5
    assert S.Site().run_host(["sleep", "60"], card, tmp_path / "log", stop) == -signal.SIGTERM
    assert all(seen) and card._keep_lock is False              # the lock is not released under a running child
    site, pid = S.Site(), tmp_path / "pid"
    site.stop_requested = lambda: "SIGTERM" if pid.exists() and pid.read_text().strip() else None
    with pytest.raises(S.Interrupted, match="SIGTERM"):
        site.run_host(["bash", "-c", f"echo $$ > {pid}; exec sleep 60"], card, tmp_path / "log")
    assert card._keep_lock is False
    with pytest.raises(ProcessLookupError):
        os.kill(int(pid.read_text()), 0)


def test_run_host_never_kills(tmp_path):
    """A child that ignores SIGTERM keeps the lock."""
    card, site = card_with_lock(tmp_path), S.Site()
    site.host_grace_s = 0.5
    cmd = [sys.executable, "-c", "import signal,time\nsignal.signal(15, signal.SIG_IGN)\n"
           f"open({str(tmp_path / 'up')!r}, 'w').close()\ntime.sleep(60)"]
    with pytest.raises(S.HostHung, match="lock kept") as e:
        site.run_host(cmd, card, tmp_path / "log", (tmp_path / "up").exists)
    assert card._keep_lock is True
    os.kill(e.value.pid, signal.SIGKILL)                       # the stub only
    os.waitpid(e.value.pid, 0)


def test_real_km_host(tmp_path, small_cut, synth_dbs):
    """The command the session builds and the files it reads, with the real km_host on its stub back end."""
    if not S.Site.km_host.is_file():
        pytest.skip("sw/host/build/km_host is not built (Gate 2 Task 10)")
    site, c = S.Site(), small_cut["pairs"]
    exp = expect_cut.load_expected(c.expected)
    S.km_load.write_extid(K2Db(str(c.db)), tmp_path / "extid.bin")
    for trace in (False, True):
        site.backend = f"stub:calls={c.expected}/calls.bin" + f",trace={c.expected}/trace.bin" * trace
        files = S.host_files(tmp_path, f"t{int(trace)}", trace)
        cmd = S.host_command(site, c.fq, c.db, tmp_path / "extid.bin", files, threads=2, batch_frags=50, trace=trace)
        assert site.run_host(cmd, card_with_lock(tmp_path), tmp_path / "log") == 0, (tmp_path / "log").read_text()
        h = S.read_host(files, trace)
        assert S.C.check_calls(h.calls, exp) == [] and len(h.batches) == 3 and h.t1_ns > h.t0_ns
        assert S.C.check_framing(h.calls, h.trace, None, exp.n) == [] and S.C.check_status(h.status, h.kb_status) == []
        assert not trace or (S.C.check_trace(h.trace, exp) == []
                             and hashlib.sha256(files["out"].read_bytes()).hexdigest() == exp.counts["oracle_lines_sha256"])


def test_the_named_configurations():
    """Every configuration's inputs, expected values and proof are named; the 8 M cut's proof is the pinned sha256."""
    s = S.Site()
    assert {*s.measure_default, *s.bringup_default, *s.rates_default} <= set(s.configs)
    assert s.measure_default[0] == "hmp_mock_8M_main_paired"
    whole = s.configs["cotija_full_main_paired"]        # its proof comes with sw/big/prepare.sh, by this path; without it no pass is valid
    assert str(whole.proof.relative_to(CORE)) == "evidence/gate3/sample/oracle/cotija_full_main_paired.sha256"
    assert whole.name not in {*s.measure_default, *s.bringup_default, *s.rates_default}
    for c in s.configs.values():
        assert (c.proof.is_file() or c is whole) and len(c.fq) in (1, 2) and c.index in ("main", "small")
    text = s.configs["hmp_mock_8M_main_paired"].proof.read_text()
    assert "725ef09296e14cc538f3311a4784d77b0e8d5fc2881679c4437276b058e75e80" in text


def test_nothing_is_opened_at_import():
    r = subprocess.run([sys.executable, "-I", str(CORE / "sw" / "km_session.py"), "--help"], capture_output=True, text=True)
    assert r.returncode == 0 and all(c in r.stdout for c in ("bringup", "vectors", "rates", "abort", "measure"))
