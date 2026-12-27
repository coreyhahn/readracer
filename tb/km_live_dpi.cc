// SPDX-License-Identifier: Apache-2.0
// The socket side of tb_km_live (kmer Gate 2 Task 11b): host processes on one end, the simulated shell on the other.
//
// A Unix stream socket. Each connection carries blocking calls, one at a time, as a file descriptor of the xdma driver does:
//   request   u32 op, u32 value, u64 address, u64 bytes; then the data of an H2C
//   answer    i64 status (bytes moved, or -errno), u64 value; then the data of a C2H, or value x u64 of INFO
// Ops: 1 register read, 2 register write, 3 H2C, 4 C2H, 5 INFO, 6 QUIT, 7 a setting of the testbench (address: which). Any
// number of connections and processes.
//
// What is queued where, as on the card:
//   - registers: one queue in order of arrival (the AXI-Lite master has one access outstanding). A register write is POSTED: it is
//     answered when it arrives here, before the card has seen it; a read is answered with its data, after every write before it.
//   - H2C and C2H: one queue and one engine per direction. The two directions and the registers run at the same time.
//   - a DMA starts after the register writes that arrived before it (its start is such a write itself).
// A client that dies leaves its transfers running to their end; their answers go nowhere, and they are counted
// (km_live_orphans). THE CARD IS NOT SO KIND: there the driver stops the engine and gives the pages back to the system.
// Threads: one accepts, one per connection; the simulator's thread only takes requests from the queues (km_live_poll).
#include <arpa/inet.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/un.h>
#include <unistd.h>

#include <atomic>
#include <cerrno>
#include <condition_variable>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <deque>
#include <memory>
#include <mutex>
#include <string>
#include <thread>
#include <vector>

#include "svdpi.h"

namespace {
enum Op : uint32_t { RD = 1, WR, H2C, C2H, INFO, QUIT, SET, IDLE };
constexpr uint64_t MAX_DMA = 64u << 20;

struct Req {
    uint32_t op, wdata;
    uint64_t addr, n;
};
static_assert(sizeof(Req) == 24);

struct Job {
    Req q{};
    uint64_t seq = 0;
    std::vector<uint8_t> data;       // H2C in, C2H out
    std::vector<uint64_t> info;
    int64_t status = 0;
    uint64_t value = 0;
    bool posted = false, done = false;
};
using JobP = std::shared_ptr<Job>;

std::mutex mu;
std::condition_variable cv;
std::deque<JobP> queue_[3];          // registers, H2C, C2H
JobP now_[3];                        // taken by the simulator, touched by its thread alone until done
std::atomic<int> waiting[3];
uint64_t seq_ = 0;
int clients = 0;
std::atomic<int> orphans[3];          // transfers whose client had died when they ended
std::atomic<int> idle_left{0};
int idle_limit = 0;                  // 0: not open yet

bool all(int fd, void* p, size_t n, bool out) {
    auto* c = static_cast<char*>(p);
    while (n) {
        const ssize_t k = out ? send(fd, c, n, MSG_NOSIGNAL) : recv(fd, c, n, 0);
        if (k < 0 && errno == EINTR) continue;
        if (k <= 0) return false;
        c += k;
        n -= size_t(k);
    }
    return true;
}

bool answer(int fd, int64_t status, uint64_t value) {
    struct { int64_t s; uint64_t v; } a{status, value};
    return all(fd, &a, sizeof a, true);
}

void serve(int fd) {
    for (;;) {
        auto j = std::make_shared<Job>();
        if (!all(fd, &j->q, sizeof j->q, false)) break;
        const Req& q = j->q;
        if (q.op < RD || q.op > SET) break;
        const int ch = q.op == H2C ? 1 : q.op == C2H ? 2 : 0;
        if (ch && (q.n > MAX_DMA || !q.n)) break;
        if (q.op == H2C) {
            j->data.resize(q.n);
            if (!all(fd, j->data.data(), q.n, false)) break;      // died before the call was made: nothing was started
        } else if (q.op == C2H) {
            j->data.resize(q.n);
        }
        j->posted = q.op == WR;
        {
            std::unique_lock<std::mutex> lk(mu);
            j->seq = ++seq_;
            queue_[ch].push_back(j);
            waiting[ch]++;
            idle_left = idle_limit;
            if (!j->posted) cv.wait(lk, [&] { return j->done; });
        }
        if (!answer(fd, j->status, q.op == INFO ? j->info.size() : j->value)) {
            orphans[ch]++;
            break;
        }
        if (q.op == C2H && j->status == int64_t(q.n)) all(fd, j->data.data(), q.n, true);
        if (q.op == INFO) all(fd, j->info.data(), j->info.size() * 8, true);
    }
    close(fd);
    std::lock_guard<std::mutex> g(mu);
    clients--;
}
}  // namespace

