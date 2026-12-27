// SPDX-License-Identifier: Apache-2.0
// FASTA / FASTQ input for km_host.
//
// Provenance: slow_fragments is a transcription of cores/kmer/ref/kmer/reads.py (Kseq, BatchReader, read_fragments),
// which was itself written from a reading of Kraken 2 (MIT) 2.17.2 and its vendored klib kseq.h (MIT); see NOTICE.
//
// Two readers give the same records:
//   parse_segment   strict 4-line FASTQ, any segment of the file on any thread. It accepts a record only if kseq would
//                   return exactly the same id and sequence and stop at the same byte. The segments must tile the file
//                   from byte 0 (the sequencer in pipe.cc checks end == next start), so by induction the accepted
//                   records are kseq's records. Anything else sets Seg::irregular.
//   slow_fragments  the exact port, one thread, the whole input. Used from the first irregularity on.
#pragma once
#include <cstdint>
#include <cstdlib>
#include <cstring>
#include <functional>
#include <stdexcept>
#include <string>
#include <vector>

typedef uint8_t u8;
typedef uint32_t u32;
typedef uint64_t u64;

struct Error : std::runtime_error {
    using std::runtime_error::runtime_error;
};
// The card's records are wrong: they are kept (exit 5). what() starts with the check it fails, "framing: " or "call: ".
struct BadRecords : Error {
    using Error::Error;
};
[[noreturn]] void bad_records(const char* fmt, ...) __attribute__((format(printf, 1, 2)));
[[noreturn]] void die(const char* fmt, ...) __attribute__((format(printf, 1, 2)));
std::string strf(const char* fmt, ...) __attribute__((format(printf, 1, 2)));

// A whole file in memory: mapped if regular, else read. At least 64 bytes past the end are readable (zero).
struct FileMap {
    const u8* p = nullptr;
    u64 n = 0;
    int fd = -1;  // open while the file is mapped, for Window's preads
    FileMap() = default;
    FileMap(const FileMap&) = delete;
    ~FileMap();
    void open(const std::string& path);

private:
    u8* map_ = nullptr;
    u64 map_len_ = 0;
    std::vector<u8> own_;
};

// A growable byte buffer whose contents are not initialised; 64 bytes of slack past cap.
struct Blob {
    static constexpr u64 SLACK = 64;
    u8* p = nullptr;
    u64 cap = 0;
    Blob() = default;
    Blob(const Blob&) = delete;
    ~Blob() { free(p); }
    void reserve(u64 want) {
        if (want <= cap) return;
        u64 c = cap ? cap * 2 : 4096;
        if (c < want) c = want;
        u8* q = static_cast<u8*>(realloc(p, c + SLACK));
        if (!q) throw Error("out of memory");
        p = q;
        cap = c;
    }
};

enum class Input { mmap, pread };  // how the fast reader gets at a mapped file's bytes

// The part of a file a parser looks at: the whole mapping, or (pread) a worker's own buffer that moves along the file.
struct Window {
    static constexpr u64 PIECE = 128 << 10, MOST = 256 << 20;  // MOST: longer records are the exact reader's
    const FileMap* f = nullptr;
    bool own = false;
    Blob buf;
    u64 at = 0, n = 0;  // file bytes [at, at + n) are in memory
    void open(const FileMap& file, Input how, u64 from, u64 upto);
    bool whole() const { return at + n == f->n; }              // nothing of the file follows
    const u8* ptr(u64 pos) const { return (own ? buf.p : f->p + at) + (pos - at); }
    const u8* end() const { return ptr(at + n); }
    void more(u64 from);  // read on, keeping the bytes from `from`; not when whole()

private:
    u64 upto_ = 0;
};

// One sequence of a segment. blob[nib - 1] = 0x50 (the mate boundary symbol in the high nibble, for the shifted join),
// blob[nib ..] = the symbols, 4 bits each, low nibble first; the id follows them at nib + (len + 1) / 2. The bits after
// the last symbol are unspecified.
struct Rec {
    u32 nib, len, idlen;
};

struct Seg {
    Blob blob;
    u64 blob_n = 0;
    std::vector<Rec> recs;
    std::vector<u32> lens;   // recs[i].len, side by side for the sequencer's sums
    u64 start = 0, end = 0;  // the byte range of the file the records cover
    u32 minlen = ~0u, maxlen = 0;
    bool irregular = false;
    void clear() {
        blob_n = 0;
        recs.clear();
        lens.clear();
        start = end = 0;
        minlen = ~0u;
        maxlen = 0;
        irregular = false;
    }
    void add(const u8* id, u64 idlen, const u8* seq, u64 len);  // encode one record (the slow reader's way in)
    const u8* nibs(const Rec& r) const { return blob.p + r.nib; }
    const char* id(const Rec& r) const {
        return reinterpret_cast<const char*>(blob.p) + r.nib + (u64(r.len) + 1) / 2;
    }
};

// Segment k of `segsize` bytes: the records that START in [k * segsize, (k + 1) * segsize).
void parse_segment(const FileMap& f, u64 k, u64 segsize, Input how, Window& w, Seg& out);

// Kraken 2's fragments of one file or a pair, exactly as reads.read_fragments (one thread, whole input).
struct SeqRec {
    std::string id, seq;
};
// emit returns false to stop early.
void slow_fragments(const FileMap& f1, const FileMap* f2, const std::function<bool(const SeqRec&, const SeqRec*)>& emit);
