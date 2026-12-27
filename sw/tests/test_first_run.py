# SPDX-License-Identifier: Apache-2.0
"""sw/big/first_run.py on the fake card."""
import importlib.util
import json
import os
import shutil
import signal

import pytest

import km_card as K
from .test_km_session import BATCH, CORE, FakeSite, KmFakeCard, memoised, small_cut  # noqa: F401

spec = importlib.util.spec_from_file_location("first_run", CORE / "sw" / "big" / "first_run.py")
F = importlib.util.module_from_spec(spec)
spec.loader.exec_module(F)


def go(tmp_path, cut, name, *extra, site=None, before=None, version=0xABCD0123):
    c = cut["pairs"]
    if site is None:
        site = FakeSite(tmp_path, [c])
        site.card = memoised(KmFakeCard(version=0xABCD0123))
    site.programmed.write_text(json.dumps({"sha256": "ab" * 32, "utc": "then", "boot_id": site.card.host_boot_id(), "version": version}))
    if before:
        site.host.before = before
    out = tmp_path / f"{name}.json"
    rc = F.main(["--fq1", str(c.fq[0]), "--fq2", str(c.fq[1]), "--db", str(c.db), "--expect", str(c.expected), "--cache", str(tmp_path / "cache"),
                 "--work", str(tmp_path / f"w_{name}"), "--out", str(out), "--threads", "4", *extra], site)
    return rc, json.loads(out.read_text()), site


def test_first_then_later(tmp_path, small_cut):  # noqa: F811
    rc, a, site = go(tmp_path, small_cut, "a")
    assert rc == 0 and a["valid"] and a["first"] and a["pairs"] == 120 and a["prepared"] == "full" and a["identity"] == "hashed"
    assert 0 < a["e2e_s"] < a["whole_s"] and list(a["at_s"]) == ["python", "open", "loaded", "classified", "closed"]
    rc, b, _ = go(tmp_path, small_cut, "b", "--trace", site=site)
    assert rc == 0 and not b["first"] and b["prepared"] in ("cached", "verified") and b["trace"]
    assert F.main(["--fq1", "x", "--fq2", "x", "--db", "x", "--expect", "x", "--cache", "x", "--work", "x", "--out", str(tmp_path / "a.json")], site) == 2


def test_a_wrong_record_is_not_valid(tmp_path, small_cut):  # noqa: F811
    c = small_cut["pairs"]
    other = tmp_path / "exp"
    shutil.copytree(c.expected, other)
    import expect_cut
    b = bytearray((other / "calls.bin").read_bytes())
    b[16 * 7 + 4] ^= 1
    (other / "calls.bin").write_bytes(b)
    j = json.loads((other / "counts.json").read_text())
    j["calls_sha256"] = expect_cut.sha256_file(other / "calls.bin")
    (other / "counts.json").write_text(json.dumps(j))
    rc, a, _ = go(tmp_path, {"pairs": c._replace(expected=other)}, "a")
    assert rc == 1 and not a["valid"] and list(a["failed"]) == ["call"] and "1 records differ" in a["failed"]["call"]


@pytest.mark.parametrize("rc_host", (1, 5))
def test_a_failed_host_is_not_valid(tmp_path, small_cut, rc_host):  # noqa: F811
    c = small_cut["pairs"]
    site = FakeSite(tmp_path, [c])
    site.card = memoised(KmFakeCard(version=0xABCD0123))
    site.host.rc = rc_host
    (tmp_path / "w_a").parent.mkdir(exist_ok=True)
    real = site.run_host
    site.run_host = lambda cmd, card, log, stop=None: (log.write_text("no"), real(cmd, card, log, stop))[1]
    rc, a, _ = go(tmp_path, small_cut, "a", site=site)
    assert rc == 1 and list(a["failed"]) == ["host"] and BATCH and K
    assert (tmp_path / "a.km_host.log").read_text() == "no"         # kept: --work is on tmpfs and is removed


def test_the_record_names_the_bitstream(tmp_path, small_cut):  # noqa: F811
    rc, a, _ = go(tmp_path, small_cut, "a")
    assert rc == 0 and a["bitstream_sha256"] == "ab" * 32 and a["version"] == "0xabcd0123"
    assert (tmp_path / "a.run.stamps").is_file() and (tmp_path / "a.run.counters").is_file()


def test_another_bitstream_gets_no_table(tmp_path, small_cut):  # noqa: F811
    rc, a, site = go(tmp_path, small_cut, "a", version=1)
    assert rc == 1 and not a["valid"] and "not the card as km_session programmed it" in a["failed"]["host"] and site.host.calls == 0


def test_no_calib_no_dma(tmp_path, small_cut, monkeypatch):  # noqa: F811
    monkeypatch.setattr(KmFakeCard, "wait_calib", lambda self, timeout_s=10.0: 0x7)
    rc, a, site = go(tmp_path, small_cut, "a")
    assert rc == 1 and "CALIB reads 0x7" in a["failed"]["host"] and site.host.calls == 0


@pytest.mark.parametrize("sig", (signal.SIGTERM, signal.SIGINT, signal.SIGHUP))
def test_a_stop_signal_ends_no_process_under_km_host(tmp_path, small_cut, sig):  # noqa: F811
    """With the default action this process would be gone, and km_host, in a session of its own, would go on with the card."""
    c = small_cut["pairs"]
    site, seen = FakeSite(tmp_path, [c]), []
    site.card = memoised(KmFakeCard(version=0xABCD0123))
    before = {s: signal.getsignal(s) for s in K.STOP_SIGNALS}
    rc, a, _ = go(tmp_path, small_cut, "a", site=site, before=lambda *_: (os.kill(os.getpid(), sig), seen.append(site.stop_requested())))
    assert rc == 1 and not a["valid"] and sig.name in a["failed"]["host"] and seen == [sig.name]
    assert {s: signal.getsignal(s) for s in K.STOP_SIGNALS} == before
