// SPDX-License-Identifier: Apache-2.0
#include "pack.h"

#include <cerrno>
#include <immintrin.h>
#include <sys/mman.h>
#include <unistd.h>

static inline __m256i loadu(const u8* p) { return _mm256_loadu_si256(reinterpret_cast<const __m256i*>(p)); }
static inline void storeu(u8* p, __m256i v) { _mm256_storeu_si256(reinterpret_cast<__m256i*>(p), v); }

static inline void copy32(u8* d, const u8* s, u64 n) {  // may write up to 31 bytes past d + n
    for (u64 i = 0; i < n; i += 32) storeu(d + i, loadu(s + i));
}

// One fragment of n symbols; may write up to 32 bytes past out + size.
static inline void join(u8* out, u32 n, u64 size, const u8* a, u32 la, const u8* b, u32 lb) {
    memcpy(out, &n, 4);
    copy32(out + 4, a, (u64(la) + 1) / 2);
    if (b) {
        u8* d = out + 4 + la / 2;
        if (la & 1) {  // the boundary symbol is the high nibble of mate 1's last byte; mate 2 is byte aligned
            *d = u8((*d & 0x0F) | 0x50);
            copy32(d + 1, b, (u64(lb) + 1) / 2);
        } else {  // mate 2 moves up one nibble; b[-1] = 0x50 supplies the boundary symbol
            const __m256i lo = _mm256_set1_epi8(0x0F), hi = _mm256_set1_epi8(char(0xF0));
            for (u64 i = 0; i < u64(lb) / 2 + 1; i += 32)
                storeu(d + i, _mm256_or_si256(_mm256_and_si256(_mm256_slli_epi16(loadu(b + i), 4), hi),
                                              _mm256_and_si256(_mm256_srli_epi16(loadu(b + i - 1), 4), lo)));
        }
    }
    // clear everything after the last symbol
    const u64 valid = 8 + u64(n) - 2 * (size - 8);  // nibbles in use of the last 8 bytes, 1..16
    if (valid < 16) {
        u64 w;
        memcpy(&w, out + size - 8, 8);
        w &= (1ull << (4 * valid)) - 1;
        memcpy(out + size - 8, &w, 8);
    }
}

void pack_unit(u8* out, u64 bytes, const Seg& s1, u32 r1, const Seg* s2, u32 r2, u32 n) {
    u8* const end = out + bytes;
    std::vector<u8> tmp;
    for (u32 i = 0; i < n; i++) {
        const Rec& a = s1.recs[r1 + i];
        const u8* bp = nullptr;
        u32 lb = 0, ns = a.len;
        if (s2) {
            const Rec& b = s2->recs[r2 + i];
            bp = s2->nibs(b);
            lb = b.len;
            ns += 1 + lb;
        }
        const u64 size = frag_bytes(ns);
        if (size > u64(end - out)) die("internal: unit size");
        if (size + 32 <= u64(end - out)) {
            join(out, ns, size, s1.nibs(a), a.len, bp, lb);
        } else {  // the bytes after this unit belong to another thread
            if (tmp.size() < size + 32) tmp.resize(size + 32);
            join(tmp.data(), ns, size, s1.nibs(a), a.len, bp, lb);
            memcpy(out, tmp.data(), size);
        }
        out += size;
    }
    if (out != end) die("internal: unit size");
}

void MirrorRing::create(u64 bytes) {
    if (bytes & (bytes - 1) || bytes < 4096) die("host ring size must be a power of two");
    int fd = memfd_create("km_host_ring", MFD_CLOEXEC);
    if (fd < 0 || ftruncate(fd, off_t(bytes))) die("host ring: %s", strerror(errno));
    void* m = mmap(nullptr, 2 * bytes, PROT_NONE, MAP_PRIVATE | MAP_ANONYMOUS | MAP_NORESERVE, -1, 0);
    if (m == MAP_FAILED) die("host ring: %s", strerror(errno));
    base = static_cast<u8*>(m);
    size = bytes;
    for (int i = 0; i < 2; i++)
        if (mmap(base + i * bytes, bytes, PROT_READ | PROT_WRITE, MAP_SHARED | MAP_FIXED | MAP_POPULATE, fd, 0) ==
            MAP_FAILED)
            die("host ring: %s", strerror(errno));
    ::close(fd);
}

MirrorRing::~MirrorRing() {
    if (base) munmap(base, 2 * size);
}
