# SPDX-License-Identifier: Apache-2.0
"""What a session makes of km_host's exit codes (Task 9 fix round 3): 4 (complete, the card reported an error) and 5 (the card's
records are wrong, and are kept) name the check that failed; any other code is `host`. The interface is km_host's own USAGE.

RealHost runs the real binary, built from the committed sources, with the command the session made; only --backend is replaced,
by the tool's memory-backed stub card with a fault. The fake card runs the same batches, for its registers and counters."""
import errno
import hashlib
import json
import shutil
import subprocess
from pathlib import Path

import pytest

import expect_cut
import km_session as S
from kmer import vecfmt

from .test_km_session import (CORE, FakeSite, build, changed, counter, edit, memoised, on_pass, passed_vectors,  # noqa: F401
                              session, site, small_cut)
from .test_km_session_ends import details

BIN = CORE / "sw" / "host" / "build" / "km_host"


@pytest.fixture(scope="module")
def km_host():
    subprocess.run(["make", "-C", str(CORE / "sw" / "host")], check=True, capture_output=True)
    return BIN


def flag(cmd, k):
    return cmd[cmd.index(f"--{k}") + 1]


class RealHost:
    """Pass k of the session with the real km_host on `backend`; the others with the fake one."""

    def __init__(self, site, k, backend, tmp):
        self.site, self.k, self.backend, self.tmp, self.n = site, k, backend, tmp, 0
        self.raw = self.counters = self.log = None
        site.run_host = self

    def __call__(self, cmd, card, log, stop=None):
        self.n += 1
        if self.n != self.k:
            return self.site.host(cmd, card, log, stop)
        mine = list(cmd)
        for f in ("out", "calls", "stamps", "counters"):
            if flag(cmd, f) != "/dev/null":
                mine[mine.index(f"--{f}") + 1] = str(self.tmp / f"fake.{f}")
        assert self.site.host(mine, card, log, stop) == 0
        real = [str(BIN), *cmd[1:], "--host-ring", str(64 << 20)]
        real[real.index("--backend") + 1] = self.backend
        with open(log, "ab") as lf:
            rc = subprocess.run(real, stdout=lf, stderr=subprocess.STDOUT, timeout=60).returncode
        self.log = log.read_text()
        raw = Path(flag(cmd, "calls") + ".raw")
        self.counters = json.loads(Path(flag(cmd, "counters")).read_text())
        if raw.exists():
            self.raw = raw.read_bytes()
        if rc in (0, 4):                                                # what the stub has no engine for
            fake = json.loads((self.tmp / "fake.counters").read_text())["batches"]
            edit(Path(flag(cmd, "counters")), lambda d: [
                b.update({n: v for n, v in x.items() if n not in ("status", "kb_status")})
                for b, x in zip(d["batches"], fake, strict=True)])
            shutil.copy(self.tmp / "fake.stamps", flag(cmd, "stamps"))
        return rc


def kept(r, name="pairs_p2"):
    """The record in session.json, checked against the files beside the pass's row."""
    (k,) = r.rec["kept_records"]
    if k["file"]:
        b = (r.evd / k["file"]).read_bytes()
        assert k["file"] == f"rows/{name}.calls.raw" and (len(b), hashlib.sha256(b).hexdigest()) == (k["bytes"], k["sha256"])
    assert not [p for p in r.evd.rglob("*") if ".tmp" in p.name]
    return k


WRONG = {   # what the card sends -> (the pass, the check, what km_host says)
    "bad_index": (2, "framing", "framing: batch 1 fragment 0: the CALL record has read_index 1"),
    "short_records": (2, "framing", "framing: batch 0"),
    "bad_index_trace": (4, "framing", "framing: batch 1 fragment 0: the CALL record has read_index 1"),
    "taxon": (2, "call", "call: batch 0 fragment 9: the CALL record names taxon"),
}


