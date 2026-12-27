// SPDX-License-Identifier: Apache-2.0
#include "lines.h"

#include <algorithm>
#include <cerrno>
#include <csignal>
#include <fcntl.h>
#include <poll.h>
#include <sys/wait.h>
#include <unistd.h>

static inline char* put_u64(char* p, u64 v) {
    char t[20];
    int n = 0;
    do t[n++] = char('0' + v % 10);
    while (v /= 10);
    while (n) *p++ = t[--n];
    return p;
}

void Extid::load(const std::string& path) {
    FileMap f;
    f.open(path);
    if (!f.n || f.n % 8) die("%s: %llu bytes is not a u64 per taxon", path.c_str(), (unsigned long long)f.n);
    v.resize(f.n / 8);
    for (size_t i = 0; i < v.size(); i++) v[i].n = u8(put_u64(v[i].t, get64(f.p + 8 * i)) - v[i].t);
    if (get64(f.p)) die("%s: node 0's external id is not 0", path.c_str());
}

// ------------------------------------------------------------------------------------------------- the model
void Escalator::start(const std::string& cmd, double ready_s, double answer_s) {
    answer_s_ = answer_s;
    int a[2], b[2];
    if (pipe2(a, O_CLOEXEC) || pipe2(b, O_CLOEXEC)) die("pipe: %s", strerror(errno));
    pid_ = fork();
    if (pid_ < 0) die("fork: %s", strerror(errno));
    if (pid_ == 0) {
        setpgid(0, 0);
        dup2(a[0], 0);
        dup2(b[1], 1);
        sigset_t none;  // km_host's mask and SIGPIPE setting are not the child's business
        sigemptyset(&none);
        sigprocmask(SIG_SETMASK, &none, nullptr);
        signal(SIGPIPE, SIG_DFL);
        close_range(3, ~0u, 0);  // the board lock's fd above all: a child must not keep the lock
        execl("/bin/sh", "sh", "-c", cmd.c_str(), static_cast<char*>(nullptr));
        _exit(127);
    }
    setpgid(pid_, pid_);  // here too, so that it is done before any signal is sent
    close(a[0]);
    close(b[1]);
    in_ = a[1];
    out_ = b[0];
    for (int fd : {in_, out_})
        if (fcntl(fd, F_SETFL, O_NONBLOCK)) die("fcntl: %s", strerror(errno));
    const std::string l = read_line(ready_s, "its READY");
    if (l != "READY") die("--escalate-cmd: expected READY, got \"%.100s\"", l.c_str());
}

void Escalator::signal_group(int sig) {
    if (kill(-pid_, sig)) kill(pid_, sig);
}

void Escalator::interrupt() {
    stop_ = true;
    if (pid_ > 0) signal_group(SIGTERM);
}

Escalator::~Escalator() {
    if (in_ >= 0) close(in_);  // end of input: the child leaves
    if (out_ >= 0) close(out_);
    if (pid_ <= 0) return;
    for (int i = 0; i < 400; i++) {  // 2 s to leave by itself, 2 s after SIGTERM
        if (waitpid(pid_, nullptr, WNOHANG) == pid_) return;
        if (i == 200) signal_group(SIGTERM);
        usleep(10000);
    }
    signal_group(SIGKILL);
    waitpid(pid_, nullptr, 0);
}

void Escalator::wait_for(int fd, short events, double& left, const char* what) {
    pollfd p{fd, events, 0};
    for (;;) {
        if (stop_) die("the --escalate-cmd process was stopped");
        const u64 t = now_ns();
        const int r = poll(&p, 1, 10);
        if (r > 0) return;
        if (r < 0 && errno != EINTR) die("poll: %s", strerror(errno));
        left -= std::min(double(now_ns() - t) * 1e-9, 0.020);
        if (left < 0) die("timeout: the --escalate-cmd process does not give %s", what);
    }
}

