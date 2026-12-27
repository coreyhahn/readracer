// SPDX-License-Identifier: Apache-2.0
// Provenance: the lock test in held_lock() follows board_tools/sw/board_lock.py `_inherited_ok`; the device rules (plain
// pread / pwrite, aligned buffers (dma_aligned), a short transfer is an error) follow cores/hbm_sweep/sw/hs_card.py.
#include "dev.h"

#include <atomic>
#include <cerrno>
#include <condition_variable>
#include <fcntl.h>
#include <mutex>
#include <sys/file.h>
#include <sys/stat.h>
#include <thread>
#include <unistd.h>

#include "lines.h"

// ------------------------------------------------------------------------------------------------- /dev/xdma0
void dma_aligned(const u8* p, u64 n, u32 to) {
    if (reinterpret_cast<uintptr_t>(p) & (to - 1) || n % 32 || n > (64u << 20)) die("internal: DMA of %llu bytes at %p", (unsigned long long)n, static_cast<const void*>(p));
}

void dma_result(const char* op, u64 a, long got, u64 n, int err) {
    if (got == long(n)) return;
    if (got < 0)
        die("%s of %llu bytes at 0x%llx failed: errno %d (%s)", op, (unsigned long long)n, (unsigned long long)a, err,
            err == 512 ? "the driver timed out" : strerror(err));
    die("%s of %llu bytes at 0x%llx was short: %ld bytes", op, (unsigned long long)n, (unsigned long long)a, got);
}

static void checked_out() {
    const char *card = getenv("CARDCTL_CARD"), *project = getenv("CARDCTL_PROJECT");
    if (!card || !project || strcmp(card, "pcie") || strcmp(project, "kmer"))
        die("refused: not under `cardctl exec pcie --project kmer` (CARDCTL_CARD=%s, CARDCTL_PROJECT=%s)", card ? card : "",
            project ? project : "");
}

static void held_lock() {
    const char* fds = getenv("KM_BOARD_LOCK_FD");
    const char* env = getenv("KM_BOARD_LOCK");
    const char* path = env && *env ? env : "/var/lock/fpga_board.lock";
    if (!fds || !*fds) die("refused: no board lock (KM_BOARD_LOCK_FD is not set)");
    char* e;
    const long fd = strtol(fds, &e, 10);
    struct stat a, b;
    if (*e || fd < 0 || fstat(int(fd), &a)) die("refused: KM_BOARD_LOCK_FD=%s is not an open file", fds);
    if (stat(path, &b) || a.st_dev != b.st_dev || a.st_ino != b.st_ino)
        die("refused: KM_BOARD_LOCK_FD=%s is not the board lock %s", fds, path);
    // Held, and held by this very open file: a fresh open cannot lock it, the inherited one can.
    const int fresh = open(path, O_RDWR | O_CLOEXEC);
    if (fresh < 0) die("refused: cannot open %s: %s", path, strerror(errno));
    const bool free_ = flock(fresh, LOCK_EX | LOCK_NB) == 0;
    close(fresh);
    if (free_) die("refused: the board lock %s is not held", path);
    if (flock(int(fd), LOCK_EX | LOCK_NB)) die("refused: the board lock %s is held by another process", path);
}

namespace {
struct XdmaDev : Dev {
    int user = -1, w = -1, r = -1;
    explicit XdmaDev(const std::string& prefix) {
        checked_out();
        held_lock();
        user = open_one(prefix + "_user", O_RDWR);
        w = open_one(prefix + "_h2c_0", O_WRONLY);
        r = open_one(prefix + "_c2h_0", O_RDONLY);
    }
    ~XdmaDev() override {
        for (int fd : {user, w, r})
            if (fd >= 0) close(fd);
    }
    static int open_one(const std::string& p, int mode) {
        const int fd = open(p.c_str(), mode | O_CLOEXEC);
        if (fd < 0) die("cannot open %s: %s", p.c_str(), strerror(errno));
        return fd;
    }
    u32 rd(u32 a) override {
        u32 v;
        if (pread(user, &v, 4, a) != 4) die("register read at 0x%x: %s", a, strerror(errno));
        return v;
    }
    void wr(u32 a, u32 v) override {
        if (pwrite(user, &v, 4, a) != 4) die("register write at 0x%x: %s", a, strerror(errno));
    }
    void h2c(u64 a, const u8* p, u64 n) override {
        dma_aligned(p, n, 32);
        const ssize_t k = pwrite(w, p, n, off_t(a));
        dma_result("H2C", a, k, n, errno);
    }
    void c2h(u64 a, u8* p, u64 n) override {
        dma_aligned(p, n, 4096);
        const ssize_t k = pread(r, p, n, off_t(a));
        dma_result("C2H", a, k, n, errno);
    }
};
}  // namespace

