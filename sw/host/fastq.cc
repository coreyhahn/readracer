// SPDX-License-Identifier: Apache-2.0
// Provenance: see fastq.h.
#include "fastq.h"

#include <algorithm>
#include <cerrno>
#include <cstdarg>
#include <fcntl.h>
#include <immintrin.h>
#include <sys/mman.h>
#include <sys/stat.h>
#include <unistd.h>

#ifndef __AVX2__
#error "km_host needs an x86-64 CPU with AVX2 (the Makefile builds with -march=native)"
#endif

std::string strf(const char* fmt, ...) {
    char b[1024];
    va_list ap;
    va_start(ap, fmt);
    vsnprintf(b, sizeof b, fmt, ap);
    va_end(ap);
    return b;
}

void die(const char* fmt, ...) {
    char b[1024];
    va_list ap;
    va_start(ap, fmt);
    vsnprintf(b, sizeof b, fmt, ap);
    va_end(ap);
    throw Error(b);
}

void bad_records(const char* fmt, ...) {
    char b[1024];
    va_list ap;
    va_start(ap, fmt);
    vsnprintf(b, sizeof b, fmt, ap);
    va_end(ap);
    throw BadRecords(b);
}

// ---------------------------------------------------------------------------------------------------- FileMap
void FileMap::open(const std::string& path) {
    fd = ::open(path.c_str(), O_RDONLY | O_CLOEXEC);
    if (fd < 0) die("cannot open %s: %s", path.c_str(), strerror(errno));
    struct stat st;
    if (fstat(fd, &st)) die("fstat %s: %s", path.c_str(), strerror(errno));
    if (S_ISREG(st.st_mode) && st.st_size > 0) {
        // an anonymous mapping one page longer, with the file mapped over its head: reads just past the end see zeros
        n = st.st_size;
        map_len_ = (n + 4095) / 4096 * 4096 + 4096;
        void* m = mmap(nullptr, map_len_, PROT_READ, MAP_PRIVATE | MAP_ANONYMOUS | MAP_NORESERVE, -1, 0);
        if (m == MAP_FAILED) die("mmap %s: %s", path.c_str(), strerror(errno));
        map_ = static_cast<u8*>(m);
        if (mmap(m, n, PROT_READ, MAP_SHARED | MAP_FIXED, fd, 0) == MAP_FAILED)
            die("mmap %s: %s", path.c_str(), strerror(errno));
        p = map_;
    } else if (!S_ISREG(st.st_mode)) {
        for (;;) {
            own_.resize(n + (1 << 20) + 64);
            ssize_t r = ::read(fd, own_.data() + n, 1 << 20);
            if (r < 0 && errno == EINTR) continue;
            if (r < 0) die("read %s: %s", path.c_str(), strerror(errno));
            if (r == 0) break;
            n += r;
        }
        own_.resize(n + 64);
        memset(own_.data() + n, 0, 64);
        p = own_.data();
    }
    if (!map_) {
        ::close(fd);
        fd = -1;
    }
}

FileMap::~FileMap() {
    if (map_) munmap(map_, map_len_);
    if (fd >= 0) ::close(fd);
}

// ----------------------------------------------------------------------------------------------------- Window
void Window::open(const FileMap& file, Input how, u64 from, u64 upto) {
    f = &file;
    own = how == Input::pread && file.fd >= 0;
    at = own ? from : 0;
    n = own ? 0 : file.n;
    upto_ = upto;
    if (own && !whole()) more(from);
}

void Window::more(u64 from) {
    const u64 lim = at + n, keep = lim - from;
    // up to the segment's end in pieces, with a little of what follows for the last record; then on as needed, doubling
    u64 want = lim < upto_ ? std::min(PIECE, upto_ + 512 - lim) : std::max<u64>(4096, keep);
    want = std::min(want, f->n - lim);
    if (keep && from != at) memmove(buf.p, buf.p + (from - at), keep);
    buf.reserve(std::max(keep + want, 2 * PIECE));
    for (u64 got = 0; got < want;) {
        const ssize_t r = pread(f->fd, buf.p + keep + got, want - got, off_t(lim + got));
        if (r < 0 && errno == EINTR) continue;
        if (r < 0) die("read of the input: %s", strerror(errno));
        if (r == 0) die("the input became shorter while it was read");
        got += u64(r);
    }
    at = from;
    n = keep + want;
}

// --------------------------------------------------------------------------------------------- symbol encoding
// scanner.BASE_CODE: A C G T of either case -> 0..3, every other byte -> 4.
static inline u8 base_code(u8 c) {
    switch (c & 0xDF) {
        case 'A': return 0;
        case 'C': return 1;
        case 'G': return 2;
        case 'T': return 3;
        default: return 4;
    }
}