std::string Escalator::read_line(double left, const char* what) {
    for (;;) {
        size_t i = buf_.find('\n');
        if (i != std::string::npos) {
            std::string l = buf_.substr(0, i);
            buf_.erase(0, i + 1);
            return l;
        }
        wait_for(out_, POLLIN, left, what);
        char t[65536];
        ssize_t r = read(out_, t, sizeof t);
        if (r < 0 && (errno == EINTR || errno == EAGAIN)) continue;
        if (r <= 0) die("the --escalate-cmd process ended");
        buf_.append(t, size_t(r));
    }
}

std::string Escalator::ask(const std::string& q) {
    if (pid_ <= 0) die("a fragment needs the model, but there is no --escalate-cmd");
    double left = answer_s_;
    for (size_t i = 0; i < q.size();) {
        wait_for(in_, POLLOUT, left, "an answer");
        ssize_t w = write(in_, q.data() + i, q.size() - i);
        if (w < 0 && (errno == EINTR || errno == EAGAIN)) continue;
        if (w <= 0) die("the --escalate-cmd process ended");
        i += size_t(w);
    }
    return read_line(left, "an answer");
}

// ----------------------------------------------------------------------------------------------- the records
u32 RecordScanner::feed(u64 avail) {
    if (!trace) return frags = u32(std::min<u64>(b->n, avail / 16));
    while (frags < b->n) {
        if (unit < b->units.size() && !runs && !in_call && b->units[unit]->frag0 == frags) b->units[unit++]->rec_off = pos;
        while (!in_call) {
            if (pos + 8 > avail) return frags;
            const u64 r = get64(b->recs + pos);
            const u32 kind = u32(r >> 56), run = u32(r >> 32) & 0xFFFFFF;
            pos += 8;
            if (kind == 3) {
                if (run != runs) bad_records("framing: batch %u fragment %u: END counts %u TRACE records, %u arrived", b->id, frags, run, runs);
                in_call = true;
            } else if (kind > 3) {
                bad_records("framing: batch %u fragment %u: TRACE record of kind %u", b->id, frags, kind);
            } else {
                runs++;
            }
        }
        if (pos + 16 > avail) return frags;
        pos += 16;
        in_call = false;
        runs = 0;
        frags++;
    }
    return frags;
}

// ------------------------------------------------------------------------------------------------- the lines
static void append_seq(std::string& q, const Seg& s, const Rec& r) {
    const u8* p = s.nibs(r);
    for (u32 j = 0; j < r.len; j++) q.push_back("ACGTN"[(p[j / 2] >> (4 * (j & 1))) & 15]);
}

void Formatter::leave_hole(const Unit& u, u32 i, Text& out) {
    const Rec& a = u.s1->recs[u.r1 + i];
    std::string q(u.s1->id(a), a.idlen);
    q.push_back('\t');
    append_seq(q, *u.s1, a);
    if (paired_) {
        q.push_back('\t');
        append_seq(q, *u.s2, u.s2->recs[u.r2 + i]);
    }
    q.push_back('\n');
    out.holes.push_back({out.n, std::move(q)});
}

void Formatter::fill(Text& out) {
    std::string t;
    u64 at = 0;
    const auto text = [&](u64 to) {
        t.append(reinterpret_cast<const char*>(out.b.p) + at, to - at);
        at = to;
    };
    for (const Text::Hole& h : out.holes) {
        text(h.at);
        std::string l = model_.ask(h.request);
        size_t cut = l.size(), tabs = 0;
        for (size_t j = 0; j < l.size(); j++)
            if (l[j] == '\t' && ++tabs == 4) cut = j;
        if (tabs != 4) die("the model's answer is not a five-column line: \"%.100s\"", l.c_str());
        if (!trace_) l.resize(cut);
        t += l;
        t.push_back('\n');
    }
    text(out.n);
    out.b.reserve(t.size());
    memcpy(out.b.p, t.data(), t.size());
    out.n = t.size();
    out.holes.clear();
}

