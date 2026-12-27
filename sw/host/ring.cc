// SPDX-License-Identifier: Apache-2.0
#include "ring.h"

#include <algorithm>
#include <cerrno>
#include <sys/mman.h>
#include <unistd.h>

void Backend::spawn(Pipe& p, std::function<void()> f) {
    io_threads++;
    threads.emplace_back([&p, f = std::move(f)] {
        try {
            f();
        } catch (const Stopped&) {
        } catch (const std::exception& e) {
            p.fail(e);
        }
    });
}

namespace {

struct PackBackend : Backend {
    int fd;
    explicit PackBackend(int f) : fd(f) {}
    void start(Pipe& p) override {
        spawn(p, [this, &p] {
            for (u32 id = 0;; id++) {
                Batch* b = p.wait_closed(id);
                if (!b) return;
                p.wait_packed(b, b->bytes);
                const u8* q = p.ring.at(b->hpos);
                for (u64 i = 0; i < b->bytes;) {
                    ssize_t w = ::write(fd, q + i, b->bytes - i);
                    if (w < 0 && errno == EINTR) continue;
                    if (w <= 0) die("write to the output: %s", strerror(errno));
                    i += u64(w);
                }
                p.consumed(b, b->bytes);
            }
        });
    }
};

struct FileBackend : Backend {
    std::string calls, trace_path;
    bool trace;
    u64 chunk;
    RecordSource src;
    FileBackend(const std::string& c, const std::string& t, bool tr, u64 ch) : calls(c), trace_path(t), trace(tr), chunk(ch) {}
    void prepare() override {
        src.open(calls, trace_path, trace);
        volatile u8 sink = 0;  // the records come from memory, not from the disk
        for (u64 i = 0; i < src.calls.n; i += 4096) sink = src.calls.p[i];
        for (u64 i = 0; i < src.trace_f.n; i += 4096) sink = src.trace_f.p[i];
        (void)sink;
    }
    void start(Pipe& p) override {
        spawn(p, [this, &p] {
            u64 first = 0;
            for (u32 id = 0;; id++) {
                Batch* b = p.wait_closed(id);
                if (!b) break;
                for (u64 at = 0; at < b->bytes;) {
                    const u64 to = std::min(at + chunk, b->bytes);
                    WriterLog::Chunk c{id, 0, 0, 0, {}};
                    WriterLog::Lap lap;
                    p.wait_packed(b, to);
                    c.ns[WriterLog::PACK_WAIT] = lap();
                    p.consumed(b, to);
                    c.ns[WriterLog::CONSUMED] = lap();
                    transfers.push_back({id, to - at, to - at == chunk, lap.t});
                    wlog.chunks.push_back(c);
                    at = to;
                }
                p.alloc_records(b);
                RecordScanner sc(b, trace);
                b->rec_bytes = src.batch(first, b->n, b->recs, b->rec_cap);
                b->rec_exact = true;
                if (sc.feed(b->rec_bytes) != b->n) die("batch %u: records are missing", id);
                p.deliver(b, b->n);
                first += b->n;
            }
            src.at_end();
        });
    }
};

struct RingBackend : Backend {
    std::unique_ptr<Dev> dev;
    bool trace;
    u64 chunk;
    bool cut;  // end a transfer at the ring's end, not across it
    double timeout_s;
    u8 *wb = nullptr, *rb = nullptr;  // page-aligned bounce buffers
    static constexpr u64 RB = 512 << 10;
    u32 in_beats = 0, out_beats = 0, depth = 0;
    u32 in_head = 0, in_tail = 0, out_tail = 0, tlasts = 0;

    RingBackend(std::unique_ptr<Dev> d, bool t, u64 c, bool rc, double to) : dev(std::move(d)), trace(t), chunk(c), cut(rc), timeout_s(to) {}
    ~RingBackend() override {
        join();
        if (wb) munmap(wb, chunk);
        if (rb) munmap(rb, RB);
    }

    static u8* pages(u64 n) {
        void* m = mmap(nullptr, n, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANONYMOUS | MAP_POPULATE, -1, 0);
        if (m == MAP_FAILED) die("bounce buffer: %s", strerror(errno));
        return static_cast<u8*>(m);
    }

    // Every register read. A card that has left the bus reads as all ones; a ring pointer can be that too, MAGIC cannot.
    u32 rd(u32 a) {
        const u32 v = dev->rd(a);
        if (v == 0xFFFFFFFF && dev->rd(CSR_MAGIC) != KM_MAGIC)
            die("the card is gone: register 0x%x reads 0xffffffff, and MAGIC is not there either", a);
        return v;
    }

