# SPDX-License-Identifier: Apache-2.0
# Provenance: derived 2026-12-21 from cores/hbm_sweep/sw/hs_card.py of this repository (commit e5b5225f), itself derived
#   from cores/lz4/sw/lz4_run.py: the board lock taken before any device is opened, program_fpga.sh inside the same
#   hold (never SIGKILL), 4-byte CSR access, DMA in <= 64 MiB plain calls from a page-aligned bounce buffer, the untorn
#   UPTIME read and the f_aclk measurement. From cores/hbm_sweep/sw/fk33/hs33_card.py (same repository, 2026-12-21): the
#   checkout check on CARDCTL_CARD, signals blocked around each DMA call, OSError as a CardError with its errno, C2H
#   through libc's pread(2) into the page-aligned buffer. Changes: kmer's registers (docs/rtl.md 2.3, 13), the CALIB
#   gate inside dma_w / dma_r, a short C2H read is an error, run_batch and recover over km_buf's rings; the hsport Port
#   class, go() and t_go() are gone.
"""kmer device layer: km_top and km_buf behind the BCU-1525's XDMA (docs/rtl.md 2.3, 2.5, 13).

    # under: cardctl exec pcie --project kmer [--no-lock] -- ...   (KmCard refuses otherwise)
    card = KmCard()                                           # board lock first, then the three devices
    card = KmCard(bit=path, expect_sha256=sha, program_log=p) # lock, program_fpga.sh (same hold), then the devices
    card.identify(); card.wait_calib(); card.recover()        # recover() is also the start-of-session cleanup
    records, info = card.run_batch(packed, n_frags, trace=False)
    card.close()                                              # devices first, the lock last

User BAR: kmer_0 (km_csr) at 0x00000, kbuf_0 (km_buf) at 0x10000. DMA addresses: DDR4 channel c at c * 4 GiB, km_buf's
rings at 0x4_0000_0000 (input at + 0, output at + 0x200000).

Board rules kept here (the lab's working rules, hard): the owner's checkout rule, then the lock, before any device; volatile
programming through program_fpga.sh only; plain pread / pwrite on the XDMA devices, both directions through a
page-aligned buffer, DMA_CHUNK (16 MiB) per call; no DMA unless CALIB reads 0xF, checked on the card before every call.

Signals: the xdma driver aborts a transfer when its wait is interrupted and releases the pages without waiting for the
engine, so no signal may interrupt or end this process inside a device call. HELD_SIGNALS (SIGINT, SIGTERM, SIGHUP,
SIGTSTP, SIGQUIT) take effect after it, whichever thread the kernel hands them to:
  - they are blocked in the calling thread, so its wait is not interrupted;
  - that mask covers one thread only, and numpy alone starts dozens. A signal with its default action, taken by any of
    them, ends (or stops) the whole process at once. So the default action and the caller's Python handlers are wrapped in
    a _Gate, a Python handler: Python runs it in the main thread, between two bytecodes, never at the signal itself. During
    a call it only notes the signal; afterwards the caller's handler runs, or the default action is taken.
The gates stay installed, after close() too (signal.getsignal returns them; .old is what they stand for): from then on a
default action is taken only when the main thread is back from the C call it is in, not at once. Ignored signals stay
ignored.
Blocking every thread is not possible for threads that exist already, and a child process for the DMA would need the
lock, the mapping and the errors carried across; a handler does it in this process. 16 MiB is about 10 ms at 1.7 GB/s, so a
stop takes effect within one call; only a transfer that hangs holds it, up to the driver's own timeout, 10 s for
each 8 MiB part.
A device call may be made in another thread once the gates are there (guard_signals(), which KmCard() and every device
call in the main thread do). Then a default action waits for it; a Python handler does not, and must not exit the process
or close the card before that thread is done. Do not set one of these signals to SIG_DFL while another thread transfers.
LIMIT: SIGKILL, SIGSTOP and the cgroup freezer (`agentctl pause`, systemctl freeze) cannot be held back by any process: each
can cut a transfer short. Other signals whose default action ends a process (SIGUSR1, SIGALRM, ...) are not covered, and a Python handler of
such a signal must not raise during a device call: at the wrong bytecode the five would stay held. A child that is forked
without exec (a multiprocessing pool with the fork method) while another thread is in a device call inherits the gates and
that call's count: SIGTERM and the other default actions then wait for ever in it, and only SIGKILL ends it.
Every error of a device call is a DeviceError (a CardError) with the driver's errno.

Nothing here opens a device at import time. The tests use sw/km_fake_card.py, which implements the same primitives on a
register model.
"""

import _signal
import ctypes
import hashlib
import mmap
import os
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import NamedTuple

BOARD_LOCK_DIR = "/opt/board_tools"
PROGRAM_FPGA = "/opt/board_tools/program_fpga.sh"
CARDCTL_CARD, CARDCTL_PROJECT = "pcie", "kmer"       # what cardctl exec must have set
PCIE_HELPER = "/opt/board_tools/pcie_helper.sh"   # the path the NOPASSWD sudo rule names


class SitePaths(NamedTuple):
    board_lock_dir: Path
    program_fpga: Path
    pcie_helper: Path


def site_paths():
    """Board tooling paths: KM_BOARD_LOCK_DIR, KM_PROGRAM_FPGA, KM_PCIE_HELPER, else the lab defaults."""
    return SitePaths(Path(os.environ.get("KM_BOARD_LOCK_DIR") or BOARD_LOCK_DIR),
                     Path(os.environ.get("KM_PROGRAM_FPGA") or PROGRAM_FPGA),
                     Path(os.environ.get("KM_PCIE_HELPER") or PCIE_HELPER))


M32 = 0xFFFF_FFFF
NCH = 4
DMA_CHUNK = 16 << 20               # per XDMA call (the lab's working rules allows 64 MiB; signals wait for the end of a call)
STOP_SIGNALS = frozenset((signal.SIGINT, signal.SIGTERM, signal.SIGHUP))
HELD_SIGNALS = STOP_SIGNALS | {signal.SIGTSTP, signal.SIGQUIT}      # held back during a device call
XDMA_ERESTARTSYS = 512             # leaked by the xdma driver when a transfer times out
XDMA_PART = 8 << 20                # the driver splits a call at 2,048 descriptors (XDMA_ENGINE_XFER_MAX_DESC) of 4 KiB
XDMA_TIMEOUT_S = 10.0              # its h2c_timeout / c2h_timeout, for each part
F_ACLK_NOM = 250.0e6               # sanity checks only: no figure uses a nominal clock

