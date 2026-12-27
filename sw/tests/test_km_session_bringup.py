# SPDX-License-Identifier: Apache-2.0
"""`bringup` from small to large (Task 11b review, "For the first card session"): a fault shows in the smallest step that has it,
and nothing larger runs after it. The fake card only."""
import json
import shutil

import pytest

import km_card as K
import km_session as S

from .test_km_session import build, changed, edit, on_pass, passed_vectors, session, site, small_cut, wrong_call  # noqa: F401
from .test_km_session_ends import details

FIRST = 20
SMALL = f"pairs_first{FIRST}"
BATCH, HOST = f"{SMALL} pass batch trace 1", f"{SMALL} pass host trace 0"
STEPS = ["access", "loopback", "loopback both ways", "load", "readback 1", "readback 2", "readback 3", BATCH, HOST]


def done(r):
    """steps_done, without the path of the index."""
    return ["load" if s.startswith("load ") else s for s in r.rec["steps_done"]]


def test_the_order(site, build):
    r = session(site, build, "bringup")
    assert r.rc == 0 and r.rec["valid"] == 1, details(r)
    assert r.rec["steps_done"] == r.rec["steps_planned"] and done(r) == STEPS + [
        S.pass_name(n, p, p == "output") for n in ("pairs", "singles") for p in (*range(1, 11), "output")]
    s = r.rec["steps"]
    a = s["access"]
    assert a["register_read"]["n"] >= 100 and set(a["short_pread"]) == {"64", "4096"}
    for x in (a["register_read"], *a["short_pread"].values()):
        assert 0 <= x["median_us"] <= x["max_us"] and x["median_cycles"] >= 0
    both = s["loopback_both_ways"]
    assert both["equal"] and both["write_lag"] == 0 and both["sticky"] == both["ring"] == [] and both["bytes"] == site.link_bytes
    assert not [k for k in both if "gb_s" in k or "us" in k.split("_") or k == "overlap"], "no rate, no time"
    b, h = r.rows[:2]
    assert (b["trace"], b["batches"], b["fragments"], b["cut"]) == ("1", "1", str(FIRST), f"first_{FIRST}")
    assert (h["trace"], h["batches"], h["fragments"], h["cut"]) == ("0", "1", str(FIRST), f"first_{FIRST}")
    for x in (b, h):
        assert x["readback_ok"] == x["valid"] == "1" and x["label"] == "fake, bring-up" and x["reads_sha256"] == h["reads_sha256"]
        assert x["e2e_seq_per_s"] == x["e2e_bases_per_s"] == "" and int(x["call_mismatches"]) == 0
    side = json.loads((r.evd / "rows" / f"{SMALL}_phost.json").read_text())
    assert side["engine_on_stream"]["seq_per_s"] is None and "no rate" in side["no_rate"]


def test_the_small_steps_are_counted(site, build):
    """A session whose small steps judged less than all is not complete."""
    r = session(site, build, "bringup")
    plan = S.planned("bringup", list(site.configs.values()), FIRST)
    want = S.expected_checks("bringup", plan)
    assert all(r.rec["checks_run"][c] >= n for c, n in want.items())
    assert want["call"] == 24 and want["oracle"] == 23 and want["readback"] == 4 + 24 and want["host"] == 1 + 2 + 24


@pytest.mark.parametrize("command", ["measure", "rates"])
def test_the_other_commands_have_no_small_step(site, build, command):
    r = session(site, build, command, "--config", "pairs")
    assert r.rc == 0 and not any("first" in s or s in ("access", "loopback") for s in r.rec["steps_planned"])


def stops(r, step, n, check):
    assert r.rc == 1 and r.rec["valid"] == 0 and r.rec["failed_checks"] == [check], details(r)
    assert r.rec["failures"][0]["run"] == step and done(r) == STEPS[:n], (details(r), done(r))


def test_a_short_pread_that_fails_stops_at_access(site, build):
    def arm(card):
        real = card._dma_r

        def dma_r(g, n):
            if n == 4096 and not card.loopback:
                raise OSError(5, "Input/output error")
            return real(g, n)
        card._dma_r = dma_r
    changed(site, arm)
    r = session(site, build, "bringup")
    stops(r, "access", 0, "host")
    assert "loopback" not in r.rec["steps"] and site.host.calls == 0


@pytest.mark.parametrize("fault", ["byte", "sticky", "late"])
def test_a_fault_of_both_ways_only(site, build, fault):
    both = []
    real_reader = site.reader_of
    site.reader_of = lambda card: (both.append(1), real_reader(card))[1]

    def arm(card):
        dma_r, kb_rd = card._dma_r, card.kb_rd

        def bad(g, n):
            b = dma_r(g, n)
            if both and card.loopback and fault == "byte" and len(both) == 1:
                both.append(1)
                return b[:9] + bytes([b[9] ^ 4]) + b[10:]
            if both and fault == "sticky":
                card.sticky.add("WR_LAG")
            return b
        card._dma_r = bad

        def late(off):
            v = kb_rd(off)
            if off == K.KB_IN_WR and both and fault == "late" and len(both) == 1:
                both.append(1)
                return v - 1
            return v
        card.kb_rd = late
    changed(site, arm)
    r = session(site, build, "bringup")
    stops(r, "loopback both ways", 2, "host")
    assert "both ways" in details(r) and site.host.calls == 0 and not r.rows


