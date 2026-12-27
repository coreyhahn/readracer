# SPDX-License-Identifier: Apache-2.0
"""A batch that makes no progress is read twice before any ABORT, and the failure says what moved (Task 9 fix round 6). The
check that failed stays the same one: this is diagnosis only."""
import errno
import functools
import subprocess

import pytest

import km_card as K
import km_session as S

from .test_km_session import FakeSite, build, changed, memoised, passed_vectors, session, site, small_cut  # noqa: F401
from .test_km_session_ends import details
from .test_km_session_exits import BIN, km_host  # noqa: F401

KINDS = {   # what stands still -> what the failure says of it, and what it must not say
    "doorbell": ("nothing moved: a lost doorbell or a dead stream; no beat of the batch reached the engine",
                 ("walk", "memory side")),
    "stream": ("nothing moved but IN_STARVE: the engine waits for input, a lost doorbell or a dead stream",
               ("walk", "memory side")),
    "walk": ("a long walk: LINES[2] still rising, LOOKUPS still", ("memory side", "nothing moved")),
    "reads": ("the memory side: 3 reads in flight on channel 2 that never return", ("walk", "nothing moved")),
    "ar": ("the memory side: channel 2 takes no read address", ("walk", "nothing moved"))}
NO_RECORDS = "km_host: error: timeout: no records arrive\n"


def stall_at(site, go, kind, then=lambda card: None):
    """Batch number `go` stands still, on channel 2; nobody waits 10 s of the fake's time for it."""
    def arm(card):
        memoised(card)
        real = card._go

        def _go():
            if card.go_count + 1 == go:
                card.stall(kind, 2)
                then(card)
            real()
        card._go = _go
        card.run_batch = functools.partial(card.run_batch, timeout_s=0.2)
    changed(site, arm)


def timing_out(site, text=NO_RECORDS, then=lambda card: None):
    """The played km_host ends as the real one does when no records arrive."""
    def run_host(cmd, card, log, stop=None, real=site.run_host):
        try:
            return real(cmd, card, log, stop)
        except K.BatchTimeout:
            log.write_text(text)
            then(card)
            return 1
    site.run_host = run_host


def readings(r):
    (x,) = r.rec["stalls"]
    assert x["moved"] in details(r).replace("\\n", "\n")
    return x, x["readings"]


@pytest.mark.parametrize("where", ["km_host", "run_batch", "partial"])
@pytest.mark.parametrize("kind", KINDS)
def test_what_moved(site, build, kind, where):
    stall_at(site, 3, kind)
    timing_out(site)
    r = session(site, build, *{"km_host": ("measure", "--config", "pairs"), "run_batch": ("vectors",),
                               "partial": ("abort",)}[where])
    x, (a, b) = readings(r)
    says, never = KINDS[kind]
    assert says in x["moved"] and not [w for w in never if w in x["moved"]], x["moved"]
    dead = where == "partial" and kind in ("reads", "ar")           # its ABORT cannot end either: a failure of its own
    assert r.rc == 1 and r.rec["valid"] == 0
    assert r.rec["failed_checks"] == (["status"] + ["host"] * dead if where == "partial" else ["host"]), details(r)
    assert {"km_host": "no records arrive", "run_batch": "BatchTimeout: no progress", "partial": "never came to its end"}[
        where] in details(r)
    assert 0.1 <= (b["t_ns"] - a["t_ns"]) / 1e9 < 0.12
    for y in (a, b):                                                # before any ABORT
        assert y["STATUS"] & 1 and y["STATUS"] >> K.ST_AB_ST & 3 == 0 and not y["STATUS"] >> K.STATUS_BITS["ABORT_TAIL"] & 1
        assert {"KB_STATUS", "IN_HEAD", "IN_TAIL", "IN_WR", "OUT_HEAD", "OUT_TAIL", "FRAGS_IN", "CALLS_OUT", "LOOKUPS", "LINES",
                "AR_STALL", "INFLIGHT", "IN_STARVE", "OUT_STALL", "ENG_CYC", "PROBE_OVR"} <= set(y)


@pytest.mark.parametrize("when", ["before", "between", "device error", "error between"])
def test_a_dead_card_is_said_to_be_dead(site, build, when):
    """Nothing hangs, km_host's own reason stays, and no further register is asked once one does not answer."""
    asked = []

    def die(card):
        if when == "before":
            card.vanish()
            return

        def broken(addr):
            asked.append(addr)
            raise K.DeviceError("CSR read", f"at {addr:#x}", errno.EIO, "Input/output error")

        def sleep(s, real=card.sleep):
            real(s)
            if s >= 0.1 and when != "device error":
                card.vanish() if when == "between" else setattr(card, "rd", broken)
        card.sleep = sleep
        if when == "device error":
            card.rd = broken
    stall_at(site, 3, "walk")
    timing_out(site, then=die)
    r = session(site, build, "measure", "--config", "pairs")
    x, got = readings(r)
    assert r.rc == 1 and "host" in r.rec["failed_checks"] and "no records arrive" in details(r), details(r)
    assert ("could not be read" if "error" in when else "the card does not answer") in x["moved"], x["moved"]
    assert "walk" not in x["moved"] and "nothing moved" not in x["moved"]
    assert len(got) == (2 if "between" in when else 1)


