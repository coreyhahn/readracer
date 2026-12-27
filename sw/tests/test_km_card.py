# SPDX-License-Identifier: Apache-2.0
# Provenance: the DMA-on-a-file and program_fpga.sh tests are derived 2026-12-21 from
#   cores/hbm_sweep/ref/tests/test_hs_card_fake.py of this repository; the rest is new.
"""The device layer sw/km_card.py on the register-level double sw/km_fake_card.py. No board, no lock file (conftest)."""
import ctypes
import hashlib
import io
import mmap
import os
import re
import signal
import struct
import subprocess
import sys
import threading
import time
import tokenize
from pathlib import Path

import numpy as np
import pytest

import km_card as K
import km_load
from km_fake_card import FakeProtocolError, KmFakeCard

CORE = Path(__file__).resolve().parents[2]
VECTORS = CORE / "tb" / "vectors"
SETS = [("synth", "db"), ("edge", "db_tiny"), ("edge", "db_capped"), ("layout", "db"), ("paired", "db"), ("real", "db")]


def loaded(set_name="synth", db="db", **kw):
    fake = KmFakeCard(**kw)
    km_load.load_sparse(fake, VECTORS / set_name / db)
    return fake


def batch_of(cases, trace):
    """(packed input, expected record stream) of cases sent as one batch."""
    packed, want = [], []
    for i, c in enumerate(cases):
        packed.append(bytes.fromhex(c["fragment_hex"]))
        if trace:
            want += [bytes.fromhex(t) for t in c["expected"]["trace_hex"]]
        want.append(i.to_bytes(4, "little") + bytes.fromhex(c["expected"]["call_hex"])[4:])
    return b"".join(packed), b"".join(want)


# ------------------------------------------------------------------------------------------------ the maps

def pkg_params(path, prefix):
    """{name: value} of the package's localparams with the prefix that hold one literal number."""
    text = re.sub(r"//.*", "", path.read_text())
    pat = rf"\b({prefix}\w+)\s*=\s*(?:\d+'(h|d))?([0-9A-Fa-f_]+)\s*(?=[,;])"
    return {n: int(v.replace("_", ""), 16 if b == "h" else 10) for n, b, v in re.findall(pat, text)}


def ours(prefix):
    return {n: v for n, v in vars(K).items() if n.startswith(prefix) and isinstance(v, int)}


GATE2_CSRS = {"CSR_CALIB", "CSR_AR_STALL0", "CSR_INFLIGHT0"}     # rtl.md 2.3, added to km_pkg by Gate 2 Task 2


GATE2_ST = {"ST_AB_ST", "ST_ABORT_TAIL", "ST_CALIB_ERR"}


def test_csr_map_matches_rtl():
    path = CORE / "rtl" / "km_pkg.sv"
    rtl, host = pkg_params(path, "CSR_"), ours("CSR_")
    assert len(rtl) >= 37
    missing = set(host) - set(rtl)
    assert missing in (set(), GATE2_CSRS), "km_card names a CSR that km_pkg does not have"
    assert {n: host.get(n) for n in rtl} == rtl
    st, host_st = pkg_params(path, "ST_"), ours("ST_")
    assert len(st) >= 8 and set(host_st) - set(st) in (set(), GATE2_ST), "km_card names a STATUS bit that km_pkg has not"
    assert {n: host_st.get(n) for n in st} == st, "a STATUS bit of km_pkg is missing or different in km_card"
    assert {f"ST_{n}": v for n, v in K.STATUS_BITS.items()} == {n: v for n, v in host_st.items() if n != "ST_AB_ST"}
    assert set(K.STATUS_ERRORS) == {n for n in K.STATUS_BITS if n.endswith("_ERR")}
    assert re.search(r"KM_MAGIC\s*=\s*32'h4B4D_0001", path.read_text()) and K.KM_MAGIC == 0x4B4D0001


def test_kbuf_map_matches_rtl():
    path = CORE / "rtl" / "km_buf_pkg.sv"
    if not path.is_file():
        pytest.skip("rtl/km_buf_pkg.sv is not there yet (Gate 2 Task 3); test_maps_match_rtl_md covers the contract")
    rtl, host = pkg_params(path, "KB_"), ours("KB_")
    assert {n: rtl.get(n) for n in host} == host
    assert {n for n in rtl if n not in host and not n.startswith("KB_ST_")} == {"KB_ID_VALUE", "KB_UNMAPPED", "KB_QDEPTH"}
    assert (rtl["KB_ID_VALUE"], rtl["KB_UNMAPPED"]) == (K.KBUF_ID_VALUE, K.CSR_UNMAPPED)
    st = {n[len("KB_ST_"):]: v for n, v in rtl.items() if n.startswith("KB_ST_")}
    assert st in ({}, K.KBUF_STATUS_BITS)


def test_maps_match_rtl_md():
    text = (CORE / "docs" / "rtl.md").read_text()
    kb = {m[1]: int(m[0], 16) for m in re.findall(r"^\| 0x([0-9A-F]{3}) \| `(KB_\w+)` \|", text, re.M)}
    assert kb == ours("KB_")
    for name in GATE2_CSRS:
        m = re.search(rf"^\| 0x([0-9A-F]{{4}})[^|]*\| [^|]*`{name}`", text, re.M)
        assert m and int(m[1], 16) == getattr(K, name), name
    assert K.IN_BEATS * K.BEAT == 2 << 20 and K.OUT_BEATS * K.BEAT == 1 << 20
    assert (K.KBUF_ID_VALUE, K.KBUF_BAR, K.KBUF_MEM, K.OUT_RING - K.IN_RING) == (0x4B420001, 0x10000, 1 << 34, 0x200000)


# ------------------------------------------------------------------------------------------------ the XDMA rules

BANNED = re.compile(r"p?(read|write)v2?|aio(_\w+)?|(lib)?(io_)?uring(_\w+)?|libaio")


def py_words(path):
    """Names, and (outside the tests) whole-string literals: a comment or docstring that states the rule is fine."""
    for t in tokenize.generate_tokens(io.StringIO(path.read_text()).readline):
        if t.type == tokenize.NAME:
            yield t.string
        elif t.type == tokenize.STRING and "tests" not in path.parts:
            yield t.string.strip("\"'")


def other_words(path):
    text = path.read_text(errors="replace")
    text = re.sub(r"#(?!\s*include).*", "", text) if path.suffix in (".sh", "") else \
        re.sub(r"/\*.*?\*/|//[^\n]*", "", text, flags=re.S)
    return re.findall(r"\w+", text)


def test_no_vectored_io():
    files = [p for p in (CORE / "sw").rglob("*") if p.is_file() and
             (p.suffix in (".py", ".sh", ".c", ".cc", ".cpp", ".h", ".hh", ".hpp") or p.name == "Makefile")]
    assert {"km_card.py", "km_load.py"} <= {p.name for p in files}
    bad = [(str(p.relative_to(CORE)), w) for p in files for w in (py_words(p) if p.suffix == ".py" else other_words(p))
           if BANNED.fullmatch(w)]
    assert not bad
    for w in ("preadv", "pwritev2", "readv", "io_uring_setup", "libaio", "aio_read"):
        assert BANNED.fullmatch(w)
    for w in ("pread", "pwrite", "read", "write"):
        assert not BANNED.fullmatch(w)


