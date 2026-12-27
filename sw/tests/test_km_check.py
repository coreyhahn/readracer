# SPDX-License-Identifier: Apache-2.0
"""sw/km_check.py: the card's records and counters against the expected values."""
import copy
import json
import random
from pathlib import Path
from types import SimpleNamespace

import pytest

import km_card as K
import km_check as C
import km_load
from km_fake_card import KmFakeCard
from kmer import layout, vecfmt
from kmer.classify import AMBIG, MATE, Params, classify_fragment

VECTORS = Path(__file__).resolve().parents[2] / "tb" / "vectors"


@pytest.fixture(scope="module")
def synth(vector_cases):
    cases = vector_cases("synth", "db")[:60]
    return cases, C.expected_of_cases(cases)


def run(cases, trace, card=None):
    if card is None:
        card = KmFakeCard()
        km_load.load_sparse(card, VECTORS / "synth" / "db")
    rec, info = card.run_batch(b"".join(bytes.fromhex(c["fragment_hex"]) for c in cases), len(cases), trace)
    return C.split_stream(rec, trace), info


@pytest.mark.parametrize("key", [("synth", "db"), ("edge", "db_tiny"), ("edge", "db_capped"), ("layout", "db"),
                                 ("paired", "db"), ("real", "db")], ids="/".join)
@pytest.mark.parametrize("trace", [False, True])
def test_clean_batch_passes_every_check(vector_cases, key, trace):
    cases = vector_cases(*key)
    card = KmFakeCard()
    km_load.load_sparse(card, VECTORS / key[0] / key[1])
    (calls, tr), info = run(cases, trace, card)
    exp = C.expected_of_cases(cases)
    assert C.check_calls(calls, exp) == [] and C.check_counts(info["counters"], exp) == []
    assert (tr is None) == (not trace) and (not trace or C.check_trace(tr, exp) == [])
    assert C.check_framing(calls, tr, info["counters"], exp.n) == []
    assert C.check_status(info["status"], info["buf"]) == [] and not C.check_flags(calls, info["counters"])


def flip(b, at, bit=0):
    b = bytearray(b)
    b[at] ^= 1 << bit
    return bytes(b)


