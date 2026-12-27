# SPDX-License-Identifier: Apache-2.0
"""What a session records of how km_host ran (Task 9 fix round 4): its transfer threads, the batch ramp, its FASTQ reader. A ramp
is one choice for all passes; a pass read by the slow, exact reader is checked like any other and gives no rate."""
import json

import pytest

import km_session as S

from .test_km_session import FakeSite, build, edit, on_pass, passed_vectors, session, site, small_cut  # noqa: F401
from .test_km_session_ends import details
from .test_km_session_exits import km_host  # noqa: F401

RATES = ("e2e_seq_per_s", "e2e_bases_per_s")


def side(r, name):
    return json.loads((r.evd / "rows" / f"{name}.json").read_text())


def test_without_a_ramp(site, build):
    r = session(site, build, "measure", "--config", "pairs")
    assert r.rc == 0 and not any("--batch-ramp" in c for c in site.host.cmds), details(r)
    assert [(x["io_threads"], x["batch_ramp"], x["reader"], x["batches"]) for x in r.rows] == [("2", "", "fast", "2")] * 4
    assert r.rec["batch_ramp"] == [] and r.rec["no_rate"] == []
    tool = [{k: x[k] for k in ("run", "io_threads", "batch_ramp", "reader")} for x in r.rec["host_tool"]]
    assert tool == [{"run": S.pass_name("pairs", p, p == "output"), "io_threads": 2, "batch_ramp": [],
                                   "reader": "fast"} for p in (1, 2, 3, "output")]


@pytest.mark.parametrize("command", ["measure", "bringup", "rates"])
def test_one_ramp_for_every_pass(site, build, command):
    r = session(site, build, command, "--batch-ramp", "10,30")
    small = command == "bringup"            # its one small km_host run is one batch
    assert r.rc == 0 and len(site.host.cmds) == len(r.rows) - small >= 6, details(r)
    assert all(c[c.index("--batch-ramp") + 1] == "10,30" for c in site.host.cmds[small:])
    assert all((x["batch_ramp"], x["batches"]) == ("10 30", "3") for x in r.rows[2 * small:])
    assert r.rec["batch_ramp"] == [10, 30] and all(x["batch_ramp"] == [10, 30] for x in r.rec["host_tool"][small:])


@pytest.mark.parametrize("ramp", ["0", "10,", ",10", "10,,20", "x", "-1", "10 20", "1234567890"])
def test_a_ramp_that_km_host_would_refuse(site, build, ramp):
    with pytest.raises(SystemExit) as e:
        session(site, build, "measure", f"--batch-ramp={ramp}")
    assert e.value.code == 2 and site.card is None


@pytest.mark.parametrize("command", ["vectors", "abort"])
def test_a_ramp_where_none_is_used(site, build, command, capsys):
    r = session(site, build, command, "--batch-ramp", "10")
    assert r.rc == 2 and site.card is None and "--batch-ramp" in capsys.readouterr().err


@pytest.mark.parametrize("key, v", [("batch_ramp", [10]), ("threads", 5), ("batch_frags", 99), ("reader", "other"),
                                    ("chunk", 1 << 20), ("ring_cut", 0)])
def test_km_host_ran_otherwise_than_asked(site, build, key, v):
    on_pass(2, lambda s, c, f: edit(f["stamps"], lambda d: d.update({key: v})))(site)
    r = session(site, build, "measure", "--config", "pairs")
    assert r.rc == 1 and r.rec["failed_checks"] == ["host"] and key in details(r) and len(r.rows) == 2


@pytest.mark.parametrize("key", ["io_threads", "batch_ramp", "reader", "chunk", "ring_cut"])
def test_a_value_that_km_host_does_not_give(site, build, key):
    on_pass(2, lambda s, c, f: edit(f["stamps"], lambda d: d.pop(key)))(site)
    r = session(site, build, "measure", "--config", "pairs")
    assert r.rc == 1 and r.rec["failed_checks"] == ["host"] and key in details(r) and len(r.rows) == 2


@pytest.mark.parametrize("command", ["measure", "bringup", "rates"])
@pytest.mark.parametrize("chunk", [None, 524_288, 1 << 20])
def test_one_chunk_for_every_pass(site, build, command, chunk):
    """--chunk goes to every km_host run, into every row and into session.json, and the stamp rule judges transfers of that size."""
    r = session(site, build, command, *(("--chunk", str(chunk)) if chunk else ()))
    chunk = chunk or 524_288
    assert r.rc == 0 and r.rec["chunk"] == chunk, details(r)
    assert site.host.cmds and all(c[c.index("--chunk") + 1] == str(chunk) for c in site.host.cmds)
    rows = [x for x in r.rows if x["pass"] != "batch"]          # run_batch's transfers are not km_host's
    assert len(rows) == len(site.host.cmds) and all(x["chunk"] == str(chunk) and float(x["median_stamp_gap_s"]) > 0 for x in rows)
    assert all(x["chunk"] == "" for x in r.rows if x["pass"] == "batch")
    if command == "bringup":
        assert r.rec["steps"]["loopback"]["chunk"] == r.rec["steps"]["loopback_both_ways"]["chunk"] == chunk