def test_no_dma_before_calib():
    fake = KmFakeCard(calib=0x7)
    for f in (lambda: fake.dma_w(0, bytes(64)), lambda: fake.dma_r(0, 64), lambda: fake.dma_w(K.IN_RING, bytes(32))):
        with pytest.raises(K.NotCalibrated, match="CALIB reads 0x7"):
            f()
    with pytest.raises(K.CardError, match="CALIB"):
        km_load.load_sparse(fake, VECTORS / "edge" / "db_tiny")
    assert not [e for e in fake.log if e[0].startswith("dma")], "DMA reached the card"
    assert fake.wait_calib(0.5) == 0x7
    fake.calib(0xF)
    assert fake.wait_calib(0.5) == 0xF
    fake.dma_w(0, bytes(64))
    assert fake.dma_r(0, 64) == bytes(64)
    # the double has its own check, behind the gate
    with pytest.raises(FakeProtocolError, match="CALIB"):
        KmFakeCard()._dma_w(0, bytes(64))
    with pytest.raises(ValueError, match="whole 32 B"):
        fake.dma_w(8, bytes(32))


def file_card(path):
    """A KmCard whose three devices are one plain file, opened as the devices are; no lock, CALIB reads 0xF."""
    for s in ("_user", "_h2c_0", "_c2h_0"):
        if not os.path.lexists(f"{path}{s}"):
            os.symlink(path, f"{path}{s}")
    card = K.KmCard.__new__(K.KmCard)                   # no __init__
    card.dev, card.u, card.h2c, card.c2h, card._bounce, card.lock = str(path), None, None, None, None, None
    card._open()
    card.rd = lambda addr: 0xF
    return card


def test_real_card_dma_on_a_file(tmp_path, monkeypatch):
    """KmCard's DMA on a plain file: 16 MiB per call, both directions through the page-aligned buffer (the engine writes
    C2H data where the buffer starts; os.pread would allocate its own, 16 B aligned), short transfers are errors."""
    f = tmp_path / "ddr.bin"
    f.write_bytes(b"")
    card = file_card(f)
    base = ctypes.addressof(ctypes.c_char.from_buffer(card._bounce))
    assert base % mmap.PAGESIZE == 0
    writes, reads, pwrite, pread, lpread = [], [], os.pwrite, os.pread, getattr(K, "_libc_pread", None)

    def pw(fd, buf, off):
        assert memoryview(buf).obj is card._bounce, "the H2C source is not the bounce buffer"
        writes.append(len(buf))
        return pwrite(fd, buf, off)

    def pr(fd, n, off):
        assert fd != card.c2h, "C2H into a buffer that os.pread allocated"
        return pread(fd, n, off)

    def lpr(fd, addr, n, off):
        assert (fd, addr) == (card.c2h, base), "C2H not into the page-aligned buffer"
        reads.append(n)
        return lpread(fd, addr, n, off)
    monkeypatch.setattr(os, "pwrite", pw)
    monkeypatch.setattr(os, "pread", pr)
    monkeypatch.setattr(K, "_libc_pread", lpr, raising=False)
    data = np.random.default_rng(5).integers(0, 256, (32 << 20) + 8192, dtype=np.uint8).tobytes()
    g = K.ddr4_addr(1, 64)
    card.dma_w(g, data)
    assert card.dma_r(g, len(data)) == data
    assert writes == reads == [16 << 20, 16 << 20, 8192]
    with pytest.raises(K.DeviceError, match="C2H DMA .*short transfer, 0 of 4096") as e:
        card.dma_r(K.ddr4_addr(3), 4096)                                   # past the file's end
    assert e.value.errno is None
    monkeypatch.setattr(os, "pwrite", lambda fd, buf, off: 4096)
    with pytest.raises(K.DeviceError, match="H2C DMA .*short transfer, 4096 of 8192"):
        card.dma_w(0, bytes(8192))
    card.close()
    assert card.u is card.h2c is card.c2h is card._bounce is None


@pytest.mark.parametrize("err,text", [(5, "errno 5"), (512, "errno 512 .*timed out")])
def test_device_errors_are_card_errors(tmp_path, monkeypatch, err, text):
    """The driver's OSError (EIO; 512, the ERESTARTSYS it leaks on a timeout) never escapes as an OSError."""
    f = tmp_path / "ddr.bin"
    f.write_bytes(bytes(8192))
    card = file_card(f)

    def fails(*a):
        raise OSError(err, os.strerror(err))
    monkeypatch.setattr(os, "pwrite", fails)
    with pytest.raises(K.CardError, match=f"H2C DMA at 0x40, 64 bytes: {text}") as e:
        card.dma_w(64, bytes(64))
    assert e.value.errno == err
    with pytest.raises(K.CardError, match=f"CSR write at 0x8: {text}"):
        card.wr(K.CSR_SCRATCH, 1)
    os.close(card.c2h)
    card.c2h = os.open(f, os.O_WRONLY)                  # a read the kernel itself refuses: EBADF through ctypes' errno
    with pytest.raises(K.CardError, match="C2H DMA at 0x0, 64 bytes: errno 9") as e:
        card.dma_r(0, 64)
    assert e.value.errno == 9
    del card.rd
    os.close(card.u)
    card.u = os.open(f, os.O_WRONLY)
    with pytest.raises(K.CardError, match="CSR read at 0x0: errno 9"):
        card.rd(0)
    card.close()


def test_failed_open_leaks_nothing(tmp_path, monkeypatch):
    f = tmp_path / "ddr.bin"
    f.write_bytes(b"")
    for s in ("_user", "_h2c_0", "_c2h_0"):
        os.symlink(f, f"{f}{s}")
    real, opened = os.open, []

    def rec(path, *a, **kw):
        if str(path).endswith("_c2h_0"):
            raise OSError(16, "busy")
        opened.append(real(path, *a, **kw))
        return opened[-1]
    monkeypatch.setattr(os, "open", rec)
    monkeypatch.setattr(K.KmCard, "_take_lock", lambda self: RecLock())
    monkeypatch.setenv("CARDCTL_CARD", "pcie")
    monkeypatch.setenv("CARDCTL_PROJECT", "kmer")
    with pytest.raises(K.CardError, match="open .*_c2h_0: errno 16"):
        K.KmCard(dev=str(f))
    assert len(opened) == 2
    for fd in opened:
        with pytest.raises(OSError):
            os.fstat(fd)


# ------------------------------------------------------------------------------------------------ signals

@pytest.mark.parametrize("sig", [signal.SIGINT, signal.SIGTERM, signal.SIGHUP], ids=lambda s: s.name)
@pytest.mark.parametrize("way", ["w", "r"])
def test_signal_waits_for_the_dma_call(sig, way):
    """A signal during a device call is acted on after the call has returned, and before the next one starts."""
    fake, events, chunk = KmFakeCard(), [], 16 << 20
    fake.wait_calib()

    class Stop(Exception):
        pass

    def handler(_n, _f):
        events.append("handler")
        raise Stop

    def call(g, x):
        events.append("start")
        signal.pthread_kill(threading.get_ident(), sig)     # to the thread in the call: one for the process may go to
        for _ in range(1000):                               # another thread, where it disturbs nothing
            pass
        events.append("end")
        return len(x) if way == "w" else bytes(x)
    fake._dma_w = fake._dma_r = call
    old = signal.signal(sig, handler)
    try:
        with pytest.raises(Stop):
            fake.dma_w(0, bytes(2 * chunk)) if way == "w" else fake.dma_r(0, 2 * chunk)
        assert events == ["start", "end", "handler"]
        assert not signal.pthread_sigmask(signal.SIG_BLOCK, ()) & K.STOP_SIGNALS, "still blocked"
    finally:
        signal.signal(sig, old)


