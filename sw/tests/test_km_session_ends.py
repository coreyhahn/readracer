# SPDX-License-Identifier: Apache-2.0
"""How a session of sw/km_session.py ends (Task 9 fix round 1): valid only when every planned step and every expected check
is shown to have run, a row and the card's state on every path, and the launch line. On the fake card."""
import csv
import errno
import json
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

import km_card as K
import km_session as S

from .test_km_session import (CORE, FakeSite, build, changed, counter, edit, make_build, memoised, on_pass,  # noqa: F401
                              passed_vectors, session, site, small_cut)

SWEEP = CORE / "evidence" / "ddr4_margins"


def details(r):
    return " | ".join(f"{f['check']}: {f['detail']}" for f in r.rec["failures"])


def on_batch(site, k, fn):
    """fn(card) instead of the k-th run_batch of the session (from 1)."""
    n = []

    def arm(card):
        real = card.run_batch

        def run_batch(*a, **kw):
            n.append(1)
            return fn(card) if len(n) == k else real(*a, **kw)
        card.run_batch = run_batch
    changed(site, arm)


# ------------------------------------------------------------------------------------------------ C1: complete or not valid

@pytest.mark.parametrize("error", [SystemExit(2), KeyboardInterrupt(), GeneratorExit(), RuntimeError("x"), K.CardError("x")],
                         ids=lambda e: type(e).__name__)
@pytest.mark.parametrize("where", ["open", "batch", "finish"])
def test_no_exit_leaves_a_valid_session(site, build, error, where):
    """Whatever ends a vector-set session early: not valid, the reason on record, and no predecessor for `measure`."""
    def die(*_a):
        raise error
    if where == "open":
        site.open_card = die
    elif where == "batch":
        on_batch(site, 3, die)
    else:
        site.kernel_lines = die
    shutil.rmtree(site.evidence / "vec")
    try:
        assert session(site, build, "vectors", name="vec").rc == 1
    except BaseException as e:                                      # noqa: BLE001  re-raised after the record was written
        assert e is error and not isinstance(e, (Exception, SystemExit))
    rec = json.loads((site.evidence / "vec" / "session.json").read_text())
    assert rec["valid"] == 0 and type(error).__name__ in json.dumps(rec["failures"]) and rec["failed_checks"]
    for p in site.evidence.glob("vec/runs.csv"):
        assert {x["valid"] for x in csv.DictReader(open(p, newline=""))} == {"0"}
    assert not list(site.shm.iterdir())
    good = FakeSite(site.root, site.configs.values())
    assert session(good, build, "measure", name="m").rc == 2 and good.card is None


@pytest.mark.parametrize("command", ["vectors", "measure", "bringup", "rates"])
def test_a_command_that_returns_early_is_void(site, build, command, monkeypatch):
    monkeypatch.setattr(S.Session, command, lambda self: None)
    r = session(site, build, command)
    assert r.rc == 1 and r.rec["valid"] == 0 and r.rec["failed_checks"] == ["host"] and "planned" in details(r)


def test_a_pass_left_out_is_void(site, build, monkeypatch):
    real = S.Session.host_pass
    monkeypatch.setattr(S.Session, "host_pass", lambda self, c, p, trace=False: p != 3 and real(self, c, p, trace))
    r = session(site, build, "measure", "--config", "pairs")
    assert r.rc == 1 and {x["valid"] for x in r.rows} == {"0"} and len(r.rows) == 3 and "pairs pass 3" in details(r)


@pytest.mark.parametrize("check", ["call", "counts", "status"])
def test_a_check_that_did_not_run_is_a_failure(site, build, monkeypatch, check):
    real = S.Session.judge

    def judge(self, *a):
        res, mm = real(self, *a)
        res.pop(check, None)
        return res, mm
    monkeypatch.setattr(S.Session, "judge", judge)
    r = session(site, build, "measure", "--config", "pairs")
    assert r.rc == 1 and r.rec["failed_checks"] == [check] and "did not run" in details(r)


@pytest.mark.parametrize("check", ["identity", "kernel", "clock"])
def test_a_session_check_that_did_not_run_is_a_failure(site, build, monkeypatch, check):
    real = S.Session.finish

    def finish(self):
        real(self)
        getattr(self, "checks_run", {}).pop(check, None)
    monkeypatch.setattr(S.Session, "finish", finish)
    r = session(site, build, "measure", "--config", "pairs")
    assert r.rc == 1 and r.rec["failed_checks"] == [check] and "did not run" in details(r)


def test_what_a_good_session_records(site, build):
    r = session(site, build, "vectors")
    assert r.rc == 0 and r.rec["valid"] == r.rec["closed"] == 1 and r.rec["cases"] == 702 and r.rec["rows"] == 24
    assert r.rec["steps_done"] == r.rec["steps_planned"] and len(r.rec["steps_done"]) == 6 + 24 + 1
    m = session(site, build, "measure", name="m").rec
    assert set(m["checks_run"]) == set(S.CHECKS) - set(S.DEFERRED) and m["checks_run"]["counts"] == 7
    e = m["end_state"]
    assert e["status"]["BUSY"] == 0 and e["km_buf"]["IN_WR"] == e["km_buf"]["IN_HEAD"] and e["calib"] == "0xf"
    assert "small" not in e["errors"] and build.sha[:8] in e["left"] and "table" in e["left"]


