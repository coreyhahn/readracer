// SPDX-License-Identifier: Apache-2.0
#include "pipe.h"

#include <algorithm>
#include <cerrno>
#include <ctime>
#include <sys/mman.h>
#include <unistd.h>

constexpr u32 MAX_UNIT = 8192;            // fragments
constexpr u64 MAX_UNIT_BYTES = 4u << 20;  // (one fragment may be larger)
constexpr u32 AHEAD = 4;                  // closed batches that may always be parsed ahead of the oldest unfinished one
constexpr u64 MAX_HELD_TEXT = 1ull << 30; // lines that wait for an earlier unit (one that is with the model)

u64 now_ns() {
    timespec t;
    clock_gettime(CLOCK_MONOTONIC, &t);
    return u64(t.tv_sec) * 1000000000ull + u64(t.tv_nsec);
}

u64 cpu_ns() {
    timespec t;
    clock_gettime(CLOCK_THREAD_CPUTIME_ID, &t);
    return u64(t.tv_sec) * 1000000000ull + u64(t.tv_nsec);
}

Batch::~Batch() {
    if (rec_own) munmap(recs, rec_cap);
}

Pipe::Pipe(const PipeCfg& c, Format f, Fill fill, int out_fd)
    : cfg_(c), format_(std::move(f)), fill_(std::move(fill)), out_fd_(out_fd), nf_(c.fq2.empty() ? 1 : 2) {
    ring.create(cfg_.host_ring);
    window_ = u32(4 * cfg_.threads + 64) * nf_;
}

Pipe::~Pipe() {
    fail("stopped");
    stop();
    // units hold segments whose deleter uses the pool: drop them while it exists
    order_.clear();
    open_.reset();
    sent.clear();
    host_only_.clear();
    slow_q_.clear();
    for (Cursor& c : c_) {
        c.cur.reset();
        c.ready.clear();
    }
    if (recs_) munmap(recs_, recs_size_);
}

static u8* reserve_pages(u64 n) {
    void* m = mmap(nullptr, n, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANONYMOUS | MAP_NORESERVE, -1, 0);
    if (m == MAP_FAILED) die("record buffer of %llu bytes: %s", (unsigned long long)n, strerror(errno));
    madvise(m, n, MADV_HUGEPAGE);
    return static_cast<u8*>(m);
}

SegRef Pipe::new_seg() {
    std::unique_ptr<Seg> s;
    {
        std::lock_guard<std::mutex> g(pool_mu_);
        if (!pool_.empty()) {
            s = std::move(pool_.back());
            pool_.pop_back();
        }
    }
    if (!s) s = std::make_unique<Seg>();
    s->clear();
    live_segs_++;
    return SegRef(s.release(), [this](Seg* p) {
        live_segs_--;
        std::lock_guard<std::mutex> g(pool_mu_);
        pool_.emplace_back(p);
    });
}

std::unique_ptr<Text> Pipe::take_text() {
    std::unique_ptr<Text> t;
    {
        std::lock_guard<std::mutex> g(pool_mu_);
        if (!texts_.empty()) {
            t = std::move(texts_.back());
            texts_.pop_back();
        }
    }
    if (!t) t = std::make_unique<Text>();
    t->n = 0;
    t->holes.clear();
    return t;
}

void Pipe::give_text(std::unique_ptr<Text> t) {
    std::lock_guard<std::mutex> g(pool_mu_);
    texts_.push_back(std::move(t));
}

void Pipe::fail(const std::exception& e) { fail(e.what(), dynamic_cast<const BadRecords*>(&e) != nullptr); }

void Pipe::fail(const std::string& why, bool bad) {
    std::lock_guard<std::mutex> g(mu_);
    if (!failed_) {
        err_ = why;
        bad_records_ = bad;
        if (on_fail) on_fail();
    }
    failed_ = true;
    cv_model_.notify_all();
    cv_work_.notify_all();
    cv_io_.notify_all();
    cv_done_.notify_all();
    cv_slow_.notify_all();
}

std::string Pipe::error() {
    std::lock_guard<std::mutex> g(mu_);
    return err_;
}

void Pipe::start_threads() {
    for (int i = 0; i < cfg_.threads + (fill_ ? 1 : 0); i++)
        threads_.emplace_back([this, model = i == cfg_.threads] {
            try {
                model ? model_thread() : worker();
            } catch (const Stopped&) {
            } catch (const std::exception& e) {
                fail(e);
            }
        });
}