def test_every_call_bit_is_compared(synth):
    cases, exp = synth
    for bit in range(128):
        m = C.check_calls(flip(exp.calls, 16 * 7 + bit // 8, bit % 8), exp)
        assert [(x.frag, x.want) for x in m] == [(7, exp.call(7))] and m[0].got != m[0].want


def test_mismatch_attribution(synth):
    """Every channel the fragment's lookups read is listed; 1 or 2 among them is named as a history, not as a finding."""
    cases, exp = synth
    # masks set by hand: 0 and 3 alone, everything, 2 alone, none
    e = copy.copy(exp)
    e.chan_mask = exp.chan_mask.copy()
    e.chan_mask[[3, 4, 5, 6]] = [0b1001, 0b1111, 0b0100, 0]
    got = exp.calls
    for f in (3, 4, 5, 6):
        got = flip(got, 16 * f + 4)
    m = C.check_calls(got, e)
    assert [(x.frag, x.channels) for x in m] == [(3, [0, 3]), (4, [0, 1, 2, 3]), (5, [2]), (6, [])]
    assert [x.suspects for x in m] == [[], [1, 2], [2], []]
    text = [C.describe(x) for x in m]
    assert all("not located (no TRACE or no reference data given)" in t for t in text[:3]) and not any("suspect" in t for t in text)
    assert "channels 0, 3;" in text[0] and "CARD0" not in text[0]
    history = "known history of read errors, not a finding"
    assert f"channels 0, 1, 2, 3 ({history}: channels 1 and 2 of the PCIe card, CARD0)" in text[1]
    assert f"channels 2 ({history}: channel 2 of" in text[2] and "no channel" in text[3] and "RTL or host bug" in text[3]
    # the committed cases: the channels are those of the case's own lookups
    for i, c in enumerate(cases):
        assert exp.channels_of(i) == sorted({x[0] for x in c["expected"]["lookups"]})


def test_missing_and_surplus_records_are_framing(synth):
    cases, exp = synth
    cnt = {"FRAGS_IN": exp.n, "CALLS_OUT": exp.n}
    cut = exp.calls[:16 * 9] + exp.calls[16 * 11:]             # two records lost: the others are still the model's
    assert C.check_calls(cut, exp) == [] and "58 CALL records" in C.check_framing(cut, None, cnt, exp.n)[0]
    assert C.check_framing(exp.calls + exp.calls[:16], None, cnt, exp.n)
    assert C.check_framing(exp.calls[:-3], None, cnt, exp.n)
    swapped = exp.calls[16:32] + exp.calls[:16] + exp.calls[32:]
    assert "read_index 1 at record 0" in C.check_framing(swapped, None, cnt, exp.n)[0]
    assert C.check_framing(exp.calls, None, {**cnt, "FRAGS_IN": 59}, exp.n) == ["FRAGS_IN is 59, not 60"]
    assert C.check_framing(exp.calls, None, {**cnt, "CALLS_OUT": 61}, exp.n) == ["CALLS_OUT is 61, not 60"]


def test_trace(synth):
    cases, exp = synth
    whole = exp.trace_bin.tobytes()
    assert C.check_trace(whole, exp) == [] and C.check_framing(exp.calls, whole, None, exp.n) == []
    at = int(exp.trace_off[8]) * 8
    m = C.check_trace(flip(whole, at), exp)
    assert [(x.frag, x.want, x.channels) for x in m] == [(8, exp.trace(8), exp.channels_of(8))]
    lost = whole[:at] + whole[at + 8:]                          # one TRACE record of fragment 8 lost
    assert [x.frag for x in C.check_trace(lost, exp)] == [8]
    assert "END of fragment 8" in C.check_framing(exp.calls, lost, None, exp.n)[0]
    end = int(exp.trace_off[9]) * 8                             # fragment 8's END lost: 8 and 9 run together
    noend = whole[:end - 8] + whole[end:]
    assert C.check_framing(exp.calls, noend, None, exp.n)
    assert C.check_framing(exp.calls, whole[:-8], None, exp.n) and C.check_framing(exp.calls, whole[:-4], None, exp.n)
    assert C.check_framing(exp.calls, whole + bytes(7) + b"\x09", None, exp.n)


def test_split_stream(synth):
    cases, exp = synth
    (calls, tr), _info = run(cases, True)
    assert calls == exp.calls and tr == exp.trace_bin.tobytes()
    assert C.split_stream(b"", True) == (b"", b"") and C.split_stream(exp.calls, False) == (exp.calls, None)
    # a stream that ends inside a fragment: nothing is lost, the rest shows up as a framing error
    rec = tr[:int(exp.trace_off[1]) * 8] + calls[:16] + tr[int(exp.trace_off[1]) * 8:][:8]
    c, t = C.split_stream(rec, True)
    assert c == calls[:16] and C.check_framing(c, t, None, 1)


def test_counts(synth):
    cases, exp = synth
    _s, info = run(cases, False)
    good = info["counters"]
    assert C.check_counts(good, exp) == []
    assert C.check_counts({**good, "BASES": good["BASES"] - 1}, exp) == [
        f"BASES is {good['BASES'] - 1}, not {good['BASES']}"]
    for name in ("LOOKUPS", "LINES"):
        for c in range(4):
            v = list(good[name])
            v[c] += 1
            assert C.check_counts({**good, name: v}, exp) == [f"{name}[{c}] is {v[c]}, not {v[c] - 1}"]


def test_status_bits():
    clean = {n: 0 for n in (*K.STATUS_BITS, *K.KBUF_STATUS_BITS)}
    assert C.check_status(clean, clean) == [] and C.check_status(0x403, 0xF) == []    # BUSY DONE ABORT_TAIL; not errors
    for n in K.STATUS_ERRORS:
        assert C.check_status({**clean, n: 1}, clean) == [f"STATUS.{n}"] == C.check_status(1 << K.STATUS_BITS[n], 0)
    for n in K.KBUF_STICKY:
        assert C.check_status(clean, {**clean, n: 1}) == [f"KB_STATUS.{n}"] == C.check_status(0, 1 << K.KBUF_STATUS_BITS[n])


def test_flags(synth):
    _cases, exp = synth
    cnt = {"OVERRUN": 0, "MALFORMED": 0, "OVERSIZE": 0, "PROBE_OVR": [0] * 4}
    assert C.check_flags(exp.calls, cnt) == {}
    for name, bit in (("overrun", 2), ("malformed", 4), ("oversize", 5)):
        assert list(C.check_flags(exp.calls, {**cnt, name.upper(): 1})) == [name]
        assert list(C.check_flags(flip(exp.calls, 16 * 3 + 14, bit), cnt)) == [name]
    for c in range(4):                                          # a probe that overran while its flag was lost
        bad = C.check_flags(exp.calls, {**cnt, "PROBE_OVR": [3 * (i == c) for i in range(4)]})
        assert list(bad) == ["overrun"] and f"PROBE_OVR[{c}] is 3" in bad["overrun"]


def test_ring_check():
    """The end of a batch: every beat the host handed over has been written (km_buf review)."""
    assert C.check_ring({"IN_WR": 7, "IN_HEAD": 7}) == []
    assert C.check_ring({"IN_WR": 6, "IN_HEAD": 7}) == ["KB_IN_WR is 6 and KB_IN_HEAD 7 at the end of the batch"]


def test_aggregate():
    """Σ over the batches, PROBE_HWM the maximum (MEASUREMENT "Batches"); km_host's flat names become lists."""
    chan = (*K.CHAN_COUNTERS64, *K.CHAN_COUNTERS32)
    flat = [{**dict.fromkeys((*K.COUNTERS64, *K.COUNTERS32), 0), "ENG_CYC": 5, "FRAGS_IN": 2,
             **{f"{n}{c}": 10 * i + c for n in chan for c in range(4)}} for i in (1, 2)]
    a = C.aggregate([C.host_counters(b) for b in flat])
    assert a["ENG_CYC"] == 10 and a["FRAGS_IN"] == 4
    assert a["LINES"] == [30, 32, 34, 36] and a["PROBE_HWM"] == [20, 21, 22, 23]
    for k in flat[0]:                       # a counter that is not there is an error, not a counter less to check
        with pytest.raises(KeyError, match=k):
            C.host_counters({n: v for n, v in flat[0].items() if n != k})


def test_record_sums(synth):
    cases, exp = synth
    s = C.record_sums(exp.calls)
    assert s["kmers"] == sum(c["expected"]["kmer_count"] for c in cases) == exp.counts["kmers"]
    assert s["hit_groups"] == sum(c["expected"]["hit_groups"] for c in cases)
    assert s["classified"] == sum(c["expected"]["classified"] for c in cases)
    assert s["escalated"] == sum(c["expected"]["escalate"] for c in cases)


def chunks(gaps_ns, batch=0, size=512 << 10, t=0):
    out = [SimpleNamespace(batch=batch, bytes=size, t_ns=t)]
    for g in gaps_ns:
        t += g
        out.append(SimpleNamespace(batch=batch, bytes=size, t_ns=t))
    return [vars(x) for x in out]


def test_stamp_rule_512KiB():
    """Largest gap <= 4 x median + 10 ms, over consecutive completions of full 524,288 B transfers inside one batch."""
    us = 1000
    ok = chunks([91 * us] * 50)
    r = C.stamp_rule(ok)
    assert r.ok and r.max_gap_s == r.median_gap_s == pytest.approx(91e-6) and r.gaps == 50
    limit = 4 * 91 * us + 10_000 * us
    assert C.stamp_rule(chunks([91 * us] * 50 + [limit])).ok
    assert not C.stamp_rule(chunks([91 * us] * 50 + [limit + 1000])).ok
    # a gap across a batch boundary does not count
    two = chunks([91 * us] * 9) + chunks([91 * us] * 9, batch=1, t=900_000 * us)
    assert C.stamp_rule(two).ok and C.stamp_rule(two).gaps == 18
    # nor one next to a short transfer; 65,536 fragments' worth of bytes is not a full transfer
    short = chunks([91 * us] * 9)
    short += [{"batch": 0, "bytes": 4096, "t_ns": short[-1]["t_ns"] + 500_000 * us}]
    assert C.stamp_rule(short).ok and C.stamp_rule(short).gaps == 9
    assert C.stamp_rule(chunks([91 * us] * 9, size=7_340_032)).gaps == 0
    none = C.stamp_rule([])
    assert none.ok and none.max_gap_s is None and none.gaps == 0


def test_stamp_rule_of_a_long_pass():
    """10 ms or 1 % of the pass, whichever is more: a pass up to 1 s is judged as before."""
    us, med = 1000, 4 * 91 * 1000
    at = lambda gap, pass_s: C.stamp_rule(chunks([91 * us] * 50 + [gap]), pass_ns=int(pass_s * 1e9)).ok
    for pass_s, limit in ((0.3, 10_000), (1.0, 10_000), (5.0, 50_000), (7.5, 75_000)):
        assert at(med + limit * us, pass_s) and not at(med + (limit + 1) * us, pass_s)


@pytest.mark.parametrize("run, before, now", [("2026-12-26/measure/rows/{}_p1", False, False), ("2026-12-26b/measure/rows/{}_p1", True, True),
                                              ("2026-12-26b/measure/rows/{}_p2", False, True)])
def test_stamp_rule_on_the_two_stopped_sessions(run, before, now):
    s = json.loads((Path(__file__).resolve().parents[2] / "evidence/gate3/sample" / (run.format("cotija_full_main_paired") + ".stamps.json")).read_text())
    assert C.stamp_rule(s["transfers"], s["chunk"]).ok == before
    assert C.stamp_rule(s["transfers"], s["chunk"], s["t1_ns"] - s["t0_ns"]).ok == now


def test_stamp_rule_follows_the_configured_chunk():
    """Sessions after 2026-12-24: U is the session's --chunk. Transfers of any other size are not full ones."""
    us, mib = 1000, 1 << 20
    gaps = [182 * us] * 20 + [4 * 182 * us + 10_000 * us]
    r = C.stamp_rule(chunks(gaps, size=mib), mib)
    assert r.ok and r.gaps == 21 and r.median_gap_s == pytest.approx(182e-6)
    gaps[-1] += 1000
    assert not C.stamp_rule(chunks(gaps, size=mib), mib).ok
    assert C.stamp_rule(chunks(gaps, size=mib)).gaps == 0 and C.stamp_rule(chunks(gaps), mib).gaps == 0


@pytest.mark.parametrize("u", [512 << 10, 1 << 20])
def test_stamp_rule_with_transfers_cut_at_the_rings_end(u):
    """--ring-cut on: one short transfer in mid-batch. The gaps before and after it are not judged; a stall elsewhere still is."""
    us = 1000
    t = chunks([150 * us] * 6, size=u)
    t[3]["bytes"], t[3]["t_ns"] = 4096, t[3]["t_ns"] + 90_000 * us
    for x in t[4:]:
        x["t_ns"] += 180_000 * us
    r = C.stamp_rule(t, u)
    assert r.ok and r.gaps == 4 and r.max_gap_s == pytest.approx(150e-6)
    t[-1]["t_ns"] += 20_000 * us
    assert not C.stamp_rule(t, u).ok


def test_expected_of_cases_equals_the_vectors(vector_cases):
    for key in (("real", "db"), ("paired", "db")):
        cases = vector_cases(*key)
        exp = C.expected_of_cases(cases)
        assert exp.n == len(cases) and exp.counts["bases"] == sum(sum(c["seq_lens"]) for c in cases)
        for i, c in enumerate(cases):
            assert exp.call(i) == i.to_bytes(4, "little") + bytes.fromhex(c["expected"]["call_hex"])[4:]
            assert exp.trace(i).hex() == "".join(c["expected"]["trace_hex"])
    assert vecfmt.T_MAX == 8


# ------------------------------------------------------------------------------------------------ the place of a wrong TRACE

SETS = [("synth", "db"), ("edge", "db_tiny"), ("edge", "db_capped"), ("layout", "db"), ("paired", "db"), ("real", "db")]


def reference(key, cases):
    return C.Reference.of_cases(VECTORS / key[0] / key[1], cases)


@pytest.mark.parametrize("key", SETS, ids="/".join)
def test_walk_is_the_models(vector_cases, key):
    """lookup_of_kmer against classify_fragment: the same lookups in the same order, the same taxon for every k-mer."""
    cases = vector_cases(*key)
    sdb = vecfmt.SparseDb(VECTORS / key[0] / key[1])
    for c in cases:
        seqs = vecfmt.parse_fragment(c["fragment_hex"])
        with vecfmt.patched_lookup():
            res = classify_fragment(sdb, seqs, Params())
        owner, looks = C.lookup_of_kmer(sdb, seqs)
        assert [x[:2] for x in looks] == res.lines_touched
        assert len(owner) == len(res.taxa)
        for j, t in zip(owner, res.taxa):
            assert t in (0, AMBIG, MATE) if j is None else looks[j][2] == t


@pytest.mark.parametrize("key", SETS, ids="/".join)
def test_locate_every_lookup(vector_cases, key):
    """A wrong answer to any one lookup is traced back to that lookup, its channel and its lines."""
    cases = vector_cases(*key)
    ref, exp, seen = reference(key, cases), C.expected_of_cases(cases), 0
    for f, c in enumerate(cases):
        want, e = exp.trace(f), c["expected"]
        owner, _ = C.lookup_of_kmer(ref.db, ref.seqs_of(f))
        if len(owner) > 2000:
            continue                                            # the long reads add time, not cases
        flat = C.per_kmer(want, len(owner))
        for j, ((ch, line, n), home) in enumerate(zip(e["lookups"], e["lookup_home"])):
            got = b"".join(vecfmt.trace_record(k, t ^ 1 << 20 if o == j else t, 1) for (k, t), o in zip(flat, owner))
            got += vecfmt.trace_record(vecfmt.KIND_END, 0, len(flat))
            p = C.locate(ref, f, got, want)
            last = line + (home % layout.CELLS_PER_LINE + n - 1) // layout.CELLS_PER_LINE
            assert (p.lookup, p.channel, p.first_line, p.last_line) == (j, ch, line, last)
            seen += 1
        assert C.locate(ref, f, want, want).why == "no k-mer of its TRACE is wrong"
    assert seen


def wrong_taxon(exp, f):
    """Fragment f's TRACE part with one bit of its first nonzero taxon wrong."""
    b = bytearray(exp.trace(f))
    at = next(i for i in range(0, len(b) - 8, 8) if b[i + 7] == vecfmt.KIND_TAXON and any(b[i:i + 4]))
    b[at + 2] ^= 1
    return bytes(b)


@pytest.fixture(scope="module")
def paired(vector_cases):
    cases = vector_cases("paired", "db")
    exp = C.expected_of_cases(cases)
    f = next(i for i in range(exp.n) if exp.channels_of(i) == [0, 1, 2, 3]
             and C.locate(reference(("paired", "db"), cases), i, wrong_taxon(exp, i), exp.trace(i)).channel in (0, 3))
    return cases, exp, f


def test_message_names_the_place(paired):
    cases, exp, f = paired
    ref, off = reference(("paired", "db"), cases), 8 * int(exp.trace_off[f])
    whole = exp.trace_bin.tobytes()
    tr = C.check_trace(whole[:off] + wrong_taxon(exp, f) + whole[off + len(exp.trace(f)):], exp)
    call = C.check_calls(flip(flip(exp.calls, 16 * f + 4), 16 * (f + 1) + 4), exp)
    where = C.Locator(ref, tr)
    p = where.of(f)
    for m in (tr[0], call[0]):                                  # the CALL record is located through its fragment's TRACE
        text = C.describe(m, where)
        assert text.startswith(f"fragment {f}: located at channel {p.channel} line {p.first_line}") and "not located" not in text
        assert "channels 0, 1, 2, 3" in text and "CARD0" not in text and "suspect" not in text and "history" not in text
    # the reasons for having no place
    for m, w, why in ((call[1], where, "its TRACE is right"), (call[0], C.Locator(ref, None), "no TRACE to locate it with"),
                      (call[0], C.Locator(None, tr), "no reference data"), (call[0], None, "no TRACE or no reference data given")):
        text = C.describe(m, w)
        assert f"not located ({why})" in text and f"channels {', '.join(map(str, m.channels))}" in text and "suspect" not in text


def test_locating_never_raises(paired, tmp_path):
    cases, exp, f = paired
    ref, want, bad = reference(("paired", "db"), cases), exp.trace(f), wrong_taxon(exp, f)

    def boom(*_a):
        raise RuntimeError("gone")
    other = next(i for i in range(exp.n) if exp.trace(i) != want)
    refs = (C.Reference.of_cases(tmp_path / "absent", cases), C.Reference(boom, boom), C.Reference(lambda: ref.db, boom), None,
            C.Reference(lambda: ref.db, lambda _f: ref.seqs_of(other)), C.Reference.of_cases(VECTORS / "edge" / "db_tiny", cases),
            C.Reference.of_cases(VECTORS / "paired" / "db", []), C.Reference.of_reads(tmp_path / "absent", [tmp_path / "absent.fastq"]),
            C.Reference(lambda: ref.db, lambda _f: None))
    m = C.Mismatch(f, bad, want, exp.channels_of(f))
    for r in refs:
        text = C.describe(m, C.Locator(r, [m]))
        assert "not located (" in text and "channels 0, 1, 2, 3" in text and bad[:64].hex() in text
        assert C.locate(r, f, bad, want).channel is None
    # the damaged TRACE: cut anywhere, a run length of 2^24 - 1, unknown kinds, noise
    huge = vecfmt.trace_record(0, 1, (1 << 24) - 1) * 500
    damaged = [bad[:n] for n in range(len(bad))] + [bad[8:], bad + bad, bad + b"\0", huge + vecfmt.trace_record(3, 0, 500), want + b"\xff" * 8]
    for got in damaged:
        assert C.locate(ref, f, got, want).channel is None, got.hex()
        assert "not located (" in C.describe(C.Mismatch(f, got, want, [0, 1]), C.Locator(ref, [C.Mismatch(f, got, want, [0, 1])]))
    rng = random.Random(11)
    for _ in range(3000):
        b = bytearray(bad)
        for _ in range(rng.randint(1, 4)):
            b[rng.randrange(len(b))] = rng.randrange(256)
        p = C.locate(ref, f, bytes(b), want)
        assert p.channel in (0, 1, 2, 3) or p.why


def test_reference_of_reads(vector_cases, tmp_path, monkeypatch):
    """The files of a cut and the index directory give the places that the cases give."""
    cases = vector_cases("paired", "db")
    exp, ref = C.expected_of_cases(cases), reference(("paired", "db"), cases)
    mates = [vecfmt.parse_fragment(c["fragment_hex"]) for c in cases]
    for m in (0, 1):
        (tmp_path / f"{m}.fa").write_bytes(b"".join(vecfmt.fasta_record(f"r{i}", s[m]) for i, s in enumerate(mates)))
    monkeypatch.setattr(C, "K2Db", vecfmt.SparseDb)             # the sparse image stands for the full index
    files = C.Reference.of_reads(VECTORS / "paired" / "db", [tmp_path / "0.fa", tmp_path / "1.fa"], limit=20)
    some = [i for i in range(20) if exp.counts["n"] > i and any(t for _k, t in C.per_kmer(exp.trace(i), len(C.lookup_of_kmer(ref.db, mates[i])[0])))]
    assert some
    for i in reversed(some):
        p = C.locate(files, i, wrong_taxon(exp, i), exp.trace(i))
        assert p.channel is not None and p == C.locate(ref, i, wrong_taxon(exp, i), exp.trace(i))
    assert "only the first 20 fragments" in C.locate(files, 20, b"", b"").why