def rows_edit(d, fn):
    rows = list(csv.DictReader(open(d / "runs.csv", newline="")))
    rows = fn(rows) or rows
    with open(d / "runs.csv", "w", newline="") as f:
        w = csv.DictWriter(f, S.COLUMNS, lineterminator="\n")
        w.writeheader()
        w.writerows(rows)


PREDECESSOR = {
    "good": lambda d: None,
    "flag_only": lambda d: (d / "session.json").write_text(json.dumps(
        {k: json.loads((d / "session.json").read_text())[k] for k in ("command", "bitstream_sha256", "valid")})),
    "not_closed": lambda d: edit(d / "session.json", lambda x: x.update(closed=False)),
    "failed": lambda d: edit(d / "session.json", lambda x: x.update(failed_checks=["call"])),
    "label": lambda d: edit(d / "session.json", lambda x: x.update(label="another card")),
    "rows": lambda d: edit(d / "session.json", lambda x: x.update(rows=23)),
    "cases": lambda d: edit(d / "session.json", lambda x: x.update(cases=701)),
    "steps": lambda d: edit(d / "session.json", lambda x: x["steps_done"].pop()),
    "checks": lambda d: edit(d / "session.json", lambda x: x["checks_run"].update(counts=23)),
    "no_check": lambda d: edit(d / "session.json", lambda x: x["checks_run"].pop("call")),
    "csv_missing": lambda d: (d / "runs.csv").unlink(),
    "csv_short": lambda d: rows_edit(d, lambda r: r[:-1]),
    "csv_void": lambda d: rows_edit(d, lambda r: r[5].update(valid=0)),
    "csv_readback": lambda d: rows_edit(d, lambda r: r[5].update(readback_ok="")),
    "csv_failed": lambda d: rows_edit(d, lambda r: r[5].update(failed_checks="call")),
    "csv_model": lambda d: rows_edit(d, lambda r: r[5].update(model_identity="0")),
    "directed_missing": lambda d: (d / "directed.json").unlink(),
    "directed": lambda d: edit(d / "directed.json", lambda x: x.update(ok=False)),
    "damaged": lambda d: (d / "session.json").write_text("{"),
}


@pytest.mark.parametrize("fault", PREDECESSOR)
def test_measure_verifies_the_vector_session(site, build, fault, capsys):
    """Its rows and check counts, not its flag."""
    PREDECESSOR[fault](site.evidence / "vec")
    r = session(site, build, "measure", "--config", "pairs")
    assert r.rc == (0 if fault == "good" else 2) and (fault == "good" or site.card is None), capsys.readouterr().err


def test_a_damaged_neighbour_beside_a_passed_session(site, build):
    (site.evidence / "x").mkdir()
    (site.evidence / "x" / "session.json").write_text("{")
    assert session(site, build, "measure", "--config", "pairs").rc == 0


def test_session_json_is_written_last(site, build, monkeypatch):
    seen, real = [], S.write_atomic
    monkeypatch.setattr(S, "write_atomic", lambda p, d: (seen.append(p.name), real(p, d))[1])
    assert session(site, build, "measure", "--config", "pairs").rc == 0
    names = [n for n in seen if n != "session.log"]
    assert names[-2:] == ["runs.csv", "session.json"]


@pytest.mark.parametrize("name", ["runs.csv", "session.json", "pairs_p2.json"])
def test_a_full_disk_at_the_end_is_void(site, build, monkeypatch, name):
    """One write of the last round fails: the session is not valid, on disk and in the exit code."""
    real, done = S.write_atomic, []

    def write(p, d):
        if p.name == name and '"valid": 1' in (d if name != "runs.csv" else "") or \
                name == p.name == "runs.csv" and re.search(r",1,\n", d):
            done.append(1)
            if len(done) == 1:
                raise OSError(errno.ENOSPC, "No space left on device")
        real(p, d)
    monkeypatch.setattr(S, "write_atomic", write)
    r = session(site, build, "measure", "--config", "pairs")
    assert done and r.rc == 1 and r.rec["valid"] == 0 and "No space" in details(r) and {x["valid"] for x in r.rows} == {"0"}


# ------------------------------------------------------------------------------------------------ I1, km_buf, I4, M1, M4

def test_busy_after_the_last_run(site, build):
    """The output pass leaves the card BUSY: no readback can be made, and that is a failure."""
    def go(s, c, f):
        c._hung, c.ab_left = True, 1
    on_pass(4, go)(site)
    r = session(site, build, "measure", "--config", "pairs")
    assert r.rc == 1 and r.rec["failed_checks"] == ["host"] and "BUSY" in details(r) and "no readback" in details(r)
    assert [x["readback_ok"] for x in r.rows] == ["1", "1", "1", ""] and {x["valid"] for x in r.rows} == {"0"}
    assert r.rec["end_state"]["status"]["BUSY"] == 1 and "BUSY" in r.rec["end_state"]["left"]


