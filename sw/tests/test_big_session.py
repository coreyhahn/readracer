# SPDX-License-Identifier: Apache-2.0
"""sw/big/session.sh from end to end with stand-ins for everything it calls, and a failure or a signal at every step. No card and no real pause: the
script runs as a copy in a tree of its own under a HOME of its own, which is where it looks for agentctl and cardctl; its clock is a file that `sleep`
moves on. Every stand-in writes one line to `events`, with the state of the host's agent jobs at that moment."""
import os
import re
import shutil
import signal
import subprocess
import time
from pathlib import Path

import pytest

CORE = Path(__file__).resolve().parents[2]
SCRIPT = (CORE / "sw" / "big" / "session.sh").read_text()
S, OLD = (re.search(rf"\b{k}=([0-9a-f]{{64}})", SCRIPT)[1] for k in ("S", "OLD_SHA"))

COMMON = r"""#!/bin/bash
R=@ROOT@
st() { cat $R/state; }
ev() { echo "$* | $(st | cut -d' ' -f1)" >> $R/events; }
hit() {   # the step's name: fail, or send a signal to the script, once it is reached
    [ "$1" = "${AT:-}" ] || return 0
    case $DO in
    fail) echo "injected at $1"; exit 1;;
    KILL|TERM|INT|HUP) kill -$DO "$(cat $R/pid)"; [ $DO = KILL ] && exit 0
        trap 'ev "child-TERM"; exit 143' TERM; for i in $(seq 100); do /usr/bin/sleep 0.1; done; ev "child-NOT-STOPPED";;
    repause) echo "PAUSED since later by owner" > $R/state;;
    resume) echo running > $R/state;;
    esac
}
"""
STUBS = {
    "lab/agentctl": r"""
case $1 in
status) echo "labhost: $(st)"
    [ "$(st)" = running ] && [ ! -e $R/stuck ] && w=active || w=frozen
    echo "  agents.slice           $w   3 processes  100 MiB"; echo "      agents-x.slice/run-a.scope python"
    for i in $(seq 300); do echo "      agents-x.slice/run-a$i.scope python"; done
    if [ -e $R/outside ]; then echo "  outside the agent slices, over 50 % of a thread averaged over their life (pid, %cpu, command):"; echo "      77 99.0  python other_project.py"; fi;;
pause) ev pause; [ "$AT" = pause-first ] && hit pause-first; echo "PAUSED since now by user" > $R/state; hit pause;;
resume) ev resume; if [ "$AT" = resume ] && [ ! -e $R/once ]; then touch $R/once $R/stuck; echo running > $R/state; exit 1; fi; rm -f $R/stuck; echo running > $R/state;;
esac""",
    "lab/cardctl": r"""
case $1 in
status) [ "$2" = desk ] && { cat $R/desk; [ ! -e $R/desk_once ] || { rm $R/desk_once; echo '  lock       free' > $R/desk; }; exit 0; }; cat $R/card;;
checkout) ev checkout; hit checkout;;
renew) [ -e $R/lost ] && { echo no checkout; exit 4; }; exit 0;;
release) ev release; hit release;;
exec) c="$*"
    case $c in *"km_session.py vectors"*) n=vectors;; *"km_session.py measure"*) n=measure;; *program_fpga*) n=restore;;
        *first_run.py*) n=${c##*first_run/}; n=${n%%.json*};; esac
    ev "$n"; hit $n
    [ $n = restore ] && printf 'PROGRAM_OK: x\nrescan OK: y\n'; [ $n = badrestore ]; exit 0;;
esac""",
    "bin/sleep": r"""
(flock 8; t=$(cat $R/clock); echo $((t + ${1%.*})) > $R/clock.new; mv $R/clock.new $R/clock) 8> $R/clock.lock; exec /usr/bin/sleep 0.02""",
    "bin/date": r"""
case "$*" in *@*) exec /usr/bin/date "$@";; esac; exec /usr/bin/date -d "@$(cat $R/clock)" "$@" """,
    "bin/awk": r"""
case "$*" in *MemAvailable*) cat $R/mem;; */proc/loadavg*) exit 0;; *) exec /usr/bin/awk "$@";; esac""",
    "bin/grep": r"""
case "$*" in *"/proc/self/cgroup"*) exit 1;; esac; exec /usr/bin/grep "$@" """,
    "bin/df": "\necho Avail; echo 250",
    "bin/hostname": "\necho labhost",
    "bin/git": "\nexit 0",
    "bin/make": "\nexit 0",
    "bin/sha256sum": f"\ncase $1 in *kmer.bit) echo {S} $1;; *) echo {OLD} $1;; esac",
    "kmer/sw/cpu_baseline.sh": r"""
[ "$1" = --parse-agentctl-status ] && exec bash @CORE@/sw/cpu_baseline.sh "$@"
d=${!#}; n=${d##*_}; ev "stage-$n"; hit stage-$n; mkdir -p $d; mkdir $SHMX/km_cpu_baseline.x; trap 'rm -rf $SHMX/km_cpu_baseline.x' EXIT; trap 'exit 130' TERM
printf 'a\nb\n' > $d/read_cuts.sha256; /usr/bin/sleep 0.3; ev "kraken-$n"; hit kraken-$n; exit 0""",
}


