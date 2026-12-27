#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Energy beside a run: samples what the host can read of its power and energy, and works out joules for a window. The method, the
sources and what may be published are in docs/energy_method.md. Standard library only; it never opens the card.

  km_energy.py probe  [--source S ...]                      one reading of each source, or why there is none
  km_energy.py watch  --out DIR [--source S ...] [--pid P]  samples until SIGINT / SIGTERM, or until 90 s after process P has gone
  km_energy.py run    --out DIR [--source S ...] [--idle-s 120] [--min-s 180] [--label L] -- CMD...
                      idle, then CMD again and again until --min-s have passed (a started run is finished), then idle
  km_energy.py report --samples DIR --source S --t0 NS --t1 NS [--fragments N] [--idle NS:NS ...] [--idle-w W] [--update-s U]
  km_energy.py report --samples DIR --source S --from-run --fragments N [...]     the window and idles of `run`; N per run of CMD
                      (--runs FILE: of a file in the form of runs.json that another program wrote)
  km_energy.py changes --samples DIR --source S             how often the source's value changes, and its smallest step

Sources (default: apc gpu rapl; the other two only when named):
  apc     the UPS's load through `apcaccess`: whole percent of its nominal power, everything plugged into it
  gpu     nvidia-smi's board power, a card that takes no part in either side
  rapl    /sys/class/powercap energy counters, processors and DRAM; root-only unless the owner opens them
  dcmi    the BMC's input power, `sudo -n /usr/bin/ipmitool dcmi power reading`; the owner's permission first (energy_method.md)
  meter   a metering plug that answers Switch.GetStatus; its base URL is read from KM_ENERGY_METER_URL and never written to a file

Times are CLOCK_MONOTONIC in ns, as in km_host's --stamps (t0_ns, t1_ns) and km_session's heartbeat, so a window can be cut out of a
`watch` after a session. Files, never overwritten: samples.csv, meta.json (atomic, at the end), and for `run` runs.json and cmd.log.
samples.csv is written to a temporary directory on tmpfs while sampling and moved at the end.

