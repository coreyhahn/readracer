# SPDX-License-Identifier: Apache-2.0
"""sw/cosim.py: the judge of the co-simulation, on record streams made from a committed vector set. What a wrong card, a wrong
testbench report or a lost part would look like must fail; the model's own records must pass."""
import copy
import json
import struct
from pathlib import Path

import pytest

import cosim
import km_card as K
import km_check
from kmer import vecfmt

SET = Path(__file__).resolve().parents[2] / "tb" / "vectors" / "paired"


def stream(cs, trace, records=None):
    out = b""
    for i, c in enumerate(cs):
        e = (records or {}).get(c["id"], c["expected"])
        out += (bytes.fromhex("".join(e["trace_hex"])) if trace else b"") + struct.pack("<I", i) + bytes.fromhex(e["call_hex"])[4:]
    return out


def card(cases, trace, records=None):
    """(batches, out.bin, counters.json) of a card that returns `records`, in two batches."""
    half = len(cases) // 2
    parts, out, js, batches = (cases[:half], cases[half:]), b"", [], []
    for k, cs in enumerate(parts):
        s, x = stream(cs, trace, records), km_check.expected_of_cases(cs).counts
        b = {n: 0 for n in (*K.COUNTERS64, *K.COUNTERS32)}
        b |= {f"{n}{c}": 0 for n in (*K.CHAN_COUNTERS64, *K.CHAN_COUNTERS32) for c in range(4)}
        b |= {"batch": k, "n_frags": len(cs), "trace": int(trace), "out_bytes": len(s), "status": 0, "kb_status": 0,
              "FRAGS_IN": len(cs), "CALLS_OUT": len(cs), "BASES": x["bases"]}
        b |= {f"{n}{c}": x[n.lower()][c] for n in ("LOOKUPS", "LINES") for c in range(4)}
        js.append(b)
        out += s
        batches.append((len(cs), sum(len(c["fragment_hex"]) // 2 for c in cs), int(trace)))
    return batches, out, {"batches": js, "unloaded_reads": [0, 0, 0, 0]}


@pytest.fixture(scope="module")
def cases():
    cs = json.loads((SET / "cases.json").read_text())["cases"]
    return [c for c in cs if not c["expected"]["escalate"]]


@pytest.fixture(scope="module")
def flip(cases):
    sdb = vecfmt.SparseDb(SET / "db")
    before = [dict(i) for i in sdb.images]
    f = cosim.choose_flip(sdb, cases)
    assert sdb.images == before                                 # the image is put back
    return f


def judge(cases, trace, card_out):
    batches, out, js = card_out
    return cosim.judge_records(out, js, batches, cases, km_check.expected_of_cases(cases), trace)


@pytest.mark.parametrize("trace", (False, True))
def test_right_records_pass(cases, trace):
    bad, mis, calls, tr = judge(cases, trace, card(cases, trace))
    whole = km_check.expected_of_cases(cases)
    assert (bad, mis, calls, tr) == ([], [], whole.calls, whole.trace_bin.tobytes() if trace else b"")


@pytest.mark.parametrize("change, says", (
    (lambda o, j: (o, j["unloaded_reads"].__setitem__(2, 1)), "unloaded_reads"),
    (lambda o, j: (o, j.pop("unloaded_reads")), "unloaded_reads is None"),
    (lambda o, j: (o, j["batches"][1].update(status=1 << K.STATUS_BITS[K.STATUS_ERRORS[0]])), "batch 1: STATUS."),
    (lambda o, j: (o, j["batches"][0].update(kb_status=1 << K.KBUF_STATUS_BITS["WR_LAG"])), "batch 0: KB_STATUS.WR_LAG"),
    (lambda o, j: (o, j["batches"][0].update(LINES3=j["batches"][0]["LINES3"] + 1)), "batch 0: LINES[3]"),
    (lambda o, j: (o, j["batches"][1].update(LOOKUPS0=j["batches"][1]["LOOKUPS0"] - 1)), "batch 1: LOOKUPS[0]"),
    (lambda o, j: (o, j["batches"][1].update(BASES=0)), "batch 1: BASES"),
    (lambda o, j: (o, j["batches"][1].update(OVERSIZE=1)), "OVERSIZE"),
    (lambda o, j: (o, j["batches"].pop()), "1 batches"),
    (lambda o, j: (o[:-16], None), "record bytes"),
    (lambda o, j: (o + bytes(16), None), "record bytes"),
), ids=str)
def test_wrong_reports_fail(cases, change, says):
    batches, out, js = card(cases, False)
    js = copy.deepcopy(js)
    out, _ = change(out, js)
    bad = judge(cases, False, (batches, out, js))[0]
    assert any(says in b for b in bad), bad


@pytest.mark.parametrize("trace", (False, True))
def test_wrong_records_are_named(cases, trace):
    """One bit of the last batch's last CALL; with TRACE also one of a TRACE record."""
    batches, out, js = card(cases, trace)
    b = bytearray(out)
    b[-12] ^= 1
    bad, mis, *_ = judge(cases, trace, (batches, bytes(b), js))
    assert not bad and [(k, m.frag) for k, m in mis] == [("CALL", len(cases) - 1)]
    if trace:
        b = bytearray(out)
        b[0] ^= 1
        bad, mis, *_ = judge(cases, trace, (batches, bytes(b), js))
        assert not bad and [(k, m.frag) for k, m in mis] == [("TRACE", 0)]


def jf(cases, flip, mis, batches, trace=True):
    return cosim.judge_flip(flip, mis, batches, trace, km_check.Reference.of_cases(SET / "db", cases))


def flipped_card(cases, flip, trace=True):
    rec = {cases[p["frag"]]["id"]: {"call_hex": p["call_hex"], "trace_hex": [p["trace_hex"]]} for p in flip["fragments"]}
    return card(cases, trace, rec)


@pytest.mark.parametrize("trace", (False, True))
def test_flip_found_and_named(cases, flip, trace):
    c = flipped_card(cases, flip, trace)
    bad, mis, *_ = judge(cases, trace, c)
    assert not bad and mis and jf(cases, flip, mis, c[0], trace) == []


def test_flip_not_seen_or_more_than_the_flip(cases, flip, monkeypatch):
    batches = card(cases, True)[0]
    assert jf(cases, flip, [], batches)                                       # the engine never read the cell
    b, out, js = flipped_card(cases, flip)
    other = next(i for i in range(len(cases)) if i not in flip["readers"])
    more = dict(flip, fragments=[*flip["fragments"], dict(flip["fragments"][0], frag=other)])
    mis = judge(cases, True, flipped_card(cases, more))[1]
    assert any("the checker names" in x for x in jf(cases, flip, mis, b))      # one more fragment is wrong
    wrong = copy.deepcopy(flip)
    v = next(p for p in wrong["fragments"] if p["frag"] == flip["victim"])
    v["call_hex"] = v["call_hex"][:8] + "ff" + v["call_hex"][10:]
    mis = judge(cases, True, flipped_card(cases, wrong))[1]
    assert any("not the one the model makes" in x for x in jf(cases, flip, mis, b))
    mis = judge(cases, True, (b, out, js))[1]
    for ch in {0, 1, 2, 3} - {flip["channel"]}:                  # all read by the fragment: only the TRACE tells them apart
        assert [x for x in jf(cases, dict(flip, channel=ch), mis, b) if "the TRACE locates channel" in x]
    assert any("the TRACE locates" in x for x in jf(cases, dict(flip, line=flip["line"] + 1), mis, b))
    # the control does not read km_check's text
    monkeypatch.setattr(km_check, "describe", lambda *a: "")
    assert jf(cases, flip, mis, b) == [] and jf(cases, dict(flip, channel=3 - flip["channel"]), mis, b)
    silent = [(k, km_check.Mismatch(m.frag, m.got, m.want, m.channels[:-1])) for k, m in mis]
    assert any("the checker lists" in x for x in jf(cases, flip, silent, b))


def test_flip_is_not_given_away(cases, flip):
    e = cases[flip["victim"]]["expected"]
    assert {x[0] for x in e["lookups"]} == {0, 1, 2, 3}
    assert flip["channel"] in (0, 3) and flip["channel"] != e["lookups"][0][0]


def test_input(cases):
    batches, *_ = card(cases, False)
    data = b"".join(bytes.fromhex(c["fragment_hex"]) for c in cases)
    cosim.check_input(cases, data, batches)
    for d in (data[:-1], data + b"\0", bytes([data[0] ^ 1]) + data[1:]):
        with pytest.raises(cosim.Failed):
            cosim.check_input(cases, d, batches)


@pytest.mark.parametrize("trace", (False, True))
def test_text(cases, flip, trace):
    oracle = "".join(c["expected"]["oracle_line"] + "\n" for c in cases).encode("latin-1")
    good = oracle if trace else b"".join(ln.rsplit(b"\t", 1)[0] + b"\n" for ln in oracle.splitlines())
    assert cosim.judge_text(good, oracle, trace, None) == len(cases)
    lines = good.splitlines(keepends=True)
    for g in (b"".join(lines[:-1]), good + lines[0], good.replace(b"C\t", b"U\t", 1), good[:-1]):
        with pytest.raises(cosim.Failed):
            cosim.judge_text(g, oracle, trace, None)
    with pytest.raises(cosim.Failed):
        cosim.judge_text(good, oracle, trace, flip)                 # with the flip the text must change


def test_oracle_head_wants_the_committed_sha(tmp_path):
    (tmp_path / "o.txt").write_bytes(b"a\nb\nc\n")
    (tmp_path / "sha").write_text(vecfmt.sha256_bytes(b"a\nb\nc\n") + "  o.txt\n")
    assert cosim.oracle_head(tmp_path / "o.txt", tmp_path / "sha", 2) == b"a\nb\n"
    with pytest.raises(cosim.Failed):
        cosim.oracle_head(tmp_path / "o.txt", tmp_path / "sha", 4)
    (tmp_path / "o.txt").write_bytes(b"a\nb\nd\n")
    with pytest.raises(cosim.Failed):
        cosim.oracle_head(tmp_path / "o.txt", tmp_path / "sha", 2)
