# SPDX-License-Identifier: Apache-2.0
"""Nothing unexpected that the card reports is dropped (Task 9 fix round 4): not by a kill that is made again, by the median
of the time base, by km_host's exit 5, by an ABORT that clears it, or after the last check. Recorded, it voids the session."""
import errno
import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

import km_card as K
import km_session as S

from .test_km_session import FakeSite, build, changed, memoised, on_pass, passed_vectors, session, site, small_cut  # noqa: F401
from .test_km_session_ends import at_the_end, details, finished, recover_as
from .test_km_session_exits import flag, kept


def aborts(r):
    return json.loads((r.evd / "abort.json").read_text())


# ------------------------------------------------------------------------------------------------ R1: the kill made again

BAD_TRY = {     # what the card shows after the first kill of every host_killed ABORT, BUSY = 0 each time -> the check
    "READ_ERR": "status", "WR_LAG": "buffer", "ABORT_TAIL": "host", "slow": "host", "no DONE": "status", "CALLS_OUT": "status"}


@pytest.mark.parametrize("fault", BAD_TRY)
def test_a_kill_made_again_hides_nothing(site, build, fault):
    real, late = site.run_host, []

    def run_host(cmd, card, log, stop=None):
        rc = real(cmd, card, log, stop)
        if "_try" not in log.name:
            finished(card)
            late.append(log.name)
            if fault == "READ_ERR":
                card.err.add(fault)
            elif fault == "WR_LAG":
                card.sticky.add(fault)
            elif fault == "no DONE":
                card.err.discard("DONE")
            elif fault == "CALLS_OUT":
                card.cnt[fault] -= 1
        return rc
    site.run_host = run_host
    recover_as(site, lambda k, card, r: r if k != 66 else {         # the start, 65 other ABORTs, then the one before the retry
        "ABORT_TAIL": {**r, "abort_tail": 1}, "slow": {**r, "seconds": 5.0}}.get(fault, r))
    r = session(site, build, "abort")
    assert r.rc == 1 and r.rec["failed_checks"] == [BAD_TRY[fault]], details(r)
    want = {"slow": "5.000 s", "no DONE": "DONE 0"}.get(fault, fault)
    assert want in details(r)
    run = aborts(r)["runs"][-1]
    assert run["kind"] == "host_killed" and len(late) == len(run["kills"]) == 1
    k = run["kills"][0]
    assert k["exit"] == -15 and k["busy"] == 0 and isinstance(k["status"], int) and isinstance(k["kb_status"], int)
    assert fault != "READ_ERR" or k["status"] >> K.ST_READ_ERR & 1


# ------------------------------------------------------------------------------------------------ R2: the time base

def on_go(site, gos, fn):
    """fn(card) in place of the engine's step, while GO number n (from 1) in `gos` is the last."""
    def arm(card):
        memoised(card)
        real = card._eng_step
        card._eng_step = lambda: fn(card, real) if card.go_count in gos else real()
    changed(site, arm)


def test_a_hang_in_the_time_base_is_no_host_stall(site, build):
    """The engine stands still until the ABORT in 2 of the 5 batches of each TRACE setting."""
    on_go(site, (2, 4, 7, 9), lambda card, real: None)
    r = session(site, build, "abort")
    assert r.rc == 1 and r.rec["failed_checks"] == ["status"] and "never came to its end" in details(r), details(r)
    assert "BUSY 1" in details(r) and r.rec["end_state"]["status"]["BUSY"] == 0         # recovered before the end
    rec = aborts(r)
    assert not rec["runs"] and [x["end"] for x in rec["whole_batches"]["trace_0"]] == ["whole", "stalled"]


def test_an_error_bit_in_the_time_base(site, build):
    def step(card, real):
        real()
        card.err.add("READ_ERR")
    on_go(site, (3,), step)
    r = session(site, build, "abort")
    assert r.rc == 1 and r.rec["failed_checks"] == ["status"] and "READ_ERR" in details(r), details(r)