CHILD = Path(__file__).with_name("signal_child.py")
HELD = [signal.SIGINT, signal.SIGTERM, signal.SIGHUP, signal.SIGTSTP, signal.SIGQUIT]


class Child:
    """signal_child.py in its own process group; its log as a list of lines."""

    def __init__(self, tmp_path, *args):
        self.path = tmp_path / "child.log"
        self.path.touch()
        self.p = subprocess.Popen([sys.executable, str(CHILD), str(Path(K.__file__).parent), str(self.path),
                                   *map(str, args)], cwd=tmp_path, process_group=0)

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        if self.p.returncode is None:
            self.p.kill()                               # this child only
            self.p.wait()

    def log(self):
        return self.path.read_text().splitlines()

    def after(self, n_starts, *sigs):
        """The signals sent to the process, in order, 0.2 s after the n-th start."""
        t_end = time.monotonic() + 60
        while self.log().count("start") < n_starts:
            assert time.monotonic() < t_end and self.p.poll() is None, self.log()
            time.sleep(0.01)
        for s in sigs:
            time.sleep(0.2)
            os.kill(self.p.pid, s)

    def stopped(self):
        """True once the child is stopped, False when it has ended."""
        _pid, st = os.waitpid(self.p.pid, os.WUNTRACED)
        if not os.WIFSTOPPED(st):
            self.p.returncode = os.waitstatus_to_exitcode(st)
        return os.WIFSTOPPED(st)


@pytest.mark.parametrize("where", ["main", "worker"])
@pytest.mark.parametrize("sig", HELD, ids=lambda s: s.name)
@pytest.mark.parametrize("way", ["w", "r"])
def test_default_action_waits_for_the_dma_call(tmp_path, sig, way, where):
    """A signal sent to the process, with numpy's threads there to take it: the call under way ends uninterrupted, then the
    default action is taken, and no further call has started."""
    with Child(tmp_path, "dma", way, "default", where) as c:
        c.after(1, sig)
        if sig == signal.SIGTSTP:
            assert c.stopped() and c.log() == ["start", "end 0"]
            os.kill(c.p.pid, signal.SIGCONT)
            assert c.p.wait(30) == 0 and c.log() == ["start", "end 0"] * 2 + ["done"]
        else:
            assert c.p.wait(30) == -sig and c.log() == ["start", "end 0"]


def test_default_action_after_a_stop(tmp_path):
    """After ^Z and fg the next signals are held back again."""
    with Child(tmp_path, "dma", "w", "default", "worker") as c:
        c.after(1, signal.SIGTSTP)
        assert c.stopped()
        os.kill(c.p.pid, signal.SIGCONT)
        c.after(2, signal.SIGTSTP)
        assert c.stopped() and c.log() == ["start", "end 0"] * 2
        os.kill(c.p.pid, signal.SIGCONT)
        assert c.p.wait(30) == 0


@pytest.mark.parametrize("how", ["log", "raise"])
@pytest.mark.parametrize("sig", HELD, ids=lambda s: s.name)
def test_own_handler_runs_after_the_dma_call(tmp_path, sig, how):
    with Child(tmp_path, "dma", "w", how, "main") as c:
        c.after(1, sig)
        rc = c.p.wait(30)
        log = c.log()
    want = ["start", "end 0", f"handler {sig.name}"]
    assert (rc, log) == ((0, want + ["start", "end 0", "done"]) if how == "log" else (1, want))


def test_every_signal_held_in_a_dma_call_is_delivered(tmp_path):
    with Child(tmp_path, "dma", "w", "raise", "main") as c:
        c.after(1, signal.SIGTERM, signal.SIGINT)
        c.p.wait(30)
        assert c.log()[:2] == ["start", "end 0"] and sorted(c.log()[2:]) == ["handler SIGINT", "handler SIGTERM"]


def test_every_signal_held_in_popen_is_delivered(tmp_path):
    """SIGINT's handler raises; the handler of the SIGTERM that came after it still runs, and the child is ended."""
    (tmp_path / "x.bit").write_bytes(b"bits")
    (tmp_path / "stub.sh").write_text(f"#!/bin/bash\necho $$ > {tmp_path}/pid; trap 'exit 130' INT; " + LOOP + "\n")
    (tmp_path / "stub.sh").chmod(0o755)
    try:
        with Child(tmp_path, "popen", tmp_path) as c:
            c.after(1, signal.SIGINT, signal.SIGTERM)
            assert c.p.wait(60) == 0
            assert sorted(c.log()) == ["KeyboardInterrupt keep_lock=False", "done", "handler SIGTERM", "start"]
    finally:                                            # the stub has a session of its own and outlives a failure
        pid = tmp_path / "pid"
        if pid.exists() and alive(int(pid.read_text())):
            os.killpg(int(pid.read_text()), signal.SIGKILL)     # the stub only


def test_signal_storm_both_ways(tmp_path):
    """Short calls in the main thread and in a worker at once, under hundreds of signals: none is cut short, the process
    still stops and goes on, and the final SIGTERM ends it with no call under way in either thread."""
    with Child(tmp_path, "storm") as c:
        c.after(20)
        for i in range(400):
            os.kill(c.p.pid, (signal.SIGHUP, signal.SIGINT)[i % 2])
            time.sleep(0.002)
            if i % 100 == 99:
                os.kill(c.p.pid, signal.SIGTSTP)
                assert c.stopped()
                n = c.log()
                assert n.count("start") == n.count("end 0")
                os.kill(c.p.pid, signal.SIGCONT)
        assert c.log().count("handler SIGHUP") > 50 and c.log().count("handler SIGINT") > 50
        os.kill(c.p.pid, signal.SIGTERM)
        assert c.p.wait(30) == -signal.SIGTERM
        n = c.log()
        assert n.count("start") == n.count("end 0") > 100 and not n.count("end -1")


def test_caught_interrupts_leave_nothing_blocked(tmp_path):
    """^C again and again, at every point of a call, by a caller that catches it and goes on. A mask left behind would be
    inherited by program_fpga.sh, which could then not be stopped."""
    with Child(tmp_path, "interrupts") as c:
        c.after(1)
        while c.p.poll() is None:
            for i in range(1000):                       # 5 to 45 us apart, to meet every point of a 20 us call; without a
                t = time.perf_counter() + (5 + 7 * i % 41) * 1e-6      # pause Python's handler calls nest until they fail
                while time.perf_counter() < t:
                    pass
                os.kill(c.p.pid, signal.SIGINT)
        log = c.log()
    assert c.p.returncode == 0 and log[2:] == ["stuck 0", "done"], log
    assert int(log[1].split()[1]) > 50_000, log