static inline __m256i load(const u8* p) { return _mm256_loadu_si256(reinterpret_cast<const __m256i*>(p)); }

// 32 bytes -> 32 symbols -> 16 packed bytes.
static inline __m128i encode32(__m256i c) {
    // indexed by the low nibble of the upper-cased byte: A 0x41, C 0x43, G 0x47, T 0x54. A byte >= 0x80 looks up 0 and
    // cannot equal it (its own bit 7 is set).
    const __m256i want = _mm256_broadcastsi128_si256(
        _mm_setr_epi8(-1, 'A', -1, 'C', 'T', -1, -1, 'G', -1, -1, -1, -1, -1, -1, -1, -1));
    const __m256i code = _mm256_broadcastsi128_si256(_mm_setr_epi8(4, 0, 4, 1, 3, 4, 4, 2, 4, 4, 4, 4, 4, 4, 4, 4));
    __m256i up = _mm256_and_si256(c, _mm256_set1_epi8(char(0xDF)));
    __m256i ok = _mm256_cmpeq_epi8(up, _mm256_shuffle_epi8(want, up));
    __m256i s = _mm256_blendv_epi8(_mm256_set1_epi8(4), _mm256_shuffle_epi8(code, up), ok);
    __m256i w = _mm256_maddubs_epi16(s, _mm256_set1_epi16(0x1001));  // even + 16 * odd, per pair
    return _mm_packus_epi16(_mm256_castsi256_si128(w), _mm256_extracti128_si256(w, 1));
}

static inline u32 mask_eq(__m256i v, char c) {
    return u32(_mm256_movemask_epi8(_mm256_cmpeq_epi8(v, _mm256_set1_epi8(c))));
}

// The first '\n' in [p, end), or end.
static inline const u8* find_nl(const u8* p, const u8* end) {
    for (; p < end; p += 32) {
        u32 m = mask_eq(load(p), '\n');
        if (m) {
            p += __builtin_ctz(m);
            return p < end ? p : end;
        }
    }
    return end;
}

static inline bool is_space(u8 c) { return c == ' ' || (c >= 9 && c <= 13); }  // isspace(), C locale

void Seg::add(const u8* id_, u64 idlen, const u8* seq, u64 len) {
    if (len >= (1ull << 31) || idlen >= (1ull << 31)) die("a record of 2^31 bytes or more is not supported");
    const u64 tot = blob_n + 1 + (len + 1) / 2 + idlen;
    if (tot > 0xFFFFFFFFull) die("segment too large");
    blob.reserve(tot);
    u8* o = blob.p + blob_n;
    *o++ = 0x50;
    for (u64 i = 0; i + 1 < len; i += 2) *o++ = u8(base_code(seq[i]) | base_code(seq[i + 1]) << 4);
    if (len & 1) *o++ = base_code(seq[len - 1]);
    if (idlen) memcpy(o, id_, idlen);
    recs.push_back({u32(blob_n + 1), u32(len), u32(idlen)});
    lens.push_back(u32(len));
    blob_n = tot;
    if (len < minlen) minlen = u32(len);
    if (len > maxlen) maxlen = u32(len);
}