void Pipe::open_input() {
    c_[0].f.open(cfg_.fq1);
    if (nf_ == 2) c_[1].f.open(cfg_.fq2);
    // A fragment takes at least two bytes of input. Batches of a few fragments can need more: alloc_records then maps.
    recs_size_ = (cfg_.trace ? 24 : 8) * (c_[0].f.n + c_[1].f.n) + (1u << 20);
    recs_ = reserve_pages(recs_size_);
    std::lock_guard<std::mutex> g(mu_);
    for (int i = 0; i < nf_; i++) {
        c_[i].nseg = (c_[i].f.n + cfg_.segment - 1) / cfg_.segment;
        c_[i].ready.resize(c_[i].nseg);
    }
    started_ = true;
    advance();
    cv_work_.notify_all();
}

void Pipe::wait_done() {
    std::unique_lock<std::mutex> lk(mu_);
    cv_done_.wait(lk, [&] { return failed_ || all_done(); });
}

void Pipe::stop() {
    {
        std::lock_guard<std::mutex> g(mu_);
        stop_ = true;
        cv_work_.notify_all();
        cv_model_.notify_all();
        cv_slow_.notify_all();
    }
    for (std::thread& t : threads_) t.join();
    threads_.clear();
    if (slow_thread_.joinable()) slow_thread_.join();
}

// ------------------------------------------------------------------------------------------------- the workers
// Parsing is held back when many segments are alive, but never while fewer than AHEAD closed batches are unfinished: the
// open batch may need any number of segments before it closes. The limit on held text cannot stop the pipeline either:
// the unit that the text waits for belongs to a closed batch, and needs no more parsing.
bool Pipe::may_parse() const {
    if (!started_ || slow || eof_) return false;
    if (live_segs_ >= window_ && unfinished_ >= AHEAD) return false;
    if (held_text_ >= MAX_HELD_TEXT) return false;
    return c_[0].next_parse < c_[0].nseg || (nf_ == 2 && c_[1].next_parse < c_[1].nseg);
}

// A worker that takes an item wakes the others if work is left: a segment that was let go can make parsing possible again.
void Pipe::worker() {
    Window win;
    std::unique_lock<std::mutex> lk(mu_);
    for (;;) {
        cv_work_.wait(lk, [&] { return failed_ || stop_ || work(); });
        if (failed_ || stop_) return;
        if (!format_q_.empty()) {
            Unit* u = format_q_.front();
            format_q_.pop_front();
            if (work()) cv_work_.notify_all();
            lk.unlock();
            {
                Timed t(format_t);
                u->text = take_text();
                format_(*u->batch, *u, *u->text);
                u->s1.reset();
                u->s2.reset();
            }
            lk.lock();
            if (u->text->holes.empty()) {
                u->formatted = true;
                held_text_ += u->text->n;
                write_out(lk);
            } else {
                model_q_.push_back(u);
                cv_model_.notify_one();
            }
        } else if (!pack_q_.empty()) {
            Unit* u = pack_q_.front();
            pack_q_.pop_front();
            Batch* b = u->batch;
            u8* dst = ring.at(b->hpos + u->off);
            if (work()) cv_work_.notify_all();
            lk.unlock();
            {
                Timed t(pack_t);
                pack_unit(dst, u->bytes, *u->s1, u->r1, u->s2.get(), u->r2, u->n);
                if (!format_) {
                    u->s1.reset();
                    u->s2.reset();
                }
            }
            lk.lock();
            u->packed = true;
            bool moved = false;
            while (b->pack_next < b->units.size() && b->units[b->pack_next]->packed) {
                b->packed_bytes += b->units[b->pack_next++]->bytes;
                moved = true;
            }
            if (b->closed && b->packed_bytes == b->bytes && !b->t_packed) b->t_packed = now_ns();
            if (moved) cv_io_.notify_all();
        } else {
            int i = 0;  // the file that is less far along
            if (nf_ == 2 && (c_[0].next_parse >= c_[0].nseg ||
                             (c_[1].next_parse < c_[1].nseg &&
                              c_[1].next_parse * c_[0].nseg < c_[0].next_parse * c_[1].nseg)))
                i = 1;
            const u64 k = c_[i].next_parse++;
            if (work()) cv_work_.notify_all();
            lk.unlock();
            SegRef s;
            {
                Timed t(parse_t);
                s = new_seg();
                parse_segment(c_[i].f, k, cfg_.segment, cfg_.input, win, *s);
            }
            lk.lock();
            most_segs = std::max<u32>(most_segs, live_segs_);
            c_[i].ready[k] = std::move(s);
            if (k == c_[i].next_take) advance();
        }
    }
}