# ------------------------------------------------------------------------ km_csr (docs/rtl.md 2.3; km_pkg's CSR_*)
KM_MAGIC = 0x4B4D_0001
CSR_UNMAPPED = 0xDEADC0DE
CSR_MAGIC, CSR_VERSION, CSR_SCRATCH, CSR_CALIB = 0x0000, 0x0004, 0x0008, 0x000C
CSR_UPTIME, CSR_GO, CSR_T_GO, CSR_GO_COUNT, CSR_ABORT = 0x0010, 0x0020, 0x0024, 0x002C, 0x0030
CSR_N_FRAGS, CSR_CTRL, CSR_MIN_HIT_GROUPS, CSR_NODE_COUNT = 0x0100, 0x0104, 0x0108, 0x010C
CSR_C, CSR_VMASK, CSR_M, CSR_MAH = 0x0110, 0x0114, 0x0118, 0x0120
CSR_L1, CSR_L2, CSR_L3, CSR_S0, CSR_BASE0 = 0x0128, 0x012C, 0x0130, 0x0140, 0x0150
CSR_TAX_ADDR, CSR_TAX_DATA, CSR_STATUS = 0x0180, 0x0184, 0x0200
CSR_ENG_CYC, CSR_FRAGS_IN, CSR_CALLS_OUT, CSR_BASES = 0x0300, 0x0308, 0x030C, 0x0310
CSR_IN_STARVE, CSR_OUT_STALL, CSR_OVERRUN, CSR_MALFORMED, CSR_OVERSIZE = 0x0318, 0x0320, 0x0328, 0x032C, 0x0330
CSR_LOOKUPS0, CSR_LINES0, CSR_PROBE_OVR0, CSR_PROBE_HWM0 = 0x0340, 0x0360, 0x0380, 0x0390
CSR_AR_STALL0, CSR_INFLIGHT0 = 0x03A0, 0x03C0

# STATUS bits
ST_BUSY, ST_DONE, ST_FRAMING_ERR, ST_TAXON_ERR, ST_DEPTH_ERR, ST_BUSY_ERR, ST_READ_ERR, ST_CFG_ERR = range(8)
ST_AB_ST, ST_ABORT_TAIL, ST_CALIB_ERR = 8, 10, 11      # AB_ST is [9:8]
STATUS_BITS = {"BUSY": ST_BUSY, "DONE": ST_DONE, "FRAMING_ERR": ST_FRAMING_ERR, "TAXON_ERR": ST_TAXON_ERR,
               "DEPTH_ERR": ST_DEPTH_ERR, "BUSY_ERR": ST_BUSY_ERR, "READ_ERR": ST_READ_ERR, "CFG_ERR": ST_CFG_ERR,
               "ABORT_TAIL": ST_ABORT_TAIL, "CALIB_ERR": ST_CALIB_ERR}
STATUS_ERRORS = ("FRAMING_ERR", "TAXON_ERR", "DEPTH_ERR", "BUSY_ERR", "READ_ERR", "CFG_ERR", "CALIB_ERR")

# configuration registers: name -> (offset, bits). A register over 32 bits is LO at the offset, HI at offset + 4.
CFG_REGS = {"N_FRAGS": (CSR_N_FRAGS, 32), "CTRL": (CSR_CTRL, 1), "MIN_HIT_GROUPS": (CSR_MIN_HIT_GROUPS, 24),
            "NODE_COUNT": (CSR_NODE_COUNT, 19), "C": (CSR_C, 32), "VMASK": (CSR_VMASK, 32), "M": (CSR_M, 64),
            "MAH": (CSR_MAH, 64), "L1": (CSR_L1, 28), "L2": (CSR_L2, 28), "L3": (CSR_L3, 28),
            **{f"S{c}": (CSR_S0 + 4 * c, 27) for c in range(NCH)},
            **{f"BASE{c}": (CSR_BASE0 + 8 * c, 34) for c in range(NCH)}}
TAX_NODES = 1 << 18                # the parent array

COUNTERS64 = {"ENG_CYC": CSR_ENG_CYC, "BASES": CSR_BASES, "IN_STARVE": CSR_IN_STARVE, "OUT_STALL": CSR_OUT_STALL}
COUNTERS32 = {"FRAGS_IN": CSR_FRAGS_IN, "CALLS_OUT": CSR_CALLS_OUT, "OVERRUN": CSR_OVERRUN,
              "MALFORMED": CSR_MALFORMED, "OVERSIZE": CSR_OVERSIZE}
CHAN_COUNTERS64 = {"LOOKUPS": CSR_LOOKUPS0, "LINES": CSR_LINES0, "AR_STALL": CSR_AR_STALL0, "INFLIGHT": CSR_INFLIGHT0}
CHAN_COUNTERS32 = {"PROBE_OVR": CSR_PROBE_OVR0, "PROBE_HWM": CSR_PROBE_HWM0}

# ------------------------------------------------------------------------ km_buf (docs/rtl.md 13.2; km_buf_pkg's KB_*)
KBUF_BAR = 0x10000                 # kbuf_0's registers in the user BAR
KB_ID, KB_CAPS, KB_CTRL, KB_STATUS = 0x000, 0x004, 0x008, 0x00C
KB_IN_HEAD, KB_IN_TAIL, KB_IN_WR, KB_BATCH_BEATS, KB_BATCHES = 0x010, 0x014, 0x018, 0x01C, 0x020
KB_OUT_HEAD, KB_OUT_TAIL, KB_LAST_HEAD, KB_LAST_INFO, KB_TLASTS = 0x030, 0x034, 0x038, 0x03C, 0x040
KBUF_ID_VALUE = 0x4B42_0001
KBUF_CAPS_VALUE = 16 | (15 << 8) | (4 << 16)
KBUF_STATUS_BITS = {"FLUSHING": 0, "IN_ACTIVE": 1, "IN_EMPTY": 2, "OUT_EMPTY": 3,
                    "DB_ERR": 8, "BATCH_ERR": 9, "AXI_ERR": 10, "WR_LAG": 11, "CTRL_ERR": 12}
KBUF_STICKY = ("DB_ERR", "BATCH_ERR", "AXI_ERR", "WR_LAG", "CTRL_ERR")

# ------------------------------------------------------------------------ address map (docs/rtl.md 13.3)
CHAN_BYTES = 4 << 30
KBUF_MEM = 0x4_0000_0000
BEAT = 32
IN_RING, IN_BEATS = KBUF_MEM, 1 << 16
OUT_RING, OUT_BEATS = KBUF_MEM + 0x20_0000, 1 << 15
CHUNK_BEATS = (512 << 10) // BEAT  # P2-5: 512 KiB per input transfer


