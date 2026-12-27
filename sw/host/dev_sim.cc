// SPDX-License-Identifier: Apache-2.0
// The simulated card as a Dev (kmer Gate 2 Task 11b): every call goes to tb_km_live over its Unix socket (the protocol and
// the queues are described in tb/km_live_dpi.cc). Three connections stand for the three device files, so that a register access,
// an H2C and a C2H of different threads run at the same time, as they do through the driver. No board, no lock, no checkout.
#include <cerrno>
#include <mutex>
#include <sys/socket.h>
#include <sys/un.h>
#include <unistd.h>

#include "dev.h"
#include "lines.h"

namespace {
struct SimDev : Dev {
    struct File {
        int fd = -1;
        std::mutex mu;  // one call at a time in each file
    } user, w, r;
    struct Request {
        u32 op, value;
        u64 addr, n;
    };
    struct Answer {
        int64_t status;
        u64 value;
    };

    explicit SimDev(const std::string& path) {
        sockaddr_un a{};
        a.sun_family = AF_UNIX;
        if (path.size() >= sizeof a.sun_path) die("sim: the socket's path is too long");
        memcpy(a.sun_path, path.c_str(), path.size() + 1);
        for (File* f : {&user, &w, &r}) {
            f->fd = socket(AF_UNIX, SOCK_STREAM | SOCK_CLOEXEC, 0);
            if (f->fd < 0 || connect(f->fd, reinterpret_cast<sockaddr*>(&a), sizeof a))
                die("sim: cannot connect to %s: %s", path.c_str(), strerror(errno));
        }
    }
    ~SimDev() override {
        for (File* f : {&user, &w, &r})
            if (f->fd >= 0) close(f->fd);
    }

    static void put(int fd, const void* p, u64 n) {
        for (const char* c = static_cast<const char*>(p); n;) {
            const ssize_t k = send(fd, c, n, MSG_NOSIGNAL);
            if (k < 0 && errno == EINTR) continue;
            if (k <= 0) die("sim: the simulation has ended");
            c += k;
            n -= u64(k);
        }
    }
    static void get(int fd, void* p, u64 n) {
        for (char* c = static_cast<char*>(p); n;) {
            const ssize_t k = recv(fd, c, n, 0);
            if (k < 0 && errno == EINTR) continue;
            if (k <= 0) die("sim: the simulation has ended");
            c += k;
            n -= u64(k);
        }
    }
    static Answer call(File& f, const Request& q, const u8* out, u8* in) {
        std::lock_guard<std::mutex> g(f.mu);
        put(f.fd, &q, sizeof q);
        if (out) put(f.fd, out, q.n);
        Answer a;
        get(f.fd, &a, sizeof a);
        if (in && a.status == int64_t(q.n)) get(f.fd, in, q.n);
        return a;
    }
    static void result(const char* op, const Request& q, const Answer& a) {
        dma_result(op, q.addr, a.status < 0 ? -1 : long(a.status), q.n, a.status < 0 ? int(-a.status) : 0);
    }

    u32 rd(u32 a) override { return u32(call(user, {1, 0, a, 4}, nullptr, nullptr).value); }
    void wr(u32 a, u32 v) override { call(user, {2, v, a, 4}, nullptr, nullptr); }
    void h2c(u64 a, const u8* p, u64 n) override {
        dma_aligned(p, n, 32);
        const Request q{3, 0, a, n};
        result("H2C", q, call(w, q, p, nullptr));
    }
    void c2h(u64 a, u8* p, u64 n) override {
        dma_aligned(p, n, 4096);
        const Request q{4, 0, a, n};
        result("C2H", q, call(r, q, nullptr, p));
    }
};
}  // namespace

std::unique_ptr<Dev> open_sim(const std::string& path) { return std::make_unique<SimDev>(path); }
