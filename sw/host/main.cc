// SPDX-License-Identifier: Apache-2.0
// km_host: the timed host tool of the kmer core (Gate 2 Task 10; MEASUREMENT.md "End-to-end clock").
#include <cerrno>
#include <csignal>
#include <fcntl.h>
#include <sys/resource.h>
#include <sys/stat.h>
#include <unistd.h>

#include <algorithm>
#include <mutex>
#include <thread>

#include "ring.h"

static const char USAGE[] = R"(usage:
  km_host pack     --fq1 F [--fq2 F] --batch-frags N --out F --batches F [--threads T]
  km_host classify --fq1 F [--fq2 F] --extid F --threads T [--batch-frags 262144] [--batch-ramp N,N,...]
                   [--chunk 524288] [--ring-cut 1] [--trace]
                   --out PATH --calls F --stamps F --counters F [--escalate-cmd CMD] --backend B
back ends:
  xdma:/dev/xdma0               the card; only under `cardctl exec pcie --project kmer` and with the
                                inherited board lock (KM_BOARD_LOCK_FD)
  file:<calls.bin>[,<trace.bin>]  records from files. With --trace and no trace.bin the first file is the card's own
                                record stream (TRACE, END, CALL per fragment)
  stub:calls=F[,trace=F][,...]  a memory-backed card (tests)
  sim:<socket>                  the simulated shell, tb/tb_km_live.sv (tests)
less used: [--segment BYTES] [--host-ring BYTES] [--timeout-s 10] [--model-timeout-s 60] [--input mmap|pread]

pack      writes each batch's bytes (docs/arch.md 10.1) one after the other, without padding between batches; --batches
          has one line "n_frags n_bytes 0" per batch.
classify  --out: the lines (columns 1-4; with --trace all five). --calls: the CALL records with read_index counted over
          the whole input; with --trace also <calls>.trace, the TRACE and END records. --stamps, --counters: JSON. Every
          output is written as <name>.part and renamed when the run has succeeded; an existing file is refused.
          --chunk: a power of two up to half the card's input ring (1048576). --ring-cut 1: a transfer that would
          cross the ring's end stops there; 0: it takes two writes and a copy. --counters also has the writer thread's time by
          phase, per chunk ("writer"), and every card-to-host read ("reads").
          A batch ends early when its packed bytes reach a quarter of the host ring (default 256 MiB).
          --batch-ramp: the fragments of batch 0, 1, ...; every later batch has --batch-frags. --stamps records the ramp
          and each batch's n_frags.
exit: 0  good
      1  failed, no output. After its message, as after that of exit 5 or of a signal, one line "km_host: the card's error bits
         in the N complete batches: ..." names those bits and the first batch that showed each, if there were any
      2  usage or refusal
      4  complete, but the run is void: the card reported an error bit, or a MALFORMED, OVERSIZE or PROBE_OVERRUN fragment
         (the files are written; see "error_bits", "malformed", "oversize", "probe_overrun" in --counters)
      5  stopped, because the card's records are wrong. The message is "km_host: records: CHECK: ...", CHECK = framing or
         call. Two files only: <calls>.raw, every record received so far as the card sent it (read_index within the batch,
         batches one after the other, TRACE and END records included), and --counters with "failed" and each batch's
         "out_bytes" in <calls>.raw. "out_bytes_exact" true: the batch had ended, and the size is the card's own. false: it was
         still arriving; whole 32 B beats are kept, and if the last one was already read, its padding (at most 24 B) follows
         the last record. If these files cannot be written, the message comes first, then the reason, and the exit is 1
)";

struct Usage : Error {
    using Error::Error;
};

struct Args {
    std::vector<std::pair<std::string, std::string>> v;
    std::string take(const char* k, const char* def = nullptr) {
        for (size_t i = 0; i < v.size(); i++)
            if (v[i].first == k) {
                std::string r = v[i].second;
                v.erase(v.begin() + long(i));
                return r;
            }
        if (!def) throw Usage(std::string("missing ") + k);
        return def;
    }
    u64 num(const char* k, const char* def, u64 lo, u64 hi) {
        const std::string s = take(k, def);
        char* e;
        errno = 0;
        const u64 x = strtoull(s.c_str(), &e, 10);
        if (s.empty() || *e || errno || x < lo || x > hi) throw Usage(std::string(k) + " " + s + ": out of range");
        return x;
    }
};