class CardError(RuntimeError):
    """A board-side condition that ends the session (and must be explained before the board is touched again)."""


class NoCheckout(CardError):
    """Not started by `cardctl exec pcie --project kmer`: no checkout, no card."""


class DeviceError(CardError):
    """A device call failed or moved fewer bytes than asked. errno is the driver's (EIO; 512 = a transfer that timed out),
    None for a short transfer. A timeout or an error after the first 8 MiB of a call is such a short transfer: the driver
    then returns the bytes it had done instead of an errno (short_transfer names it). What part of a failed DMA landed is unknown: recover(), and load the table again if the
    transfer went to the DDR4."""

    def __init__(self, op: str, where: str, errno: int | None, what: str):
        super().__init__(f"{op} {where}: " + (what if errno is None else f"errno {errno} ({what})"))
        self.op, self.errno = op, errno


def device_error(op: str, where: str, e: OSError) -> DeviceError:
    if e.errno == XDMA_ERESTARTSYS:
        return DeviceError(op, where, e.errno, "ERESTARTSYS leaked by the xdma driver: the transfer timed out")
    return DeviceError(op, where, e.errno if e.errno is not None else 0, e.strerror or str(e))


def short_transfer(got: int, n: int, seconds: float) -> str:
    """The text for a call that moved got of n bytes, with the likely cause."""
    s = f"short transfer, {got} of {n} bytes after {seconds:.1f} s"
    if got <= 0 or got % XDMA_PART:
        return s
    frozen = "the process was frozen or stopped (agentctl pause, SIGSTOP)"
    why = f"the transfer timed out, or {frozen}; the time alone does not tell which" if seconds >= XDMA_TIMEOUT_S else \
        f"an engine error, or {frozen}"
    return (f"{s}. Likely cause: {why}, in the part after the first {got >> 20} MiB; the xdma driver then returns the bytes "
            "done, not an errno (see the kernel log)")


class NotCalibrated(CardError):
    """CALIB is not 0xF: no DMA and no GO."""


class NoTable(CardError):
    """No table is loaded (C or NODE_COUNT reads 0): a GO is refused."""


class BatchTimeout(CardError):
    """A batch made no progress. The engine may still be BUSY: recover() before anything else."""


class RecoveryFailed(CardError):
    """ABORT did not bring the engine and km_buf back to idle: only reprogramming recovers."""


class ProgramHung(RuntimeError):
    """program_fpga.sh did not exit after SIGINT and SIGTERM: the board lock is kept (its locked fd is shared
    with the child, which still holds the lock); the user or the controller decides what happens next."""