class Lab:
    def __init__(self, root):
        self.root, self.core = root, root / "fpga" / "opus_kernels" / "cores" / "kmer"
        self.shm, self.lab = root / "shm", root / "home" / "lab" / "scripts"
        where = {"lab": self.lab, "bin": root / "home" / ".local" / "bin", "kmer": self.core}
        for name, text in STUBS.items():
            k, rest = name.split("/", 1)
            p = where[k] / rest
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text((COMMON + text + "\n").replace("@ROOT@", str(root)).replace("@CORE@", str(CORE)))
            p.chmod(0o755)
        self.shm.mkdir()
        d = self.core / "data"
        old = re.search(r"OLD=\$FPGA/(\S+)", SCRIPT)[1]
        for p in (*(d / f"reads/cotija/cotija_{n}_{m}.fastq" for n in (133229485, 16000000) for m in (1, 2)),
                  *(d / "expect/cotija_full_main_paired" / x for x in ("counts.json", "calls.bin", "trace.bin", "trace_off.npy", "chan_mask.npy")),
                  *(d / f"index_main/db/{x}.k2d" for x in ("hash", "opts", "taxo")), self.core / "synth/out_build002_r_Explore/kmer.bit",
                  self.core / ".venv-labhost/bin/python", root / "fpga" / old):
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text("x")
        self.script = self.core / "sw" / "big" / "session.sh"
        self.script.parent.mkdir()
        shutil.copy(CORE / "sw" / "big" / "session.sh", self.script)
        for k, v in {"state": "running", "clock": "1798000000", "mem": "340", "events": "",
                     "desk": "desk card (CARD1): CHECKED OUT\n  job        labhost pid 7: gone (old)\n  lock       free (stale text of a holder that is gone: x)",
                     "card": "PCIe card (CARD0): FREE\n  last       released by kmer"}.items():
            self.put(k, v)
        self.env = {"HOME": str(root / "home"), "PATH": "/usr/bin:/bin", "KM_BIG_TEST_ONLY_SHM_ROOT": str(self.shm), "SHMX": str(self.shm),
                    "KM_SESSION_LINK": "https://x", "KM_SAMPLE_RUN": "day"}

    def put(self, name, text):
        (self.root / name).write_text(text + "\n")

    def go(self, *args, at="", do="fail", **env):
        with open(self.root / "out", "a") as f:
            p = subprocess.Popen(["bash", "-c", f'echo $$ > {self.root}/pid; exec bash {self.script} "$@"', "x", *args], stdout=f, stderr=f,
                                 env={**self.env, "AT": at, "DO": do, **env}, stdin=subprocess.DEVNULL, start_new_session=True)
        try:
            rc = p.wait(90)
        except subprocess.TimeoutExpired:
            os.killpg(p.pid, signal.SIGKILL)
            raise
        return rc, (self.root / "out").read_text(), self.events()

    def events(self):
        return [tuple(x.split(" | ")) for x in (self.root / "events").read_text().splitlines() if x]

    def state(self):
        return (self.root / "state").read_text().strip()

    def clean(self):
        return [p.name for p in self.shm.iterdir()] == ["km_big.lock"] and not (self.core / ".scratch/big/session/paused").exists()


@pytest.fixture
def lab(tmp_path):
    return Lab(tmp_path)


OK = ("run", "--owner-ok", "yes")
BEFORE = ["checkout", "vectors", "stage-cotija"]
QUIET = ["kraken-cotija", "stage-16M", "kraken-16M", "measure", "first_1", "first_2", "first_3", "first_columns_1_to_5", "later"]
AFTER = ["restore", "release"]


def names(ev):
    return [e[0] for e in ev]


def test_the_order(lab):
    rc, out, ev = lab.go(*OK)
    assert rc == 0, out
    assert names(ev) == [*BEFORE, "pause", *QUIET, "resume", *AFTER]
    assert all(s == ("PAUSED" if n in (*QUIET, "resume") else "running") for n, s in ev)
    assert lab.state() == "running" and lab.clean() and "SESSION DONE" in out