@pytest.mark.parametrize("command", ["measure", "vectors"])
def test_input_beats_not_written_at_the_end_of_a_batch(site, build, command):
    """KB_IN_WR behind KB_IN_HEAD when a batch has ended: `buffer`."""
    if command == "measure":
        on_pass(2, lambda s, c, f: setattr(c, "in_wr", c.in_wr - 1))(site)
    else:
        def arm(card):
            real, n = card.run_batch, []

            def run_batch(*a, **kw):
                rec, info = real(*a, **kw)
                n.append(1)
                if len(n) == 2:
                    info["buf"]["IN_WR"] -= 1
                return rec, info
            card.run_batch = run_batch
        changed(site, arm)
    r = session(site, build, command)
    assert r.rc == 1 and r.rec["failed_checks"] == ["buffer"] and "KB_IN_WR" in details(r) and len(r.rows) == 2


def test_no_km_buf_write_while_flushing(site, build):
    """Such a write is lost with an OKAY response: refused before it is made."""
    def arm(card):
        real = card.scratch_ok

        def flushing():
            ok = real()
            card.flushing, card.flush_left = True, 10**9
            return ok
        card.scratch_ok = flushing
    changed(site, arm)
    r = session(site, build, "bringup")
    assert r.rc == 1 and r.rec["failed_checks"] == ["host"] and "FLUSHING" in details(r)
    assert not any(e[0] == "wr" and e[1] >= K.KBUF_BAR for e in site.card.log)


def test_probe_overrun_without_a_flag(site, build):
    counter("PROBE_OVR1", 3)(site)
    r = session(site, build, "measure", "--config", "pairs")
    assert r.rc == 1 and r.rec["failed_checks"] == ["overrun"] and "PROBE_OVR[1] is 3" in details(r)


@pytest.mark.parametrize("key", ["status", "kb_status", "ENG_CYC", "LINES2", "PROBE_OVR0"])
def test_a_missing_value_is_not_a_good_one(site, build, key):
    on_pass(2, lambda s, c, f: edit(f["counters"], lambda d: d["batches"][1].pop(key)))(site)
    r = session(site, build, "measure", "--config", "pairs")
    assert r.rc == 1 and r.rec["failed_checks"] == ["host"] and key in details(r)
    assert [x["failed_checks"] for x in r.rows] == ["", "host"]


@pytest.mark.parametrize("fault", ["none", "short", "one_batch"])
def test_stamps_that_cannot_be_judged(site, build, fault):
    def go(d):
        if fault == "none":
            d["transfers"] = []
        elif fault == "short":
            for t in d["transfers"]:
                t["bytes"] = 640
        else:
            d["transfers"] = [t for t in d["transfers"] if t["batch"] == 0]
    on_pass(2, lambda s, c, f: edit(f["stamps"], go))(site)
    r = session(site, build, "measure", "--config", "pairs")
    assert r.rc == 1 and r.rec["failed_checks"] == ["freeze"] and "transfer" in details(r)


def test_a_framing_fault_seen_by_the_host_tool(site, build):
    real = site.run_host

    def run_host(cmd, card, log, stop=None):
        rc = real(cmd, card, log, stop)
        if site.host.calls == 2:
            log.write_text("km_host: records: framing: batch 0 fragment 7: the CALL record has read_index 9\n")
            return 5
        return rc
    site.run_host = run_host
    r = session(site, build, "measure", "--config", "pairs")
    assert r.rc == 1 and r.rec["failed_checks"] == ["framing"] and "read_index 9" in details(r)
    assert r.rec["accepted_gos"] == 4                               # GO_COUNT was read again: `identity` was evaluated


# ------------------------------------------------------------------------------------------------ I5: a row on every path

@pytest.mark.parametrize("error", [K.BatchTimeout("no progress"), K.NotCalibrated("CALIB reads 0x7"),
                                   K.DeviceError("C2H DMA", "at 0", 512, "timed out"), KeyError("x"), SystemExit(3)],
                         ids=lambda e: type(e).__name__)
def test_a_pass_that_ends_in_an_exception_has_a_row(site, build, error):
    def die(card):
        raise error
    on_batch(site, 3, die)
    r = session(site, build, "vectors")
    check = "calib" if isinstance(error, K.NotCalibrated) else "host"
    assert r.rc == 1 and r.rec["failed_checks"] == [check] and len(r.rec["failures"]) == 1
    assert r.rec["failures"][0]["run"] == "vectors/synth/db pass 2 trace 1"
    assert [(x["run_id"], x["pass"], x["trace"], x["failed_checks"], x["valid"]) for x in r.rows] == [
        ("vectors/synth/db", "1", "1", "", "0"), ("vectors/synth/db", "1", "0", "", "0"),
        ("vectors/synth/db", "2", "1", check, "0")]
    assert r.rows[2]["eng_cyc"] == r.rows[2]["fragments"] == r.rows[2]["readback_ok"] == ""
    e = r.rec["end_state"]
    assert "synth/db" in e["table"] and e["status"]["BUSY"] == 0 and e["errors"] == []


@pytest.mark.parametrize("fault", ["truncated", "no_file", "timeout"])
def test_a_host_pass_that_ends_in_an_exception_has_a_row(site, build, fault):
    def go(s, c, f):
        if fault == "truncated":
            f["stamps"].write_text(f["stamps"].read_text()[:100])
        elif fault == "no_file":
            f["calls"].unlink()
        else:
            raise K.CardError("km_host ran for more than 3600 s and was stopped")
    on_pass(2, go)(site)
    r = session(site, build, "measure", "--config", "pairs")
    assert r.rc == 1 and r.rec["failed_checks"] == ["host"] and [x["failed_checks"] for x in r.rows] == ["", "host"]
    assert r.rec["failures"][0]["run"] == "pairs pass 2 trace 0" and (r.evd / "rows" / "pairs_p2.json").is_file()


