# SPDX-License-Identifier: Apache-2.0
"""stats_summary.py and sizing.py on a small synthetic statistics file (formulas, not the real runs)."""
import json
import subprocess
from pathlib import Path

import numpy as np
import pytest

import sizing
import stats_summary


def synth(n=1000, seed=3, paired=True):
    rnd = np.random.default_rng(seed)
    lookups = rnd.integers(0, 12, n)
    skipped = rnd.integers(0, 40, n)
    repeats = rnd.integers(0, 30, n)
    lines = lookups + rnd.integers(0, 2, n) * (lookups > 0)
    z = {
        "bases": rnd.integers(100, 300, n), "kmers": lookups + skipped + repeats + 3,
        "minimizer_tokens": lookups + skipped + repeats, "lookups": lookups, "skipped_minhash": skipped,
        "repeats": repeats, "cells_probed": lookups * 2, "lines_b1": lines, "lines_b2": (lines + 1) // 2,
        "max_probe": np.minimum(lookups, 5), "distinct_taxa": rnd.integers(0, 12, n),
        "max_depth": rnd.integers(0, 20, n), "hit_groups": lookups // 2, "call": rnd.integers(0, 3, n),
        "escalate": np.zeros(n, dtype=np.uint8),
    }
    z = {k: v.astype(np.uint32) for k, v in z.items()}
    probe_hist = np.zeros(256, dtype=np.uint64)
    probe_hist[2] = int(lookups.sum())
    lines_hist = np.zeros(16, dtype=np.uint64)
    lines_hist[1] = int(lookups.sum())
    meta = {"database": "x", "capacity": 1, "minimum_acceptable_hash_value": 0, "read_files": [],
            "model_commit": "t", "params": {"t_max": None}, "paired": paired}
    return dict(z, probe_hist=probe_hist, lines_b1_hist=lines_hist, meta=np.array(json.dumps(meta)))


def test_summarise_identities():
    z = synth()
    s = stats_summary.summarise(z, True)
    t = s["totals"]
    assert t["lookups"] + t["skipped_minhash"] + t["repeats"] == t["minimizer_tokens"]
    assert s["cells_probed_per_lookup"]["mean"] == 2.0
    assert s["escalated_fraction"]["4"] >= s["escalated_fraction"]["8"] >= s["escalated_fraction"]["32"]
    d = z["distinct_taxa"].astype(int)
    assert s["escalated_fraction"]["8"] == pytest.approx((d > 8).mean())
    assert s["windows_per_lookup_burst2"] <= s["lines_per_lookup_burst1"]
    # fragment bytes: header 4 + ceil(n/2), padded to 8 (arch.md 10.1): a pair of 2 x 150 -> n = 301 -> 160
    assert stats_summary.frag_bytes(np.array([301, 0, 1, 12]))[0] == 160
    assert list(stats_summary.frag_bytes(np.array([0, 1, 12]))) == [8, 8, 16]


def test_summarise_saturation_is_refused():
    z = synth()
    z["distinct_taxa"] = z["distinct_taxa"].copy()
    z["distinct_taxa"][0] = 0xFFFF
    with pytest.raises(AssertionError):
        stats_summary.summarise(z, True)


def test_sizing_runs_on_summaries(tmp_path):
    for name, paired in (("a_main", True), ("a_main_se", False)):
        z = synth(paired=paired)
        s = stats_summary.summarise(z, paired)
        (tmp_path / f"stats_{name}.json").write_text(json.dumps(s))
    out = tmp_path / "sizing.txt"
    assert sizing.main(["--stats", str(tmp_path), "--out", str(out)]) == 0
    text = out.read_text()
    assert "proved byte-identical to the Kraken 2 oracle" in text and "PREDICTION" in text and "T_MAX =" in text
    assert "pending the oracle comparison" not in text and "reads/s B1" not in text  # final fix wave m4, m1


def test_b2_interpolation_known_values():
    r = sizing.b2_interpolation(lines_per_s_channel=100e6, b4_bps=256e9 / 40)  # t1 10 ns; t4 = 256 B / 6.4 GB/s = 40 ns
    assert r["t1"] == pytest.approx(10.0)
    assert r["t4"] == pytest.approx(40.0)
    assert r["marg"] == pytest.approx(10.0)  # (40 - 10) / 3
    assert r["t2"] == pytest.approx(20.0)
    assert r["req_per_s_channel"] == pytest.approx(50e6)
    # the committed constants: 12.436 ns, 34.234 ns, 19.702 ns, 50.76 M requests/s
    c = sizing.b2_interpolation()
    assert c["t2"] == pytest.approx(19.702, abs=0.001)
    assert c["req_per_s_channel"] == pytest.approx(50.76e6, rel=1e-3)