def test_normal_priority_is_the_same_for_both_sides(lab):
    r = lambda *a: subprocess.run(["bash", str(lab.script), "plan", "--disk", *a], env=lab.env, capture_output=True, text=True).stdout
    for text, nice, load in ((r(), "19", "4.0"), (r("--normal-priority"), "0", "8.0")):
        assert set(re.findall(r"nice -n (\d+)", text)) == {nice} and len(re.findall(r"nice -n", text)) >= 11
        assert set(re.findall(r"--quiet-load (\S+)", text)) == {load} and len(re.findall(r"--quiet-load", text)) == 9
    rc, out, ev = lab.go(*OK, "--normal-priority")
    if os.nice(0):                      # this test itself at low priority (agentctl, nice 19): the session must refuse, and touch nothing
        assert rc == 2 and "--normal-priority from a shell at nice" in out and not {"pause", "resume"} & set(names(ev))
        return
    assert rc == 0 and names(ev) == [*BEFORE, "pause", *QUIET, "resume", *AFTER] and (lab.core / "evidence/gate3/sample/day/services.txt").is_file()


def test_disk(lab):
    rc, out, ev = lab.go(*OK, "--disk")
    assert "disk_first" in names(ev) and names(ev).count("resume") == 1 and lab.state() == "running"
    assert rc == 1 and "Kraken 2 from disk" in out and "restore" not in names(ev)       # there is no oracle.sh here


@pytest.mark.parametrize("step", [*BEFORE, "pause", *QUIET])
def test_a_failure_ends_it_with_the_jobs_running_and_the_card_left_alone(lab, step):
    rc, out, ev = lab.go(*OK, at=step)
    n = names(ev)
    assert rc == 1 and "STOPPED" in out and lab.state() == "running" and lab.clean(), out
    assert n[-2:] == [step, "resume"] if "pause" in n else n[-1] == step      # nothing on the card after it, no second try
    assert n.count("resume") == n.count("pause") and not {"restore", "release"} & set(n)
    assert ("The card was not touched" in out) == (step == "checkout")


@pytest.mark.parametrize("step", ["restore", "release"])
def test_a_failed_restore_comes_after_the_resume(lab, step):
    rc, out, ev = lab.go(*OK, at=step)
    assert rc == 1 and names(ev)[-1] == step and names(ev).count("resume") == 1 and lab.state() == "running"
    if step == "restore":
        assert "NOT back" in out and "release" not in names(ev)
        lab.put("clock", "1798009999")       # another second, another log
        rc, out, ev = lab.go("restore")
        assert rc == 0 and names(ev)[-2:] == AFTER
        assert len(list((lab.core / "evidence/gate3/sample/day").glob("restore_*.log"))) == 2      # the first log is evidence too


@pytest.mark.parametrize("sig", ["TERM", "INT"])
@pytest.mark.parametrize("step", ["vectors", "kraken-cotija", "measure", "first_2"])
def test_a_signal_reaches_the_child_and_resumes_at_once(lab, step, sig):
    rc, out, ev = lab.go(*OK, at=step, do=sig)
    n = names(ev)
    assert rc == 130 and lab.state() == "running" and lab.clean() and "child-NOT-STOPPED" not in n, out
    assert "child-TERM" in n and n.count("resume") == n.count("pause")
    if "pause" in n:
        assert n.index("resume") < n.index("child-TERM")


@pytest.mark.parametrize("step", ["pause", "kraken-cotija", "measure", "first_2"])
def test_killed_outright_the_watchdog_resumes(lab, step):
    rc, out, ev = lab.go(*OK, at=step, do="KILL")
    assert rc == -signal.SIGKILL
    t = time.monotonic() + 30
    while lab.state() != "running" and time.monotonic() < t:
        time.sleep(0.1)
    assert lab.state() == "running" and names(lab.events()).count("resume") == 1
    assert "is gone" in (lab.core / ".scratch/big/session/watchdog.log").read_text()


def test_the_pause_has_an_end(lab):
    """A child that never ends: the watchdog resumes after --max-pause."""
    lab.env["AT"], stub = "", lab.lab / "cardctl"
    stub.write_text(stub.read_text().replace('ev "$n"; hit $n', 'ev "$n"; [ $n = measure ] && while [ "$(st)" != running ]; do /usr/bin/sleep 0.1; done'))
    rc, out, ev = lab.go(*OK, "--max-pause", "20")
    assert rc == 1 and "the pause has ended" in out and names(ev)[-2:] == ["measure", "resume"] and lab.state() == "running" and lab.clean()


def test_a_failed_resume_is_repeated(lab):
    """agentctl takes its note of the pause away even when a slice did not thaw: the host then says "running" with a frozen slice."""
    rc, out, ev = lab.go(*OK, at="resume")
    assert rc == 0 and names(ev).count("resume") == 2 and lab.state() == "running" and not (lab.root / "stuck").exists()