def in_partial(monkeypatch):
    """-> a list that holds what kind of batch Session.partial is moving, if it is."""
    real, now = S.Session.partial, []

    def partial(self, *a, **kw):
        now.append(next((k for k, on in (("input_cut", "beats_in" in kw), ("output_full", kw.get("read") is False),
                                         ("random", "until_ns" in kw)) if on), "whole"))
        try:
            return real(self, *a, **kw)
        finally:
            now.clear()
    monkeypatch.setattr(S.Session, "partial", partial)
    return now


@pytest.mark.parametrize("kind", ["whole", "random", "input_cut", "output_full"])
def test_a_wrong_record_of_a_batch_that_is_only_timed_or_cut(site, build, monkeypatch, kind):
    """The records of these batches were read and thrown away, or not read."""
    now, seen = in_partial(monkeypatch), []

    def arm(card):
        memoised(card)
        real = card._out_beat

        def beat(b, last=None):
            if now == [kind] and not seen and card.go_count != 1 and card.out_n > 20:
                seen.append(1)
                b = b[:4] + bytes([b[4] ^ 1]) + b[5:]
            return real(b, last)
        card._out_beat = beat
    changed(site, arm)
    r = session(site, build, "abort")
    assert seen and r.rc == 1 and r.rec["failed_checks"] == ["call"], details(r)


@pytest.mark.parametrize("kind", ["input_cut", "output_full"])
def test_a_hang_in_a_batch_that_is_cut(site, build, monkeypatch, kind):
    """The engine stops early, not where the missing input or the full ring stops it."""
    now = in_partial(monkeypatch)

    def arm(card):
        memoised(card)
        real = card._eng_step
        card._eng_step = lambda: None if now == [kind] and card.cnt["CALLS_OUT"] > 100 else real()
    changed(site, arm)
    r = session(site, build, "abort")
    assert r.rc == 1 and r.rec["failed_checks"] == ["status"] and kind in r.rec["failures"][0]["run"], details(r)


@pytest.mark.parametrize("kind", ["random", "input_cut", "output_full", "idle", "host_killed"])
@pytest.mark.parametrize("bit, check", [("READ_ERR", "status"), ("AXI_ERR", "buffer")])
def test_an_error_bit_that_the_abort_would_clear(site, build, monkeypatch, kind, bit, check):
    real = S.Session.one_abort

    def one_abort(self, run, *a):
        if run["kind"] == kind:
            (self.card.err if check == "status" else self.card.sticky).add(bit)
        return real(self, run, *a)
    monkeypatch.setattr(S.Session, "one_abort", one_abort)
    changed(site, memoised)
    r = session(site, build, "abort")
    assert r.rc == 1 and r.rec["failed_checks"] == [check] and bit in details(r), details(r)
    assert aborts(r)["runs"][-1]["i"] == S.ABORT_KINDS.index(kind)


# ------------------------------------------------------------------------------------------------ S1-S4 (fix round 5)

@pytest.mark.parametrize("bad, exits", [(1, 0), (2, 0), (3, 1)])
def test_a_kill_after_a_second_go_does_not_count(site, build, bad, exits):
    """The GO of km_host's second batch cleared what the card said of the first."""
    changed(site, memoised)
    real, n = site.run_host, []

    def run_host(cmd, card, log, stop=None):
        rc = real(cmd, card, log, stop)
        n.append(1)
        card.go_count += len(n) <= bad                              # one more GO since it started, BUSY = 1
        return rc
    site.run_host = run_host
    r = session(site, build, "abort")
    run = next(x for x in aborts(r)["runs"] if x["kind"] == "host_killed")
    assert [k["gos"] for k in run["kills"]] == ([2] * bad + [1])[:3] and all(k["busy"] for k in run["kills"])
    assert all(k["recovery"]["abort_tail"] == 1 for k in run["kills"] if k["gos"] == 2)
    assert r.rc == exits and r.rec["failed_checks"] == ["host"] * exits, details(r)
    assert not exits or "3 kills" in details(r)


