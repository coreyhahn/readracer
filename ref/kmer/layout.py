# SPDX-License-Identifier: Apache-2.0
"""DDR4 layout of the compact hash table (docs/arch.md section 9, plan Decision 4).

A line is 16 cells (64 B). With n_lines = ceil(capacity / 16) and the extended array E[i] = cell[i mod capacity],
channel c stores the extended lines [L_c, L_{c+1} + OV), L_c = floor(c * n_lines / 4), L_4 = n_lines, at local
line 0 upward. OV = ceil((max_run + 17) / 16) lines, from the longest cyclic run of occupied cells.

Why no probe leaves its slice: a lookup whose home cell is in channel c's own lines reads at most max_run + 1
cells from the home cell (the occupied run, then the empty cell that ends it; arch.md section 5). The home cell is
in line <= L_{c+1} - 1, so the last cell read is in line <= L_{c+1} - 1 + floor((15 + max_run) / 16), which is
below L_{c+1} + OV for OV = ceil((max_run + 17) / 16). The wrap past the table's end is the part of E beyond
n_lines, held by channel 3 (the extended lines at or beyond n_lines hold cell[i mod capacity]).
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable

import numpy as np

CELLS_PER_LINE = 16
LINE_BYTES = 64
LINES_PER_CHANNEL = 1 << 26  # 4 GiB of 64 B lines
CHANNELS = 4
DEFAULT_CHUNK = 1 << 24  # cells per chunk of the max_run walk (64 MiB of memmap)


def ov_lines_for(max_run_cells: int) -> int:
    """Decision 4: OV = ceil((max_run + 17) / 16)."""
    return -(-(max_run_cells + 17) // CELLS_PER_LINE)


class Layout:
    """Four slices of the extended line array. strict=True (default) raises ValueError if a slice would exceed
    2^26 lines (the loader's refusal); strict=False builds it anyway so the sizing can report the numbers."""

    def __init__(self, capacity: int, ov_lines: int, *, strict: bool = True):
        if capacity < 1:
            raise ValueError(f"capacity {capacity}: must be positive")
        if ov_lines < 0:
            raise ValueError(f"ov_lines {ov_lines}: must not be negative")
        self.capacity = int(capacity)
        self.ov_lines = int(ov_lines)
        self.n_lines = -(-self.capacity // CELLS_PER_LINE)
        n = self.n_lines
        self._first = [c * n // CHANNELS for c in range(CHANNELS + 1)]  # L_0 .. L_4 (L_4 = n_lines)
        if strict and not self.fits():
            worst = max(self.slice(c)[1] for c in range(CHANNELS))
            raise ValueError(f"capacity {capacity} with ov_lines {ov_lines}: a slice of {worst} lines exceeds "
                             f"{LINES_PER_CHANNEL} lines per channel")

    def slice(self, c: int) -> tuple[int, int]:
        """(first extended line, line count) of channel c: its own range plus OV lines."""
        if not 0 <= c < CHANNELS:
            raise ValueError(f"channel {c}")
        return self._first[c], self._first[c + 1] - self._first[c] + self.ov_lines

    def own_range(self, c: int) -> tuple[int, int]:
        """[first, end) extended lines whose probes start in channel c."""
        return self._first[c], self._first[c + 1]

    def owner(self, line: int) -> int:
        """The channel whose own range holds line (0 <= line < n_lines): the home channel of a lookup."""
        if not 0 <= line < self.n_lines:
            raise ValueError(f"line {line} outside 0..{self.n_lines - 1}")
        for c in range(CHANNELS):
            if self._first[c] <= line < self._first[c + 1]:
                return c
        raise AssertionError("unreachable")

    def locate(self, cell_index: int) -> tuple[int, int]:
        """(channel, local line) where a lookup whose home cell is cell_index starts: the channel whose own
        range holds the line (a line in an overlap is also stored by the previous channel, but a probe never
        starts there)."""
        if not 0 <= cell_index < self.capacity:
            raise ValueError(f"cell {cell_index} outside 0..{self.capacity - 1}")
        line = cell_index // CELLS_PER_LINE
        c = self.owner(line)
        return c, line - self._first[c]

    def holders(self, line: int) -> list[tuple[int, int]]:
        """Every (channel, local line) that stores extended line `line` (an overlap line has two)."""
        out = []
        for c in range(CHANNELS):
            first, count = self.slice(c)
            if first <= line < first + count:
                out.append((c, line - first))
        return out

    def fits(self) -> bool:
        return all(self.slice(c)[1] <= LINES_PER_CHANNEL for c in range(CHANNELS))

    def probe_fits(self, home_cell: int, cells_read: int) -> bool:
        """True if a probe from home_cell that reads cells_read cells (home included, no wrap reduction: the
        extended index) stays in its home channel's slice."""
        c, local = self.locate(home_cell)
        first, count = self.slice(c)
        last_line = (home_cell + cells_read - 1) // CELLS_PER_LINE
        return last_line < first + count


@dataclass(frozen=True)
class RunInfo:
    length: int  # longest cyclic run of occupied cells
    start: int  # index of its first cell (mod capacity)


def max_run_info(db, *, chunk: int = DEFAULT_CHUNK) -> RunInfo:
    """Longest cyclic run of occupied cells (value field nonzero: arch.md section 4.2, compact_hash.h:362-363),
    walked over db.cells in chunks of `chunk` cells. ValueError if no cell is empty.

    The empty positions of each chunk are found with numpy; a run is the gap between two consecutive empty
    cells, carried across chunk boundaries by the previous empty position; the run that crosses the end of the
    table continues at cell 0 (first empty position + cells after the last empty one)."""
    if chunk < 1:
        raise ValueError("chunk must be positive")
    cap = int(db.capacity)
    cells = db.cells
    mask = np.uint32((1 << db.value_bits) - 1)
    first_empty = -1
    prev = -1
    best, best_start = 0, 0
    for base in range(0, cap, chunk):
        block = np.asarray(cells[base:base + chunk])
        empties = np.flatnonzero((block & mask) == 0)
        if empties.size == 0:
            continue
        empties = empties.astype(np.int64) + base
        if first_empty < 0:
            first_empty = int(empties[0])
        edges = np.concatenate(([prev], empties)) if prev >= 0 else empties
        if edges.size > 1:
            gaps = np.diff(edges) - 1
            i = int(np.argmax(gaps))  # first of the longest in this chunk
            if int(gaps[i]) > best:
                best, best_start = int(gaps[i]), int(edges[i]) + 1
        prev = int(empties[-1])
    if first_empty < 0:
        raise ValueError(f"no empty cell in {cap} cells: every probe would walk the whole table")
    wrap = first_empty + (cap - 1 - prev)  # cells after the last empty one, then cells before the first
    if wrap > best:
        best, best_start = wrap, (prev + 1) % cap
    return RunInfo(best, best_start)


def max_run(db, *, chunk: int = DEFAULT_CHUNK) -> int:
    return max_run_info(db, chunk=chunk).length


def sparse_image(db, layout: Layout, lines: Iterable[int]) -> dict[tuple[int, int], bytes]:
    """For each requested extended line, the 64 bytes held at (channel, local line) in every channel whose slice
    contains it. Cell 16*line + j (taken mod capacity: E[i] = cell[i mod capacity]) is at bytes 4j..4j+3, little
    endian. A line outside every slice raises ValueError."""
    cap = int(db.capacity)
    if cap != layout.capacity:
        raise ValueError(f"layout capacity {layout.capacity} != table capacity {cap}")
    out: dict[tuple[int, int], bytes] = {}
    j = np.arange(CELLS_PER_LINE, dtype=np.int64)
    for line in lines:
        line = int(line)
        holders = layout.holders(line)
        if not holders:
            raise ValueError(f"extended line {line} is in no channel's slice")
        raw = np.asarray(db.cells[(CELLS_PER_LINE * line + j) % cap], dtype="<u4").tobytes()
        for key in holders:
            out[key] = raw
    return out
