// SPDX-License-Identifier: Apache-2.0
// The card as km_host sees it: 32-bit registers and memory writes / reads (docs/rtl.md 2.3, 13).
#pragma once
#include <memory>

#include "fastq.h"

// AXI-Lite map: kmer_0 at 0, kbuf_0 at 0x10000
enum : u32 {
    CSR_MAGIC = 0x0000, CSR_VERSION = 0x0004, CSR_CALIB = 0x000C, CSR_GO = 0x0020, CSR_GO_COUNT = 0x002C,
    CSR_N_FRAGS = 0x0100, CSR_CTRL = 0x0104, CSR_NODE_COUNT = 0x010C, CSR_C = 0x0110, CSR_STATUS = 0x0200,
    CSR_ENG_CYC = 0x0300, CSR_FRAGS_IN = 0x0308, CSR_CALLS_OUT = 0x030C, CSR_BASES = 0x0310, CSR_IN_STARVE = 0x0318,
    CSR_OUT_STALL = 0x0320, CSR_OVERRUN = 0x0328, CSR_MALFORMED = 0x032C, CSR_OVERSIZE = 0x0330,
    CSR_LOOKUPS0 = 0x0340, CSR_LINES0 = 0x0360, CSR_PROBE_OVR0 = 0x0380, CSR_PROBE_HWM0 = 0x0390,
    CSR_AR_STALL0 = 0x03A0, CSR_INFLIGHT0 = 0x03C0,
    KB = 0x10000,
    KB_ID = KB + 0x000, KB_CAPS = KB + 0x004, KB_STATUS = KB + 0x00C, KB_IN_HEAD = KB + 0x010, KB_IN_TAIL = KB + 0x014,
    KB_IN_WR = KB + 0x018, KB_BATCH_BEATS = KB + 0x01C, KB_BATCHES = KB + 0x020, KB_OUT_HEAD = KB + 0x030,
    KB_OUT_TAIL = KB + 0x034, KB_LAST_HEAD = KB + 0x038, KB_LAST_INFO = KB + 0x03C, KB_TLASTS = KB + 0x040,
};
constexpr u32 KM_MAGIC = 0x4B4D0001, KB_MAGIC = 0x4B420001;
constexpr u32 ST_BUSY = 1, ST_DONE = 2, ST_ERRORS = 0x8FC;  // FRAMING TAXON DEPTH BUSY READ CFG [7:2], CALIB_ERR [11]
constexpr u32 KBS_FLUSHING = 1, KBS_ERRORS = 0x1F00;
// the bits of the two masks by name (sw/tests/test_reg_map.py holds masks and names against the RTL's packages)
struct ErrorBit {
    u32 bit;
    const char* name;
};
constexpr ErrorBit ST_ERROR_NAMES[] = {{2, "FRAMING_ERR"}, {3, "TAXON_ERR"}, {4, "DEPTH_ERR"}, {5, "BUSY_ERR"}, {6, "READ_ERR"},
                                       {7, "CFG_ERR"}, {11, "CALIB_ERR"}};
constexpr ErrorBit KBS_ERROR_NAMES[] = {{8, "DB_ERR"}, {9, "BATCH_ERR"}, {10, "AXI_ERR"}, {11, "WR_LAG"}, {12, "CTRL_ERR"}};
constexpr u64 KBUF_ADDR = 0x400000000ull, KBUF_OUT = 0x200000;

struct Dev {
    virtual ~Dev() = default;
    virtual u32 rd(u32 addr) = 0;
    virtual void wr(u32 addr, u32 v) = 0;
    virtual void h2c(u64 addr, const u8* p, u64 n) = 0;  // p 32 B aligned
    virtual void c2h(u64 addr, u8* p, u64 n) = 0;        // p page aligned
};

// Fatal unless p is aligned to `to` bytes and n is a whole number of beats. One rule for the card and for the simulated card.
void dma_aligned(const u8* p, u64 n, u32 to);

// A DMA call's result: anything but n bytes is fatal for the pass and is never retried (errno EIO: a failed transfer; 512:
// the driver's own timeout). For the stub's injections too.
void dma_result(const char* op, u64 addr, long got, u64 n, int err);

// /dev/xdma0: refuses unless it runs under `cardctl exec pcie --project kmer` (the checkout) and 
// $KM_BOARD_LOCK_FD is an inherited, held fd on the card's lock file (the lock). Opens nothing before.
// The caller must have signals blocked in every thread that transfers (main.cc, Signals).
std::unique_ptr<Dev> open_xdma(const std::string& prefix);

// Gives a batch's record stream (CALL records with batch-local read_index; TRACE and END records before each if `trace`).
struct RecordSource {
    FileMap calls, trace_f;
    bool trace = false, separate = false, global_index = false;
    u64 at = 0, tat = 0;
    void open(const std::string& calls, const std::string& trace_path, bool trace);
    u64 batch(u64 first, u32 n, u8* dst, u64 cap);  // -> bytes; batches in order
    void at_end() const;                            // dies if records are left over
};

// A memory-backed card for the tests: "calls=F[,trace=F][,in=F][,ptr=N][,rd_us=N][,wr_us=N][,eng_us=N][,log=F]
// [,db_us=N][,info_us=N][,times=F][,fault=NAME]"; log gets B at the start and E at the end of every transfer, I if a signal
// reached one; times gets the clock at each input transfer's end, one line each. db_us: an input doorbell's duration,
// info_us: that of a KB_LAST_INFO read.
std::unique_ptr<Dev> open_stub(const std::string& spec, bool trace);

// The simulated shell (tb/tb_km_live.sv, tests) behind this Unix socket.
std::unique_ptr<Dev> open_sim(const std::string& path);