def test_dma_outside_the_main_thread_needs_the_gates():
    """Without the gates a default action would end the process inside the call: refused."""
    fake, err, masks = KmFakeCard(), [], []
    fake.wait_calib()
    old = signal.signal(signal.SIGTERM, signal.SIG_DFL)

    def mask(*a):
        masks.append(signal.pthread_sigmask(signal.SIG_BLOCK, ()) & set(HELD))
        return len(a[1]) if a else 0
    fake._dma_w = mask

    def go():
        try:
            err.append(fake.dma_w(0, bytes(64)))
            mask()
        except K.CardError as e:
            err.append(str(e))
    try:
        for guarded in (False, True):
            if guarded:
                K.guard_signals()
            t = threading.Thread(target=go)
            t.start()
            t.join()
        assert len(err) == 2 and "SIGTERM" in err[0] and err[1] is None
        assert masks == [set(HELD), set()], "blocked in the thread that transfers, and only during the call"
    finally:
        signal.signal(signal.SIGTERM, old)


def test_held_signals_state_survives_foreign_exceptions():
    """An exception inside the span, or signals of every kind, leave neither the hold nor the mask behind."""
    old = signal.signal(signal.SIGTERM, lambda n, _f: seen.append(n))
    seen, mask = [], signal.pthread_sigmask(signal.SIG_BLOCK, ())
    try:
        with pytest.raises(ZeroDivisionError):
            with K.HeldSignals(block=True):
                with K.HeldSignals():
                    signal.raise_signal(signal.SIGTERM)
                assert not seen
                1 / 0
        assert seen == [signal.SIGTERM] and K._Gate.depth == 0 and not K._Gate.got
        assert signal.pthread_sigmask(signal.SIG_BLOCK, ()) == mask
    finally:
        signal.signal(signal.SIGTERM, old)


def test_stream_of_signals_cannot_hold_the_span(monkeypatch):
    """A signal that arrives again whenever one is passed on: each is passed on once, and the span ends."""
    old, seen, real, sent = signal.signal(signal.SIGTERM, lambda n, _f: seen.append(n)), [], signal.raise_signal, []

    def raise_signal(n):
        sent.append(n)
        assert len(sent) < 10, "the span does not end"
        real(n)
        K._Gate(None)(n, None)                          # noted once more
    try:
        with K.HeldSignals():
            real(signal.SIGTERM)
            monkeypatch.setattr(signal, "raise_signal", raise_signal)
        assert sent == seen == [signal.SIGTERM] and not K._Gate.got
    finally:
        signal.signal(signal.SIGTERM, old)


def test_ignored_signals_stay_ignored(tmp_path):
    """nohup's SIGHUP: ignored before, during and after; only a child started inside HeldSignals(ignored=True) has it back."""
    old = signal.signal(signal.SIGHUP, signal.SIG_IGN)
    ask = [sys.executable, "-c", "import signal; print(signal.getsignal(signal.SIGHUP).name)"]
    try:
        with K.HeldSignals(block=True):
            assert signal.getsignal(signal.SIGHUP) == signal.SIG_IGN
        with K.HeldSignals(ignored=True):
            p = subprocess.Popen(ask, stdout=subprocess.PIPE, text=True)
            signal.raise_signal(signal.SIGHUP)
        assert p.communicate()[0] == "SIG_DFL\n"
        assert subprocess.run(ask, stdout=subprocess.PIPE, text=True).stdout == "SIG_IGN\n"
        assert signal.getsignal(signal.SIGHUP) == signal.SIG_IGN
    finally:
        signal.signal(signal.SIGHUP, old)


@pytest.mark.parametrize("got,seconds,text", [
    (8 << 20, 10.2, "8388608 of 16777216 bytes after 10.2 s. Likely cause: the transfer timed out, or the process "
     "was frozen or stopped .*, in the part after"),
    (8 << 20, 0.1, "Likely cause: an engine error, or the process was frozen"),
    (4096, 10.2, "4096 of 16777216 bytes after 10.2 s$"), (0, 0.0, "0 of 16777216 bytes after 0.0 s$")])
def test_late_timeout_is_named(monkeypatch, got, seconds, text):
    """The driver returns the 8 MiB it had done when the second half of a call times out: no errno, so the text says it."""
    fake, now = KmFakeCard(), [100.0]
    fake.wait_calib()
    monkeypatch.setattr(K.time, "monotonic", lambda: now[0])

    def half(_g, data):
        now[0] += seconds
        return got
    fake._dma_w = half
    with pytest.raises(K.DeviceError, match=f"short transfer, .*{text}") as e:
        fake.dma_w(0, bytes(16 << 20))
    assert e.value.errno is None


def test_dma_ranges():
    """Each direction reaches the DDR4 and its own ring only (the other ring, the gap and the end are AXI_ERR)."""
    fake = KmFakeCard()
    out_end = K.OUT_RING + K.OUT_BEATS * 32
    for g, n in ((K.OUT_RING, 32), (K.OUT_RING - 32, 64), (out_end, 32), (-32, 32), (K.KBUF_MEM - 32, 64)):
        with pytest.raises(ValueError, match="neither in"):
            fake.dma_w(g, bytes(n))
    for g, n in ((K.IN_RING, 32), (out_end - 32, 64), (out_end, 32), (K.OUT_RING - 32, 64), (K.KBUF_MEM - 32, 64)):
        with pytest.raises(ValueError, match="neither in"):
            fake.dma_r(g, n)
    assert not [e for e in fake.log if e[0].startswith("dma")]
    fake.dma_w(K.KBUF_MEM - 64, bytes(64))


def test_fake_is_as_strict_as_the_card():
    fake = KmFakeCard()
    fake.wait_calib()
    fake.calib(0x7)                                     # seen 0xF once, not calibrated now
    for f in (lambda: fake._dma_w(0, bytes(64)), lambda: fake._dma_r(0, 64)):
        with pytest.raises(FakeProtocolError, match="CALIB 0x7"):
            f()
    fake.calib(0xF)
    with pytest.raises(FakeProtocolError, match="over 64 MiB"):
        fake._dma_r(0, (64 << 20) + 64)
    for a in (K.CSR_MAGIC, K.CSR_CALIB, K.CSR_STATUS, K.CSR_ENG_CYC, 0x0FFC):
        with pytest.raises(FakeProtocolError, match="read-only or not"):
            fake.wr(a, 1)
    for a in (K.KB_ID, K.KB_STATUS, K.KB_IN_TAIL, K.KB_IN_WR, K.KB_OUT_HEAD, K.KB_LAST_HEAD, 0xFFC):
        with pytest.raises(FakeProtocolError, match="read-only or not"):
            fake.kb_wr(a, 1)


# ------------------------------------------------------------------------------------------------ lock and programming

class RecLock:
    """Stands in for the board lock: records release; nothing is locked."""
    released = False

    def child_env(self):
        return dict(os.environ)

    def pass_fds(self):
        return ()

    def release(self):
        self.released = True


LOOP = "while [ $SECONDS -lt 120 ]; do sleep 0.2 & wait $!; done"     # bounded: a killed test run leaves no stub for ever


def programmer(tmp_path, body, timeout_s=60.0, grace_s=5.0):
    s = tmp_path / "program_stub.sh"
    s.write_text("#!/bin/bash\n" + body + "\n")
    s.chmod(0o755)
    card = K.KmCard.__new__(K.KmCard)
    card.u = card.h2c = card.c2h = card._bounce = None
    card.dev, card._log, card.lock, card._keep_lock = str(tmp_path / "none"), lambda s: None, RecLock(), False
    card.program_fpga, card.program_timeout_s, card.program_grace_s = str(s), timeout_s, grace_s
    (tmp_path / "x.bit").write_bytes(b"bits")
    return card, tmp_path / "x.bit", hashlib.sha256(b"bits").hexdigest(), tmp_path / "program.log"