def test_the_last_whole_beat_of_a_cut_batch_is_missing(site, build, monkeypatch):
    real, n = S.Session.partial, []

    def partial(self, *a, **kw):
        if "beats_in" in kw and not n:
            n.append(1)
            self.card.drop_record_beat(684)                         # of 685 (tb_km_top "cut stream": exactly that many)
        return real(self, *a, **kw)
    monkeypatch.setattr(S.Session, "partial", partial)
    changed(site, memoised)
    r = session(site, build, "abort")
    assert r.rc == 1 and r.rec["failed_checks"] == ["status"] and "684 beats of records out, not 685" in details(r), details(r)


def test_a_random_abort_that_came_too_late_is_drawn_again(site, build, capsys):
    """Host jitter: 20 cases miss once, one misses twice, one three times. The card is right, and every draw is on record."""
    changed(site, memoised)
    late = [50.0, 0.5] * 20 + [50.0, 50.0, 0.5] + [50.0] * 3
    site.rng = SimpleNamespace(random=lambda: late.pop(0) if late else 0.5)
    r = session(site, build, "abort")
    runs = [x for x in aborts(r)["runs"] if x["kind"] == "random"]
    assert r.rc == 0, details(r)
    assert "ABORT 70/70 recovered, in 94 draws" in capsys.readouterr().out
    assert [sum(x["i"] == i for x in runs) for i in range(50)] == [2] * 20 + [3, 3] + [1] * 28
    assert sum(x["busy"] for x in runs) == 49 and all(x["next_batch"] == {} and x["problems"] == [] for x in runs)
    assert all(x["batch"]["end"] == ("cut" if x["busy"] else "whole") for x in runs)


@pytest.mark.parametrize("when", ["in the batch", "at the ABORT"])
def test_an_engine_that_drops_busy_is_no_late_abort(site, build, monkeypatch, when):
    now, real, n = in_partial(monkeypatch), S.Session.one_abort, []

    def arm(card):
        memoised(card)
        step = card._eng_step

        def eng_step():
            step()
            if when == "in the batch" and now == ["random"] and card.cnt["CALLS_OUT"] > 100 and card.eng:
                card.eng = None
        card._eng_step = eng_step

    def one_abort(self, run, *a):
        if when == "at the ABORT" and not n:
            n.append(1)
            self.card.eng = None
        return real(self, run, *a)
    monkeypatch.setattr(S.Session, "one_abort", one_abort)
    site.rng = SimpleNamespace(random=lambda: 0.5)
    changed(site, arm)
    r = session(site, build, "abort")
    assert r.rc == 1 and r.rec["failed_checks"] == ["status"], details(r)


@pytest.mark.parametrize("fault", ["record", "batches"])
def test_a_killed_host_that_finished_is_judged(site, build, fault):
    changed(site, memoised)
    real, n = site.run_host, []

    def run_host(cmd, card, log, stop=None):
        n.append(1)
        if len(n) > 1:
            return real(cmd, card, log, stop)
        rc = real(cmd, card, log)
        if fault == "record":
            p = Path(flag(cmd, "calls"))
            b = bytearray(p.read_bytes())
            b[16 * 300 + 8] ^= 1
            p.write_bytes(b)
        else:
            card.go_count += 1
        return rc
    site.run_host = run_host
    r = session(site, build, "abort")
    if fault == "record":
        assert r.rc == 1 and r.rec["failed_checks"] == ["call"] and "fragment 300" in details(r), details(r)
    else:
        assert r.rc == 1 and r.rec["failed_checks"] == ["host"] and "GO_COUNT rose by 2" in details(r), details(r)


# ------------------------------------------------------------------------------------------------ R3, R4, R5: exit 5

TEXT = "km_host: records: framing: batch 1 fragment 7: the CALL record has read_index 9"