def test_t_max_selection():
    def run(a, b, c, d):
        return {"4": a, "8": b, "16": c, "32": d}
    ok = {"r1": run(0.0005, 0, 0, 0), "r2": run(0.0001, 0, 0, 0)}
    assert sizing.select_t_max(ok) == 4
    mid = {"r1": run(0.0012, 0.001, 0, 0), "r2": run(0.0001, 0, 0, 0)}  # exactly 0.1 % qualifies
    assert sizing.select_t_max(mid) == 8
    one_bad = {"r1": run(0.5, 0.0011, 0.0009, 0), "r2": run(0, 0, 0, 0)}  # the worst run decides
    assert sizing.select_t_max(one_bad) == 16
    assert sizing.select_t_max({"r1": run(1, 1, 1, 0.5)}) is None  # no T qualifies


def test_engine_count():
    assert sizing.vote_engines(50e6, 5.0, 250e6) == 1  # exactly 1.0 engine
    assert sizing.vote_engines(50e6, 5.01, 250e6) == 2
    assert sizing.vote_engines(51.4e6, 12.83, 250e6) == 3
    assert sizing.vote_engines(1, 1, 250e6) == 1


def test_host_bound_comparison():
    # hmp_mock pairs: 112 B, engine 51.4 M pairs/s: H2C bound 5.1 GB/s / 112 = 45.54 M, 5.8 GB/s / 112 = 51.79 M
    hb = sizing.host_bounds(51.4e6, 112.0)
    assert hb["h2c_lo"] == pytest.approx(45.536e6, rel=1e-4)
    assert hb["h2c_hi"] == pytest.approx(51.786e6, rel=1e-4)
    assert hb["c2h"] == pytest.approx(106.25e6)
    assert hb["lo"] == pytest.approx(45.536e6, rel=1e-4)
    assert hb["hi"] == pytest.approx(51.4e6)  # the engine binds at the top of the range
    assert hb["binds"] == "between"
    # zymo_mock pairs: 137.32 B, engine 36.4 M: both H2C bounds (37.14 M, 42.24 M) are above it
    hb = sizing.host_bounds(36.4e6, 137.32)
    assert hb["lo"] == hb["hi"] == pytest.approx(36.4e6)
    assert hb["binds"] == "engine"
    # a slow host path binds on reads; a very fast engine on single-end reads is held by the CALL return (1.7 GB/s)
    assert sizing.host_bounds(500e6, 112.0)["binds"] == "host-to-card"
    assert sizing.host_bounds(500e6, 8.0)["binds"] == "card-to-host"
    assert sizing.host_bounds(500e6, 8.0)["hi"] == pytest.approx(106.25e6)


def test_binomial_and_context_arithmetic():
    assert sizing.binom_below(4, 0.5, 2) == pytest.approx(5 / 16)
    assert sizing.binom_below(128, 0.25, 24) == pytest.approx(0.0379, abs=5e-4)
    assert sizing.curve_gbps(24) == pytest.approx(5.079)
    assert sizing.curve_gbps(20) == pytest.approx((4.379 + 5.079) / 2)
    assert 0.99 < sizing.expected_fraction(128) < 1.0


def test_resident_capacity_includes_the_call_records():
    # runs_main.txt spare 294,966,208 B per channel; hmp_mock pairs 112 B + 16 B CALL record = 128 B; zymo_mock 137.32 + 16
    assert sizing.resident_pairs_per_channel(294_966_208, 112.0) == 2_304_423
    assert sizing.resident_pairs_per_channel(294_966_208, 112.0, 0) == 2_633_626  # the figure that left the records out
    # the exact mean padded bytes of zymo_mock (137.320312, stats_zymo_mock_main.json); rounded to 137.32 the same sum gives 1,923,859
    assert sizing.resident_pairs_per_channel(294_966_208, 137.320312) == 1_923_856
    assert sizing.resident_pairs_per_channel(294_966_208, 137.320312, 0) == 2_148_015
    assert sizing.resident_pairs_per_channel(294_966_208, 137.32) == 1_923_859
    assert 2_000_000 * (112 + 16) == 256_000_000 <= sizing.SPARE_BYTES_MAIN  # the 8 M-pair cut, 2 M per channel, fits
    # option (c), a 4 B check value per table line, leaves room for 351,297 hmp_mock pairs only: no 8 M resident batch
    left = sizing.SPARE_BYTES_MAIN - sizing.SLICE_LINES_MAIN * sizing.CHECK_VALUE_BYTES
    assert left == 44_966_140 and left // 128 == 351_297 < 2_000_000


