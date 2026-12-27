# SPDX-License-Identifier: Apache-2.0
"""The simulated shell as a card (kmer Gate 2 Task 11b): km_card's protocol over the socket of tb/tb_km_live.sv.

    with LiveSim(binary, log) as sim:
        card = SimCard(sim.sock)            # km_card.KmCardBase unchanged; km_host: --backend sim:<sim.sock>
        ...
    sim.info                                # INFO_FIELDS, read before the end

SimCard implements KmCardBase's primitives rd, wr, _dma_w, _dma_r and its host clock. KmCard's own primitives (pread / pwrite on
/dev/xdma0_*), its lock and its programming are not in this path.
Three connections stand for the three device files: registers, H2C and C2H of different threads run at the same time.

Time. The simulated clock runs on while no request is there, at some 5,000 to 13,000 cycles per second of wall time (sim.rate()),
20,000 to 50,000 times slower than the card. The tools' limits (1 s for a recovery, 10 s without progress, 0.1 s for "nothing moves")
are meant for the card. So this host clock runs SLOW = 30 times slower than wall time: 1 s of it is 30 s of wall time or some 300,000
cycles, long enough for any transfer here and short enough that a hang ends in minutes. The limits stay as the tools set them. No
time measured here says anything about the card. km_host has its own clock (wall time); it gets --timeout-s instead.
"""
from __future__ import annotations

import os
import shutil
import socket
import struct
import subprocess
import tempfile
import threading
import time
from pathlib import Path

import km_card as K

RD, WR, H2C, C2H, INFO, QUIT, SET = 1, 2, 3, 4, 5, 6, 7
INFO_FIELDS = ("cycles", "reg_accesses", "reg_during_dma", "h2c", "c2h", "both_dma_cycles", "ddr4_wr_bytes", "ddr4_rd_bytes",
               "ddr4_unwritten_read", "dma_before_calib", "out_of_map", "h2c_slverr", "c2h_slverr", "ar_total", "closing_beats",
               "unloaded0", "unloaded1", "unloaded2", "unloaded3", "ring_full_cycles", "c2h_max", "c2h_end_max", "h2c_on", "c2h_on",
               "h2c_orphans", "c2h_orphans")
# The host's pace in cycles, two one-off commands, and the GO_COUNT of a batch with a memory fault (tb_km_live.sv)
SETTINGS = {"reg_delay": 0, "h2c_hold": 1, "c2h_hold": 2, "wait_full": 3, "clear_max": 4, "slverr_go": 5, "block_go": 6}


class SimGone(K.CardError):
    """The simulation has ended: its log says why."""


class _File:
    def __init__(self, path):
        self.s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.s.connect(str(path))
        self.lock = threading.Lock()

    def _get(self, n) -> bytes:
        b = bytearray()
        while len(b) < n:
            p = self.s.recv(min(n - len(b), 1 << 20))
            if not p:
                raise SimGone("the simulation has ended")
            b += p
        return bytes(b)

    def call(self, op, value, addr, n, data=b"") -> tuple[int, int, bytes]:
        with self.lock:
            try:
                self.s.sendall(struct.pack("<IIQQ", op, value, addr, n))
                if len(data):
                    self.s.sendall(data)
                status, v = struct.unpack("<qQ", self._get(16))
                back = self._get(n) if op == C2H and status == n else self._get(8 * v) if op == INFO else b""
            except (BrokenPipeError, ConnectionResetError) as e:
                raise SimGone("the simulation has ended") from e
        return status, v, back


class SimCard(K.KmCardBase):
    SLOW = 30

    def monotonic_ns(self) -> int:
        return time.monotonic_ns() // self.SLOW

    def sleep(self, s: float) -> None:
        time.sleep(s * self.SLOW)

    def __init__(self, sock):
        self.user, self.h2c, self.c2h = (_File(sock) for _ in range(3))

    def rd(self, addr: int) -> int:
        return self.user.call(RD, 0, addr, 4)[1]

    def wr(self, addr: int, v: int) -> None:
        self.user.call(WR, int(v) & K.M32, addr, 4)

    def _dma_w(self, gaddr: int, data) -> int:
        st, _, _ = self.h2c.call(H2C, 0, gaddr, len(data), data)
        if st < 0:
            raise OSError(-st, os.strerror(-st))
        return st

    def _dma_r(self, gaddr: int, n: int) -> bytes:
        st, _, b = self.c2h.call(C2H, 0, gaddr, n)
        if st < 0:
            raise OSError(-st, os.strerror(-st))
        return b

    def info(self) -> dict:
        b = self.user.call(INFO, 0, 0, 0)[2]
        return dict(zip(INFO_FIELDS, struct.unpack(f"<{len(b) // 8}Q", b), strict=True))

    def set(self, **kw) -> None:
        for k, v in kw.items():
            self.user.call(SET, int(v), SETTINGS[k], 0)

    def close(self) -> None:
        for f in (self.user, self.h2c, self.c2h):
            f.s.close()


class LiveSim:
    """One simulator process. Its end is judged by finish(): asked to stop, exit 0, and its PASS line in the log."""

    def __init__(self, binary, log, *, seed=1, idle_s=600, plus=()):
        self.log, self.dir = Path(log), Path(tempfile.mkdtemp(prefix="km_live_", dir="/dev/shm"))
        self.sock, self.info = self.dir / "card", None
        cmd = [str(binary), f"+sock={self.sock}", f"+idle={idle_s}", f"+verilator+seed+{seed}", *plus]
        with open(self.log, "w") as f:
            f.write(f"# {' '.join(cmd)}\n")
            f.flush()
            self.p = subprocess.Popen(cmd, stdout=f, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL)
        self.t0 = time.monotonic()
        while not self._listens():
            if self.p.poll() is not None or time.monotonic() - self.t0 > 60:
                self.stop()
                raise SimGone(f"the simulation did not start: {self.tail()}")
            time.sleep(0.02)
        self.t0 = time.monotonic()

    def _listens(self) -> bool:
        """The socket's file alone does not say so: it is there from bind() on, before listen()."""
        try:
            _File(self.sock).s.close()
        except (FileNotFoundError, ConnectionRefusedError):
            return False
        return True

    def tail(self) -> str:
        return self.log.read_text(errors="replace")[-600:]

    def finish(self) -> str:
        """-> the PASS line."""
        c = SimCard(self.sock)
        self.info = {**c.info(), "wall_s": round(time.monotonic() - self.t0, 2)}
        c.user.call(QUIT, 0, 0, 0)
        c.close()
        rc = self.p.wait(60)
        lines = [x for x in self.log.read_text().splitlines() if x.startswith("PASS tb_km_live ")]
        if rc or len(lines) != 1:
            raise SimGone(f"the simulation ended with {rc}: {self.tail()}")
        return lines[0]

    def rate(self) -> float:
        return self.info["cycles"] / self.info["wall_s"]

    def stop(self):
        if self.p.poll() is None:
            self.p.kill()               # our own child
            self.p.wait()
        shutil.rmtree(self.dir, ignore_errors=True)

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        self.stop()