@pytest.mark.parametrize("fault", WRONG)
def test_wrong_records_name_their_check_and_are_kept(site, build, km_host, tmp_path, fault):
    k, check, why = WRONG[fault]
    e = site.configs["pairs"].expected
    if fault == "taxon":
        x = bytearray((e / "calls.bin").read_bytes())
        x[16 * 9 + 6], x[16 * 9 + 14] = 0xFF, x[16 * 9 + 14] | vecfmt.FLAG_CLASSIFIED
        (tmp_path / "wrong.bin").write_bytes(x)
        backend = f"stub:calls={tmp_path}/wrong.bin"
    else:
        backend = f"stub:calls={e}/calls.bin" + f",trace={e}/trace.bin" * (k == 4) + f",fault={fault.removesuffix('_trace')}"
    host = RealHost(site, k, backend, tmp_path)
    r = session(site, build, "measure", "--config", "pairs")
    assert host.raw and f"km_host: records: {check}: " in host.log
    assert r.rc == 1 and r.rec["failed_checks"] == [check] and why in details(r), details(r)
    assert [x["failed_checks"] for x in r.rows] == [""] * (k - 1) + [check]
    name = "pairs_p2" if k == 2 else "pairs_poutput"
    x = kept(r, name)
    assert (r.evd / x["file"]).read_bytes() == host.raw and x["cut"] is False and x["error"] is None
    assert (x["source_bytes"], x["source_sha256"], x["first_byte"]) == (len(host.raw), hashlib.sha256(host.raw).hexdigest(), 0)
    assert json.loads((r.evd / "rows" / f"{name}.counters.json").read_text()) == host.counters and why in host.counters["failed"]
    names = ("batch", "out_bytes", "out_bytes_exact")
    assert x["batches"] == [{n: b[n] for n in names} for b in host.counters["batches"]]
    assert all(isinstance(b["out_bytes_exact"], bool) for b in x["batches"])
    assert r.rec["accepted_gos"] == 2 * k and not list(site.shm.iterdir())


@pytest.mark.parametrize("fault, checks", [
    ("errors_hang", ["status", "buffer", "host"]), ("errors_bad_index", ["status", "buffer", "framing"]), ("hang", ["host"])])
def test_error_bits_that_the_real_km_host_tells(site, build, km_host, fault, checks):
    """READ_ERR in batches 1 and 2, TAXON_ERR and WR_LAG in batch 2, and batch 3 ends the run: only km_host's text has them."""
    real, n = site.run_host, []

    def run_host(cmd, card, log, stop=None):
        n.append(1)
        if len(n) != 2:
            return real(cmd, card, log, stop)
        mine = [str(BIN), *cmd[1:], "--host-ring", str(64 << 20), "--timeout-s", "1"]
        mine[mine.index("--backend") + 1] = f"stub:calls={site.configs['pairs'].expected}/calls.bin,fault={fault}"
        mine[mine.index("--batch-frags") + 1] = "25"
        with open(log, "wb") as f:
            return subprocess.run(mine, stdout=f, stderr=subprocess.STDOUT, timeout=60).returncode
    site.run_host = run_host
    r = session(site, build, "measure", "--config", "pairs")
    got = {f["check"]: f["detail"] for f in r.rec["failures"]}
    assert r.rc == 1 and list(got) == checks, details(r)
    if fault != "hang":
        assert "STATUS.TAXON_ERR first in batch 2, STATUS.READ_ERR first in batch 1" in got["status"]
        assert "KB_STATUS.WR_LAG first in batch 2" in got["buffer"] and "prove nothing" in got["buffer"]


