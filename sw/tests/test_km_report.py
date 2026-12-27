# SPDX-License-Identifier: Apache-2.0
"""km_report.py on small synthetic sessions: how a figure is formed, what it refuses, and what --check catches."""
import csv
import json
import shutil

import pytest

import km_report as R
import km_session as S

BIT, PROG, CLK = "b" * 64, "2026-01-02T03:04:05+00:00", 250e6
READS, HASH = f"{'1' * 64} {'2' * 64}", "d" * 64
E2E = {"1": 0.5, "2": 0.25, "3": 0.4}        # 8000 fragments: 16,000 / 32,000 / 20,000 a second
CYC = {"1": 50_000_000, "2": 25_000_000, "3": 40_000_000}
CPU = {1: (8.0, 10.0, 9.0), 8: (2.0, 2.0, 2.0), 16: (1.0, 0.8, 1.6), 32: (1.25, 1.25, 1.25), 48: (1.3, 1.2, 1.1)}


def row(p, sid="s_main", run="hmp_mock_8M_main_paired", **kw):
    e, out = E2E.get(p, 3.0), p == "output"
    r = dict.fromkeys(S.COLUMNS, "")
    r.update(session_id=sid, run_id=run, label="silicon", card="CARD0", bitstream_sha256=BIT, programmed_utc=PROG,
             git="g", f_aclk_hz=CLK, f_eng_hz=CLK, vote_engines=8, lookups_in_flight=256, index="main X", hash_k2d_sha256=HASH,
             read_set="hmp_mock", cut="first_8000000", reads_sha256=READS, paired=1, mode="stream", trace=int(out),
             fragments=8000, bases=1_616_000, eng_cyc=CYC.get(p, 10**8), in_starve=CYC.get(p, 10**8) // 2,
             out_stall=0, reader="fast", e2e_s=e, host_threads=32, loadavg_before=2.0, loadavg_after=2.0, quiet=1,
             nice=19, max_heartbeat_gap_s=0.1, boot_id="boot", output_ok=1 if out else "", kernel_lines=0, escalated=2,
             overrun=0, malformed=0, call_mismatches=0, load_s=7.5, readback_s=14.0 + e, readback_ok=1, comparable=1,
             calib_before="0xf", calib_after="0xf", valid=1, failed_checks="", batches=2, io_threads=2)
    if not out:
        r.update(e2e_seq_per_s=8000 / e, e2e_bases_per_s=1_616_000 / e)
    for c in range(4):
        r[f"lookups_c{c}"], r[f"lines_c{c}"] = 10_000, 10_000 + 100 * c
    r["pass"] = p
    r.update(kw)
    return r


def stamps(r, **kw):
    """km_host's stamps of a row: two batches of 100 kB in ten transfers, 10 us apart, the first 5 ms after t0."""
    t0, tr, packed = 1_000, [], [900_000, 1_000_000]
    for b in range(2):
        tr += [{"batch": b, "bytes": 10_000, "full": True, "t_ns": t0 + 5_000_000 + 1_000_000 * b + 10_000 * i} for i in range(10)]
    return {"t0_ns": t0, "t1_ns": t0 + round(float(r["e2e_s"]) * 1e9), "n_frags": r["fragments"], "transfers": tr,
            "batches": [{"batch": b, "n_frags": 4000, "packed_ns": t0 + packed[b]} for b in range(2)], **kw}