def test_calib_lost_before_go_has_a_row(site, build):
    on_pass(1, lambda s, c, f: None)(site)
    real = site.scan_agentctl
    n = []

    def scan(text, *own):
        n.append(1)
        if len(n) == 3:                                             # between pass 1 and the CALIB read of pass 2
            site.card.calib(0x7)
        return real(text, *own)
    site.scan_agentctl = scan
    r = session(site, build, "measure", "--config", "pairs")
    assert r.rec["failed_checks"] == ["calib"] and [x["failed_checks"] for x in r.rows] == ["", "calib"]
    assert r.rows[1]["calib_before"] == "0x7" and site.host.calls == 1 and r.rec["end_state"]["calib"] == "0x7"


def test_end_state_after_a_failed_load(site, build):
    changed(site, lambda card: card.dma_error(5, after=3))
    r = session(site, build, "measure", "--config", "pairs")
    assert r.rc == 1 and "unknown" in r.rec["end_state"]["table"] and "unknown" in r.rec["end_state"]["left"]


def test_end_state_when_the_card_is_the_wrong_one(site, build):
    (build.dir / "VERSION").write_text("deadbeef\n")
    r = session(site, build, "vectors")
    assert r.rc == 1 and r.rec["failed_checks"] == ["bitstream"] and r.rec["end_state"]["status"]["BUSY"] == 0
    n = sum(e[:2] == ("wr", K.CSR_ABORT) for e in site.card.log)
    assert n == 0                                                   # the end state is read, never made


def test_end_state_of_a_card_that_cannot_be_read(site, build):
    def go(s, c, f):
        def dead(_a):
            raise K.DeviceError("CSR read", "at 0", 5, "Input/output error")
        c.rd = dead
    on_pass(2, go)(site)
    r = session(site, build, "measure", "--config", "pairs")
    assert r.rc == 1 and "host" in r.rec["failed_checks"] and r.rec["end_state"]["errors"] and len(r.rows) == 2
    assert "kernel" in r.rec["checks_run"]                          # the kernel log is still looked at


def at_the_end(site, fn):
    """fn(card) after the last check on the card, before its end state is read."""
    real = site.kernel_lines
    site.kernel_lines = lambda cursor: (fn(site.card), real(cursor))[1]


def test_end_state_flushing(site, build):
    def fn(card):
        card.flushing, card.flush_left = True, 10**9
    at_the_end(site, fn)
    r = session(site, build, "measure", "--config", "pairs")
    assert r.rc == 1 and r.rec["valid"] == 0 and r.rec["failed_checks"] == ["host"] and "FLUSHING" in details(r)
    assert "FLUSHING" in r.rec["end_state"]["left"] and "rings empty" not in r.rec["end_state"]["left"]


def test_end_state_of_a_dead_link(site, build):
    """A PCIe link that is gone: every read gives all ones, and no error."""
    def fn(card):
        card.rd = lambda a: 0xFFFFFFFF
    at_the_end(site, fn)
    r = session(site, build, "measure", "--config", "pairs")
    left = r.rec["end_state"]["left"]
    assert r.rc == 1 and r.rec["valid"] == 0 and r.rec["failed_checks"] == ["host"] and "link is dead" in details(r)
    assert "link is dead" in left and "BUSY" not in left and "last readback ok" not in left


def test_end_state_loopback(site, build):
    """A link test that failed leaves LOOPBACK on."""
    def arm(card):
        real = card._dma_r

        def rd(g, n):
            if card.loopback:
                raise OSError(5, "injected")
            return real(g, n)
        card._dma_r = rd
    changed(site, arm)
    r = session(site, build, "rates")
    assert r.rc == 1 and "LOOPBACK" in r.rec["end_state"]["left"]


# ------------------------------------------------------------------------------------------------ I2: ABORT

def recover_as(site, fn):
    """fn(k, card, result) -> the result of the k-th recover (from 0; the first is the session's start)."""
    def arm(card):
        real, n = card.recover, []

        def recover(*a, **kw):
            r = real(*a, **kw)
            n.append(1)
            return fn(len(n) - 1, card, r)
        card.recover = recover
        memoised(card)
    changed(site, arm)
    site.rng = SimpleNamespace(random=lambda: 0.5)                  # every random ABORT meets its batch: no case is drawn again


def test_abort_without_the_closing_beat(site, build):
    """A card that never sends it when a batch is cut off at a random time."""
    recover_as(site, lambda k, card, r: {**r, "abort_tail": 0} if 1 <= k <= 50 else r)
    r = session(site, build, "abort")
    runs = json.loads((r.evd / "abort.json").read_text())["runs"]
    assert r.rc == 1 and r.rec["failed_checks"] == ["host"] and "ABORT_TAIL 0" in details(r) and len(runs) <= 10


