// SPDX-License-Identifier: Apache-2.0
// The DDR4 of the card as tb_net_batch sees it: line `line` of channel `ch` from the index's hash.k2d (docs/arch.md section 9:
// 16 cells a line, E[i] = cell[i mod capacity], channel c starts at line L_c), or from a set's sparse images.
//   table.txt:  "k2d <path> <offset> <capacity> <L0> <L1> <L2> <L3>"   or   "img <img_c0.txt> <img_c1.txt> <img_c2.txt> <img_c3.txt>"
// A line outside an image reads as BAD0BAD0..., returns 1 and is reported by the testbench.
#include <fcntl.h>
#include <sys/mman.h>
#include <sys/stat.h>
#include <unistd.h>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <array>
#include <map>
#include "svdpi.h"
static const uint32_t* cells = nullptr;
static uint64_t cap = 0, first[4];
static std::map<uint32_t, std::array<uint32_t, 16>> img[4];
static bool sparse = false;
extern "C" int km_tab_open(const char* meta) {
    FILE* f = fopen(meta, "r");
    char kind[8], p[4][4096];
    unsigned long long off, c, l[4];
    if (!f || fscanf(f, "%7s", kind) != 1) return 1;
    if (!strcmp(kind, "k2d")) {
        if (fscanf(f, "%4095s %llu %llu %llu %llu %llu %llu", p[0], &off, &c, l, l + 1, l + 2, l + 3) != 7) return 1;
        fclose(f);
        int fd = open(p[0], O_RDONLY);
        struct stat st;
        if (fd < 0 || fstat(fd, &st) || (uint64_t)st.st_size < off + 4 * c || off % 4) return 1;
        void* m = mmap(nullptr, st.st_size, PROT_READ, MAP_SHARED, fd, 0);
        if (m == MAP_FAILED) return 1;
        cells = (const uint32_t*)((const char*)m + off);
        cap = c;
        for (int i = 0; i < 4; i++) first[i] = l[i];
        return 0;
    }
    if (strcmp(kind, "img") || fscanf(f, "%4095s %4095s %4095s %4095s", p[0], p[1], p[2], p[3]) != 4) return 1;
    fclose(f);
    sparse = true;
    for (int i = 0; i < 4; i++) {
        FILE* g = fopen(p[i], "r");
        unsigned ln;
        char h[256];
        if (!g) return 1;
        while (fscanf(g, "%x %255s", &ln, h) == 2) {
            std::array<uint32_t, 16> a;
            if (strlen(h) != 128) return 1;
            for (int w = 0; w < 16; w++) { char t[9]; memcpy(t, h + 8 * (15 - w), 8); t[8] = 0; a[w] = (uint32_t)strtoul(t, nullptr, 16); }
            img[i][ln] = a;
        }
        fclose(g);
    }
    return 0;
}
extern "C" int km_tab_line(int ch, unsigned int line, svBitVecVal* d) {
    if (sparse) {
        auto it = img[ch].find(line);
        for (int w = 0; w < 16; w++) d[w] = it == img[ch].end() ? 0xBAD0BAD0u : it->second[w];
        return it == img[ch].end();
    }
    for (int w = 0; w < 16; w++) d[w] = cells[((first[ch] + line) * 16 + w) % cap];
    return 0;
}
