<!-- SPDX-License-Identifier: Apache-2.0 -->
# kmer — RTL specification (Gate 1, 2026-12-16)

The microarchitecture of the kmer engine: the minimizer scanner, hash, probe and LCA-vote pipeline that reproduces
Kraken 2 classification bit-exactly per `docs/arch.md` (the contract, cited as arch §n). Target `xcvu9p-fsgd2104-2L-e`
(BCU-1525, the PCIe card (`CARD0`) in labhost). From Gate 1 Task 1 on this file is the RTL's spec: every module's header
names its section here, and `rtl/km_pkg.sv` holds every parameter, width, encoding and link struct named below.

It is the Gate 1 design study (`.scratch/kmer_g1_research/4_microarch.md`, git-ignored, 2026-12-16) with the rulings
G1-1 … G1-13 of `PLAN_GATE1.md` applied. Labels: **derived** (arithmetic shown), **model** (the Python model's
statistics, arch §11), **prediction** (an unmeasured estimate, to be replaced by Gate 1's OOC runs and simulations),
**sim**, **post-synth OOC** / **post-route OOC** (with the report's timestamp). Nothing here is **silicon**,
except where a note dated 2026-12-24 says so.

**Gate 2** (`PLAN_GATE2.md` Task 1, 2026-12-21): the changes for the shell on the PCIe card (`CARD0`) are marked
*(Gate 2, 2026-12-21)*: additions to §2.2 and §2.3, a new "Recovery" in §2.5, and §13. Where an older sentence
disagrees with a marked one, the marked one holds. They are the contract for Gate 2's RTL and host tools; what
is built of them is stated at the head of §13.

## 0. Decisions at a glance

| # | Decision | Why (short) |
|---|---|---|
| D1 | **One clock**, `clk` (250 MHz target, the XDMA `aclk` in the Gate 2 shell), for the whole engine, `km_probe` included (G1-1). No CDC FIFO is built in Gate 1. How the probes meet the MIGs' `ui_clk` is the Gate 2 question of §12. *(Gate 2, 2026-12-21: answered, §12 item 1: all on one clock, the SmartConnects' own converters cross to `ui_clk`.)* | the lab's working rules: one clock domain unless the owner says otherwise. `km_probe` has a plain valid/ready request / result interface and is also OOC-timed alone at 3.332 ns, so either Gate 2 answer is a wrapper change. |
| D2 | 16 **lanes**, each scanning one fragment at a time at **W = 4 symbols/cycle** = 64 symbols/cycle aggregate. | 16.0 G symbols/s vs 10.4 G (hmp main) and 15.5 G (2×150 bp at 51.4 M pairs/s) (**derived**, §3). |
| D3 | Run-length **tokens** with positions; consecutive SKIP groups merged before the token FIFO. | ~15 tokens per pair instead of ~134 k-mers; replay at 1 token per 2 cycles is ample. |
| D4 | Per-lane in-order replay with a **tag ring** (32 tags, allocated and freed in token order: no free list). | Lookups go out and come back out of order; replay is in order by construction. |
| D5 | Global order by an **order FIFO** of lane ids written at dispatch; per-lane trace FIFO + call FIFO. | TRACE / END / CALL contiguous per fragment, in fragment order (arch §12 item 6) without a read index in TRACE. |
| D6 | `hc % capacity` by a fixed-shift Barrett: `M = ⌊(2^64−1)/C⌋` from a host CSR, `q̂ = (x·M) >> 64`, one conditional subtract. | Exact for every x < 2^64, 1 ≤ C < 2^32 (proof §4.2); no variable shifter. |
| D7 | Keys compared as masked 32-bit words: `keyfield = hc[63:32] & ~VMASK`, match = `(cell & ~VMASK) == keyfield`, value = `cell & VMASK`. | `key << value_bits` = top `key_bits` of `hc[63:32]` because `key_bits + value_bits = 32`: no shifter, any `value_bits` 1..31 from one CSR. |
| D8 | 8 vote engines (one per 2 lanes), ancestor walks on a URAM parent array (4 copies, dual-ported, one per 2 engines), paths kept for the LCA. `NODE_BITS` = 18 (262,144 nodes, G1-3). | arch §11's cycle model needs 3. The first plan was 4 (1.3× margin at ~15 cycles/fragment, **prediction**); with the parent RAM as built (P = 4) four engines held `hmp_mock` to 86 % of arch §11's rate (**sim**), so 8 were built (ruling G1-11/T13-nv8, §7.4). |
| D9 | 64 probe contexts per channel (`KCTX`, 256 total), 32 tags per lane (`TAGS`, 512 total); no global 128 pool (G1-11). | Above arch §11's 128 proposal and the 96 minimum; the per-channel cap 64 is under the 88.1 the local path accepts (hbm_sweep S1). |
| D10 | Fragments store-and-forward into a 16 KiB lane buffer; MALFORMED known before the scan, so a malformed fragment issues no lookup. `FRAG_MAX_SYM` = 16,368; a longer fragment returns `OVERSIZE` (flags bit 5, G1-2, arch §10.1 / §10.2 notes of 2026-12-16). | Keeps the lookup multiset clean and the replay free of rollback. |

Rulings applied here (`PLAN_GATE1.md`): G1-1 one clock (§1, D1); G1-2 `OVERSIZE` and `FRAG_MAX_SYM` (§6.5); G1-3
`NODE_BITS` 18, `TAXON_ERR`, `DEPTH_ERR` (§7); G1-4 TRACE may run below full rate (§6.4); G1-5 scanner constants
(§5.2); G1-6 §10 widths, the END record and framing unchanged; G1-7 no per-line check value (§8); G1-8 bytes ≥ 0x80
are the host packer's (§5); G1-9 `MIN_HIT_GROUPS` CSR, reset 2 (§2.3); G1-10 stream packing (§2.5); G1-11 `KCTX` 64,
`TAGS` 32 (D9); G1-12 the model is not edited to match the RTL; G1-13 one shared package edited by the controller only.

## 1. Clocking and shell context

**Gate 1: one clock.** `km_top` and every module in it run on `clk`, with one synchronous active-low reset `rst_n`. The
input stream, the record stream, the AXI-Lite slave and the four AXI4 read masters are all in `clk`. Every counter is a
`clk` counter, so `MEASUREMENT.md`'s `ENG_CLK` is not built (arch §12 item 26): the engine clock is the shell's `aclk`
and `UPTIME` already counts it.

**What the shell offers (from `cores/hbm_sweep/docs/arch.md` §2 and §9; the Gate 2 context).** Each `ddr4_i` MIG has a
512-bit AXI4 slave on its own `ui_clk` (300.12 MHz constraint, 299.9964–299.9975 MHz measured), 4 GiB, read DBI on, AXI
ID width 7. hbm_sweep's local ports `hsport_0..3` ran in their channel's `ui_clk` behind a per-channel 2:1 SmartConnect
`smc_chN` (S00 host path, S01 the port); the CSR side stayed in `aclk`. The switched port P4 ran on `aclk` and crossed
inside `axi_smc` (SmartConnect crossbar + 250 → 300 converter): knee K 48 vs 24, +122.3 ns per read at K 1 (hbm_sweep
sizing rule item 4). The measured, recommended path for a Regime C engine is therefore **engine port on `ui_clk`, local
port**: the sizing rule (K 24 knee, 80.4 M lines/s per channel) was measured there.

**The Gate 2 question (§12 item 1).** Either (a) `km_probe[c]` stays in `clk` and reaches `smc_chc/S01` through the
SmartConnect's own clock converter (no hand-written CDC; unmeasured extra latency, probably ~40–100 ns per read →
`KCTX` 96 and `TAGS` 48, **prediction**; *answered below and measured, §11.3 R1*), or (b) with the owner's approval, `km_probe[c]` moves into `ui_clk_c` behind
two narrow async FIFOs per channel: the lookup request (71 b: `local_line` 26, `off` 4, `keyfield` 32, `lane` 4, `tag` 5)
and the result (58 b: `lane` 4, `tag` 5, `taxon` 32, `cells` 16, `overrun` 1); the 512-bit R data never crosses a clock.
The layout CSRs (`BASE_c`, `S_c`, `VMASK`) would then cross as quasi-static values (hbm_sweep's `csr_static_*` rule)
and the per-channel counters would be frozen at done and read in `aclk`. To keep (b) open, Task 12 times `km_probe`
alone OOC at 3.332 ns (300.12 MHz) as well as at 4.000 ns.

**Answered** *(Gate 2, 2026-12-21, owner)*: (a). The whole engine stays on one clock and the SmartConnects' own
converters cross to `ui_clk`; no hand-written CDC FIFO is built, and the engine port is therefore not the local `ui_clk`
port that the paragraph above recommends. The shell is §13.

Placement facts already in the lab: DDR4 ch0's IOBs in SLR0, ch1 and ch2 in SLR1 (lz4 build007 FINDINGS), the PCIe
hard block in SLR1 (regex100g build RESULTS); ch3 presumably SLR2 (confirm on the first shell build's `report_io`).

## 2. Module decomposition

```
 AXIS 256b ─► km_unpack ─► km_dispatch ──┬─► lane 0 ┐             ┌─► km_probe[0] ─► AXI4 read master m0
   batch      header,      least-loaded  ├─► lane 1 │  16 lanes   │
   stream     MALFORMED,   lane, order   ⋮          ├─ km_net ────┼─► km_probe[1] ─► m1
              OVERSIZE     FIFO          └─► lane15 ┘ (4 km_home, │        ⋮
                             │                 │       4×4 xbar,  └─► km_probe[3] ─► m3
                             │                 │       return 4→16)
                             │     lane = km_lbuf → km_scan → km_events → km_hash×2 → km_tokq → km_replay
                             │                 │                                          (tally, TRACE)
                             │                 └──► km_vote[g] (g = lane/2; URAM parent array) ─► lane call FIFO
                             └─► order FIFO (lane id per fragment) ─► km_rec ─► AXIS 256b records
                                                         km_csr (AXI4-Lite) ─► configuration, counters, status
```

All in `clk` (D1).

### 2.1 Modules

| Module | Count | Job |
|---|---|---|
| `km_pkg` | — | parameters `NL=16 W=4 NH_LANE=2 TAGS=32 NHOME=4 NV=8 KCTX=64 NODE_BITS=18 FRAG_MAX_SYM=16368 K=35 L=31 SEED TOGGLE62`, widths, token / event / record encodings, flag bits, the §2.2 link structs, the §2.3 CSR offsets |
| `km_fifo`, `km_skid` | many | shared synchronous show-ahead FIFO and 2-entry register slice (§2.4) |
| `km_csr` | 1 | AXI4-Lite slave: the §2.3 map; `csr_opus`'s MAGIC / VERSION / UPTIME / GO_COUNT kept (arch §12 item 23); taxonomy write window |
| `km_unpack` | 1 | parse the §10.1 stream, one fragment start per cycle; header and symbol checks for MALFORMED; OVERSIZE; `tlast` against `N_FRAGS` (§2.5) |
| `km_dispatch` | 1 | choose a lane with buffer space for the whole fragment (least-loaded, round-robin tie break), write words + descriptor, push the lane id to the order FIFO |
| `km_lbuf` | per lane | 16 KiB symbol buffer (4 × RAMB36, 64-bit banks: write 256 b/cycle, read 16 b/cycle) + descriptor FIFO |
| `km_scan` | per lane | W = 4 symbols/cycle: l-mers, canonical, mask / toggle, window-5 minimum, ambiguity, per-mate k-mer index (§5) |
| `km_events` | per lane | REPEAT detection against the carried last minimizer; ≤ 4 events/cycle into a 4-write event FIFO (§5.3) |
| `km_hash` | 2 per lane | fmix64, DSP pipeline, 2 events/cycle in lockstep (order kept) (§4.1) |
| `km_tokq` | per lane | `hc < MAH` → SKIP else LOOKUP; lengths from positions; merges SKIP runs; tag allocation; token FIFO; lookup issue FIFO (§6.1) |
| `km_home` | 4 (lanes 4g..4g+3) | 4:1 round-robin over its lanes' issue FIFOs; Barrett `hc % C`; keyfield; channel and local line (§4.2) |
| `km_net` | 1 | 4×4 request crossbar (home unit → channel, per-pair skid FIFOs) and 4 → 16 result return (per-lane 4:1 arbiter) |
| `km_probe` | 4 (per channel) | AXI4 read master (AR / R only, BURST 1, `arsize` 6), 64 contexts by ARID, line compare, continuation, overrun, counters (§8) |
| `km_replay` | per lane | token-order replay: result RAM by tag, `last_taxon`, `kmer_count`, `hit_groups`, 8-entry tally, TRACE run merge, END (§6.3) |
| `km_vote` | 8 (lanes 2g, 2g+1) | scores by ancestor walks, max, LCA of ties, hit-group rule, ESCALATE → CALL fields (§7) |
| `km_parent_ram` | 4 (one per vote pair) | the URAM parent array, two read ports, one write port (§7.4) |
| `km_rec` | 1 | follows the order FIFO: drains the lane's trace FIFO to END, then its CALL; inserts `read_index`; packs 64 → 256 b (§6.4, §2.5) |
| `km_lane` | per lane | `km_lbuf → km_scan → km_events → km_hash × NH_LANE → km_tokq → km_replay` + call FIFO (32 × 96 b) + trace FIFO (1024 × 64 b) |
| `km_top` | 1 | the above; AXIS in / AXIS out; 4 AXI4 read masters; AXI4-Lite; `calib_in`, `eng_aborting` (§2.2, *Gate 2, 2026-12-21*) |

Per lane: buffer, scanner, events, hashes, token FIFO, tag ring, result RAM, tally, trace FIFO (64 b × 1024), call FIFO
(96 b × 32). Shared: unpack / dispatch / order FIFO, 4 home units, the network, 4 probes, 8 vote engines with 4 parent-array copies, `km_rec`,
CSRs. There are no explicit "fragment slots": a lane holds as many fragments as its buffer, token FIFO and tags allow,
all in arrival order.

*As built at the Gate 1 close (2026-12-17):* **Timing fix 4 (ruling T12-fix4, `c2854a3b`):** `km_lane`'s trace-FIFO and call-FIFO
outputs leave the lane through one `km_skid` each (`u_trace_out`, `u_call_out`: every output a flip-flop, full rate,
one more cycle from FIFO to `km_rec`). Before it, `km_rec`'s 16:1 head select (by the order head's lane id) and its
one-hot pop decode reached the popped FIFO's read pointer, i.e. one lane's trace-empty compare drove another lane's
call-FIFO LUTRAM read address (14 levels, −0.077 ns in km_top); now the pops end at the skids' flops and each FIFO's
own pop is local. The call credit (§6.4 rule (a)) still counts the call FIFO only, which is what it guards (a word in
the skid has left the FIFO); rule (b) gains two words of buffering. Fix 4 also registers the replay's element taxon
(§6.3) and the Barrett constants (§4.2). Records are unchanged; engine cycles move by −2.0 % to +2.1 % (the extra cycle
shifts when the order head's CALL is seen; `evidence/gate1/README.md`).

### 2.2 Links (valid/ready everywhere; widths in bits; the `km_pkg` struct in the last column)

| Link | Payload | `km_pkg` |
|---|---|---|
| AXIS in | `tdata` 256, `tkeep` 32, `tlast` (end of batch; the fragment count is the CSR `N_FRAGS`), §2.5 | `axis_beat_t` |
| unpack → dispatch | `word` 256, `first_byte` 5, `last_byte` 5, `frag_start`, `frag_end`, desc `{n 24, malformed 1, oversize 1, paired 1}` | `unpack_word_t`, `frag_desc_t` |
| lbuf → scan | `sym[4]` 4×4, `nvalid` 3, `mate_bdry` (a `5` is a beat of its own, `nvalid` 0), `frag_end`, desc; a fragment with nothing to scan (n = 0, MALFORMED, OVERSIZE) is one beat, `nvalid` 0, `frag_end` 1 | `sym_beat_t` |
| scan → events | per position i < 4: `item_i` (a k-mer ends here), `amb_i`, `mm_i` 62 (masked canonical minimizer), plus `mate_bdry`, `frag_end`, desc | `scan_out_t` |
| events FIFO entry | `kind` 3 {GROUP, REP, AMBIG, MATE, FEND}, `pos` 24 (k-mer index in the fragment, MATE excluded), `mm` 62 (GROUP only), flags 3 (FEND: malformed, oversize, paired) | `event_t` |
| hash → tokq | event + `hc` 64 | `hevent_t` |
| token FIFO entry (512 deep) | `kind` 3 {LOOKUP, ZERO, REP, AMBIG, MATE, FEND}, `len` 24, `aux` 5 (`tag` for LOOKUP; FEND flags in [2:0]) | `token_t` |
| lane issue → home | `hc` 64, `tag` 5 (lane implied by port) | `issue_t` |
| home → net → probe | `ch` 2 (routing only), `local_line` 26, `off` 4, `keyfield` 32, `{lane 4, tag 5}` | `preq_t`, `ptag_t` |
| probe → net | `{lane, tag}` 9, `taxon` 32, `cells` 16 (saturating; TB / debug), `overrun` 1 | `pres_t` |
| net → lane | `tag` 5, `taxon` 32, `overrun` 1 (always accepted) | `lret_t` |
| replay → vote | `{taxon 32, count 24} × 8` (first-seen order), `D` 4, `overflow` 1, `kmer_count` 24, `hit_groups` 24, flags {paired, overrun, malformed, oversize} | `vote_req_t`, `tally_ent_t`, `lane_flags_t` |
| vote → lane call FIFO | CALL bits [127:32] (no `read_index`) | `call_body_t` |
| replay → trace FIFO | 64-bit TRACE / END records exactly as arch §10.3 | `trace_rec_t` |
| km_rec → AXIS out | 64-bit records and 128-bit CALLs (`call_rec_t` = arch §10.2 bit for bit) packed per §2.5 | `call_rec_t`, `trace_rec_t` |
| km_csr → engine | the configuration registers, static while BUSY | `km_cfg_t` |

Encodings (`km_pkg`): event kinds `EV_GROUP 0, EV_REP 1, EV_AMBIG 2, EV_MATE 3, EV_FEND 4`; token kinds `TK_LOOKUP 0,
TK_ZERO 1, TK_REP 2, TK_AMBIG 3, TK_MATE 4, TK_FEND 5`; record kinds `RK_TAXON 0, RK_AMBIG 1, RK_MATE 2, RK_END 3`;
CALL flag bits `FLAG_CLASSIFIED 0, FLAG_ESCALATE 1, FLAG_PROBE_OVERRUN 2, FLAG_PAIRED 3, FLAG_MALFORMED 4,
FLAG_OVERSIZE 5`. Packed structs list their most significant member first and are used by member name.

A task that needs a link changed or a new shared type asks the controller (G1-13) and uses a task-local `localparam`
meanwhile; the two links internal to one task (unpack → dispatch in Task 6, scan → events in Task 7) may be refined
by that task the same way.

**`km_top` ports added** *(Gate 2, 2026-12-21)*:

| Port | Meaning |
|---|---|
| `input wire [3:0] calib_in` | calibration done of channels 3..0, asynchronous, from the MIGs (`CSR_CALIB`, §2.3) |
| `output logic eng_aborting` | registered; 1 while an abort runs (§2.5 "Recovery"; `km_buf` flushes on it, §13) |

### 2.3 CSR map (`km_csr`)

AXI4-Lite slave, 32-bit data, 16-bit byte address, single outstanding, every transaction completed in bounded time
(`csr_opus`'s always-respond property). Read / write registers honour `WSTRB` per byte; a write to `GO` or `TAX_DATA`
acts on any strobe. A 64-bit register is LO at its offset and HI at offset + 4. An address not listed reads
`0xDEADC0DE`; a write to it is ignored. The offsets are `km_pkg`'s `CSR_*` constants.

**Shell registers** (`csr_opus` offsets and semantics; GO never clears them; only a reset or a reconfiguration
restarts them, arch §12 item 23):

| Offset | Name | Access | Reset | Meaning |
|---|---|---|---|---|
| 0x0000 | `MAGIC` | RO | `0x4B4D0001` | `KM_MAGIC`, "KM" format 1 |
| 0x0004 | `VERSION` | RO | build parameter | git short hash, set at build |
| 0x0008 | `SCRATCH` | RW | 0 | read / write scratch |
| 0x000C | `CALIB` (`CSR_CALIB`) | RO | — | [3:0] calibration of channels 3..0, synchronised in `km_csr` (`calib_meta_reg`, 2 FF) *(Gate 2, 2026-12-21)* |
| 0x0010 / 0x0014 | `UPTIME` LO / HI | RO | 0 | free-running `clk` cycle counter (a LO / HI read can tear: read HI, LO, HI) |
| 0x0020 | `GO` | WO | — | see below |
| 0x0024 / 0x0028 | `T_GO` LO / HI | RO | 0 | `UPTIME` at the last accepted GO |
| 0x002C | `GO_COUNT` | RO | 0 | accepted GO writes since reset |
| 0x0030 | `ABORT` | WO | — | soft reset of the engine (§2.5 "Recovery"); accepted also while `BUSY` (not while an abort runs, §2.5); reads `0xDEADC0DE` *(Gate 1 Task 10)* |

**Configuration** (written by the loader before GO; a write while `BUSY` is ignored and sets `BUSY_ERR`; the engine
reads them as `km_cfg_t`, which is therefore static from GO until DONE, carry 1 of Task 10). A write of `NODE_COUNT`
above 2^18 or of an `S_c` above 2^26 (the 32-bit value after the byte strobes) is refused: the register keeps its
value and `CFG_ERR` is set (Task 10; `csr_values` refuses the same values on the host side):

| Offset | Name | Bits | Reset | Meaning |
|---|---|---|---|---|
| 0x0100 | `N_FRAGS` | 32 | 0 | fragments in the batch (arch §10.1; authoritative, §2.5) |
| 0x0104 | `CTRL` | [0] | 0 | `TRACE_EN`: TRACE and END records on the output stream (arch §10.3) |
| 0x0108 | `MIN_HIT_GROUPS` | [23:0] | 2 | the hit-group rule (arch §7; ruling G1-9) |
| 0x010C | `NODE_COUNT` | [18:0] | 0 | taxonomy nodes; a tally key ≥ it sets `TAXON_ERR` and escalates (§7) |
| 0x0110 | `C` | 32 | 0 | capacity (1 ≤ C < 2^32) |
| 0x0114 | `VMASK` | 32 | 0 | 2^value_bits − 1 (D7) |
| 0x0118 / 0x011C | `M` LO / HI | 64 | 0 | ⌊(2^64 − 1) / C⌋ (D6, §4.2) |
| 0x0120 / 0x0124 | `MAH` LO / HI | 64 | 0 | minimum acceptable hash (arch §4.3); 0 = no cap |
| 0x0128, 0x012C, 0x0130 | `L1`, `L2`, `L3` | [27:0] | 0 | `first_line` of channels 1–3 (arch §9; L0 = 0) |
| 0x0140 + 4c | `S0` … `S3` | [26:0] | 0 | slice line count of channel c, overlap included (`line_count`, arch §9) |
| 0x0150 + 8c | `BASE0` … `BASE3` LO / HI | [33:0] | 0 | AXI byte address of channel c's local line 0, 64 B aligned (bits [5:0] ignored) |
| 0x0180 | `TAX_ADDR` | [17:0] | 0 | parent-array write address; +1 after every `TAX_DATA` write |
| 0x0184 | `TAX_DATA` | [17:0] | — | WO: `parent[TAX_ADDR] ← value` in every parent-array copy, then `TAX_ADDR` + 1; reads 0 |

`C M MAH VMASK L1 L2 L3 S0 S1 S2 S3 NODE_COUNT` come from `ref/tbprep.py`'s `csr_values(opts, layout)`, the one
source of these values for the testbenches and the Gate 2 loader. It refuses a database the card cannot hold (a value
wider than its register, more than 2^18 nodes). `BASE_c` is the placement's, not the database's.

**Status** (0x0200, RO; the sticky bits are cleared by GO; *Gate 2, 2026-12-21:* by an accepted GO, one not ignored
for `BUSY` or CALIB):

| Bit | Name | Meaning |
|---|---|---|
| 0 | `BUSY` | from an accepted GO to DONE; also 1 while an abort runs, until `AB_IDLE` (§2.5) |
| 1 | `DONE` | the batch's last CALL record was accepted at the output (t_stop); immediately for `N_FRAGS` = 0; sticky |
| 2 | `FRAMING_ERR` | `tlast` disagreed with `N_FRAGS` (§2.5); sticky |
| 3 | `TAXON_ERR` | a tally key ≥ `NODE_COUNT` reached a vote (§7.2); sticky |
| 4 | `DEPTH_ERR` | an ancestor walk went deeper than 31 (§7.2); sticky |
| 5 | `BUSY_ERR` | a GO, configuration or `TAX_*` write arrived while `BUSY` and was ignored; sticky |
| 6 | `READ_ERR` | a probe read beat came back with `RRESP[1]` set (SLVERR / DECERR; km_probe's `rresp_err`, ruling T4-rresp); the lookup completed with the data as read; sticky *(Task 10)* |
| 7 | `CFG_ERR` | a configuration write was refused (`NODE_COUNT` > 2^18, `S_c` > 2^26); sticky *(Task 10)* |
| 9:8 | `AB_ST` | the abort state: 0 idle, 1 closing AR, 2 in reset, 3 tail / drain (§2.5; carry M7) *(Gate 2, 2026-12-21)* |
| 10 | `ABORT_TAIL` | the last `ABORT` sent the synthetic closing beat (§2.5); cleared by an accepted GO and by the next accepted `ABORT` *(Gate 2, 2026-12-21)* |
| 11 | `CALIB_ERR` | a GO was refused because `CALIB` ≠ 0xF; sticky, cleared by an accepted GO *(Gate 2, 2026-12-21)* |

**GO** (0x0020, any write). While `BUSY` is 0: clear every engine counter below and every sticky status bit, latch
`T_GO ← UPTIME`, `GO_COUNT` + 1, `BUSY` ← 1, `DONE` ← 0, start the batch (`read_index` restarts at 0). While `BUSY` is
1: ignored, sets `BUSY_ERR`. GO never clears `MAGIC`, `VERSION`, `UPTIME`, `GO_COUNT`, `SCRATCH`, the configuration
or the parent array.

*(Gate 2, 2026-12-21)* A GO with `CALIB` ≠ 0xF is ignored and not counted in `GO_COUNT`; it sets `CALIB_ERR`. The
paragraph above describes an accepted GO.

**Counters** (`MEASUREMENT.md` §"Counters", without `OTHER_LINES[c]` (resident-read traffic, a Gate 2 item, ledger P-4)
and `ENG_CLK` (one clock, D1)). Cleared by GO, counting only while a batch runs and no abort runs *(Gate 2, 2026-12-21)*, so they are frozen at DONE: read them after
DONE (a LO / HI pair read while `BUSY` can tear).

| Offset | Name | Width | Definition |
|---|---|---:|---|
| 0x0300 / 0x0304 | `ENG_CYC` | 64 | t_stop − t_start + 1: t_start = the cycle of the input handshake of the beat holding fragment 0's header, t_stop = the cycle of the output handshake of the beat holding the last byte of the CALL with `read_index` = N − 1 (0 when N = 0) |
| 0x0308 | `FRAGS_IN` | 32 | fragment headers parsed from the input |
| 0x030C | `CALLS_OUT` | 32 | CALL records whose last byte was accepted at the output |
| 0x0310 / 0x0314 | `BASES` | 64 | symbols 0–4 of the fragments scanned (neither MALFORMED nor OVERSIZE); the boundary `5` and padding are not counted |
| 0x0318 / 0x031C | `IN_STARVE` | 64 | cycles in [t_start, t_stop] with `s_axis_tready` 1 and `s_axis_tvalid` 0 |
| 0x0320 / 0x0324 | `OUT_STALL` | 64 | cycles in [t_start, t_stop] with `m_axis_tvalid` 1 and `m_axis_tready` 0 |
| 0x0328 | `OVERRUN` | 32 | CALL records with `PROBE_OVERRUN` |
| 0x032C | `MALFORMED` | 32 | CALL records with `MALFORMED` |
| 0x0330 | `OVERSIZE` | 32 | CALL records with `OVERSIZE` (G1-2) |
| 0x0340 + 8c | `LOOKUPS[c]` | 64 | lookups accepted by `km_probe[c]` (LOOKUP tokens whose home line is in channel c's own range) |
| 0x0360 + 8c | `LINES[c]` | 64 | AR handshakes of `km_probe[c]` (64 B table reads; BURST 1) |
| 0x0380 + 4c | `PROBE_OVR[c]` | 32 | probes of channel c that ended with `overrun` (diagnostic) |
| 0x0390 + 4c | `PROBE_HWM[c]` | [6:0] | most contexts of `km_probe[c]` in use at once (diagnostic; ≤ `KCTX`) |
| 0x03A0 + 8c | `AR_STALL[c]` (`CSR_AR_STALL0`) | 64 | cycles in [t_start, t_stop] with `m<c>_arvalid` 1 and `m<c>_arready` 0 *(Gate 2, 2026-12-21)* |
| 0x03C0 + 8c | `INFLIGHT[c]` (`CSR_INFLIGHT0`) | 64 | Σ over the same cycles of channel c's outstanding reads; ÷ `LINES[c]` = mean read latency in cycles (Little's law) *(Gate 2, 2026-12-21)* |

Expected values: `FRAGS_IN` = `CALLS_OUT` = N; `LOOKUPS[c]`, `LINES[c]` = the sums over the cases' lookup multisets
(arch §10.4); `OVERRUN` = `MALFORMED` = `OVERSIZE` = 0 on the committed sets.

### 2.4 Shared FIFOs (`km_fifo`, `km_skid`)

- `km_fifo #(WIDTH, DEPTH)`: ports `clk, rst_n, in_valid, in_ready, in_data, out_valid, out_ready, out_data, count`.
  Synchronous, `DEPTH` a power of two ≥ 2, show-ahead: `out_data` is the head whenever `out_valid`; a word pushed into
  an empty FIFO is at the output the next cycle. `in_ready = count < DEPTH`, `out_valid = count ≠ 0`; none of
  `in_ready`, `out_valid`, `out_data`, `count` depends combinationally on the inputs. Storage is a plain array with a
  registered read (BRAM / LUTRAM inference) and a bypass register for a word written into the head's slot.
- `km_skid #(WIDTH)`: the same ports without `count`; a 2-entry register slice whose outputs are all flip-flops, one
  word per cycle; used to cut any link (SLR crossings, §11.2).
- Test: `tb_km_fifo` (Task 1), DEPTH 2, 16, 512 and `km_skid` against reference queues, 10^5 cycles each, full and
  empty edges, a reset with words held.

### 2.5 Streams (ruling G1-10)

- **Output.** The records of a batch (arch §10.3's stream: per fragment its TRACE records and END when `TRACE_EN`, then
  its 128-bit CALL) are one byte stream, each record little-endian. It is packed into 256-bit AXI-Stream beats, byte 0 of
  the stream in `tdata[7:0]` of the first beat; every beat is full except the batch's last, whose `tkeep` marks the
  valid bytes at 8-byte granularity; `tlast` is on the batch's last beat. `N_FRAGS` = 0 produces no beat.
- **Input.** The arch §10.1 byte stream of the batch, packed the same way: byte 0 in `tdata[7:0]`, `tlast` on the
  batch's last beat. Fragments are 8-byte aligned, so several headers can share a beat and a fragment can end on the
  beat's last byte. The unpacker takes byte positions from the framing (arch §10.1, ruling K-11), not from `tkeep`,
  which is not checked.
- **`N_FRAGS` is authoritative.** The batch is the first `N_FRAGS` fragments after GO. A `tlast` on a beat before the
  one that holds fragment N − 1's last byte sets `FRAMING_ERR` and is otherwise ignored (the batch goes on). If that
  beat itself has `tlast` 0, `FRAMING_ERR` is set and the unpacker discards beats up to and including the next `tlast`
  beat; DONE does not wait for that. `s_axis_tready` is 0 while the engine is not consuming a batch (before GO, after
  the batch's last beat, except while discarding to a late `tlast`), so the tail is not counted as `IN_STARVE`. `N_FRAGS` = 0 consumes no beat.
  *(Gate 2, 2026-12-21)* Exceptions: while an abort runs `s_axis_tready` is 1 and the beats are dropped ("Recovery"), and
  an abort of a running batch can end the output with a closing beat that is not a record.
- **Recovery: `ABORT`** *(Gate 1 Task 10, carry 4; rewritten at Gate 2, 2026-12-21)*. A batch whose stream ends early (a
  `tlast` before fragment N − 1's last byte, and no more beats) leaves the unpacker waiting for the missing beats:
  `BUSY` stays 1 and GO is refused (`BUSY_ERR`); so does a host that loses its stream mid-batch. The host recovers by
  writing `ABORT` (0x0030, any value, accepted while `BUSY` and while idle). An `ABORT`
  written while an abort is already running (`AB_ST` ≠ 0) is dropped: it does not restart the sequence and sets no flag,
  not even `BUSY_ERR`. The abort states are
  `AB_IDLE → AB_GATE → AB_RST → AB_TAIL → AB_IDLE`:
  1. From the `ABORT` on, no new record beat enters the output slice `u_mout` (a
     `km_skid` between `km_rec` and `m_axis`); beats already in it (at most 2) stay
     until taken, in order. `s_axis_tready` = 1 and input beats are dropped, until `AB_IDLE`.
  2. `AB_GATE` and `AB_RST` as in Gate 1. `AB_GATE`: each probe's AR channel is closed as soon as it holds no AR waiting
     for `ARREADY` (no `ARVALID` is withdrawn, AXI A3.2.1). `AB_RST`: every engine module (`km_unpack`, `km_dispatch`,
     the lanes with their buffers, token, trace and call FIFOs and vote credit, `km_net`, the probes, the votes,
     `km_rec`) is held in reset for ≥ 16 cycles and until no read is outstanding; `km_top` accepts and drops the R
     beats of every read still outstanding. `u_mout` and the abort FSM are not reset.
  3. `AB_TAIL`: the engine reset is released. If a batch was running when `ABORT` was accepted, exactly one `tlast` beat
     leaves `m_axis` after the `ABORT`: a held beat if one already carries `tlast`, else, after the held beats, the
     closing beat `tkeep` = `0x000000FF`, `tdata[63:0]` = `KM_ABORT_TAIL` = `64'hFF00_0000_5452_4241` (bytes "ABRT",
     kind 0xFF, never a record), upper bits 0. If no batch was running, no beat is sent.
  4. Return to `AB_IDLE`, and `BUSY` ← 0, when `u_mout` is empty, `AB_TAIL` has lasted ≥ 16 cycles, and `s_axis_tvalid`
     has been 0 for 16 consecutive cycles (these need not fall within `AB_TAIL`). `DONE` stays 0. Counters stay frozen from the `ABORT`.
     An `ABORT` written after an abort has finished, with no GO accepted in between, runs the full sequence again, sends
     no beat, leaves the counters as they are and clears `ABORT_TAIL`.

  **Erratum of the measured bitstream (found 2026-12-26 by review; the RTL is left as it was built): `BUSY` rises one cycle late
  after an `ABORT` of an idle engine.** `ab_req` and the write's `BVALID` rise at the same edge, `AB_ST` leaves 0 one edge later, and
  `BUSY` is "batch running or `AB_ST` ≠ 0". So a `STATUS` read whose address is taken in the first `BVALID` cycle returns `BUSY` = 0 and
  `AB_ST` = 0 although the `ABORT` was accepted (**sim**, `km_top` in Verilator: that cycle only; the next read, issued as early as the
  slave takes it, shows `BUSY` = 1). An `ABORT` of a running batch has no such cycle: the batch itself holds `BUSY`. A host that takes that 0
  for the end can have its next `ABORT` dropped, or its next configuration write or GO refused (`BUSY_ERR`).
  Host rule: after each `ABORT` read `STATUS` once and discard it, then poll. `km_card.recover()`, the only place in `sw/` that writes `ABORT`,
  does so since 2026-12-26. This holds if the write reaches the core before the second read does; the second read is issued only when the
  first has returned, a PCIe round trip later. Not observed on silicon: no recovery on record failed or shows it, but the
  sessions did not look for it, and a false 0 there would have left no trace.

  `ABORT` keeps the shell registers, the configuration, the parent array and the CSR counters, frozen at the cycle
  after the `ABORT` write (the probe counters `LOOKUPS`, `LINES`, `PROBE_OVR`, `PROBE_HWM` included, and
  `AR_STALL`, `INFLIGHT`; reads the probes still issue or finish during `AB_GATE` are not counted). The engine's sticky
  errors (`FRAMING_ERR`, `TAXON_ERR`, `DEPTH_ERR`, `READ_ERR`) are cleared. While the abort runs, `BUSY` is 1, so
  configuration writes and GO are refused; `eng_aborting` is 1, and `STATUS` `AB_ST` shows the state (§2.3). The host
  sequence, with `km_buf`'s flush, is §13 "Recovery". If `BUSY` does not fall, the memory side has stalled (`AB_GATE`
  waits for each outstanding AR's `ARREADY`, `AB_RST` for every outstanding R beat, and neither can be withdrawn), or a
  held or closing beat is not being taken, or `s_axis_tvalid` never stays 0 for 16 cycles (input is still arriving):
  the host stops and reports, and only reprogramming recovers.

  *Replaced on 2026-12-21* (Gate 1's rule): `s_axis_tready` was 0 during the abort; an output beat being offered was
  withdrawn (an AXI-Stream break) and no `tlast` was sent; the sequence ended after the reset; the host reset its DMA
  streams; and a full reset (`rst_n`) was named beside reprogramming.

## 3. Throughput targets at 250 MHz

| Stage | Need (main index) | Provision | Margin |
|---|---|---|---|
| Input stream | 51.4 M pairs × 112.0 B = 5.76 GB/s hmp (**derived**, arch §11); host-to-card bound 5.1–5.8 GB/s | 256 b × 250 MHz = 8.0 GB/s | 1.39× |
| Scanner symbols | hmp 10.4 G/s = 41.6/cycle; zymo 9.3 G/s = 37.2; 2×150 bp at 51.4 M = 15.5 G/s = 62.0 (**derived**) | 16 lanes × 4 = 64/cycle | 1.54× hmp, 1.03× 2×150 bp |
| Events → hash | non-REPEAT clean k-mers 33.4–33.6 % (**model**) → ≈ 1.36 per 4-symbol cycle per lane | 2 hashes/cycle/lane | 1.47× |
| Lookups | 313.8 M/s = 1.255/cycle hmp (**derived**: 51.4 M × 6.102); small index ≈ 243 M/s | 4 home units × 1/cycle | 3.2× |
| Per channel | 80.4 M lines/s = 0.32/cycle at 250 MHz (the hbm_sweep plateau) | 1 AR/cycle/probe | ≥ 3.1× |
| Tokens → replay | ≈ 2 × 6.1 + AMBIG/MATE ≈ 15 per pair; per lane 3.2 M pairs/s × 15 = 0.19/cycle | 0.5/cycle/lane | 2.6× |
| Vote | 51.4 M fragments/s × ~15 cycles (**prediction**, §7.4) = 3.1 engines | 4 engines *(as built: 8, §7.4)* | 1.3× (single-end 102.7 M reads/s: tight, §11 R4) |
| Records out (no TRACE) | 51.4 M × 16 B = 0.82 GB/s | `km_rec` copies 64 b/cycle = 125 M CALLs/s | 2.4× |

Lookups in flight. Little's law at the plateau: 313.8 M/s × ~330 ns (291 ns chase latency at K 24 plus ~40 ns for the
clock crossing and network, **prediction**) ≈ 104 in flight across the four channels, 26 per channel, above line 1's
24 (**derived** from the prediction). Hash-chosen channels give each channel Binomial(n, ¼) of the lookups; the binomial
concern of arch §11 was a single 128-entry pool. Here each channel has its own 64 contexts and a request queue, and the
lanes hold up to 512 lookups (32 tags × 16), so a channel is starved only when the lanes' tag windows run out. One lane
issues 0.078 lookups/cycle (1.255 / 16), so 32 tags cover 410 cycles = 1.64 µs of round trip, twice the 793 ns that
K 64 costs in hbm_sweep figure 3 (**derived**). Task 13's throughput simulation replaces this with **sim** figures.

## 4. Exact arithmetic

### 4.1 MurmurHash3 fmix64 (`km_hash`)

`k ^= k>>33; k *= C1; k ^= k>>33; k *= C2; k ^= k>>33` mod 2^64 (arch §4.1; `km_pkg::FMIX_C1`, `FMIX_C2`). The input
is the 62-bit minimizer zero-extended; the datapath is 64 b (the TB also drives full 64-bit values). Each multiply is
variable × constant, **low 64 bits only**:

- *(Gate 2, 2026-12-22, commit 13030e34)* **`km_mulc64` writes the partial products out.** DSP48E2 is 27×18 signed = 26×17
  unsigned. The variable is split into 26/26/12 bits and the constant into 17/17/17/13; the products with weight < 2^64 are kept:
  (i, j) with 26i + 17j < 64 → i=0: j=0..3; i=1: j=0..2; i=2: j=0 = **8 products** per multiply, 16 per hash, each in one DSP
  (`use_dsp = "yes"`), what lies above bit 63 truncated. Each product has two registers. A three-level adder tree in fabric
  (`use_dsp = "no"`) follows, 8 → 4 → 2 → 1, and `REGS` − 5 plain registers. `REGS` ≥ 5; `km_hash` uses `MUL_REGS` = 6.
- *Replaced:* the inferred `m[0] <= k * C` with `use_dsp` and five registers for retiming. **Do not go back to it.** Vivado 2024.2 built
  a DSP cascade from it that adds partial products of different cycles: right for a held key, wrong for every key of a stream.
  RTL simulation cannot see this. The synthesised netlist gave 20,000 / 20,000 wrong hashes (**sim**, `evidence/gate2/t12b/hash_netlist/`), and
  the first card session gave wrong records (`t13/2026-12-22_p1b/`). The build with `km_mulc64` is right on **silicon**. That the
  multiply was build001's only fault is inferred, not shown. After any change here run `synth/scripts/netlist_gate.sh`.
- Depth: xor-shift 1 + multiply 6 + xor-shift 1 + multiply 6 + xor-shift 1 = **15 cycles**, input handshake to `out_valid` (**sim**, logged by
  `tb_km_hash`; the same before and after the change).
- LUT constant multipliers (CSD of `0xff51afd7ed558ccd` ≈ 21 nonzero digits → ~1,300 LUTs per multiply) are rejected:
  32 hashes would cost ~83 k LUTs against ~512 DSPs (7.5 % of 6,840).

### 4.2 `hc % capacity` (`km_home`): fixed-shift Barrett, exact

CSRs: `C` = capacity (1 ≤ C ≤ 2^32 − 1), `M = ⌊(2^64 − 1)/C⌋` (64 b, computed by the host loader, `csr_values`).
Datapath: `P = x·M` (128 b, keep `P[127:64]`), `q̂ = P[127:64]`, `r̂ = (x[33:0] − (q̂[33:0]·C)[33:0]) mod 2^34`,
`r = (r̂ ≥ C) ? r̂ − C : r̂`.

Proof of exactness. Let q = ⌊x/C⌋.
1. `M·C ≤ 2^64 − 1 < 2^64`, so `M < 2^64/C` and `q̂ = ⌊x·M/2^64⌋ ≤ ⌊x/C⌋ = q`.
2. `(M + 1)·C > 2^64 − 1`, i.e. `(M + 1)·C ≥ 2^64`, so `M ≥ 2^64/C − 1` and
   `x·M/2^64 ≥ x/C − x/2^64 > x/C − 1 ≥ q − 1` (x < 2^64); the floor of a number above the integer q − 1 is at
   least q − 1, so `q̂ ≥ q − 1`.
3. So q̂ ∈ {q − 1, q} and `r̂_true = x − q̂·C ∈ [0, 2C)`, < 2^33. Every quantity is then known mod 2^34 and the true
   value is < 2^34, so the low-34-bit subtraction gives it exactly; one compare-subtract gives r ∈ [0, C).
4. C = 1: M = 2^64 − 1, q̂ = x − 1 (x ≥ 1) or 0, r̂ ∈ {0, 1}, corrected to 0. C = 2^32 − 1 and C = 2^k are ordinary cases.

`test_tbprep.py::test_csr_values_barrett` checks `r̂ ∈ [0, 2C)` for every committed database on 10,000 random x and the
extremes (**derived** check of step 3 on the real values).

Cost: 64×64 high half ≈ 3 × 4 = 12 DSPs + adder tree; 34×32 low product ≈ 3–4 DSPs; ~600 LUTs; latency ≈ 6 + 2 + 4 + 2
= **14 cycles** (**prediction**). Four units: ~64 DSPs.

*Multiplier style (2026-12-24): `km_home` still uses the inferred wide multiply that broke `km_hash` (§4.1). Do not copy it, and do not keep it at
the next RTL build.* `rtl/km_home.sv` lines 112 (`p`, x·M) and 117 (`qc`, q̂·C) are arrays of pipeline registers with `(* use_dsp = "yes" *)`
behind one `*`, left to Vivado to split and retime.
- For **build002** this did no harm: the synthesised netlist (`evidence/gate2/t12b/netlist/`) and the routed circuit of `r_Explore`
  (`evidence/gate2/t12b/routed_explore/`) are shown equal to the RTL by lockstep simulation on the vector sets (**sim**), and the bitstream gives
  the model's records (**silicon**, 702 cases, session P3). That says nothing about another synthesis: Vivado may split the same source otherwise.
- So the netlist gate (`synth/scripts/netlist_gate.sh`) is required for every synthesis; no bitstream is released without its record.
- At the **next RTL build** both products are to be written out as partial products with explicit registers, as in `km_mulc64`, at the same latency.
  The RTL is unchanged now so that it stays byte-identical to the measured bitstream's.

Then, in the same unit:
- **keyfield** = `hc[63:32] & ~VMASK` (D7).
- **line** = `r[31:4]` (28 b), **off** = `r[3:0]`; the home cell is `r`.
- **channel** `c = (line ≥ L1) + (line ≥ L2) + (line ≥ L3)` (L_c nondecreasing, arch §9 `Layout.locate`), three 28-bit
  compares; **local_line** = `line − L_c` (L0 = 0). The CSRs hold `L1..L3` exactly as `layout.json` `first_line`.

The **minimum-acceptable-hash** test is in `km_tokq`, before any home computation: `skip = hc < MAH` (64-bit unsigned
compare, one CARRY8 chain). `MAH = 0` (small and synth indexes) makes it false for every hc: no special case is needed
for "when that value is nonzero" (arch §4.3).

*Timing fix 4 (ruling T12-fix4, 2026-12-17):* `km_home` registers `M` and `C` (`m1`, `c1`) in its first stage beside
the item's `x1`, and the multipliers use `m1` / `c1` (the `r̂ ≥ C` compare still uses the port). This cut the path from
`km_csr`'s `M` register into the x·M DSP chain (11 levels, −0.031 ns in km_top's best fix-3 placement); in the
`out_ooc_top07_ExtraNetDelay_high_01` run Vivado absorbed `m1` into the DSP's B input register. It needs `M` and `C`
stable at the input handshake, which holds: `km_csr` refuses configuration writes while `BUSY` (`BUSY_ERR`, §2.3). Latency unchanged: 15 cycles as measured (`tb_km_home`; the 14 above was the
prediction).

**How the TB proves it** (Task 3, `tb_km_home`).
1. *Exhaustive at reduced width:* `km_home` is parameterised `XW` (x width) and `CW` (capacity width) with the same
   structure (`M = ⌊(2^XW − 1)/C⌋`, low `CW+2` bits for r̂). Exhaustive at XW = 16, CW = 8: every x < 2^16 and every
   1 ≤ C < 2^8 (16.7 M cases) against `x % C`. The proof is width-generic, so this checks the RTL's structure (bit
   selects, the correction, the wrap) rather than the arithmetic identity.
2. *Full width, directed:* C ∈ {1, 2, 3, 2^k, 2^k ± 1 for k ≤ 31, 2^32 − 1, 4,000,000,000, 166,112,914, every vector
   database's capacity (4,500; 14,994; 72,411)}; for each, x ∈ {0, 1, 2^64 − 1, 2^64 − 1 − j, k·C − 1, k·C, k·C + 1
   for k near 0 and near ⌊(2^64−1)/C⌋}, plus 10^7 random (x, C) pairs, reference `longint unsigned` `%` in the SV TB.
3. *Internal check:* the TB counts how often the correction fired (must be > 0 on the directed set, else the correction
   path is untested).
4. *Stage vectors:* every LOOKUP of the 702 cases (home cell, channel, local line; Task 2's `home.txt`).

## 5. The scanner (`km_scan`, `km_events`)

The RTL sees 4-bit symbols only. Bytes ≥ 0x80 in a read are the host packer's: it maps them to symbol 4
(`scanner.BASE_CODE`), as every other non-base byte (G1-8, arch §12 item 1; the oracle's behaviour on them is undefined
and is a stated non-goal of the oracle comparison).

### 5.1 The windowed formulation the RTL implements

Per mate, position e = 0, 1, … (base index from the mate start), with `run(e)` = number of consecutive base
symbols (0–3) ending at e (a `4` resets it to 0, the mate start resets it to 0):
- k-mer item ending at e exists iff e ≥ k − 1 = 34 (one item per base from the 35th, arch §3.6);
- the item is **AMBIG** iff `run(e) < 34` (a non-base among the last k − 1 = 34 bases, arch §3.7);
- l-mer ending at e is **valid** iff `run(e) ≥ 31`; `cand(e) = (min(fwd(e), rc(e)) & SEED) ^ TOGGLE62` (arch §3.3–3.4),
  invalid → +∞ (a 63rd bit);
- the minimizer of a non-ambiguous item = `min(cand(e−4..e)) ^ TOGGLE62`.

Why this equals `NextMinimizer`'s deque front: the deque holds the candidates of the l-mers loaded since the last
reset whose index is within the last k − l + 1 = 5, popping from the back on `>` (arch §3.5); its front is the minimum
of those, and equal candidates carry equal values, so only the minimum's value matters. The l-mers since the last reset
among the last 5 are exactly the valid l-mers among e−4..e. For a non-ambiguous item the l-mers ending at e−3..e are
always valid and the one ending at e−4 is valid iff base e−34 is a base: the "first base is a non-base → minimum over
4 l-mers" case of arch §3.7 (the `n_at_0` vector) falls out. This is the batch model's own formulation (`batch.scan`),
which is byte-identical to the oracle on 24 / 24 runs; the TB still checks the RTL against the reference scanner
(`scanner.minimizers`) on random sequences with non-bases.

### 5.2 Datapath (W = 4)

- History: the last 30 + 4 base codes (2 b) and `run` (saturating at 34), per lane.
- Stage 1: four forward l-mers (62 b slices of the history) and four reverse complements (the same slices bit-reversed
  by base and inverted: wiring and inverters). Stage 2: four 62-bit `<` compares and muxes (`canonical`); `& SEED` and
  `^ TOGGLE62` are `km_pkg` constants (G1-5: K2Db refuses any other mask, arch §2.4), folded into wiring and inverters —
  the scanner masks are **not** CSRs. Stages 3–5: sliding minimum over 4 new + 4 carried candidates:
  `m2[i] = min(c[i], c[i+1])`, `m4[i] = min(m2[i], m2[i+2])`, `m5[i] = min(m4[i], c[i+4])` → 3 compare-mux levels,
  63-bit each, one per stage.
- A `5` ends mate 1: the buffer presents it alone (`mate_bdry`, §2.2); history, `run`, the mate position counter and the
  carried last minimizer are cleared (`last_minimizer = UINT64_MAX`, `classify.cc:830`); a MATE event is emitted.
- Mate length < 35 gives no item; an empty mate gives none; the pair of empty mates (`n = 1`, symbol `5`) gives only
  MATE.
- A MALFORMED or OVERSIZE fragment: the scanner skips its (absent) symbols and emits only `FEND(flags)`.

### 5.3 Events (REPEAT detection without a W-wide prefix scan)

`last_minimizer` only changes on non-ambiguous items, and an AMBIG span between two non-ambiguous items of one mate is
**at least 34 items long** (a non-base at q makes the items ending at q..q+33 ambiguous). With W = 4 < 34, the previous
non-ambiguous item of position i in a block is either position i − 1 of the same block (if it is non-ambiguous) or the
carried register `last_mm` from earlier blocks. So per position: `rep_i = !amb_i && (prev_i_valid && mm_i ==
prev_mm_i)` with `prev_mm_i = (i > 0 && !amb_{i−1}) ? mm_{i−1} : last_mm` — four 62-bit equality compares, no chain.
`last_mm` ← the last non-ambiguous `mm` of the block.

Events, one per segment start: `GROUP(pos, mm)` at a non-ambiguous non-repeat item; `AMBIG(pos)` at the first ambiguous
item after a non-ambiguous one (or at the mate's first item); `REP(pos)` at the first non-ambiguous item after an AMBIG
span whose minimizer equals `last_mm` (its taxon is `last_taxon`, `classify.cc:892-897`, Review Focus 7); `MATE(pos)`;
`FEND(pos = kmer_count, flags)`. `pos` counts items of both mates (the MATE border is not an item), so a segment's
length = next event's `pos` − its own, and `kmer_count` = FEND's `pos` (arch §6.4: `taxa.size()` − 1 when paired). Up to
4 events per cycle go into a 4-bank LUTRAM FIFO (rotating write pointer, 2 reads per cycle). Average ≈ 1.36 events per
cycle at full rate (**model**: 33.4–33.6 % non-repeat clean k-mers), worst case 4: the FIFO back-pressures the scanner
on adversarial input, never loses order.

## 6. Tokens, lookups in flight and in-order replay

### 6.1 `km_tokq`

Two events per cycle leave the hash pair in order. Per GROUP: `skip = hc < MAH`. Lengths from positions. Output tokens:
- consecutive SKIP groups (no event between them) merge into one `ZERO(len)` (taxon 0, `last_taxon` 0 either way);
- a non-skipped GROUP becomes `LOOKUP(len, tag)`: allocate `tag = head` of the lane's 32-tag ring (stall if full),
  push `{hc, tag}` to the lane's issue FIFO (depth 16), push the token;
- REP, AMBIG, MATE, FEND pass through with their lengths (MATE and FEND have length 0; FEND carries the flags).
One token per cycle out (two LOOKUPs in one cycle cost a stall; ~0.4 tokens/cycle average, **prediction**). The token
FIFO (512 × 32 b, one RAMB18) spans fragments: a lane's fragments are in order in it.

### 6.2 Scoreboard: tag ring + result RAM

Tags are allocated in token order and freed in replay order, which is the same order, so the ring is two pointers and
a 32-bit valid vector. The result RAM (32 × 33 b LUTRAM: taxon 32, overrun 1) is written by the return network at
`tag` (out of order) and read by the replay at the token's `tag`; the replay waits while `valid[tag]` is 0, then clears
it and advances the tail. There are no per-fragment slots, so there is no slot-to-fragment table: the order FIFO
(§6.4) is the only cross-lane state.

### 6.3 `km_replay` (1 token per 2 cycles, no hazards)

State per fragment: `last_taxon` (0 at fragment start, **not** reset at MATE, `classify.cc:865`), `kmer_count`,
`hit_groups`, `overrun`, tally `{taxon, count} × 8` + `D` + `overflow`, current TRACE run `{code, len}`.

| Token | taxon | last_taxon | hit_groups | tally | TRACE element(s) |
|---|---|---|---|---|---|
| ZERO(n) | 0 | 0 | — | — | n × 0 |
| LOOKUP(n, tag) | result | result | +1 if ≠ 0 | += n if ≠ 0 | n × taxon |
| REP(n) | last_taxon | — | — | += n if ≠ 0 | n × last_taxon |
| AMBIG(n) | — | — | — | — | n × AMBIG |
| MATE | — | — | — | — | 1 × MATE |
| FEND | — | — | — | — | close run, END, vote request |

`kmer_count += n` on every token (MATE and FEND have n = 0; the sum equals FEND's `pos`, checked by an assertion).
Tally: 8 parallel 32-bit equality compares; hit → `count += n`; miss with `D < 8` → insert; miss with `D = 8` →
`overflow` (ESCALATE), the rest of the fragment still replays (TRACE is unaffected, arch §10.3). TRACE merge: a new
element whose code equals the current run's code extends it (`len += n`), except MATE, which always closes the previous
run and is its own run of 1; codes are `{kind, taxon}` with kind 0 taxon / 1 AMBIG / 2 MATE, so a LOOKUP that misses
merges with a neighbouring ZERO run, two LOOKUPs of one taxon merge, and AMBIG never merges with a taxon run
(`AddHitlistString`, arch §8, §10.3). On FEND: close the run, write `END(count)` (count = TRACE records of this
fragment), push the vote request. With `TRACE_EN` = 0 the trace FIFO is not written. A fragment with no items writes
only `END(0)` (prints `0:0`). A result with `overrun` sets the fragment's `overrun` flag; its taxon is 0 ("as
produced", arch §10.2).

*Timing fix 4 (ruling T12-fix4, 2026-12-17):* the element taxon of the token being executed (0 for ZERO, the result for
LOOKUP, `last_taxon` for REP) is registered at fetch (`et_q`, from the token's kind, the result RAM read and `last_q`)
instead of being decoded in the execute state from the registered token (the decode fanned out to the eight tally
compares, 10 levels, −0.064 ns in km_top). The value is the same: `last_q` is written only in the execute and vote
states, and the result read at fetch is the one the execute state used. Cycle counts unchanged (`tb_km_replay`, four
seeds).

### 6.4 Order: CALL and TRACE contiguous, in fragment order (arch §10.3, §12 item 6)

`km_dispatch` pushes the lane id of every fragment into the **order FIFO** (1024 × 4 b) as it dispatches it. `km_rec`
pops a lane id, copies that lane's trace FIFO up to and including its END record (only when `TRACE_EN`), then pops that
lane's call FIFO, inserts `read_index` (its own fragment counter, 0 at GO) and emits the 128-bit CALL. Each lane is in
order internally, so the global stream is in fragment order, contiguous per fragment, with no read index in TRACE. The
records are packed into the output beats per §2.5. TRACE mode is paced by the 64 b/cycle merger (≈ 8 GB/s would be
needed at full rate with ~20 runs per pair); TRACE is the output-check mode (arch §12 item 22: TRACE on the stream path,
not at speed), so it may run below full rate (G1-4).

Since timing fix 4 a `km_skid` sits between each lane's trace / call FIFO and `km_rec` (§2.1 note).

Deadlock rules: (a) a vote engine starts a request only if the destination lane's call FIFO has space; (b) the trace
FIFO holds ≥ 1024 records and `km_rec` drains the current fragment's lane concurrently, so a long TRACE list never
blocks its own fragment; (c) the dispatcher writes a fragment only into a lane with room for all its bytes. Review
Focus 3 (`long_trace`, `long_probe` at the head of the order FIFO while every other lane is full) tests them.

### 6.5 Flags and the card limit

Decided in this order from what `km_unpack` sees (arch §10.1 / §10.2 notes of 2026-12-16):

1. **`MALFORMED` (header):** header bits [31:24] nonzero.
2. **`OVERSIZE`** (G1-2): `n > FRAG_MAX_SYM` = 16,368 symbols (8,192 B with header and padding: two maximal fragments
   per 16 KiB lane buffer). The fragment's bytes are consumed (framing advances by `n`, ruling K-11), not buffered, and
   its symbols are not examined.
3. **`MALFORMED` (symbols):** a symbol 6–15, or a second `5`, detected while the fragment is written into the buffer.

A MALFORMED or OVERSIZE fragment is dispatched as a descriptor with no symbols; the scanner emits only `FEND(flags)`; the
replay writes `END(0)` (TRACE mode: an empty list); no lookup is issued; the CALL has `taxon`, `kmer_count`,
`hit_groups` = 0 and flags = that one flag only (no `PAIRED`, no `CLASSIFIED`). The host classifies an OVERSIZE fragment
with the model, as it does for `n ≥ 2^24` (arch §10.1).

- `PROBE_OVERRUN`: from a result's `overrun` bit, OR-ed per fragment; the taxon of that lookup is 0 ("as produced").
- `PAIRED`: one `5` seen (and the fragment neither MALFORMED nor OVERSIZE).
- `ESCALATE`: tally overflow, `TAXON_ERR` or `DEPTH_ERR` (§7) → taxon 0, `CLASSIFIED` 0, other fields as defined.
- `CLASSIFIED`: the call is nonzero after the hit-group rule.

## 7. The vote (`km_vote`)

### 7.1 Inputs and fast paths
The vote is defined only for a single-rooted taxonomy whose root is node 1 (every Kraken taxonomy); the host refuses
any other (`tbprep.check_single_root`, ruling T5-m3).
In this order: MALFORMED / OVERSIZE → CALL {0, 0, 0, that flag}; a tally key ≥ `NODE_COUNT` → `TAXON_ERR`, ESCALATE
(§7.2); `overflow` → ESCALATE; `D = 0` → call 0; `D = 1` → call = that taxon (score = its count ≥ 1 is the maximum).
ESCALATE gives taxon 0, `CLASSIFIED` 0, `kmer_count` and `hit_groups` as counted (arch §10.2). Then the hit-group rule: call = 0 if `hit_groups < MIN_HIT_GROUPS`
(CSR, reset 2, arch §7, G1-9). Fast paths take 2 cycles. `PAIRED` and `PROBE_OVERRUN` pass through from the replay.

### 7.2 Scores (D ≥ 2)
For each tally taxon t_i, walk `n ← t_i, parent[n], …` until 0, and at every node compare against the D tally keys
(8 parallel 18-bit equality compares on the low `NODE_BITS`): `score_i = Σ count_k` over keys k on the path. This is
`IsAAncestorOfB(t2, t)` for every pair (walking b up while b > a lands on a iff a is on b's path, arch §2.3), including
t_i itself. Each walk stores its path (node per step, ≤ 32 nodes: main depth ≤ 31, small ≤ 14, arch §11) in a per-walk
LUTRAM `path_i[0..31]` and its depth `len_i − 1`.

Corrupt or foreign taxa (G1-3, Review Focus 4): a tally key ≥ `NODE_COUNT` (checked on the full 32-bit taxon) sets the
sticky `TAXON_ERR` and escalates the fragment without walking; a walk that has not reached 0 after 32 nodes (deeper than
`MAX_DEPTH` = 31, or a cycle) sets the sticky `DEPTH_ERR` and escalates. Neither can hang the engine; neither fires on a
database the loader accepts.

Walk scheduling: the D walks are interleaved round-robin through the parent RAM port (read latency P; *as built,
2026-12-17:* P = 4, the minimum of the fix-3 structure in §7.4, was "P ≈ 3 with the output register" before timing fixes
2 and 3); a walk issues its next read when its previous one returns. Walk cycles ≈ `max(Σ(depth_i + 1), P ·
max_i(depth_i + 1))`.

### 7.3 Max and LCA of ties
`max_score` by a 3-level compare tree over ≤ 8 scores; `tie mask` = scores equal to it. One tied taxon → call. Several:
the LCA of the tied set = the deepest node common to their paths. With `P_i(d) = path_i[len_i − 1 − d]` (node at depth d
from the root), equality across the tied set holds for every d ≤ d* and fails above (paths share a prefix from the
root), so **binary search** on d ∈ [0, min depth] with all tied LUTRAMs read in parallel gives d* in ≤ 5 steps; call =
`P_any(d*)`. This equals Kraken's fold `max_taxon = LCA(max_taxon, t)` over ties, which is order-independent (arch §7),
and `LCA(x, 0) = x` never arises (all tally keys are nonzero).

### 7.4 Cycles and memory
Cycles ≈ 2 (fast path) or `4 + walk + 3 (max) + 2·5 (LCA, only with ties)`. With main-index means (D 1.58, depth
7.3–8.3, **model**) this is ~15 cycles per fragment on average (**prediction**; arch §11's model gives 12.8 without the
LCA and with P = 1); Task 5 logs the simulated cycles per request (**sim**, arch §12 item 14(iii)). Eight engines at 15
cycles: 133.3 M fragments/s (**derived** from the prediction); at the 20.0–20.7 cycles simulated in the full chain (below),
96.6–100.0 M (**derived** from **sim**).

Parent array (`km_parent_ram`): `NODE_BITS = 18` (262,144 nodes, 4.2× main's 62,382), 18-bit entries packed 4 per
72-bit URAM word → 16,384 entries per URAM → 16 URAMs per copy; four copies, each dual-ported, serve the eight engines:
**64 URAMs** (6.7 % of 960). Loaded through the `TAX_ADDR` / `TAX_DATA` window before GO (one write reaches every copy),
from `parent.txt` in the TB. The internal taxon in the datapath stays 32 bits everywhere (cells, results, tally, TRACE,
CALL), so a corrupted cell value is reported as read; only the parent RAM index uses the low 18 bits.

*As built at the Gate 1 close (2026-12-17; rulings T12-fix2, T12-fix3, G1-11/T13-nv8):* each copy's 16 URAMs are 4
explicit banks of 4 URAMs (word address [15:14] selects the bank), so no URAM cascade is longer than 4. A read passes
a command register (address, enable; the loader's write shares port A's), the URAM read register of its bank, P − 3
pipeline registers per bank and one register after the 16:1 bank-and-entry select: total read latency P ≥ 4, km_top
uses P = 4 (`rtl/km_parent_ram.sv` header). km_top has ceil(NV / 2) = 4 copies at NV = 8. Measured cycles replace the estimate above: `tb_km_vote` at P = 4 gives a mean of 23.993 cycles per vote on the
`real` set and 48.024 on the random set (**sim**, `evidence/gate1/t5/sim_tb_km_vote.log`); in the full chain 20.0–20.7
busy cycles per vote on the 10,000-pair perf samples (**sim**, `evidence/gate1/t13/README.md`); arch §11 "Vote
engines" restates the engine count.

## 8. The probe engine (`km_probe`, one per channel)

In `clk` in Gate 1 (D1); its request comes from `km_net`, its result goes back to it (`preq_t` / `pres_t`).

- Accept a request (or a continuation, which has priority); if `local_line ≥ S_c`: finish with `overrun = 1`, taxon 0,
  without issuing the read (arch §9 PROBE_OVERRUN). Else allocate a context (64, free-list FIFO of ARIDs), issue AR:
  `araddr = BASE_c + local_line·64`, `arlen 0`, `arsize 6`, `arburst INCR`, `arid = ctx`.
- R (any order, by RID): register the 512-bit line (stage 1); 16 cells: `empty_j = (cell_j & VMASK) == 0`,
  `match_j = (cell_j & ~VMASK) == keyfield`, `hit_j = (empty_j | match_j) & (j ≥ off)` (stage 2); priority encode
  (stage 3). A hit at j: taxon = `cell_j & VMASK` (an empty cell's value is 0, so empty-before-match needs no special
  case), `cells += j − off + 1`, done. No hit: `cells += 16 − off`, continuation `{local_line + 1, off 0}`. Cell j of the
  line is `rdata[32j+31:32j]` (byte 0 of the line in `rdata[7:0]`).
- The next cell is on the **extended** index (arch §9: home + j, not reduced mod capacity), so the walk never wraps;
  Kraken's "returned to home" stop cannot occur before the slice end on any image whose OV fits, and PROBE_OVERRUN ends a
  walk on any other.
- Counters (frozen at done): `LOOKUPS[c]` per accepted lookup, `LINES[c]` per AR (= the lines of arch §10.4),
  `PROBE_OVR[c]`, a contexts-in-use high-water mark `PROBE_HWM[c]`.
- No cache and no merging of equal lookups: the multiset `(channel, home cell, cells_probed)` and `LINES[c]` must equal
  the model's (arch §10.4).
- No per-line check value (G1-7, arch §12 item 14(ii)): Gate 2 checks channels 1 and 2 by whole-table readback and by
  CALL-against-model, as `MEASUREMENT.md` states.
- The result carries `cells` (16 b, saturating) so the TB can check the multiset at the network without probing inside.
- OOC-timed alone at 4.000 ns and at 3.332 ns (300.12 MHz) by Task 12, so §1's option (b) stays open.

## 9. Verification in Verilator

Rules from the lab apply throughout (the lab's working rules, `PLAN_GATE1.md` Global Constraints): negedge drive / sample,
`if (!c) $fatal(1, …)` checks, cycle-budgeted waits, one `--Mdir obj_dir_<tb>` per TB, runs on labhost at nice 19 under
`agentctl`, TB bus tasks behind server processes (compile blow-up memory note), no `q[var].push_back` on queue arrays
(Verilator 5.020 bug). Each TB prints exactly one final line `PASS <tb> <summary>` and exits 0.

**Build system** (`tb/Makefile`, Task 1). Shared: paths, `VFLAGS`, the log header `HDR`, the `prep` target and three
recipe macros, `$(call LINT,<log>,<top>,<sources>)`, `$(call BUILD,<obj_dir>,<tb>,<sources>)` and
`$(call RUN,<log>,<binary + plusargs>,<tb>)`. Each TB brings `tb/mk/<x>.mk`, which appends its lint target to
`LINT_TARGETS` and its obj_dir to `CLEAN_DIRS`, defines its own build / run targets and writes its logs to its task's
`evidence/gate1/t<N>/` (`tb/mk/fifo.mk` is the worked example).

### 9.1 Vectors flattened for the TBs (`ref/tbprep.py`, Task 1) and stage vectors (`ref/dump_stages.py`, Task 2)

`make -C tb prep` runs `kmpy ref/tbprep.py tb/vectors/<set> tb/gen/<set>` for the five sets (git-ignored output,
hashed in each set's `MANIFEST.sha256` and logged in `evidence/gate1/t1/prep.log`):
- `cases.txt`, one line per case: `id db paired n_bytes frag_hex call_hex n_trace trace_hex… n_lookups
  (ch home cells)…` (counts and lookup fields decimal; the hex fields are the `cases.json` strings, byte 0 first);
- per database `<db>/csr.txt` (`NAME value_hex` for `C M MAH VMASK L1 L2 L3 S0 S1 S2 S3 NODE_COUNT`),
  `<db>/parent.txt` (`id parent`), `<db>/img_c<c>.txt` (`local_line_hex data512_hex`, the line as a little-endian
  number: byte 0 is bits [7:0]);
- `MANIFEST.sha256` over everything written.

Task 2's `dump_stages.py` writes, per set, `tb/gen/<set>/stages/{scan,events,hash,home,probe,tokens,tally,vote}.txt`
from the same model functions the vectors used (pinned by `model_identity`); a pytest checks that replaying the stage
files reproduces each case's `call_hex` / `trace_hex`.

### 9.2 Unit TBs
| TB | Task | DUT | Checks |
|---|---|---|---|
| `tb_km_fifo` | 1 | `km_fifo`, `km_skid` | §2.4 |
| `tb_km_hash` | 3 | `km_hash` | known answers (0, 1, 2^63, 2^64−1), 10^7 random vs SV reference, stage file |
| `tb_km_home` | 3 | `km_home` | §4.2 items 1–4, channel / local line on every vector layout + boundary lines L_c − 1, L_c |
| `tb_km_probe`, `tb_km_bfm` | 4 | `km_probe`, `km_axi_rd_bfm` | stage file; misses, multi-line probes, off = 15, a run ending exactly at a line end, PROBE_OVERRUN at `S_c` (fault image), out-of-order RID + R gaps (memory models M0–M3) |
| `tb_km_vote` | 5 | `km_vote`, `km_parent_ram` | vote stage file; 10^6 random tallies on the **full** main and small taxonomies (D 1–9, sibling and cousin ties, deepest nodes), `TAXON_ERR`, `DEPTH_ERR` |
| `tb_km_unpack` | 6 | `km_unpack`, `km_dispatch`, `km_lbuf` | framing: n = 0, 1, odd / even, 4 headers in one beat, n = 16,368 and 16,369, reserved header bits, symbol 6–15, two `5`s, `tlast` early / late, random back-pressure; order FIFO content |
| `tb_km_scan` | 7 | `km_scan` + `km_events` | stage files of all five sets; 10^5 random fragments (N density 0–10 %, mate lengths 0–40 and 100–300, `n_at_0`-style, non-base runs of 1 and 33–35, equal minimizers across an AMBIG span) |
| `tb_km_replay` | 8 | `km_tokq` + `km_replay` | token stage file with results injected in random order and latency; TRACE / END / tally / counts exact |
| `tb_km_lane` | 9 | `km_lane` × 4 + `km_net` | behavioural probes (fixed and random latency), lookup multiset, TRACE / END, vote requests |

### 9.3 Full chain (`tb_km_top`, Task 10)
- DUT `km_top` at `NL = 4` (fast compile) and `NL = 16` (as built); four sparse AXI read BFMs, each holding its
  channel's image (`img_c<c>.txt`) at `BASE_c`, random read latency 50–400 cycles, ID reordering, R gaps; CSRs from
  `csr.txt` and the parent array from `parent.txt`, through AXI-Lite.
- Each set is sent as one batch (`read_index` = position, arch §10.4) and as shuffled sub-batches; the output stream is
  back-pressured randomly; `TRACE_EN` on and off.
- Checked: every CALL / TRACE / END record exactly, in fragment order; per fragment the **multiset** of `(channel, home
  cell, cells_probed)` from a monitor on the AXI ports and the probe results; `LOOKUPS[c]` / `LINES[c]` equal to the
  multiset sums; no AR at or beyond `BASE_c + S_c·64`; unloaded-line reads = 0 (the BFM's counter).
- Directed (arch §12 item 17, Review Focus 2–5): MALFORMED (reserved header bits, symbol 6–15, two `5`s, between good
  fragments), OVERSIZE, PROBE_OVERRUN with a fault-injected layout, `long_trace`, `long_probe`, `two_batches`,
  `empty_batch`: expected records from `ref/gen_directed.py` (arch §10.2's table and the model).
- ≥ 4 seeds per set (lab rule: 4 vector sets minimum; there are five).

### 9.4 Mutation testing (Task 11)
18 mutants, each must be killed by the suite: canonical `<` → `<=` (dead by design — l odd — so it is **reported** as
equivalent, not counted), window 5 → 4, ambiguity threshold 34 → 35, REPEAT carried across MATE, `last_taxon` reset at
MATE, SKIP compare `<` → `<=`, Barrett correction removed, keyfield mask off by one bit, `cells` off by one,
continuation `off` not cleared, TRACE MATE merged, AMBIG run merged with taxon 0, tie → max instead of LCA, LCA one
level too deep, hit-groups threshold 1, T_MAX 9, END count off by one, overrun check `≥` → `>`. Task 11 adds one per
module added since: `OVERSIZE` limit off by one, order FIFO lane id off by one, CSR GO clearing `UPTIME`.

## 10. Tasks

The implementation plan is `PLAN_GATE1.md` (14 tasks in waves 0, A–F). Task 1 wrote this file, `km_pkg`, the shared
FIFOs, the TB build system and `tbprep`; Tasks 2–9 build and unit-test the blocks; Task 10 the top and the full chain;
Tasks 11–13 mutation, OOC synthesis and the throughput simulation; Task 14 closes the gate.

## 11. Resources, timing, risks

### 11.1 Resource estimate (**prediction**, before any synthesis)

| Module | ×N | LUT | FF | DSP | BRAM36 | URAM |
|---|---:|---:|---:|---:|---:|---:|
| km_lbuf | 16 | 0.3 k | 0.3 k | 0 | 4 | 0 |
| km_scan + km_events | 16 | 2.2 k | 2.5 k | 0 | 0 | 0 |
| km_hash | 32 | 0.4 k | 1.0 k | 16 | 0 | 0 |
| km_tokq + km_replay + FIFOs | 16 | 1.2 k | 1.2 k | 0 | 3 | 0 |
| **lane total** | 16 | **4.5 k** | **6.0 k** | **32** | **7** | 0 |
| km_home | 4 | 0.6 k | 0.8 k | 16 | 0 | 0 |
| km_net | 1 | 4 k | 5 k | 0 | 8 | 0 |
| km_probe | 4 | 1.5 k | 2.5 k | 0 | 0 | 0 |
| km_vote + parent RAM | 4 | 1.5 k | 1.5 k | 0 | 0 | 8 |
| unpack, dispatch, order FIFO, km_rec, CSR | 1 | 6 k | 7 k | 0 | 4 | 0 |
| **kmer engine** | | **≈ 96 k (8.2 %)** | **≈ 127 k (5.4 %)** | **≈ 576 (8.4 %)** | **≈ 124 (5.7 %)** | **32 (3.3 %)** |

VU9P totals: 1,182 k LUT, 2,364 k FF, 6,840 DSP, 2,160 BRAM36, 960 URAM. The shell (XDMA + four MIGs + SmartConnects,
the lz4 / hbm_sweep shell) comes on top; there is room for 2× the lanes if Task 13 shows the scanner binds. Task 12
replaces this table with **post-route OOC** figures. The vote row is the first plan's 4 engines and 32 URAMs; 8 engines and 64 URAMs were built (§7.4).

### 11.2 What is most likely to miss 250 MHz (in order)
1. **SLR crossings of the shared networks.** One input stream fans out to 16 lanes, lookups converge on four probes
   whose channels sit in three SLRs (ch0 SLR0, ch1–2 SLR1, ch3 SLR2 to confirm), results fan back, and `km_rec` gathers
   16 lanes. Every crossing is a valid/ready link with a `km_skid`, so it takes 2–3 register stages (Laguna) without
   changing function; pblock the lanes in four groups of four, each group with its home unit and vote engine, one
   group per channel's SLR (two in SLR1). *(Gate 2, 2026-12-21: superseded for the shell build by §13 "Shell": the
   whole engine sits in SLR0.)* Never pblock the MIG or XDMA. Multi-SLR placer noise is ±3 ns: run 3–4
   directives.
2. **`km_probe`** (512-bit compare, priority encode, 32-bit 16:1 mux, LUTRAM context read): hbm_sweep's local port met
   `ui_clk` by +0.094 ns OOC only. Pipeline it in 3–4 stages from the start; the probe rate needed is 0.32 lines per
   cycle, so latency costs nothing.
3. **Scanner compare-mux chains**: 62–63-bit compares (CARRY8 × 8) feeding a 63-bit mux, five such levels: one level
   per stage, ~1.6 ns each (**prediction**).
4. **Inferred 64-bit multipliers**: Vivado's inference may leave an adder in fabric between DSP columns; check that
   every DSP has its M and P registers (`report_utilization -cells`), else instantiate the partial products.
   *Happened, worse than foreseen (Gate 2, 2026-12-22):* timing passed and the function was wrong. The partial products are now written
   out (§4.1).
5. **Vote URAM cascade** (16 URAMs per copy): cascade latency grows; keep P a parameter and let the walk schedule
   absorb it. *Happened, and fixed (2026-12-17, ruling T12-fix3):* the inferred single 16-URAM cascade cost 7 URAM288
   hops plus a LUT into the first fabric register (−0.617 ns in km_top, `out_ooc_top_02`), and the port-B read data fed
   the next read address through km_vote (−0.259 ns, `out_ooc_top_05`). km_parent_ram now registers the command before
   the URAMs and splits each copy into 4 banks of 4 URAMs with a register after each bank (§7.4); the vote OOC run
   meets 4.000 ns at +0.399 ns (**post-route OOC**, `evidence/gate1/t5/fix3/ooc_vote_02/`).
6. **Tally CAM + add with a 2-cycle cadence** and the 4-bank event FIFO's write compaction: small, local, low risk.

### 11.3 Other risks
- R1 **The Gate 2 clock question** (§1, §12 item 1): option (a) has unmeasured converter latency, probably ~40–100 ns
  more per read → `KCTX` 96 and `TAGS` 48 (**prediction**); option (b) needs the owner's approval of two CDC FIFOs per
  channel.
  *(Gate 2, 2026-12-21: (a) chosen, §12 item 1. The added latency is still unmeasured; `INFLIGHT` ÷ `LINES`, §2.3,
  gives the mean read latency.)*
  *(Gate 2, 2026-12-24: measured, **derived** from the **silicon** counters of `t14/2026-12-23_p5_small/runs.csv`.)* Under full load (small index, 47 reads
  in flight per channel on average) a read takes 150 cycles = 0.60 µs, queueing included, and the channels deliver 96.9 % of hbm_sweep's rate. So
  `KCTX` 64 and `TAGS` 32 suffice, and `AR_STALL` is 0. The crossing's own share was not separated.
- R2 **Order-FIFO head-of-line blocking**: a fragment with a very long probe or a long TRACE list holds `km_rec`; lanes
  keep scanning and issuing until their buffers, tags and call FIFOs fill. Task 13 measures the stall fraction.
- R3 **Event bursts** from low-complexity reads (minimizer changes on every base) halve a lane's speed; correctness is
  unaffected. Task 13 runs a low-complexity sample.
- R4 **Single-end at 102.7 M reads/s** needs ~6 vote engines at 15 cycles (**derived** from the prediction) unless the
  measured cycles are lower; `NV` is a parameter (one per 2 lanes doubles URAM to 64).
  *(Gate 2, 2026-12-24: settled in simulation, `evidence/gate2/single_end/`.)* With NV 8, single-end votes take 11.25 (`hmp_mock`) and 15.24 cycles
  (`zymo_mock`) and the engines are 52–56 % busy. The engine reaches **99.76 M reads/s** on `hmp_mock` (97.1 % of 102.7 M) and **67.99 M** on
  `zymo_mock` (93.1 % of 73.0 M, bound by memory); NV 16 gains nothing (**sim**, 250 MHz assumed, host path excluded). On `hmp_mock` the ceiling is the parser:
  `km_unpack` cannot pass **100.0 M reads/s**. On the card the host feeds less: 27.1 M and 23.2 M reads/s end to end (**silicon**).
- R5 **Verilator compile time and memory** at `NL = 16` (16 copies of a big lane): build the chain TB at `NL = 4` for
  every iteration and run `NL = 16` once per task close.
- R6 Channels 1 and 2's read flips (hbm_sweep finding) are a Gate 2 matter (`dqterm` build, end-to-end checks); the RTL
  needs nothing for them beyond the counters (G1-7).
- R7 **Long reads go to the host** (G1-2): every fragment over 16,368 symbols (ONT reads) is OVERSIZE; a streaming
  path would be a rewrite of `km_unpack` / `km_lbuf`.

## 12. Questions for the owner

1. **Gate 2: how the probes meet `ui_clk`** (§1): (a) all-`clk` probes through `smc_chN`'s own clock converter, or
   (b) two narrow async FIFOs per channel with `km_probe` in `ui_clk_c`, as hbm_sweep's local ports were.
   the lab's working rules ask for the owner's go-ahead before any CDC FIFO; Gate 1 builds neither.
   **Answered** *(Gate 2, 2026-12-21)*: the owner chose (a). The whole engine stays on one clock and the SmartConnects'
   own converters cross to `ui_clk`; no CDC FIFO is added.

Settled by `PLAN_GATE1.md`'s rulings (recorded in arch §10.1 / §10.2 / §12 with dated notes; the owner may revisit
them): `OVERSIZE` and `FRAG_MAX_SYM` 16,368 (G1-2); `NODE_BITS` 18, databases over 262,144 nodes refused (G1-3);
TRACE below full rate (G1-4); scanner masks as constants, so a database with another seed or toggle mask needs a new
bitstream (G1-5).

## 13. Gate 2 shell and `km_buf`

*(Gate 2, 2026-12-21; `PLAN_GATE2.md`.)* State at this date: the RTL of `km_buf` and of `km_top`'s Gate 2 additions is
written and passes its own simulations, each against models of its neighbours (**sim**, `evidence/gate2/t3/`, `t2/`,
`t2_fix1/`); `km_buf` alone meets 4.000 ns (**post-route OOC**, WNS +0.165 ns, `t3/ooc/`). The two are not yet simulated
together, the shell with both cells has no routed build yet, and nothing has run on a card. `km_top`'s additions are in §2.2 (ports),
§2.3 (CSRs) and §2.5 (ABORT).

*State at 2026-12-24:* the two are simulated together (`t4/`, `t11/`, `t11b/`, **sim**), the shell with both cells meets 4.000 ns (build002_r_Explore, WNS
+0.021 ns, **post-route**), and it runs on the PCIe card (`CARD0`) bit-exact on all vector sets (**silicon**, `t14/2026-12-22_p3/`).
Index: `evidence/gate2/README.md`.

### 13.1 Shell

hbm_sweep's build002 shell (XDMA memory-mapped, four MIGs, DDR4 termination `dqterm`) carries two new cells on the
250 MHz `axi_aclk`: `kmer_0` (`km_top`, in SLR0) and `kbuf_0` (`km_buf`: addressed on-chip input and output rings that
turn host writes into `s_axis` and `m_axis` into host-readable memory). Register slices sit outside `km_top`. Each probe
reaches its own MIG through a register slice and one SmartConnect, whose own converter crosses to `ui_clk`. All kmer
logic is in one clock domain; the only crossings are the SmartConnect converters and the `CALIB` synchroniser.

### 13.2 `km_buf` (cell `kbuf_0`)

AXI4 slave, 256-bit, 22-bit address, INCR, no ID, responses in order: input ring 0x000000–0x1FFFFF (2 MiB, 65,536
beats), output ring 0x200000–0x2FFFFF (1 MiB, 32,768 beats). A beat's place in its ring is its count modulo the ring
size. Host writes go only to the input ring, reads only to the output ring, both in whole 32 B beats. Anything else
completes with SLVERR and sets `AXI_ERR`. Every read is answered at once, whatever the rings hold.

Registers (AXI-Lite, 4 KiB; `km_buf_pkg`'s `KB_*`):

| Offset | Name | Access | Meaning |
|---|---|---|---|
| 0x000 | `KB_ID` | RO | `0x4B420001` |
| 0x004 | `KB_CAPS` | RO | [7:0] = 16 (log2 input beats), [15:8] = 15 (log2 output beats), [23:16] = 4 (batch queue depth) |
| 0x008 | `KB_CTRL` | RW | [0] `LOOPBACK`: input ring streams straight to the output ring; a change is refused (`CTRL_ERR`) unless both rings and the batch queue are empty; a flush clears it |
| 0x00C | `KB_STATUS` | RO | [0] `FLUSHING`, [1] `IN_ACTIVE` (a batch count is active: its beats are not all streamed), [2] `IN_EMPTY`, [3] `OUT_EMPTY`; sticky: [8] `DB_ERR`, [9] `BATCH_ERR`, [10] `AXI_ERR`, [11] `WR_LAG`, [12] `CTRL_ERR` |
| 0x010 | `KB_IN_HEAD` | RW | doorbell: total beats handed over (free-running, mod 2^32). Refused with `DB_ERR` if it moves back or passes `IN_TAIL` + 65,536 |
| 0x014 | `KB_IN_TAIL` | RO | beats taken by the stream; their space may be rewritten |
| 0x018 | `KB_IN_WR` | RO | beats written into the input ring; a doorbell beyond it sets `WR_LAG` |
| 0x01C | `KB_BATCH_BEATS` | WO | queues one batch's beat count; `tlast` goes on its last beat. 0, or a push into a full queue, is refused with `BATCH_ERR` |
| 0x020 | `KB_BATCHES` | RO | [15:0] batches fully streamed, [18:16] queue occupancy |
| 0x030 | `KB_OUT_HEAD` | RO | output beats written; a beat is counted only once a read can return it |
| 0x034 | `KB_OUT_TAIL` | RW | output beats the host has consumed. Refused with `DB_ERR` if it moves back or passes `OUT_HEAD` |
| 0x038 | `KB_LAST_HEAD` | RO | `OUT_HEAD` just after the most recent `tlast` beat |
| 0x03C | `KB_LAST_INFO` | RO | [5:0] valid bytes of that beat |
| 0x040 | `KB_TLASTS` | RO | `tlast` beats received |

**Input streaming:** `km_buf` streams an input beat only while a batch count is active; with none queued, the beats
below `IN_HEAD` wait in the ring. A batch starts on a beat boundary; its count is ceil(bytes / 32).

A full output ring drops `i_tready` (the engine's output into `km_buf`) and never stalls the AXI slave; during
`FLUSHING` `i_tready` stays 1 throughout, whatever the ring holds.

**Flush:** when `eng_aborting` rises, `km_buf` finishes any offered beat, stops streaming, and drops engine output. It
leaves `FLUSHING` once `eng_aborting` is 0 and no output beat has come for 16 cycles; all pointers, counts, the batch
queue, sticky bits and `KB_CTRL.LOOPBACK` are then 0. Host writes into the ring are always accepted.

**Register writes during `FLUSHING` are lost, with an OKAY response** and without a sticky bit (the flush would clear it).
This holds for every writable register, and for a write that is under way when the flush starts or ends: it is dropped
whole, or judged whole against the zeroed pointers. A count or doorbell lost this way leaves the batch waiting for input
for ever, and any engine output that arrives keeps `FLUSHING` at 1 for 16 more cycles. So the host writes no `km_buf`
register before it has read `FLUSHING` = 0; `BUSY` = 0 alone is not enough.

**What `WR_LAG` cannot see:** `KB_IN_WR` counts beats, not places. If n beats are written twice, `KB_IN_WR` stays n ahead until
the next flush, and a doorbell up to n beats early is not flagged. The same holds while a later chunk is written
before an earlier one's doorbell. So the host never rewrites a chunk without a recovery, and at the end of each batch,
with no `pwrite` in flight and every written beat handed over, it must require `KB_IN_WR` = `KB_IN_HEAD` exactly; any
difference is an error, an excess too.

**Choices of the implementation** (Task 3; accepted in its review, 2026-12-21):

- A batch keeps its queue entry until its last beat is taken, so the four entries include the active batch, and
  `KB_BATCHES` [18:16] counts it. The rule "beats stream only while a count is active" holds in `LOOPBACK` too.
- The 16 idle cycles that end a flush are counted only after `eng_aborting` has fallen: a closing beat may still be in the
  slices then, and would otherwise land in the next session's ring.
- `WR_LAG` only flags; the doorbell is accepted.
- A write of `KB_CTRL` with the value it already has is not a change and is never refused.
- An AXI-Lite write with a partial strobe is ignored and answered SLVERR. Every other AXI-Lite access is OKAY: a write to a
  read-only or unlisted offset is ignored, a read of an unlisted or write-only offset returns `0xDEADC0DE`.
- In a write burst with a bad beat the good beats land and count; the burst's one response is SLVERR. The region is
  checked per beat. `WLAST` ends a write burst; `AWLEN` is not compared with it.
- `o_tkeep` is always all ones (§2.5: byte positions come from the framing).
- Credits: at most 8 write bursts whose B the host has not taken, 16 read beats and 16 stream beats read ahead. At a limit only
  that channel waits, and only for its own consumer (`BREADY`, `RREADY`, `o_tready`), in a flush as at any other time.

**Latency budget:** `eng_aborting` reaches `km_buf` within 4 cycles, and each stream slice adds ≤ 8.

### 13.3 Address map

- XDMA `M_AXI`: DDR4 channel c at c × 4 GiB; `kbuf_0` at `0x4_0000_0000` (4 MiB).
- `M_AXI_LITE`: `kmer_0` at 0x00000 (64 KiB), `kbuf_0` at 0x10000 (4 KiB).
- `m<c>`: channel c at 0 (4 GiB); `BASE_c` = 0.

### 13.4 Host protocol and recovery

**Start of session:** check `CALIB` = 0xF and `KB_ID`, run "Recovery" below, then write the configuration.

**Rings:** a transfer's DMA address is the ring's base (§13.3: input `0x4_0000_0000`, output `0x4_0020_0000`) +
(beat count mod ring size in beats) × 32, and a transfer is split at the ring's end. Free input space, in beats, is
65,536 − (`IN_HEAD` − `IN_TAIL`) mod 2^32. The batch queue holds 4 counts. The output bytes are §2.5's record stream.

**Per batch:** wait for `BUSY` = 0 and read the counters of the previous batch; write `N_FRAGS`, `CTRL`; GO.
`KB_BATCH_BEATS` and input chunks may be sent before that GO, in either order, but beats stream only once the count is
active (§13.2): the count of a batch longer than the ring (65,536 beats) must be pushed before the ring fills with
it, or the host stalls. Input: `pwrite` a chunk, then `KB_IN_HEAD`. Output: poll `KB_OUT_HEAD`, `pread`, then
`KB_OUT_TAIL`.

**Batch complete,** in this order: read `DONE` = 1; then wait until `KB_TLASTS` equals the number of non-empty batches
GO'ed since the last flush (mod 2^32); then drain until `OUT_TAIL` = `KB_LAST_HEAD`. (`KB_LAST_HEAD` alone can still be
the previous batch's, and `DONE` is set at `km_top`'s output, before the beat is in the ring.) A batch with
`N_FRAGS` = 0 has no output and no `tlast`.
The host keeps draining the output ring during both waits: with a full output ring the engine stops, so neither `DONE` nor
the `tlast` would ever arrive.

**Recovery** (after each `ABORT` discard one `STATUS` read before polling, §2.5 erratum)**:** `ABORT`; poll `BUSY` = 0 (1 s) (read `ABORT_TAIL` here if it is needed, because the second `ABORT`
clears it); wait for every `pwrite` / `pread` to return; `ABORT` again; poll
`BUSY` = 0 and `FLUSHING` = 0; check `IN_HEAD` = `IN_WR` = `OUT_HEAD` = 0. If `BUSY` or `FLUSHING` does not fall, or
the pointer check fails, stop and report: only reprogramming recovers.

### 13.5 Ring sizes (**derived**)

The engine takes 5.58 GB/s at 49.79 M `hmp` pairs/s × 112 B, so a 512 KiB chunk lasts 94 µs and the ring of four chunks
lasts 376 µs. That covers one `pwrite` in flight (about 90 µs at 5.8 GB/s) plus some 280 µs of call, poll and scheduling
delay. Output at 0.80 GB/s fills 1 MiB in 1.3 ms. The call overhead is unmeasured: `PLAN_GATE2.md` Task 15 measures it.

*(Gate 2, 2026-12-24)* Task 15's link test (`t15/2026-12-22_p2r/`, **silicon, bring-up**, one call at a time, load average about 35, not for quoting as a rate): a
512 KiB `pwrite` took 231 µs (median) and a `pread` of 256 KiB 191 µs; both ways at once, 512 KiB each, 344 µs and 536 µs; against the 90 µs assumed above. So the ring's
376 µs cover a call with much less slack than derived here, and on the main index the engine does run out of input (`docs/arch.md` §11).
