# SPDX-License-Identifier: Apache-2.0
"""km_energy.py: the readers on canned answers, the arithmetic on windows with known energy, what is refused, and the sampler live on a
fake counter. Standard library only: python3 sw/tests/test_km_energy.py runs it without pytest."""
import json
import os
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

SW = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SW))
import km_energy as E  # noqa: E402

S = 10**9
APC = "STATUS   : ONLINE \nLOADPCT  : 45.0 Percent\nNOMPOWER : 865 Watts\n"
METER = '{"id":0,"output":true,"apower":312.4,"aenergy":{"total":12.345,"by_minute":[1,2,3]}}'


def zone(root, name, label, uj, top=1000):
    d = root / name
    d.mkdir(exist_ok=True)
    (d / "name").write_text(label + "\n")
    (d / "energy_uj").write_text(f"{uj}\n")
    (d / "max_energy_range_uj").write_text(f"{top}\n")


class Readers(unittest.TestCase):
    def test_apc(self):
        self.assertAlmostEqual(E.read_apc(APC)["load_w"], 389.25)
        self.assertEqual(E.read_apc(APC)["online"], 1)
        self.assertEqual(E.read_apc(APC.replace("ONLINE", "ONBATT"))["online"], 0)

    def test_answers_without_a_value(self):
        for f, text in ((E.read_apc, "STATUS : COMMLOST\n"), (E.read_gpu, "[N/A]\n"), (E.read_dcmi, "Get power failed"),
                        (E.read_meter, "{}"), (E.read_meter, "<html>")):
            with self.assertRaises(E.Unavailable):
                f(text)

    def test_dcmi_gpu_meter(self):
        self.assertEqual(E.read_dcmi("    Instantaneous power reading:                   224 Watts\n"), {"input_w": 224})
        self.assertAlmostEqual(E.read_gpu("10.1\n9.9\n")["board_w"], 20)
        self.assertEqual(E.read_meter(METER), {"input_w": 312.4, "input_wh": 12.345})

    def test_meter_error_hides_the_address(self):
        with mock.patch.dict(os.environ, KM_ENERGY_METER_URL="http://127.0.0.1:9"):
            with self.assertRaises(E.Unavailable) as e:
                E.read_meter()
        self.assertNotIn("127", str(e.exception))

    def test_rapl_wrap_and_zones(self):
        with tempfile.TemporaryDirectory() as t:
            t = Path(t)
            zone(t, "intel-rapl:0", "package-0", 900)
            zone(t, "intel-rapl:0:0", "dram", 10)
            zone(t, "intel-rapl:0:1", "core", 5)
            r = E.Rapl(t)
            self.assertEqual(r()["total_j"], 0)
            zone(t, "intel-rapl:0", "package-0", 100)       # 900 -> 1000 -> 0 -> 100: 201 of 0..1000
            zone(t, "intel-rapl:0:0", "dram", 30)
            zone(t, "intel-rapl:0:1", "core", 900)
            got = r()
            self.assertAlmostEqual(got["package-0_j"], 201e-6)
            self.assertAlmostEqual(got["dram-0_j"], 20e-6)
            self.assertAlmostEqual(got["total_j"], 221e-6)

    def test_rapl_not_readable(self):
        with tempfile.TemporaryDirectory() as t:
            zone(Path(t), "intel-rapl:0", "package-0", 1)
            with mock.patch.object(E.Path, "read_text", side_effect=["package-0", PermissionError()]):
                with self.assertRaisesRegex(E.Unavailable, "root"):
                    E.Rapl(t)()