std::unique_ptr<Dev> open_xdma(const std::string& prefix) { return std::make_unique<XdmaDev>(prefix); }

// ------------------------------------------------------------------------------------------ records from files
void RecordSource::open(const std::string& c, const std::string& t, bool tr) {
    trace = tr;
    separate = !t.empty();
    if (separate && !trace) die("a trace file needs --trace");
    calls.open(c);
    if (separate) trace_f.open(t);
    if ((!trace || separate) && calls.n % 16) die("%s: not a whole number of CALL records", c.c_str());
}

u64 RecordSource::batch(u64 first, u32 n, u8* dst, u64 cap) {
    u64 o = 0;
    auto put = [&](const u8* p, u64 k) {
        if (o + k > cap) die("record file: more records than the batch can have");
        memcpy(dst + o, p, k);
        o += k;
    };
    auto runs = [&](const FileMap& f, u64& pos) {
        const u64 from = pos;
        for (;;) {
            if (pos + 8 > f.n) die("the trace records end before fragment %llu's END", (unsigned long long)first);
            const u64 r = get64(f.p + pos);
            pos += 8;
            if (r >> 56 == 3) break;
        }
        put(f.p + from, pos - from);
    };
    for (u32 i = 0; i < n; i++) {
        if (trace) separate ? runs(trace_f, tat) : runs(calls, at);
        if (at + 16 > calls.n) die("the calls file ends at fragment %llu", (unsigned long long)(first + i));
        // read_index may count within the batch (as the card's does) or over the whole input (ref/expect_cut.py)
        const u32 idx = get32(calls.p + at);
        if (i == 0 && first) global_index = idx == u32(first);
        const u64 at_dst = o;
        put(calls.p + at, 16);
        const u32 local = idx - (global_index ? u32(first) : 0);
        memcpy(dst + at_dst, &local, 4);
        at += 16;
    }
    return o;
}

void RecordSource::at_end() const {
    if (at != calls.n || (separate && tat != trace_f.n)) die("the record file holds more fragments than the input");
}

// -------------------------------------------------------------------------------------------------- the stub
// km_buf's rings and registers as docs/rtl.md 13 gives them, and an engine that checks the framing of what it receives
// and answers from a record file. A host that breaks a rule gets the sticky bit, or an error at once.
namespace {
struct StubDev : Dev {
    static constexpr u32 IN = 65536, OUT = 32768;
    std::mutex mu;
    std::condition_variable cv;
    std::vector<u8> in = std::vector<u8>(IN * 32), out = std::vector<u8>(OUT * 32);
    u32 in_head = 0, in_tail = 0, in_wr = 0, out_head = 0, out_tail = 0, last_head = 0, last_info = 0, tlasts = 0, batches = 0;
    std::vector<u32> queue;
    u32 sticky = 0, status = 0, go_count = 0, n_frags = 0, ctrl = 0, frags_in = 0;
    u32 rd_us = 0, wr_us = 0, eng_us = 0, db_us = 0, info_us = 0;
    u32 placed = 0;     // where the next input beat belongs; in_wr counts the beats written
    int inputs = 0;     // input transfers so far
    std::string fault;
    int in_fd = -1, log_fd = -1, times_fd = -1;
    int moves = 0;
    RecordSource src;
    bool stop = false;
    std::string broken;
    std::thread eng;