// ---------------------------------------------------------------------------------------------- the fast reader
// One strict 4-line record at p. Accepted only if kseq_read, entered at p with last_char 0, returns this id and
// sequence and leaves off at the returned position (reads.py Kseq.read):
//   - p is '@' (the next header is found at once);
//   - the sequence line is not empty, does not start with > + @ (kseq.h:199-200) and does not end in CR (the CR rules
//     are left to the exact reader);
//   - the next line starts with '+' (else a multi-line sequence or FASTA) and is complete;
//   - the quality line has exactly the sequence's length and does not end in CR; it may end at the end of the file.
// eof: `end` is the end of the file. Otherwise a record that is not complete before `end` sets `more` (and is refused).
static const u8* parse_record(const u8* p, const u8* end, bool eof, bool& more, Seg& o) {
    const auto cut = [&]() -> const u8* {
        more = !eof;
        return nullptr;
    };
    if (*p != '@') return nullptr;
    const u8 *id = p + 1, *q = id, *ide = nullptr, *nl = nullptr;
    const __m256i nine = _mm256_set1_epi8(9), four = _mm256_set1_epi8(4);
    for (; q < end; q += 32) {
        __m256i v = load(q);
        if (!ide) {  // the id ends at the first white space
            __m256i d = _mm256_sub_epi8(v, nine);
            u32 ws = mask_eq(v, ' ') | u32(_mm256_movemask_epi8(_mm256_cmpeq_epi8(_mm256_min_epu8(d, four), d)));
            if (ws) ide = q + __builtin_ctz(ws);
        }
        u32 m = mask_eq(v, '\n');
        if (m) {
            nl = q + __builtin_ctz(m);
            break;
        }
    }
    if (!nl || nl >= end) return cut();
    const u64 idlen = ide - id;

    const u8* s = nl + 1;
    if (s >= end) return cut();
    if (*s == '\n' || *s == '>' || *s == '+' || *s == '@') return nullptr;
    const u64 nib = o.blob_n + 1;
    u64 at = nib;
    nl = nullptr;
    for (q = s; q < end; q += 32, at += 16) {
        __m256i v = load(q);
        if (at + 16 > o.blob.cap) o.blob.reserve(at + 16);
        _mm_storeu_si128(reinterpret_cast<__m128i*>(o.blob.p + at), encode32(v));
        u32 m = mask_eq(v, '\n');
        if (m) {
            nl = q + __builtin_ctz(m);
            break;
        }
    }
    if (!nl || nl >= end) return cut();
    if (nl[-1] == '\r') return nullptr;
    const u64 len = nl - s;

    const u8* pl = nl + 1;
    if (pl >= end) return cut();
    if (*pl != '+') return nullptr;
    nl = pl[1] == '\n' ? pl + 1 : find_nl(pl + 1, end);
    if (nl >= end) return cut();

    const u8* ql = nl + 1;
    if (u64(end - ql) < len || (!eof && u64(end - ql) == len)) return cut();
    const u8* qe = ql + len;
    if (qe < end && *qe != '\n') return nullptr;
    u64 i = 0;
    __m256i any = _mm256_setzero_si256();
    const __m256i vnl = _mm256_set1_epi8('\n');
    for (; i + 32 <= len; i += 32) any = _mm256_or_si256(any, _mm256_cmpeq_epi8(load(ql + i), vnl));
    if (!_mm256_testz_si256(any, any)) return nullptr;
    if (i < len && (mask_eq(load(ql + i), '\n') & ((1u << (len - i)) - 1))) return nullptr;
    if (qe[-1] == '\r') return nullptr;

    const u64 tot = nib + (len + 1) / 2 + idlen;
    if (len >= (1ull << 31) || idlen >= (1ull << 31) || tot > 0xFFFFFFFFull) return nullptr;
    o.blob.reserve(tot);
    o.blob.p[nib - 1] = 0x50;
    memcpy(o.blob.p + nib + (len + 1) / 2, id, idlen);
    o.recs.push_back({u32(nib), u32(len), u32(idlen)});
    o.lens.push_back(u32(len));
    o.blob_n = tot;
    if (len < o.minlen) o.minlen = u32(len);
    if (len > o.maxlen) o.maxlen = u32(len);
    return qe < end ? qe + 1 : end;
}

// The first record start at or after byte b > 0: a guess from the line structure (the tiling check decides).
static bool find_start(Window& w, u64 b, u64* start) {
again:
    const u8 *base = w.ptr(b), *end = w.end();
    const bool eof = w.whole();
    const u8* ls[8];
    if (base[-1] == '\n') {
        ls[0] = base;
    } else {
        const u8* x = find_nl(base, end);
        ls[0] = x < end ? x + 1 : end;
    }
    int have = 1;
    auto line = [&](int i) {
        while (have <= i) {
            const u8* x = find_nl(ls[have - 1], end);
            ls[have++] = x < end ? x + 1 : end;
        }
        return ls[i];
    };
    for (int i = 0; i < 4; i++) {
        if (!eof && find_nl(line(i + 3), end) >= end) {  // the four lines looked at below are not all there
            if (w.n >= Window::MOST) return false;
            w.more(b - 1);
            goto again;
        }
        if (line(i) >= end) {
            *start = w.f->n;
            return true;
        }
        if (*line(i) != '@') continue;
        const u8 *s = line(i + 1), *p = line(i + 2), *q = line(i + 3);
        if (q >= end || *p != '+') continue;
        if (find_nl(q, end) - q == p - s - 1) {
            *start = b + u64(line(i) - base);
            return true;
        }
    }
    return false;
}

// Is there nothing but newlines from pos to the end of the file? kseq skips them without giving a record.
static bool only_newlines(Window& w, u64 pos) {
    for (;;) {
        const u8 *p = w.ptr(pos), *end = w.end();
        while (p < end && *p == '\n') p++;
        if (p < end) return false;
        if (w.whole()) return true;
        pos = w.at + w.n - 1;
        w.more(pos);
    }
}