@pytest.mark.parametrize("fault, check", [("record", "call"), ("status", "status"), ("line", "readback"), ("calib", "calib")])
def test_a_fault_in_the_small_batch(site, build, fault, check):
    def arm(card):
        real = card.run_batch

        def run_batch(*a, **kw):
            rec, info = real(*a, **kw)
            if fault == "record":                       # the CALL of the first fragment follows its TRACE
                at = next(i for i in range(0, len(rec), 8) if rec[i + 7] == 3) + 8
                rec = rec[:at + 4] + bytes([rec[at + 4] ^ 1]) + rec[at + 5:]
            elif fault == "status":
                card.err.add("READ_ERR")
                info["status"] = card.status()
            elif fault == "line":
                card.flip_line(3, 5)
            else:
                card.calib(0x7)
            return rec, info
        card.run_batch = run_batch
    changed(site, arm)
    r = session(site, build, "bringup")
    stops(r, BATCH, 7, check)
    assert site.host.calls == 0 and len(r.rows) == 1 and r.rows[0]["failed_checks"] == check


@pytest.mark.parametrize("fault, check", [("record", "call"), ("exit", "host"), ("counts", "counts")])
def test_a_fault_in_the_small_host_run(site, build, fault, check):
    {"record": on_pass(1, wrong_call), "exit": on_pass(1, lambda s, c, f: setattr(s.host, "rc", 1), "before"),
     "counts": on_pass(1, lambda s, c, f: edit(f["counters"], lambda d: d["batches"][0].update(LINES2=10**6)))}[fault](site)
    r = session(site, build, "bringup")
    stops(r, HOST, 8, check)
    assert site.host.calls == 1 and len(r.rows) == 2


def partial_only(s, c, f):
    edit(f["stamps"], lambda d: d.update(transfers=[x for x in d["transfers"] if not x["full"]]))


def test_a_small_run_has_no_full_transfer(site, build):
    """28 KB is less than one 512 KiB transfer: the stamp rule has nothing to judge there. In a full pass that is a failure."""
    on_pass(1, partial_only)(site)
    r = session(site, build, "bringup")
    assert r.rc == 0, details(r)
    assert "not judged" in json.loads((r.evd / "rows" / f"{SMALL}_phost.json").read_text())["stamp_rule"]
    on_pass(2 + site.host.calls, partial_only)(site)
    r = session(site, build, "bringup", name="again")
    assert r.rc == 1 and r.rec["failed_checks"] == ["freeze"] and r.rec["failures"][0]["run"] == S.pass_name("pairs", 1, 0)


def test_the_small_run_is_one_batch_whatever_the_ramp(site, build):
    r = session(site, build, "bringup", "--config", "pairs", "--batch-ramp", "7,30")
    assert r.rc == 0, details(r)
    assert "--batch-ramp" not in site.host.cmds[0] and all("--batch-ramp" in c for c in site.host.cmds[1:])
    assert [x["batches"] for x in r.rows[:3]] == ["1", "1", "3"]


def test_what_the_session_records_of_a_host_pass(site, build):
    r = session(site, build, "bringup", "--config", "pairs")
    assert len(r.rec["host_tool"]) == 12
    for t, row in zip(r.rec["host_tool"], r.rows[1:]):
        assert (str(t["in_starve"]), str(t["out_stall"])) == (row["in_starve"], row["out_stall"])
        assert t["largest_c2h_read"] == 4096


def small_dir(site, tmp):
    """The pairs' configuration with its own copy of the expected values, of the small cut too."""
    c = site.configs["pairs"]
    d = tmp / "own" / c.expected.name
    for x in (c.expected, c.expected.with_name(f"{c.expected.name}_first{FIRST}")):
        shutil.copytree(x, d.parent / x.name)
    site.configs["pairs"] = c._replace(expected=d)
    return d.with_name(f"{d.name}_first{FIRST}")


def test_without_the_small_expected_values(site, build, tmp_path, capsys):
    shutil.rmtree(small_dir(site, tmp_path))
    r = session(site, build, "bringup")
    err = capsys.readouterr().err
    assert r.rc == 2 and site.card is None and "expect_cut.py" in err and f"head -n {4 * FIRST}" in err
    assert session(site, build, "measure", name="m").rc == 0        # only bringup asks for them


def test_small_expected_values_that_are_not_the_cuts(site, build, tmp_path, capsys):
    """They must be a prefix of the cut's stored values, record for record."""
    d = small_dir(site, tmp_path)
    b = bytearray((d / "calls.bin").read_bytes())
    b[16 * 3 + 4] ^= 1
    (d / "calls.bin").write_bytes(b)
    edit(d / "counts.json", lambda x: x.update(calls_sha256=S.hashlib.sha256(b).hexdigest()))
    r = session(site, build, "bringup")
    assert r.rc == 2 and site.card is None and "first" in capsys.readouterr().err


def test_small_expected_values_of_other_reads(site, build, tmp_path, capsys):
    d = small_dir(site, tmp_path)
    edit(d / "counts.json", lambda x: x["reads_sha256"].update({"c_1.fastq": "0" * 64}))
    r = session(site, build, "bringup")
    assert r.rc == 2 and site.card is None and "reads" in capsys.readouterr().err


def test_the_real_site_has_its_small_cut():
    assert S.Site.first_pairs == 256