def test_kept_records_over_the_limit(site, build, km_host, tmp_path, monkeypatch):
    """Cut to the limit, from the batch that km_host names on, and said so."""
    monkeypatch.setattr(S, "RAW_LIMIT", 160)
    host = RealHost(site, 2, f"stub:calls={site.configs['pairs'].expected}/calls.bin,fault=bad_index", tmp_path)
    r = session(site, build, "measure", "--config", "pairs")
    x, at = kept(r), host.counters["batches"][0]["out_bytes"]
    assert r.rec["failed_checks"] == ["framing"] and at == 1600 and len(host.raw) > at
    at = min(at, len(host.raw) - 160)
    assert x["cut"] is True and x["first_byte"] == at and (r.evd / x["file"]).read_bytes() == host.raw[at:at + 160]
    assert (x["source_bytes"], x["source_sha256"]) == (len(host.raw), hashlib.sha256(host.raw).hexdigest())
    assert f"160 of {len(host.raw)} bytes" in details(r)


def test_kept_records_that_cannot_be_copied(site, build, km_host, tmp_path, monkeypatch):
    def full(*_a):
        raise OSError(errno.ENOSPC, "No space left on device")
    monkeypatch.setattr(S, "copy_part", full)
    RealHost(site, 2, f"stub:calls={site.configs['pairs'].expected}/calls.bin,fault=bad_index", tmp_path)
    r = session(site, build, "measure", "--config", "pairs")
    assert r.rc == 1 and r.rec["failed_checks"] == ["framing"] and len(r.rec["failures"]) == 1
    assert "read_index 1" in details(r) and "could not be kept" in details(r) and "No space" in details(r)
    x = kept(r)
    assert x["file"] is None and "No space" in x["error"]


@pytest.mark.parametrize("damage", ["gone", "counters"])
def test_kept_records_with_a_part_missing(site, build, km_host, tmp_path, damage):
    """km_host's two files are not trusted to be there or whole; the check that failed stays the one it named."""
    host = RealHost(site, 2, f"stub:calls={site.configs['pairs'].expected}/calls.bin,fault=bad_index", tmp_path)

    def run_host(cmd, card, log, stop=None):
        rc = host(cmd, card, log, stop)
        if rc == 5:
            if damage == "gone":
                Path(flag(cmd, "calls") + ".raw").unlink()
            else:
                Path(flag(cmd, "counters")).write_text("{")
        return rc
    site.run_host = run_host
    r = session(site, build, "measure", "--config", "pairs")
    x = kept(r)
    assert r.rec["failed_checks"] == ["framing"] and "read_index 1" in details(r)
    assert ("could not be kept" in details(r) and x["file"] is None) if damage == "gone" else \
        (r.evd / x["file"]).read_bytes() == host.raw


def test_part_of_a_failed_copy_is_removed(tmp_path):
    (tmp_path / "a").write_bytes(bytes(100))
    with pytest.raises(OSError):
        S.copy_part(tmp_path / "a", tmp_path / "none" / "b", 0, 10)
    assert S.copy_part(tmp_path / "a", tmp_path / "b", 20, 10) == (hashlib.sha256(bytes(100)).hexdigest(),
                                                                hashlib.sha256(bytes(10)).hexdigest(), 10)
    assert sorted(p.name for p in tmp_path.iterdir()) == ["a", "b"]


# ------------------------------------------------------------------------------------------------ exit 4

def rc4(s, c, f):
    s.host.rc = 4


@pytest.mark.parametrize("name, key", [("oversize", "OVERSIZE"), ("overrun", "OVERRUN"), ("overrun", "PROBE_OVR1"),
                                       ("malformed", "MALFORMED")])
def test_exit_4_names_only_the_right_check(site, build, name, key):
    counter(key)(site)
    inner = site.host.after
    site.host.after = lambda k, card, files: (inner(k, card, files), k == 2 and rc4(site, card, files))
    r = session(site, build, "measure", "--config", "pairs")
    assert r.rc == 1 and r.rec["failed_checks"] == [name], details(r)