// Written as <path>.part, given its name only by commit(). A device or pipe is written directly.
struct OutFile {
    std::string path, part;
    int fd = -1;
    void open(const std::string& p) {
        path = p;
        struct stat st;
        const bool there = stat(p.c_str(), &st) == 0;
        if (there && S_ISREG(st.st_mode)) throw Usage(p + " exists; it is not overwritten");
        part = there ? "" : p + ".part";
        fd = ::open((there ? p : part).c_str(), O_WRONLY | O_CREAT | O_TRUNC | O_CLOEXEC, 0644);
        if (fd < 0) throw Usage(p + ": " + strerror(errno));
    }
    void write(const void* d, u64 n) {
        const char* c = static_cast<const char*>(d);
        while (n) {
            const ssize_t w = ::write(fd, c, n);
            if (w < 0 && errno == EINTR) continue;
            if (w <= 0) die("write %s: %s", path.c_str(), strerror(errno));
            c += w;
            n -= u64(w);
        }
    }
    void close() {
        const int f = fd;
        fd = -1;
        if (f >= 0 && ::close(f)) die("close %s: %s", path.c_str(), strerror(errno));
    }
    void commit() {
        close();
        if (part.empty()) return;
        if (rename(part.c_str(), path.c_str())) die("rename %s: %s", part.c_str(), strerror(errno));
        part.clear();
    }
    ~OutFile() {
        if (fd >= 0) ::close(fd);
        if (!part.empty()) unlink(part.c_str());
    }
};

// A signal that reaches a thread inside an XDMA call makes the driver stop the engine and release the host pages without
// waiting for it to go idle (libxdma.c, the interrupted wait in xdma_xfer_submit), so the card may write into freed memory.
// So every thread of `classify` runs with signals blocked, and one thread takes INT, TERM, HUP and QUIT: while the pipeline
// runs it stops it, and the transfers in progress return first; otherwise the signal has its default effect.
struct Signalled {
    int sig;
};
class Signals {
public:
    Signals() {
        sigset_t all;
        sigfillset(&all);
        for (int s : {SIGSEGV, SIGBUS, SIGFPE, SIGILL, SIGABRT, SIGTRAP, SIGSYS}) sigdelset(&all, s);
        pthread_sigmask(SIG_SETMASK, &all, nullptr);
        t_ = std::thread([this] { run(); });
    }
    ~Signals() {
        pthread_kill(t_.native_handle(), SIGUSR1);
        t_.join();
    }
    // from here to leave(), a signal calls f instead of ending the process
    void enter(std::function<void(int)> f) {
        std::lock_guard<std::mutex> g(mu_);
        f_ = std::move(f);
    }
    void leave() {
        std::lock_guard<std::mutex> g(mu_);
        f_ = nullptr;
        if (sig_) throw Signalled{sig_};
    }
    [[noreturn]] static void die_of(int sig) {
        signal(sig, SIG_DFL);
        sigset_t s;
        sigemptyset(&s);
        sigaddset(&s, sig);
        pthread_sigmask(SIG_UNBLOCK, &s, nullptr);
        raise(sig);
        _exit(128 + sig);
    }

private:
    void run() {
        sigset_t s;
        sigemptyset(&s);
        for (int x : {SIGINT, SIGTERM, SIGHUP, SIGQUIT, SIGUSR1}) sigaddset(&s, x);
        for (;;) {
            int sig = 0;
            if (sigwait(&s, &sig)) continue;
            if (sig == SIGUSR1) return;
            std::lock_guard<std::mutex> g(mu_);
            if (!f_) die_of(sig);
            sig_ = sig;
            f_(sig);
        }
    }
    std::mutex mu_;
    std::function<void(int)> f_;
    int sig_ = 0;
    std::thread t_;
};

static double load1() {
    double l = -1;
    if (getloadavg(&l, 1) != 1) l = -1;
    return l;
}