    StubDev(const std::string& spec, bool trace) {
        std::string calls, tr;
        u32 ptr = 0;
        for (size_t i = 0; i < spec.size();) {
            size_t j = spec.find(',', i);
            if (j == std::string::npos) j = spec.size();
            const std::string kv = spec.substr(i, j - i);
            const size_t q = kv.find('=');
            const std::string k = kv.substr(0, q), v = q == std::string::npos ? "" : kv.substr(q + 1);
            if (k == "calls") calls = v;
            else if (k == "trace") tr = v;
            else if (k == "ptr") ptr = u32(strtoul(v.c_str(), nullptr, 0));
            else if (k == "rd_us") rd_us = u32(atoi(v.c_str()));
            else if (k == "wr_us") wr_us = u32(atoi(v.c_str()));
            else if (k == "eng_us") eng_us = u32(atoi(v.c_str()));
            else if (k == "db_us") db_us = u32(atoi(v.c_str()));
            else if (k == "info_us") info_us = u32(atoi(v.c_str()));
            else if (k == "fault") fault = v;
            else if (k == "in" || k == "log" || k == "times") {
                int& fd = k == "in" ? in_fd : k == "log" ? log_fd : times_fd;
                fd = open(v.c_str(), O_WRONLY | O_CREAT | O_TRUNC | O_APPEND | O_CLOEXEC, 0644);
                if (fd < 0) die("cannot open %s", v.c_str());
            } else die("stub: unknown key %s", k.c_str());
            i = j + 1;
        }
        src.open(calls, tr, trace);
        placed = in_head = in_tail = in_wr = out_head = out_tail = last_head = ptr;
        if (fault == "dirty") in_head = in_wr = ptr + 1;
        eng = std::thread([this] {
            try {
                engine();
            } catch (const std::exception& e) {
                std::lock_guard<std::mutex> g(mu);
                broken = e.what();
                cv.notify_all();
            }
        });
    }
    ~StubDev() override {
        {
            std::lock_guard<std::mutex> g(mu);
            stop = true;
            cv.notify_all();
        }
        eng.join();
        if (in_fd >= 0) close(in_fd);
        if (log_fd >= 0) close(log_fd);
        if (times_fd >= 0) close(times_fd);
    }

    void note(char c) {
        if (log_fd >= 0 && write(log_fd, &c, 1) != 1) die("stub: log");
    }
    // the time a transfer takes: like the driver's wait, a signal that reaches this thread ends it
    void busy(u32 us) {
        note('B');
        timespec t{time_t(us / 1000000), long(us % 1000000) * 1000};
        if (us && nanosleep(&t, nullptr)) {
            note('I');
            die("stub: a signal interrupted a transfer");
        }
        note('E');
    }
    // the third transfer of a direction fails the way the fault says
    void inject(const char* op, u64 a, u64 n) {
        const std::string f = fault, o = op;
        if ((o == "H2C" ? f.rfind("h2c_", 0) : f.rfind("c2h_", 0)) != 0 || ++moves < 3) return;
        const std::string kind = f.substr(4);
        dma_result(op, a, kind == "short" ? long(n / 2) : -1, n, kind == "eio" ? EIO : 512);
    }

    void nap(std::unique_lock<std::mutex>& lk, u32 us) {
        if (us) cv.wait_for(lk, std::chrono::microseconds(us), [&] { return stop; });
    }

    // the offset of the first CALL record
    static u64 trace_end(const std::vector<u8>& r, bool trace) {
        u64 at = 0;
        if (trace)
            while (get64(&r[at]) >> 56 != 3) at += 8;
        return trace ? at + 8 : 0;
    }

    // from the third input transfer on: someone else's ABORT is flushing km_buf, or has cleared its pointers
    bool since(const char* f) const { return fault == f && inputs >= 3; }