    // The card must be configured, idle and empty. km_host never sends ABORT: an ABORT after a session's first GO voids
    // the session, so recovery belongs to the session tool (km_card.recover).
    void prepare() override {
        if (rd(CSR_MAGIC) != KM_MAGIC) die("no km_top: MAGIC reads 0x%08x", rd(CSR_MAGIC));
        if (rd(KB_ID) != KB_MAGIC) die("no km_buf: KB_ID reads 0x%08x", rd(KB_ID));
        const u32 cal = rd(CSR_CALIB);
        if ((cal & 0xF) != 0xF) die("CALIB is 0x%x, not 0xF: no DMA, no GO", cal & 0xF);
        if (!rd(CSR_C) || !rd(CSR_NODE_COUNT)) die("no table is loaded (C or NODE_COUNT is 0)");
        const u32 caps = rd(KB_CAPS);
        in_beats = 1u << (caps & 0xFF);
        out_beats = 1u << (caps >> 8 & 0xFF);
        depth = caps >> 16 & 0xFF;
        if (chunk > u64(in_beats) * 32 / 2) die("--chunk is more than half the input ring");
        in_head = in_tail = rd(KB_IN_HEAD);
        out_tail = rd(KB_OUT_TAIL);
        tlasts = rd(KB_TLASTS);
        const u32 st = rd(CSR_STATUS), ks = rd(KB_STATUS);
        if ((st & ST_BUSY) || (ks & (KBS_FLUSHING | KBS_ERRORS)) || rd(KB_IN_TAIL) != in_head ||
            rd(KB_IN_WR) != in_head || rd(KB_OUT_HEAD) != out_tail || (rd(KB_BATCHES) >> 16 & 7))
            die("the card is not idle and empty (STATUS 0x%x, KB_STATUS 0x%x): run the recovery first", st, ks);
        wlog.chunks.reserve(1 << 14);  // 8 GB of input in 512 KiB chunks; more only costs a reallocation
        reads.reserve(1 << 14);
        wb = pages(chunk);
        rb = pages(RB);
    }

    // Every km_buf register write. A write during a flush is dropped without a trace (docs/rtl.md 13.2, Flush). km_host
    // never sends ABORT, so a flush here is someone else's, and the run is lost.
    void kb_wr(u32 a, u32 v) {
        const u32 ks = rd(KB_STATUS);
        if (ks & KBS_FLUSHING) die("buffer: km_buf is flushing (KB_STATUS 0x%x) and km_host sent no ABORT", ks);
        dev->wr(a, v);
    }

    // Free places in the input ring. The card's tail moves only forward, and never past what was handed over.
    u32 in_free() {
        const u32 t = rd(KB_IN_TAIL);
        if (in_head - t > in_head - in_tail)
            die("buffer: IN_TAIL reads 0x%08x, outside 0x%08x .. 0x%08x: the pointers were cleared", t, in_tail, in_head);
        in_tail = t;
        return in_beats - (in_head - t);
    }

    // A wait with no progress. Each step counts at most 10 ms, so a job frozen by agentctl does not time out on resume.
    struct Patience {
        Pipe& p;
        const double limit;
        const char* what;
        double left = limit;
        u64 last = now_ns();
        int spins = 0;
        Patience(Pipe& pipe, double s, const char* w) : p(pipe), limit(s), what(w) {}
        void progress() {
            left = limit;
            last = now_ns();
            spins = 0;
        }
        void step() {
            p.check();
            if (++spins > 64) usleep(20);
            const u64 t = now_ns();
            left -= std::min(double(t - last) * 1e-9, 0.010);
            last = t;
            if (left < 0) die("timeout: %s", what);
        }
    };