`report` refuses (exit 3) a window that the samples do not cover, one with a hole over --max-gap-s, and one shorter than 120 s or
50 update intervals of the source. Exit: 0 good, 1 CMD failed, 2 usage, 3 no sound figure."""
from __future__ import annotations

import argparse
import csv
import json
import os
import re
import shutil
import signal
import statistics
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
from pathlib import Path

HEADER = ["t_ns", "utc_ns", "read_ns", "source", "key", "value"]
POWERCAP = Path("/sys/class/powercap")
DCMI = ["sudo", "-n", "/usr/bin/ipmitool", "dcmi", "power", "reading"]
MIN_WINDOW_S, MIN_UPDATES = 120.0, 50
AFTER_PID_S = 90.0
# The longest time a value was seen or is assumed to stand still. None: not known, --update-s must say it (`changes` measures it).
UPDATE_S = {"apc": 15.0, "gpu": 1.0, "rapl": 0.01, "dcmi": None, "meter": None}
PERIOD_S = {"apc": 1.0, "gpu": 1.0, "rapl": 0.5, "dcmi": 1.0, "meter": 1.0}


class Unavailable(Exception):
    """The source cannot be read here; the text says why."""


def _out(cmd, timeout=10):
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.TimeoutExpired) as e:
        raise Unavailable(f"{Path(cmd[0]).name}: {type(e).__name__}") from e
    if p.returncode:
        raise Unavailable(f"{Path(cmd[0]).name}: exit {p.returncode}")
    return p.stdout


def _find(pattern, text, what):
    m = re.search(pattern, text, re.M)
    if not m:
        raise Unavailable(f"no {what} in the answer")
    return float(m[1])


# Each reader returns {key: value}. A key ending in _w is a power in W; _j and _wh are counters that only grow.
def read_apc(text=None):
    text = _out(["apcaccess", "-u", "status"]) if text is None else text
    pct = _find(r"^LOADPCT *: *([\d.]+)", text, "LOADPCT")
    return {"load_w": pct * _find(r"^NOMPOWER *: *([\d.]+)", text, "NOMPOWER") / 100, "load_pct": pct,
            "online": float(bool(re.search(r"^STATUS *:.*\bONLINE\b", text, re.M)))}


def read_gpu(text=None):
    text = _out(["nvidia-smi", "--query-gpu=power.draw", "--format=csv,noheader,nounits"]) if text is None else text
    try:
        return {"board_w": sum(float(x) for x in text.split())}
    except ValueError as e:
        raise Unavailable("nvidia-smi gives no power") from e


def read_dcmi(text=None):
    text = _out(DCMI) if text is None else text
    return {"input_w": _find(r"Instantaneous power reading: *([\d.]+) Watts", text, "power reading")}


def read_meter(text=None):
    if text is None:
        url = os.environ.get("KM_ENERGY_METER_URL")
        if not url:
            raise Unavailable("KM_ENERGY_METER_URL is not set")
        try:
            with urllib.request.urlopen(url.rstrip("/") + "/rpc/Switch.GetStatus?id=0", timeout=5) as r:
                text = r.read().decode()
        except (OSError, ValueError) as e:      # not its text: it can hold the address
            raise Unavailable(f"the meter does not answer: {type(e).__name__}") from None
    try:
        d = json.loads(text)
        return {"input_w": float(d["apower"]), "input_wh": float(d["aenergy"]["total"])}
    except (ValueError, KeyError, TypeError) as e:
        raise Unavailable("the meter's answer has no apower and aenergy.total") from e


class Rapl:
    """Joules since the first reading, the counters' wraps taken out. The package counter wraps after 262 kJ, about 40 minutes at a
    processor's full power, so a sample every half second misses none."""

    def __init__(self, root=POWERCAP):
        self.root, self.last, self.sum = Path(root), {}, {}

    def __call__(self):
        out, total = {}, 0.0
        zones = sorted(p for p in self.root.glob("intel-rapl:*") if (p / "name").exists())
        if not zones:
            raise Unavailable("no RAPL zone")
        for z in zones:
            name = (z / "name").read_text().strip()
            if not name.startswith("package") and name != "dram":
                continue                        # core and uncore are inside the package
            try:
                v = int((z / "energy_uj").read_text())
            except PermissionError:
                raise Unavailable("energy_uj is readable by root only") from None
            top = int((z / "max_energy_range_uj").read_text())
            d = v - self.last.get(z.name, v)
            self.sum[z.name] = self.sum.get(z.name, 0) + (d if d >= 0 else d + top + 1)
            self.last[z.name] = v
            out[f"{name if name != 'dram' else 'dram-' + z.name.split(':')[1]}_j"] = self.sum[z.name] / 1e6
            total += self.sum[z.name] / 1e6
        return {**out, "total_j": total}


def readers(names):
    return {n: {"apc": read_apc, "gpu": read_gpu, "dcmi": read_dcmi, "meter": read_meter}.get(n) or Rapl() for n in names}


MAIN_KEY = {"apc": "load_w", "gpu": "board_w", "rapl": "total_j", "dcmi": "input_w", "meter": "input_wh"}