def exit_5(site, fn=lambda card: None, busy=False, error_bits=0, raw=b"r" * 48, k=2, command="measure"):
    """km_host's run k ends with 5, as its USAGE says it; fn(card) after it."""
    real, n = site.run_host, []

    def run_host(cmd, card, log, stop=None):
        n.append(1)
        if len(n) != k:
            return real(cmd, card, log, stop)
        if busy:                                                    # it stopped at a wrong record; a batch goes on
            real(cmd, card, log, lambda: True)
        log.write_text(TEXT + "\n")
        Path(flag(cmd, "calls") + ".raw").write_bytes(raw)
        Path(flag(cmd, "counters")).write_text(json.dumps({
            "failed": TEXT, "probe_overrun": 0, "oversize": 0, "malformed": 0, "error_bits": error_bits,
            "batches": [{"batch": 0, "out_bytes": 16}, {"batch": 1, "out_bytes": 32}]}))
        fn(card)
        return 5
    site.run_host = run_host


@pytest.mark.parametrize("where", ["card", "counters"])
@pytest.mark.parametrize("bit, check", [("WR_LAG", "buffer"), ("READ_ERR", "status")])
def test_exit_5_with_an_error_bit(site, build, bit, check, where):
    v = 1 << 11 + 16 if bit == "WR_LAG" else 1 << K.ST_READ_ERR
    exit_5(site, lambda c: (c.sticky if check == "buffer" else c.err).add(bit) if where == "card" else None,
           error_bits=v * (where == "counters"))
    r = session(site, build, "measure", "--config", "pairs")
    assert r.rc == 1 and set(r.rec["failed_checks"]) == {check, "framing"}, details(r)
    assert [f["check"] for f in r.rec["failures"]] == [check, "framing"] and bit in r.rec["failures"][0]["detail"]
    assert set(r.rows[1]["failed_checks"].split()) == {check, "framing"} and "read_index 9" in details(r)
    assert ("prove nothing" in details(r)) == (bit == "WR_LAG")


@pytest.mark.parametrize("bit", ["READ_ERR", None])
def test_other_failed_exits_with_an_error_bit(site, build, bit):
    def die(s, c, f):
        s.host.rc = 1
        if bit:
            c.err.add(bit)
    on_pass(2, die, "before")(site)
    r = session(site, build, "measure", "--config", "pairs")
    assert r.rc == 1 and r.rec["failed_checks"] == ["status"] * bool(bit) + ["host"], details(r)


TOLD = "km_host: the card's error bits in the 3 complete batches: "         # the second line of a km_host that ends early
TIMEOUT = "km_host: error: timeout: no records arrive\n"
READ_1, TAXON_2 = "STATUS.READ_ERR first in batch 1", "STATUS.TAXON_ERR first in batch 2"
LAG_2 = "KB_STATUS.WR_LAG first in batch 2"


def ends_early(site, text, card=lambda c: None, rc=1):
    real, n = site.run_host, []

    def run_host(cmd, c, log, stop=None):
        n.append(1)
        if len(n) != 2:
            return real(cmd, c, log, stop)
        log.write_text(text)
        card(c)
        return rc
    site.run_host = run_host


def by_check(r):
    assert r.rc == 1 and r.rec["valid"] == 0 and len(r.rec["failures"]) == len(r.rec["failed_checks"]), details(r)
    assert set(r.rows[1]["failed_checks"].split()) == set(r.rec["failed_checks"])
    return {f["check"]: f["detail"] for f in r.rec["failures"]}


@pytest.mark.parametrize("items, checks", [
    ([READ_1], ["status"]), ([LAG_2], ["buffer"]), ([TAXON_2, READ_1, LAG_2], ["status", "buffer"])], ids=str)
@pytest.mark.parametrize("first", [TIMEOUT, "km_host: error: C2H DMA at 0x400200000 failed: errno 5\n",
                                   "km_host: error: " + "x" * 2000 + "\n"], ids=["timeout", "dma", "long"])
