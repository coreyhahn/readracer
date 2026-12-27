// SPDX-License-Identifier: Apache-2.0
// The pipeline of km_host: T workers (parse segments, pack units, format lines), a sequencer that turns verified segments
// into units and batches, and ordered output. One mutex guards all shared state; the work itself runs outside it.
//
//   FASTQ segment -> Seg (records, 4-bit symbols) -> Unit (<= one segment of each file) -> Batch (one GO)
//
// A batch's byte size follows from the parsed lengths, so it is known ("closed") before its packing is finished.
#pragma once
#include <atomic>
#include <condition_variable>
#include <deque>
#include <memory>
#include <mutex>
#include <thread>

#include "pack.h"

u64 now_ns();  // CLOCK_MONOTONIC

// A unit's lines; the buffers are recycled.
struct Text {
    Blob b;
    u64 n = 0;
    struct Hole {
        u64 at;               // the model's line belongs before this byte
        std::string request;
    };
    std::vector<Hole> holes;
};

// Work of one kind, summed over the threads: elapsed time, and the time the threads were really running.
struct StageTime {
    std::atomic<u64> wall{0}, cpu{0};
};
u64 cpu_ns();  // CLOCK_THREAD_CPUTIME_ID
struct Timed {
    StageTime& s;
    const u64 w = now_ns(), c = cpu_ns();
    explicit Timed(StageTime& st) : s(st) {}
    ~Timed() {
        s.wall += now_ns() - w;
        s.cpu += cpu_ns() - c;
    }
};

typedef std::shared_ptr<Seg> SegRef;
struct Batch;

struct Unit {
    Batch* batch = nullptr;
    SegRef s1, s2;     // dropped as soon as the unit is formatted (pack: packed)
    u32 r1 = 0, r2 = 0, n = 0;
    u32 frag0 = 0;     // first fragment, within the batch
    u64 off = 0;       // byte offset in the batch's input stream
    u64 bytes = 0;
    u64 rec_off = 0;   // byte offset of its first record in the batch's record stream
    bool packed = false, formatted = false;
    std::unique_ptr<Text> text;
};

struct Batch {
    u32 id = 0;         // among the batches sent to the card
    u64 first = 0;      // its first fragment, within the input
    u32 n = 0;
    u64 bases = 0;
    u64 hpos = 0;       // host ring position, page aligned
    u64 bytes = 0;      // input stream bytes (a multiple of 8, unpadded)
    u64 hend = 0;       // where the next batch starts, set when this one is closed: hpos + bytes, rounded up to a page
    bool closed = false, finished = false;
    bool host_only = false;  // one fragment with more than LEN_MAX symbols: never sent, classified by the model
    std::vector<std::unique_ptr<Unit>> units;
    size_t pack_next = 0, deliver_next = 0, format_done = 0;
    u64 packed_bytes = 0;  // contiguous from the start
    u64 taken = 0;         // what the back end has taken to send, from the start
    u64 t_closed = 0, t_packed = 0;
    // the records, as received (the reader thread owns the buffer until it delivers a prefix)
    u8* recs = nullptr;
    u64 rec_cap = 0, rec_bytes = 0;
    bool rec_exact = false;  // rec_bytes is the card's count; until the batch ends, whole beats received so far
    bool rec_own = false;  // a mapping of its own, not a part of Pipe's
    u64 beats() const { return (bytes + 31) / 32; }
    ~Batch();
};

struct Transfer {
    u32 batch;
    u64 bytes;
    bool full;
    u64 t_ns;
};

struct PipeCfg {
    std::string fq1, fq2;  // fq2 empty: single-end
    int threads = 1;
    std::vector<u32> batch_ramp;  // fragments of the first batches; batch_frags after them
    u32 batch_frags = 262144;
    Input input = Input::mmap;
    u64 segment = 1 << 20;
    u64 host_ring = 256ull << 20;
    bool trace = false;
};

struct Stopped {};  // thrown out of a wait when another thread has failed

class Pipe {
public:
    // format: a unit's records -> its text; called by the workers. Empty: units end when their batch is consumed (pack).
    // fill: completes a text that has holes; called by the model thread only, so that a slow answer occupies no worker.
    typedef std::function<void(const Batch&, const Unit&, Text&)> Format;
    typedef std::function<void(Text&)> Fill;