@pytest.mark.parametrize("short, times, ok", [(0, 1, True), (4, 3, True), (5, 1, False), (4, 4, False)])
def test_abort_that_meets_the_batch_s_own_end(site, build, short, times, ok):
    """ABORT_TAIL 0 with BUSY 1 before: good only with CALLS_OUT >= N - 4 (at most two beats held in u_mout, at most two
    CALLs end in a beat), and only a few times."""
    seen = []

    def fn(k, card, r):
        if 1 <= k <= 50 and r["before"]["BUSY"] and len(seen) < times:
            seen.append(k)
            card.cnt["CALLS_OUT"] = card.cfg[K.CSR_N_FRAGS] - short
            return {**r, "abort_tail": 0}
        return r
    recover_as(site, fn)
    r = session(site, build, "abort")
    runs = json.loads((r.evd / "abort.json").read_text())["runs"]
    assert (r.rc == 0) == ok and sum(x["natural_end"] for x in runs) == (times if ok or times > 3 else 0), details(r)


def test_abort_needs_batches_that_were_running(site, build):
    changed(site, memoised)
    site.rng = SimpleNamespace(random=lambda: 50.0)                 # every random ABORT comes after its batch
    r = session(site, build, "abort")
    assert r.rc == 1 and r.rec["failed_checks"] == ["host"] and "of 50 random" in details(r)


def finished(card):
    """The batch of the killed km_host came to its end before the kill."""
    card.eng = None
    card.err.add("DONE")
    card.cnt["FRAGS_IN"] = card.cnt["CALLS_OUT"] = card.cfg[K.CSR_N_FRAGS]


def test_abort_after_a_host_that_had_finished(site, build):
    changed(site, memoised)
    real = site.run_host

    def run_host(cmd, card, log, stop=None):
        rc = real(cmd, card, log, stop)
        finished(card)                                              # the kill landed after the batch
        return rc
    site.run_host = run_host
    r = session(site, build, "abort")
    assert r.rc == 1 and "nothing was running (host_killed)" in details(r)


@pytest.mark.parametrize("rc", [0, -signal.SIGTERM])
def test_abort_kill_that_came_too_late_is_repeated(site, build, rc):
    """The session lost its thread for as long as the batch took: that kill shows nothing, and another one is made."""
    changed(site, memoised)
    real, n = site.run_host, []

    def run_host(cmd, card, log, stop=None):
        n.append(1)
        if len(n) == 1 and rc == 0:
            return real(cmd, card, log)                             # it finished: every output is there
        x = real(cmd, card, log, stop)
        if len(n) == 1:
            finished(card)
        return x
    site.run_host = run_host
    r = session(site, build, "abort")
    runs = [x for x in json.loads((r.evd / "abort.json").read_text())["runs"] if x["kind"] == "host_killed"]
    assert r.rc == 0, details(r)
    assert [[a["busy"] for a in x["kills"]] for x in runs] == [[0, 1], [1], [1], [1], [1]] and all(x["busy"] for x in runs)
    assert all(a["gos"] == 1 for x in runs for a in x["kills"])
    assert rc or set(runs[0]["kills"][0]["checks"]) == set(S.BATCH_CHECKS) and set(
        runs[0]["kills"][0]["checks"].values()) == {"ok"}


def test_the_killed_batch_is_long(site, build):
    """It goes on long after the 2 MB that can be in the ring before its GO (km_host pack makes 67 + 65 MB of it)."""
    n, bases = S.Site.kill_copies * 240, S.KILL_BASES
    assert 250_000 < n <= 262_144 and n * bases / 2 > 100e6
    files = []

    def run_host(cmd, card, log, stop=None):
        files.append(Path(cmd[cmd.index("--fq1") + 1]).read_text().splitlines()[1::4])
        return site.host(cmd, card, log, stop)
    changed(site, memoised)
    site.run_host = run_host
    assert session(site, build, "abort").rc == 0
    assert len(files) == 5 and all(len(x) == 240 * site.kill_copies and {len(s) for s in x} == {bases} for x in files)


@pytest.mark.parametrize("stalled", [1, 2])
def test_abort_time_base_with_a_stalled_run(site, build, stalled):
    """The host stood still for a second in a run that the time base comes from: a correct card passes all the same."""
    n = []

    def arm(card):
        memoised(card)
        real = card.dma_w

        def dma_w(g, d):
            real(g, d)
            if g >= K.KBUF_MEM:
                n.append(1)
                if len(n) in (1, 40)[:stalled]:                         # two different runs: each has 25 pieces
                    card.sleep(1.0)
        card.dma_w = dma_w
    changed(site, arm)
    r = session(site, build, "abort")
    assert r.rc == 0, details(r)
    rec = json.loads((r.evd / "abort.json").read_text())
    assert all(len(v) == 5 and sum(s > 1.0 for s in v) <= 2 for v in rec["seconds_of_whole_batches"].values())
    assert sum(s > 1.0 for v in rec["seconds_of_whole_batches"].values() for s in v) == stalled
    assert all(v < 0.5 for v in rec["time_base_s"].values())


def test_abort_counts_its_gos(site, build):
    """M9: `identity` is evaluated in an abort session too."""
    def fn(k, card, r):
        if k == 60:
            card.go_count += 1
        return r
    recover_as(site, fn)
    r = session(site, build, "abort")
    assert r.rc == 1 and r.rec["failed_checks"] == ["identity"] and "GO_COUNT" in details(r)


# ------------------------------------------------------------------------------------------------ I3: the launch line