class Sampler:
    """One thread per source, so that a slow one delays no other. A failed reading leaves a hole and is counted."""

    def __init__(self, sources, out):
        self.out = Path(out)
        self.out.mkdir(parents=True, exist_ok=True)
        if any((self.out / n).exists() for n in ("samples.csv", "meta.json", "runs.json", "cmd.log")):
            raise FileExistsError(f"{self.out} holds an earlier run")
        self.tmp = Path(tempfile.mkdtemp(prefix="km_energy.", dir="/dev/shm" if os.path.isdir("/dev/shm") else None))
        self.f = open(self.tmp / "samples.csv", "w", newline="")
        self.w = csv.writer(self.f)
        self.w.writerow(HEADER)
        self.lock, self.done = threading.Lock(), threading.Event()
        self.info = {n: {"samples": 0, "failed": 0, "last_error": None} for n in sources}
        self.latest = {}
        self.threads = [threading.Thread(target=self._loop, args=(n, r), daemon=True) for n, r in sources.items()]
        self.start_ns = time.monotonic_ns()
        for t in self.threads:
            t.start()

    def _loop(self, name, read):
        period, due, info = PERIOD_S[name], time.monotonic(), self.info[name]
        while not self.done.is_set():
            a = time.monotonic_ns()
            try:
                got = read()
            except Exception as e:              # a sampler that dies would look like a window without samples, only later
                info["failed"] += 1
                info["last_error"] = str(e) if isinstance(e, Unavailable) else type(e).__name__
            else:
                b, utc = time.monotonic_ns(), time.time_ns()
                with self.lock:
                    if not self.done.is_set():
                        self.w.writerows([(a + b) // 2, utc, b - a, name, k, f"{v:.6f}"] for k, v in got.items())
                        info["samples"] += 1
                        self.latest[name] = (a + b) // 2
            due = max(due + period, time.monotonic())
            self.done.wait(max(0.0, due - time.monotonic()))

    def cover(self, timeout_s=15.0):
        """Waits until every source that gives readings has one from after this call: a window that ends now can be worked out."""
        now, t_end = time.monotonic_ns(), time.monotonic() + timeout_s
        while time.monotonic() < t_end:
            tried = all(i["samples"] or i["failed"] for i in self.info.values())
            if tried and all(self.latest.get(n, 0) > now for n, i in self.info.items() if i["samples"]):
                return
            time.sleep(0.02)

    def stop(self, **more):
        self.done.set()
        for t in self.threads:
            t.join(15)
        with self.lock:
            self.f.close()
        shutil.move(self.tmp / "samples.csv", self.out / "samples.csv")
        shutil.rmtree(self.tmp, ignore_errors=True)
        write_json(self.out / "meta.json", {"start_ns": self.start_ns, "end_ns": time.monotonic_ns(), "clock": "CLOCK_MONOTONIC",
                                            "period_s": {n: PERIOD_S[n] for n in self.info}, "sources": self.info, **more})


def write_json(path, d):
    part = Path(f"{path}.part")
    part.write_text(json.dumps(d, indent=1) + "\n")
    part.rename(path)


# ------------------------------------------------------------------------------------------------ the arithmetic

def load(path, source, key=None):
    with open(Path(path) / "samples.csv", newline="") as f:
        return sorted((int(r["t_ns"]), float(r["value"])) for r in csv.DictReader(f)
                      if r["source"] == source and r["key"] == (key or MAIN_KEY[source]))


def at(s, t):
    """The value at t, on the line between the samples around it."""
    for (a, x), (b, y) in zip(s, s[1:]):
        if a <= t <= b:
            return x if a == b else x + (y - x) * (t - a) / (b - a)
    raise ValueError("the samples do not cover the window")


def joules(s, t0, t1, key, max_gap_s=5.0):
    """Joules of [t0, t1]: the counter's difference, or the integral of the power. ValueError where the samples do not carry it."""
    if t1 <= t0:
        raise ValueError("the window is empty")
    a, b = at(s, t0), at(s, t1)
    inside = [(t, v) for t, v in s if t0 < t < t1]
    before, after = max(t for t, _ in s if t <= t0), min(t for t, _ in s if t >= t1)
    ts = [before, *(t for t, _ in inside), after]
    gap = max(y - x for x, y in zip(ts, ts[1:])) / 1e9
    if gap > max_gap_s:
        raise ValueError(f"no sample for {gap:.1f} s in the window")
    pts = [(t0, a), *inside, (t1, b)]
    if key.endswith(("_wh", "_j")):
        if any(y[1] < x[1] for x, y in zip(pts, pts[1:])):
            raise ValueError("the counter was reset in the window")
        return (b - a) * (3600 if key.endswith("_wh") else 1)
    return sum((x[1] + y[1]) / 2 * (y[0] - x[0]) / 1e9 for x, y in zip(pts, pts[1:]))


def too_short(seconds, update_s):
    need = max(MIN_WINDOW_S, MIN_UPDATES * update_s)
    return f"the window is {seconds:.1f} s; this source needs {need:.0f} s" if seconds < need else None


def changes(s):
    """How the source moves: the times between changes of its value, which bound how old a reading can be, and its smallest step."""
    t = [b[0] for a, b in zip(s, s[1:]) if a[1] != b[1]]
    steps = [abs(b[1] - a[1]) for a, b in zip(s, s[1:]) if a[1] != b[1]]
    apart = [(b - a) / 1e9 for a, b in zip(t, t[1:])]
    return {"samples": len(s), "changes": len(t), "between_changes_median_s": statistics.median(apart) if apart else None,
            "between_changes_max_s": max(apart) if apart else None, "smallest_step": min(steps) if steps else None}


def report(s, key, t0, t1, *, update_s, fragments=None, idles=(), idle_w=None, max_gap_s=5.0):
    seconds = (t1 - t0) / 1e9
    short = too_short(seconds, update_s)
    if short:
        raise ValueError(short)
    e = joules(s, t0, t1, key, max_gap_s)
    out = {"seconds": seconds, "joules": e, "mean_w": e / seconds, "edge_error_share_at_most": 2 * update_s / seconds}
    per_idle = [joules(s, a, b, key, max_gap_s) / ((b - a) / 1e9) for a, b in idles]
    if per_idle:
        out["idles_w"] = per_idle
    if idle_w is None and per_idle:
        idle_w = statistics.mean(per_idle)
    if idle_w is not None:
        out["idle_w"], out["joules_above_idle"] = idle_w, e - idle_w * seconds
    if fragments:
        out["fragments"] = fragments
        for k in ("joules", "joules_above_idle"):
            if k in out:
                out[f"{k}_per_million_fragments"] = out[k] / fragments * 1e6
    return out


# ------------------------------------------------------------------------------------------------ commands

def _stop_event():
    ev = threading.Event()
    for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
        signal.signal(sig, lambda *_: ev.set())
    return ev


def _alive(pid):
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def cmd_watch(a):
    stop = _stop_event()
    s = Sampler(readers(a.source), a.out)
    try:
        while not stop.wait(1.0):
            if a.pid and not _alive(a.pid):
                stop.wait(AFTER_PID_S)
                break
    finally:
        s.stop(kind="watch")
    return 0


def _one_run(cmd, log, stop):
    """CMD once. Its output goes to the log, each line after the time it came: Kraken 2's "processed in" line ends its own clock."""
    r = {"t0_ns": time.monotonic_ns(), "marks": []}
    p = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, start_new_session=True)

    def end():
        while p.poll() is None:
            if stop.wait(0.2):
                try:
                    os.killpg(p.pid, signal.SIGTERM)
                except ProcessLookupError:
                    pass
                return
    t = threading.Thread(target=end, daemon=True)
    t.start()
    for raw in p.stdout:
        now = time.monotonic_ns()
        line = raw.decode(errors="replace").rstrip("\n").split("\r")[-1]
        log.write(f"{now} {line}\n")
        m = re.search(r"(\d+) sequences \(.*processed in ([\d.]+)s", line)
        if m:
            r["marks"].append({"t_ns": now, "sequences": int(m[1]), "own_s": float(m[2])})
    r["rc"] = p.wait()
    r["t1_ns"] = time.monotonic_ns()
    t.join()
    return r


def cmd_run(a):
    stop, runs, idles, failed = _stop_event(), [], [], None
    s = Sampler(readers(a.source), a.out)

    def idle():
        t = time.monotonic_ns()
        if a.idle_s and not stop.wait(a.idle_s):
            idles.append([t, time.monotonic_ns()])
    try:
        s.cover()
        idle()
        with open(s.out / "cmd.log", "w") as log:
            while not stop.is_set():
                runs.append(_one_run(a.cmd, log, stop))
                if runs[-1]["rc"]:
                    failed = f"run {len(runs)} ended with {runs[-1]['rc']}"
                    break
                if (runs[-1]["t1_ns"] - runs[0]["t0_ns"]) / 1e9 >= a.min_s:
                    break
        if not failed:
            idle()
        s.cover()
    except OSError as e:
        failed = f"CMD did not start: {type(e).__name__}"
    finally:
        if stop.is_set():
            failed = failed or "stopped by a signal"
        s.stop(kind="run", label=a.label)
        write_json(s.out / "runs.json", {"label": a.label, "failed": failed, "idles": idles, "runs": runs,
                                         "t0_ns": runs[0]["t0_ns"] if runs else None, "t1_ns": runs[-1]["t1_ns"] if runs else None})
    if failed:
        print(f"km_energy: {failed}", file=sys.stderr)
        return 1
    return 0


def cmd_probe(a):
    for n, r in readers(a.source).items():
        t = time.monotonic()
        try:
            print(f"{n}: {json.dumps(r())} ({(time.monotonic() - t) * 1e3:.1f} ms)")
        except Unavailable as e:
            print(f"{n}: not available: {e}")
    return 0


def cmd_report(a):
    src = a.source[0]
    key = a.key or MAIN_KEY[src]
    update = UPDATE_S[src] if a.update_s is None else a.update_s
    try:
        if update is None:
            raise ValueError(f"how often {src} updates is not known: measure it with `changes` and give --update-s")
        t0, t1, frags, idles = a.t0, a.t1, a.fragments, [tuple(map(int, x.split(":"))) for x in a.idle]
        if a.from_run:
            d = json.loads(Path(a.runs or Path(a.samples) / "runs.json").read_text())
            if d["failed"] or not d["runs"]:
                raise ValueError(f"the run is void: {d['failed']}")
            t0, t1, idles = d["t0_ns"], d["t1_ns"], idles or d["idles"]
            frags = frags and frags * len(d["runs"])
        s = load(a.samples, src, key)
        if not s:
            raise ValueError(f"no samples of {src}/{key}")
        if src == "apc" and any(v == 0 for t, v in load(a.samples, "apc", "online") if t0 <= t <= t1):
            raise ValueError("the UPS was on battery in the window")
        out = report(s, key, t0, t1, update_s=update, fragments=frags, idles=idles, idle_w=a.idle_w, max_gap_s=a.max_gap_s)
    except ValueError as e:
        print(f"km_energy: no sound figure: {e}", file=sys.stderr)
        return 3
    print(json.dumps({"source": src, "key": key, "update_s": update, **out}, indent=1))
    return 0


def cmd_changes(a):
    print(json.dumps(changes(load(a.samples, a.source[0], a.key)), indent=1))
    return 0


def parse(argv):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="command", required=True)
    p = {n: sub.add_parser(n) for n in ("probe", "watch", "run", "report", "changes")}
    for n, q in p.items():
        q.add_argument("--source", action="append", choices=tuple(MAIN_KEY))
    for n in ("watch", "run"):
        p[n].add_argument("--out", required=True)
    p["watch"].add_argument("--pid", type=int)
    p["run"].add_argument("--idle-s", type=float, default=120)
    p["run"].add_argument("--min-s", type=float, default=180)
    p["run"].add_argument("--label", default="")
    p["run"].add_argument("cmd", nargs=argparse.REMAINDER)
    for n in ("report", "changes"):
        p[n].add_argument("--samples", required=True)
        p[n].add_argument("--key")
    q = p["report"]
    q.add_argument("--t0", type=int)
    q.add_argument("--t1", type=int)
    q.add_argument("--from-run", action="store_true")
    q.add_argument("--runs", help="with --from-run: another file of the same form as runs.json")
    q.add_argument("--fragments", type=int)
    q.add_argument("--idle", action="append", default=[], metavar="NS:NS")
    for x in ("--idle-w", "--update-s"):
        q.add_argument(x, type=float)
    q.add_argument("--max-gap-s", type=float, default=5.0)
    a = ap.parse_args(argv)
    if a.command in ("report", "changes") and len(a.source or ()) != 1:
        ap.error("exactly one --source")
    a.source = list(dict.fromkeys(a.source or ("apc", "gpu", "rapl")))
    if a.command == "run":
        a.cmd = a.cmd[1:] if a.cmd[:1] == ["--"] else a.cmd
        if not a.cmd:
            ap.error("no command after --")
    if a.command == "report" and not a.from_run and (a.t0 is None or a.t1 is None):
        ap.error("--t0 and --t1, or --from-run")
    return a


def main(argv=None):
    a = parse(argv)
    try:
        return {"probe": cmd_probe, "watch": cmd_watch, "run": cmd_run, "report": cmd_report, "changes": cmd_changes}[a.command](a)
    except FileExistsError as e:
        print(f"km_energy: refused: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
