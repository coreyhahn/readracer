# SPDX-License-Identifier: Apache-2.0
"""ref/dump_stages.py: the per-stage vectors of the five committed sets (kmer Gate 1 Task 2, docs/rtl.md §9.1).

The stage files are read back here as a testbench would read them, and rebuilt into the records the vectors hold:
the replay rule (docs/rtl.md §6.3, arch.md §10.3) is written out again below, independently of the dumper."""
import json
from collections import Counter
from pathlib import Path

import pytest

import dump_stages
import tbprep
from kmer import scanner, vecfmt
from kmer.cht import murmur_hash3

CORE = Path(__file__).resolve().parents[2]
VEC = CORE / "tb" / "vectors"
SETS = ("synth", "edge", "layout", "paired", "real")
FILES = ("scan", "events", "hash", "home", "probe", "tokens", "tally", "vote")
EV_GROUP, EV_REP, EV_AMBIG, EV_MATE, EV_FEND = range(5)
TK_LOOKUP, TK_ZERO, TK_REP, TK_AMBIG, TK_MATE, TK_FEND = range(6)
RK_TAXON, RK_AMBIG, RK_MATE, RK_END = range(4)


@pytest.fixture(scope="module")
def dumped(tmp_path_factory):
    out = tmp_path_factory.mktemp("gen")
    for s in SETS:
        dump_stages.dump_set(VEC / s, out / s)
    return out


def _cases(s):
    return json.loads((VEC / s / "cases.json").read_text())["cases"]


def _read(dumped, s, name):
    """{case id: [row fields as ints]} in file order, and the header's column names."""
    lines = (dumped / s / "stages" / f"{name}.txt").read_text().split("\n")
    assert lines[-1] == "", f"{name}.txt does not end in a newline"
    head, body = lines[0], lines[1:-1]
    assert head.startswith("# "), head
    cols = head[2:].split()
    rows: dict[str, list[list[int]]] = {}
    for ln in body:
        f = ln.split(" ")
        assert len(f) == len(cols) or name == "tally", (name, ln)
        for x in f[1:]:
            assert x == x.lower() and not x.startswith("0x"), (name, ln)
        rows.setdefault(f[0], []).append([int(x, 16) for x in f[1:]])
    return cols, rows


def _all(dumped, s):
    return {n: _read(dumped, s, n)[1] for n in FILES}


def _rec(kind, taxon, run):
    return (taxon | run << 32 | kind << 56).to_bytes(8, "little").hex()


def _replay_trace(tokens):
    """docs/rtl.md §6.3: per-token TRACE elements, merged into runs (MATE never merges), then END."""
    runs = []  # [code, len]; code = (kind, taxon)
    for kind, n, taxon in tokens:
        if kind in (TK_ZERO, TK_LOOKUP, TK_REP):
            code = (RK_TAXON, taxon)
        elif kind == TK_AMBIG:
            code = (RK_AMBIG, 0)
        elif kind == TK_MATE:
            runs.append([(RK_MATE, 0), 1])
            continue
        else:
            assert kind == TK_FEND and n == 0
            break
        if n == 0:
            continue
        if runs and runs[-1][0] == code and code[0] != RK_MATE:
            runs[-1][1] += n
        else:
            runs.append([code, n])
    return [_rec(k, t, n) for (k, t), n in runs] + [_rec(RK_END, 0, len(runs))]


@pytest.mark.parametrize("s", SETS)
def test_stages_replay_reproduces_records(dumped, s):
    st = _all(dumped, s)
    for case in _cases(s):
        cid, e = case["id"], case["expected"]
        toks = st["tokens"][cid]
        assert toks[-1][0] == TK_FEND and sum(1 for t in toks if t[0] == TK_FEND) == 1
        assert _replay_trace(toks) == e["trace_hex"], cid
        (d, overflow, kmer_count, hit_groups, *tal), = st["tally"][cid]
        assert len(tal) == 2 * d and d <= 8
        assert kmer_count == sum(t[1] for t in toks)
        assert hit_groups == sum(1 for t in toks if t[0] == TK_LOOKUP and t[2])
        # the tally rebuilt from the tokens: first-seen order, at most 8 keys, overflow on a ninth
        keys, cnt, ovf = [], {}, 0
        for kind, n, taxon in toks:
            if kind in (TK_LOOKUP, TK_REP, TK_ZERO) and taxon and n:
                if taxon in cnt:
                    cnt[taxon] += n
                elif len(keys) < 8:
                    keys.append(taxon)
                    cnt[taxon] = n
                else:
                    ovf = 1
        assert (d, overflow) == (len(keys), ovf), cid
        assert tal == [x for k in keys for x in (k, cnt[k])], cid
        (call, flags), = st["vote"][cid]
        assert vecfmt.call_record(0, call, kmer_count, hit_groups, flags).hex() == e["call_hex"], cid