@pytest.mark.parametrize("text", ["km_host: error: timeout: the --escalate-cmd process does not give an answer\n",
                                  "km_host: error: failed: errno 5\n"])
def test_a_host_that_ended_for_another_reason_is_not_diagnosed(site, build, text):
    stall_at(site, 3, "walk")
    timing_out(site, text)
    r = session(site, build, "measure", "--config", "pairs")
    assert r.rec["failed_checks"] == ["host"] and r.rec["stalls"] == [] and text.strip() in details(r)


def test_a_stop_signal_during_the_readings_loses_nothing(site, build):
    def then(card):
        card.err.add("READ_ERR")

        def sleep(s, real=card.sleep):
            real(s)
            if s >= 0.1:
                raise KeyboardInterrupt
        card.sleep = sleep
    stall_at(site, 3, "walk")
    timing_out(site, then=then)
    try:
        r = session(site, build, "measure", "--config", "pairs")
    except KeyboardInterrupt:
        r = None
    text = (site.evidence / "s" / "session.json").read_text()
    assert "STATUS.READ_ERR" in text and "no records arrive" in text and "KeyboardInterrupt" in text
    assert '"valid": 0' in text and (r is None or r.rc)


def test_the_real_km_host_s_timeout_is_recognised(site, build, km_host):
    e = site.configs["pairs"].expected
    timing_out(site)
    played = site.run_host

    def run_host(cmd, card, log, stop=None):
        rc = played(cmd, card, log, stop)
        if rc == 1:
            real = [str(BIN), *cmd[1:], "--host-ring", str(64 << 20), "--timeout-s", "1"]
            real[real.index("--backend") + 1] = f"stub:calls={e}/calls.bin,fault=hang"
            with open(log, "wb") as f:
                rc = subprocess.run(real, stdout=f, stderr=subprocess.STDOUT, timeout=60).returncode
        return rc
    site.run_host = run_host
    stall_at(site, 3, "walk")
    r = session(site, build, "measure", "--config", "pairs")
    x, _ = readings(r)
    assert r.rec["failed_checks"] == ["host"] and "km_host: error: timeout: no records arrive" in details(r)
    assert "a long walk" in x["moved"]


# ------------------------------------------------------------------------------------------------ the sentence

def reading(**kw):
    zero = {"STATUS": 1, "KB_STATUS": 0, "IN_HEAD": 100, "IN_TAIL": 100, "OUT_HEAD": 7, "OUT_TAIL": 7,
            "FRAGS_IN": 5, "CALLS_OUT": 5,
            **{k: 0 for k in ("ENG_CYC", "IN_STARVE", "OUT_STALL")},
            **{k: [0] * 4 for k in ("LOOKUPS", "LINES", "AR_STALL", "INFLIGHT", "PROBE_OVR")}}
    return {"t_ns": 0, **zero, **kw}


CYC = 25_000_000


@pytest.mark.parametrize("later, says, never", [
    ({"ENG_CYC": CYC}, "nothing moved but the clock", ("walk", "memory side")),
    ({"ENG_CYC": CYC, "LOOKUPS": [9, 0, 0, 1], "LINES": [9, 0, 0, 1]}, "still working: LOOKUPS[0], LOOKUPS[3]",
     ("walk", "nothing")),
    ({"ENG_CYC": CYC, "CALLS_OUT": 6, "OUT_HEAD": 8}, "still working: OUT_HEAD, CALLS_OUT", ("walk", "nothing")),
    # one channel is stuck and another walks: both; a read under way is not one that never returns
    ({"ENG_CYC": CYC, "LINES": [0, 5, 0, 0], "INFLIGHT": [CYC, 70 * 5, 0, 2 * CYC]},
     "1 read in flight on channel 0 that never returns, 2 reads in flight on channel 3 that never return", ("nothing",)),
    ({"ENG_CYC": CYC, "LINES": [0, 5, 0, 0], "INFLIGHT": [CYC, 70 * 5, 0, 0]}, "a long walk: LINES[1]", ("nothing",)),
    ({"ENG_CYC": CYC, "INFLIGHT": [70, 0, 0, 0]}, "INFLIGHT[0] +70", ("never return", "walk")),
    ({"ENG_CYC": CYC, "OUT_STALL": CYC, "OUT_TAIL": 7}, "the records are not taken", ("walk", "memory")),
    ({"STATUS": 2}, "the batch ended between the readings", ("walk", "nothing")),
])
def test_the_sentence(later, says, never):
    got = S.what_moved(reading(), reading(**later))
    assert says in got and not [w for w in never if w in got], got


def test_the_sentence_for_an_idle_engine():
    got = S.what_moved(reading(STATUS=2), reading(STATUS=2))
    assert "the engine was idle" in got and "nothing moved" not in got
