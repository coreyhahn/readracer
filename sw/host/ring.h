// SPDX-License-Identifier: Apache-2.0
// The back ends: who takes the packed batches and returns the records.
#pragma once
#include "dev.h"
#include "lines.h"

struct BatchCounters {
    std::vector<std::pair<std::string, u64>> v;  // name, value
    u32 status = 0, kb_status = 0;
    u64 t_go = 0, t_done = 0, t_read = 0;  // GO written; the last record here; STATUS and counters read
};

// Where the writer thread's time goes. The phases of a chunk and of a batch follow each other without a gap, so their sum is
// the thread's whole time; eight clock reads a chunk (about 0.2 us). Written to --counters, never judged.
struct WriterLog {
    enum Phase { PACK_WAIT, TAIL_READ, RING_FULL, PWRITE, COPY, DOORBELL, CONSUMED, NCHUNK };
    enum BatchPhase { BATCH_WAIT, QUEUE_WAIT, END_CHECK, NBATCH };
    struct Chunk {
        u32 batch, pieces, polls;  // pwrites: 2 if it crosses (--ring-cut 0) the ring's end; IN_TAIL reads beyond the first
        u64 start;                 // of the first pwrite
        u64 ns[NCHUNK];
    };
    struct Of {
        u64 ns[NBATCH];
    };
    std::vector<Chunk> chunks;     // one per transfer stamp, in order
    std::vector<Of> batches;
    u64 thread_ns = 0, last_wait_ns = 0;  // the last wait_closed, which finds the input's end
    // The time since the last call, or since it was made.
    struct Lap {
        u64 t = now_ns();
        u64 operator()() {
            const u64 n = now_ns(), d = n - t;
            t = n;
            return d;
        }
    };
};
struct ReadLog {
    u64 start, ns, bytes;
};

struct Backend {
    std::vector<Transfer> transfers;       // host-to-card transfers in order, with their completion
    WriterLog wlog;                        // the writer thread's
    std::vector<ReadLog> reads;            // every C2H read, the reader thread's
    std::vector<BatchCounters> counters;   // per batch; empty if there is no card
    u32 error_bits = 0;                    // STATUS / KB_STATUS sticky errors seen in any batch
    int io_threads = 0;                    // how many threads start() made
    virtual ~Backend() { join(); }
    virtual void prepare() {}              // before t0
    virtual void start(Pipe& p) = 0;       // starts its threads
    void join() {
        for (std::thread& t : threads) t.join();
        threads.clear();
    }

protected:
    std::vector<std::thread> threads;
    void spawn(Pipe& p, std::function<void()> f);
};

// Records from a file, no card and no ring: the input is only waited for and dropped.
std::unique_ptr<Backend> file_backend(const std::string& calls, const std::string& trace_path, bool trace, u64 chunk);
// km_buf's rings (docs/rtl.md 13): one writer thread, one reader thread. cut: no transfer crosses the input
// ring's end; the one that would is ended there. (The reader has always done so with the output ring.)
std::unique_ptr<Backend> ring_backend(std::unique_ptr<Dev> dev, bool trace, u64 chunk, bool cut, double timeout_s);
// The packed batches into a file; no records (km_host pack).
std::unique_ptr<Backend> pack_backend(int fd);
