// SPDX-License-Identifier: Apache-2.0
// km_probe: the per-channel lookup engine (docs/rtl.md §8; arch.md §5, §9). One per DDR4 channel, in `clk` (G1-1).
//
// A request {local_line, off, keyfield, tag} walks the channel's slice from cell `off` of local line `local_line` on
// the EXTENDED index (arch.md §9: line + 1, cell 0, never wrapped) and returns the value of the first cell that is
// empty ((cell & VMASK) == 0) or whose key matches ((cell & ~VMASK) == keyfield), as `taxon` (0 for an empty cell),
// with `cells` = cells read, the terminating one included (saturating at 2^16 - 1). A request or continuation whose
// local line is >= S (the slice line count) finishes with overrun = 1, taxon 0, and no read is issued (arch.md §9
// PROBE_OVERRUN): `cells` is then the cells read before it. keyfield is used as given (km_home masks it, rtl.md D7).
//
// Structure (every request holds one of NCTX contexts from acceptance until its result is taken; the context number
// is the AXI ID of all of its reads):
//   I0  select: a continuation (priority) or a new request (needs a free context: never-used ones first, then the
//       free-list FIFO); computes line >= S.
//   I1  register; either an AR (BASE + line * 64, ARLEN 0, ARSIZE 6, INCR, ARID = context) into a 2-deep AR FIFO,
//       writing the context RAM {tag, keyfield, line, off, cells}, or an overrun result into the overrun FIFO.
//   R   RREADY is always 1. P1 registers the beat; P2 reads the context RAM by RID; P3 the 16 empty / match / j >= off
//       tests; P4 the priority encode (first hit, one-hot and index); P5 the taxon mux and cells + (j - off + 1) or
//       + (16 - off). P5 pushes a result (hit) into the result FIFO or a continuation {line + 1, off 0} into the
//       continuation FIFO.
//   OUT result FIFO and overrun FIFO, round-robin; at the result handshake the context goes to the free list.
// Every FIFO is NCTX deep (rounded up to a power of two) and each context is in at most one place, so no FIFO can
// be full when pushed: R is never back-pressured and the only stall is a full AR FIFO.
//
// Counters (cleared by `clr`, else free-running; km_csr freezes them at done): `lookups` = requests accepted;
// `lines` = AR handshakes (= lines read, arch.md §10.4); `overruns` = lookups finished with overrun; `hwm_inflight`
// = the high-water mark of contexts in use (accepted, result not yet taken), 0 .. NCTX. `rresp_err` (sticky, cleared by
// `clr`) = an R beat came back with RRESP[1] = 1; that lookup still completes with the data as read.
// The result payload is held while res_valid && !res_ready (the selection between the two FIFOs is a flop then).