@pytest.mark.parametrize("tail", ["", "y" * 600 + "\n"], ids=["last", "far from the end"])
def test_error_bits_that_only_km_host_still_knows(site, build, items, checks, first, tail):
    """The next GO has cleared them on the card. They are their own checks, beside `host`, wherever the line stands."""
    ends_early(site, first + TOLD + ", ".join(items) + "\n" + tail)
    got = by_check(session(site, build, "measure", "--config", "pairs"))
    assert list(got) == [*checks, "host"]
    for x in items:
        assert x in got["buffer" if x.startswith("KB") else "status"] and "3 complete batches" in got[checks[0]]
    assert "km_host exit 1" in got["host"] and ("prove nothing" in got.get("buffer", "")) == (LAG_2 in items)


def test_told_bits_stand_beside_those_on_the_card(site, build):
    def card(c):
        c.err.add("DEPTH_ERR")
        c.sticky.add("AXI_ERR")
    ends_early(site, TIMEOUT + TOLD + ", ".join([READ_1, LAG_2]) + "\n", card)
    got = by_check(session(site, build, "measure", "--config", "pairs"))
    assert list(got) == ["status", "buffer", "host"]
    assert "STATUS.DEPTH_ERR" in got["status"] and READ_1 in got["status"]
    assert "KB_STATUS.AXI_ERR" in got["buffer"] and LAG_2 in got["buffer"] and "no records arrive" in got["host"]


def test_told_bits_of_a_card_that_no_longer_answers(site, build):
    def card(c):
        real = c.rd

        def rd(addr):
            if addr == K.CSR_STATUS:
                raise K.DeviceError("CSR read", f"at {addr:#x}", errno.EIO, "Input/output error")
            return real(addr)
        c.rd = rd
    ends_early(site, TIMEOUT + TOLD + READ_1 + "\n", card)
    r = session(site, build, "measure", "--config", "pairs")
    assert r.rc == 1 and {"status", "host"} <= set(r.rec["failed_checks"]) and READ_1 in details(r), details(r)
    assert "no records arrive" in details(r)


def test_told_bits_with_exit_5(site, build):
    """Its counters file names the bits too: both stay."""
    exit_5(site, error_bits=1 << K.ST_READ_ERR)
    real = site.run_host

    def run_host(cmd, c, log, stop=None):
        rc = real(cmd, c, log, stop)
        if rc == 5:
            log.write_text(log.read_text().rstrip("\n") + "\n" + TOLD + ", ".join([READ_1, LAG_2]) + "\n")
        return rc
    site.run_host = run_host
    got = by_check(session(site, build, "measure", "--config", "pairs"))
    assert list(got) == ["status", "buffer", "framing"] and "km_host's counters: STATUS.READ_ERR" in got["status"]
    assert READ_1 in got["status"] and LAG_2 in got["buffer"] and "read_index 9" in got["framing"]


@pytest.mark.parametrize("line", [
    TOLD, TOLD + "STATUS.READ_ERR", TOLD + READ_1 + ",", TOLD + READ_1 + ", rubbish", TOLD + "STATUS.READ_ERR first in batch x",
    TOLD.replace("3 complete", "some complete") + READ_1,
    TOLD + "OTHER.READ_ERR first in batch 1", TOLD + READ_1[:-1] + "\ufffd"])
@pytest.mark.parametrize("tail", ["", "y" * 600 + "\n"], ids=["last", "far from the end"])
def test_a_told_line_that_does_not_parse_stays_with_host(site, build, line, tail):
    ends_early(site, TIMEOUT + line + "\n" + tail)
    got = by_check(session(site, build, "measure", "--config", "pairs"))
    assert list(got) == ["host"] and line.strip() in got["host"]