@pytest.mark.parametrize("s", SETS)
def test_events_cover_items(dumped, s):
    st = _all(dumped, s)
    for case in _cases(s):
        cid, e = case["id"], case["expected"]
        ev = st["events"][cid]
        assert ev[-1][0] == EV_FEND and sum(1 for x in ev if x[0] == EV_FEND) == 1
        assert ev[-1][1] == e["kmer_count"], cid
        pos = [x[1] for x in ev]
        assert pos[0] == 0, cid
        assert all(b >= a for a, b in zip(pos, pos[1:])), cid
        assert pos[0] + sum(b - a for a, b in zip(pos, pos[1:])) == e["kmer_count"], cid
        # a segment event covers at least one item; MATE only between the mates of a pair
        for x, nxt in zip(ev, ev[1:]):
            if x[0] in (EV_GROUP, EV_REP, EV_AMBIG):
                assert nxt[1] > x[1], (cid, x)
        assert sum(1 for x in ev if x[0] == EV_MATE) == int(case["paired"]), cid
        # FEND flags: {malformed, oversize, paired} = bits 2, 1, 0
        assert ev[-1][3] == int(case["paired"]), cid
        # the scan items agree with the events: AMBIG starts where an ambiguous item follows a clean one
        items = st["scan"][cid] if e["kmer_count"] else []
        assert len(items) == e["kmer_count"], cid
        assert [it[1] for it in items] == list(range(len(items))), cid


@pytest.mark.parametrize("s", SETS)
def test_scan_matches_scanner(dumped, s):
    st = _all(dumped, s)
    dbs = {}
    for case in _cases(s):
        cid = case["id"]
        sdb = dbs.get(case["db"]) or dbs.setdefault(case["db"], vecfmt.SparseDb(VEC / s / case["db"]))
        want = []
        for m, seq in enumerate(vecfmt.parse_fragment(case["fragment_hex"])):
            for mm, _p in scanner.minimizers(seq, sdb.opts):
                want.append([m, len(want), int(mm is None), mm or 0])
        assert st["scan"].get(cid, []) == want, cid


@pytest.mark.parametrize("s", SETS)
def test_home_matches_lookups(dumped, s):
    st = _all(dumped, s)
    for case in _cases(s):
        cid, e = case["id"], case["expected"]
        home, probe = st["home"].get(cid, []), st["probe"].get(cid, [])
        assert len(home) == len(probe) == sum(1 for t in st["tokens"][cid] if t[0] == TK_LOOKUP), cid
        got = Counter((h[3], h[1], p[5]) for h, p in zip(home, probe))
        want = Counter((ch, hm, cells) for (ch, _l, cells), hm in zip(e["lookups"], e["lookup_home"]))
        assert got == want, cid
        assert sorted((h[3], h[4], p[5]) for h, p in zip(home, probe)) == sorted(map(tuple, e["lookups"])), cid


@pytest.mark.parametrize("s", SETS)
def test_stage_files_consistent(dumped, s):
    """Each stage's input is the previous stage's output, and its arithmetic is the docs/rtl.md one."""
    st = _all(dumped, s)
    csr = {}
    for case in _cases(s):
        cid = case["id"]
        if case["db"] not in csr:
            d = VEC / s / case["db"]
            csr[case["db"]] = tbprep.csr_values(json.loads((d / "opts.json").read_text()),
                                                json.loads((d / "layout.json").read_text()))
        v = csr[case["db"]]
        groups = [x for x in st["events"][cid] if x[0] == EV_GROUP]
        hashes = st["hash"].get(cid, [])
        assert [h[0] for h in hashes] == [g[2] for g in groups], cid
        for mm, hc, skip in hashes:
            assert hc == murmur_hash3(mm) and skip == int(hc < v["MAH"]), cid
        lookups = [h[1] for h in hashes if not h[2]]
        home, probe = st["home"].get(cid, []), st["probe"].get(cid, [])
        assert [h[0] for h in home] == lookups, cid
        firsts = [v["L1"], v["L2"], v["L3"]]
        for (hc, cell, keyfield, ch, local, off), p in zip(home, probe):
            assert cell == hc % v["C"] and off == cell % 16
            assert keyfield == (hc >> 32) & ~v["VMASK"] & 0xFFFFFFFF
            line = cell // 16
            assert ch == sum(line >= f for f in firsts) and local == line - ([0] + firsts)[ch]
            assert p[:4] == [ch, local, off, keyfield] and p[6] == 0
        tok_lookup = [t[2] for t in st["tokens"][cid] if t[0] == TK_LOOKUP]
        assert tok_lookup == [p[4] for p in probe], cid