def test_a_pause_of_somebody_else_is_not_ended(lab):
    lab.put("state", "PAUSED since yesterday by owner")
    rc, out, ev = lab.go(*OK)
    assert rc == 2 and ev == [] and lab.state().startswith("PAUSED since yesterday")
    lab.put("state", "running")
    rc, out, ev = lab.go(*OK, at="first_1", do="repause")         # he pauses for himself while the session runs
    assert rc == 0 and "resume" not in names(ev) and lab.state() == "PAUSED since later by owner" and "NOT RESUMED" in out


def test_he_resumes_in_mid_session(lab):
    rc, out, ev = lab.go(*OK, at="first_1", do="resume")
    assert rc == 1 and "the pause has ended" in out and names(ev)[-1] == "first_1" and lab.clean()


def test_without_his_word_it_waits_and_never_touches_the_pause(lab):
    p = subprocess.Popen(["bash", "-c", f"until grep -q 'NEEDS THE PAUSE' {lab.root}/out 2>/dev/null; do /usr/bin/sleep 0.1; done; /usr/bin/sleep 1; "
                          f"echo 'PAUSED since then by owner' > {lab.root}/state"])
    rc, out, ev = lab.go("run")
    p.wait()
    assert rc == 0 and not {"pause", "resume"} & set(names(ev)) and "CAN END NOW" in out and lab.state().startswith("PAUSED"), out
    assert all(s == "PAUSED" for n, s in ev if n in QUIET)          # Kraken 2 did not start before it, however long he took


def test_a_process_that_no_pause_stops(lab):
    lab.put("outside", "")
    rc, out, ev = lab.go(*OK)
    assert rc == 1 and "other_project.py" in out and names(ev) == BEFORE and lab.clean()
    shutil.rmtree(lab.core / "evidence")
    (lab.root / "events").write_text("")
    rc, out, ev = lab.go(*OK, "--provisional-ok")
    assert rc == 0 and names(ev)[-1] == "release"


@pytest.mark.parametrize("desk", ["  lock       HELD now: pid=5 host=labhost", "  job        labhost pid 7: alive (load)\n  lock       free",
                                  "  job        other pid 7: unknown (gone soon)\n  lock       free", "cardctl: broken"])
def test_no_pause_while_the_desk_card_is_used(lab, desk):
    lab.put("desk", desk)
    rc, out, ev = lab.go(*OK)
    assert rc == 1 and "Nothing was paused" in out and names(ev) == BEFORE and lab.state() == "running" and lab.clean()


def test_it_waits_for_the_desk_card(lab):
    lab.put("desk", "  lock       HELD now: pid=5 host=labhost")
    lab.put("desk_once", "")
    rc, out, ev = lab.go(*OK)
    assert rc == 0 and "waiting: the desk card" in out and names(ev) == [*BEFORE, "pause", *QUIET, "resume", *AFTER]


def test_too_little_memory_stops_it(lab):
    lab.put("mem", "292")
    assert lab.go(*OK)[0] == 1 and lab.events() == []
    lab.put("mem", "340")
    stub = lab.lab / "cardctl"
    stub.write_text(stub.read_text().replace('ev "$n"; hit $n', 'ev "$n"; [ $n = measure ] && echo 200 > $R/mem'))
    rc, out, ev = lab.go(*OK)
    assert rc == 1 and "200 GB of memory available" in out and names(ev)[-2:] == ["measure", "resume"]


@pytest.mark.parametrize("what", ["card", "shm", "evidence", "evidence_16M"])
def test_check_refuses(lab, what):
    if what == "card":
        lab.put("card", "PCIe card (CARD0): checked out to other\n  last released by kmer, then FREE")
    elif what == "shm":
        (lab.shm / "km_session.abc").mkdir()
    else:
        (lab.core / {"evidence": "evidence/gate3/sample/day", "evidence_16M": "evidence/gate3/cpu_baseline/day_cotija_16M"}[what]).mkdir(parents=True)
    assert lab.go("check")[0] == 1
    assert lab.go(*OK)[0] == 1 and lab.events() == []


def test_one_at_a_time_and_a_lost_checkout(lab):
    subprocess.run(["flock", "-n", str(lab.shm / "km_big.lock"), "bash", "-c", "true"], check=True)
    p = subprocess.Popen(["flock", "-n", str(lab.shm / "km_big.lock"), "/usr/bin/sleep", "3"])
    time.sleep(0.5)
    assert lab.go("restore")[0] == 2 and lab.go(*OK)[0] == 2 and lab.events() == []
    p.wait()
    lab.put("lost", "")
    rc, out, ev = lab.go("restore")
    assert rc == 1 and "nothing programmed" in out and ev == []