def test_a_bit_that_this_tool_does_not_know_is_filed_too(site, build):
    ends_early(site, TIMEOUT + TOLD + "STATUS.NEW_ERR first in batch 0\n")
    got = by_check(session(site, build, "measure", "--config", "pairs"))
    assert "STATUS.NEW_ERR first in batch 0" in got["status"]


@pytest.mark.parametrize("line, check", [(READ_1, "status"), ("rubbish", "host")])
def test_told_bits_of_a_kill_that_is_made_again(site, build, line, check):
    """The kill came after the second GO, and the next try would pass: what km_host told of the first batch still counts."""
    changed(site, memoised)
    real, n = site.run_host, []

    def run_host(cmd, card, log, stop=None):
        rc = real(cmd, card, log, stop)
        n.append(1)
        if len(n) == 1:
            card.go_count += 1
            log.write_text("km_host: stopped by signal 15; no output\n" + TOLD.replace("3", "1") + line + "\n")
        return rc
    site.run_host = run_host
    r = session(site, build, "abort")
    assert r.rc == 1 and r.rec["failed_checks"] == [check] and line in details(r), details(r)


@pytest.mark.parametrize("recovers", [True, False])
def test_exit_5_while_the_engine_runs(site, build, recovers):
    exit_5(site, lambda c: c.hang_busy(not recovers), busy=True)
    r = session(site, build, "measure", "--config", "pairs")
    x = kept(r)
    assert "BUSY = 1" in details(r) and x["card"]["busy"] == 1 and r.rec["failures"][0]["check"] == "framing"
    if not recovers:
        assert r.rec["failed_checks"] == ["framing", "host"] and "RecoveryFailed" in details(r), details(r)
        return
    assert r.rec["failed_checks"] == ["framing"] and len(r.rec["failures"]) == 1, details(r)
    assert r.rec["aborts_after_first_go"] == r.rec["aborts_of_recoveries"] == 2     # on record, and not a failed `aborted`
    assert r.rec["end_state"]["status"]["BUSY"] == 0 and r.rows[1]["readback_ok"] == "1"


def test_exit_5_and_a_recovery_that_is_wrong(site, build):
    recover_as(site, lambda k, card, r: {**r, "seconds": 5.0} if k else r)
    exit_5(site, busy=True)
    r = session(site, build, "measure", "--config", "pairs")
    assert r.rec["failed_checks"] == ["framing", "host"] and "5.000 s" in details(r), details(r)


def full_for(monkeypatch, name):
    """No space for the bytes of files with this in their name."""
    real = os.fsync

    def fsync(fd):
        if name in os.readlink(f"/proc/self/fd/{fd}"):
            raise OSError(errno.ENOSPC, "No space left on device")
        return real(fd)
    monkeypatch.setattr(S.os, "fsync", fsync)


def test_exit_5_and_a_full_disk_at_the_counters(site, build, monkeypatch):
    """The window of the records still begins at the batch that km_host names."""
    monkeypatch.setattr(S, "RAW_LIMIT", 32)
    full_for(monkeypatch, "pairs_p2.counters.json")
    exit_5(site, raw=b"a" * 16 + b"b" * 32 + b"c" * 16)
    r = session(site, build, "measure", "--config", "pairs")
    assert r.rec["failed_checks"] == ["framing"] and "No space" in details(r), details(r)
    x = kept(r)                                                     # no .tmp file is left either
    assert x["first_byte"] == 16 and (r.evd / x["file"]).read_bytes() == b"b" * 32 and "No space" in x["counters_error"]


def test_a_write_that_fails_leaves_no_part(tmp_path, monkeypatch):
    full_for(monkeypatch, "x.json")
    with pytest.raises(OSError):
        S.write_atomic(tmp_path / "x.json", "{}")
    assert not list(tmp_path.iterdir())


# ------------------------------------------------------------------------------------------------ the other tolerances