class Arithmetic(unittest.TestCase):
    def step(self, idle=100, load=300, a=200, b=400, end=600):
        """1 Hz samples of a power that is `load` in [a, b)."""
        return [(t * S, load if a <= t < b else idle) for t in range(end + 1)]

    def test_power(self):
        s = self.step()
        self.assertAlmostEqual(E.joules(s, 210 * S, 390 * S, "x_w"), 180 * 300)
        self.assertAlmostEqual(E.joules(s, int(10.5 * S), int(20.25 * S), "x_w"), 975)

    def test_counter_between_samples(self):
        s = [(t * S, t * 0.05) for t in range(0, 400, 2)]             # 0.05 Wh a second = 180 W
        self.assertAlmostEqual(E.joules(s, 11 * S, 191 * S, "x_wh"), 180 * 180)
        self.assertAlmostEqual(E.joules([(t, v * 3600) for t, v in s], 11 * S, 191 * S, "x_j"), 180 * 180)

    def test_refused(self):
        s = self.step()
        hole = [x for x in s if not 250 * S < x[0] < 260 * S]
        reset = [(t * S, t if t < 300 else 0) for t in range(600)]
        for samples, t0, t1, key, why in ((s, 500, 700, "x_w", "cover"), (s, 300, 300, "x_w", "empty"), (hole, 200, 400, "x_w", "10.0 s"),
                                          (reset, 200, 400, "x_j", "reset")):
            with self.assertRaisesRegex(ValueError, why):
                E.joules(samples, t0 * S, t1 * S, key)

    def test_report(self):
        r = E.report(self.step(), "x_w", 210 * S, 390 * S, update_s=1, fragments=2_000_000, idles=[(0, 150 * S), (450 * S, 600 * S)])
        self.assertAlmostEqual(r["joules_per_million_fragments"], 27000)
        self.assertAlmostEqual(r["joules_above_idle_per_million_fragments"], 18000)
        self.assertAlmostEqual(r["idle_w"], 100)
        self.assertAlmostEqual(r["edge_error_share_at_most"], 2 / 180)
        # another idle, such as the server's without the card, takes the place of the measured one
        r = E.report(self.step(), "x_w", 210 * S, 390 * S, update_s=1, idles=[(0, 150 * S)], idle_w=60)
        self.assertAlmostEqual(r["joules_above_idle"], 240 * 180)

    def test_short_windows(self):
        for seconds, update in ((0.33, 0.01), (119, 1), (180, 15)):
            with self.assertRaisesRegex(ValueError, "needs"):
                E.report(self.step(), "x_w", 10 * S, int((10 + seconds) * S), update_s=update)

    def test_changes(self):
        r = E.changes([(t * S, t // 10) for t in range(100)])
        self.assertEqual((r["changes"], r["between_changes_max_s"], r["smallest_step"]), (9, 10, 1))


class Live(unittest.TestCase):
    """The program itself, with `nvidia-smi` on PATH replaced by a constant 50 W."""

    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.d = Path(t.name)
        f = self.d / "nvidia-smi"
        f.write_text("#!/bin/sh\necho 50.0\n")
        f.chmod(0o755)
        self.env = {**os.environ, "PATH": f"{self.d}:{os.environ['PATH']}"}

    def tool(self, *a, **kw):
        return subprocess.run([sys.executable, "-I", str(SW / "km_energy.py"), *map(str, a)], env=self.env, capture_output=True, text=True, **kw)

    def test_run_repeats_and_marks(self):
        out = self.d / "o"
        r = self.tool("run", "--out", out, "--source", "gpu", "--idle-s", 1.2, "--min-s", 1, "--", "sh", "-c",
                      "sleep 0.4; echo '8000 sequences (1.6 Mbp) processed in 0.300s (1 Kseq/m, 1 Mbp/m).' >&2")
        self.assertEqual(r.returncode, 0, r.stderr)
        d = json.loads((out / "runs.json").read_text())
        self.assertGreaterEqual(len(d["runs"]), 2)
        self.assertGreaterEqual(d["t1_ns"] - d["t0_ns"], S)
        self.assertEqual(d["runs"][0]["marks"][0]["own_s"], 0.3)
        self.assertEqual(len(d["idles"]), 2)
        s = E.load(out, "gpu")
        for a, b in d["idles"]:                                       # samples on both sides of each idle, the last one too
            self.assertAlmostEqual(E.joules(s, a, b, "x_w") / ((b - a) / 1e9), 50)
        self.assertAlmostEqual(E.joules(s, d["t0_ns"], d["t1_ns"], "x_w") / ((d["t1_ns"] - d["t0_ns"]) / 1e9), 50)
        r = self.tool("report", "--samples", out, "--source", "gpu", "--from-run", "--fragments", 8000)
        self.assertEqual(r.returncode, 3)                             # a second is too short
        self.assertIn("needs 120 s", r.stderr)
        r = self.tool("run", "--out", out, "--source", "gpu", "--", "true")
        self.assertEqual(r.returncode, 2)                             # never overwritten

    def test_report_from_another_programs_runs(self):
        out = self.d / "o"
        out.mkdir()
        with open(out / "samples.csv", "w") as f:
            f.write(",".join(E.HEADER) + "\n" + "".join(f"{t * S},0,0,gpu,board_w,{300 if 200 <= t < 400 else 100}\n" for t in range(601)))
        j = self.d / "loop.json"
        j.write_text(json.dumps({"failed": None, "idles": [[0, 150 * S]], "runs": [{}, {}, {}], "t0_ns": 210 * S, "t1_ns": 390 * S}))
        r = self.tool("report", "--samples", out, "--source", "gpu", "--from-run", "--runs", j, "--fragments", 1_000_000)
        d = json.loads(r.stdout)
        self.assertAlmostEqual(d["joules_per_million_fragments"], 18000)
        self.assertAlmostEqual(d["joules_above_idle_per_million_fragments"], 12000)

    def test_failed_command_is_void(self):
        out = self.d / "o"
        r = self.tool("run", "--out", out, "--source", "gpu", "--idle-s", 0, "--min-s", 9, "--", "false")
        self.assertEqual(r.returncode, 1)
        r = self.tool("report", "--samples", out, "--source", "gpu", "--from-run")
        self.assertEqual((r.returncode, "void" in r.stderr), (3, True))

    def test_watch_ends_on_a_signal_and_keeps_its_samples(self):
        out = self.d / "o"
        p = subprocess.Popen([sys.executable, "-I", str(SW / "km_energy.py"), "watch", "--out", str(out), "--source", "gpu"], env=self.env)
        time.sleep(2.5)
        p.send_signal(signal.SIGTERM)
        self.assertEqual(p.wait(20), 0)
        self.assertGreaterEqual(len(E.load(out, "gpu")), 2)
        self.assertEqual(json.loads((out / "meta.json").read_text())["sources"]["gpu"]["failed"], 0)

    def test_sources_that_need_a_permission_are_not_default(self):
        self.assertEqual(E.parse(["probe"]).source, ["apc", "gpu", "rapl"])


if __name__ == "__main__":
    unittest.main()