void Formatter::operator()(const Batch& b, const Unit& u, Text& out) {
    if (b.host_only) {
        leave_hole(u, 0, out);
        tally.host_only++;
        return;
    }
    const u8* r = b.recs + u.rec_off;
    u64 classified = 0;
    out.b.reserve(u64(u.n) * 64);
    for (u32 i = 0; i < u.n; i++) {
        const u8* runs = r;
        u32 nruns = 0;
        if (trace_) {
            while (get64(r) >> 56 != 3) {
                r += 8;
                nruns++;
            }
            r += 8;
        }
        const u32 idx = get32(r), taxon = get32(r + 4), flags = get32(r + 12) >> 16;
        r += 16;
        if (idx != u.frag0 + i)
            bad_records("framing: batch %u fragment %u: the CALL record has read_index %u", b.id, u.frag0 + i, idx);
        if (flags >> 6) bad_records("framing: batch %u fragment %u: flags 0x%x", b.id, u.frag0 + i, flags);
        if (!(flags & (F_MALFORMED | F_OVERSIZE)) && bool(flags & F_PAIRED) != paired_)
            bad_records("framing: batch %u fragment %u: PAIRED is %d", b.id, u.frag0 + i, !paired_);
        if (flags & (F_ESCALATE | F_OVERRUN | F_MALFORMED | F_OVERSIZE)) {
            if (flags & F_ESCALATE) tally.escalate++;
            if (flags & F_OVERRUN) tally.overrun++;
            if (flags & F_MALFORMED) tally.malformed++;
            if (flags & F_OVERSIZE) tally.oversize++;
            leave_hole(u, i, out);
            continue;
        }
        const Rec& a = u.s1->recs[u.r1 + i];
        const char* id = u.s1->id(a);
        u32 idn = a.idlen;
        if (paired_ && idn > 2 && id[idn - 2] == '/' && (id[idn - 1] == '1' || id[idn - 1] == '2')) idn -= 2;
        const bool c = flags & F_CLASSIFIED;
        classified += c;
        if (c && taxon >= ext_.v.size())
            bad_records("call: batch %u fragment %u: the CALL record names taxon %u; --extid has %zu", b.id, u.frag0 + i, taxon, ext_.v.size());
        const Extid::S& e = ext_.v[c ? taxon : 0];
        out.b.reserve(out.n + idn + 80 + 32 * u64(nruns));
        char* p = reinterpret_cast<char*>(out.b.p) + out.n;
        *p++ = c ? 'C' : 'U';
        *p++ = '\t';
        memcpy(p, id, idn);
        p += idn;
        *p++ = '\t';
        memcpy(p, e.t, e.n);
        p += e.n;
        *p++ = '\t';
        p = put_u64(p, a.len);
        if (paired_) {
            *p++ = '|';
            p = put_u64(p, u.s2->recs[u.r2 + i].len);
        }
        if (trace_) {  // classify.hitlist_string
            *p++ = '\t';
            if (!nruns) {
                memcpy(p, "0:0", 3);
                p += 3;
            }
            for (u32 j = 0; j < nruns; j++) {
                const u64 t = get64(runs + 8 * j);
                const u32 kind = u32(t >> 56), run = u32(t >> 32) & 0xFFFFFF;
                const bool last = j + 1 == nruns;
                if (kind == 2) {
                    memcpy(p, "|:|", 3);
                    p += 3;
                    if (!last) *p++ = ' ';
                } else if (kind == 1) {
                    *p++ = 'A';
                    *p++ = ':';
                    p = put_u64(p, run);
                    *p++ = ' ';  // also when last
                } else {
                    const u32 taxon_t = u32(t);
                    if (taxon_t >= ext_.v.size())
                        bad_records("call: batch %u fragment %u: a TRACE record names taxon %u; --extid has %zu", b.id, u.frag0 + i, taxon_t, ext_.v.size());
                    const Extid::S& x = ext_.v[taxon_t];
                    memcpy(p, x.t, x.n);
                    p += x.n;
                    *p++ = ':';
                    p = put_u64(p, run);
                    if (!last) *p++ = ' ';
                }
            }
        }
        *p++ = '\n';
        out.n = u64(p - reinterpret_cast<char*>(out.b.p));
    }
    tally.classified += classified;
}