@pytest.mark.parametrize("command", ["measure", "bringup", "rates"])
@pytest.mark.parametrize("how, value", [(None, "1"), ("on", "1"), ("off", "0")])
def test_one_ring_cut_for_every_pass(site, build, command, how, value):
    r = session(site, build, command, "--config", "pairs", *(("--ring-cut", how) if how else ()))
    assert r.rc == 0 and r.rec["ring_cut"] == int(value), details(r)
    assert site.host.cmds and all(c[c.index("--ring-cut") + 1] == value for c in site.host.cmds)
    assert all(x["ring_cut"] == ("" if x["pass"] == "batch" else value) for x in r.rows)


def test_a_transfer_that_took_two_writes_with_the_cut(site, build):
    """--ring-cut on means one write a transfer: km_host's own count says whether it was so."""
    on_pass(2, lambda s, c, f: edit(f["counters"], lambda d: d["writer"].update(pwrites=d["writer"]["pwrites"] + 1)))(site)
    r = session(site, build, "measure", "--config", "pairs")
    assert r.rc == 1 and r.rec["failed_checks"] == ["host"] and "writes for" in details(r)


def test_the_stamp_rule_with_a_cut_transfer(site, build):
    """The transfer that ends at the ring's end is a short one: no gap at either side of it is judged, the others are."""
    def cut(s, c, f):
        def go(d):
            t = d["transfers"]
            t.insert(2, {**t[1], "bytes": 4096, "full": False, "t_ns": t[1]["t_ns"] + 30_000_000})
            for x in t[3:]:
                x["t_ns"] += 60_000_000
            d["t1_ns"] = max(d["t1_ns"], t[-1]["t_ns"] + 1)
        edit(f["stamps"], go)
    on_pass(1, cut)(site)
    r = session(site, build, "measure", "--config", "pairs")
    assert float(r.rows[0]["max_stamp_gap_s"]) == pytest.approx(91e-6) and "transfer gap" not in details(r)


@pytest.mark.parametrize("command", ["vectors", "abort"])
def test_a_ring_cut_where_none_is_used(site, build, command, capsys):
    r = session(site, build, command, "--ring-cut", "off")
    assert r.rc == 2 and site.card is None and "--ring-cut" in capsys.readouterr().err


@pytest.mark.parametrize("size", [512 << 10, 1 << 20])
def test_the_stamp_rule_follows_the_chunk(site, build, size):
    """A stall between two full transfers fails the pass at either size, and transfers of the other size are not judged at all."""
    def stall(s, c, f):
        edit(f["stamps"], lambda d: d["transfers"][2].update(t_ns=d["transfers"][1]["t_ns"] + 20_000_000))
    on_pass(1, stall)(site)
    r = session(site, build, "measure", "--config", "pairs", "--chunk", str(size))
    assert r.rc == 1 and r.rec["failed_checks"] == ["freeze"] and "transfer gap 0.02" in details(r)
    other = (3 << 19) - size
    on_pass(1 + site.host.calls, lambda s, c, f: edit(f["stamps"], lambda d: [t.update(bytes=other) for t in d["transfers"]]))(site)
    r = session(site, build, "measure", "--config", "pairs", "--chunk", str(size), name="other")
    assert r.rc == 1 and r.rec["failed_checks"] == ["freeze"] and "could not be judged" in details(r)


@pytest.mark.parametrize("chunk", ["0", "1000000", "32768", "2097152", "1M", "-524288"])
def test_a_chunk_the_session_does_not_take(site, build, chunk):
    with pytest.raises(SystemExit) as e:
        session(site, build, "measure", f"--chunk={chunk}")
    assert e.value.code == 2 and site.card is None


@pytest.mark.parametrize("command", ["vectors", "abort"])
def test_a_chunk_where_none_is_used(site, build, command, capsys):
    r = session(site, build, command, "--chunk", "1048576")
    assert r.rc == 2 and site.card is None and "--chunk" in capsys.readouterr().err


def exact(s, _c, f):
    edit(f["stamps"], lambda d: d.update(reader="exact"))


def test_no_rate_from_the_exact_reader(site, build):
    on_pass(2, exact)(site)
    r = session(site, build, "measure", "--config", "pairs")
    assert r.rc == 0 and r.rec["valid"] == 1, details(r)
    assert [x["reader"] for x in r.rows] == ["fast", "exact", "fast", "fast"]
    assert all(r.rows[0][k] for k in RATES) and not any(r.rows[1][k] for k in RATES) and float(r.rows[1]["e2e_s"]) > 0
    assert r.rows[1]["call_mismatches"] == "0" and side(r, "pairs_p2")["checks"]["call"] == "ok"
    assert side(r, "pairs_p1")["engine_on_stream"]["seq_per_s"] and "no_rate" not in side(r, "pairs_p1")
    s = side(r, "pairs_p2")
    assert s["engine_on_stream"]["seq_per_s"] is None and s["engine_on_stream"]["bases_per_s"] is None and "exact" in s["no_rate"]
    assert r.rec["no_rate"] == [S.pass_name("pairs", 2, 0)] and "no rate" in (r.evd / "session.log").read_text()