`default_nettype none

module km_probe
    import km_pkg::*;
#(
    parameter int RT   = RT_W,       // request tag width ({lane, tag} = 9 in km_net)
    parameter int NCTX = KCTX        // contexts = AXI IDs in use
) (
    input  wire                      clk,
    input  wire                      rst_n,
    // layout CSRs (static while busy)
    input  wire  [ADDR_W-1:0]        cfg_base,      // BASE_c: byte address of local line 0
    input  wire  [SLICE_W-1:0]       cfg_s,         // S_c: slice line count, overlap included (<= 2^26)
    input  wire  [31:0]              cfg_vmask,     // VMASK: the value field of a cell
    input  wire                      clr,           // clear the counters
    // request (from km_net)
    input  wire                      req_valid,
    output logic                     req_ready,
    input  wire  [LLINE_W-1:0]       req_local_line,
    input  wire  [OFF_W-1:0]         req_off,
    input  wire  [31:0]              req_keyfield,
    input  wire  [RT-1:0]            req_tag,
    // result (to km_net), in any order
    output logic                     res_valid,
    input  wire                      res_ready,
    output logic [RT-1:0]            res_tag,
    output logic [TAXON_W-1:0]       res_taxon,
    output logic [CELLS_W-1:0]       res_cells,
    output logic                     res_overrun,
    // AXI4 read master (AR / R only)
    output logic [ADDR_W-1:0]        m_araddr,
    output logic [7:0]               m_arlen,
    output logic [2:0]               m_arsize,
    output logic [1:0]               m_arburst,
    output logic [$clog2(NCTX)-1:0]  m_arid,
    output logic                     m_arvalid,
    input  wire                      m_arready,
    input  wire  [$clog2(NCTX)-1:0]  m_rid,
    input  wire  [AXI_DW-1:0]        m_rdata,
    // RRESP[1] (SLVERR / DECERR) sets the sticky rresp_err; the lookup completes with the data as read (ruling
    // T4-rresp). RRESP[0] (EXOKAY) and RLAST are not interpreted: every read is one beat.
    // verilator lint_off UNUSEDSIGNAL
    input  wire  [1:0]               m_rresp,
    input  wire                      m_rlast,
    // verilator lint_on UNUSEDSIGNAL
    input  wire                      m_rvalid,
    output logic                     m_rready,
    // counters
    output logic [63:0]              lookups,
    output logic [63:0]              lines,
    output logic [31:0]              overruns,
    output logic [6:0]               hwm_inflight,
    output logic                     rresp_err      // sticky: an R beat with RRESP[1] = 1 since reset / clr
);
    localparam int CW = $clog2(NCTX);
    localparam int QD = 1 << CW;                      // FIFO depth: NCTX rounded up to a power of two

    if (NCTX < 2 || NCTX > 127) begin : g_bad_nctx
        $error("km_probe: NCTX must be 2..127 (hwm_inflight is 7 bits)");
    end

    // ------------------------------------------------------------------------------------------------ records
    typedef struct packed {                           // the context RAM
        logic [RT-1:0]      tag;
        logic [31:0]        key;
        logic [LLINE_W-1:0] line;
        logic [OFF_W-1:0]   off;
        logic [CELLS_W-1:0] cells;                    // cells read before this line
    } ctx_t;
    typedef struct packed {                           // a continuation: off is 0
        logic [CW-1:0]      ctx;
        logic [RT-1:0]      tag;
        logic [31:0]        key;
        logic [SLICE_W-1:0] line;                     // up to 2^26: 27 bits
        logic [CELLS_W-1:0] cells;
    } cont_t;
    typedef struct packed {                           // a finished lookup
        logic [CW-1:0]      ctx;
        logic [RT-1:0]      tag;
        logic [TAXON_W-1:0] taxon;
        logic [CELLS_W-1:0] cells;
    } fin_t;
    typedef struct packed {                           // an overrun (taxon 0)
        logic [CW-1:0]      ctx;
        logic [RT-1:0]      tag;
        logic [CELLS_W-1:0] cells;
    } ovr_t;
    typedef struct packed {
        logic [ADDR_W-1:0]  addr;
        logic [CW-1:0]      id;
    } ar_t;

    // ------------------------------------------------------------------------------------------------ FIFOs
    logic  cont_iv, cont_ov, cont_or;
    cont_t cont_id, cont_od;
    logic  fin_iv, fin_ov, fin_or;
    fin_t  fin_id, fin_od;
    logic  ovr_iv, ovr_ir, ovr_ov, ovr_or;
    ovr_t  ovr_id, ovr_od;
    logic  free_iv, free_ov, free_or;
    logic [CW-1:0] free_id, free_od;
    // never 0 when pushed (each context is in one place at a time; tb_km_probe asserts it): not used as a stall
    // verilator lint_off UNUSEDSIGNAL
    logic  cont_ir, fin_ir, free_ir;
    // verilator lint_on UNUSEDSIGNAL
    logic  arq_iv, arq_ir;
    ar_t   arq_id, arq_od;
    // verilator lint_off UNUSEDSIGNAL
    logic [CW:0] cont_cnt, fin_cnt, ovr_cnt, free_cnt;
    logic [1:0]  arq_cnt;
    // verilator lint_on UNUSEDSIGNAL

    km_fifo #(.WIDTH($bits(cont_t)), .DEPTH(QD)) u_cont (.clk, .rst_n,
        .in_valid(cont_iv), .in_ready(cont_ir), .in_data(cont_id),
        .out_valid(cont_ov), .out_ready(cont_or), .out_data(cont_od), .count(cont_cnt));
    km_fifo #(.WIDTH($bits(fin_t)), .DEPTH(QD)) u_resq (.clk, .rst_n,
        .in_valid(fin_iv), .in_ready(fin_ir), .in_data(fin_id),
        .out_valid(fin_ov), .out_ready(fin_or), .out_data(fin_od), .count(fin_cnt));
    km_fifo #(.WIDTH($bits(ovr_t)), .DEPTH(QD)) u_ovrq (.clk, .rst_n,
        .in_valid(ovr_iv), .in_ready(ovr_ir), .in_data(ovr_id),
        .out_valid(ovr_ov), .out_ready(ovr_or), .out_data(ovr_od), .count(ovr_cnt));
    km_fifo #(.WIDTH(CW), .DEPTH(QD)) u_free (.clk, .rst_n,
        .in_valid(free_iv), .in_ready(free_ir), .in_data(free_id),
        .out_valid(free_ov), .out_ready(free_or), .out_data(free_od), .count(free_cnt));
    km_fifo #(.WIDTH($bits(ar_t)), .DEPTH(2)) u_arq (.clk, .rst_n,
        .in_valid(arq_iv), .in_ready(arq_ir), .in_data(arq_id),
        .out_valid(m_arvalid), .out_ready(m_arready), .out_data(arq_od), .count(arq_cnt));

    assign m_araddr  = arq_od.addr;
    assign m_arid    = arq_od.id;
    assign m_arlen   = 8'd0;
    assign m_arsize  = 3'b110;
    assign m_arburst = 2'b01;
    assign m_rready  = 1'b1;

    // ------------------------------------------------------------------------------------------------ I0 / I1
    logic [CW:0]        fresh;                        // contexts never used yet: fresh .. NCTX-1
    logic               i1_v, i1_ovr;
    logic [CW-1:0]      i1_ctx;
    logic [RT-1:0]      i1_tag;
    logic [31:0]        i1_key;
    logic [LLINE_W-1:0] i1_line;                  // a line >= 2^26 is always an overrun (S <= 2^26)
    logic [OFF_W-1:0]   i1_off;
    logic [CELLS_W-1:0] i1_cells;

    wire fresh_left = fresh < (CW+1)'(NCTX);
    wire ctx_avail  = fresh_left || free_ov;
    wire i1_leave   = i1_v && (i1_ovr ? ovr_ir : arq_ir);
    wire i1_ready   = !i1_v || i1_leave;
    wire take_cont  = cont_ov && i1_ready;
    assign req_ready = !cont_ov && ctx_avail && i1_ready;
    wire take_new   = req_valid && req_ready;
    wire [CW-1:0] new_ctx = fresh_left ? fresh[CW-1:0] : free_od;

    assign cont_or = take_cont;
    assign free_or = take_new && !fresh_left;

    wire [SLICE_W-1:0] i0_line = take_cont ? cont_od.line : {1'b0, req_local_line};

    always_ff @(posedge clk) begin
        if (!rst_n) begin
            i1_v  <= 1'b0;
            fresh <= '0;
        end else begin
            if (i1_ready) i1_v <= take_cont || take_new;
            if (take_new && fresh_left) fresh <= fresh + (CW+1)'(1);
        end
        if (i1_ready) begin
            // a line >= 2^26 is an overrun whatever S says (an illegal S > 2^26 must not let a walk wrap to line 0)
            i1_ovr  <= i0_line[SLICE_W-1] || (i0_line >= cfg_s);
            i1_line <= i0_line[LLINE_W-1:0];
            if (take_cont) begin
                i1_ctx   <= cont_od.ctx;
                i1_tag   <= cont_od.tag;
                i1_key   <= cont_od.key;
                i1_off   <= '0;
                i1_cells <= cont_od.cells;
            end else begin
                i1_ctx   <= new_ctx;
                i1_tag   <= req_tag;
                i1_key   <= req_keyfield;
                i1_off   <= req_off;
                i1_cells <= '0;
            end
        end
    end

    // AR or overrun
    assign arq_iv      = i1_v && !i1_ovr;
    assign arq_id.addr = cfg_base + {2'b00, i1_line, 6'd0};
    assign arq_id.id   = i1_ctx;
    assign ovr_iv      = i1_v && i1_ovr;
    assign ovr_id.ctx  = i1_ctx;
    assign ovr_id.tag  = i1_tag;
    assign ovr_id.cells = i1_cells;

    // the context RAM (LUTRAM: one write port at I1, one asynchronous read port at P1 -> P2)
    ctx_t ctx_ram [NCTX];
    always_ff @(posedge clk) begin
        if (arq_iv && arq_ir) begin
            ctx_ram[i1_ctx] <= '{tag: i1_tag, key: i1_key, line: i1_line, off: i1_off,
                                 cells: i1_cells};
        end
    end

    // ------------------------------------------------------------------------------------------------ R pipeline
    logic               p1_v, p2_v, p3_v, p4_v, p5_v;
    logic [CW-1:0]      p1_id, p2_id, p3_id, p4_id, p5_id;
    logic [AXI_DW-1:0]  p1_d, p2_d, p3_d, p4_d;
    ctx_t               p2_c, p3_c, p4_c;
    logic [15:0]        p3_hit, p4_oh;
    logic               p4_any;
    logic [3:0]         p4_j;
    logic               p5_done;
    logic [RT-1:0]      p5_tag;
    logic [31:0]        p5_key;
    logic [SLICE_W-1:0] p5_next;
    logic [TAXON_W-1:0] p5_taxon;
    logic [CELLS_W-1:0] p5_cells;

    // P3 tests
    logic [15:0] hit3;
    always_comb begin
        for (int j = 0; j < CELLS_PER_LINE; j++) begin
            hit3[j] = (((p2_d[32*j +: 32] & cfg_vmask) == 32'd0) || ((p2_d[32*j +: 32] & ~cfg_vmask) == p2_c.key))
                      && (4'(j) >= p2_c.off);
        end
    end

    // P4 priority encode
    logic [15:0] oh4;
    logic [3:0]  j4;
    always_comb begin
        oh4 = p3_hit & (~p3_hit + 16'd1);              // lowest set bit
        j4  = '0;
        for (int j = CELLS_PER_LINE - 1; j >= 0; j--) if (p3_hit[j]) j4 = 4'(j);
    end

    // P5 taxon and cells
    logic [TAXON_W-1:0] tax5;
    logic [4:0]         inc5;
    logic [CELLS_W:0]   sum5;
    always_comb begin
        tax5 = '0;
        for (int j = 0; j < CELLS_PER_LINE; j++) tax5 = tax5 | ({32{p4_oh[j]}} & p4_d[32*j +: 32] & cfg_vmask);
        inc5 = p4_any ? ({1'b0, p4_j} - {1'b0, p4_c.off} + 5'd1) : (5'd16 - {1'b0, p4_c.off});
        sum5 = {1'b0, p4_c.cells} + (CELLS_W+1)'(inc5);
    end

    always_ff @(posedge clk) begin
        if (!rst_n) begin
            p1_v <= 1'b0; p2_v <= 1'b0; p3_v <= 1'b0; p4_v <= 1'b0; p5_v <= 1'b0;
        end else begin
            p1_v <= m_rvalid; p2_v <= p1_v; p3_v <= p2_v; p4_v <= p3_v; p5_v <= p4_v;
        end
        p1_id <= m_rid;  p1_d <= m_rdata;
        p2_id <= p1_id;  p2_d <= p1_d;  p2_c <= ctx_ram[p1_id];
        p3_id <= p2_id;  p3_d <= p2_d;  p3_c <= p2_c;  p3_hit <= hit3;
        p4_id <= p3_id;  p4_d <= p3_d;  p4_c <= p3_c;  p4_oh <= oh4;  p4_any <= |p3_hit;  p4_j <= j4;
        p5_id    <= p4_id;
        p5_done  <= p4_any;
        p5_tag   <= p4_c.tag;
        p5_key   <= p4_c.key;
        p5_next  <= {1'b0, p4_c.line} + SLICE_W'(1);
        p5_taxon <= tax5;
        p5_cells <= sum5[CELLS_W] ? '1 : sum5[CELLS_W-1:0];
    end

    assign fin_iv       = p5_v && p5_done;
    assign fin_id.ctx   = p5_id;
    assign fin_id.tag   = p5_tag;
    assign fin_id.taxon = p5_taxon;
    assign fin_id.cells = p5_cells;
    assign cont_iv       = p5_v && !p5_done;
    assign cont_id.ctx   = p5_id;
    assign cont_id.tag   = p5_tag;
    assign cont_id.key   = p5_key;
    assign cont_id.line  = p5_next;
    assign cont_id.cells = p5_cells;

    // ------------------------------------------------------------------------------------------------ output
    logic rr;                                         // 1: the overrun FIFO goes first when both are ready
    logic hold_q, hold_sel;                           // a result offered and not taken: keep offering the same one
    wire  sel_ovr = hold_q ? hold_sel : (ovr_ov && (!fin_ov || rr));
    assign res_valid   = fin_ov || ovr_ov;
    assign res_tag     = sel_ovr ? ovr_od.tag : fin_od.tag;
    assign res_taxon   = sel_ovr ? '0 : fin_od.taxon;
    assign res_cells   = sel_ovr ? ovr_od.cells : fin_od.cells;
    assign res_overrun = sel_ovr;
    wire  res_hs = res_valid && res_ready;
    assign fin_or  = res_hs && !sel_ovr;
    assign ovr_or  = res_hs && sel_ovr;
    assign free_iv = res_hs;
    assign free_id = sel_ovr ? ovr_od.ctx : fin_od.ctx;

    // ------------------------------------------------------------------------------------------------ counters
    logic [6:0] inflight;
    always_ff @(posedge clk) begin
        if (!rst_n) begin
            rr           <= 1'b0;
            hold_q       <= 1'b0;
            hold_sel     <= 1'b0;
            rresp_err    <= 1'b0;
            inflight     <= '0;
            lookups      <= '0;
            lines        <= '0;
            overruns     <= '0;
            hwm_inflight <= '0;
        end else begin
            if (res_hs) rr <= !sel_ovr;
            hold_q   <= res_valid && !res_ready;
            hold_sel <= sel_ovr;
            if (clr) rresp_err <= 1'b0;
            else if (m_rvalid && m_rresp[1]) rresp_err <= 1'b1;
            inflight <= inflight + 7'(take_new) - 7'(res_hs);
            if (clr) begin
                lookups      <= '0;
                lines        <= '0;
                overruns     <= '0;
                hwm_inflight <= '0;
            end else begin
                if (take_new) lookups <= lookups + 64'd1;
                if (m_arvalid && m_arready) lines <= lines + 64'd1;
                if (ovr_iv && ovr_ir) overruns <= overruns + 32'd1;
                if (inflight > hwm_inflight) hwm_inflight <= inflight;
            end
        end
    end

endmodule

`default_nettype wire