    void engine() {
        std::unique_lock<std::mutex> lk(mu);
        std::vector<u8> got, rec;
        u64 first = 0, early_n = 0;
        for (;;) {
            cv.wait(lk, [&] { return stop || (status & ST_BUSY); });
            if (stop) return;
            got.clear();
            const bool early = fault == "early" && first == 0;  // batch 0's records, all of them right, before any of its input
            if (early) {
                rec.assign(1 << 20, 0);
                early_n = src.batch(0, n_frags, rec.data(), rec.size());
                memcpy(out.data() + u64(out_head % OUT) * 32, rec.data(), early_n);  // the ring is empty, ptr is 0
                out_head += u32((early_n + 31) / 32);
            }
            u32 left = 0;
            bool active = false;
            while (!active || left) {
                cv.wait(lk, [&] { return stop || ((active || !queue.empty()) && in_head != in_tail); });
                if (stop) return;
                if (!active) {
                    left = queue[0];
                    active = true;
                }
                const u32 k = std::min({in_head - in_tail, left, 4096u});
                for (u32 i = 0; i < k; i++) {
                    const u8* p = &in[u64((in_tail + i) % IN) * 32];
                    got.insert(got.end(), p, p + 32);
                }
                in_tail += k;
                left -= k;
                nap(lk, eng_us);
            }
            queue.erase(queue.begin());
            batches++;
            u64 at = 0;
            for (u32 i = 0; i < n_frags; i++) {
                if (at + 8 > got.size()) die("stub: the batch ends before fragment %u", i);
                const u32 h = get32(&got[at]);
                if (h > LEN_MAX) die("stub: fragment %u has header 0x%x", i, h);
                at += frag_bytes(h);
            }
            if ((at + 31) / 32 * 32 != got.size()) die("stub: %llu bytes framed, %zu received", (unsigned long long)at, got.size());
            for (u64 i = at; i < got.size(); i++)
                if (got[i]) die("stub: the last beat is not zero-padded");
            if (in_fd >= 0 && write(in_fd, got.data(), at) != ssize_t(at)) die("stub: write");
            frags_in = n_frags;
            rec.resize(1 << 20);
            u64 n = early_n;
            for (const u64 s_at = src.at, s_tat = src.tat; !early;) {
                try {
                    n = src.batch(first, n_frags, rec.data(), rec.size());
                    break;
                } catch (const Error& e) {
                    if (!strstr(e.what(), "than the batch can have")) throw;
                    src.at = s_at;
                    src.tat = s_tat;
                    rec.resize(rec.size() * 2);
                }
            }
            first += n_frags;
            const bool stuck = fault == "hang" || (fault == "bad_index_hang" && batches == 2) ||  // records, but never DONE
                               (fault == "errors_hang" && batches == 4);
            // errors_*: READ_ERR in batches 1 and 2, TAXON_ERR and WR_LAG in batch 2, none in batch 3, which ends the run
            const bool errors = fault.rfind("errors_", 0) == 0;
            const u32 bits = errors && batches == 2 ? 1 << 6 : errors && batches == 3 ? 1 << 6 | 1 << 3 : fault == "framing" ? 4 : 0;
            if (errors && batches == 3) sticky |= 1 << 11;
            if (fault == "errors_bad_index" && batches == 4) rec[(trace_end(rec, src.trace))] ^= 1;
            if (fault.rfind("bad_index", 0) == 0 && batches == 2) rec[(trace_end(rec, src.trace))] ^= 1;
            if (fault == "short_records") n -= 16;
            const u32 beats = early ? 0 : u32((n + 31) / 32);
            if (early) status = (status & ~ST_BUSY) | ST_DONE;
            rec.resize(u64(beats) * 32);
            for (u32 i = 0; i < beats;) {
                // DONE rises while the last beats are still in the slices before km_buf, LAST_HEAD still the old batch's
                if (beats - i <= 64 && !(status & ST_DONE) && !stuck) {
                    status = (status & ~ST_BUSY) | ST_DONE | bits;
                    lk.unlock();
                    usleep(300);
                    lk.lock();
                }
                cv.wait(lk, [&] { return stop || out_head - out_tail < OUT; });
                if (stop) return;
                const u32 k = std::min({beats - i, OUT - (out_head - out_tail), beats - i > 64 ? beats - i - 64 : 64u, 2048u});
                for (u32 j = 0; j < k; j++) memcpy(&out[u64((out_head + j) % OUT) * 32], &rec[u64(i + j) * 32], 32);
                out_head += k;
                i += k;
            }
            if (stuck) {
                cv.wait(lk, [&] { return stop; });
                return;
            }
            // the last beats can be read before the tlast bookkeeping is seen
            lk.unlock();
            usleep(100);
            lk.lock();
            last_head = out_head;
            last_info = n % 32 ? u32(n % 32) : 32;
            tlasts++;
        }
    }