def test_traffic_share_of_reads_and_records():
    t = sizing.traffic_share(112.0, 6.102, 1.0250)
    assert t["seq_lines"] == pytest.approx(2.0)
    assert t["rand_lines"] == pytest.approx(6.2546, abs=1e-4)
    assert t["t_seq"] == pytest.approx(3.581, abs=1e-3) and t["t_rand"] == pytest.approx(12.436, abs=1e-3)
    assert t["share"] == pytest.approx(0.0921, abs=5e-4)  # MEASUREMENT.md's 9.2 %
    assert t["share_if_random"] == pytest.approx(0.3198, abs=5e-4)



# ------------------------------------------- final fix wave (I3): run_stats.sh never writes over the committed sizing

CORE = Path(__file__).resolve().parents[2]
SIZING = CORE / "evidence" / "gate0" / "sizing"


def _run_stats(*args):
    return subprocess.run(["bash", str(CORE / "sw" / "run_stats.sh"), *args], capture_output=True, text=True)


def test_run_stats_summarise_needs_an_explicit_directory():
    p = _run_stats("summarise")
    assert p.returncode == 2 and "JSON_DIR" in p.stderr, (p.stdout, p.stderr)


def _copy_committed(dst):
    """A copy of the committed stats_*.json and sizing.txt in dst: tests probe the copy, never evidence/ (K-25 pattern)."""
    import shutil
    for f in list(SIZING.glob("stats_*.json")) + [SIZING / "sizing.txt"]:
        shutil.copy(f, dst / f.name)
    return dst


def _sha(d):
    import hashlib
    return {f.name: hashlib.sha256(f.read_bytes()).hexdigest()
            for f in sorted(list(d.glob("stats_*.json")) + [d / "sizing.txt"])}


def test_run_stats_refuses_a_copy_of_the_committed_sizing_and_any_existing_output(tmp_path):
    """summarise (and run, which ends in it) refuses a JSON_DIR that already holds a stats_*.json or sizing.txt (exit 2,
    REFUSED naming the file) before anything runs. The probe is a copy of the committed directory in tmp_path; no path
    under evidence/ is given to the tool, and the committed files are unchanged afterwards."""
    before = _sha(SIZING)
    copy = tmp_path / "copy"
    copy.mkdir()
    _copy_committed(copy)
    assert _sha(copy) == before
    p = _run_stats("summarise", str(copy))
    assert p.returncode == 2 and "REFUSED" in p.stderr and str(copy / "stats_hmp_mock_small.json") in p.stderr, (p.stdout, p.stderr)
    only = tmp_path / "only"
    only.mkdir()
    (only / "sizing.txt").write_text("earlier\n")
    p = _run_stats("summarise", str(only))
    assert p.returncode == 2 and "REFUSED" in p.stderr and str(only / "sizing.txt") in p.stderr
    assert (only / "sizing.txt").read_text() == "earlier\n"
    p = _run_stats("run", str(copy))  # refused before any statistics run starts
    assert p.returncode == 2 and "REFUSED" in p.stderr and "start" not in p.stdout
    assert _sha(copy) == before
    assert _sha(SIZING) == before  # the committed files are byte-identical after the test


def test_sizing_refuses_an_existing_output_unless_forced(tmp_path, capsys):
    for name, paired in (("a_main", True), ("a_main_se", False)):
        (tmp_path / f"stats_{name}.json").write_text(json.dumps(stats_summary.summarise(synth(paired=paired), paired)))
    out = tmp_path / "sizing.txt"
    out.write_text("earlier\n")
    assert sizing.main(["--stats", str(tmp_path), "--out", str(out)]) == 2
    assert out.read_text() == "earlier\n" and str(out) in capsys.readouterr().err
    assert sizing.main(["--stats", str(tmp_path), "--out", str(out), "--force"]) == 0
    assert out.read_text() != "earlier\n"


def test_stats_summary_refuses_an_existing_json_unless_forced(tmp_path, capsys):
    npz, txt, js = tmp_path / "r.npz", tmp_path / "r.txt", tmp_path / "stats_r.json"
    np.savez(npz, **synth())
    txt.write_text("model output\n")
    js.write_text("earlier\n")
    args = ["--npz", str(npz), "--out-txt", str(txt), "--json", str(js), "--command", "t", "--paired"]
    assert stats_summary.main(args) == 2
    assert js.read_text() == "earlier\n" and str(js) in capsys.readouterr().err
    assert stats_summary.main(args + ["--force"]) == 0
    assert json.loads(js.read_text())["inputs"]["command"] == "t"