class Tree:
    def __init__(self, tmp):
        self.main, self.cpu, self.out = tmp / "main", tmp / "cpu", tmp / "figures"
        self.rows = [row(p) for p in ("1", "2", "3", "output")]
        self.rec = {"session_id": "s_main", "command": "measure", "label": "silicon", "valid": 1, "closed": True,
                    "failed_checks": [], "bitstream_sha256": BIT, "programmed_utc": PROG}
        self.reps = [dict(threads=t, rep=i + 1, sequences=8000, mbp="1.616", oracle_s=o, wall_s=o + 1, kseq_per_min=0, mbp_per_min=0,
                          loadavg_before=2, loadavg_after=3, db_in_page_cache="yes", waited_s=60, quiet="yes",
                          max_heartbeat_gap_s=0.1, frozen="no", nice=19) for t, v in CPU.items() for i, o in enumerate(v)]
        self.cpu_reads, self.cpu_hash = READS.split(), HASH
        self.stamps = {}

    def write(self):
        for d in (self.main, self.cpu):
            d.mkdir(exist_ok=True)
        steps = [f"{r['run_id']} pass {r['pass']} trace {r['trace']}" for r in self.rows]
        self.dump(self.main / "runs.csv", self.rows)
        (self.main / "rows").mkdir(exist_ok=True)
        for r in self.rows:
            (self.main / "rows" / f"{r['run_id']}_p{r['pass']}.stamps.json").write_text(json.dumps(stamps(r, **self.stamps)))
            st = stamps(r)                  # km_host as the session saw it: started 0.4 s before t0, gone 0.3 s after t1
            (self.main / "rows" / f"{r['run_id']}_p{r['pass']}.json").write_text(json.dumps(
                {"t_start_ns": st["t0_ns"] - 400_000_000, "t_stop_ns": st["t1_ns"] + 300_000_000}))
        (self.main / "session.json").write_text(json.dumps(
            {"rows": len(self.rows), "steps_planned": steps, "steps_done": steps,
             "steps": {"load_readbacks": [{"load": {"prepare_s": 40.0, "load_s": 7.5}}]}, **self.rec}))
        self.dump(self.cpu / "runs.csv", self.reps)
        (self.cpu / "host.txt").write_text(f"db: x\n{self.cpu_hash}  ./hash.k2d\n")
        (self.cpu / "read_cuts.sha256").write_text("".join(f"{h}  r_{i}.fastq\n" for i, h in enumerate(self.cpu_reads)))
        (self.cpu / "oracle.txt").write_text("ORACLE kraken2 test\n")

    @staticmethod
    def dump(path, rows):
        with open(path, "w", newline="") as f:
            w = csv.DictWriter(f, list(rows[0]))
            w.writeheader()
            w.writerows(rows)

    def run(self, *extra):
        self.write()
        return R.main(["--session", str(self.main), "--cpu", str(self.cpu), "--out", str(self.out), *extra])

    def figures(self):
        with open(self.out / R.CSV_NAME, newline="") as f:
            return {r["figure"]: r for r in csv.DictReader(f)}


@pytest.fixture
def tree(tmp_path):
    return Tree(tmp_path)


def mmm(f):
    return tuple(float(f[k]) for k in ("median", "min", "max"))


def refused(tree, capsys, word):
    assert tree.run() == 2
    err = capsys.readouterr().err
    assert "REFUSED" in err and word in err, err
    assert not tree.out.exists()


H = "hmp_mock_8M_main_paired."


def test_median_min_max_of_the_timed_passes_only(tree):
    assert tree.run() == 0
    f = tree.figures()
    assert mmm(f[H + "e2e_rate"]) == (20000, 16000, 32000) and f[H + "e2e_rate"]["n"] == "3"
    assert mmm(f[H + "e2e_bases_rate"]) == (4_040_000, 3_232_000, 6_464_000)
    assert mmm(f[H + "engine_window_rate"]) == (50_000, 40_000, 80_000)
    assert mmm(f[H + "engine_time_share"]) == (0.4, 0.4, 0.4)
    assert mmm(f[H + "in_starve_fraction"]) == (0.5, 0.5, 0.5)
    assert mmm(f[H + "lookups_per_fragment"]) == (5, 5, 5)
    assert [mmm(f[H + f"lines_per_lookup_c{c}"])[0] for c in range(4)] == [1, 1.01, 1.02, 1.03]
    assert mmm(f[H + "lines_rate"]) == (253_750, 203_000, 406_000)          # 40,600 lines / 0.16 s
    assert mmm(f[H + "lines_rate_vs_budget"])[0] == pytest.approx(253_750 / 321.6e6)
    assert mmm(f[H + "escalated_fraction"])[0] == 2 / 8000
    assert mmm(f[H + "load_s"])[0] == 7.5 and f[H + "load_s"]["n"] == "1"
    assert mmm(f[H + "readback_s"]) == (14.4, 14.25, 14.5)
    assert mmm(f[H + "trace_e2e_s"])[0] == 3.0 and f[H + "trace_e2e_s"]["n"] == "1"