void Pipe::model_thread() {
    std::unique_lock<std::mutex> lk(mu_);
    for (;;) {
        cv_model_.wait(lk, [&] { return failed_ || stop_ || !model_q_.empty(); });
        if (failed_ || stop_) return;
        Unit* u = model_q_.front();
        model_q_.pop_front();
        const size_t n = u->text->holes.size();
        lk.unlock();
        {
            Timed t(model_t);
            fill_(*u->text);
        }
        lk.lock();
        model_lines += n;
        u->formatted = true;
        held_text_ += u->text->n;
        write_out(lk);
    }
}

// Called with the lock held, after a unit was formatted: whoever finds the head of the queue ready writes.
void Pipe::write_out(std::unique_lock<std::mutex>& lk) {
    if (writing_) return;
    writing_ = true;
    while (!order_.empty() && order_.front()->formatted) {
        Unit* u = order_.front();
        order_.pop_front();
        lk.unlock();
        const u64 bytes = u->text->n;
        {
            Timed t(write_t);
            const u8* p = u->text->b.p;
            for (size_t n = bytes; n;) {
                const ssize_t w = ::write(out_fd_, p, n);
                if (w < 0 && errno == EINTR) continue;
                if (w <= 0) die("write to the output: %s", strerror(errno));
                p += w;
                n -= size_t(w);
            }
            give_text(std::move(u->text));
        }
        lk.lock();
        held_text_ -= bytes;
        Batch* b = u->batch;
        b->format_done++;
        if (b->closed && b->format_done == b->units.size()) finish_batch(b);
    }
    writing_ = false;
    if (work()) cv_work_.notify_all();
}

void Pipe::finish_batch(Batch* b) {
    b->finished = true;
    b->units.clear();
    unfinished_--;
    if (work()) cv_work_.notify_all();
    if (all_done()) cv_done_.notify_all();
}

// ------------------------------------------------------------------------------------------------ the sequencer
// All of it runs with the lock held.
Pipe::Take Pipe::take(int f) {
    Cursor& c = c_[f];
    for (;;) {
        if (c.cur && c.idx < c.cur->recs.size()) return Take::ok;
        if (slow) {
            // both files' segments come together, with equal record counts, so both cursors run out together
            if (slow_q_.empty()) return slow_done_ ? Take::end : Take::wait;
            c_[0].cur = std::move(slow_q_.front().first);
            c_[1].cur = std::move(slow_q_.front().second);
            c_[0].idx = c_[1].idx = 0;
            slow_q_.pop_front();
            cv_slow_.notify_all();
            continue;
        }
        if (c.pos == c.f.n) return Take::end;
        if (c.next_take < c.nseg && !c.ready[c.next_take]) return Take::wait;
        SegRef s = c.next_take < c.nseg ? std::move(c.ready[c.next_take]) : nullptr;
        c.next_take++;
        if (!s || s->irregular || s->start != c.pos) {  // not a strict FASTQ from here on: the exact reader takes over
            slow = true;
            slow_from = frags;
            c_[0].cur.reset();
            c_[1].cur.reset();
            c_[0].ready.clear();
            c_[0].ready.resize(c_[0].nseg);  // segments still being parsed land here and are ignored
            c_[1].ready.clear();
            c_[1].ready.resize(c_[1].nseg);
            c_[0].next_take = c_[1].next_take = ~0ull;
            slow_thread_ = std::thread([this, skip = frags] {
                try {
                    slow_reader(skip);
                } catch (const Stopped&) {
                } catch (const std::exception& e) {
                    fail(e);
                }
            });
            continue;
        }
        c.pos = s->end;
        c.cur = std::move(s);
        c.idx = 0;
    }
}

void Pipe::close_batch() {
    if (!open_) return;
    Batch* b = open_.get();
    b->closed = true;
    b->t_closed = now_ns();
    if (b->packed_bytes == b->bytes) b->t_packed = b->t_closed;
    unfinished_++;
    if (b->host_only) {
        host_only_.push_back(std::move(open_));
        format_q_.push_back(b->units[0].get());
        cv_work_.notify_all();
        return;
    }
    b->id = u32(sent.size());
    hnext_ = b->hend = (b->hpos + b->bytes + 4095) / 4096 * 4096;
    sent.push_back(std::move(open_));
    cv_io_.notify_all();
}

