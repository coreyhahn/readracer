# SPDX-License-Identifier: Apache-2.0
# Provenance: the idea and the outer shape (a register-level double with a virtual host clock, FakeProtocolError on a
#   broken board rule, fault injections) are derived 2026-12-21 from cores/hbm_sweep/sw/hs_fake_card.py of this
#   repository; the register model, the rings and the engine are new.
"""Register-level test double of the kmer card: km_csr, km_buf, the four DDR4 channels and an engine that answers from
the model (docs/rtl.md 2.3, 2.5, 13). For the host tools' tests; never used against a board.

It implements KmCardBase's primitives and the host clock (virtual: every register access costs `csr_ns`, a DMA
n / dma_gbps ns), so km_card, km_load and what is built on them run unchanged.

What it models
- Memory: what dma_w stored, by 64 B line. The engine looks up in THOSE bytes through the CSRs the host wrote (C, VMASK,
  L_c, S_c, BASE_c, MAH, the parent array), with ref/kmer's classifier. A host that writes a wrong image or a wrong CSR
  gets wrong records, and a lookup of a line never written raises FakeProtocolError.
- km_buf: input is streamed only while a batch count is active; without one the beats wait in the ring. Doorbell checks,
  WR_LAG, the batch queue, LOOPBACK, back-pressure from a full output ring, the flush (output dropped, LOOPBACK cleared).
- The engine moves only when the host touches the card: at most `step_beats` input beats per access.
- DONE rises when the last beat leaves the engine; the beat lands in km_buf `slice_lag` accesses later. Until then
  KB_LAST_HEAD is the previous batch's and equals KB_OUT_TAIL.
- FRAMING_ERR; a batch whose stream ends early stays BUSY; ABORT and its closing beat, which km_buf drops.
Counters: ENG_CYC, INFLIGHT and PROBE_HWM are plausible, not cycle-exact; the others are the model's.

FakeProtocolError: a DMA call while CALIB is not 0xF, or before the host has read it as 0xF; one of more than 64 MiB;
DDR4 DMA while BUSY; an input write that is not at the write pointer or overwrites beats not yet taken; an output read
outside [OUT_TAIL, OUT_HEAD); a write to a read-only or unlisted register (the card ignores it).

Injections: flip_line, flip_read_once, drop_record_beat, hang_busy, calib, write_lag, dma_error, dma_short.
"""
import sys
from pathlib import Path
from types import SimpleNamespace

import numpy as np