def test_cpu_curve_and_ratio(tree):
    assert tree.run() == 0
    f = tree.figures()
    assert mmm(f["cpu.t16.rate"]) == (8000, 5000, 10000)
    assert mmm(f["cpu.t48.rate"])[0] == pytest.approx(8000 / 1.2)
    r = f["ratio.card_vs_cpu_best"]                        # 16 threads is the best median, not 48
    assert mmm(r) == (2.5, 1.6, 6.4) and r["label"] == "derived" and "16 threads" in r["note"]
    assert mmm(f["ratio.card_vs_cpu_48"])[0] == pytest.approx(20000 / (8000 / 1.2))


def test_every_figure_carries_its_identity(tree):
    tree.run()
    for name, f in tree.figures().items():
        for k in ("label", "read_set", "cut", "engine_count", "clock_mhz", "host_threads", "bitstream_sha256", "programmed_utc", "host_path"):
            assert f[k], (name, k)
        if not name.startswith("cpu."):
            assert (f["bitstream_sha256"], f["programmed_utc"], f["engine_count"]) == (BIT, PROG, "8")
    assert BIT in (tree.out / R.MD_NAME).read_text()


@pytest.mark.parametrize("change,word", [
    (dict(valid=0, failed_checks="call"), "valid"), (dict(quiet=0), "quiet"), (dict(programmed_utc="2026-01-02T09:00:00+00:00"), "programmed_utc"),
    (dict(bitstream_sha256="c" * 64), "bitstream_sha256"), (dict(host_threads=48), "host_threads"), (dict(label="silicon, bring-up"), "label"),
    (dict(reader="exact"), "reader"), (dict(call_mismatches=1), "call_mismatches"), (dict(loadavg_before=4.5), "loadavg_before"),
    (dict(bases=1), "bases"), (dict(e2e_seq_per_s=1.0), "e2e_seq_per_s"), (dict(boot_id="other"), "boot_id"), (dict(lines_c2=7), "lines_c2"),
    (dict(f_eng_hz=300e6), "f_eng_hz"), (dict(failed_checks="freeze"), "failed_checks"), (dict(readback_ok=0), "readback_ok"),
    (dict(max_heartbeat_gap_s=1.5), "max_heartbeat_gap_s"), (dict(trace=1), "trace")])
def test_one_bad_pass_refuses_the_whole_session(tree, capsys, change, word):
    tree.rows[1].update(change)
    refused(tree, capsys, word)


@pytest.mark.parametrize("drop", [0, 2, 3])
def test_a_missing_pass(tree, capsys, drop):
    del tree.rows[drop]
    refused(tree, capsys, "pass")


def test_a_pass_twice(tree, capsys):
    tree.rows[2] = row("2")
    refused(tree, capsys, "pass")


def test_the_output_pass_must_equal_the_oracle(tree, capsys):
    tree.rows[3]["output_ok"] = 0
    refused(tree, capsys, "output_ok")


@pytest.mark.parametrize("change,word", [
    (dict(valid=0), "valid"), (dict(closed=False), "closed"), (dict(label="silicon, bring-up"), "label"), (dict(command="bringup"), "command"),
    (dict(rows=5), "rows"), (dict(steps_done=[]), "steps"), (dict(bitstream_sha256="c" * 64), "bitstream_sha256"), (dict(programmed_utc="x"), "programmed_utc")])
def test_a_session_record_that_does_not_fit(tree, capsys, change, word):
    tree.rec.update(change)
    refused(tree, capsys, word)


@pytest.mark.parametrize("change,word", [(dict(quiet="no"), "quiet"), (dict(frozen="yes"), "frozen"), (dict(sequences=7), "sequences"),
                                         (dict(loadavg_before=9), "loadavg_before"), (dict(rep=2), "rep"), (dict(threads=24), "thread")])