    u32 rd(u32 a) override {
        if (a == KB_LAST_INFO && info_us) usleep(info_us);
        std::lock_guard<std::mutex> g(mu);
        if (!broken.empty()) die("%s", broken.c_str());
        if (since("gone")) return 0xFFFFFFFF;  // what a read returns when the endpoint has left the bus
        switch (a) {
            case CSR_MAGIC: return KM_MAGIC;
            case CSR_CALIB: return fault == "calib" ? 0x7 : 0xF;
            case CSR_C: return fault == "no_table" ? 0 : 1009;
            case CSR_NODE_COUNT: return 7;
            case CSR_STATUS: return status;
            case CSR_GO_COUNT: return go_count;
            case CSR_FRAGS_IN: return frags_in;
            case KB_ID: return KB_MAGIC;
            case KB_CAPS: return 4 << 16 | 15 << 8 | 16;
            case KB_STATUS: return sticky | (since("flush") ? KBS_FLUSHING : 0);
            case KB_IN_HEAD: return in_head;
            case KB_IN_TAIL: return since("tail_back") ? 0 : in_tail;
            case KB_IN_WR: return in_wr;
            case KB_BATCHES: return u32(queue.size()) << 16 | (batches & 0xFFFF);
            case KB_OUT_HEAD: return out_head;
            case KB_OUT_TAIL: return out_tail;
            case KB_LAST_HEAD: return last_head;
            case KB_LAST_INFO: return last_info;
            case KB_TLASTS: return tlasts;
            default: return 0;
        }
    }

    void wr(u32 a, u32 v) override {
        if (a == KB_IN_HEAD && db_us) usleep(db_us);
        std::lock_guard<std::mutex> g(mu);
        const bool busy = status & ST_BUSY;
        if (a >= KB && since("flush")) die("stub: register 0x%x written while FLUSHING", a);
        switch (a) {
            case CSR_N_FRAGS:
            case CSR_CTRL:
                if (busy) status |= 1 << 5;
                else (a == CSR_CTRL ? ctrl : n_frags) = v;
                break;
            case CSR_GO:
                if (busy) {
                    status |= 1 << 5;
                } else {
                    status = ST_BUSY;
                    go_count++;
                }
                break;
            case KB_IN_HEAD:
                if (v - in_tail > IN || v - in_head > IN) {
                    sticky |= 1 << 8;
                    break;
                }
                if (v - in_tail > in_wr - in_tail || fault == "wr_lag") sticky |= 1 << 11;
                in_head = v;
                break;
            case KB_OUT_TAIL:
                if (v - out_tail > out_head - out_tail) sticky |= 1 << 8;
                else out_tail = v;
                break;
            case KB_BATCH_BEATS:
                if (!v || queue.size() >= 4) sticky |= 1 << 9;
                else queue.push_back(v);
                break;
            default: die("stub: write to register 0x%x", a);
        }
        cv.notify_all();
    }

    void h2c(u64 a, const u8* p, u64 n) override {
        busy(wr_us);
        inject("H2C", a, n);
        std::lock_guard<std::mutex> g(mu);
        a -= KBUF_ADDR;
        if (reinterpret_cast<uintptr_t>(p) & 31) die("stub: H2C buffer is not 32 B aligned");
        if (n % 32 || a + n > in.size() || a != u64(placed % IN) * 32) die("stub: H2C of %llu bytes at 0x%llx", (unsigned long long)n, (unsigned long long)a);
        if (placed + u32(n / 32) - in_tail > IN) die("stub: H2C overwrites beats not yet taken");
        memcpy(&in[a], p, n);
        placed += u32(n / 32);
        in_wr += u32(n / 32) * (++inputs == 3 && fault == "dup_write" ? 2 : 1);
        if (times_fd >= 0) dprintf(times_fd, "%llu\n", (unsigned long long)now_ns());
    }

    void c2h(u64 a, u8* p, u64 n) override {
        busy(rd_us);
        inject("C2H", a, n);
        std::lock_guard<std::mutex> g(mu);
        a -= KBUF_ADDR + KBUF_OUT;
        if (reinterpret_cast<uintptr_t>(p) & 4095) die("stub: C2H buffer is not page aligned");
        if (n % 32 || a + n > out.size()) die("stub: C2H of %llu bytes at 0x%llx", (unsigned long long)n, (unsigned long long)a);
        memcpy(p, &out[a], n);
    }
};
}  // namespace

std::unique_ptr<Dev> open_stub(const std::string& spec, bool trace) { return std::make_unique<StubDev>(spec, trace); }