def test_programming(tmp_path):
    card, bit, sha, log = programmer(tmp_path, "echo PROGRAM_OK")
    card._program_only(bit, sha, log, wait_devices=False)
    assert f"--expect-sha256 {sha}" in log.read_text()
    with pytest.raises(K.CardError, match="nothing programmed"):
        card._program_only(bit, "0" * 64, log, wait_devices=False)
    with pytest.raises(K.CardError, match="needs --expect-sha256"):
        card._program_only(bit, None, log, wait_devices=False)
    card, bit, sha, _log = programmer(tmp_path, "echo no")
    with pytest.raises(K.CardError, match="without PROGRAM_OK"):
        card._program_only(bit, sha, tmp_path / "p2.log", wait_devices=False)


def test_programmer_is_never_sigkilled(tmp_path):
    # a shell's `&` starts its job with SIGINT ignored, and bash cannot trap a signal ignored on entry: undo it here
    old = signal.signal(signal.SIGINT, signal.default_int_handler)
    try:
        never_sigkilled(tmp_path)
    finally:
        signal.signal(signal.SIGINT, old)


def never_sigkilled(tmp_path):
    card, bit, sha, log = programmer(tmp_path, "trap 'echo got INT' INT; trap 'echo got TERM; exit 7' TERM; " + LOOP, 4.0, 4.0)
    lock = card.lock
    with pytest.raises(K.CardError, match="exit 7"):
        card._program_only(bit, sha, log, wait_devices=False)
    text = log.read_text()
    assert text.index("got INT") < text.index("got TERM")
    card.close()
    assert lock.released
    card, bit, sha, _log = programmer(tmp_path, f"trap '' INT TERM; echo $$ > {tmp_path}/pid; " + LOOP, 4.0, 1.0)
    lock = card.lock
    with pytest.raises(K.ProgramHung, match="lock kept"):
        card._program_only(bit, sha, tmp_path / "p2.log", wait_devices=False)
    pid = int((tmp_path / "pid").read_text())
    try:
        card.close()
        assert not lock.released, "the lock was released under a running program_fpga.sh"
        os.kill(pid, 0)                                 # still alive
    finally:
        os.killpg(pid, signal.SIGKILL)                  # the stub only
        time.sleep(0.2)


def test_old_program_ok_does_not_count(tmp_path):
    card, bit, sha, log = programmer(tmp_path, "echo PROGRAM_OK")
    card._program_only(bit, sha, log, wait_devices=False)
    card, bit, sha, log = programmer(tmp_path, "echo no")
    with pytest.raises(K.CardError, match="without PROGRAM_OK"):
        card._program_only(bit, sha, log, wait_devices=False)


def alive(pid):
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False


@pytest.mark.parametrize("how", ["signal", "exception"])
def test_interrupt_inside_popen_keeps_the_lock(tmp_path, monkeypatch, how):
    """^C after the fork, before Popen has returned. As a signal it waits until the child is known, which is then
    interrupted and reaped; as an exception out of Popen the child is unknown and the lock stays."""
    card, bit, sha, log = programmer(tmp_path, "trap 'exit 130' INT; " + LOOP, 30.0, 10.0)
    lock, seen, real = card.lock, [], subprocess.Popen._execute_child

    def execute(self, *a, **kw):
        real(self, *a, **kw)
        seen.append(self.pid)
        if how == "exception":
            raise KeyboardInterrupt
        signal.raise_signal(signal.SIGINT)
    monkeypatch.setattr(subprocess.Popen, "_execute_child", execute)
    old = signal.signal(signal.SIGINT, signal.default_int_handler)
    try:
        with pytest.raises((KeyboardInterrupt, K.ProgramHung)) as e:
            card._program_only(bit, sha, log, wait_devices=False)
        card.close()
        assert not (lock.released and alive(seen[0])), "the lock was released under a running program_fpga.sh"
        if how == "signal":
            assert e.type is KeyboardInterrupt and lock.released
        else:
            assert e.type is K.ProgramHung and not lock.released
        assert signal.getsignal(signal.SIGINT).old is signal.default_int_handler
    finally:
        signal.signal(signal.SIGINT, old)
        if alive(seen[0]):
            os.killpg(seen[0], signal.SIGKILL)          # the stub only


def test_program_that_does_not_start(tmp_path):
    card, bit, sha, log = programmer(tmp_path, "true")
    card.program_fpga, lock = str(tmp_path / "missing.sh"), card.lock
    with pytest.raises(K.CardError, match="did not start"):
        card._program_only(bit, sha, log, wait_devices=False)
    card.close()
    assert lock.released


@pytest.mark.parametrize("card,project", [(None, None), ("pcie", None), ("pcie", "hbm_sweep"), ("desk", "kmer"),
                                          (None, "kmer")])
def test_no_checkout_no_card(tmp_path, monkeypatch, card, project):
    """Outside `cardctl exec pcie --project kmer` nothing happens: no lock, no programming, no device."""
    for k, v in (("CARDCTL_CARD", card), ("CARDCTL_PROJECT", project)):
        monkeypatch.delenv(k, raising=False)
        if v is not None:
            monkeypatch.setenv(k, v)
    did = []
    monkeypatch.setattr(K.KmCard, "_take_lock", lambda self: did.append("lock") or RecLock())
    monkeypatch.setattr(K.KmCard, "_program_only", lambda self, *a: did.append("program"))
    monkeypatch.setattr(K.KmCard, "_open", lambda self: did.append("open"))
    with pytest.raises(K.CardError, match="cardctl exec pcie --project kmer"):
        K.KmCard(bit="x", expect_sha256="0", program_log="log")
    assert did == []


def test_lock_before_any_device(tmp_path, monkeypatch):
    """KmCard(bit=...): lock, program in the same hold, then the devices; released last. A held lock opens nothing."""
    (tmp_path / "board_lock.py").write_text(
        "events = []\nbusy = False\n"
        "class BoardLockError(RuntimeError): pass\n"
        "class BoardLock:\n"
        "    def __init__(self, tool=None): self.tool = tool\n"
        "    def acquire(self):\n"
        "        if busy: raise BoardLockError('held by someone')\n"
        "        events.append('lock'); return self\n"
        "    def child_env(self):\n        import os; return dict(os.environ)\n"
        "    def pass_fds(self): return ()\n"
        "    def release(self): events.append('release')\n")
    prog = tmp_path / "prog.sh"
    dev = tmp_path / "xd"
    prog.write_text(f"#!/bin/bash\nfor s in user h2c_0 c2h_0; do : > {dev}_$s; done\necho PROGRAM_OK\n")
    prog.chmod(0o755)
    bit = tmp_path / "x.bit"
    bit.write_bytes(b"bits")
    monkeypatch.setenv("KM_BOARD_LOCK_DIR", str(tmp_path))
    monkeypatch.setenv("CARDCTL_CARD", "pcie")
    monkeypatch.setenv("CARDCTL_PROJECT", "kmer")
    monkeypatch.setenv("KM_PROGRAM_FPGA", str(prog))
    monkeypatch.delitem(__import__("sys").modules, "board_lock", raising=False)
    guarded, order = os.open, []

    def rec_open(path, *a, **kw):
        if str(path).startswith(str(dev)):
            import board_lock
            assert board_lock.events == ["lock"], "a device was opened without the lock"
            order.append(str(path)[len(str(dev)):])
        return guarded(path, *a, **kw)
    monkeypatch.setattr(os, "open", rec_open)
    try:
        card = K.KmCard(bit=bit, expect_sha256=hashlib.sha256(b"bits").hexdigest(), program_log=tmp_path / "log",
                        dev=str(dev), log=lambda s: None)
        assert order == ["_user", "_h2c_0", "_c2h_0"]
        card.close()
        import board_lock
        assert board_lock.events == ["lock", "release"]
        board_lock.busy = True
        with pytest.raises(K.CardError, match="held by someone"):
            K.KmCard(dev=str(dev))
        assert len(order) == 3
    finally:
        __import__("sys").modules.pop("board_lock", None)