void Pipe::advance() {
    const u64 cap = ring.size / 4;  // a batch must fit the host ring beside the ones before it
    const u64 unit_bytes = std::min(MAX_UNIT_BYTES, cap);
    size_t added = 0;
    while (!eof_ && !failed_) {
        Take t = take(0);
        if (t == Take::ok && nf_ == 2) t = take(1);
        if (t == Take::wait) break;
        if (t == Take::end) {
            close_batch();
            eof_ = true;
            cv_io_.notify_all();
            if (all_done()) cv_done_.notify_all();
            break;
        }
        const Seg& a = *c_[0].cur;
        const Seg* bseg = nf_ == 2 ? c_[1].cur.get() : nullptr;
        const u32 ia = c_[0].idx, ib = c_[1].idx;
        u32 n = std::min<u64>(MAX_UNIT, a.recs.size() - ia);
        if (bseg) n = std::min<u64>(n, bseg->recs.size() - ib);
        const u32 want = open_batch_frags();
        n = std::min(n, want - (open_ ? open_->n : 0));
        u64 bytes = 0, bases = 0;
        bool host_only = false;
        const u64 most = u64(a.maxlen) + (bseg ? 1 + u64(bseg->maxlen) : 0);
        if (a.minlen == a.maxlen && (!bseg || bseg->minlen == bseg->maxlen) && most <= LEN_MAX) {
            const u64 fb = frag_bytes(most);
            n = u32(std::min<u64>(n, std::max<u64>(1, unit_bytes / fb)));
            bytes = n * fb;
            bases = n * (most - (bseg ? 1 : 0));
        } else if (most <= LEN_MAX && n * frag_bytes(most) <= unit_bytes) {  // no limit can bind: plain sums
            const u32 *la = a.lens.data() + ia, *lb = bseg ? bseg->lens.data() + ib : nullptr;
            u32 words = 0, syms = 0;  // n <= MAX_UNIT and most * n < 2^32
            if (lb)
                for (u32 i = 0; i < n; i++) {
                    words += frag_words(la[i] + lb[i] + 1);
                    syms += la[i] + lb[i];
                }
            else
                for (u32 i = 0; i < n; i++) {
                    words += frag_words(la[i]);
                    syms += la[i];
                }
            bytes = 8ull * words;
            bases = syms;
        } else {
            u32 i = 0;
            for (; i < n; i++) {
                const u64 l = u64(a.recs[ia + i].len) + (bseg ? bseg->recs[ib + i].len : 0);
                const u64 ns = l + (bseg ? 1 : 0);
                if (ns > LEN_MAX) {
                    if (i) break;
                    host_only = true;
                    bases = l;
                    i = 1;
                    break;
                }
                const u64 fb = frag_bytes(ns);
                if (i && bytes + fb > unit_bytes) break;
                bytes += fb;
                bases += l;
            }
            n = i;
        }
        if (open_ && (host_only || open_->bytes + bytes > cap)) {
            close_batch();
            continue;
        }
        if (host_only && !format_) die("fragment %llu has more than %u symbols (arch.md 10.1): it cannot be packed",
                                       (unsigned long long)frags, LEN_MAX);
        const u64 start = open_ ? open_->hpos : hnext_;
        if (!host_only && bytes + 32 > ring.size) die("a fragment of %llu packed bytes does not fit the host ring", (unsigned long long)bytes);
        if (!host_only && start + (open_ ? open_->bytes : 0) + bytes + 32 > hconsumed_ + ring.size) break;
        if (!open_) {
            open_ = std::make_unique<Batch>();
            open_->first = frags;
            open_->hpos = start;
            open_->host_only = host_only;
        }
        auto u = std::make_unique<Unit>();
        u->batch = open_.get();
        u->s1 = c_[0].cur;
        if (bseg) u->s2 = c_[1].cur;
        u->r1 = ia;
        u->r2 = ib;
        u->n = n;
        u->frag0 = open_->n;
        u->off = open_->bytes;
        u->bytes = bytes;
        u->rec_off = u64(u->frag0) * 16;  // CALL mode; the TRACE scanner sets it otherwise
        c_[0].idx += n;
        if (bseg) c_[1].idx += n;
        open_->n += n;
        open_->bytes += bytes;
        open_->bases += bases;
        frags += n;
        this->bases += bases;
        if (format_) order_.push_back(u.get());
        if (!host_only) {
            pack_q_.push_back(u.get());
            added++;
        }
        open_->units.push_back(std::move(u));
        if (host_only || open_->n == want) close_batch();
    }
    if (added) cv_work_.notify_all();
}

