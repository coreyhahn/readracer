# SPDX-License-Identifier: Apache-2.0
"""A wrong record is led back to a channel and a line through its TRACE (Task 9 fix round 7). Text only: the failure is on
record and on disk before, and nothing that happens while locating changes it."""
import builtins
import json
import os
import re
import signal

import pytest

import km_card as K
import km_check as C
import km_session as S
from kmer import layout, vecfmt
from kmer.k2db import K2Db

from .test_km_session import FakeSite, build, changed, on_pass, passed_vectors, session, site, small_cut  # noqa: F401
from .test_km_session_ends import details

HOST = "measure", "--config", "pairs"               # passes 1 to 3 without TRACE, pass 4 with it


def side(r, name):
    return json.loads((r.evd / "rows" / f"{name}.json").read_text())


def flip_in_vectors(site, vector_cases, ch, batch):
    """The first lookup of the channel that hits its home cell, in a line that no earlier one has read, reads one wrong bit in the
    batch's run -> [fragment, line]."""
    at, n = [], []

    def victim(card):
        seen = set()
        for f, c in enumerate(vector_cases("synth", "db")):
            for (c1, line, probed), home in zip(c["expected"]["lookups"], c["expected"]["lookup_home"]):
                cell = home % 16
                if c1 == ch and probed == 1 and line not in seen and any(card.mem.line(ch, line)[4 * cell:4 * cell + 4]):
                    return f, line, 32 * cell
                if c1 == ch:
                    seen.update(range(line, line + 1 + (cell + probed - 1) // 16))

    def arm(card):
        run_batch = card.run_batch

        def flipped(*a, **kw):
            n.append(1)
            if len(n) == batch:
                f, line, bit = victim(card)
                at.extend((f, line))
                card.flip_read_once(ch, line, bit)
            return run_batch(*a, **kw)
        card.run_batch = flipped
    changed(site, arm)
    return at


def cut_reads(site):
    c = site.configs["pairs"]
    return [[m.seq for m in f] for f in S.C.reads.read_fragments([str(p) for p in c.fq], paired=True)], K2Db(str(c.db))


@pytest.mark.parametrize("ch", [0, 3])
def test_a_flip_in_a_vector_set_is_located(site, build, vector_cases, ch, capsys):
    at = flip_in_vectors(site, vector_cases, ch, 3)
    r = session(site, build, "vectors")
    f, line = at
    assert r.rc == 1 and r.rec["failed_checks"] == ["call"] and len(r.rec["failures"]) == 1
    want = f"fragment {f}: located at channel {ch} line {line} "
    assert want in details(r) and f"1 in channel {ch}" in details(r) and "not located" not in details(r)
    x = side(r, "vectors_synth_db_t1_p2")
    assert want in x["failures"]["call"] and all(want in m["text"] for m in x["mismatches"])
    assert x["located"]["channels"] == {str(ch): 1} and x["located"]["ended_early"] is None
    out = capsys.readouterr().out
    assert 0 < out.index("CHECK FAILED call") < out.index("LOCATED")


@pytest.mark.parametrize("ch", [0, 3])
def test_a_flip_under_km_host_is_located(site, build, ch):
    """The full index and the FASTQ files of the pass; the engine of the fake reads the wrong bit itself."""
    frags, db = cut_reads(site)
    lay, at = layout.Layout(db.capacity, 0), []

    def arm(s, card, _files):
        seen = set()
        for f, seqs in enumerate(frags):
            for home, probed, taxon in C.lookup_of_kmer(db, seqs)[1]:
                c1, line = lay.locate(home)
                if c1 == ch and probed == 1 and taxon and line not in seen:
                    at.extend((f, line))
                    return card.flip_read_once(ch, line, 32 * (home % 16))
                if c1 == ch:
                    seen.update(range(line, line + 1 + (home % 16 + probed - 1) // 16))
    on_pass(4, arm, "before")(site)
    r = session(site, build, *HOST)
    assert at and r.rc == 1 and r.rec["failed_checks"] == ["call"], details(r)
    assert f"fragment {at[0]}: located at channel {ch} line {at[1]} " in details(r), details(r)
    assert f"channel {ch} line {at[1]} " in side(r, "pairs_poutput")["mismatches"][0]["text"]


def test_without_trace_it_is_not_located(site, build, vector_cases, monkeypatch):
    monkeypatch.setattr(C, "locate", lambda *a: pytest.fail("nothing to locate with"))
    at = flip_in_vectors(site, vector_cases, 0, 2)
    r = session(site, build, "vectors")
    assert r.rc == 1 and r.rec["failed_checks"] == ["call"]
    assert f"fragment {at[0]}: not located (no TRACE to locate it with)" in details(r), details(r)
    assert "located" not in side(r, "vectors_synth_db_t0_p1")


# ------------------------------------------------------------------------ nothing is lost, nothing changes

def wrong_traces(site, frags, also=lambda s: None):
    """The TRACE parts of these fragments come back with one wrong taxon each."""
    e = S.expect_cut.load_expected(site.configs["pairs"].expected)

    def go(s, _card, files):
        p = files["calls"].with_name(files["calls"].name + ".trace")
        b = bytearray(p.read_bytes())
        for f in frags:
            o = 8 * int(e.trace_off[f])
            at = next(i for i in range(o, o + len(e.trace(f)), 8) if b[i + 7] == vecfmt.KIND_TAXON and any(b[i:i + 4]))
            b[at + 2] ^= 1
        p.write_bytes(b)
        also(s)
    on_pass(4, go)(site)


@pytest.fixture
def some(site):
    """Fragments with a k-mer that hits, in order."""
    e = S.expect_cut.load_expected(site.configs["pairs"].expected)
    return [f for f in range(e.n) if any(b[7] == vecfmt.KIND_TAXON and any(b[:4]) for b in (
        e.trace(f)[i:i + 8] for i in range(0, len(e.trace(f)) - 8, 8)))]


def same_failure(r, n):
    assert r.rc == 1 and r.rec["valid"] == 0 and r.rec["failed_checks"] == ["call"] and len(r.rec["failures"]) == 1, details(r)
    assert f"call: {n} records differ from the model's; fragment " in details(r)
    assert " got " in details(r) and " want " in details(r)
    assert [x["failed_checks"] for x in r.rows] == ["", "", "", "call"]
    x = side(r, "pairs_poutput")
    assert len(x["mismatches"]) == n and x["checks"]["call"] == "failed"
    assert x["failures"]["call"] == r.rec["failures"][0]["detail"]
    return x


@pytest.mark.parametrize("missing", ["reads", "index"])
def test_missing_reference_data_leaves_the_failure(site, build, some, monkeypatch, missing):
    def gone(s):
        if missing == "reads":
            for p in s.shm.rglob("*.fastq"):
                p.unlink()
        else:
            monkeypatch.setattr(C, "K2Db", lambda p: open(p + "/absent"))
    wrong_traces(site, some[:3], gone)
    x = same_failure(session(site, build, *HOST), 3)
    assert all("not located (no usable reference data: FileNotFoundError" in m["text"] for m in x["mismatches"]), x["mismatches"]
    assert x["located"]["channels"] == {}


def on_disk(site):
    """The failure as it stands in the evidence at this moment."""
    d = site.evidence / "s"
    rec, x = (json.loads(p.read_text()) for p in (d / "session.json", d / "rows" / "pairs_poutput.json"))
    f = rec["failures"][0]
    return f["check"], f["detail"], x["failures"]["call"], (d / "runs.csv").read_text().count("call")


@pytest.mark.parametrize("how", ["SIGTERM", "KeyboardInterrupt", "RuntimeError", "MemoryError"])
def test_what_ends_the_locating_loses_nothing(site, build, some, monkeypatch, how):
    real, n, then = C.locate, [], []

    def locate(*a):
        n.append(1)
        if len(n) == 2:
            then.append(on_disk(site))
            if how != "SIGTERM":
                raise getattr(builtins, how)("x")
            os.kill(os.getpid(), signal.SIGTERM)
        return real(*a)
    monkeypatch.setattr(C, "locate", locate)
    wrong_traces(site, some[:4])
    if how == "KeyboardInterrupt":
        with pytest.raises(KeyboardInterrupt):
            session(site, build, *HOST)
        rec = json.loads((site.evidence / "s" / "session.json").read_text())
        assert rec["valid"] == 0 and rec["failures"][0]["check"] == "call"
        assert "4 records differ" in rec["failures"][0]["detail"]
    else:
        x = same_failure(session(site, build, *HOST), 4)
        assert "located at channel" in x["mismatches"][0]["text"] and "not located" in x["mismatches"][3]["text"]
        assert ("stop signal came (SIGTERM)" if how == "SIGTERM" else how) in x["located"]["ended_early"]
    (check, detail, row, rows), = then
    assert len(n) == 2 and check == "call" and "4 records differ" in detail and row == detail and rows
    assert "not located (locating had not run when this was written)" in detail


def test_the_limits(site, build, some, monkeypatch):
    monkeypatch.setattr(S, "LOCATE_MAX", 2)
    wrong_traces(site, some[:5])
    x = same_failure(session(site, build, *HOST), 5)
    assert ["located at" in m["text"] for m in x["mismatches"]] == [True, True, False, False, False]
    assert "the limit of 2 fragments was reached" in x["mismatches"][4]["text"] and "of 5 fragments" in x["failures"]["call"]
    assert x["located"]["looked_at"] == 2


def test_the_time_limit(site, build, some, monkeypatch):
    monkeypatch.setattr(S, "LOCATE_S", 0.0)
    monkeypatch.setattr(C, "locate", lambda *a: pytest.fail("no time left"))
    wrong_traces(site, some[:2])
    x = same_failure(session(site, build, *HOST), 2)
    assert "not located (the limit of 0 s was reached)" in x["failures"]["call"]


def test_a_stop_signal_while_the_reads_are_read(site, build, some, monkeypatch):
    """A fragment far into the file: the reader stops at the next step, not at the fragment."""
    real, read = C.reads.read_fragments, []

    def slow(*a, **kw):
        for f in real(*a, **kw):
            read.append(1)
            if len(read) == 25:
                os.kill(os.getpid(), signal.SIGTERM)
            yield f
    monkeypatch.setattr(S, "LOCATE_STEP", 10)
    assert some[-1] > 60
    wrong_traces(site, some[-1:], lambda s: monkeypatch.setattr(C.reads, "read_fragments", slow))
    x = same_failure(session(site, build, *HOST), 1)
    assert "stop signal" in x["mismatches"][0]["text"] and 25 <= len(read) <= 35


def test_locating_never_touches_the_card(site, build, some, monkeypatch):
    real, seen = S.Session.locate, []

    def locate(self, *a):
        def refused(*_a, **_kw):
            raise K.CardError("the card was touched")
        with monkeypatch.context() as m:
            for k in ("rd", "wr", "_dma_r", "_dma_w", "run_batch"):
                m.setattr(self.card, k, refused)
            seen.append(self.card.monotonic_ns())
            real(self, *a)
            seen.append(self.card.monotonic_ns())
    monkeypatch.setattr(S.Session, "locate", locate)
    wrong_traces(site, some[:3])
    x = same_failure(session(site, build, *HOST), 3)
    assert len(seen) == 2 and seen[0] == seen[1] and re.search("3 located, ", x["failures"]["call"])
