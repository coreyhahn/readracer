// SPDX-License-Identifier: Apache-2.0
// Records (docs/arch.md 10.2, 10.3) -> output lines (arch.md 8).
#pragma once
#include <atomic>

#include "pipe.h"

constexpr u32 F_CLASSIFIED = 1, F_ESCALATE = 2, F_OVERRUN = 4, F_PAIRED = 8, F_MALFORMED = 16, F_OVERSIZE = 32;

inline u32 get32(const u8* p) {
    u32 v;
    memcpy(&v, p, 4);
    return v;
}
inline u64 get64(const u8* p) {
    u64 v;
    memcpy(&v, p, 8);
    return v;
}

// external_id[] as decimal text; the file is a little-endian u64 per internal id (km_load.write_extid).
struct Extid {
    struct S {
        char t[23];
        u8 n;
    };
    std::vector<S> v;
    void load(const std::string& path);
};

// The model behind a pipe (sw/km_escalate.py): one request, one answer.
//   child -> "READY\n" once its index is open
//   request  id TAB mate1 [TAB mate2] LF   (sequences as A C G T N: the model treats every other byte like N)
//   answer   the model's output line, five columns
// It runs in a process group of its own. Every wait for it has a limit, which counts at most 20 ms per step, so that a job
// frozen by agentctl does not time out on resume.
class Escalator {
public:
    ~Escalator();
    void start(const std::string& cmd, double ready_s, double answer_s);
    void interrupt();  // ends the child, and with it any ask() in progress
    std::string ask(const std::string& request);  // one caller at a time (the pipeline's model thread)

private:
    std::string read_line(double limit_s, const char* what);
    void wait_for(int fd, short events, double& left, const char* what);
    void signal_group(int sig);
    int pid_ = -1, in_ = -1, out_ = -1;
    double answer_s_ = 0;
    std::string buf_;
    std::atomic<bool> stop_{false};
};

// Finds the fragments' boundaries in a batch's TRACE-mode record stream as it arrives, and each unit's rec_off.
struct RecordScanner {
    Batch* b;
    bool trace;
    u64 pos = 0;      // start of the first incomplete fragment, or where scanning stopped in it
    u32 runs = 0;     // TRACE records since the last CALL
    u32 frags = 0;    // complete fragments
    size_t unit = 0;
    bool in_call = false;
    RecordScanner(Batch* b_, bool t) : b(b_), trace(t) {}
    u32 feed(u64 avail);  // bytes of b->recs that are valid -> complete fragments; dies on a framing error
};

struct Tally {
    std::atomic<u64> classified{0}, escalate{0}, overrun{0}, oversize{0}, malformed{0}, host_only{0};
};

class Formatter {
public:
    Formatter(const Extid& e, Escalator& m, bool paired, bool trace) : ext_(e), model_(m), paired_(paired), trace_(trace) {}
    // The unit's lines; a line that the model must give is left out and its request put into out.holes.
    void operator()(const Batch& b, const Unit& u, Text& out);
    void fill(Text& out);  // asks the model and puts those lines in
    Tally tally;

private:
    void leave_hole(const Unit& u, u32 i, Text& out);
    const Extid& ext_;
    Escalator& model_;
    bool paired_, trace_;
};
