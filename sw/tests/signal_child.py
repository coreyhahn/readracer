# SPDX-License-Identifier: Apache-2.0
"""A process for the signal tests of test_km_card.py and test_km_load.py: it uses the card layer on stubs and appends what it
does to a log, while the test sends signals to its pid. No device, no lock.

    python signal_child.py <sw directory> <log> dma <way w|r> <handler default|log|raise> <where main|worker>
    python signal_child.py <sw directory> <log> storm
    python signal_child.py <sw directory> <log> interrupts
    python signal_child.py <sw directory> <log> popen <directory>
    python signal_child.py <sw directory> <log> load <sparse database directory>

numpy is loaded and a pool worker is alive, so threads that do not block the signals exist. `wait` stands in for the
driver: a sleep that, like the driver's wait, any signal delivered to its own thread cuts short."""
import ctypes
import os
import signal
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

SW, LOG, MODE, *ARGS = sys.argv[1:]
sys.path.insert(0, SW)
import numpy  # noqa: E402,F401
import km_card as K  # noqa: E402

SIGNALS = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP, signal.SIGTSTP, signal.SIGQUIT)
log_fd = os.open(LOG, os.O_WRONLY | os.O_APPEND | os.O_CREAT)


def log(s):
    os.write(log_fd, (s + "\n").encode())


class Timespec(ctypes.Structure):
    _fields_ = [("s", ctypes.c_long), ("ns", ctypes.c_long)]


nanosleep = ctypes.CDLL(None).nanosleep


def wait(seconds=0.8):
    """0: ran to its end; -1: cut short by a signal."""
    return nanosleep(ctypes.byref(Timespec(int(seconds), int(seconds % 1 * 1e9))), None)


class Stop(Exception):
    pass


def on_signal(how):
    def handler(n, _f):
        log(f"handler {signal.Signals(n).name}")
        if how == "raise":
            raise Stop
    for s in SIGNALS:
        signal.signal(s, signal.SIG_DFL if how == "default" else handler)


class Card(K.KmCardBase):
    seconds = 0.8

    def rd(self, _addr):
        return 0xF

    def _dma_w(self, _g, x):
        log("start")
        log(f"end {wait(self.seconds)}")
        return len(x)

    def _dma_r(self, _g, n):
        return bytes(self._dma_w(0, bytes(n)))


def storm():
    """Calls of 3 ms in two threads until a signal ends the process. SIGHUP and SIGINT have handlers that log."""
    on_signal("default")
    for s in (signal.SIGHUP, signal.SIGINT):
        signal.signal(s, lambda n, _f: log(f"handler {signal.Signals(n).name}"))
    card = Card()
    card.seconds = 0.003

    def go():
        while True:
            card.dma_w(0, bytes(64))
    getattr(K, "guard_signals", lambda: None)()
    threading.Thread(target=go, daemon=True).start()
    go()


def interrupts(most=200_000, seconds=30):
    """Empty calls under a stream of ^C that raise KeyboardInterrupt, each caught: none may leave a signal blocked or held."""
    armed, n, stuck = False, 0, 0

    def handler(_n, _f):
        nonlocal armed
        if armed:                               # one exception a round, never outside the try
            armed = False
            raise KeyboardInterrupt
    signal.signal(signal.SIGINT, handler)
    card = Card()
    card._dma_w = lambda _g, x: len(x)
    data, t_end = bytes(64), time.monotonic() + seconds
    log("start")
    while n < most and not stuck and time.monotonic() < t_end:
        try:
            armed = True
            card.dma_w(0, data)
            armed = False
        except KeyboardInterrupt:
            n += 1
            stuck = len(signal.pthread_sigmask(signal.SIG_BLOCK, ()) & set(SIGNALS)) + K._Gate.depth
    log(f"interrupts {n}")
    log(f"stuck {stuck}")


def dma(way, how, where):
    on_signal(how)
    card, n = Card(), 2 * K.DMA_CHUNK

    def go():
        card.dma_w(0, bytes(n)) if way == "w" else card.dma_r(0, n)
    if where == "main":
        go()
    else:
        getattr(K, "guard_signals", lambda: None)()
        t = threading.Thread(target=go)
        t.start()
        t.join()


def popen(d):
    """SIGINT's handler raises, SIGTERM's logs; both signals arrive inside Popen, after the fork."""
    signal.signal(signal.SIGINT, signal.default_int_handler)
    signal.signal(signal.SIGTERM, lambda n, _f: log("handler SIGTERM"))
    real = subprocess.Popen._execute_child

    def execute(self, *a, **kw):
        real(self, *a, **kw)
        log("start")
        wait()
        wait()
    subprocess.Popen._execute_child = execute

    class Lock:
        def child_env(self):
            return dict(os.environ)

        def pass_fds(self):
            return ()
    card = K.KmCard.__new__(K.KmCard)
    card.lock, card._log, card._keep_lock = Lock(), lambda s: None, False
    card.program_fpga, card.program_timeout_s, card.program_grace_s = f"{d}/stub.sh", 30.0, 10.0
    try:
        card._program_only(f"{d}/x.bit", K.sha256_file(f"{d}/x.bit"), f"{d}/program.log", wait_devices=False)
    except KeyboardInterrupt:
        log(f"KeyboardInterrupt keep_lock={card._keep_lock}")


def load(db):
    """The write of C goes wrong, ^C arrives before its readback and again before C is cleared."""
    import km_load
    from km_fake_card import KmFakeCard
    signal.signal(signal.SIGINT, signal.default_int_handler)
    signal.signal(signal.SIGTERM, signal.SIG_DFL)
    card = KmFakeCard()
    wr, rd, armed = card.wr, card.rd, []

    def pause():
        log("start")
        for _ in range(20):                     # bytecodes between the waits: a handler that may run does
            wait(0.05)

    def bad_wr(a, v):
        if a == K.CSR_C and v:
            armed.append(1)
            v ^= 66
        elif a == K.CSR_C and "start" in Path(LOG).read_text():
            pause()
        wr(a, v)
        if a == K.CSR_C and not v:
            log(f"C {rd(a)}")

    def slow_rd(a):
        if a == K.CSR_C and armed:
            armed.clear()
            pause()
        return rd(a)
    card.wr, card.rd = bad_wr, slow_rd
    try:
        km_load.load_sparse(card, db)
        log("loaded")
    except BaseException as e:
        log(type(e).__name__)


pool = ThreadPoolExecutor(1)
pool.submit(int).result()
assert len(os.listdir("/proc/self/task")) > 1
{"dma": dma, "storm": storm, "interrupts": interrupts, "popen": popen, "load": load}[MODE](*ARGS)
log("done")
os._exit(0)