def test_site_paths(monkeypatch):
    for v in ("KM_BOARD_LOCK_DIR", "KM_PROGRAM_FPGA", "KM_PCIE_HELPER"):
        monkeypatch.delenv(v, raising=False)
    lab = "/opt/board_tools"
    assert tuple(map(str, K.site_paths())) == (lab, lab + "/program_fpga.sh", lab + "/pcie_helper.sh")


# ------------------------------------------------------------------------------------------------ registers

def test_identity_clock_scratch():
    fake = KmFakeCard(version=0xCAFE)
    ident = fake.identify()
    assert (ident["magic"], ident["version"], ident["calib"], ident["go_count"]) == (0x4B4D0001, 0xCAFE, 0xF, 0)
    assert fake.scratch_ok()
    assert abs(fake.measure_f_aclk(0.5) - 250e6) < 1e4
    fake.sleep(20)                                      # UPTIME past 2^32
    assert fake.uptime() > 1 << 32
    assert fake.rd(CSR := K.CSR_GO) == fake.rd(K.CSR_ABORT) == K.CSR_UNMAPPED and CSR == 0x20
    other = KmFakeCard()
    other.rd = lambda addr: 0xFFFFFFFF
    with pytest.raises(K.CardError, match="not a kmer bitstream"):
        other.identify()


def test_write_cfg_reads_back():
    fake = KmFakeCard()
    fake.write_cfg({"M": 0x123456789ABCDEF0, "S3": 1 << 26, "BASE1": 0x3_0000_0040, "NODE_COUNT": 1 << 18})
    assert fake.rd64(K.CSR_M) == 0x123456789ABCDEF0 and fake.rd64(K.CSR_BASE0 + 8) == 0x3_0000_0040
    for bad in ({"S0": (1 << 26) + 1}, {"NODE_COUNT": (1 << 18) + 1}, {"BASE0": 32}):      # refused or cut by the card
        with pytest.raises(K.CardError, match="reads back"):
            fake.write_cfg(bad)
    assert fake.status()["CFG_ERR"] == 1
    for bad in ({"L1": 1 << 28}, {"NOPE": 0}):
        with pytest.raises(ValueError):
            fake.write_cfg(bad)


def test_write_taxonomy():
    fake = KmFakeCard()
    assert fake.write_taxonomy({0: 0, 1: 0, 2: 1, 7: 2, 8: 7}) == 5 and dict(fake.parent) == {0: 0, 1: 0, 2: 1, 7: 2, 8: 7}
    assert fake.write_taxonomy(np.array([0, 0, 1])) == 3
    real_wr = fake.wr
    fake.wr = lambda a, v: None if a == K.CSR_TAX_DATA and v == 7 else real_wr(a, v)       # one lost write
    with pytest.raises(K.CardError, match="parent writes were lost"):
        fake.write_taxonomy({7: 2, 8: 7})
    with pytest.raises(ValueError):
        fake.write_taxonomy({1 << 18: 1})


# ------------------------------------------------------------------------------------------------ batches

@pytest.mark.parametrize("name,db", SETS, ids=lambda x: x)
def test_run_batch_equals_vectors(vector_cases, name, db):
    """Every committed case, one batch per database, with and without TRACE: records and counters exact."""
    fake, cases = loaded(name, db), vector_cases(name, db)
    assert cases
    lookups, lines = [0] * 4, [0] * 4
    for c in cases:
        for (ch, _l, probed), home in zip(c["expected"]["lookups"], c["expected"]["lookup_home"]):
            lookups[ch] += 1
            lines[ch] += (home + probed - 1) // 16 - home // 16 + 1
    for trace in (False, True):
        packed, want = batch_of(cases, trace)
        got, info = fake.run_batch(packed, len(cases), trace)
        assert got == want
        cnt = info["counters"]
        assert (cnt["LOOKUPS"], cnt["LINES"]) == (lookups, lines)
        assert cnt["FRAGS_IN"] == cnt["CALLS_OUT"] == len(cases)
        assert cnt["BASES"] == sum(sum(c["seq_lens"]) for c in cases)
        assert info["expected_bytes"] == (None if trace else len(want))
        assert [e for e in K.STATUS_ERRORS if info["status"][e]] == [e for e in K.KBUF_STICKY if info["buf"][e]] == []


def test_go_refused_without_table():
    fake = KmFakeCard()
    with pytest.raises(K.NoTable, match="no table"):
        fake.run_batch(bytes(32), 1, False)
    assert fake.go_count == 0 and not [e for e in fake.log if e[:2] == ("wr", K.CSR_GO)]
    fake = loaded()
    fake.calib(0xE)
    with pytest.raises(K.NotCalibrated, match="GO refused"):
        fake.run_batch(bytes(32), 1, False)
    fake.wr(K.CSR_GO, 1)                                # the card's own refusal
    assert fake.status()["CALIB_ERR"] == 1 and fake.status()["BUSY"] == 0 and fake.rd(K.CSR_GO_COUNT) == 0


def test_go_refused_after_half_a_load(monkeypatch):
    """A load that dies leaves C = 0: the old table's CSRs over the new table's lines are never used."""
    fake = loaded()
    real, n = fake._dma_w, [0]

    def dies(g, d):
        n[0] += 1
        if n[0] == 5:
            raise K.CardError("H2C short write")
        return real(g, d)
    monkeypatch.setattr(fake, "_dma_w", dies)
    with pytest.raises(K.CardError, match="short"):
        km_load.load_sparse(fake, VECTORS / "edge" / "db_tiny")
    with pytest.raises(K.NoTable):
        fake.run_batch(bytes(32), 1, False)


def test_empty_batch_and_bad_arguments():
    fake = loaded()
    got, info = fake.run_batch(b"", 0, False)
    assert got == b"" and info["status"]["DONE"] == 1 and info["buf"]["TLASTS"] == 0 and info["go_count"] == 1
    for packed, n in ((b"", 1), (bytes(8), 0), (bytes(12), 1)):
        with pytest.raises(ValueError):
            fake.run_batch(packed, n, False)