@pytest.mark.parametrize("s", SETS)
def test_token_rules(dumped, s):
    """docs/rtl.md §6.1 rules the record replay cannot see: consecutive SKIP groups are ONE TK_ZERO (two unmerged
    ZEROs replay to the same records), MATE / FEND have length 0, every other token covers at least one item."""
    st = _all(dumped, s)
    for case in _cases(s):
        cid = case["id"]
        toks = st["tokens"][cid]
        for a, b in zip(toks, toks[1:]):
            assert not (a[0] == TK_ZERO and b[0] == TK_ZERO), cid
        for kind, n, taxon in toks:
            assert (n == 0) == (kind in (TK_MATE, TK_FEND)), (cid, kind, n)
            if kind in (TK_ZERO, TK_AMBIG, TK_MATE, TK_FEND):
                assert taxon == 0, (cid, kind)
        n_ev = len(st["events"][cid])
        n_grp = sum(1 for x in st["events"][cid] if x[0] == EV_GROUP)
        n_skip = sum(h[2] for h in st["hash"].get(cid, []))
        # one token per event, except SKIP groups, which collapse per run
        assert n_ev - n_grp + (n_grp - n_skip) + sum(1 for t in toks if t[0] == TK_ZERO) == len(toks), cid


def test_stage_coverage(dumped):
    """The stage files exercise what the unit TBs rely on (Tasks 3, 4, 5, 7, 8)."""
    seen = Counter()
    for s in SETS:
        st = _all(dumped, s)
        for cid, toks in st["tokens"].items():
            for kind, n, taxon in toks:
                seen["rep_taxon0" if kind == TK_REP and not taxon else "rep_taxon" if kind == TK_REP else ""] += 1
                seen["zero_merged"] += kind == TK_ZERO and n > 1
                seen["lookup_miss"] += kind == TK_LOOKUP and not taxon
            (d, ovf, *_), = st["tally"][cid]
            seen["overflow"] += ovf
            seen["d_ge_2"] += d >= 2
            (call, _f), = st["vote"][cid]
            seen["lca_call"] += d >= 2 and call not in st["tally"][cid][0][4::2]
        for rows in st["scan"].values():
            seen["ambiguous_item"] += sum(r[2] for r in rows)
        for rows in st["hash"].values():
            seen["skip"] += sum(r[2] for r in rows)
        for rows in st["probe"].values():
            seen["multi_line_probe"] += sum(r[2] + r[5] > 16 for r in rows)
            seen["off_15"] += sum(r[2] == 15 for r in rows)
            seen["channel_%d" % 0] += sum(r[0] == 0 for r in rows)
            seen["channel_3"] += sum(r[0] == 3 for r in rows)
        seen["mate"] += sum(1 for rows in st["events"].values() for x in rows if x[0] == EV_MATE)
    for k in ("rep_taxon0", "rep_taxon", "zero_merged", "lookup_miss", "overflow", "d_ge_2", "lca_call",
              "ambiguous_item", "skip", "multi_line_probe", "off_15", "channel_0", "channel_3", "mate"):
        assert seen[k] > 0, k


def test_cli_and_manifest(tmp_path, capsys):
    assert dump_stages.main([str(VEC / "layout"), str(tmp_path / "a")]) == 0
    assert "layout" in capsys.readouterr().out
    dump_stages.main([str(VEC / "layout"), str(tmp_path / "b")])
    sa, sb = tmp_path / "a" / "stages", tmp_path / "b" / "stages"
    assert sorted(p.name for p in sa.iterdir()) == sorted([f"{n}.txt" for n in FILES] + ["MANIFEST.sha256"])
    for p in sa.iterdir():
        assert p.read_bytes() == (sb / p.name).read_bytes(), p.name
    man = dict(reversed(ln.split("  ")) for ln in (sa / "MANIFEST.sha256").read_text().splitlines())
    assert sorted(man) == sorted(f"{n}.txt" for n in FILES)
    for n, h in man.items():
        assert vecfmt.sha256_file(sa / n) == h
    assert dump_stages.main([]) == 2


def test_model_disagreement_stops(tmp_path, monkeypatch):
    """G1-12: a stage rule that disagrees with classify.classify_fragment is an error, never a silent file."""
    real = vecfmt.sparse_lookup

    def off_by_one(sdb, hc):
        t, h, p = real(sdb, hc)
        return (t + 1 if t else t), h, p

    monkeypatch.setattr(vecfmt, "sparse_lookup", off_by_one)
    with pytest.raises(dump_stages.StageMismatch):
        dump_stages.dump_set(VEC / "layout", tmp_path / "x")