def test_a_cpu_row_that_is_no_denominator(tree, capsys, change, word):
    tree.reps[6].update(change)                           # 16 threads, repetition 1
    refused(tree, capsys, word)


def test_the_cpu_ran_other_reads_or_another_index(tree, capsys):
    tree.cpu_reads = ["3" * 64, "2" * 64]
    refused(tree, capsys, "reads")
    tree.cpu_reads, tree.cpu_hash = READS.split(), "e" * 64
    refused(tree, capsys, "index")


def test_no_configuration_to_compare_with(tree, capsys):
    for r in tree.rows:
        r["read_set"] = "zymo_mock"
    refused(tree, capsys, "comparison")


@pytest.mark.parametrize("kw,word", [
    (dict(in_starve=0, out_stall=0, lines=80_000_000), "memory"), (dict(in_starve=50, out_stall=1, lines=10_000_000), "host input"),
    (dict(in_starve=1, out_stall=1, lines=10_000_000), "not shown"), (dict(in_starve=10, out_stall=60, lines=10_000_000), "output")])
def test_bound_says_only_what_the_counters_show(kw, word):
    starve, stall, lines = kw["in_starve"] / 100, kw["out_stall"] / 100, kw["lines"] * 4 / R.BUDGET
    assert R.bound([starve] * 3, [stall] * 3, [lines] * 3).startswith(word)


def test_the_stamps_separate_parsing_from_the_transfer(tree):
    """Batch 1 was packed 4 ms before batch 0's last transfer ended; 90 kB in 90 us within a batch."""
    tree.run()
    note = tree.figures()[H + "bound"]["note"]
    assert note.startswith("host input, its transfer to the card") and "3 of 3 later batches" in note
    assert "5.0-5.0 ms after t0" in note and "1.00-1.00 GB/s" in note and "does not separate" not in note
    text = (tree.out / R.MD_NAME).read_text()
    assert "INFERENCE" in text and "does not separate" not in text


def test_a_batch_that_waited_for_the_parser_is_said(tree):
    tree.stamps = {"batches": [{"batch": b, "n_frags": 4000, "packed_ns": 1_000 + 6_050_000 * b} for b in range(2)]}
    tree.run()
    note = tree.figures()[H + "bound"]["note"]
    assert note.startswith("host input, parsing and transfer") and "0 of 3 later batches" in note


@pytest.mark.parametrize("kw", [dict(t1_ns=5), dict(n_frags=7), dict(batches=[])])
def test_stamps_of_another_pass(tree, capsys, kw):
    tree.stamps = kw
    refused(tree, capsys, "stamps")


def test_a_cold_run_counts_the_preparation(tree):
    """Preparation (session.json), load and the median pass; and what the output pass is against the CPU."""
    tree.run()
    f, text = tree.figures(), (tree.out / R.MD_NAME).read_text()
    assert mmm(f[H + "prepare_s"])[0] == 40.0 and mmm(f[H + "cold_s"]) == (47.9, 47.75, 48.0) and f[H + "cold_s"]["label"] == "derived"
    assert "not a cold run" in text and "slower than Kraken 2" in text
    assert "0.00267 M pairs/s" in text and "0.333 times" in text      # 8000 in 3.0 s, against 8000 pairs/s


def test_sessions_with_a_chunk_and_a_kept_preparation(tree, capsys):
    """After 2026-12-24 a row has the transfer size and the load says where its preparation came from: the text follows both. Without
    them it is what it was."""
    tree.run()
    old = tree.figures()[H + "prepare_s"]["note"], (tree.out / R.MD_NAME).read_text()
    assert old[0] == "before the load: the table read twice (layout, sha256); one per session" and "one 512 KiB `pwrite`" in old[1]
    for x in tree.rows:
        x["chunk"] = "1048576"
    tree.rec["steps"] = {"load_readbacks": [{"load": {"prepare_s": 0.02, "load_s": 7.5, "prepared": "cached"}}]}
    tree.run()
    f, text = tree.figures(), (tree.out / R.MD_NAME).read_text()
    assert "cache" in f[H + "prepare_s"]["note"] and "NOT the first run" in f[H + "cold_s"]["note"]
    assert "one 1024 KiB `pwrite`" in text and "512 KiB" not in text
    tree.rows[1]["chunk"] = "524288"
    shutil.rmtree(tree.out)
    refused(tree, capsys, "chunk")