CARDCTL = r"""#!%s
# As cardctl's cmd_exec does it with --no-lock: CMD is its child, and the stop signals are passed on to that child only.
import os, signal, subprocess, sys
argv = sys.argv[sys.argv.index("--") + 1:]
assert sys.argv[1:6] == ["exec", "pcie", "--project", "kmer", "--no-lock"]
child = subprocess.Popen(argv, env=dict(os.environ, CARDCTL_CARD="pcie", CARDCTL_PROJECT="kmer"))
for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
    signal.signal(sig, lambda s, f: child.send_signal(s))
sys.exit(child.wait())
"""

CHILD = """
import sys, time
from pathlib import Path
core, root = Path(sys.argv.pop(1)), Path(sys.argv.pop(1))
sys.path[:0] = [str(core / "sw"), str(core / "ref")]
import km_session as S
from tests.test_km_session import FakeSite, changed
site = FakeSite(root)
def slow(card):
    real = card.run_batch
    def run_batch(*a, **kw):
        (root / "ready").touch()
        time.sleep(0.5)
        return real(*a, **kw)
    card.run_batch = run_batch
changed(site, slow)
sys.exit(S.main(sys.argv[1:], site))
"""


def launch_line():
    text = S.__doc__.replace("\\\n", " ")
    return shlex.split(re.search(r"cardctl exec pcie .*? --evd DIR", text)[0])


def test_the_launch_line_has_no_shell_and_no_second_lock():
    line = launch_line()
    cmd = line[line.index("--") + 1:]
    assert line[:6] == ["cardctl", "exec", "pcie", "--project", "kmer", "--no-lock"]     # plan, "Card sessions" 3
    assert re.search(r"\.venv-labhost/bin/python$", cmd[0]) and cmd[1:3] == ["-I", "sw/km_session.py"]
    assert not {"bash", "sh", "-c", "uv", "kmpy"} & set(line)
    S.parse(cmd[3:])
    assert re.search(r"agentctl.*open", S.__doc__, re.I | re.S)


@pytest.mark.parametrize("sig", [signal.SIGTERM, signal.SIGINT, signal.SIGHUP])
def test_a_signal_to_the_outermost_process_reaches_the_session(tmp_path, sig):
    b = make_build(tmp_path)
    (tmp_path / "cardctl").write_text(CARDCTL % sys.executable)
    (tmp_path / "cardctl").chmod(0o755)
    (tmp_path / "child.py").write_text(CHILD)
    line, evd = launch_line(), tmp_path / "evidence" / "s"
    line[0] = str(tmp_path / "cardctl")
    i = line.index("--") + 1
    line[i] = sys.executable
    line[i + 2:i + 3] = [str(tmp_path / "child.py"), str(CORE), str(tmp_path)]
    for opt, v in (("--bit", b.bit), ("--expect-sha256", b.sha), ("--evd", evd)):
        line[line.index(opt) + 1] = str(v)
    with open(tmp_path / "out", "w") as out:
        p = subprocess.Popen(line, stdout=out, stderr=subprocess.STDOUT, start_new_session=True)
        t_end = time.monotonic() + 60
        while not (tmp_path / "ready").exists() and p.poll() is None and time.monotonic() < t_end:
            time.sleep(0.05)
        os.kill(p.pid, sig)                                         # that one process, not its group
        rc = p.wait(60)
    rec = json.loads((evd / "session.json").read_text())
    assert rc == 1 and rec["valid"] == 0 and sig.name in json.dumps(rec["failures"]), (tmp_path / "out").read_text()
    assert rec["end_state"]["status"]["BUSY"] == 0 and rec["rows"] <= 1


def test_an_inherited_lock_is_refused(site, build, monkeypatch, capsys):
    """Under board_lock.py --exec (cardctl exec without --no-lock) a ^C releases the lock under the running session."""
    monkeypatch.setenv("KM_BOARD_LOCK_FD", "3")
    r = session(site, build, "vectors")
    assert r.rc == 2 and "--no-lock" in capsys.readouterr().err and site.card is None and not r.rec


# ------------------------------------------------------------------------------------------------ minors

@pytest.mark.parametrize("fault", ["uncommitted", "unlisted", "a_case_less"])
def test_the_vector_sets_are_the_committed_ones(site, build, fault, capsys):
    d = site.root / "vectors"
    shutil.copytree(site.vectors, d)
    site.vectors = d
    if fault == "uncommitted":
        site.committed = lambda p: "synth" not in str(p)
    elif fault == "unlisted":
        (d / "synth" / "db" / "extra.hex").write_text("0\n")
    else:
        edit(d / "real" / "cases.json", lambda x: x["cases"].pop())
        m = (d / "real" / "MANIFEST.sha256").read_text()
        (d / "real" / "MANIFEST.sha256").write_text(re.sub(
            r"\S+(?=  cases\.json)", K.sha256_file(d / "real" / "cases.json"), m))
    for command in ("vectors", "abort")[:1 + (fault != "a_case_less")]:             # before anything is programmed
        assert session(site, build, command).rc == 2 and site.programmings == 0 and site.card is None
        assert {"uncommitted": "committed", "unlisted": "extra.hex", "a_case_less": "701"}[fault] in capsys.readouterr().err
        assert not (site.evidence / "s").exists() and not list(site.shm.iterdir())