    Pipe(const PipeCfg& c, Format f, Fill fill, int out_fd);
    ~Pipe();
    void start_threads();  // before t0; the workers wait
    void open_input();     // at t0
    void wait_done();      // every line written, or failure
    void stop();           // join every thread

    // for the back end's threads (they throw Stopped after a failure)
    Batch* wait_closed(u32 id);                    // nullptr: there are no more batches
    void wait_packed(Batch* b, u64 bytes);         // the first `bytes` of the batch are in the host ring; the caller sends them now
    void consumed(Batch* b, u64 bytes);            // ... and will not be read again
    void deliver(Batch* b, u32 frags);             // records of the first `frags` fragments are in b->recs
    void alloc_records(Batch* b);
    void check() const { if (failed_) throw Stopped(); }
    void fail(const std::string& why, bool bad_records = false);
    void fail(const std::exception& e);
    std::function<void()> on_fail;  // called once, with the lock held, at the first failure; set before start_threads

    bool failed() const { return failed_; }
    bool bad_records() const { return bad_records_; }  // the first failure was a BadRecords; read once the threads are gone
    std::string error();
    const PipeCfg& cfg() const { return cfg_; }
    MirrorRing ring;
    std::vector<std::unique_ptr<Batch>> sent;  // stable once wait_done has returned
    u64 frags = 0, bases = 0;
    bool slow = false;
    StageTime parse_t, pack_t, format_t, write_t, model_t;
    u64 model_lines = 0;                        // stable once wait_done has returned
    u32 most_segs = 0;                          // the most segments alive at once
    u64 slow_from = 0;                          // the fragment the exact reader took over at

private:
    struct Cursor {
        FileMap f;
        u64 nseg = 0, next_parse = 0, next_take = 0, pos = 0;
        std::vector<SegRef> ready;
        SegRef cur;
        u32 idx = 0;
    };
    enum class Take { ok, wait, end };

    SegRef new_seg();
    void worker();
    void model_thread();
    bool work() const { return !format_q_.empty() || !pack_q_.empty() || may_parse(); }
    u32 open_batch_frags() const { return sent.size() < cfg_.batch_ramp.size() ? cfg_.batch_ramp[sent.size()] : cfg_.batch_frags; }
    void slow_reader(u64 skip);
    bool may_parse() const;
    void advance();
    Take take(int f);
    void close_batch();
    void finish_batch(Batch* b);
    void write_out(std::unique_lock<std::mutex>& lk);
    std::unique_ptr<Text> take_text();
    void give_text(std::unique_ptr<Text> t);
    bool all_done() const { return eof_ && unfinished_ == 0 && !open_; }

    PipeCfg cfg_;
    Format format_;
    Fill fill_;
    int out_fd_, nf_;
    mutable std::mutex mu_;
    std::condition_variable cv_work_, cv_io_, cv_done_, cv_slow_, cv_model_;
    std::atomic<bool> failed_{false};
    bool bad_records_ = false;
    std::string err_;
    bool started_ = false, eof_ = false, stop_ = false;
    Cursor c_[2];
    std::deque<std::pair<SegRef, SegRef>> slow_q_;
    bool slow_done_ = false;
    std::vector<std::thread> threads_;
    std::thread slow_thread_;

    std::unique_ptr<Batch> open_;          // the batch being filled
    std::deque<std::unique_ptr<Batch>> host_only_;
    u8* recs_ = nullptr;                   // address space for every batch's records, one mapping; pages come as they are written
    u64 recs_size_ = 0, recs_used_ = 0;    // (alloc_records: the back end's thread only)
    u32 unfinished_ = 0;                   // closed, not finished
    u64 hnext_ = 0;                        // host ring position after the last closed batch
    u64 hconsumed_ = 0;                    // everything before it may be overwritten
    std::deque<Unit*> pack_q_, format_q_, model_q_;
    u64 held_text_ = 0;                    // bytes of lines that wait for an earlier unit
    std::deque<Unit*> order_;              // units in input order, not yet written
    bool writing_ = false;

    std::mutex pool_mu_;
    std::vector<std::unique_ptr<Seg>> pool_;
    std::vector<std::unique_ptr<Text>> texts_;
    std::atomic<u32> live_segs_{0};
    u32 window_ = 0;
};