def test_the_recorded_quiet_value_stands(tree):
    """Ruling K-32 is for later runs: a row taken as quiet beside a busy process outside the slices stays what it is."""
    for r in tree.rows:
        r["agentctl_before"] = r["agentctl_after"] = "labhost: running | outside the agent slices, over 50 % | 5 110 python3 other_project.py"
    assert tree.run() == 0


def test_check_accepts_what_was_written(tree, capsys):
    assert tree.run() == 0 and tree.run("--check") == 0
    assert capsys.readouterr().out.splitlines()[-1] == "FIGURES OK"


@pytest.mark.parametrize("name", [R.CSV_NAME, R.MD_NAME])
def test_check_catches_a_changed_figure(tree, capsys, name):
    tree.run()
    p = tree.out / name
    old, new = ("20000", "20001") if name == R.CSV_NAME else ("2.500", "2.600")
    assert old in p.read_text()
    p.write_text(p.read_text().replace(old, new, 1))
    capsys.readouterr()
    assert tree.run("--check") == 1
    out = capsys.readouterr().out
    assert "FIGURES OK" not in out and name in out and new in out
    if name == R.CSV_NAME:
        assert H + "e2e_rate" in out
    assert new in p.read_text()                           # --check writes nothing


def test_check_catches_a_changed_row_and_a_missing_file(tree, capsys):
    tree.run()
    tree.rows[2].update(e2e_s=0.41, e2e_seq_per_s=8000 / 0.41, e2e_bases_per_s=1_616_000 / 0.41)
    assert tree.run("--check") == 1 and H + "e2e_rate" in capsys.readouterr().out
    (tree.out / R.MD_NAME).unlink()
    assert tree.run("--check") == 1 and R.MD_NAME in capsys.readouterr().out


def test_check_catches_a_figure_added_or_removed(tree, capsys):
    tree.run()
    p = tree.out / R.CSV_NAME
    lines = p.read_text().splitlines(keepends=True)
    p.write_text("".join(lines[:-1]))
    assert tree.run("--check") == 1 and "missing" in capsys.readouterr().out
    p.write_text("".join(lines) + lines[-1].replace(lines[-1].split(",")[0], "made.up"))
    assert tree.run("--check") == 1 and "made.up" in capsys.readouterr().out


def test_the_committed_inputs_are_the_defaults():
    assert [(r.out.parent.name, [s.name for s in r.sessions], r.beside and r.beside.name) for r in R.REPORTS] == [
        ("gate2", ["2026-12-23_p4_main", "2026-12-23_p5_small"], None), ("gate3", ["2026-12-25_p6_main_1m"], "2026-12-23_p4_main")]
    assert R.CPU.name == "2026-12-23_cpu_baseline_paused"


# ---------------------------------------------------------------- a configuration that was not quiet; a session beside an earlier one

Z = "zymo_mock_1M_main_single"


def with_zymo(tree, **kw):
    """A second configuration in the session, without an output pass; kw goes into its pass 2."""
    tree.rows += [row(p, run=Z, read_set="zymo_mock", cut="first_1000000", paired=0, comparable=0) for p in "123"]
    tree.rows[5].update(kw)