def test_the_exact_reader_does_not_excuse_a_wrong_record(site, build):
    def wrong(s, c, f):
        exact(s, c, f)
        b = bytearray(f["calls"].read_bytes())
        b[16 * 7 + 4] ^= 1
        f["calls"].write_bytes(b)
    on_pass(2, wrong)(site)
    r = session(site, build, "measure", "--config", "pairs")
    assert r.rc == 1 and r.rec["failed_checks"] == ["call"] and r.rows[1]["reader"] == "exact"


@pytest.mark.parametrize("crlf", [False, True])
def test_the_real_tool_says_how_it_ran(site, km_host, tmp_path, crlf):  # noqa: F811
    """The real km_host on its stub back end takes the ramp, and reads a file with CRLF by the exact reader."""
    import subprocess

    import km_load
    from kmer.k2db import K2Db
    c = site.configs["singles"]
    fq = tmp_path / "r.fastq"
    fq.write_bytes(c.fq[0].read_bytes().replace(b"\n", b"\r\n") if crlf else c.fq[0].read_bytes())
    km_load.write_extid(K2Db(str(c.db)), tmp_path / "extid.bin")
    site.km_host, site.backend = km_host, f"stub:calls={c.expected}/calls.bin"
    files = S.host_files(tmp_path, "x", False)
    cmd = S.host_command(site, [fq], c.db, tmp_path / "extid.bin", files, threads=2, batch_frags=50, trace=False, ramp=(10, 30))
    p = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
    assert p.returncode == 0, p.stderr
    h = S.read_host(files, False)
    assert (h.batch_ramp, h.reader, h.threads, h.batch_frags) == ([10, 30], "exact" if crlf else "fast", 2, 50)
    assert h.io_threads >= 1 and [b["n_frags"] for b in h.batches] == [10, 30, 50, 30]


# ------------------------------------------------------------------------------------------------ the preparation's cache

def loads(r):
    return [x["load"] for x in r.rec["steps"]["load_readbacks"]]


def test_the_preparation_is_kept(site, build):
    """The first session prepares the table and keeps the result, the next one uses it. Both say so, and both read the table back
    whole after the load and after every pass."""
    a = session(site, build, "measure", "--config", "pairs")
    assert a.rc == 0 and a.rec["prep_cache"] == "use" and [x["prepared"] for x in loads(a)] == ["full"], details(a)
    entry, = site.prep_cache.iterdir()
    b = session(site, build, "measure", "--config", "pairs", name="b")
    x, = loads(b)
    assert b.rc == 0 and x["prepared"] == "cached" and x["cache_entry"] == str(entry), details(b)
    assert x["image_sha256"] == loads(a)[0]["image_sha256"] and b.rec["checks_run"]["readback"] == a.rec["checks_run"]["readback"]
    assert "preparation cached" in (b.evd / "session.log").read_text()


@pytest.mark.parametrize("mode, second", [("off", "full"), ("verify", "verified")])
def test_other_modes(site, build, mode, second):
    session(site, build, "measure", "--config", "pairs")
    b = session(site, build, "measure", "--config", "pairs", "--prep-cache", mode, name="b")
    assert b.rc == 0 and b.rec["prep_cache"] == mode and [x["prepared"] for x in loads(b)] == [second], details(b)


def spoil(site, fn):
    import km_load
    p, = site.prep_cache.iterdir()
    e = json.loads(p.read_text())
    fn(e)
    e["seal"] = km_load.PrepCache.seal(e)
    p.write_text(json.dumps(e))


def test_a_wrong_entry_voids_the_session(site, build):
    """Sealed, plausible and wrong. The readback after the load finds it before the first GO; --prep-cache verify before the first DMA."""
    session(site, build, "measure", "--config", "pairs")
    spoil(site, lambda e: e["image_sha256"].__setitem__(1, "1" * 64))
    b = session(site, build, "measure", "--config", "pairs", name="b")
    assert b.rc == 1 and b.rec["failed_checks"] == ["readback"] and not b.rows, details(b)
    b = session(site, build, "measure", "--config", "pairs", "--prep-cache", "verify", name="c")
    assert b.rc == 1 and b.rec["failed_checks"] == ["layout"] and not b.rows and "image_sha256" in details(b)


def test_a_rejected_entry_is_said(site, build):
    session(site, build, "measure", "--config", "pairs")
    spoil(site, lambda e: e.update(max_run=e["max_run"] + 1))
    b = session(site, build, "measure", "--config", "pairs", name="b")
    assert b.rc == 0 and loads(b)[0]["prepared"] == "full" and "longest run" in loads(b)[0]["prepare_note"], details(b)
    assert "longest run" in (b.evd / "session.log").read_text()