_SW = Path(__file__).resolve().parent
for _p in (str(_SW), str(_SW.parent / "ref")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import km_card as K  # noqa: E402
from kmer import classify, k2db, vecfmt  # noqa: E402

M32 = K.M32
PAGE_LINES = 1 << 14                    # 1 MiB
FRAG_MAX_SYM = 16_368                   # arch.md 10.1 (G1-2)
FLAG_OVERRUN, FLAG_MALFORMED, FLAG_OVERSIZE = 4, 16, 32
AB_RST = 2


class FakeProtocolError(AssertionError):
    """The host broke a rule the fake enforces."""


class FakeMemory:
    """Four DDR4 channels as 1 MiB pages, with a written mark per line; unwritten lines read 0xBA."""

    def __init__(self):
        self.pages = {}                 # (channel, page) -> (bytes, written marks)
        self.once = {}                  # (channel, line) -> bit to flip in the next read

    def _page(self, c, p):
        if (c, p) not in self.pages:
            self.pages[c, p] = (np.full((PAGE_LINES, 64), 0xBA, np.uint8), np.zeros(PAGE_LINES, bool))
        return self.pages[c, p]

    def _spans(self, gaddr, n):
        if gaddr % 64 or n % 64:
            raise FakeProtocolError(f"DDR4 DMA {gaddr:#x}+{n}: not whole 64 B lines")
        g, end = gaddr // 64, (gaddr + n) // 64
        while g < end:
            c, ln = divmod(g, K.CHAN_BYTES // 64)
            p, i = divmod(ln, PAGE_LINES)
            k = min(end - g, PAGE_LINES - i)
            yield c, p, i, k
            g += k

    def write(self, gaddr, data):
        a, o = np.frombuffer(data, np.uint8).reshape(-1, 64), 0
        for c, p, i, k in self._spans(gaddr, a.size):
            page, mark = self._page(c, p)
            page[i:i + k], mark[i:i + k] = a[o:o + k], True
            o += k

    def read(self, gaddr, n) -> bytes:
        out = []
        for c, p, i, k in self._spans(gaddr, n):
            b = self._page(c, p)[0][i:i + k].copy()
            for (fc, fl), bit in list(self.once.items()):
                if fc == c and 0 <= fl - (p * PAGE_LINES + i) < k:
                    b[fl - (p * PAGE_LINES + i), bit // 8] ^= 1 << bit % 8
                    del self.once[fc, fl]
            out.append(b.tobytes())
        return b"".join(out)

    def line(self, c, ln) -> bytes:
        """The engine's read."""
        if not self._page(c, ln // PAGE_LINES)[1][ln % PAGE_LINES]:
            raise FakeProtocolError(f"the engine read channel {c} local line {ln}, which the host never wrote")
        return self.read(K.ddr4_addr(c, ln), 64)


class _Parent(dict):
    def __missing__(self, _k):
        return 0                        # an entry never written: the RAM's initial value


class KmFakeCard(K.KmCardBase):
    def __init__(self, version=0x1234ABCD, calib=0xF, ptr_init=0, slice_lag=2, step_beats=4096, f_aclk=250e6,
                 csr_ns=500, dma_gbps=5.0):
        self.version, self.f_aclk, self.csr_ns, self.dma_gbps = version, f_aclk, csr_ns, dma_gbps
        self.slice_lag, self.step_beats = slice_lag, step_beats
        self.boot_id = "fake-boot"
        self._vt = 0.0                  # host time, ns
        self.closed = False
        self.log = []                   # ("wr", addr, v) | ("dma_w" | "dma_r", gaddr, n)
        self.mem = FakeMemory()
        self.scratch = self.go_count = self.t_go = self.tax_addr = 0
        self.cfg = {}                   # offset -> 32-bit value
        self.cfg[K.CSR_MIN_HIT_GROUPS] = 2
        self.parent = _Parent()
        self.err = set()                # STATUS_BITS names set
        self.calib_v, self.calib_seen = calib, False
        self.cnt = self._zero_counters()
        self.ab_left = 0                # accesses until the abort is over
        # injections
        self._hung = self._lag_next = False
        self._dma_fault = None          # [calls left, errno or None (short transfer)]
        self._drop = set()
        self._stall = self._stall_up = None
        self._gone = False
        # engine
        self.eng = None
        self._cache, self._cache_key = {}, None
        self._epoch = 0
        # km_buf
        self.inram, self.outram = bytearray(K.IN_BEATS * K.BEAT), bytearray(K.OUT_BEATS * K.BEAT)
        self.flushing, self.flush_left = False, 0
        self._kb_reset(ptr_init)

    def _kb_reset(self, p=0):
        self.in_head = self.in_tail = self.in_wr = self.out_head = self.out_tail = self.last_head = p & M32
        self.last_bytes = self.tlasts = self.batches = 0
        self.queue, self.active = [], 0
        self.loopback, self.sticky = 0, set()
        self.landing = []               # [accesses left, ring offset, data]: input written but not in the ring yet
        self.slice = []                 # [accesses left, beat, valid bytes]: the last beat on its way to km_buf

    @staticmethod
    def _zero_counters():
        return {**{n: 0 for n in (*K.COUNTERS64, *K.COUNTERS32)},
                **{n: [0] * 4 for n in (*K.CHAN_COUNTERS64, *K.CHAN_COUNTERS32)}}

    # -- injections ------------------------------------------------------------------------------------------
    def flip_line(self, c, line, bit=52):
        """One bit of a stored line is wrong from now on, for the host and the engine."""
        self.mem._page(c, line // PAGE_LINES)[0][line % PAGE_LINES, bit // 8] ^= 1 << bit % 8
        self._epoch += 1

    def flip_read_once(self, c, line, bit=52):
        """The next read of the line, by the host or the engine, returns one wrong bit; the store is right."""
        self.mem.once[c, line] = bit
        self._epoch += 1

    def drop_record_beat(self, n):
        """Output beat n (from 0) of the next batch never reaches the output ring."""
        self._drop.add(n)

    def hang_busy(self, on=True):
        """The memory side stalls: the engine stops, and ABORT cannot finish. Only a new card (reprogramming) helps."""
        self._hung = on

    def stall(self, kind, channel=0):
        """The next batch makes no progress until an ABORT. "doorbell": its KB_BATCH_BEATS write is lost, no beat reaches the
        engine; "stream": the input stream dies after the first beat; "walk": a probe of the channel reads line after line;
        "reads": three reads of the channel never return; "ar": the channel takes no read address. The last two also hold the
        ABORT up for good. The counters go on as km_csr counts them: per cycle, inside the window that the first beat opens."""
        self._stall, self._stall_up = (kind, channel), None

    def vanish(self):
        """The endpoint has left the bus: every register reads all ones, a write goes nowhere."""
        self._gone = True

    def calib(self, v):
        self.calib_v = v

    def write_lag(self):
        """The next input write lands, and is counted in KB_IN_WR, a few accesses after it returned. A stream that runs
        ahead of it carries what the ring held before."""
        self._lag_next = True

    def dma_error(self, errno, after=0):
        """DMA call number `after` from now (0 = the next) fails with this errno; half of a write has landed."""
        self._dma_fault = [after, errno]

    def dma_short(self, after=0):
        """That DMA call moves only half of its bytes."""
        self._dma_fault = [after, None]

    # -- host clock ------------------------------------------------------------------------------------------
    def monotonic_ns(self):
        return int(self._vt)

    def sleep(self, s):
        self._vt += s * 1e9

    def host_boot_id(self):
        return self.boot_id

    def _up(self):
        return int(self._vt * self.f_aclk / 1e9)

    # -- the engine ------------------------------------------------------------------------------------------
    @property
    def busy(self):
        return self.eng is not None or self.ab_left > 0

    def _tick(self):
        """One host access: the card moves on."""
        self._vt += self.csr_ns
        for w in self.landing:
            w[0] -= 1
        self._land()
        if self.ab_left:
            if not self._hung:
                self.ab_left -= 1
                if not self.ab_left:
                    self.flush_left = 2
            return
        if self.flushing:
            self.flush_left -= 1
            if self.flush_left <= 0:
                self.flushing = False
                self._kb_reset()
            return
        if self.slice:
            if self.slice[0] > 0:
                self.slice[0] -= 1
            elif self._out_space():
                _n, beat, valid = self.slice
                self.slice = []
                self._out_beat(beat, valid)
        if not self.active and self.queue:
            self.active = self.queue.pop(0)
        if self.loopback:
            self._loop_step()
        elif self.eng is not None and self._stall:
            self._stand()
        elif self.eng is not None and not self._hung:
            self._eng_step()

    def _stand(self):
        (kind, c), now = self._stall, self._up()
        if self._stall_up is None:
            if not self._take(1):
                return
            n = {"walk": 1, "reads": 3, "ar": 1}.get(kind, 0)
            self.cnt["FRAGS_IN"] = 1
            self.cnt["LOOKUPS"][c] += n
            self.cnt["LINES"][c] += 0 if kind == "ar" else n
        else:
            cyc = now - self._stall_up
            self.cnt["ENG_CYC"] += cyc
            if kind == "stream":
                self.cnt["IN_STARVE"] += cyc
            elif kind == "ar":
                self.cnt["AR_STALL"][c] += cyc
            else:
                self.cnt["INFLIGHT"][c] += cyc * (3 if kind == "reads" else 1)
                self.cnt["LINES"][c] += (cyc + 69) // 70 if kind == "walk" else 0
        self._stall_up = now

    def _land(self):
        while self.landing and self.landing[0][0] <= 0:         # in order
            _left, o, data = self.landing.pop(0)
            self.inram[o:o + len(data)] = data
            self.in_wr = (self.in_wr + len(data) // K.BEAT) & M32

    def _out_space(self):
        return K.OUT_BEATS - ((self.out_head - self.out_tail) & M32)

    def _out_beat(self, beat, last_valid=None):
        """One beat into the output ring; last_valid: the batch's tlast beat with that many valid bytes."""
        i, self.out_n = self.out_n, self.out_n + 1
        if i in self._drop:
            self._drop.discard(i)
            return
        o = self.out_head % K.OUT_BEATS * K.BEAT
        self.outram[o:o + K.BEAT] = beat.ljust(K.BEAT, b"\0")
        self.out_head = (self.out_head + 1) & M32
        if last_valid is not None:
            self.last_head, self.last_bytes = self.out_head, last_valid
            self.tlasts = (self.tlasts + 1) & M32

    def _take(self, limit):
        """Up to `limit` beats of the active batch from the input ring."""
        k = min(limit, self.active, (self.in_head - self.in_tail) & M32)
        o = self.in_tail % K.IN_BEATS * K.BEAT
        k = min(k, K.IN_BEATS - o // K.BEAT)
        data = bytes(self.inram[o:o + k * K.BEAT])
        self.in_tail = (self.in_tail + k) & M32
        if k:
            self.active -= k
            if not self.active:
                self.batches = (self.batches + 1) & 0xFFFF
        return data

    def _loop_step(self):
        data = self._take(min(self.step_beats, self._out_space()))
        for i in range(0, len(data), K.BEAT):
            last = i + K.BEAT == len(data) and not self.active
            self._out_beat(data[i:i + K.BEAT], K.BEAT if last else None)

    def _eng_step(self):
        e = self.eng
        if e.done:                      # discarding to a late tlast (rtl.md 2.5)
            self._take(self.step_beats)
            if not self.active:
                self.eng = None
            return
        # records out: every whole beat at once (km_rec closes a beat at its fourth word); after the last fragment the batch's
        # last beat, whole or not, stays for the slice below, which gives it its tlast
        n = min(self._out_space(), max(0, len(e.out) - (e.idx == e.n)) // K.BEAT)
        for i in range(n):
            self._out_beat(bytes(e.out[i * K.BEAT:(i + 1) * K.BEAT]))
        del e.out[:n * K.BEAT]
        if len(e.out) <= 64 * K.BEAT and e.idx < e.n:
            if (e.starved or len(e.inp) - e.pos < 1 << 16) and self.active:
                e.inp = e.inp[e.pos:] + self._take(self.step_beats)
                e.pos = 0
                if not self.active:
                    e.tlast = True
            self._classify_some(e)
            if e.starved and e.tlast:     # nothing more comes for this batch: the engine waits for ever
                self.err.add("FRAMING_ERR")
        if e.idx == e.n and len(e.out) <= K.BEAT and not self.slice:
            self.slice = [self.slice_lag, bytes(e.out), len(e.out)]
            self.err.add("DONE")
            self.cnt["ENG_CYC"] = max(e.bytes_in // K.BEAT, 6 * e.n) + 200
            if self.active or len(e.inp) - e.pos >= K.BEAT:
                self.err.add("FRAMING_ERR")
            e.done = True
            if not self.active:
                self.eng = None

    def _classify_some(self, e):
        e.starved = True                # until shown otherwise: the next fragment is not whole yet
        while e.idx < e.n and len(e.out) <= 256 * K.BEAT:
            if len(e.inp) - e.pos < 8:
                return
            word = int.from_bytes(e.inp[e.pos:e.pos + 4], "little")
            size = vecfmt.frag_bytes(word & 0xFFFFFF)
            if len(e.inp) - e.pos < size:
                return
            frag = e.inp[e.pos:e.pos + size]
            e.pos += size
            e.bytes_in += size
            rec, cnt = self._records(frag)
            call = len(rec) - 16
            e.out += rec[:call] + e.idx.to_bytes(4, "little") + rec[call + 4:]
            e.idx += 1
            self.cnt["FRAGS_IN"] += 1
            self.cnt["CALLS_OUT"] += 1
            for k, v in cnt.items():
                if isinstance(v, list):
                    self.cnt[k] = [a + b for a, b in zip(self.cnt[k], v)]
                else:
                    self.cnt[k] += v
        e.starved = False

    def _records(self, frag):
        """(TRACE records if on, CALL with read_index 0; counter increments) of one framed fragment."""
        epoch = self._epoch
        if self._cache_key != epoch:
            self._cache, self._cache_key = {}, epoch
        if frag not in self._cache:
            r = self._classify(frag)
            if self._epoch != epoch:        # a one-off read flip was used up: do not keep the result
                return r
            self._cache[frag] = r
        return self._cache[frag]

    def _cfg64(self, off):
        return self.cfg.get(off, 0) | self.cfg.get(off + 4, 0) << 32

    def _classify(self, frag):
        trace = self.cfg.get(K.CSR_CTRL, 0) & 1
        word = int.from_bytes(frag[:4], "little")
        n = word & 0xFFFFFF
        end = [vecfmt.trace_record(vecfmt.KIND_END, 0, 0)] if trace else []

        def flagged(flag, name):
            return b"".join(end) + vecfmt.call_record(0, 0, 0, 0, flag), {name: 1}
        if word >> 24:
            return flagged(FLAG_MALFORMED, "MALFORMED")
        if n > FRAG_MAX_SYM:
            return flagged(FLAG_OVERSIZE, "OVERSIZE")
        body = frag[4:4 + (n + 1) // 2]
        if n % 2:                           # the padding is not examined (arch.md 10.1)
            body = body[:-1] + bytes([body[-1] & 15])
        try:
            mates = vecfmt.parse_fragment((frag[:4] + body).ljust(len(frag), b"\0").hex())
        except ValueError:
            return flagged(FLAG_MALFORMED, "MALFORMED")
        view = self._db_view()
        res = self._with_lookup(view, mates)
        exp = vecfmt.expected_for(view, res, len(mates) == 2, None)
        flags, call = exp["flags"], exp["call"]
        if view.bad_taxon:                  # rtl.md 7.2: a tally key >= NODE_COUNT escalates
            self.err.add("TAXON_ERR")
            flags, call = flags & ~vecfmt.FLAG_CLASSIFIED | vecfmt.FLAG_ESCALATE, 0
        if view.overrun:
            flags |= FLAG_OVERRUN
        recs = b"".join(bytes.fromhex(t) for t in exp["trace_hex"]) if trace else b""
        cnt = {"BASES": sum(map(len, mates)), "OVERRUN": int(view.overrun > 0), "LOOKUPS": view.lookups,
               "LINES": view.lines, "INFLIGHT": [70 * x for x in view.lines], "PROBE_OVR": view.ovr}
        return recs + vecfmt.call_record(0, call, exp["kmer_count"], exp["hit_groups"], flags), cnt

    def _with_lookup(self, view, mates):
        orig, classify.lookup = classify.lookup, self._lookup
        try:
            return classify.classify_fragment(view, mates, classify.Params(
                minimum_hit_groups=self.cfg[K.CSR_MIN_HIT_GROUPS], t_max=vecfmt.T_MAX))
        finally:
            classify.lookup = orig

    def _db_view(self):
        """The database as the engine sees it: CSRs, parent array, memory."""
        c = self.cfg.get(K.CSR_C, 0)
        if not c or self._cfg64(K.CSR_M) != (2**64 - 1) // c:
            raise FakeProtocolError(f"a batch runs with C = {c}, M = {self._cfg64(K.CSR_M):#x}")
        vmask = self.cfg.get(K.CSR_VMASK, 0)
        first = [0, *(self.cfg.get(o, 0) for o in (K.CSR_L1, K.CSR_L2, K.CSR_L3))]
        tax = vecfmt.SparseTaxonomy({0: (0, 0)})
        tax._parent = tax.parent = self.parent
        v = SimpleNamespace(
            capacity=c, value_bits=vmask.bit_length(), key_bits=32 - vmask.bit_length(), first=first, taxonomy=tax,
            minimum_acceptable_hash=self._cfg64(K.CSR_MAH), node_count=self.cfg.get(K.CSR_NODE_COUNT, 0),
            opts=SimpleNamespace(k=k2db.SUPPORTED_K, l=k2db.SUPPORTED_L, dna_db=True,
                                 spaced_seed_mask=k2db.SUPPORTED_SPACED_SEED_MASK,
                                 toggle_mask=k2db.SUPPORTED_TOGGLE_MASK, revcom_version=k2db.SUPPORTED_REVCOM_VERSION),
            overrun=0, bad_taxon=False, lookups=[0] * 4, lines=[0] * 4, ovr=[0] * 4)

        def locate(cell):
            ch = max(i for i in range(4) if first[i] <= cell // 16)
            return ch, cell // 16 - first[ch]
        v.locate = locate
        return v

    def _lookup(self, v, hc):
        """The card's probe (rtl.md 8): from the home cell on, inside the home channel's slice."""
        home = hc % v.capacity
        ch, local = v.locate(home)
        slice_lines = self.cfg.get(K.CSR_S0 + 4 * ch, 0)
        base = self._cfg64(K.CSR_BASE0 + 8 * ch) // 64
        key, mask = hc >> (64 - v.key_bits), (1 << v.value_bits) - 1
        v.lookups[ch] += 1
        probed, off, taxon = 0, home % 16, 0
        while True:
            if local >= slice_lines:
                v.overrun += 1
                v.ovr[ch] += 1
                break
            n_once = len(self.mem.once)
            data = self.mem.line(ch, base + local)
            if len(self.mem.once) != n_once:
                self._epoch += 1
            v.lines[ch] += 1
            for j in range(off, 16):
                cell = int.from_bytes(data[4 * j:4 * j + 4], "little")
                probed += 1
                if not cell & mask or cell >> v.value_bits == key:
                    taxon = cell & mask
                    break
            else:
                local, off = local + 1, 0
                continue
            break
        if taxon >= v.node_count:
            v.bad_taxon = True
        return taxon, home, probed

    # -- registers -------------------------------------------------------------------------------------------
    def rd(self, addr):
        self._tick()
        if self._gone:
            return M32
        if addr >= K.KBUF_BAR:
            return self._kb_rd(addr - K.KBUF_BAR)
        if addr == K.CSR_CALIB:
            self.calib_seen = self.calib_v == 0xF
            return self.calib_v
        if addr == K.CSR_STATUS:
            v = sum(1 << b for n, b in K.STATUS_BITS.items() if n in self.err)
            return v | int(self.busy) | (((1 if self._hung else AB_RST) if self.ab_left else 0) << K.ST_AB_ST)
        up = self._up()
        plain = {K.CSR_MAGIC: K.KM_MAGIC, K.CSR_VERSION: self.version, K.CSR_SCRATCH: self.scratch,
                 K.CSR_UPTIME: up & M32, K.CSR_UPTIME + 4: up >> 32, K.CSR_T_GO: self.t_go & M32,
                 K.CSR_T_GO + 4: self.t_go >> 32, K.CSR_GO_COUNT: self.go_count, K.CSR_TAX_ADDR: self.tax_addr,
                 K.CSR_TAX_DATA: 0}
        if addr in plain:
            return plain[addr]
        if addr in _CFG_MASK:
            return self.cfg.get(addr, 0)
        if addr in _COUNTER:
            name, c, shift = _COUNTER[addr]
            v = self.cnt[name] if c is None else self.cnt[name][c]
            if name == "PROBE_HWM":
                v = min(64, self.cnt["LOOKUPS"][c])
            return v >> shift & M32
        return K.CSR_UNMAPPED

    def wr(self, addr, v):
        self._tick()
        v &= M32
        self.log.append(("wr", addr, v))
        if self._gone:
            return None
        if addr >= K.KBUF_BAR:
            return self._kb_wr(addr - K.KBUF_BAR, v)
        if addr == K.CSR_SCRATCH:
            self.scratch = v
        elif addr == K.CSR_ABORT:
            self._abort()
        elif addr == K.CSR_GO:
            self._go()
        elif addr in _CFG_MASK or addr in (K.CSR_TAX_ADDR, K.CSR_TAX_DATA):
            if self.busy:
                self.err.add("BUSY_ERR")
                return None
            self._epoch += 1
            if addr == K.CSR_TAX_ADDR:
                self.tax_addr = v % K.TAX_NODES
            elif addr == K.CSR_TAX_DATA:
                self.parent[self.tax_addr] = v % K.TAX_NODES
                self.tax_addr = (self.tax_addr + 1) % K.TAX_NODES
            elif v > _CFG_LIMIT.get(addr, M32):
                self.err.add("CFG_ERR")
            else:
                self.cfg[addr] = v & _CFG_MASK[addr]
        else:
            raise FakeProtocolError(f"write to {addr:#x}: read-only or not a register")
        return None

    def _go(self):
        if self.busy:
            self.err.add("BUSY_ERR")
            return
        if self.calib_v != 0xF:
            self.err.add("CALIB_ERR")
            return
        self.err.clear()
        self.cnt = self._zero_counters()
        self.go_count = (self.go_count + 1) & M32
        self.t_go = self._up()
        self.out_n = 0
        n = self.cfg.get(K.CSR_N_FRAGS, 0)
        if n:
            self.eng = SimpleNamespace(n=n, idx=0, inp=b"", pos=0, out=bytearray(), tlast=False, done=False, bytes_in=0,
                                       starved=False)
        else:
            self.err.add("DONE")

    def _abort(self):
        if self.ab_left:
            return
        running = self.eng is not None and not self.eng.done
        self.err -= {"DONE", "FRAMING_ERR", "TAXON_ERR", "DEPTH_ERR", "READ_ERR", "ABORT_TAIL"}
        if running:
            self.err.add("ABORT_TAIL")
        self.ab_left, self.eng, self.slice = 4, None, []
        self._drop.clear()
        self._hung |= bool(self._stall) and self._stall[0] in ("reads", "ar") and self._stall_up is not None
        self._stall = None
        self.flushing = True

    # -- km_buf ----------------------------------------------------------------------------------------------
    def _kb_rd(self, off):
        in_empty, out_empty = self.in_head == self.in_tail, self.out_head == self.out_tail
        if off == K.KB_STATUS:
            on = {"FLUSHING": self.flushing, "IN_ACTIVE": self.active > 0, "IN_EMPTY": in_empty, "OUT_EMPTY": out_empty}
            return sum(1 << b for n, b in K.KBUF_STATUS_BITS.items() if on.get(n) or n in self.sticky)
        return {K.KB_ID: K.KBUF_ID_VALUE, K.KB_CAPS: K.KBUF_CAPS_VALUE, K.KB_CTRL: self.loopback,
                K.KB_IN_HEAD: self.in_head, K.KB_IN_TAIL: self.in_tail, K.KB_IN_WR: self.in_wr,
                K.KB_BATCHES: self.batches | len(self.queue) << 16, K.KB_OUT_HEAD: self.out_head,
                K.KB_OUT_TAIL: self.out_tail, K.KB_LAST_HEAD: self.last_head, K.KB_LAST_INFO: self.last_bytes,
                K.KB_TLASTS: self.tlasts}.get(off, K.CSR_UNMAPPED)

    def _kb_wr(self, off, v):
        if off == K.KB_IN_HEAD:
            new, old = (v - self.in_tail) & M32, (self.in_head - self.in_tail) & M32
            if new > K.IN_BEATS or new < old:
                self.sticky.add("DB_ERR")
                return
            if new > (self.in_wr - self.in_tail) & M32:
                self.sticky.add("WR_LAG")
            self.in_head = v
        elif off == K.KB_OUT_TAIL:
            if (v - self.out_tail) & M32 > (self.out_head - self.out_tail) & M32:
                self.sticky.add("DB_ERR")
                return
            self.out_tail = v
        elif off == K.KB_BATCH_BEATS:
            if self._stall and self._stall[0] == "doorbell":
                return
            if v == 0 or len(self.queue) >= 4:
                self.sticky.add("BATCH_ERR")
            else:
                self.queue.append(v)
        elif off == K.KB_CTRL and (v & 1) != self.loopback:
            if self.active or self.queue or self.in_head != self.in_tail or self.out_head != self.out_tail:
                self.sticky.add("CTRL_ERR")
            else:
                self.loopback = v & 1
                self.out_n = 0
        elif off != K.KB_CTRL:
            raise FakeProtocolError(f"write to km_buf {off:#x}: read-only or not a register")

    # -- DMA -------------------------------------------------------------------------------------------------
    def _dma(self, what, gaddr, n):
        """The rules and the time of one call. Returns the bytes it moves and the errno it fails with."""
        self._tick()
        self._vt += n / self.dma_gbps
        self.log.append((what, gaddr, n))
        if n > 64 << 20:
            raise FakeProtocolError(f"{what} of {n} bytes: over 64 MiB in one call")
        if self.calib_v != 0xF or not self.calib_seen:
            raise FakeProtocolError(f"{what} with CALIB {self.calib_v:#x}, or before the host read it as 0xF")
        if gaddr < K.KBUF_MEM and self.busy:
            raise FakeProtocolError(f"{what} on the DDR4 while the engine is BUSY")
        if self._dma_fault is None:
            return n, None
        self._dma_fault[0] -= 1
        if self._dma_fault[0] >= 0:
            return n, None
        (_n, err), self._dma_fault = self._dma_fault, None
        return n // 2 // 64 * 64, err

    def _dma_w(self, gaddr, data):
        n, err = self._dma("dma_w", gaddr, len(data))
        data = bytes(data)[:n]
        if gaddr < K.KBUF_MEM:
            self.mem.write(gaddr, data)
            self._epoch += 1
        else:
            self._ring_write(gaddr, data)
        if err is not None:
            raise OSError(err, "injected")
        return n

    def _ring_write(self, gaddr, data):
        o, k = gaddr - K.IN_RING, len(data) // K.BEAT
        if o + len(data) > len(self.inram):
            raise FakeProtocolError(f"input write {gaddr:#x}+{len(data)} leaves the input ring (AXI_ERR)")
        if not self.flushing:           # during a flush a stray write is accepted, and its count is cleared after it
            due = (self.in_wr + sum(len(d) for _l, _o, d in self.landing) // K.BEAT) & M32
            if o // K.BEAT != due % K.IN_BEATS:
                raise FakeProtocolError(f"input write at ring beat {o // K.BEAT}, the write pointer is {due}")
            if (due + k - self.in_tail) & M32 > K.IN_BEATS:
                raise FakeProtocolError("input write over beats the stream has not taken")
        self.landing.append([4 if self._lag_next else 0, o, data])
        self._lag_next = False
        self._land()

    def _dma_r(self, gaddr, n):
        moved, err = self._dma("dma_r", gaddr, n)
        if gaddr < K.KBUF_MEM:
            n_once = len(self.mem.once)
            r = self.mem.read(gaddr, n)
            self._epoch += len(self.mem.once) != n_once
        else:
            o, k = gaddr - K.OUT_RING, n // K.BEAT
            if o < 0 or o + n > len(self.outram):
                raise FakeProtocolError(f"output read {gaddr:#x}+{n} leaves the output ring (AXI_ERR)")
            ahead = (o // K.BEAT - self.out_tail) % K.OUT_BEATS
            if ahead + k > (self.out_head - self.out_tail) & M32:
                raise FakeProtocolError(f"output read of {k} beats at ring beat {o // K.BEAT}: past KB_OUT_HEAD")
            r = bytes(self.outram[o:o + n])
        if err is not None:
            raise OSError(err, "injected")
        return r[:moved]

    def close(self):
        self.closed = True


def _reg_tables():
    mask, counter = {}, {}
    for off, bits in K.CFG_REGS.values():
        mask[off] = (1 << min(bits, 32)) - 1
        if bits > 32:
            mask[off + 4] = (1 << (bits - 32)) - 1
    for c in range(4):
        mask[K.CSR_BASE0 + 8 * c] = M32 & ~63
        mask[K.CSR_S0 + 4 * c] = M32
    mask[K.CSR_NODE_COUNT] = M32
    limit = {K.CSR_NODE_COUNT: K.TAX_NODES, **{K.CSR_S0 + 4 * c: 1 << 26 for c in range(4)}}
    for n, o in K.COUNTERS64.items():
        counter[o], counter[o + 4] = (n, None, 0), (n, None, 32)
    for n, o in K.COUNTERS32.items():
        counter[o] = (n, None, 0)
    for c in range(4):
        for n, o in K.CHAN_COUNTERS64.items():
            counter[o + 8 * c], counter[o + 8 * c + 4] = (n, c, 0), (n, c, 32)
        for n, o in K.CHAN_COUNTERS32.items():
            counter[o + 4 * c] = (n, c, 0)
    return mask, limit, counter


_CFG_MASK, _CFG_LIMIT, _COUNTER = _reg_tables()