def test_a_configuration_with_a_pass_that_was_not_quiet_is_provisional(tree):
    """MEASUREMENT.md, "Quiet host": published only as provisional, with its loads, and never a denominator. All three passes stay in it."""
    with_zymo(tree, quiet=0, loadavg_before=1.9)
    assert tree.run() == 0
    f, text = tree.figures(), (tree.out / R.MD_NAME).read_text()
    r = f[Z + ".e2e_rate"]
    assert mmm(r) == (20000, 16000, 32000) and r["label"] == "silicon, provisional"
    assert "pass 2 not on a quiet host" in r["note"] and "2.0 / 1.9 / 2.0" in r["note"]
    assert f[Z + ".cold_s"]["label"] == "derived, provisional" and f[Z + ".lookups_per_fragment"]["label"] == "silicon"
    assert f[H + "e2e_rate"]["label"] == "silicon" and f["ratio.card_vs_cpu_best"]["label"] == "derived"
    assert "**provisional**" in text and "All rows are valid and pass" not in text


@pytest.mark.parametrize("kw", [dict(quiet=0, loadavg_before=6.5), dict(quiet=0, loadavg_before=1.0)])
def test_a_high_load_or_a_competitor_alike(tree, kw):
    with_zymo(tree, **kw)
    assert tree.run() == 0 and tree.figures()[Z + ".e2e_rate"]["label"] == "silicon, provisional"


@pytest.mark.parametrize("kw,word", [(dict(quiet=1, loadavg_before=6.5), "loadavg_before"), (dict(quiet=""), "quiet"),
                                     (dict(quiet=0, valid=0), "valid"), (dict(quiet=0, call_mismatches=1), "call_mismatches")])
def test_not_quiet_excuses_nothing_else(tree, capsys, kw, word):
    with_zymo(tree, **kw)
    refused(tree, capsys, word)


@pytest.fixture
def two(tmp_path):
    """The session under test, an earlier one with its own values, a bring-up run and a first-use log."""
    old, new = Tree(tmp_path / "o"), Tree(tmp_path / "n")
    for t in (old, new):
        t.main.parent.mkdir()
    old.main = old.main.with_name("old")
    old.rows = [row(p, sid="old", e2e_s=e, e2e_seq_per_s=8000 / e, e2e_bases_per_s=1_616_000 / e) for p, e in (("1", 1.0), ("2", 0.4), ("3", 0.8))]
    old.rows.append(row("output", sid="old"))
    old.rec["session_id"] = "old"
    for x in new.rows:
        x.update(chunk="1048576", ring_cut="1")
    old.write()
    b = tmp_path / "bringup"
    b.mkdir()
    Tree.dump(b / "runs.csv", [row(p, sid="b", label="silicon, bring-up", quiet=0) for p in "123"])
    (tmp_path / "first_use.txt").write_text("labhost, x; provisional\n" + "".join(
        f"{w}, {i}   whole process {t + i:7.2f} s  prepare_s 1.0  prepared full  load 40.10\n"
        for i in (1, 2, 3) for w, t in (("no cache", 20), ("first use", 80), ("second use", 0), ("third use", 0))))
    new.args = ["--beside", str(old.main), "--bringup", str(b), "--first-use", str(tmp_path / "first_use.txt")]
    new.old = old
    return new


def test_two_sessions_are_named_and_never_mixed(two):
    assert two.run(*two.args) == 0
    f, text = two.figures(), (two.out / R.MD_NAME).read_text()
    assert mmm(f[H + "e2e_rate"]) == (20000, 16000, 32000)                   # the passes of `old` enter no median
    assert {r["session"] for r in f.values()} == {"s_main", "cpu"}
    part = text.split("## Beside the earlier session")[1].split("\n## ")[0]
    lines = [x for x in part.splitlines() if x.startswith("| `hmp_mock`")]
    assert len(lines) == 2 and "`old`" in lines[0] and "0.010 (0.008-0.020)" in lines[0] and "512 KiB" in lines[0] and "crosses" in lines[0]
    assert "`s_main`" in lines[1] and "0.020 (0.016-0.032)" in lines[1] and "1024 KiB" in lines[1] and "cut" in lines[1]
    assert "ranges overlap" in part and "One measurement session" in part and "bring-up" in part and "0.020 M" in part


def test_ranges_that_do_not_overlap(two):
    for x, e in zip(two.old.rows, (1.0, 0.9, 0.8)):
        x.update(e2e_s=e, e2e_seq_per_s=8000 / e, e2e_bases_per_s=1_616_000 / e)
    two.old.write()
    two.run(*two.args)
    assert "ranges do not overlap" in (two.out / R.MD_NAME).read_text()