// The exact reader: the whole input again from byte 0, dropping the `skip` fragments already in use (the fast path's
// records are a prefix of kseq's, see fastq.h).
void Pipe::slow_reader(u64 skip) {
    SegRef a, b;
    auto push = [&] {
        if (!a) return;
        std::unique_lock<std::mutex> lk(mu_);
        cv_slow_.wait(lk, [&] { return failed_ || stop_ || slow_q_.size() < 8; });
        if (failed_ || stop_) throw Stopped();
        slow_q_.emplace_back(std::move(a), std::move(b));
        a.reset();
        b.reset();
        advance();
    };
    u64 i = 0;
    slow_fragments(c_[0].f, nf_ == 2 ? &c_[1].f : nullptr, [&](const SeqRec& x, const SeqRec* y) {
        if (i++ < skip) return !failed_;
        if (!a) {
            a = new_seg();
            if (y) b = new_seg();
        }
        a->add(reinterpret_cast<const u8*>(x.id.data()), x.id.size(), reinterpret_cast<const u8*>(x.seq.data()), x.seq.size());
        if (y) b->add(nullptr, 0, reinterpret_cast<const u8*>(y->seq.data()), y->seq.size());
        if (a->recs.size() >= 4096 || a->blob_n + (b ? b->blob_n : 0) >= (1u << 20)) push();
        return !failed_;
    });
    check();
    if (i < skip) die("internal: the exact reader found %llu fragments, the fast one %llu", (unsigned long long)i,
                      (unsigned long long)skip);
    push();
    std::lock_guard<std::mutex> g(mu_);
    slow_done_ = true;
    advance();
}

// -------------------------------------------------------------------------------------------- the back end's side
Batch* Pipe::wait_closed(u32 id) {
    std::unique_lock<std::mutex> lk(mu_);
    cv_io_.wait(lk, [&] { return failed_ || sent.size() > id || eof_; });
    check();
    return sent.size() > id ? sent[id].get() : nullptr;
}

void Pipe::wait_packed(Batch* b, u64 bytes) {
    std::unique_lock<std::mutex> lk(mu_);
    cv_io_.wait(lk, [&] { return failed_ || b->packed_bytes >= bytes; });
    check();
    b->taken = bytes;
}

void Pipe::consumed(Batch* b, u64 bytes) {
    std::lock_guard<std::mutex> g(mu_);
    // With its last byte a batch gives back the rest of its page too, which nothing uses: the next batch starts at hend.
    // Else a fragment of nearly the ring's size would wait for that rest for ever.
    hconsumed_ = bytes == b->bytes ? b->hend : b->hpos + bytes;
    if (!format_ && bytes == b->bytes) finish_batch(b);
    advance();
}

void Pipe::alloc_records(Batch* b) {
    // CALL mode: one 16 B record per fragment. TRACE mode adds an END and at most one 8 B record per symbol. Only the
    // pages that are written are ever backed. No mmap per batch: it would wait for the parsers' page-table work.
    u64 cap = 16ull * b->n + 64;
    if (cfg_.trace) cap += 8 * (b->bases + 2ull * b->n);
    cap = (cap + 4095) & ~u64(4095);
    b->rec_own = recs_used_ + cap > recs_size_;
    b->recs = b->rec_own ? reserve_pages(cap) : recs_ + recs_used_;
    if (!b->rec_own) recs_used_ += cap;
    b->rec_cap = cap;
}

void Pipe::deliver(Batch* b, u32 nfrag) {
    std::lock_guard<std::mutex> g(mu_);
    size_t n = 0;
    while (b->deliver_next < b->units.size()) {
        Unit* u = b->units[b->deliver_next].get();
        if (u->frag0 + u->n > nfrag) break;
        // Its segments are let go once it is formatted: not while a worker still packs it. A card cannot know the answer either.
        if (u->off + u->bytes > b->taken)
            ::bad_records("framing: batch %u fragment %u: its records came before its input was sent", b->id, u->frag0);
        format_q_.push_back(u);
        b->deliver_next++;
        n++;
    }
    if (n) cv_work_.notify_all();
}