    void writer(Pipe& p) {
        typedef WriterLog W;
        W::Lap lap;
        const u64 began = lap.t;
        for (u32 id = 0;; id++) {
            Batch* b = p.wait_closed(id);
            W::Of of{};
            of.ns[W::BATCH_WAIT] = lap();
            if (!b) {
                wlog.last_wait_ns = of.ns[W::BATCH_WAIT];
                wlog.thread_ns = lap.t - began;
                return;
            }
            {
                Patience w(p, timeout_s, "the batch queue stays full");
                while ((rd(KB_BATCHES) >> 16 & 7) >= depth) w.step();
            }
            kb_wr(KB_BATCH_BEATS, u32(b->beats()));  // before any of its data: km_buf streams only with a count
            of.ns[W::QUEUE_WAIT] = lap();
            for (u64 at = 0; at < b->bytes;) {
                const u64 ro = u64(in_head & (in_beats - 1)) * 32, end = u64(in_beats) * 32 - ro;
                const u64 to = std::min(at + (cut ? std::min(chunk, end) : chunk), b->bytes), beats = (to - at + 31) / 32;
                W::Chunk c{id, 1, 0, 0, {}};
                p.wait_packed(b, to);
                u8* src = p.ring.at(b->hpos + at);  // 32 B aligned; page aligned until a transfer of the batch was cut at the ring's end
                if (beats * 32 > to - at) memset(src + (to - at), 0, beats * 32 - (to - at));
                c.ns[W::PACK_WAIT] = lap();
                Patience w(p, timeout_s, "the input ring stays full");
                bool room = in_free() >= beats;
                c.ns[W::TAIL_READ] = lap();
                if (!room) {
                    do {
                        w.step();
                        c.polls++;
                        room = in_free() >= beats;
                    } while (!room);
                    c.ns[W::RING_FULL] = lap();
                }
                const u64 n = beats * 32, n1 = std::min(n, end);
                p.check();  // no transfer starts after a stop
                c.start = lap.t;
                dev->h2c(KBUF_ADDR + ro, src, n1);
                c.ns[W::PWRITE] = lap();
                if (n1 < n) {  // without cut, the ring's end: the rest goes to its start, from an aligned buffer
                    memcpy(wb, src + n1, n - n1);
                    c.pieces = 2;
                    c.ns[W::COPY] = lap();
                    p.check();
                    dev->h2c(KBUF_ADDR, wb, n - n1);
                    c.ns[W::PWRITE] += lap();
                }
                transfers.push_back({id, to - at, to - at == chunk, lap.t});  // MEASUREMENT.md: at the transfer's completion
                in_head += u32(beats);
                kb_wr(KB_IN_HEAD, in_head);
                c.ns[W::DOORBELL] = lap();
                p.consumed(b, to);
                c.ns[W::CONSUMED] = lap();
                wlog.chunks.push_back(c);
                at = to;
            }
            // Only this thread writes, and no write is in progress. A DMA that the driver repeated counts twice.
            const u32 wrote = rd(KB_IN_WR), head = rd(KB_IN_HEAD);
            if (wrote != head || head != in_head)
                die("buffer: after batch %u's input KB_IN_WR is 0x%08x and KB_IN_HEAD 0x%08x; both must be 0x%08x", id, wrote, head, in_head);
            of.ns[W::END_CHECK] = lap();
            wlog.batches.push_back(of);
        }
    }

    u64 rd64(u32 a) { return rd(a) | u64(rd(a + 4)) << 32; }

    void read_counters(BatchCounters& c) {
        auto w = [&](const char* n, u32 a) { c.v.emplace_back(n, rd(a)); };
        auto d = [&](const char* n, u32 a) { c.v.emplace_back(n, rd64(a)); };
        d("ENG_CYC", CSR_ENG_CYC);
        w("FRAGS_IN", CSR_FRAGS_IN);
        w("CALLS_OUT", CSR_CALLS_OUT);
        d("BASES", CSR_BASES);
        d("IN_STARVE", CSR_IN_STARVE);
        d("OUT_STALL", CSR_OUT_STALL);
        w("OVERRUN", CSR_OVERRUN);
        w("MALFORMED", CSR_MALFORMED);
        w("OVERSIZE", CSR_OVERSIZE);
        for (u32 i = 0; i < 4; i++) {
            const std::string s = std::to_string(i);
            d(("LOOKUPS" + s).c_str(), CSR_LOOKUPS0 + 8 * i);
            d(("LINES" + s).c_str(), CSR_LINES0 + 8 * i);
            w(("PROBE_OVR" + s).c_str(), CSR_PROBE_OVR0 + 4 * i);
            w(("PROBE_HWM" + s).c_str(), CSR_PROBE_HWM0 + 4 * i);
            d(("AR_STALL" + s).c_str(), CSR_AR_STALL0 + 8 * i);
            d(("INFLIGHT" + s).c_str(), CSR_INFLIGHT0 + 8 * i);
        }
    }

