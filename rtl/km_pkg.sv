// SPDX-License-Identifier: Apache-2.0
// km_pkg: every parameter, width, encoding and link struct the kmer engine's modules share.
// Spec: cores/kmer/docs/rtl.md §2 (modules, links §2.2, CSR map §2.3), §5-§7 (encodings); the contract it serves is
// cores/kmer/docs/arch.md §3-§10. After Gate 1 Task 1 only the controller edits this file (ruling G1-13): a task that
// needs a new shared type asks for it and uses a task-local localparam meanwhile.
//
// Packed-struct convention: the first member is the most significant. Members are read and written by name; where a
// struct is also a bit layout of the contract (call_rec_t, trace_rec_t) the layout is arch.md §10.2 / §10.3 exactly.

`default_nettype none

package km_pkg;

    // A package's parameters are used by the modules that import it, each a few of them: without this every -Wall
    // lint of an importing module would list every parameter it does not use. Nothing else is waived.
    // verilator lint_off UNUSEDPARAM

    // ------------------------------------------------------------------------------------------------ build sizes
    // (rtl.md §0; ruling G1-11: Task 13 may change NL NV TAGS KCTX, which re-runs Tasks 10-12)
    localparam int NL       = 16;     // lanes
    localparam int W        = 4;      // symbols scanned per lane per cycle
    localparam int NH_LANE  = 2;      // km_hash instances per lane
    localparam int TAGS     = 32;     // lookups in flight per lane (tag ring)
    localparam int NHOME    = 4;      // km_home units (one per NL/NHOME lanes)
    localparam int NV       = 8;      // km_vote engines (one per NL/NV lanes); 8 since 2026-12-17 (ruling G1-11/T13-nv8: at P = 4 four engines bind hmp at 86 % of arch §11)
    localparam int KCTX     = 64;     // probe contexts per channel (= ARIDs)
    localparam int NCH      = 4;      // DDR4 channels / km_probe instances
    localparam int NODE_BITS = 18;    // parent-array index width: 262,144 nodes (ruling G1-3)
    localparam int FRAG_MAX_SYM = 16368;  // longest fragment the card buffers; n > it -> OVERSIZE (ruling G1-2)
    localparam int LBUF_DESC_DEPTH = 32;  // descriptor FIFO depth; km_dispatch and km_lbuf must both use it (Task 6)

    localparam int LANE_W   = $clog2(NL);      // 4
    localparam int TAG_W    = $clog2(TAGS);    // 5
    localparam int CTX_W    = $clog2(KCTX);    // 6
    localparam int CH_W     = $clog2(NCH);     // 2
    localparam int RT_W     = LANE_W + TAG_W;  // probe request tag {lane, tag}: 9

    // ------------------------------------------------------------------------------------ scanner (ruling G1-5)
    // Constants, not CSRs: K2Db refuses a database with any other k, l, seed or toggle mask (arch.md §2.4).
    localparam int K = 35;
    localparam int L = 31;
    localparam logic [63:0] SEED     = 64'h3ffffffff3333333;   // spaced-seed mask, ANDed into the canonical l-mer
    localparam logic [61:0] TOGGLE62 = 62'h237e28c4271b5a2d;   // toggle mask cut to 2l bits (arch.md §3 item 4)
    localparam int MM_W  = 2 * L;     // 62: a minimizer
    localparam int AMB_RUN = K - 1;   // 34: an item is AMBIG iff a non-base lies among its last K-1 bases (§3.7)

    // ---------------------------------------------------------------------------------------- hash and table
    localparam logic [63:0] FMIX_C1 = 64'hff51afd7ed558ccd;     // MurmurHash3 fmix64 (arch.md §4.1)
    localparam logic [63:0] FMIX_C2 = 64'hc4ceb9fe1a85ec53;
    localparam int HC_W     = 64;
    localparam int CELL_W   = 32;     // a table cell (arch.md §4.2)
    localparam int CELLS_PER_LINE = 16;
    localparam int LINE_W   = 28;     // global line index r[31:4] (rtl.md §4.2)
    localparam int LLINE_W  = 26;     // channel-local line (2^26 lines = 4 GiB, arch.md §9)
    localparam int SLICE_W  = 27;     // slice line count S_c (up to 2^26 inclusive)
    localparam int OFF_W    = 4;      // cell offset in a line
    localparam int ADDR_W   = 34;     // AXI byte address of a probe read
    localparam int CELLS_W  = 16;     // cells_probed in a result (saturating, TB / debug)

    // -------------------------------------------------------------------------------------- record contract
    localparam int TAXON_W  = 32;     // internal taxon everywhere in the datapath (arch.md §10.2)
    localparam int CNT_W    = 24;     // kmer_count, hit_groups, run_length, symbol count n, k-mer position
    localparam int T_MAX    = 8;      // tally entries; more distinct taxa -> ESCALATE (arch.md §7)
    localparam int D_W      = 4;      // tally occupancy 0..8
    localparam int MAX_DEPTH = 31;    // deepest path the vote walks; deeper -> DEPTH_ERR + ESCALATE (G1-3)
    localparam logic [CNT_W-1:0] MIN_HIT_GROUPS_RST = 24'd2;  // CSR reset value (ruling G1-9, arch.md §7)

    // CALL flag bit indices (arch.md §10.2; OVERSIZE added by ruling G1-2, arch.md §10.2 note of 2026-12-16)
    localparam int FLAG_CLASSIFIED    = 0;
    localparam int FLAG_ESCALATE      = 1;
    localparam int FLAG_PROBE_OVERRUN = 2;
    localparam int FLAG_PAIRED        = 3;
    localparam int FLAG_MALFORMED     = 4;
    localparam int FLAG_OVERSIZE      = 5;

    // TRACE / END record kinds (arch.md §10.3), the record's bits [63:56]
    typedef enum logic [7:0] {
        RK_TAXON = 8'd0,
        RK_AMBIG = 8'd1,
        RK_MATE  = 8'd2,
        RK_END   = 8'd3
    } rec_kind_e;

    // input symbols (arch.md §10.1): 0-3 ACGT, 4 other, 5 mate boundary, 6-15 reserved (MALFORMED)
    localparam logic [3:0] SYM_OTHER = 4'd4;
    localparam logic [3:0] SYM_MATE  = 4'd5;

    // event kinds (rtl.md §5.3)
    typedef enum logic [2:0] {
        EV_GROUP = 3'd0,      // a non-ambiguous, non-repeat item: carries its minimizer
        EV_REP   = 3'd1,      // first non-ambiguous item after an AMBIG span whose minimizer repeats last_mm
        EV_AMBIG = 3'd2,      // first ambiguous item of a span
        EV_MATE  = 3'd3,      // the mate border (not an item)
        EV_FEND  = 3'd4       // fragment end: pos = kmer_count, carries the fragment flags
    } ev_kind_e;

    // token kinds (rtl.md §6.1)
    typedef enum logic [2:0] {
        TK_LOOKUP = 3'd0,     // a looked-up group: len items, result by tag
        TK_ZERO   = 3'd1,     // merged SKIP groups: len items of taxon 0
        TK_REP    = 3'd2,     // len items of last_taxon
        TK_AMBIG  = 3'd3,     // len ambiguous items
        TK_MATE   = 3'd4,     // the mate border (len 0)
        TK_FEND   = 3'd5      // fragment end (len 0), carries the fragment flags
    } tok_kind_e;

    // ----------------------------------------------------------------------------------- buffers (rtl.md §2.1)
    localparam int LBUF_BYTES     = 16384;   // per-lane fragment buffer: two maximal fragments (G1-2)
    localparam int ORDER_DEPTH    = 1024;    // order FIFO (lane id per dispatched fragment)
    localparam int TOKQ_DEPTH     = 512;     // per-lane token FIFO
    localparam int ISSUE_DEPTH    = 16;      // per-lane lookup issue FIFO
    localparam int TRACE_DEPTH    = 1024;    // per-lane trace FIFO (64-bit records)
    localparam int CALL_DEPTH     = 32;      // per-lane call FIFO (CALL bits [127:32])

    // ------------------------------------------------------------------------------- streams (ruling G1-10)
    localparam int AXIS_W    = 256;
    localparam int AXIS_KW   = AXIS_W / 8;
    localparam int AXI_DW    = 512;          // probe read data: one 64 B line per beat
    localparam int AXIL_AW   = 16;
    localparam int AXIL_DW   = 32;

    // ================================================================================ link structs (rtl.md §2.2)

    // fragment flags known before the scan (km_unpack); paired is bit 0
    typedef struct packed {
        logic malformed;      // reserved header bits, a symbol 6-15, or a second 5 (arch.md §10.1)
        logic oversize;       // n > FRAG_MAX_SYM (G1-2): symbols consumed, not buffered
        logic paired;         // exactly one 5 seen
    } frag_flags_t;

    // fragment descriptor, km_unpack -> km_dispatch -> km_lbuf -> km_scan: {n, malformed, oversize, paired}
    typedef struct packed {
        logic [CNT_W-1:0] n;  // symbol count from header bits [23:0]
        frag_flags_t      fl;
    } frag_desc_t;

    // AXIS beat (input records stream and output record stream; G1-10)
    typedef struct packed {
        logic [AXIS_W-1:0]  tdata;   // byte 0 in [7:0]
        logic [AXIS_KW-1:0] tkeep;
        logic               tlast;   // last beat of the batch
    } axis_beat_t;

    // km_unpack -> km_dispatch: a 256-bit word of one fragment's symbol bytes
    typedef struct packed {
        logic [AXIS_W-1:0] word;
        logic [4:0]        first_byte;   // first byte of this word that holds the fragment's symbols
        logic [4:0]        last_byte;    // last such byte
        logic              frag_start;
        logic              frag_end;
        frag_desc_t        desc;
    } unpack_word_t;

    // km_lbuf -> km_scan, one beat per cycle. sym[0 .. nvalid-1] are the next symbols of the fragment, in order
    // (each 0-4). A mate boundary is a beat of its own: mate_bdry = 1, nvalid = 0. frag_end marks the fragment's
    // last beat (it may carry 0-4 symbols, or be the boundary beat). A fragment with no symbols to scan (n = 0,
    // MALFORMED, OVERSIZE) is one beat, nvalid = 0, frag_end = 1. desc is constant over the fragment's beats.
    typedef struct packed {
        logic [W-1:0][3:0] sym;
        logic [2:0]        nvalid;
        logic              mate_bdry;
        logic              frag_end;
        frag_desc_t        desc;
    } sym_beat_t;

    // km_scan -> km_events, per beat: position i < W carries a k-mer item when item[i]
    typedef struct packed {
        logic [W-1:0]            item;      // a k-mer ends at this symbol
        logic [W-1:0]            amb;       // that item is ambiguous
        logic [W-1:0][MM_W-1:0]  mm;        // its minimizer (masked canonical, toggle undone) when !amb
        logic                    mate_bdry;
        logic                    frag_end;
        frag_desc_t              desc;
    } scan_out_t;

    // event FIFO entry (km_events -> km_hash -> km_tokq). pos = index of the item in the fragment, items of both
    // mates counted, the border not (EV_MATE carries the pos of the next item; EV_FEND carries kmer_count).
    typedef struct packed {
        ev_kind_e          kind;
        logic [CNT_W-1:0]  pos;
        logic [MM_W-1:0]   mm;     // EV_GROUP only
        frag_flags_t       fl;     // EV_FEND only
    } event_t;

    // km_hash -> km_tokq
    typedef struct packed {
        event_t            ev;
        logic [HC_W-1:0]   hc;     // fmix64({2'b0, mm}); EV_GROUP only
    } hevent_t;

    // token FIFO entry (km_tokq -> km_replay). aux = tag (TK_LOOKUP) or {.., fl} (TK_FEND, frag_flags_t in [2:0])
    localparam int TOK_AUX_W = (TAG_W > 3) ? TAG_W : 3;
    typedef struct packed {
        tok_kind_e             kind;
        logic [CNT_W-1:0]      len;
        logic [TOK_AUX_W-1:0]  aux;
    } token_t;

    // lane lookup issue -> km_home (the lane is implied by the port)
    typedef struct packed {
        logic [HC_W-1:0]  hc;
        logic [TAG_W-1:0] tag;
    } issue_t;

    // the tag a probe request carries and its result returns
    typedef struct packed {
        logic [LANE_W-1:0] lane;
        logic [TAG_W-1:0]  tag;
    } ptag_t;

    // km_home -> km_net -> km_probe. Home cell = (L_ch + local_line) * 16 + off (L_0 = 0).
    typedef struct packed {
        logic [CH_W-1:0]    ch;          // routing only
        logic [LLINE_W-1:0] local_line;
        logic [OFF_W-1:0]   off;
        logic [31:0]        keyfield;    // hc[63:32] & ~VMASK (rtl.md §4.2, D7)
        ptag_t              rt;
    } preq_t;

    // km_probe -> km_net
    typedef struct packed {
        ptag_t              rt;
        logic [TAXON_W-1:0] taxon;       // 0 = miss (or overrun)
        logic [CELLS_W-1:0] cells;       // cells probed, saturating (TB / debug)
        logic               overrun;     // the probe reached S_c (arch.md §9 PROBE_OVERRUN)
    } pres_t;

    // km_net -> lane result return (always accepted by the lane)
    typedef struct packed {
        logic [TAG_W-1:0]   tag;
        logic [TAXON_W-1:0] taxon;
        logic               overrun;
    } lret_t;

    // a tally entry (taxon, k-mer count)
    typedef struct packed {
        logic [TAXON_W-1:0] taxon;
        logic [CNT_W-1:0]   count;
    } tally_ent_t;

    // per-fragment flags the replay hands the vote
    typedef struct packed {
        logic paired;
        logic overrun;
        logic malformed;
        logic oversize;
    } lane_flags_t;

    // km_replay -> km_vote. tally[0 .. d-1] valid, in first-seen order.
    typedef struct packed {
        tally_ent_t [T_MAX-1:0] tally;
        logic [D_W-1:0]         d;
        logic                   overflow;    // a 9th distinct taxon was seen: ESCALATE
        logic [CNT_W-1:0]       kmer_count;
        logic [CNT_W-1:0]       hit_groups;
        lane_flags_t            fl;
    } vote_req_t;

    // km_vote -> lane call FIFO: CALL bits [127:32] (arch.md §10.2), read_index inserted by km_rec
    typedef struct packed {
        logic [15:0]        flags;
        logic [CNT_W-1:0]   hit_groups;
        logic [CNT_W-1:0]   kmer_count;
        logic [TAXON_W-1:0] taxon;
    } call_body_t;

    // the 128-bit CALL record, bit for bit arch.md §10.2
    typedef struct packed {
        call_body_t  body;
        logic [31:0] read_index;
    } call_rec_t;

    // the 64-bit TRACE / END record, bit for bit arch.md §10.3
    typedef struct packed {
        rec_kind_e          kind;
        logic [CNT_W-1:0]   run;          // run length; END: number of TRACE records before it
        logic [TAXON_W-1:0] taxon;        // taxon run only, else 0
    } trace_rec_t;

    // engine configuration from km_csr (rtl.md §2.3), static while BUSY
    typedef struct packed {
        logic [31:0]          n_frags;
        logic                 trace_en;
        logic [CNT_W-1:0]     min_hit_groups;
        logic [NODE_BITS:0]   node_count;
        logic [31:0]          c;           // capacity
        logic [63:0]          m;           // floor((2^64 - 1) / C)
        logic [63:0]          mah;         // minimum acceptable hash
        logic [31:0]          vmask;       // 2^value_bits - 1
        logic [2:0][LINE_W-1:0]      first_line;   // [0] = L1, [1] = L2, [2] = L3 (L0 = 0)
        logic [NCH-1:0][SLICE_W-1:0] slice_lines;  // S0..S3
        logic [NCH-1:0][ADDR_W-1:0]  base; // byte address of local line 0, 64 B aligned
    } km_cfg_t;

    // ================================================================================ CSR map (rtl.md §2.3)
    // AXI4-Lite, 32-bit data, 16-bit byte address. 64-bit registers are LO at the offset, HI at offset + 4.
    localparam logic [31:0] KM_MAGIC       = 32'h4B4D_0001;   // "KM", format 1 (hbm_sweep: "HS" 0x4853_0001)
    // shell registers (csr_opus offsets; GO never clears them)
    localparam logic [15:0] CSR_MAGIC      = 16'h0000;
    localparam logic [15:0] CSR_VERSION    = 16'h0004;
    localparam logic [15:0] CSR_SCRATCH    = 16'h0008;
    localparam logic [15:0] CSR_CALIB      = 16'h000C;   // RO [3:0]: DDR4 calibration of channels 3..0 (Gate 2)
    localparam logic [15:0] CSR_UPTIME     = 16'h0010;   // 64
    localparam logic [15:0] CSR_GO         = 16'h0020;
    localparam logic [15:0] CSR_T_GO       = 16'h0024;   // 64
    localparam logic [15:0] CSR_GO_COUNT   = 16'h002C;
    localparam logic [15:0] CSR_ABORT      = 16'h0030;   // WO, any write, also while BUSY: soft reset (rtl.md §2.5)
    // engine configuration
    localparam logic [15:0] CSR_N_FRAGS    = 16'h0100;
    localparam logic [15:0] CSR_CTRL       = 16'h0104;   // bit 0 TRACE_EN
    localparam logic [15:0] CSR_MIN_HIT_GROUPS = 16'h0108;
    localparam logic [15:0] CSR_NODE_COUNT = 16'h010C;
    localparam logic [15:0] CSR_C          = 16'h0110;
    localparam logic [15:0] CSR_VMASK      = 16'h0114;
    localparam logic [15:0] CSR_M          = 16'h0118;   // 64
    localparam logic [15:0] CSR_MAH        = 16'h0120;   // 64
    localparam logic [15:0] CSR_L1         = 16'h0128;
    localparam logic [15:0] CSR_L2         = 16'h012C;
    localparam logic [15:0] CSR_L3         = 16'h0130;
    localparam logic [15:0] CSR_S0         = 16'h0140;   // S_c at CSR_S0 + 4c
    localparam logic [15:0] CSR_BASE0      = 16'h0150;   // 64 each; BASE_c at CSR_BASE0 + 8c
    localparam logic [15:0] CSR_TAX_ADDR   = 16'h0180;
    localparam logic [15:0] CSR_TAX_DATA   = 16'h0184;
    // status (sticky bits cleared by GO)
    localparam logic [15:0] CSR_STATUS     = 16'h0200;
    localparam int ST_BUSY = 0, ST_DONE = 1, ST_FRAMING_ERR = 2, ST_TAXON_ERR = 3, ST_DEPTH_ERR = 4, ST_BUSY_ERR = 5;
    localparam int ST_READ_ERR = 6;   // a probe read beat with RRESP[1] (SLVERR / DECERR) (ruling T4-rresp)
    localparam int ST_CFG_ERR  = 7;   // a configuration write refused (NODE_COUNT > 2^18, S_c > 2^26)
    localparam int ST_AB_ST = 8;      // [9:8] abort state: 0 idle, 1 closing AR, 2 in reset, 3 tail / drain (Gate 2)
    localparam int ST_ABORT_TAIL = 10;   // the last ABORT sent the synthetic closing beat (Gate 2)
    localparam int ST_CALIB_ERR  = 11;   // a GO was refused because CALIB != 0xF (Gate 2)
    // counters (cleared by GO; frozen at done)
    localparam logic [15:0] CSR_ENG_CYC    = 16'h0300;   // 64
    localparam logic [15:0] CSR_FRAGS_IN   = 16'h0308;
    localparam logic [15:0] CSR_CALLS_OUT  = 16'h030C;
    localparam logic [15:0] CSR_BASES      = 16'h0310;   // 64
    localparam logic [15:0] CSR_IN_STARVE  = 16'h0318;   // 64
    localparam logic [15:0] CSR_OUT_STALL  = 16'h0320;   // 64
    localparam logic [15:0] CSR_OVERRUN    = 16'h0328;
    localparam logic [15:0] CSR_MALFORMED  = 16'h032C;
    localparam logic [15:0] CSR_OVERSIZE   = 16'h0330;
    localparam logic [15:0] CSR_LOOKUPS0   = 16'h0340;   // 64 each; LOOKUPS[c] at CSR_LOOKUPS0 + 8c
    localparam logic [15:0] CSR_LINES0     = 16'h0360;   // 64 each; LINES[c] at CSR_LINES0 + 8c
    localparam logic [15:0] CSR_PROBE_OVR0 = 16'h0380;   // 32 each; per-channel probe overruns at + 4c
    localparam logic [15:0] CSR_PROBE_HWM0 = 16'h0390;   // 32 each; per-channel contexts-in-use high water at + 4c
    localparam logic [15:0] CSR_AR_STALL0  = 16'h03A0;   // 64 each; ARVALID && !ARREADY cycles at + 8c (Gate 2)
    localparam logic [15:0] CSR_INFLIGHT0  = 16'h03C0;   // 64 each; sum of outstanding reads at + 8c (Gate 2)
    localparam logic [31:0] CSR_UNMAPPED   = 32'hDEADC0DE;
    // tdata[63:0] of the closing beat an ABORT sends (bytes "ABRT", kind 0xFF: never a record) (Gate 2, rtl.md §2.5)
    localparam logic [63:0] KM_ABORT_TAIL  = 64'hFF00_0000_5452_4241;

    // verilator lint_on UNUSEDPARAM

endpackage

`default_nettype wire