@pytest.mark.parametrize("how", ["one way", "both ways"])
def test_rates_with_a_late_write_count(site, build, how):
    """KB_IN_WR behind when pwrite has returned, and right again a moment later: no sticky bit, and `bringup` fails on it."""
    n = []

    def arm(card):
        real = card.kb_rd

        def kb_rd(off):
            v = real(off)
            if off == K.KB_IN_WR and card.loopback and (how == "one way" or site.both):
                n.append(1)
                return v - (len(n) == 1)
            return v
        card.kb_rd = kb_rd
    site.both, real = False, site.reader_of
    site.reader_of = lambda card: (setattr(site, "both", True), real(card))[1]
    changed(site, arm)
    r = session(site, build, "rates")
    assert r.rc == 1 and r.rec["failed_checks"] == ["host"] and "'write_lag': 1" in details(r) and not r.rows


@pytest.mark.parametrize("what, check", [("READ_ERR", "status"), ("AXI_ERR", "buffer"), ("BUSY", "host"), ("ring", "host"),
                                         ("LOOPBACK", "host"), ("CALIB", "calib")])
def test_the_end_state_is_judged(site, build, what, check):
    """Something the card shows only after the last check."""
    def fn(card):
        if what == "READ_ERR":
            card.err.add(what)
        elif what == "AXI_ERR":
            card.sticky.add(what)
        elif what == "BUSY":
            card._hung, card.ab_left = True, 1
        elif what == "ring":
            card.out_head += 1
        elif what == "LOOPBACK":
            card.loopback = 1
        else:
            card.calib(0x7)
    at_the_end(site, fn)
    r = session(site, build, "measure", "--config", "pairs")
    assert r.rc == 1 and r.rec["valid"] == 0 and r.rec["failed_checks"] == [check] and "end state" in details(r), details(r)


@pytest.mark.parametrize("what", ["READ_ERR", "AXI_ERR", "BUSY"])
def test_a_card_that_is_not_clean_after_its_programming(site, build, what):
    def arm(card):
        if what == "READ_ERR":
            card.err.add(what)
        elif what == "AXI_ERR":
            card.sticky.add(what)
        else:
            card.ab_left = 10**6
            card.wr, real = (lambda a, v: (setattr(card, "ab_left", 1) if a == K.CSR_ABORT else None, real(a, v))[1]), card.wr
    changed(site, arm)
    r = session(site, build, "measure", "--config", "pairs")
    check = {"READ_ERR": "status", "AXI_ERR": "buffer", "BUSY": "host"}[what]
    assert r.rc == 1 and r.rec["failed_checks"] == [check] and not r.rows, details(r)


@pytest.mark.parametrize("command", ["measure", "vectors"])
@pytest.mark.parametrize("bit, check", [("AXI_ERR", "buffer"), ("CFG_ERR", "status")])
def test_an_error_bit_after_a_readback(site, build, command, bit, check):
    """The next GO would clear those of STATUS."""
    real, n = S.Session.readback, []

    def readback(self):
        r = real(self)
        n.append(1)
        if len(n) == 1:
            (self.card.sticky if check == "buffer" else self.card.err).add(bit)
        return r
    S.Session.readback = readback
    try:
        r = session(site, build, command)
    finally:
        S.Session.readback = real
    assert r.rc == 1 and r.rec["failed_checks"] == [check] and bit in details(r) and not r.rows, details(r)


def test_an_error_bit_after_a_host_pass(site, build):
    """Set after km_host read the last batch's status."""
    on_pass(2, lambda s, c, f: c.sticky.add("AXI_ERR"))(site)
    r = session(site, build, "measure", "--config", "pairs")
    assert r.rc == 1 and r.rec["failed_checks"] == ["buffer"] and "AXI_ERR" in details(r) and len(r.rows) == 2


def test_a_history_line_that_cannot_be_read(site, build):
    on_pass(2, lambda s, c, f: s.history.append("takeover"))(site)
    r = session(site, build, "measure", "--config", "pairs")
    assert r.rc == 1 and r.rec["failed_checks"] == ["identity"] and "takeover" in details(r)