def test_the_earlier_session_must_be_publishable_too(two, capsys):
    two.old.rows[0]["valid"] = 0
    two.old.write()
    assert two.run(*two.args) == 2 and "valid" in capsys.readouterr().err


def test_cold_runs_from_the_first_use_log(two):
    """whole process (first_use) + load 7.5 s + km_host from start to exit, 0.4 + 0.4 + 0.3 s in the median pass."""
    two.run(*two.args)
    f, text = two.figures(), (two.out / R.MD_NAME).read_text()
    assert mmm(f["cold.no_cache_s"]) == pytest.approx((30.6, 29.6, 31.6)) and mmm(f["cold.first_with_cache_s"]) == pytest.approx((90.6, 89.6, 91.6))
    assert mmm(f["cold.later_s"]) == pytest.approx((10.6, 9.6, 11.6)) and f["cold.later_s"]["n"] == "6"
    assert all(f[k]["label"] == "derived, provisional" for k in f if k.startswith("cold."))
    assert mmm(f[H + "host_start_s"]) == pytest.approx((0.4, 0.4, 0.4)) and mmm(f[H + "host_exit_s"]) == pytest.approx((0.3, 0.3, 0.3))
    assert mmm(f[H + "host_whole_s"]) == pytest.approx((1.1, 0.95, 1.2)) and f[H + "host_whole_s"]["label"] == "silicon"
    assert "taxonomy" in f["cold.later_s"]["note"] and "CSR" in f["cold.later_s"]["note"]
    part = text.split("## One run from the files on")[1].split("\n## ")[0]
    rows = [x for x in part.splitlines() if x.startswith("| first") or x.startswith("| later")]
    assert ["no shipped command" in x for x in rows] == [False, True, True] and "writing the cache" in rows[0]
    assert "taxonomy" in part and "hashes" in part
    # Kraken 2's wall time at its best thread count is 2.0 s here
    assert text.count("Kraken 2 is faster") == 3


def test_a_later_run_near_kraken2_is_not_called_faster(two):
    for r in two.reps:
        r["wall_s"] = 11
    two.run(*two.args)
    text = (two.out / R.MD_NAME).read_text()
    assert text.count("Kraken 2 is faster") == 2 and "not decided" in text
    for i, r in enumerate(two.reps):
        r["wall_s"] = 9 + i % 3 * 2                                         # median 11 s, 9 to 13: the card's 10.6 s lies inside
    two.run(*two.args)
    text = (two.out / R.MD_NAME).read_text()
    assert text.count("Kraken 2 is faster") == 2 and "no win shown" in text and "9.00-13.00" in text


def test_a_cold_run_needs_the_host_tools_start_and_exit(two, capsys):
    two.write()
    (two.main / "rows" / "hmp_mock_8M_main_paired_p2.json").write_text("{}")
    assert R.main(["--session", str(two.main), "--cpu", str(two.cpu), "--out", str(two.out), *two.args]) == 2
    assert "t_start_ns" in capsys.readouterr().err


@pytest.mark.parametrize("quiet,load,marked", [((0, 1, 0), (3.5, 3.83, 4.03), True), ((1, 1, 1), (2.0, 2.0, 2.0), False), ((1, 0, 1), (2.0, 1.0, 2.0), True)])
def test_a_bringup_run_that_was_not_quiet_is_provisional(two, quiet, load, marked):
    b = [row(p, sid="b", label="silicon, bring-up", quiet=q, loadavg_before=x) for p, q, x in zip("123", quiet, load)]
    Tree.dump(R.Path(two.args[3]) / "runs.csv", b)
    assert two.run(*two.args) == 0
    line = next(x for x in (two.out / R.MD_NAME).read_text().splitlines() if "bring-up test" in x)
    assert ("provisional" in line) == marked and (" / ".join(map(str, load)) in line) == marked