static void read_cfg(Args& a, PipeCfg& c, const char* threads_def) {
    c.fq1 = a.take("--fq1");
    c.fq2 = a.take("--fq2", "");
    c.threads = int(a.num("--threads", threads_def, 1, 256));
    c.batch_frags = u32(a.num("--batch-frags", "262144", 1, 1u << 30));
    const std::string ramp = a.take("--batch-ramp", "");
    for (size_t i = 0; i < ramp.size();) {
        const size_t j = std::min(ramp.find(',', i), ramp.size());
        const std::string x = ramp.substr(i, j - i);
        if (x.empty() || x.size() > 9 || x.find_first_not_of("0123456789") != std::string::npos || !atoi(x.c_str()) || j + 1 == ramp.size())
            throw Usage("--batch-ramp " + ramp + ": numbers from 1, separated by commas");
        c.batch_ramp.push_back(u32(atoi(x.c_str())));
        i = j + 1;
    }
    const std::string in = a.take("--input", "mmap");
    if (in != "mmap" && in != "pread") throw Usage("--input is mmap or pread");
    c.input = in == "mmap" ? Input::mmap : Input::pread;
    c.segment = a.num("--segment", "1048576", 1, 1ull << 30);
    c.host_ring = a.num("--host-ring", "268435456", 64u << 10, 1ull << 34);
    if (c.host_ring & (c.host_ring - 1)) throw Usage("--host-ring must be a power of two");
}

static int cmd_pack(Args& a) {
    PipeCfg c;
    read_cfg(a, c, "8");
    OutFile out, batches;
    const std::string po = a.take("--out"), pb = a.take("--batches");
    if (!a.v.empty()) throw Usage("unknown option " + a.v[0].first);
    out.open(po);
    batches.open(pb);
    std::unique_ptr<Backend> be = pack_backend(out.fd);
    Pipe p(c, nullptr, nullptr, -1);
    p.start_threads();
    be->start(p);
    try {
        p.open_input();
        p.wait_done();
    } catch (const std::exception& e) {
        p.fail(e);
    }
    be->join();
    p.stop();
    if (p.failed()) throw Error(p.error());
    std::string s;
    u64 bytes = 0;
    for (auto& b : p.sent) {
        s += strf("%u %llu 0\n", b->n, (unsigned long long)b->bytes);
        bytes += b->bytes;
    }
    batches.write(s.data(), s.size());
    out.commit();
    batches.commit();
    printf("PACK fragments=%llu bases=%llu bytes=%llu batches=%zu reader=%s\n", (unsigned long long)p.frags,
           (unsigned long long)p.bases, (unsigned long long)bytes, p.sent.size(), p.slow ? "exact" : "fast");
    return 0;
}

static std::string jstr(const std::string& s) {
    std::string o = "\"";
    for (char ch : s) {
        if (ch == '"' || ch == '\\') o += '\\';
        if (u8(ch) < 0x20) o += strf("\\u%04x", ch);
        else o += ch;
    }
    return o + "\"";
}

typedef unsigned long long ull;

