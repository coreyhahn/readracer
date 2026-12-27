// SPDX-License-Identifier: Apache-2.0
// The read framing of docs/arch.md 10.1, equal to ref/kmer/reads.py pack4 (Provenance: written from that function).
#pragma once
#include "fastq.h"

constexpr u32 LEN_MAX = (1u << 24) - 1;  // the 24-bit symbol count

// The header (4 B) and the symbols, two per byte, rounded up to 8 bytes: (4 + (nsym + 1) / 2 + 7) / 8 words.
template <class T> constexpr T frag_words(T nsym) { return (nsym + 23) / 16; }
constexpr u64 frag_bytes(u64 nsym) { return 8 * frag_words(nsym); }
static_assert(frag_words(0u) == 1 && frag_words(8u) == 1 && frag_words(9u) == 2 && frag_words(24u) == 2 && frag_words(25u) == 3 &&
              frag_bytes(LEN_MAX) == (4ull + (LEN_MAX + 1) / 2 + 7) / 8 * 8);

// n fragments (records r1.. of s1, and r2.. of s2 if paired) into out[0, bytes): exactly those bytes are written.
void pack_unit(u8* out, u64 bytes, const Seg& s1, u32 r1, const Seg* s2, u32 r2, u32 n);

// A power-of-two byte ring mapped twice in a row, page aligned: any run of up to size bytes is contiguous at at(pos).
struct MirrorRing {
    u8* base = nullptr;
    u64 size = 0;
    MirrorRing() = default;
    MirrorRing(const MirrorRing&) = delete;
    ~MirrorRing();
    void create(u64 bytes);  // allocates and touches every page
    u8* at(u64 pos) const { return base + (pos & (size - 1)); }
};