def test_a_bringup_row_without_a_quiet_value(two, capsys):
    Tree.dump(R.Path(two.args[3]) / "runs.csv", [row(p, sid="b", label="silicon, bring-up", quiet="") for p in "123"])
    assert two.run(*two.args) == 2 and "quiet" in capsys.readouterr().err


def test_an_output_pass_that_was_not_quiet_gives_no_ratio(two):
    assert two.run(*two.args) == 0
    f, text = two.figures(), (two.out / R.MD_NAME).read_text()
    assert f["ratio.trace_vs_cpu_best"]["label"] == "derived" and "times Kraken 2's best median" in text
    two.rows[3].update(quiet=0, loadavg_before=1.5)
    assert two.run(*two.args) == 0
    f, text = two.figures(), (two.out / R.MD_NAME).read_text()
    assert "ratio.trace_vs_cpu_best" not in f and "times Kraken 2's best median" not in text
    assert f[H + "trace_e2e_s"]["label"] == "silicon, provisional" and f["ratio.card_vs_cpu_best"]["label"] == "derived"
    line = next(x for x in text.splitlines() if x.startswith("- Kraken 2 formats all five"))
    assert "provisional" in line and "load before 1.5" in line and "no ratio" in line
    cell = next(x for x in text.split("## Table load")[1].splitlines() if x.startswith("| `hmp_mock`"))
    assert "provisional" in cell.split("|")[-2]


def test_an_output_pass_that_was_not_quiet_without_the_new_options(tree):
    tree.rows[3].update(quiet=0)
    assert tree.run() == 0
    text = (tree.out / R.MD_NAME).read_text()
    assert "times Kraken 2's best median" not in text and "no ratio" in text


# ---------------------------------------------------------------- the READMEs' figures

def test_the_readmes_quote_the_figures(tmp_path):
    figs = {"gate3": {"a": {"median": "24162238.99", "min": "23961267", "max": "27653071", "n": "3"}, "b": {"median": "22.2", "min": "21", "max": "29.6", "n": "3"}}}
    p = tmp_path / "README.md"
    want = {p: ["**{gate3:a:1e-6:1} M pairs/s ({gate3:a:1e-6:1:min}–{gate3:a:1e-6:1:max})**", "{gate3:b:1:1} ×"]}
    p.write_text("It runs at **24.2 M\npairs/s (24.0–27.7)**, 22.2 × that.")
    assert R.readme_differences(want, figs) == []
    p.write_text("It runs at **25.2 M pairs/s (24.0–27.7)**, 22.2 × that.")
    bad = R.readme_differences(want, figs)
    assert len(bad) == 1 and "README.md" in bad[0] and "24.2 M pairs/s" in bad[0]
    p.unlink()
    assert len(R.readme_differences(want, figs)) == 1


def test_check_reads_the_committed_readmes(monkeypatch, capsys):
    assert R.main(["--check"]) == 0
    k = next(iter(R.README_FIGURES))
    monkeypatch.setitem(R.README_FIGURES, k, ["no such {gate3:hmp_mock_8M_main_paired.e2e_rate:1e-6:1} sentence"])
    capsys.readouterr()
    assert R.main(["--check"]) == 1 and "no such 24.2 sentence" in capsys.readouterr().out


def test_a_first_use_log_without_its_runs(two, capsys):
    p = two.args[-1]
    with open(p, "w") as f:
        f.write("no cache, 1  whole process 20.0 s\n")
    assert two.run(*two.args) == 2 and "first_use" in capsys.readouterr().err


def test_the_ratio_with_the_slowest_repetition_as_fast_as_the_fastest(two):
    two.run(*two.args)
    r = two.figures()["ratio.card_vs_cpu_best_unbiased"]                    # 16 threads: 1.0 0.8 1.6 s -> 1.0 0.8 0.8
    assert mmm(r)[0] == pytest.approx(20000 / 10000) and r["label"] == "derived"


def test_without_the_new_options_nothing_is_added(tree):
    tree.run()
    text = (tree.out / R.MD_NAME).read_text()
    assert "earlier session" not in text and not any(k.startswith("cold.") or "unbiased" in k for k in tree.figures())