// The writer thread's times and the C2H reads (ring.h), all in ns of CLOCK_MONOTONIC.
static std::string log_json(const Backend& be) {
    typedef WriterLog W;
    static const char* const phase[W::NCHUNK] = {"pack_wait", "tail_read", "ring_full", "pwrite", "copy", "doorbell", "consumed"};
    static const char* const of_batch[W::NBATCH] = {"batch_wait", "queue_wait", "end_check"};
    const W& w = be.wlog;
    const auto names = [](const char* const* v, int n) {
        std::string s;
        for (int i = 0; i < n; i++) s += strf("%s\"%s\"", i ? ", " : "", v[i]);
        return s;
    };
    const auto values = [](const u64* v, int n) {
        std::string s;
        for (int i = 0; i < n; i++) s += strf(", %llu", (ull)v[i]);
        return s;
    };
    u64 sum[W::NCHUNK] = {}, bsum[W::NBATCH] = {};
    std::string chunks, batches, list;
    u64 pieces = 0;
    for (const W::Chunk& c : w.chunks) {
        for (int i = 0; i < W::NCHUNK; i++) sum[i] += c.ns[i];
        pieces += c.pieces;
        chunks += strf("%s[%u, %u, %u, %llu", chunks.empty() ? "" : ",\n", c.batch, c.pieces, c.polls, (ull)c.start) + values(c.ns, W::NCHUNK) + "]";
    }
    for (const W::Of& b : w.batches) {
        for (int i = 0; i < W::NBATCH; i++) bsum[i] += b.ns[i];
        batches += (batches.empty() ? "[" : ", [") + values(b.ns, W::NBATCH).substr(2) + "]";
    }
    std::string j = strf("\"writer\": {\"thread_ns\": %llu, \"last_wait_ns\": %llu, \"pwrites\": %llu, \"sum_ns\": {", (ull)w.thread_ns,
                         (ull)w.last_wait_ns, (ull)pieces);
    for (int i = 0; i < W::NCHUNK; i++) j += strf("\"%s\": %llu, ", phase[i], (ull)sum[i]);
    for (int i = 0; i < W::NBATCH; i++) j += strf("%s\"%s\": %llu", i ? ", " : "", of_batch[i], (ull)bsum[i]);
    j += "},\n\"batch_columns\": [" + names(of_batch, W::NBATCH) + "], \"batches\": [" + batches +
         "],\n\"chunk_columns\": [\"batch\", \"pieces\", \"ring_polls\", \"pwrite_start\", " + names(phase, W::NCHUNK) + "], \"chunks\": [\n" +
         chunks + "]},\n";
    // both lists are in order of time, and neither overlaps itself: one walk finds the time during which a read ran beside a write
    u64 bytes = 0, ns = 0, largest = 0, beside = 0;
    size_t k = 0;
    for (const ReadLog& r : be.reads) {
        bytes += r.bytes;
        ns += r.ns;
        largest = std::max(largest, r.bytes);
        const auto end = [&](size_t i) { return w.chunks[i].start + w.chunks[i].ns[W::PWRITE] + w.chunks[i].ns[W::COPY]; };
        while (k < w.chunks.size() && end(k) <= r.start) k++;
        for (size_t i = k; i < w.chunks.size() && w.chunks[i].start < r.start + r.ns; i++)
            beside += std::min(end(i), r.start + r.ns) - std::max(w.chunks[i].start, r.start);
        list += strf("%s[%llu, %llu, %llu]", list.empty() ? "" : ", ", (ull)r.start, (ull)r.ns, (ull)r.bytes);
    }
    return j + strf("\"reads\": {\"calls\": %zu, \"bytes\": %llu, \"ns\": %llu, \"largest\": %llu, \"beside_pwrite_ns\": %llu, "
                    "\"columns\": [\"start\", \"ns\", \"bytes\"], \"list\": [", be.reads.size(), (ull)bytes, (ull)ns, (ull)largest, (ull)beside) +
           list + "]}";
}

// failed: empty, or why the records are wrong (exit 5)
static std::string counters_json(const Pipe& p, const Backend& be_, const Tally& t, const std::string& failed) {
    const Backend* be = &be_;
    std::string j = "{" + (failed.empty() ? std::string() : "\"failed\": " + jstr(failed) + ", ") +
                    strf("\"n_frags\": %llu, \"classified_by_card\": %llu, \"escalate\": %llu, \"probe_overrun\": %llu, "
                         "\"oversize\": %llu, \"malformed\": %llu, \"host_only\": %llu, \"error_bits\": %u,\n\"batches\": [",
                         (ull)p.frags, (ull)t.classified, (ull)t.escalate, (ull)t.overrun, (ull)t.oversize,
                         (ull)t.malformed, (ull)t.host_only, be->error_bits);
    for (size_t i = 0; i < p.sent.size(); i++) {
        const Batch& b = *p.sent[i];
        j += strf("%s\n{\"batch\": %zu, \"first_frag\": %llu, \"n_frags\": %u, \"bases\": %llu, \"in_bytes\": %llu, \"out_bytes\": %llu",
                  i ? "," : "", i, (ull)b.first, b.n, (ull)b.bases, (ull)b.bytes, (ull)b.rec_bytes);
        if (!failed.empty()) j += strf(", \"out_bytes_exact\": %s", b.rec_exact ? "true" : "false");
        if (i < be->counters.size()) {
            const BatchCounters& k = be->counters[i];
            j += strf(", \"status\": %u, \"kb_status\": %u, \"t_go_ns\": %llu, \"t_done_ns\": %llu, \"t_read_ns\": %llu", k.status, k.kb_status,
                      (ull)k.t_go, (ull)k.t_done, (ull)k.t_read);
            for (auto& [n, v] : k.v) j += strf(", \"%s\": %llu", n.c_str(), (ull)v);
        }
        j += "}";
    }
    return j + "\n],\n" + log_json(be_) + "}\n";
}