@pytest.mark.parametrize("ptr_init", [0, (1 << 32) - 70_001], ids=["from0", "through2p32"])
def test_run_batch_wraps_rings(vector_cases, ptr_init):
    """More input than the 2 MiB ring and more output than the 1 MiB ring in one batch, twice; the second case crosses
    2^32 in both pointers. The double refuses any overwrite, any read past OUT_HEAD and any transfer over a ring's end."""
    cases = [c for c in vector_cases("synth", "db") if not c["paired"]][:7]
    cases = (cases * 11_000)[:70_001]
    packed, want = batch_of(cases, False)
    assert len(packed) > 2 * (2 << 20) and len(want) > 1 << 20
    fake = loaded(ptr_init=ptr_init)
    if ptr_init:
        fake.out_head = fake.out_tail = fake.last_head = (1 << 32) - 9
    for _ in range(2):
        got, info = fake.run_batch(packed, len(cases), False)
        assert got == want
        assert not any(info["buf"][e] for e in K.KBUF_STICKY)
    writes = [e for e in fake.log if e[0] == "dma_w" and e[1] >= K.KBUF_MEM]
    assert max(n for _k, _g, n in writes) == 512 << 10
    assert info["buf"]["TLASTS"] == info["buf"]["BATCHES"] == 2


@pytest.mark.parametrize("slice_lag", [0, 2, 50])
def test_stale_last_head(vector_cases, slice_lag):
    """DONE rises before the last beat reaches km_buf; KB_LAST_HEAD is then the previous batch's and equals KB_OUT_TAIL.
    One-record batches, where a host that trusts KB_LAST_HEAD alone would return nothing."""
    fake = loaded(slice_lag=slice_lag)
    for c in vector_cases("synth", "db")[:20]:
        packed, want = batch_of([c], False)
        assert fake.run_batch(packed, 1, False)[0] == want