def test_exit_4_of_the_real_tool_for_a_long_read(site, build, km_host, tmp_path, synth_dbs):
    """A read over FRAG_MAX_SYM in the cut: records as the model's, exit 4, and `oversize` alone."""
    c = site.configs["singles"]
    fq = tmp_path / "long.fastq"
    fq.write_bytes(c.fq[0].read_bytes() + b"@long\n%s\n+\n%s\n" % (b"ACGT" * 5000, b"I" * 20000))
    n = expect_cut.run(synth_dbs["small"], (fq,), tmp_path / "long", jobs=1, trace=True)
    (tmp_path / "long.sha256").write_text(f"{n['oracle_lines_sha256']}  oracle_t1.txt\n")
    site.configs["long"] = c._replace(name="long", fq=(fq,), expected=tmp_path / "long", proof=tmp_path / "long.sha256")
    host = RealHost(site, 1, f"stub:calls={tmp_path}/long/calls.bin", tmp_path)
    r = session(site, build, "measure", "--config", "long")
    assert "1 OVERSIZE" in host.log
    assert r.rc == 1 and r.rec["failed_checks"] == ["oversize"], details(r)
    assert "exit" in r.rows[0]["failed_checks"] or json.loads((r.evd / "rows" / "long_p1.json").read_text())["exit"] == 4


def test_exit_4_of_the_real_tool_for_wr_lag(site, build, km_host, tmp_path):
    RealHost(site, 2, f"stub:calls={site.configs['pairs'].expected}/calls.bin,fault=wr_lag", tmp_path)
    r = session(site, build, "measure", "--config", "pairs")
    assert r.rc == 1 and r.rec["failed_checks"] == ["buffer"], details(r)


def test_exit_4_without_a_reason_is_host(site, build):
    on_pass(2, rc4)(site)
    r = session(site, build, "measure", "--config", "pairs")
    assert r.rc == 1 and r.rec["failed_checks"] == ["host"] and "none is in its counters" in details(r)


# ------------------------------------------------------------------------------------------------ everything else

@pytest.mark.parametrize("rc, text", [
    (7, "km_host: something new"), (7, "km_host: records: framing: batch 0 fragment 7: x"), (5, "km_host: out of order"),
    (5, "km_host: records: status: a check this session does not know"), (1, "km_host: framing: batch 0: not its exit code"),
    (2, "km_host: usage"), (-11, "")])
def test_other_exits_are_host(site, build, rc, text):
    def go(s, c, f):
        s.host.rc = rc
    on_pass(2, go, "before")(site)
    real = site.run_host

    def run_host(cmd, card, log, stop=None):
        x = real(cmd, card, log, stop)
        if x == rc:
            log.write_text(text + "\n")
        return x
    site.run_host = run_host
    r = session(site, build, "measure", "--config", "pairs")
    assert r.rc == 1 and r.rec["failed_checks"] == ["host"] and f"exit {rc}" in details(r) and text in details(r)
    assert len(r.rows) == 2


@pytest.mark.parametrize("rc, text, check", [
    (5, "km_host: records: framing: batch 0 fragment 7: the CALL record has read_index 9", "framing"),
    (4, "km_host: the card reported errors", "oversize"), (4, "km_host: the card reported errors", "status"),
    (4, "km_host: the card reported errors", "buffer"), (3, "km_host: what", "host")])
def test_exits_of_the_host_that_was_to_be_killed(site, build, rc, text, check):
    changed(site, memoised)
    real = site.run_host

    def run_host(cmd, card, log, stop=None):
        real(cmd, card, log, stop)
        log.write_text(text + "\n")
        zero = {"probe_overrun": 0, "oversize": int(check == "oversize"), "malformed": 0,
                "error_bits": {"status": 1 << S.K.ST_READ_ERR, "buffer": 1 << 11 + 16}.get(check, 0), "batches": []}
        Path(flag(cmd, "counters")).write_text(json.dumps(zero))
        if rc == 5:
            Path(flag(cmd, "calls") + ".raw").write_bytes(b"r" * 48)
        return rc
    site.run_host = run_host
    r = session(site, build, "abort")
    assert r.rc == 1 and r.rec["failed_checks"] == [check] and f"ended with {rc}" in details(r), details(r)
    assert (rc != 5 or (r.evd / r.rec["kept_records"][0]["file"]).read_bytes() == b"r" * 48)