// For a run that ends early: the error bits that complete batches left, each with the first batch that showed it. The next
// GO has cleared those of STATUS on the card, and without this line they would be told nowhere. Empty if there is none.
static std::string card_bits;

static std::string name_error_bits(const std::vector<BatchCounters>& batches) {
    std::string s;
    auto add = [&](const char* reg, const ErrorBit& e, u32 BatchCounters::*word) {
        for (size_t k = 0; k < batches.size(); k++)
            if (batches[k].*word >> e.bit & 1) {
                s += strf("%s %s.%s first in batch %zu", s.empty() ? "" : ",", reg, e.name, k);
                return;
            }
    };
    for (const ErrorBit& e : ST_ERROR_NAMES) add("STATUS", e, &BatchCounters::status);
    for (const ErrorBit& e : KBS_ERROR_NAMES) add("KB_STATUS", e, &BatchCounters::kb_status);
    return s.empty() ? s : strf("km_host: the card's error bits in the %zu complete batches:", batches.size()) + s + "\n";
}

static int cmd_classify(Args& a) {
    Signals signals;  // before any thread or device
    PipeCfg c;
    read_cfg(a, c, nullptr);
    c.trace = a.take("--trace", "0") == "1";
    const u64 chunk = a.num("--chunk", "524288", 4096, 64u << 20);
    if (chunk & (chunk - 1)) throw Usage("--chunk must be a power of two");
    const bool cut = a.num("--ring-cut", "1", 0, 1);
    const double timeout_s = double(a.num("--timeout-s", "10", 1, 3600)), model_s = double(a.num("--model-timeout-s", "60", 1, 3600));
    const std::string extid = a.take("--extid"), esc = a.take("--escalate-cmd", ""), be_s = a.take("--backend");
    const std::string p_out = a.take("--out"), p_calls = a.take("--calls"), p_stamps = a.take("--stamps"),
                      p_counters = a.take("--counters");
    if (!a.v.empty()) throw Usage("unknown option " + a.v[0].first);

    const size_t col = be_s.find(':');
    const std::string kind = be_s.substr(0, col), arg = col == std::string::npos ? "" : be_s.substr(col + 1);
    std::unique_ptr<Backend> be;
    if (kind == "xdma") {
        std::unique_ptr<Dev> d;
        try {
            d = open_xdma(arg);
        } catch (const Error& e) {
            throw Usage(e.what());
        }
        be = ring_backend(std::move(d), c.trace, chunk, cut, timeout_s);
    } else if (kind == "stub") {
        be = ring_backend(open_stub(arg, c.trace), c.trace, chunk, cut, timeout_s);
    } else if (kind == "sim") {
        be = ring_backend(open_sim(arg), c.trace, chunk, cut, timeout_s);
    } else if (kind == "file") {
        const size_t k = arg.find(',');
        be = file_backend(arg.substr(0, k), k == std::string::npos ? "" : arg.substr(k + 1), c.trace, chunk);
    } else {
        throw Usage("unknown back end " + be_s);
    }

    OutFile out, calls, trace, stamps, counters, raw;
    if (access((p_calls + ".raw").c_str(), F_OK) == 0) throw Usage(p_calls + ".raw exists; it is not overwritten");
    out.open(p_out);
    calls.open(p_calls);
    if (c.trace) trace.open(p_calls + ".trace");
    stamps.open(p_stamps);
    counters.open(p_counters);

    Extid ext;
    ext.load(extid);
    Escalator model;
    if (!esc.empty()) model.start(esc, 600, model_s);
    Formatter fmt(ext, model, !c.fq2.empty(), c.trace);
    be->prepare();
    // The Pipe must outlive the back end's threads: every path below joins them first.
    Pipe p(c, [&fmt](const Batch& b, const Unit& u, Text& t) { fmt(b, u, t); }, [&fmt](Text& t) { fmt.fill(t); }, out.fd);
    p.on_fail = [&model] { model.interrupt(); };  // whatever failed, an answer in progress is not waited for
    signals.enter([&](int sig) { p.fail(strf("stopped by signal %d", sig)); });
    rusage ru0, ru1;
    getrusage(RUSAGE_SELF, &ru0);
    const double load_before = load1();
    u64 t0 = 0, t1 = 0;
    try {
        p.start_threads();
        be->start(p);
        t0 = now_ns();
        p.open_input();
        p.wait_done();
        be->join();  // the last batch's completion and counters are CSR access: inside the clock
        if (!p.failed()) {  // after a failure a worker may still be writing: closed once the threads are gone
            out.close();
            t1 = now_ns();
        }
    } catch (const std::exception& e) {
        p.fail(e);
    }
    getrusage(RUSAGE_SELF, &ru1);
    be->join();  // every transfer has returned
    card_bits = name_error_bits(be->counters);  // told if this run ends without its counters file, or with exit 5
    p.stop();
    signals.leave();
    if (p.failed() && !p.bad_records()) throw Error(p.error());

    if (p.failed()) {
        fprintf(stderr, "km_host: records: %s\n", p.error().c_str());  // first: whatever happens to the files
        try {
            raw.open(p_calls + ".raw");
            for (auto& b : p.sent)
                if (b->recs) raw.write(b->recs, b->rec_bytes);
            const std::string s = counters_json(p, *be, fmt.tally, p.error());
            counters.write(s.data(), s.size());
            raw.commit();
            counters.commit();
        } catch (const std::exception& e) {
            die("the records could not be kept: %s", e.what());
        }
        fputs(card_bits.c_str(), stderr);
        return 5;
    }

    // After the clock: the records, then the stamps.
    std::vector<u8> cb, tb;
    for (auto& b : p.sent) {
        cb.clear();
        tb.clear();
        const u8* r = b->recs;
        for (u32 i = 0; i < b->n; i++) {
            const u8* q = r;
            if (c.trace) {
                while (get64(r) >> 56 != 3) r += 8;
                r += 8;
                tb.insert(tb.end(), q, r);
            }
            cb.insert(cb.end(), r, r + 16);
            const u32 g = u32(b->first + i);
            memcpy(&cb[cb.size() - 16], &g, 4);
            r += 16;
        }
        calls.write(cb.data(), cb.size());
        if (c.trace) trace.write(tb.data(), tb.size());
    }
    const Tally& t = fmt.tally;
    std::string j = counters_json(p, *be, t, "");
    counters.write(j.data(), j.size());

    const double s = double(t1 - t0) * 1e-9;
    j = strf("{\"t0_ns\": %llu, \"t1_ns\": %llu, \"n_frags\": %llu, \"bases\": %llu, \"paired\": %s, \"trace\": %s, "
             "\"threads\": %d, \"batch_frags\": %u, \"chunk\": %llu, \"ring_cut\": %d, \"segment\": %llu, \"reader\": \"%s\", "
             "\"exact_from_frag\": %llu, \"load1_before\": %.2f, \"load1_after\": %.2f, \"backend\": ",
             (ull)t0, (ull)t1, (ull)p.frags, (ull)p.bases, c.fq2.empty() ? "false" : "true", c.trace ? "true" : "false",
             c.threads, c.batch_frags, (ull)chunk, int(cut), (ull)c.segment, p.slow ? "exact" : "fast", (ull)p.slow_from, load_before,
             load1());
    j += jstr(be_s) + strf(",\n\"io_threads\": %d, \"nice\": %d, \"input\": \"%s\", \"host_ring\": %llu, \"batch_ramp\": [", be->io_threads,
                           getpriority(PRIO_PROCESS, 0), c.input == Input::mmap ? "mmap" : "pread", (ull)c.host_ring);
    for (size_t i = 0; i < c.batch_ramp.size(); i++) j += strf("%s%u", i ? ", " : "", c.batch_ramp[i]);
    j += "]";
    // elapsed time and running time per kind of work, summed over the workers ("write": any thread; "model": its own thread)
    for (const bool w : {true, false}) {
        const auto v = [w](const StageTime& s) { return ull(w ? s.wall : s.cpu); };
        j += strf(",\n\"%s\": {\"parse\": %llu, \"pack\": %llu, \"format\": %llu, \"write\": %llu, \"model\": %llu}",
                  w ? "worker_ns" : "worker_cpu_ns", v(p.parse_t), v(p.pack_t), v(p.format_t), v(p.write_t), v(p.model_t));
    }
    const auto us = [](const timeval& a, const timeval& b) { return ull((b.tv_sec - a.tv_sec) * 1000000ll + b.tv_usec - a.tv_usec); };
    j += strf(",\n\"model_lines\": %llu, \"most_segments\": %u, \"process\": {\"user_us\": %llu, \"system_us\": %llu, "
              "\"minor_faults\": %ld, \"voluntary_switches\": %ld, \"involuntary_switches\": %ld}",
              (ull)p.model_lines, p.most_segs, us(ru0.ru_utime, ru1.ru_utime), us(ru0.ru_stime, ru1.ru_stime),
              ru1.ru_minflt - ru0.ru_minflt, ru1.ru_nvcsw - ru0.ru_nvcsw, ru1.ru_nivcsw - ru0.ru_nivcsw);
    j += ",\n\"batches\": [";
    for (size_t i = 0; i < p.sent.size(); i++)  // sized: the byte count is known; packed: every byte is in the host ring
        j += strf("%s\n{\"batch\": %zu, \"n_frags\": %u, \"sized_ns\": %llu, \"packed_ns\": %llu}", i ? "," : "", i, p.sent[i]->n, (ull)p.sent[i]->t_closed,
                  (ull)p.sent[i]->t_packed);
    j += "\n],\n\"transfers\": [";
    for (size_t i = 0; i < be->transfers.size(); i++) {
        const Transfer& x = be->transfers[i];
        j += strf("%s\n{\"batch\": %u, \"bytes\": %llu, \"full\": %s, \"t_ns\": %llu}", i ? "," : "", x.batch, (ull)x.bytes,
                  x.full ? "true" : "false", (ull)x.t_ns);
    }
    j += "\n]}\n";
    stamps.write(j.data(), j.size());
    out.commit();
    calls.commit();
    if (c.trace) trace.commit();
    counters.commit();
    stamps.commit();  // last: its presence says the run is complete

    const double sized = p.sent.empty() ? 0 : double(p.sent[0]->t_closed - t0) * 1e-6,
                 packed = p.sent.empty() ? 0 : double(p.sent[0]->t_packed - t0) * 1e-6;
    printf("KM_HOST fragments=%llu seconds=%.6f fragments_per_s=%.0f threads=%d batch_frags=%u ramp=%zu reader=%s first_sized_ms=%.3f "
           "first_packed_ms=%.3f load1=%.2f model_lines=%llu\n",
           (ull)p.frags, s, double(p.frags) / s, c.threads, c.batch_frags, c.batch_ramp.size(), p.slow ? "exact" : "fast", sized, packed,
           load_before, (ull)(t.escalate + t.overrun + t.oversize + t.malformed + t.host_only));
    if (be->error_bits || t.malformed || t.oversize || t.overrun) {
        fprintf(stderr, "km_host: the card reported errors: STATUS bits 0x%x, KB_STATUS bits 0x%x, %llu MALFORMED, "
                "%llu OVERSIZE, %llu PROBE_OVERRUN\n",
                be->error_bits & 0xFFFF, be->error_bits >> 16, (ull)t.malformed, (ull)t.oversize, (ull)t.overrun);
        return 4;
    }
    return 0;
}

int main(int argc, char** argv) {
    signal(SIGPIPE, SIG_IGN);
    try {
        if (argc < 2) throw Usage("no command");
        const std::string cmd = argv[1];
        Args a;
        for (int i = 2; i < argc; i++) {
            const std::string k = argv[i];
            if (k == "--trace") a.v.emplace_back(k, "1");
            else if (k.rfind("--", 0) == 0 && i + 1 < argc) a.v.emplace_back(k, argv[++i]);
            else throw Usage("bad argument " + k);
        }
        if (cmd == "pack") return cmd_pack(a);
        if (cmd == "classify") return cmd_classify(a);
        throw Usage("unknown command " + cmd);
    } catch (const Usage& e) {
        fprintf(stderr, "km_host: %s\n%s", e.what(), strstr(e.what(), "refused") ? "" : USAGE);
        return 2;
    } catch (const Signalled& s) {
        fprintf(stderr, "km_host: stopped by signal %d; no output\n%s", s.sig, card_bits.c_str());
        Signals::die_of(s.sig);
    } catch (const std::exception& e) {
        fprintf(stderr, "km_host: error: %s\n%s", e.what(), card_bits.c_str());
        return 1;
    }
}