    void reader(Pipe& p) {
        for (u32 id = 0;; id++) {
            Batch* b = p.wait_closed(id);
            if (!b) return;
            BatchCounters c;
            p.alloc_records(b);
            RecordScanner sc(b, trace);
            {
                Patience w(p, timeout_s, "BUSY does not fall");
                while (rd(CSR_STATUS) & ST_BUSY) w.step();
            }
            const u32 gos = rd(CSR_GO_COUNT);
            dev->wr(CSR_N_FRAGS, b->n);
            dev->wr(CSR_CTRL, trace);
            c.t_go = now_ns();
            dev->wr(CSR_GO, 1);
            if (rd(CSR_GO_COUNT) != gos + 1) die("batch %u: the card refused GO (STATUS 0x%x)", id, rd(CSR_STATUS));
            // Complete = DONE, then TLASTS up by one, then everything up to LAST_HEAD read. LAST_HEAD before that is the
            // previous batch's: DONE rises at km_top's output, a few slices ahead of km_buf.
            u64 got = 0;
            bool ended = false;
            u32 last_head = 0;
            Patience w(p, timeout_s, "no records arrive");
            for (;;) {
                if (!ended && (rd(CSR_STATUS) & ST_DONE) && rd(KB_TLASTS) == tlasts + 1) {
                    ended = true;
                    last_head = rd(KB_LAST_HEAD);
                }
                const u32 avail = rd(KB_OUT_HEAD) - out_tail;
                if (avail > out_beats) die("batch %u: OUT_HEAD is %u beats past OUT_TAIL", id, avail);
                if (!avail) {
                    if (ended && out_tail == last_head) break;
                    if (ended) die("batch %u: the output ring is empty short of LAST_HEAD", id);
                    w.step();
                    continue;
                }
                const u32 ro = out_tail & (out_beats - 1);
                const u32 beats = std::min({avail, out_beats - ro, u32(RB / 32)});
                if (got + u64(beats) * 32 > b->rec_cap) bad_records("framing: batch %u: more records than the batch can have", id);
                p.check();
                WriterLog::Lap lap;
                const u64 start = lap.t;
                dev->c2h(KBUF_ADDR + KBUF_OUT + u64(ro) * 32, rb, u64(beats) * 32);
                reads.push_back({start, lap(), u64(beats) * 32});
                memcpy(b->recs + got, rb, u64(beats) * 32);
                got += u64(beats) * 32;
                b->rec_bytes = got;  // so far, in whole beats; the exact number at the end of the batch
                out_tail += beats;
                kb_wr(KB_OUT_TAIL, out_tail);
                p.deliver(b, sc.feed(got));
                w.progress();
            }
            c.t_done = now_ns();
            tlasts++;
            const u32 last = rd(KB_LAST_INFO) & 0x3F;
            if (!got || last < 8 || last > 32) bad_records("framing: batch %u: %llu bytes of records, %u in the last beat", id, (unsigned long long)got, last);
            b->rec_bytes = got - 32 + last;
            b->rec_exact = true;
            if (sc.frags != b->n || (trace ? sc.pos : 16ull * b->n) != b->rec_bytes)
                bad_records("framing: batch %u: %u of %u fragments in %llu bytes of records", id,
                            trace ? sc.frags : u32(std::min<u64>(b->n, b->rec_bytes / 16)), b->n, (unsigned long long)b->rec_bytes);
            c.status = rd(CSR_STATUS);
            c.kb_status = rd(KB_STATUS);
            read_counters(c);
            c.t_read = now_ns();
            error_bits |= (c.status & ST_ERRORS) | (c.kb_status & KBS_ERRORS) << 16;
            counters.push_back(std::move(c));
        }
    }

    void start(Pipe& p) override {
        spawn(p, [this, &p] { writer(p); });
        spawn(p, [this, &p] { reader(p); });
    }
};
}  // namespace

std::unique_ptr<Backend> file_backend(const std::string& c, const std::string& t, bool trace, u64 chunk) {
    return std::make_unique<FileBackend>(c, t, trace, chunk);
}
std::unique_ptr<Backend> ring_backend(std::unique_ptr<Dev> dev, bool trace, u64 chunk, bool cut, double timeout_s) {
    return std::make_unique<RingBackend>(std::move(dev), trace, chunk, cut, timeout_s);
}
std::unique_ptr<Backend> pack_backend(int fd) { return std::make_unique<PackBackend>(fd); }