def test_a_vector_set_that_changes_after_the_preflight(site, build):
    d = site.root / "vectors"
    shutil.copytree(site.vectors, d)
    site.vectors = d
    changed(site, lambda card: (d / "synth" / "db" / "extra.hex").write_text("0\n"))
    r = session(site, build, "vectors")
    assert r.rc == 1 and r.rec["failed_checks"] == ["host"] and "extra.hex" in details(r) and not r.rows


def test_utc_is_the_start_of_the_pass(site, build, monkeypatch):
    n = []
    monkeypatch.setattr(S, "utc", lambda: (n.append(1), f"T{len(n):06d}")[1])
    marks = []
    site.sleep = lambda s: marks.append(S.utc())
    r = session(site, build, "measure", "--config", "pairs")
    assert r.rc == 0 and len(marks) == 4 and all(x["utc"] > t for x, t in zip(r.rows, marks))


def test_classified_says_what_it_rests_on(site, build):
    session(site, build, "measure", "--config", "pairs")
    side = json.loads((site.evidence / "s" / "rows" / "pairs_p1.json").read_text())
    assert "expected" in side["classified_basis"]


MARGINS = {"good": SWEEP / "good.log",
           "failed": SWEEP / "failed.log"}


@pytest.mark.parametrize("case", ["good", "failed", "three", "none", "silent"])
def test_mig_readback_needs_four_calibrated_migs(tmp_path, case):
    """The two real logs of hbm_sweep: build001 (calibrated) and build003 (stage 17 failed on all four)."""
    text = MARGINS["failed" if case == "failed" else "good"].read_text(errors="replace")
    text = text[text.rindex("hw_migs (4)"):]
    if case == "three":
        text = text[:text.rindex("\nMIG localhost")] + "\nMIG_DONE\n"
    elif case == "none":
        text = "hw_migs (0): \nMIG_DONE\n"
    elif case == "silent":
        text = "".join(ln for ln in text.splitlines(True) if "CALIBRATION_FAIL.STATUS" not in ln)
    site, ltx = S.Site(), tmp_path / "x.ltx"
    ltx.touch()
    site.shm = tmp_path
    site.run_host = lambda cmd, card, log, stop=None: log.write_text(text) and 0
    why = site.mig_readback(ltx, None, tmp_path / "log")
    assert (why is None) == (case == "good"), why


def test_mig_readback_finds_a_probes_file_named_from_the_working_directory(tmp_path, monkeypatch):
    """--bit is usually a path from cores/kmer, and Vivado runs in a folder of its own (silicon, 2026-12-22: "File not found")."""
    site, seen = S.Site(), []
    site.shm = tmp_path / "shm"
    site.shm.mkdir()
    (tmp_path / "x.ltx").touch()
    monkeypatch.chdir(tmp_path)

    def run_host(cmd, card, log, stop=None):
        cwd, tcl, ltx = cmd[-3:]
        seen.extend((Path(cwd) / f).is_file() for f in (tcl, ltx))
        text = MARGINS["good"].read_text(errors="replace")
        log.write_text(text[text.rindex("hw_migs (4)"):])
        return 0
    site.run_host = run_host
    assert site.mig_readback(Path("x.ltx"), None, tmp_path / "log") is None
    assert seen == [True, True]


@pytest.mark.parametrize("fault", ["twice", "full_shm", "counts"])
def test_refusals_are_not_tracebacks(site, build, monkeypatch, capsys, fault):
    extra = ["--config", "pairs"]
    if fault == "twice":
        extra *= 2
    elif fault == "full_shm":
        def full(*_a):
            raise OSError(errno.ENOSPC, "No space left on device")
        monkeypatch.setattr(S, "copy_hashed", full)
    else:
        d = site.root / "exp"
        shutil.copytree(site.configs["pairs"].expected, d)
        (d / "counts.json").write_text("{}")
        site.configs["pairs"] = site.configs["pairs"]._replace(expected=d)
    r = session(site, build, "measure", *extra)
    assert r.rc == 2 and "refused" in capsys.readouterr().err and not r.rec and not list(site.shm.iterdir())