def ddr4_addr(c: int, line: int = 0) -> int:
    """Global DMA address of channel c's local 64 B line (BASE_c = 0)."""
    if not (0 <= c < NCH and 0 <= line < CHAN_BYTES // 64):
        raise ValueError(f"channel {c} line {line} is outside the DDR4")
    return c * CHAN_BYTES + 64 * line


def sha256_file(path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


# signal.pthread_sigmask is a Python function around this one: Python runs pending handlers when it enters a function, so
# a ^C could be raised before the mask has changed. The C function changes it first.
_sigmask = _signal.pthread_sigmask


class _Gate:
    """The Python handler in front of a signal's own one (module docstring, "Signals"). Python runs it in the main thread
    only. The state is the process's, as signals are: depth, got are touched by the main thread alone; calls, leaving under
    cond."""
    depth = 0                       # > 0: the main thread is inside HeldSignals; signals are noted, not acted on
    got = 0                         # the signals noted, as a mask: bit n for signal n
    calls = 0                       # device calls in progress in other threads
    leaving = False                 # a default action is about to be taken: no other thread starts a call
    cond = threading.Condition()

    def __init__(self, old):
        self.old = old

    def __call__(self, n, frame):
        if _Gate.depth:
            _Gate.got |= 1 << n
        elif callable(self.old):
            self.old(n, frame)
        elif self.old == signal.SIG_DFL:
            self._default(n)

    def _default(self, n):
        with HeldSignals(), _Gate.cond:
            _Gate.leaving = True
            try:
                _Gate.cond.wait_for(lambda: not _Gate.calls)
                signal.signal(n, signal.SIG_DFL)
                signal.raise_signal(n)              # the process ends here; after a SIGTSTP it goes on at SIGCONT
                signal.signal(n, self)
            finally:
                _Gate.leaving = False
                _Gate.cond.notify_all()


def guard_signals() -> None:
    """A _Gate in front of every held signal that is neither ignored nor handled from outside Python. Main thread only."""
    def bare(s):
        h = signal.getsignal(s)
        return h not in (None, signal.SIG_IGN) and not isinstance(h, _Gate)
    while todo := [s for s in HELD_SIGNALS if bare(s)]:         # again if a handler that ran meanwhile set another
        for s in todo:
            signal.signal(s, _Gate(signal.getsignal(s)))


class HeldSignals:
    """with HeldSignals(): the held signals raise nothing and end nothing inside; all that arrived are delivered at the
    end, each one even if the handler of another raises: they are made pending in this thread and unblocked together, and
    Python then runs every handler. block: also blocked in this thread, for a device call. ignored: ignored signals get a
    handler too, so that a child started inside begins with the default action (a handler is not inherited through exec,
    a mask and SIG_IGN are). Outside the main thread, where Python runs no handler, this does nothing."""

    def __init__(self, block=False, ignored=False):
        self.block, self.ignored, self.back, self.mask = block, ignored, [], None

    def __enter__(self):
        self.main = threading.current_thread() is threading.main_thread()
        if not self.main:
            return self
        _Gate.depth += 1
        try:
            guard_signals()
            if self.ignored:
                self.back = [s for s in HELD_SIGNALS if signal.getsignal(s) == signal.SIG_IGN]
                for s in self.back:
                    signal.signal(s, _Gate(signal.SIG_IGN))
            if self.block:
                self.mask = _sigmask(signal.SIG_BLOCK, ())      # read first: the blocking call itself can raise
                _sigmask(signal.SIG_BLOCK, HELD_SIGNALS)
        except BaseException:                       # a handler that had no gate yet
            self.__exit__()
            raise
        return self

    def __exit__(self, *_exc):
        if not self.main:
            return
        try:
            for s in self.back:
                signal.signal(s, signal.SIG_IGN)
            if _Gate.depth == 1 and _Gate.got:
                if self.mask is None:
                    self.mask = _sigmask(signal.SIG_BLOCK, ())
                    _sigmask(signal.SIG_BLOCK, HELD_SIGNALS)
                sent = 0
                while todo := _Gate.got & ~sent:    # each once, as a pending signal is; so a stream of them cannot hold us
                    n = todo.bit_length() - 1
                    signal.raise_signal(n)
                    sent |= 1 << n
                _Gate.got = 0                       # no handler can run between the last test and this line
        finally:
            # depth first, or the signals unblocked here would be noted again; no handler can run between the two lines
            _Gate.depth -= 1
            if self.mask is not None:
                _sigmask(signal.SIG_SETMASK, self.mask)


class _OtherThread:
    """The span of a device call outside the main thread: blocked here, and a default action waits for the end."""

    def __enter__(self):
        with _Gate.cond:
            _Gate.cond.wait_for(lambda: not _Gate.leaving)
            bare = sorted(s.name for s in HELD_SIGNALS if signal.getsignal(s) == signal.SIG_DFL)
            if bare:
                raise CardError(f"device call refused outside the main thread: {', '.join(bare)} would end the process inside "
                                "it; call km_card.guard_signals() in the main thread first")
            _Gate.calls += 1
        self.mask = signal.pthread_sigmask(signal.SIG_BLOCK, HELD_SIGNALS)

    def __exit__(self, *_exc):
        with _Gate.cond:
            _Gate.calls -= 1
            _Gate.cond.notify_all()
        signal.pthread_sigmask(signal.SIG_SETMASK, self.mask)


def _device_call():
    return HeldSignals(block=True) if threading.current_thread() is threading.main_thread() else _OtherThread()


class KmCardBase:
    """The kmer protocol on the primitives rd, wr, _dma_w, _dma_r and the host clock (monotonic_ns, sleep). KmCard
    implements them on the XDMA devices, KmFakeCard on a register model.

    _dma_w(gaddr, data) -> bytes written and _dma_r(gaddr, n) -> bytes are ONE device call of at most DMA_CHUNK bytes and
    may raise OSError. Callers use dma_w / dma_r, which split, check CALIB and the address map, hold the signals back
    during each call, and turn an OSError or a short count into a DeviceError."""

    # host clock; the fake replaces both with its own virtual clock
    def monotonic_ns(self) -> int:
        return time.monotonic_ns()

    def sleep(self, s: float) -> None:
        time.sleep(s)

    def host_boot_id(self) -> str:
        """The host's boot id: a reboot of labhost means the card may have been reset and reprogrammed."""
        with open("/proc/sys/kernel/random/boot_id") as f:
            return f.read().strip()

    # -- registers and DMA -----------------------------------------------------------------------------------
    def rd64(self, lo: int) -> int:
        return self.rd(lo) | (self.rd(lo + 4) << 32)

    def kb_rd(self, off: int) -> int:
        return self.rd(KBUF_BAR + off)

    def kb_wr(self, off: int, v: int) -> None:
        self.wr(KBUF_BAR + off, v)

    def _dma_range(self, what: str, gaddr: int, n: int, ring: int, ring_beats: int) -> None:
        if gaddr % BEAT or n % BEAT:
            raise ValueError(f"{what} {gaddr:#x}+{n}: not whole {BEAT} B beats")
        if not (0 <= gaddr <= gaddr + n <= NCH * CHAN_BYTES or ring <= gaddr <= gaddr + n <= ring + ring_beats * BEAT):
            raise ValueError(f"{what} {gaddr:#x}+{n}: neither in the DDR4 nor in the ring of this direction")

    def _dma_call(self, what: str, gaddr: int, n: int, fn, *a):
        """One device call: CALIB read first, HELD_SIGNALS held back until it has returned."""
        c = self.rd(CSR_CALIB)
        if c != 0xF:
            raise NotCalibrated(f"{what} refused: CALIB reads {c:#x}, not 0xF")
        where = f"at {gaddr:#x}, {n} bytes"
        t0 = time.monotonic()
        try:
            with _device_call():
                r = fn(*a)
        except OSError as e:
            raise device_error(what, where, e) from e
        got = r if isinstance(r, int) else len(r)
        if got != n:                    # an error to explain, never resumed
            raise DeviceError(what, where, None, short_transfer(got, n, time.monotonic() - t0))
        return r

    def dma_w(self, gaddr: int, data) -> None:
        """H2C to the DDR4 or the input ring, any length in whole beats; refused unless CALIB reads 0xF."""
        src = memoryview(data).cast("B")
        self._dma_range("H2C DMA", gaddr, len(src), IN_RING, IN_BEATS)
        for off in range(0, len(src), DMA_CHUNK):
            piece = src[off:off + DMA_CHUNK]
            self._dma_call("H2C DMA", gaddr + off, len(piece), self._dma_w, gaddr + off, piece)

    def dma_r(self, gaddr: int, n: int) -> bytes:
        """C2H from the DDR4 or the output ring, any length in whole beats; refused unless CALIB reads 0xF."""
        self._dma_range("C2H DMA", gaddr, n, OUT_RING, OUT_BEATS)
        parts = []
        for off in range(0, n, DMA_CHUNK):
            k = min(DMA_CHUNK, n - off)
            parts.append(self._dma_call("C2H DMA", gaddr + off, k, self._dma_r, gaddr + off, k))
        return parts[0] if len(parts) == 1 else b"".join(parts)

    def _poll(self, cond, timeout_s: float, poll_s: float = 20e-6) -> bool:
        """cond() until true, at most timeout_s; always evaluated once more after the deadline."""
        t_end = self.monotonic_ns() + int(timeout_s * 1e9)
        while True:
            late = self.monotonic_ns() >= t_end
            if cond():
                return True
            if late:
                return False
            self.sleep(poll_s)

    # -- identity and clock ----------------------------------------------------------------------------------
    def identify(self) -> dict:
        """The identity registers. CardError unless this is a kmer bitstream with the km_buf this module drives."""
        magic = self.rd(CSR_MAGIC)
        if magic != KM_MAGIC:
            raise CardError(f"MAGIC reads {magic:#010x}, not {KM_MAGIC:#010x}: not a kmer bitstream")
        kid, caps = self.kb_rd(KB_ID), self.kb_rd(KB_CAPS)
        if (kid, caps) != (KBUF_ID_VALUE, KBUF_CAPS_VALUE):
            raise CardError(f"km_buf reads ID {kid:#010x} CAPS {caps:#010x}, not {KBUF_ID_VALUE:#010x} "
                            f"{KBUF_CAPS_VALUE:#010x}")
        return {"magic": magic, "version": self.rd(CSR_VERSION), "calib": self.rd(CSR_CALIB), "kb_id": kid,
                "kb_caps": caps, "uptime": self.uptime(), "go_count": self.rd(CSR_GO_COUNT),
                "boot_id": self.host_boot_id()}

    def wait_calib(self, timeout_s: float = 10.0) -> int:
        """CALIB until all four channels read calibrated (0xF), at most timeout_s; returns the last value."""
        last = [0]

        def ok():
            last[0] = self.rd(CSR_CALIB)
            return last[0] == 0xF
        self._poll(ok, timeout_s, 0.1)
        return last[0]

    def scratch_ok(self) -> bool:
        for v in (0xA5A55A5A, 0x5A5AA5A5):
            self.wr(CSR_SCRATCH, v)
            if self.rd(CSR_SCRATCH) != v:
                return False
        return True

    def uptime(self) -> int:
        """UPTIME without a torn read: HI is not latched on a LO read and LO wraps every 17.2 s at 250 MHz, so HI is
        read on both sides of LO, and LO again if HI moved."""
        h1 = self.rd(CSR_UPTIME + 4)
        lo = self.rd(CSR_UPTIME)
        h2 = self.rd(CSR_UPTIME + 4)
        if h2 != h1:
            lo = self.rd(CSR_UPTIME)
        return (h2 << 32) | lo

    def measure_f_aclk(self, seconds: float = 1.0) -> float:
        """f_aclk = delta UPTIME / delta t_host over >= `seconds` of time.monotonic_ns (MEASUREMENT "Clocks");
        each UPTIME read is bracketed by two host clock reads and stamped at their midpoint."""
        def sample():
            a = self.monotonic_ns()
            u = self.uptime()
            b = self.monotonic_ns()
            return u, (a + b) / 2

        u0, t0 = sample()
        self.sleep(seconds)
        u1, t1 = sample()
        while t1 - t0 < seconds * 1e9:
            self.sleep((seconds * 1e9 - (t1 - t0)) / 1e9)
            u1, t1 = sample()
        return (u1 - u0) / ((t1 - t0) / 1e9)

    # -- configuration ---------------------------------------------------------------------------------------
    def _need_idle(self, what: str) -> None:
        st = self.status()
        if st["BUSY"]:
            raise CardError(f"{what} refused: the engine is BUSY (STATUS {st['raw']:#x})")

    def write_cfg(self, values: dict) -> None:
        """Write configuration registers (names of CFG_REGS) in the given order, then read every one back."""
        for name, v in values.items():
            if name not in CFG_REGS:
                raise ValueError(f"no configuration register {name!r}")
            if not 0 <= v < 1 << CFG_REGS[name][1]:
                raise ValueError(f"{name} = {v} does not fit its {CFG_REGS[name][1]}-bit register")
        self._need_idle("configuration write")
        for name, v in values.items():
            off, bits = CFG_REGS[name]
            self.wr(off, v & M32)
            if bits > 32:
                self.wr(off + 4, v >> 32)
        for name, v in values.items():
            off, bits = CFG_REGS[name]
            got = self.rd64(off) if bits > 32 else self.rd(off)
            if got != v:
                raise CardError(f"{name} reads back {got:#x}, not {v:#x} (STATUS {self.status()['raw']:#x})")

    def write_taxonomy(self, parent) -> int:
        """parent[node] into the engine's parent array: a dict {node: parent} (only its nodes are written) or a sequence
        indexed by node. The array cannot be read back: TAX_ADDR is checked after every run of consecutive nodes, which
        proves the number of writes, not their data (MEASUREMENT "Table load and readback" 3). Returns the count."""
        items = sorted(parent.items()) if isinstance(parent, dict) else list(enumerate(parent))
        items = [(int(i), int(p)) for i, p in items]
        for i, p in items:
            if not (0 <= i < TAX_NODES and 0 <= p < TAX_NODES):
                raise ValueError(f"taxonomy node {i} with parent {p} does not fit the 2^18-entry parent array")
        self._need_idle("taxonomy write")
        nxt = None

        def check():
            got = self.rd(CSR_TAX_ADDR)
            if nxt is not None and got != nxt % TAX_NODES:
                raise CardError(f"TAX_ADDR reads {got} after the write of node {nxt - 1}: parent writes were lost")
        for i, p in items:
            if i != nxt:
                check()
                self.wr(CSR_TAX_ADDR, i)
            self.wr(CSR_TAX_DATA, p)
            nxt = i + 1
        check()
        return len(items)

    # -- status and counters ---------------------------------------------------------------------------------
    def status(self) -> dict:
        """STATUS decoded: raw, every STATUS_BITS name (0 / 1) and AB_ST (0 idle, 1 closing AR, 2 reset, 3 tail)."""
        v = self.rd(CSR_STATUS)
        return {"raw": v, **{n: (v >> b) & 1 for n, b in STATUS_BITS.items()}, "AB_ST": (v >> ST_AB_ST) & 3}

    def buf_status(self) -> dict:
        """km_buf's KB_STATUS decoded, with its pointers and counts."""
        v, b = self.kb_rd(KB_STATUS), self.kb_rd(KB_BATCHES)
        return {"raw": v, **{n: (v >> i) & 1 for n, i in KBUF_STATUS_BITS.items()},
                "LOOPBACK": self.kb_rd(KB_CTRL) & 1, "IN_HEAD": self.kb_rd(KB_IN_HEAD),
                "IN_TAIL": self.kb_rd(KB_IN_TAIL), "IN_WR": self.kb_rd(KB_IN_WR), "BATCHES": b & 0xFFFF,
                "QUEUED": (b >> 16) & 7, "OUT_HEAD": self.kb_rd(KB_OUT_HEAD), "OUT_TAIL": self.kb_rd(KB_OUT_TAIL),
                "LAST_HEAD": self.kb_rd(KB_LAST_HEAD), "LAST_BYTES": self.kb_rd(KB_LAST_INFO) & 0x3F,
                "TLASTS": self.kb_rd(KB_TLASTS)}

    def counters(self) -> dict:
        """The engine counters of the last batch; per-channel ones as lists of four. Refused while BUSY (they move, and
        a LO / HI pair can tear)."""
        self._need_idle("counter read")
        r = {n: self.rd64(o) for n, o in COUNTERS64.items()}
        r.update({n: self.rd(o) for n, o in COUNTERS32.items()})
        r.update({n: [self.rd64(o + 8 * c) for c in range(NCH)] for n, o in CHAN_COUNTERS64.items()})
        r.update({n: [self.rd(o + 4 * c) for c in range(NCH)] for n, o in CHAN_COUNTERS32.items()})
        return r

    # -- one batch (docs/rtl.md 13.4) ------------------------------------------------------------------------
    def _batch_preconditions(self) -> dict:
        c = self.rd(CSR_CALIB)
        if c != 0xF:
            raise NotCalibrated(f"GO refused: CALIB reads {c:#x}, not 0xF")
        if self.rd(CSR_C) == 0 or self.rd(CSR_NODE_COUNT) == 0:
            raise NoTable("GO refused: no table is loaded (C or NODE_COUNT is 0)")
        self._need_idle("GO")
        b = self.buf_status()
        bad = [n for n in (*KBUF_STICKY, "FLUSHING", "LOOPBACK") if b[n]]
        if b["IN_ACTIVE"] or b["QUEUED"] or not b["IN_HEAD"] == b["IN_TAIL"] == b["IN_WR"]:
            bad.append("input left in the ring")
        if b["OUT_HEAD"] != b["OUT_TAIL"] or (b["TLASTS"] - b["BATCHES"]) & 0xFFFF:
            bad.append("output of an earlier batch left")
        if bad:
            raise CardError(f"GO refused: km_buf is not clean ({', '.join(bad)}): recover() first; {b}")
        return b

    def run_batch(self, packed: bytes, n_frags: int, trace: bool, timeout_s: float = 10.0) -> tuple[bytes, dict]:
        """One batch: n_frags fragments packed as docs/arch.md 10.1 (their number is not checked here). Returns
        (the record stream, info); info has status, buf, counters, go_count, t_go, input_beats, seconds and
        expected_bytes (16 per fragment, None with trace).

        Error bits of a batch that completed (info["status"], info["buf"]) and a record stream of another length are
        returned, not raised: the caller judges them. A set km_buf error bit makes the next run_batch refuse.
        WR_LAG in info["buf"] means the stream may have carried stale input: the records of that batch are not to be used,
        however right they look. BatchTimeout after timeout_s without progress (beats moved by the host or taken by the
        card), DeviceError when a device call fails; recover() is then the caller's next step."""
        n = memoryview(packed).nbytes
        if not 0 <= n_frags <= M32 or (n_frags == 0) != (n == 0) or n % 8:
            raise ValueError(f"{n} bytes for {n_frags} fragments: not a packed batch")
        src = memoryview(packed).cast("B") if n % BEAT == 0 else memoryview(bytes(packed) + bytes(-n % BEAT))
        beats = len(src) // BEAT
        b = self._batch_preconditions()
        self.write_cfg({"N_FRAGS": n_frags, "CTRL": int(bool(trace))})
        t0 = self.monotonic_ns()
        go0 = self.rd(CSR_GO_COUNT)
        self.wr(CSR_GO, 1)
        if self.rd(CSR_GO_COUNT) != (go0 + 1) & M32:
            st = self.status()
            if st["CALIB_ERR"]:
                raise NotCalibrated(f"the card refused GO: CALIB_ERR (STATUS {st['raw']:#x})")
            raise CardError(f"the card refused GO (STATUS {st['raw']:#x})")

        head, sent, tail, out = b["IN_HEAD"], 0, b["OUT_TAIL"], []
        taken, done, last = b["IN_TAIL"], False, None
        # the count goes first: km_buf streams nothing without one
        if beats:
            self.kb_wr(KB_BATCH_BEATS, beats)
        t_move = self.monotonic_ns()
        while True:
            now_taken = self.kb_rd(KB_IN_TAIL)
            moved, taken = now_taken != taken, now_taken
            if (head - taken) & M32 > IN_BEATS:
                raise CardError(f"KB_IN_TAIL reads {taken:#x} with IN_HEAD at {head:#x}: impossible for a sane km_buf")
            if sent < beats:
                k = min(CHUNK_BEATS, beats - sent, IN_BEATS - head % IN_BEATS)
                if IN_BEATS - ((head - taken) & M32) >= k:
                    self.dma_w(IN_RING + head % IN_BEATS * BEAT, src[sent * BEAT:(sent + k) * BEAT])
                    head, sent, moved = (head + k) & M32, sent + k, True
                    self.kb_wr(KB_IN_HEAD, head)
            avail = (self.kb_rd(KB_OUT_HEAD) - tail) & M32
            if avail > OUT_BEATS:
                raise CardError(f"KB_OUT_HEAD is {avail} beats past OUT_TAIL, more than the ring holds: impossible for a "
                                f"sane km_buf")
            if avail:
                k = min(avail, OUT_BEATS - tail % OUT_BEATS)
                out.append(self.dma_r(OUT_RING + tail % OUT_BEATS * BEAT, k * BEAT))
                tail, moved = (tail + k) & M32, True
                self.kb_wr(KB_OUT_TAIL, tail)
            # DONE, then the batch's own tlast, then the drain: DONE can rise while the last beat is still on its way to
            # km_buf, and KB_LAST_HEAD then still holds the previous batch's value (= OUT_TAIL)
            done = done or bool(self.status()["DONE"])
            if done and beats and last is None and self.kb_rd(KB_TLASTS) == (b["TLASTS"] + 1) & M32:
                last = self.kb_rd(KB_LAST_HEAD), self.kb_rd(KB_LAST_INFO) & 0x3F
            if done and sent == beats and (not beats or (last and tail == last[0]
                                                         and taken == head)):
                break
            now = self.monotonic_ns()
            if moved:
                t_move = now
            elif now - t_move > timeout_s * 1e9:
                raise BatchTimeout(f"no progress for {timeout_s} s: {sent} of {beats} input beats sent, "
                                   f"{sum(map(len, out))} output bytes read, STATUS {self.status()}, "
                                   f"km_buf {self.buf_status()}; recover() before the next batch")
            else:
                self.sleep(20e-6)
        rec = b"".join(out)
        if last:
            rec = rec[:max(0, len(rec) - BEAT + last[1])]
        return rec, {"n_frags": n_frags, "trace": bool(trace), "input_beats": beats,
                     "expected_bytes": None if trace else 16 * n_frags, "go_count": (go0 + 1) & M32,
                     "t_go": self.rd64(CSR_T_GO), "seconds": (self.monotonic_ns() - t0) / 1e9,
                     "status": self.status(), "buf": self.buf_status(), "counters": self.counters()}

    def recover(self, timeout_s: float = 1.0) -> dict:
        """docs/rtl.md 13.4 "Recovery": ABORT, BUSY = 0, ABORT again, BUSY = 0 and FLUSHING = 0, ring counts 0. Every
        pwrite / pread must have returned before the second ABORT: those of this object are synchronous; a caller that
        runs another process on the card stops it and waits for it first. Also the start-of-session cleanup.
        RecoveryFailed if the card does not become idle within timeout_s per step."""
        before = self.status()
        t0 = self.monotonic_ns()

        def abort(what, cond):
            self.wr(CSR_ABORT, 1)
            self.rd(CSR_STATUS)     # not judged: for one cycle after an ABORT of an idle engine BUSY still reads 0 (docs/rtl.md 2.5, erratum)
            if not self._poll(cond, timeout_s):
                raise RecoveryFailed(f"{what} within {timeout_s} s: only reprogramming recovers; STATUS "
                                     f"{self.status()}, km_buf {self.buf_status()}")

        def idle():
            return not self.status()["BUSY"]
        abort("the first ABORT did not clear BUSY", idle)
        first = self.status()
        abort("the second ABORT did not clear BUSY and FLUSHING",
              lambda: idle() and not self.kb_rd(KB_STATUS) & 1)
        b = self.buf_status()
        left = {n: b[n] for n in ("IN_HEAD", "IN_WR", "OUT_HEAD", "QUEUED", *KBUF_STICKY) if b[n]}
        if left:
            raise RecoveryFailed(f"km_buf is not empty after the flush: {left}: only reprogramming recovers")
        return {"before": before, "abort_tail": first["ABORT_TAIL"], "seconds": (self.monotonic_ns() - t0) / 1e9,
                "status": self.status(), "buf": b}


# plain pread(2) into memory of our own: os.pread allocates its buffer itself, at any alignment
_libc_pread = ctypes.CDLL(None, use_errno=True).pread
_libc_pread.restype = ctypes.c_ssize_t
_libc_pread.argtypes = (ctypes.c_int, ctypes.c_void_p, ctypes.c_size_t, ctypes.c_int64)


def pread_at(fd: int, addr: int, n: int, off: int) -> int:
    r = _libc_pread(fd, addr, n, off)
    if r < 0:
        e = ctypes.get_errno()
        raise OSError(e, os.strerror(e))
    return r


class KmCard(KmCardBase):
    """The real BCU-1525 (XDMA character devices on labhost). See the module docstring for the rules. The board
    lock is always taken (there is no lock-free path; the tests use KmFakeCard)."""

    program_timeout_s = 1800.0      # program_fpga.sh (remove, JTAG, rescan) normally takes about a minute
    program_grace_s = 60.0          # after SIGINT, and again after SIGTERM

    def __init__(self, bit=None, expect_sha256=None, program_log=None, dev="/dev/xdma0", log=None,
                 program_fpga=None):
        self.dev, self._log, self.program_fpga = dev, log or (lambda s: print(s, flush=True)), \
            (program_fpga if program_fpga is not None else str(site_paths().program_fpga))
        self.u = self.h2c = self.c2h = None
        self._bounce = None
        self._keep_lock = False
        self.lock = None
        self._need_checkout()                        # 0. no checkout, no card
        if threading.current_thread() is threading.main_thread():
            guard_signals()
        self.lock = self._take_lock()                # 1. the board lock, before any device
        try:
            if bit is not None:                       # 2. program inside this hold (the child inherits the fd)
                self._program_only(bit, expect_sha256, program_log)
            self._open()                              # 3. only now the devices
        except BaseException:
            try:
                self.close()
            except DeviceError as e:                  # the first error is the one to report
                self._log(f"close: {e}")
            raise

    @staticmethod
    def _need_checkout():
        """The owner's rule "no checkout, no card": `cardctl exec` refuses without this project's checkout and tells its
        child the card and the project in CARDCTL_CARD / CARDCTL_PROJECT."""
        card, project = os.environ.get("CARDCTL_CARD"), os.environ.get("CARDCTL_PROJECT")
        if (card, project) != (CARDCTL_CARD, CARDCTL_PROJECT):
            raise NoCheckout(f"refused: this is not running under `cardctl exec {CARDCTL_CARD} --project {CARDCTL_PROJECT} "
                             f"-- ...` (CARDCTL_CARD {card!r}, CARDCTL_PROJECT {project!r}): no checkout, no card")

    # -- lock and programming -------------------------------------------------------------------------------
    def _take_lock(self):
        lock_dir = str(site_paths().board_lock_dir)
        tool = Path(lock_dir) / "board_lock.py"
        if not tool.is_file():
            print(f"board tooling not found: {tool} "
                  "(set KM_BOARD_LOCK_DIR / KM_PROGRAM_FPGA / KM_PCIE_HELPER)", file=sys.stderr, flush=True)
            raise SystemExit(2)
        sys.path.insert(0, lock_dir)
        try:
            import board_lock as BL                    # noqa: N814 (imported here: never at module import)
        finally:
            sys.path.remove(lock_dir)
        lk = BL.BoardLock(tool="kmer km_card.py")
        try:
            return lk.acquire()                        # refuses if another tool holds it; never kills anyone
        except BL.BoardLockError as e:
            raise CardError(f"board lock: {e}") from None

    def _program_only(self, bit, expect_sha256, program_log, wait_devices=True):
        """program_fpga.sh --expect-sha256 <sha> <bit> in its own session, inheriting this process's locked fd.
        On a timeout or ^C: SIGINT to its process group once, wait program_grace_s, then SIGTERM once, wait again
        (its EXIT trap rescans the endpoint). Never SIGKILL. If it still has not exited it is not reaped: raise
        ProgramHung and keep the lock (close() will not release it)."""
        if not expect_sha256:
            raise CardError("programming needs --expect-sha256")
        if not program_log:
            raise CardError("programming needs a program log (its PROGRAM_OK line is the success check)")
        got = sha256_file(bit)
        if got != expect_sha256.lower():
            raise CardError(f"sha256 of {bit} is {got}, not {expect_sha256}: nothing programmed")
        cmd = [str(self.program_fpga), "--expect-sha256", expect_sha256, str(bit)]
        self._log("program: " + " ".join(cmd))
        with open(program_log, "a") as lf:
            lf.write(f"$ {' '.join(cmd)}\n")
            lf.flush()
            start = os.fstat(lf.fileno()).st_size            # what this run prints comes after here
            # The lock is kept from before the child exists until it has been reaped: no ^C at any point can
            # release it under a running program_fpga.sh (close() honours _keep_lock). A signal that arrives inside
            # Popen, after the fork, would lose the child's Popen object: HeldSignals keeps it until `p` is assigned.
            self._keep_lock = True
            p, sent, interrupted, no_child = None, [], None, True
            try:
                try:
                    with HeldSignals(ignored=True):
                        no_child = False
                        try:
                            p = subprocess.Popen(cmd, env=self.lock.child_env(), pass_fds=self.lock.pass_fds(),
                                                 stdin=subprocess.DEVNULL, stdout=lf, stderr=subprocess.STDOUT,
                                                 start_new_session=True)
                        except OSError as e:                 # Popen reaps a child whose exec failed
                            no_child = True
                            raise CardError(f"{cmd[0]} did not start ({e}): nothing programmed") from e
                    p.wait(timeout=self.program_timeout_s)
                except (subprocess.TimeoutExpired, KeyboardInterrupt) as e:
                    if p is None:
                        raise
                    interrupted = e
                    for sig in (signal.SIGINT, signal.SIGTERM):
                        try:
                            os.killpg(p.pid, sig)
                            sent.append(sig.name)
                        except ProcessLookupError:
                            pass
                        try:
                            p.wait(timeout=self.program_grace_s)
                            break
                        except subprocess.TimeoutExpired:
                            continue
                        except KeyboardInterrupt as e2:      # a second ^C: go on to SIGTERM, never further
                            interrupted = e2
                            continue
            finally:
                if no_child or (p is not None and p.poll() is not None):     # no child, or exited (poll reaps it)
                    self._keep_lock = False
                else:
                    pid = p.pid if p is not None else "unknown"
                    msg = (f"PROGRAM_HUNG pid={pid} — lock kept; see {program_log} and dmesg (program_fpga.sh "
                           f"still running after {' then '.join(sent) or 'no signal'}; it was not killed)")
                    lf.write(msg + "\n")
                    self._log(msg)
                    raise ProgramHung(msg)
            lf.write(f"# exit {p.returncode}" + (f" after {' then '.join(sent)}" if sent else "") + "\n")
        with open(program_log, "rb") as f:                   # an earlier run's PROGRAM_OK does not count
            f.seek(start)
            out = f.read().decode(errors="replace")
        if interrupted is not None:
            if isinstance(interrupted, KeyboardInterrupt):
                raise interrupted
            raise CardError(f"program_fpga.sh timed out after {self.program_timeout_s:.0f} s; exit {p.returncode} "
                            "after SIGINT/SIGTERM: the resident bitstream is unknown")
        if p.returncode != 0 or "PROGRAM_OK" not in out:
            raise CardError(f"program_fpga.sh exit {p.returncode} without PROGRAM_OK: the resident bitstream is "
                            f"unknown; read its output ({program_log}) before anything touches the board")
        if not wait_devices:
            return
        # the rescan re-creates the device nodes: wait for them
        t_end = time.monotonic() + 30
        while not all(os.path.exists(f"{self.dev}{s}") for s in ("_user", "_h2c_0", "_c2h_0")):
            if time.monotonic() > t_end:
                raise CardError(f"{self.dev}_* did not come back after the rescan: check dmesg and lspci -d 10ee:")
            time.sleep(0.2)

    def _open(self):
        for s in ("_user", "_h2c_0", "_c2h_0"):
            if not os.path.exists(f"{self.dev}{s}"):
                raise CardError(f"no {self.dev}{s}: if labhost rebooted the user must run "
                                f"sudo -n {site_paths().pcie_helper} load; "
                                "explain (dmesg, lock state) before anything else touches the board")
        self.u = self._os_open("_user", os.O_RDWR)       # each recorded at once: close() closes what was opened
        self.h2c = self._os_open("_h2c_0", os.O_WRONLY)
        self.c2h = self._os_open("_c2h_0", os.O_RDONLY)
        self._map_bounce()

    def _os_open(self, suffix, flags):
        try:
            return os.open(self.dev + suffix, flags)
        except OSError as e:
            raise device_error("open", self.dev + suffix, e) from e

    def _map_bounce(self):
        self._bounce = mmap.mmap(-1, DMA_CHUNK)       # anonymous mapping: page-aligned by construction
        self._bounce_addr = ctypes.addressof(ctypes.c_char.from_buffer(self._bounce))

    # -- primitives ------------------------------------------------------------------------------------------
    def rd(self, addr: int) -> int:
        try:
            b = os.pread(self.u, 4, addr)
        except OSError as e:
            raise device_error("CSR read", f"at {addr:#x}", e) from e
        if len(b) != 4:
            raise DeviceError("CSR read", f"at {addr:#x}", None, f"{len(b)} of 4 bytes")
        return int.from_bytes(b, "little")

    def wr(self, addr: int, v: int) -> None:
        try:
            n = os.pwrite(self.u, int(v & M32).to_bytes(4, "little"), addr)
        except OSError as e:
            raise device_error("CSR write", f"at {addr:#x}", e) from e
        if n != 4:
            raise DeviceError("CSR write", f"at {addr:#x}", None, f"{n} of 4 bytes")

    def _dma_w(self, gaddr: int, data) -> int:
        """One H2C pwrite from the page-aligned buffer."""
        n = len(data)
        self._bounce[:n] = data
        with memoryview(self._bounce) as mv:
            return os.pwrite(self.h2c, mv[:n], gaddr)

    def _dma_r(self, gaddr: int, n: int) -> bytes:
        """One C2H pread into the page-aligned buffer."""
        return self._bounce[:pread_at(self.c2h, self._bounce_addr, n, gaddr)]

    def close(self) -> None:
        """Close the devices, then release the board lock (last) — unless programming hung (ProgramHung): then
        the lock is left held (the hung child shares the locked file description)."""
        err = None
        try:
            for name in ("u", "h2c", "c2h"):
                fd = getattr(self, name)
                setattr(self, name, None)
                if fd is not None:
                    try:
                        os.close(fd)
                    except OSError as e:
                        err = err or device_error("close", f"{self.dev} {name}", e)
            if self._bounce is not None:
                self._bounce.close()
                self._bounce = None
        finally:
            lk, self.lock = getattr(self, "lock", None), None
            if lk is not None and not getattr(self, "_keep_lock", False):
                lk.release()
        if err is not None:
            raise err
