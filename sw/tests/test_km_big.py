# SPDX-License-Identifier: Apache-2.0
"""Runs of more than 100 million pairs: what must not grow with the number of wrong records, and what is refused beforehand."""
import random
from types import SimpleNamespace

import numpy as np
import pytest

import km_check as C
import km_session as S
from expect_cut import Expected


def made(n, seed=1):
    rng = random.Random(seed)
    words, off = [], [0]
    for _ in range(n):
        k = rng.randrange(4)
        words += [rng.randrange(1 << 24) << 32 | rng.randrange(1 << 32) for _ in range(k)] + [3 << 56 | k << 32]
        off.append(off[-1] + k + 1)
    calls = np.random.default_rng(seed).integers(0, 1 << 32, (n, 4), dtype=np.uint32)
    calls[:, 0] = np.arange(n)
    return Expected(n, {}, calls.tobytes(), np.array([rng.randrange(16) for _ in range(n)], np.uint8),
                    np.array(words, "<u8").view(np.uint8), np.array(off, np.int64))


def slow_trace(got, exp):
    """check_trace as it is defined: fragment by fragment."""
    out, at = [], 0
    for f, e in enumerate(C._ends(got)[1].tolist()[:exp.n]):
        if got[8 * at:8 * (e + 1)] != exp.trace(f):
            out.append(C.Mismatch(f, got[8 * at:8 * (e + 1)], exp.trace(f), exp.channels_of(f)))
        at = e + 1
    return out


@pytest.mark.parametrize("step", (1, 7, 1 << 20))
def test_trace_is_compared_by_fragment(monkeypatch, step):
    monkeypatch.setattr(C, "STEP", step)
    exp, rng = made(60), random.Random(2)
    whole = np.frombuffer(exp.trace_bin.tobytes(), "<u8")
    for k in range(150):
        w = whole.copy()
        for _ in range(rng.randrange(1, 5)):
            at, how = rng.randrange(len(w)), rng.randrange(4)
            if how == 0:
                w[at] ^= np.uint64(1 << rng.randrange(64))
            else:
                w = np.delete(w, at) if how == 1 else np.insert(w, at, w[at]) if how == 2 else w[:at]
        got = w.tobytes() + b"xyz" * (k % 3 == 0)
        assert list(C.check_trace(got, exp)) == slow_trace(got, exp)


def test_the_kept_mismatches_are_limited(monkeypatch):
    monkeypatch.setattr(C, "KEEP", 10)
    exp = made(100)
    calls = np.frombuffer(exp.calls, "<u4").reshape(-1, 4).copy()
    calls[5:, 1] ^= 1
    m = C.check_calls(calls.tobytes(), exp)
    assert (len(m), m.total, m[0].frag, m[9].frag) == (10, 95, 5, 14)
    assert m.channels == sorted({c for f in range(5, 100) for c in exp.channels_of(f)})
    words = np.frombuffer(exp.trace_bin.tobytes(), "<u8").copy()
    ends = exp.trace_off[1:] - 1
    words[ends] ^= np.uint64(1)
    t = C.check_trace(words.tobytes(), exp)
    assert (len(t), t.total) == (10, 100)
    both = m + t
    assert (both.total, len(both), both[0]) == (195, 20, m[0]) and both.channels == [0, 1, 2, 3]
    assert (m + C.Mismatches()).total == 95
    where = C.Locator(None, t)
    assert "not kept" in where.of(50).why and "no reference data" in where.of(3).why
    assert "its TRACE is right" in C.Locator(None, C.Mismatches()).of(50).why


def test_space_and_memory_of_a_session():
    """The output pass of 133 M pairs: its files, and what km_host holds until its clock has stopped."""
    c = {"n": 133_000_000}
    assert S.pass_bytes(c, 18_000_000_000) > 2 * 18_000_000_000 + 2 * 16 * c["n"]
    assert S.pass_bytes({"n": 0}, 0) == 0


def test_stage_refuses_when_the_outputs_do_not_fit(monkeypatch, tmp_path):
    fq, db, exp = tmp_path / "r.fq", tmp_path / "db", tmp_path / "exp"
    fq.write_bytes(bytes(1000))
    db.mkdir()
    exp.mkdir()
    for f in S.km_load.DB_FILES:
        (db / f).write_bytes(bytes(1000))
    (exp / "trace.bin").write_bytes(bytes(10_000))
    c = SimpleNamespace(name="x", db=db, fq=(fq,), expected=exp)
    s = SimpleNamespace(site=SimpleNamespace(shm=tmp_path, mem_available=lambda: 1 << 40, reserve_bytes=0), cfgs=[c], counts={"x": {"n": 500}}, tmp=None)
    monkeypatch.setattr(S.shutil, "disk_usage", lambda _p: SimpleNamespace(free=6_000))
    with pytest.raises(S.Refused, match="output pass"):
        S.Session.stage(s)
    monkeypatch.setattr(S.shutil, "disk_usage", lambda _p: SimpleNamespace(free=1 << 40))
    s.site.mem_available = lambda: 6_000
    with pytest.raises(S.Refused, match="memory"):
        S.Session.stage(s)


def test_kept_calls_are_limited(monkeypatch, tmp_path):
    """A wrong record in a big pass: the records around it are kept, not all of them; close_pass is called on a bare session."""
    monkeypatch.setattr(S, "CALLS_LIMIT", 160)
    exp = made(100)
    calls = bytearray(exp.calls)
    calls[16 * 50 + 4] ^= 1
    mm = C.check_calls(bytes(calls), exp)
    (tmp_path / "rows").mkdir()
    s = SimpleNamespace(evd=tmp_path, traced=None, after_pass=lambda *a: None, count=lambda *a: None, fail_all=lambda *a: None, log=lambda *a: None,
                        add_row=lambda *a: [], locate=lambda *a: None, did=lambda *a: None, check_signal=lambda: None)
    side = {}
    S.Session.close_pass(s, "p", "step", {"e2e_s": ""}, side, {"call": C.describe(mm[0])}, mm, bytes(calls), "host", None)
    assert (tmp_path / "rows" / "p.calls.bin").read_bytes() == calls[800:960]
    assert side["calls_bin"]["first_byte"] == 800 and side["calls_bin"]["source_bytes"] == 1600