@pytest.mark.parametrize("fault", ["LOOKUPS", "LINES", "calib", "readback"])
def test_directed_fragments_are_fully_checked(site, build, fault):
    n = []

    def arm(card):
        real = card.run_batch

        def run_batch(*a, **kw):
            rec, info = real(*a, **kw)
            n.append(1)
            if len(n) == 26:                                        # the second directed batch
                if fault in ("LOOKUPS", "LINES"):
                    info["counters"][fault][2] += 1
                elif fault == "calib":
                    card.calib(0x7)
                else:
                    at = [e[1] for e in card.log if e[0] == "dma_w" and e[1] < K.KBUF_MEM][-1]     # the table's last write
                    card.flip_line(at // K.CHAN_BYTES, at % K.CHAN_BYTES // 64)
            return rec, info
        card.run_batch = run_batch
    changed(site, arm)
    r = session(site, build, "vectors")
    want = {"LOOKUPS": "call", "LINES": "call", "calib": "calib", "readback": "readback"}[fault]
    assert len(n) == 26 and r.rc == 1 and r.rec["failed_checks"] == [want], details(r)


def test_programmed_is_recorded_when_the_devices_do_not_open(site, build):
    """PROGRAM_OK, then no device: the card holds the new bitstream, and the records say so."""
    def open_card(bit, sha, program_log, log):
        open(program_log, "w").write("PROGRAM_OK: x.bit\n# exit 0\n")
        raise K.CardError("/dev/xdma0_* did not come back")
    site.open_card = open_card
    r = session(site, build, "rates")
    p = json.loads(site.programmed.read_text())
    assert r.rc == 1 and r.rec["programmed_utc"] and p["sha256"] == build.sha
    assert build.sha[:8] in r.rec["end_state"]["left"]
    again = FakeSite(site.root, site.configs.values())
    assert session(again, build, "rates", "--no-program", name="s2").rc == 2 and again.card is None


# ------------------------------------------------------------------------------------------------ both ways at once

def test_the_second_reader_has_its_own_buffer(tmp_path):
    """KmCard's class on plain files: a write and a read at the same time, each through its own page-aligned buffer."""
    n = 1 << 20
    for name in ("h2c", "c2h"):
        (tmp_path / name).write_bytes(bytes(n) if name == "h2c" else bytes([0xC2]) * n)
    card = object.__new__(K.KmCard)
    card.dev, card.lock, card._keep_lock, card.u = "/none", None, False, None
    card.h2c, card.c2h = os.open(tmp_path / "h2c", os.O_WRONLY), os.open(tmp_path / "c2h", os.O_RDONLY)
    card._map_bounce()
    reader = S.Site().reader_of(card)
    assert reader is not card and reader._bounce is not card._bounce and (reader.h2c, reader.c2h) == (card.h2c, card.c2h)
    bad, stop = [], threading.Event()

    def write():
        while not stop.is_set():
            card._dma_w(0, b"\x2c" * n)
    t = threading.Thread(target=write)
    t.start()
    for _ in range(200):
        if reader._dma_r(0, n) != bytes([0xC2]) * n:
            bad.append(1)
    stop.set()
    t.join()
    reader._bounce.close()
    card.close()
    assert not bad and (tmp_path / "h2c").read_bytes() == b"\x2c" * n


@pytest.mark.parametrize("sig", [signal.SIGTERM, signal.SIGINT, signal.SIGHUP])
def test_a_stop_signal_during_the_two_way_transfer(site, build, sig):
    """It arrives, twice, while the second thread is inside a transfer: noted, the thread joined, only then acted on."""
    events, busy, before = [], threading.Event(), threading.active_count()
    real = site.reader_of

    def reader_of(card):
        reader = real(card)
        write, close = card._dma_w, card.close

        def w(g, d):                                                    # outside the fake's lock: the main thread runs on
            if threading.current_thread() is threading.main_thread():
                return write(g, d)
            n = write(g, d)
            if not events:
                busy.set()
                events.append("transfer begins")
                for _ in range(2):
                    os.kill(os.getpid(), sig)
                    time.sleep(0.3)
                events.append("transfer ends")
                busy.clear()
            return n

        def closed():
            events.append(f"close, transfer running: {busy.is_set()}")
            return close()
        card._dma_w, card.close = w, closed
        return reader
    site.reader_of = reader_of
    old = signal.getsignal(sig)
    r = session(site, build, "rates")
    assert events == ["transfer begins", "transfer ends", "close, transfer running: False"]
    assert r.rc == 1 and r.rec["valid"] == 0 and r.rec["failed_checks"] == ["host"] and not r.rows
    assert f"Interrupted: {sig.name}" in details(r) and r.rec["end_state"]["errors"] == []
    assert threading.active_count() == before and signal.getsignal(sig) == old


@pytest.mark.parametrize("fault", ["write", "read", "data"])
def test_both_ways_faults(site, build, fault):
    """An error in either direction ends both, and no thread is left."""
    def arm(card):
        real_w, real_r = card._dma_w, card._dma_r

        def w(g, d):
            if site.both and fault == "write":
                raise OSError(5, "injected")
            return real_w(g, d)

        def rd(g, n):
            b = real_r(g, n)
            if site.both and fault == "read":
                raise OSError(5, "injected")
            return b[:-1] + bytes([b[-1] ^ 1]) if site.both and fault == "data" else b
        card._dma_w, card._dma_r = w, rd
    site.both, real = False, site.reader_of
    site.reader_of = lambda card: (setattr(site, "both", True), real(card))[1]
    changed(site, arm)
    before = threading.active_count()
    r = session(site, build, "rates")
    assert r.rc == 1 and r.rec["failed_checks"] == ["host"] and not r.rows and threading.active_count() == before


def test_both_ways_errors_of_both_threads(site, build):
    """A write that hangs: the reader gives up first, and the writer's own error, which says why, comes later."""
    real = site.reader_of

    def reader_of(card):
        reader = real(card)

        def w(g, d):                                                    # outside the fake's lock
            time.sleep(4)                                               # well after the reader gives up, on a loaded host too
            raise OSError(512, "Unknown error 512")
        card._dma_w = w
        return reader
    site.reader_of = reader_of
    before = threading.active_count()
    r = session(site, build, "rates")
    assert r.rc == 1 and r.rec["failed_checks"] == ["host"] and threading.active_count() == before
    assert "no output at beat" in details(r) and "errno 512" in details(r) and len(r.rec["failures"]) == 2, details(r)