def test_fake_shows_the_stale_last_head(vector_cases):
    fake = loaded(slice_lag=20)
    packed, _want = batch_of(vector_cases("synth", "db")[:1], False)
    fake.run_batch(packed, 1, False)
    fake.write_cfg({"N_FRAGS": 1})
    b0 = fake.buf_status()
    fake.wr(K.CSR_GO, 1)
    beats = -(-len(packed) // 32)
    fake.dma_w(K.IN_RING + 32 * (b0["IN_HEAD"] % K.IN_BEATS), packed.ljust(32 * beats, b"\0"))
    fake.kb_wr(K.KB_IN_HEAD, b0["IN_HEAD"] + beats)
    for _ in range(100):
        assert fake.kb_rd(K.KB_IN_TAIL) == b0["IN_TAIL"], "input was streamed without a batch count"
    fake.kb_wr(K.KB_BATCH_BEATS, beats)
    while not fake.status()["DONE"]:
        pass
    assert fake.kb_rd(K.KB_LAST_HEAD) == fake.kb_rd(K.KB_OUT_TAIL) == b0["LAST_HEAD"]
    assert fake.kb_rd(K.KB_TLASTS) == b0["TLASTS"]
    fake._poll(lambda: fake.kb_rd(K.KB_TLASTS) == b0["TLASTS"] + 1, 1.0)
    assert fake.kb_rd(K.KB_LAST_HEAD) == b0["LAST_HEAD"] + 1


def test_flagged_fragments(vector_cases):
    """MALFORMED and OVERSIZE fragments between ordinary ones: one CALL each, the neighbours exact."""
    c = vector_cases("synth", "db")[0]
    frag, call = bytes.fromhex(c["fragment_hex"]), bytes.fromhex(c["expected"]["call_hex"])

    def bad(n, hdr=0, body=b""):
        size = (4 + (n + 1) // 2 + 7) // 8 * 8
        return (struct.pack("<I", n | hdr << 24) + body).ljust(size, b"\0")
    packed = frag + bad(300_000) + frag + bad(40, hdr=1) + bad(2, body=b"\x55") + frag
    got, info = loaded().run_batch(packed, 6, False)
    recs = [got[i:i + 16] for i in range(0, len(got), 16)]
    assert [int.from_bytes(r[:4], "little") for r in recs] == list(range(6))
    assert [r[4:] == call[4:] for r in recs] == [True, False, True, False, False, True]
    assert [int.from_bytes(r[14:], "little") for r in recs][1::2] + [recs[4][14]] == [32, 16, recs[5][14], 16]
    assert (info["counters"]["OVERSIZE"], info["counters"]["MALFORMED"]) == (1, 2)


# ------------------------------------------------------------------------------------------------ errors and recovery

def inj_cut_input(fake, packed, want, n):
    """The stream ends early: BUSY for ever."""
    with pytest.raises(K.BatchTimeout, match="no progress"):
        fake.run_batch(packed[:len(packed) // 2 // 8 * 8], n, False, timeout_s=0.05)
    assert fake.status()["BUSY"] == 1 and fake.status()["FRAMING_ERR"] == 1
    return 1


def inj_drop_middle(fake, packed, want, n):
    fake.drop_record_beat(2)
    got, info = fake.run_batch(packed, n, False)
    assert got == want[:64] + want[96:] and len(got) != info["expected_bytes"]
    return 0


def inj_drop_last(fake, packed, want, n):
    fake.drop_record_beat(-(-len(want) // 32) - 1)
    with pytest.raises(K.BatchTimeout):
        fake.run_batch(packed, n, False, timeout_s=0.05)
    assert fake.status()["DONE"] == 1
    return 0


def inj_write_lag(fake, packed, want, n):
    """The input ring holds this same batch with other bases; the stream runs ahead of the write and carries those."""
    assert fake.in_wr == 0
    stale = b"".join(packed[i:i + 8] if i % 32 == 0 else bytes(8) for i in range(0, len(packed), 8))
    fake.inram[:len(packed)] = stale
    fake.write_lag()
    try:
        got, info = fake.run_batch(packed, n, False, timeout_s=0.05)
    except K.BatchTimeout:
        got = None
    assert got != want and fake.buf_status()["WR_LAG"] == 1
    return int(fake.busy)


def inj_dma_error(fake, packed, want, n):
    fake.dma_error(5)
    with pytest.raises(K.DeviceError, match="H2C DMA .*errno 5"):
        fake.run_batch(packed, n, False)
    return 1


def inj_dma_timeout_out(fake, packed, want, n):
    """The output read times out in the driver."""
    fake.dma_error(512, after=1)
    with pytest.raises(K.DeviceError, match="C2H DMA .*timed out"):
        fake.run_batch(packed, n, False)
    return 0


def inj_dma_short(fake, packed, want, n):
    fake.dma_short()
    with pytest.raises(K.DeviceError, match="short transfer"):
        fake.run_batch(packed, n, False)
    return 1


def inj_calib(fake, packed, want, n):
    fake.calib(0xD)
    with pytest.raises(K.NotCalibrated):
        fake.run_batch(packed, n, False)
    fake.calib(0xF)
    return 0


def inj_doorbell(fake, packed, want, n):
    fake.kb_wr(K.KB_OUT_TAIL, 5)
    fake.kb_wr(K.KB_BATCH_BEATS, 0)
    b = fake.buf_status()
    assert b["DB_ERR"] == b["BATCH_ERR"] == 1
    return 0


def inj_dead_host(fake, packed, want, n):
    """Another process died with input and a batch count in km_buf, in the middle of a batch, output unread."""
    fake.write_cfg({"N_FRAGS": n})
    fake.wr(K.CSR_GO, 1)
    beats = len(packed) // 32
    fake.kb_wr(K.KB_BATCH_BEATS, beats)
    fake.kb_wr(K.KB_BATCH_BEATS, 9)
    fake.dma_w(K.IN_RING, packed[:beats // 2 * 32])
    fake.kb_wr(K.KB_IN_HEAD, beats // 2)
    fake.dma_w(K.IN_RING + beats // 2 * 32, bytes(320))
    return 1


def inj_loopback(fake, packed, want, n):
    fake.kb_wr(K.KB_CTRL, 1)
    with pytest.raises(K.CardError, match="LOOPBACK"):
        fake.run_batch(packed, n, False)
    return 0


@pytest.mark.parametrize("inject", [inj_cut_input, inj_drop_middle, inj_drop_last, inj_write_lag, inj_calib, inj_doorbell,
                                    inj_dma_error, inj_dma_timeout_out, inj_dma_short,
                                    inj_dead_host, inj_loopback], ids=lambda f: f.__name__[4:])
def test_recover_after_each_injection(vector_cases, inject):
    fake, cases = loaded(), vector_cases("synth", "db")[:30]
    packed, want = batch_of(cases, False)
    fake.recover()                                      # the start-of-session cleanup of an idle card
    tail = inject(fake, packed, want, len(cases))
    if inject not in (inj_calib, inj_drop_middle):      # these two leave km_buf clean
        with pytest.raises(K.CardError):
            fake.run_batch(packed, len(cases), False)
    r = fake.recover()
    assert r["abort_tail"] == tail and r["status"]["BUSY"] == 0 and r["buf"]["LOOPBACK"] == 0
    for _ in range(2):
        got, info = fake.run_batch(packed, len(cases), False)
        assert got == want and not any(info["buf"][e] for e in K.KBUF_STICKY)


def test_recovery_failure_is_named(vector_cases):
    fake, cases = loaded(), vector_cases("synth", "db")[:5]
    packed, _want = batch_of(cases, False)
    fake.hang_busy()
    with pytest.raises(K.BatchTimeout):
        fake.run_batch(packed, len(cases), False, timeout_s=0.05)
    with pytest.raises(K.RecoveryFailed, match="only reprogramming recovers"):
        fake.recover(timeout_s=0.01)
    with pytest.raises(K.CardError, match="BUSY"):
        fake.write_cfg({"C": 1})


def test_recover_aborts_twice(vector_cases):
    """A pwrite of the dead host that lands after the first flush is cleared by the second."""
    fake, cases = loaded(), vector_cases("synth", "db")[:5]
    packed, want = batch_of(cases, False)
    wr, aborts = fake.wr, []

    def late(addr, v):
        if addr == K.CSR_ABORT:
            aborts.append(addr)
            if len(aborts) == 2:
                assert fake._poll(lambda: not fake.kb_rd(K.KB_STATUS) & 1, 1.0)
                fake._dma_w(K.IN_RING, bytes(320))
                assert fake.in_wr == 10
        wr(addr, v)
    fake.wr = late
    fake.recover()
    assert len(aborts) == 2 and fake.in_wr == 0
    assert fake.run_batch(packed, len(cases), False)[0] == want


class AbortGapCard(KmFakeCard):
    """The measured bitstream's erratum (docs/rtl.md 2.5): an ABORT of an idle engine shows in STATUS one cycle late. Here at
    its worst: the first STATUS read after such an ABORT always meets that cycle, and nothing else has moved on yet."""
    gap = False
    false_idle = dropped = 0

    def wr(self, addr, v):
        idle = not self.busy
        if addr == K.CSR_ABORT and self.ab_left > 1:    # still running at the write (which is an access itself): dropped
            self.dropped += 1
        super().wr(addr, v)
        self.gap = addr == K.CSR_ABORT and idle

    def rd(self, addr):
        if self.gap and addr == K.CSR_STATUS:
            self.gap = False
            self.false_idle += 1
            return super().rd(addr) & ~(1 | 3 << K.ST_AB_ST)
        return super().rd(addr)


@pytest.mark.parametrize("running", (False, True))
def test_recover_past_the_abort_gap(vector_cases, running):
    """recover() must not take the one false BUSY = 0 for the abort's end: its second ABORT would be dropped by the first."""
    fake = AbortGapCard()
    km_load.load_sparse(fake, VECTORS / "synth" / "db")
    packed, want = batch_of(vector_cases("synth", "db")[:5], False)
    if running:
        fake.stall("stream")
        with pytest.raises(K.BatchTimeout):
            fake.run_batch(packed, 5, False, timeout_s=0.05)
    fake.false_idle = fake.dropped = 0
    r = fake.recover()
    assert fake.false_idle == (1 if running else 2)     # the ABORT of a running batch has no such cycle
    assert fake.dropped == 0 and not fake.busy and not fake.flushing and r["abort_tail"] == running
    assert fake.run_batch(packed, 5, False)[0] == want


def test_loopback():
    """km_buf alone (Task 13 Step 2's path): 3 MiB through both rings."""
    fake = KmFakeCard()
    assert fake.wait_calib() == 0xF
    fake.recover()
    fake.kb_wr(K.KB_CTRL, 1)
    data = np.random.default_rng(1).integers(0, 256, 3 << 20, dtype=np.uint8).tobytes()
    beats, step, got = len(data) // 32, 16384, b""
    fake.kb_wr(K.KB_BATCH_BEATS, beats)
    for i in range(0, beats, step):
        fake.dma_w(K.IN_RING + i % K.IN_BEATS * 32, data[32 * i:32 * (i + step)])
        fake.kb_wr(K.KB_IN_HEAD, i + step)
        assert fake._poll(lambda i=i: fake.kb_rd(K.KB_OUT_HEAD) == i + step, 1.0)
        got += fake.dma_r(K.OUT_RING + i % K.OUT_BEATS * 32, step * 32)
        fake.kb_wr(K.KB_OUT_TAIL, i + step)
    b = fake.buf_status()
    assert got == data and (b["TLASTS"], b["LAST_HEAD"], b["LAST_BYTES"]) == (1, beats, 32)
    assert not any(b[e] for e in K.KBUF_STICKY)


def test_counters_refused_while_busy(vector_cases):
    fake = loaded()
    fake.write_cfg({"N_FRAGS": 1})
    fake.wr(K.CSR_GO, 1)
    with pytest.raises(K.CardError, match="BUSY"):
        fake.counters()


def test_impossible_pointers(vector_cases):
    """A KB_OUT_HEAD more than a ring ahead is an error, not records read from a ring that never held them."""
    cases = vector_cases("synth", "db")[:5]
    packed, _want = batch_of(cases, False)
    for reg, text in ((K.KB_OUT_HEAD, "more than the ring holds"), (K.KB_IN_TAIL, "KB_IN_TAIL reads")):
        fake = loaded()
        real = fake.rd
        fake.rd = lambda a, real=real, reg=reg: real(a) + (K.OUT_BEATS + 9) * (a == K.KBUF_BAR + reg and fake.go_count > 0)
        with pytest.raises(K.CardError, match=text):
            fake.run_batch(packed, len(cases), False)


def test_input_taken_is_progress():
    """One long fragment, all of it already in the ring: no output moves for longer than timeout_s, the input does."""
    n = 300_000
    frag = (struct.pack("<I", n) + bytes((n + 1) // 2)).ljust((4 + (n + 1) // 2 + 7) // 8 * 8, b"\0")
    fake = loaded(step_beats=1)
    t0 = fake.monotonic_ns()
    got, _info = fake.run_batch(frag, 1, False, timeout_s=0.0005)
    assert len(got) == 16 and fake.monotonic_ns() - t0 > 3 * 0.0005e9