extern "C" {

// idle_s: seconds without a request after which the simulation ends by itself. Counted in steps of a second, so a freeze of
// this process (agentctl pause) does not use them up.
int km_live_open(const char* path, int idle_s) {
    sockaddr_un a{};
    a.sun_family = AF_UNIX;
    if (strlen(path) >= sizeof a.sun_path) return -1;
    strcpy(a.sun_path, path);
    const int s = socket(AF_UNIX, SOCK_STREAM | SOCK_CLOEXEC, 0);
    if (s < 0 || bind(s, reinterpret_cast<sockaddr*>(&a), sizeof a) || listen(s, 64)) return -1;
    idle_left = idle_limit = idle_s;
    std::thread([s] {
        for (;;) {
            const int fd = accept4(s, nullptr, nullptr, SOCK_CLOEXEC);
            if (fd < 0) continue;
            {
                std::lock_guard<std::mutex> g(mu);
                clients++;
            }
            std::thread(serve, fd).detach();
        }
    }).detach();
    std::thread([] {
        for (;;) {
            sleep(1);
            idle_left--;
        }
    }).detach();
    return 0;
}

// 1: a request of channel ch (0 registers, 1 H2C, 2 C2H) is now in the simulator's hands.
int km_live_poll(int ch, int* op, long long* addr, long long* n, unsigned* wdata) {
    if (ch == 0 && idle_limit && idle_left <= 0) {
        *op = IDLE;
        return 1;
    }
    if (!waiting[ch]) return 0;
    std::lock_guard<std::mutex> g(mu);
    if (queue_[ch].empty()) return 0;
    JobP j = queue_[ch].front();
    if (ch) {                        // the register writes that arrived first go first
        if (now_[0] && now_[0]->posted && now_[0]->seq < j->seq) return 0;
        for (const JobP& r : queue_[0])
            if (r->posted && r->seq < j->seq) return 0;
    }
    queue_[ch].pop_front();
    waiting[ch]--;
    now_[ch] = j;
    *op = int(j->q.op);
    *addr = (long long)j->q.addr;
    *n = (long long)j->q.n;
    *wdata = j->q.wdata;
    return 1;
}

void km_live_get(int beat, svBitVecVal* d) { memcpy(d, &now_[1]->data[size_t(beat) * 32], 32); }
void km_live_put(int beat, const svBitVecVal* d) { memcpy(&now_[2]->data[size_t(beat) * 32], d, 32); }
void km_live_info(long long v) { now_[0]->info.push_back(uint64_t(v)); }

void km_live_done(int ch, long long status, unsigned value) {
    std::lock_guard<std::mutex> g(mu);
    now_[ch]->status = status;
    now_[ch]->value = value;
    now_[ch]->done = true;
    now_[ch].reset();
    idle_left = idle_limit;
    cv.notify_all();
}

int km_live_orphans(int ch) { return orphans[ch]; }

// after QUIT: time for its answer to leave
void km_live_close() { usleep(200000); }
}