void parse_segment(const FileMap& f, u64 k, u64 segsize, Input how, Window& w, Seg& out) {
    out.clear();
    const u64 b = k * segsize, e = b + segsize < f.n ? b + segsize : f.n;
    // No MADV_POPULATE_READ: it holds the address space's lock for the whole segment, which page faults do not; with many
    // threads on a busy host that cost more than the faults (evidence/gate2/t10/fix1/ab.log, 3 and 4).
    w.open(f, how, b ? b - 1 : 0, e);
    if (b && !find_start(w, b, &out.start)) {
        out.irregular = true;
        return;
    }
    out.blob.reserve(segsize * 5 / 8 + 256);
    u64 pos = out.start;
    if (pos < f.n && pos > w.at + w.n) die("internal: a segment's start is outside the window");
    for (;;) {
        const bool here = pos < e;
        // past the segment's last record only trailing newlines still belong to it
        if (pos == f.n) break;
        if (pos == w.at + w.n) w.more(pos);
        const u8* p = w.ptr(pos);
        if (*p == '\n') {  // (the window may have moved past pos when only_newlines returns)
            if (only_newlines(w, pos)) pos = f.n;
            else out.irregular = here;
            break;
        }
        if (!here) break;
        bool more = false;
        const u8* q = parse_record(p, w.end(), w.whole(), more, out);
        if (q) {
            pos += u64(q - p);
        } else if (more && w.n < Window::MOST) {
            w.more(pos);
        } else {
            out.irregular = true;
            return;
        }
    }
    out.end = pos;
}

// ---------------------------------------------------------------------------------------------- the exact port
namespace {
struct Kseq {  // reads.py Kseq, statement by statement
    const u8* d;
    u64 n, pos = 0;
    int last_char = 0;
    std::string name, comment, seq, qual;
    explicit Kseq(const FileMap& f) : d(f.p), n(f.n) {}

    int getc() { return pos >= n ? -1 : d[pos++]; }

    long getuntil(bool line, std::string& buf, bool append, int* dret) {
        if (!append) buf.clear();
        *dret = 0;
        if (pos >= n) return -1;
        u64 i = pos;
        if (line)
            i = find_nl(d + pos, d + n) - d;
        else
            while (i < n && !is_space(d[i])) i++;
        buf.append(reinterpret_cast<const char*>(d) + pos, i - pos);
        if (i < n) {
            *dret = d[i];
            pos = i + 1;
        } else {
            pos = n;
        }
        if (line && buf.size() > 1 && buf.back() == '\r') buf.pop_back();
        return long(buf.size());
    }

    long read() {
        int c, unused;
        if (last_char == 0) {
            while (pos < n && d[pos] != '>' && d[pos] != '@') pos++;
            if (pos >= n) return -1;
            last_char = d[pos++];
        }
        comment.clear();
        seq.clear();
        qual.clear();
        long r = getuntil(false, name, false, &c);
        if (r < 0) return r;
        if (c != '\n') getuntil(true, comment, false, &unused);
        for (;;) {
            c = getc();
            if (c < 0 || c == '>' || c == '+' || c == '@') break;
            if (c == '\n') continue;
            seq.push_back(char(c));
            getuntil(true, seq, true, &unused);
        }
        if (c == '>' || c == '@') last_char = c;
        if (c != '+') return long(seq.size());
        const u64 i = pos < n ? u64(find_nl(d + pos, d + n) - d) : n;
        if (i >= n) {
            pos = n;
            return -2;
        }
        pos = i + 1;
        do r = getuntil(true, qual, true, &unused);
        while (r >= 0 && qual.size() < seq.size());
        last_char = 0;
        return seq.size() != qual.size() ? -2 : long(seq.size());
    }
};

constexpr u64 BLOCK_SIZE = 3 * 1024 * 1024;
constexpr int FRAGMENTS_PER_BATCH = 10000;

void load_batch(Kseq& ks, std::vector<SeqRec>& out) {
    out.clear();
    for (int i = 0; i < FRAGMENTS_PER_BATCH && ks.read() >= 0; i++) out.push_back({ks.name, ks.seq});
}
}  // namespace

void slow_fragments(const FileMap& f1, const FileMap* f2, const std::function<bool(const SeqRec&, const SeqRec*)>& emit) {
    if (!f2) {  // read_fastx: LoadBlock until a block comes back empty
        Kseq ks(f1);
        for (;;) {
            u64 total = 0, count = 0;
            while (total < BLOCK_SIZE && ks.read() >= 0) {
                total += ks.seq.size();
                count++;
                if (!emit({ks.name, ks.seq}, nullptr)) return;
            }
            if (!count) return;
        }
    }
    Kseq a(f1), b(*f2);
    std::vector<SeqRec> b1, b2;
    for (;;) {
        load_batch(a, b1);
        if (b1.empty()) return;
        load_batch(b, b2);
        if (b2.empty()) return;
        for (size_t i = 0; i < b1.size() && i < b2.size(); i++)
            if (!emit(b1[i], &b2[i])) return;
    }
}
