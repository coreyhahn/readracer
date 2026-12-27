// SPDX-License-Identifier: Apache-2.0
// Provenance: the AXI4-Lite slave and the shell registers (MAGIC, VERSION, SCRATCH, UPTIME, GO, T_GO, GO_COUNT; their
//   offsets, the independent AW / W latches, OKAY responses, single-outstanding reads with data the cycle after the AR
//   handshake, 0xDEADC0DE for an unmapped address) are copied from
//   /path/to/opus_kernels/common/bcu1525_shell/rtl/csr_opus.sv (opus_kernels commit c5318903, itself
//   derived from board_tools/rtl/csr_block.sv), kmer Gate 1 Task 10.
//   Changes: 16-bit address; CALIB (0x000C) is 4 bits, one per channel, and gates GO (Gate 2); GO is accepted only while not BUSY (a GO while
//   BUSY sets BUSY_ERR and is not counted); the engine registers of docs/rtl.md §2.3 (configuration, TAX window,
//   STATUS, counters) and ABORT (0x0030) added; WSTRB honoured on every RW register.
// km_csr: kmer engine control and status registers (docs/rtl.md §2.3, §2.5 "Recovery"; MEASUREMENT.md "Counters").
//
// Always-respond property (csr_opus): every AXI-Lite transaction completes in bounded time, whatever the engine does.
//
// BUSY = a batch running (from an accepted GO with N_FRAGS > 0 to `done`) or an abort running (`aborting`, km_top).
// While BUSY: configuration and TAX_* writes are ignored and set BUSY_ERR (so km_cfg_t and the parent array are
// static from GO until DONE, carries 1 and 2 of Task 10); a GO is ignored and sets BUSY_ERR; ABORT is accepted.
// A configuration write of NODE_COUNT > 2^18 or S_c > 2^26 (the 32-bit value after WSTRB) is refused and sets CFG_ERR.
// GO (accepted): clears the counters and the sticky bits (DONE, BUSY_ERR, CFG_ERR here; FRAMING_ERR, TAXON_ERR,
// DEPTH_ERR, READ_ERR in the engine via the `go` pulse), latches T_GO, GO_COUNT + 1, and DONE <- 1 at once when
// N_FRAGS = 0. A GO while not BUSY with CALIB != 0xF is ignored, not counted, and sets CALIB_ERR (Gate 2 Task 2).
// The counters count only while a batch runs and no abort runs (cnt_en), so they freeze at DONE and at
// ABORT. `go`, `ab_req` and `tax_we` are one-cycle pulses, registered.
// rst_n is a registered copy (km_rst) that releases 2 cycles after the port's reset: AWREADY, WREADY and ARREADY are 0
// while it is 0, so no transaction of the first cycles after the reset is taken and lost.

`default_nettype none

module km_csr
    import km_pkg::*;
#(
    parameter logic [31:0] VERSION = 32'h0
) (
    input  wire                     clk,
    input  wire                     rst_n,
    // AXI4-Lite slave
    input  wire  [AXIL_AW-1:0]      s_axil_awaddr,
    input  wire                     s_axil_awvalid,
    output logic                    s_axil_awready,
    input  wire  [AXIL_DW-1:0]      s_axil_wdata,
    input  wire  [3:0]              s_axil_wstrb,
    input  wire                     s_axil_wvalid,
    output logic                    s_axil_wready,
    output logic [1:0]              s_axil_bresp,
    output logic                    s_axil_bvalid,
    input  wire                     s_axil_bready,
    input  wire  [AXIL_AW-1:0]      s_axil_araddr,
    input  wire                     s_axil_arvalid,
    output logic                    s_axil_arready,
    output logic [AXIL_DW-1:0]      s_axil_rdata,
    output logic [1:0]              s_axil_rresp,
    output logic                    s_axil_rvalid,
    input  wire                     s_axil_rready,
    // to the engine
    output km_cfg_t                 cfg,
    output logic                    go,          // an accepted GO
    output logic                    ab_req,       // an ABORT write
    output logic                    batch,       // a batch is running (BUSY without the abort)
    output logic                    tax_we,      // parent[tax_waddr] <- tax_data in every copy
    output logic [NODE_BITS-1:0]    tax_waddr,
    output logic [NODE_BITS-1:0]    tax_data,
    // from the engine
    input  wire                     aborting,    // km_top's abort sequence is running
    input  wire                     done,        // t_stop: the output handshake of the batch's tlast beat
    input  wire                     framing_err,
    input  wire                     taxon_err,
    input  wire                     depth_err,
    input  wire                     read_err,
    input  wire  [1:0]              ab_st,       // the abort state (STATUS [9:8])
    input  wire                     ab_tail,     // the last ABORT sent the closing beat (STATUS [10])
    input  wire  [3:0]              calib_in,    // asynchronous, from the MIGs
    // counter events (counted while cnt_en = batch && !aborting)
    input  wire                     ev_eng,      // a cycle in [t_start, t_stop]
    input  wire                     ev_starve,
    input  wire                     ev_stall,
    input  wire                     ev_frag,
    input  wire  [CNT_W-1:0]        ev_bases,
    input  wire  [1:0]              ev_ncall,
    input  wire  [1:0]              ev_novr,
    input  wire  [1:0]              ev_nmal,
    input  wire  [1:0]              ev_novs,
    input  wire  [NCH-1:0]          ev_ar_stall, // km_top registers these two: one cycle after the cycle they describe
    input  wire  [NCH-1:0][6:0]     ev_inflight,
    // probe counters (km_top's snapshot)
    input  wire  [NCH-1:0][63:0]    pr_lookups,
    input  wire  [NCH-1:0][63:0]    pr_lines,
    input  wire  [NCH-1:0][31:0]    pr_ovr,
    input  wire  [NCH-1:0][6:0]     pr_hwm
);

    // ------------------------------------------------------------------------------------------ registers
    logic [63:0] uptime, t_go;
    logic [31:0] scratch, go_count;
    logic        done_r, busy_err, cfg_err, calib_err;
    logic [63:0] c_eng, c_bases, c_starve, c_stall;
    logic [31:0] c_frags, c_calls, c_ovr, c_mal, c_ovs;
    logic [NCH-1:0][63:0] c_ars, c_ifl;
    logic [NODE_BITS-1:0] tax_addr;

    wire busy = batch || aborting;
    wire cnt_en = batch && !aborting;

    // CALIB: asynchronous levels, 2 flip-flops each (no reset; the XDC cuts the path to calib_meta_reg)
    (* ASYNC_REG = "TRUE" *) logic [3:0] calib_meta, calib_q;
    always_ff @(posedge clk) begin
        calib_meta <= calib_in;
        calib_q    <= calib_meta;
    end

    // ------------------------------------------------------------------------- write channel (csr_opus)
    logic                aw_got, w_got;
    logic [AXIL_AW-1:2]  awaddr_q;
    logic [31:0]         wdata_q;
    logic [3:0]          wstrb_q;

    // 32-bit registers: address bits [1:0] ignored
    // verilator lint_off UNUSEDSIGNAL
    wire [1:0] unused_addr_lsbs = s_axil_awaddr[1:0] | s_axil_araddr[1:0];
    // verilator lint_on UNUSEDSIGNAL

    assign s_axil_awready = rst_n && !aw_got && !s_axil_bvalid;
    assign s_axil_wready  = rst_n && !w_got  && !s_axil_bvalid;

    function automatic logic [31:0] merge(input logic [31:0] old, input logic [31:0] d, input logic [3:0] s);
        logic [31:0] r;
        for (int b = 0; b < 4; b++) r[8*b +: 8] = s[b] ? d[8*b +: 8] : old[8*b +: 8];
        return r;
    endfunction

    function automatic logic [15:0] ba(input logic [AXIL_AW-1:2] w);
        return {w, 2'b00};
    endfunction

    // the current 32-bit view of a configuration register (also the read value)
    logic [31:0] cfg_view;
    always_comb begin
        cfg_view = 32'd0;
        case (ba(awaddr_q))
            CSR_N_FRAGS:        cfg_view = cfg.n_frags;
            CSR_CTRL:           cfg_view = {31'd0, cfg.trace_en};
            CSR_MIN_HIT_GROUPS: cfg_view = {8'd0, cfg.min_hit_groups};
            CSR_NODE_COUNT:     cfg_view = {13'd0, cfg.node_count};
            CSR_C:              cfg_view = cfg.c;
            CSR_VMASK:          cfg_view = cfg.vmask;
            CSR_M:              cfg_view = cfg.m[31:0];
            CSR_M + 16'd4:      cfg_view = cfg.m[63:32];
            CSR_MAH:            cfg_view = cfg.mah[31:0];
            CSR_MAH + 16'd4:    cfg_view = cfg.mah[63:32];
            CSR_L1:             cfg_view = {4'd0, cfg.first_line[0]};
            CSR_L2:             cfg_view = {4'd0, cfg.first_line[1]};
            CSR_L3:             cfg_view = {4'd0, cfg.first_line[2]};
            default: begin
                for (int c = 0; c < NCH; c++) begin
                    if (ba(awaddr_q) == CSR_S0 + 16'(4 * c))        cfg_view = {5'd0, cfg.slice_lines[c]};
                    if (ba(awaddr_q) == CSR_BASE0 + 16'(8 * c))     cfg_view = cfg.base[c][31:0];
                    if (ba(awaddr_q) == CSR_BASE0 + 16'(8 * c + 4)) cfg_view = {30'd0, cfg.base[c][33:32]};
                end
                if (ba(awaddr_q) == CSR_TAX_ADDR) cfg_view = {14'd0, tax_addr};
            end
        endcase
    end

    logic is_cfg;
    always_comb begin
        is_cfg = 1'b0;
        case (ba(awaddr_q))
            CSR_N_FRAGS, CSR_CTRL, CSR_MIN_HIT_GROUPS, CSR_NODE_COUNT, CSR_C, CSR_VMASK, CSR_M, CSR_M + 16'd4, CSR_MAH,
            CSR_MAH + 16'd4, CSR_L1, CSR_L2, CSR_L3, CSR_TAX_ADDR, CSR_TAX_DATA: is_cfg = 1'b1;
            default: begin
                for (int c = 0; c < NCH; c++)
                    if (ba(awaddr_q) == CSR_S0 + 16'(4 * c) || ba(awaddr_q) == CSR_BASE0 + 16'(8 * c)
                        || ba(awaddr_q) == CSR_BASE0 + 16'(8 * c + 4)) is_cfg = 1'b1;
            end
        endcase
    end

    wire [31:0] nv = merge(cfg_view, wdata_q, wstrb_q);   // the value a configuration write would store
    wire        commit = aw_got && w_got && !s_axil_bvalid;

    always_ff @(posedge clk) begin
        if (!rst_n) begin
            aw_got        <= 1'b0;
            w_got         <= 1'b0;
            s_axil_bvalid <= 1'b0;
            s_axil_bresp  <= 2'b00;
            scratch       <= 32'h0;
            uptime        <= 64'h0;
            t_go          <= 64'h0;
            go_count      <= 32'h0;
            go            <= 1'b0;
            ab_req         <= 1'b0;
            tax_we        <= 1'b0;
            batch         <= 1'b0;
            done_r        <= 1'b0;
            busy_err      <= 1'b0;
            cfg_err       <= 1'b0;
            calib_err     <= 1'b0;
            cfg           <= '0;
            cfg.min_hit_groups <= MIN_HIT_GROUPS_RST;
            tax_addr      <= '0;
            tax_data      <= '0;
            c_eng <= '0; c_bases <= '0; c_starve <= '0; c_stall <= '0;
            c_frags <= '0; c_calls <= '0; c_ovr <= '0; c_mal <= '0; c_ovs <= '0;
            c_ars <= '0; c_ifl <= '0;
        end else begin
            uptime <= uptime + 64'd1;
            go     <= 1'b0;
            ab_req  <= 1'b0;
            tax_we <= 1'b0;

            // ------------------------------------------------------------------- engine events
            if (cnt_en) begin
                c_eng    <= c_eng    + 64'(ev_eng);
                c_starve <= c_starve + 64'(ev_starve);
                c_stall  <= c_stall  + 64'(ev_stall);
                c_frags  <= c_frags  + 32'(ev_frag);
                c_bases  <= c_bases  + 64'(ev_bases);
                c_calls  <= c_calls  + 32'(ev_ncall);
                c_ovr    <= c_ovr    + 32'(ev_novr);
                c_mal    <= c_mal    + 32'(ev_nmal);
                c_ovs    <= c_ovs    + 32'(ev_novs);
                for (int c = 0; c < NCH; c++) begin
                    c_ars[c] <= c_ars[c] + 64'(ev_ar_stall[c]);
                    c_ifl[c] <= c_ifl[c] + 64'(ev_inflight[c]);
                end
            end
            if (batch && done) begin
                batch  <= 1'b0;
                done_r <= 1'b1;
            end
            if (ab_req) begin
                batch  <= 1'b0;
                done_r <= 1'b0;
            end

            // ------------------------------------------------------------------- AXI-Lite write
            if (s_axil_awvalid && s_axil_awready) begin
                aw_got   <= 1'b1;
                awaddr_q <= s_axil_awaddr[AXIL_AW-1:2];
            end
            if (s_axil_wvalid && s_axil_wready) begin
                w_got   <= 1'b1;
                wdata_q <= s_axil_wdata;
                wstrb_q <= s_axil_wstrb;
            end

            if (commit) begin
                if (ba(awaddr_q) == CSR_SCRATCH) scratch <= merge(scratch, wdata_q, wstrb_q);
                if (ba(awaddr_q) == CSR_ABORT && !aborting) ab_req <= 1'b1;
                if (ba(awaddr_q) == CSR_GO) begin
                    if (busy) begin
                        busy_err <= 1'b1;
                    end else if (calib_q != 4'hF) begin
                        calib_err <= 1'b1;
                    end else begin
                        go       <= 1'b1;
                        t_go     <= uptime;
                        go_count <= go_count + 32'd1;
                        batch    <= cfg.n_frags != 32'd0;
                        done_r   <= cfg.n_frags == 32'd0;
                        busy_err <= 1'b0;
                        cfg_err  <= 1'b0;
                        calib_err <= 1'b0;
                        c_eng <= '0; c_bases <= '0; c_starve <= '0; c_stall <= '0;
                        c_frags <= '0; c_calls <= '0; c_ovr <= '0; c_mal <= '0; c_ovs <= '0;
                        c_ars <= '0; c_ifl <= '0;
                    end
                end
                if (is_cfg && busy) busy_err <= 1'b1;
                if (is_cfg && !busy) begin
                    case (ba(awaddr_q))
                        CSR_N_FRAGS:        cfg.n_frags <= nv;
                        CSR_CTRL:           cfg.trace_en <= nv[0];
                        CSR_MIN_HIT_GROUPS: cfg.min_hit_groups <= nv[CNT_W-1:0];
                        CSR_NODE_COUNT: begin
                            if (nv > 32'(1 << NODE_BITS)) cfg_err <= 1'b1;
                            else                          cfg.node_count <= nv[NODE_BITS:0];
                        end
                        CSR_C:              cfg.c <= nv;
                        CSR_VMASK:          cfg.vmask <= nv;
                        CSR_M:              cfg.m[31:0] <= nv;
                        CSR_M + 16'd4:      cfg.m[63:32] <= nv;
                        CSR_MAH:            cfg.mah[31:0] <= nv;
                        CSR_MAH + 16'd4:    cfg.mah[63:32] <= nv;
                        CSR_L1:             cfg.first_line[0] <= nv[LINE_W-1:0];
                        CSR_L2:             cfg.first_line[1] <= nv[LINE_W-1:0];
                        CSR_L3:             cfg.first_line[2] <= nv[LINE_W-1:0];
                        CSR_TAX_ADDR:       tax_addr <= nv[NODE_BITS-1:0];
                        CSR_TAX_DATA: begin
                            tax_we   <= 1'b1;
                            tax_data <= wdata_q[NODE_BITS-1:0];
                            tax_addr <= tax_addr + NODE_BITS'(1);
                        end
                        default: begin
                            for (int c = 0; c < NCH; c++) begin
                                if (ba(awaddr_q) == CSR_S0 + 16'(4 * c)) begin
                                    if (nv > 32'(1 << LLINE_W)) cfg_err <= 1'b1;
                                    else                        cfg.slice_lines[c] <= nv[SLICE_W-1:0];
                                end
                                if (ba(awaddr_q) == CSR_BASE0 + 16'(8 * c))     cfg.base[c][31:0] <= {nv[31:6], 6'd0};
                                if (ba(awaddr_q) == CSR_BASE0 + 16'(8 * c + 4)) cfg.base[c][33:32] <= nv[1:0];
                            end
                        end
                    endcase
                end
                s_axil_bvalid <= 1'b1;
                s_axil_bresp  <= 2'b00;  // OKAY even for RO addresses (writes ignored)
                aw_got        <= 1'b0;
                w_got         <= 1'b0;
            end

            if (s_axil_bvalid && s_axil_bready)
                s_axil_bvalid <= 1'b0;
        end
    end

    // the parent-array write: the address before the increment
    always_ff @(posedge clk) begin
        if (commit && is_cfg && !busy && ba(awaddr_q) == CSR_TAX_DATA) tax_waddr <= tax_addr;
    end

    // ---------------------------------------------------------------- read channel (csr_opus): data next cycle
    assign s_axil_arready = rst_n && !s_axil_rvalid;

    logic [31:0] rd;
    always_comb begin
        logic [15:0] a;
        a = {s_axil_araddr[AXIL_AW-1:2], 2'b00};
        rd = CSR_UNMAPPED;
        case (a)
            CSR_MAGIC:              rd = KM_MAGIC;
            CSR_VERSION:            rd = VERSION;
            CSR_SCRATCH:            rd = scratch;
            CSR_CALIB:              rd = {28'd0, calib_q};
            CSR_UPTIME:             rd = uptime[31:0];
            CSR_UPTIME + 16'd4:     rd = uptime[63:32];
            CSR_T_GO:               rd = t_go[31:0];
            CSR_T_GO + 16'd4:       rd = t_go[63:32];
            CSR_GO_COUNT:           rd = go_count;
            CSR_N_FRAGS:            rd = cfg.n_frags;
            CSR_CTRL:               rd = {31'd0, cfg.trace_en};
            CSR_MIN_HIT_GROUPS:     rd = {8'd0, cfg.min_hit_groups};
            CSR_NODE_COUNT:         rd = {13'd0, cfg.node_count};
            CSR_C:                  rd = cfg.c;
            CSR_VMASK:              rd = cfg.vmask;
            CSR_M:                  rd = cfg.m[31:0];
            CSR_M + 16'd4:          rd = cfg.m[63:32];
            CSR_MAH:                rd = cfg.mah[31:0];
            CSR_MAH + 16'd4:        rd = cfg.mah[63:32];
            CSR_L1:                 rd = {4'd0, cfg.first_line[0]};
            CSR_L2:                 rd = {4'd0, cfg.first_line[1]};
            CSR_L3:                 rd = {4'd0, cfg.first_line[2]};
            CSR_TAX_ADDR:           rd = {14'd0, tax_addr};
            CSR_TAX_DATA:           rd = 32'd0;
            CSR_STATUS:             rd = {20'd0, calib_err, ab_tail, ab_st, cfg_err, read_err, busy_err, depth_err, taxon_err, framing_err,
                                          done_r, busy};
            CSR_ENG_CYC:            rd = c_eng[31:0];
            CSR_ENG_CYC + 16'd4:    rd = c_eng[63:32];
            CSR_FRAGS_IN:           rd = c_frags;
            CSR_CALLS_OUT:          rd = c_calls;
            CSR_BASES:              rd = c_bases[31:0];
            CSR_BASES + 16'd4:      rd = c_bases[63:32];
            CSR_IN_STARVE:          rd = c_starve[31:0];
            CSR_IN_STARVE + 16'd4:  rd = c_starve[63:32];
            CSR_OUT_STALL:          rd = c_stall[31:0];
            CSR_OUT_STALL + 16'd4:  rd = c_stall[63:32];
            CSR_OVERRUN:            rd = c_ovr;
            CSR_MALFORMED:          rd = c_mal;
            CSR_OVERSIZE:           rd = c_ovs;
            default: begin
                for (int c = 0; c < NCH; c++) begin
                    if (a == CSR_S0 + 16'(4 * c))              rd = {5'd0, cfg.slice_lines[c]};
                    if (a == CSR_BASE0 + 16'(8 * c))           rd = cfg.base[c][31:0];
                    if (a == CSR_BASE0 + 16'(8 * c + 4))       rd = {30'd0, cfg.base[c][33:32]};
                    if (a == CSR_LOOKUPS0 + 16'(8 * c))        rd = pr_lookups[c][31:0];
                    if (a == CSR_LOOKUPS0 + 16'(8 * c + 4))    rd = pr_lookups[c][63:32];
                    if (a == CSR_LINES0 + 16'(8 * c))          rd = pr_lines[c][31:0];
                    if (a == CSR_LINES0 + 16'(8 * c + 4))      rd = pr_lines[c][63:32];
                    if (a == CSR_PROBE_OVR0 + 16'(4 * c))      rd = pr_ovr[c];
                    if (a == CSR_PROBE_HWM0 + 16'(4 * c))      rd = {25'd0, pr_hwm[c]};
                    if (a == CSR_AR_STALL0 + 16'(8 * c))       rd = c_ars[c][31:0];
                    if (a == CSR_AR_STALL0 + 16'(8 * c + 4))   rd = c_ars[c][63:32];
                    if (a == CSR_INFLIGHT0 + 16'(8 * c))       rd = c_ifl[c][31:0];
                    if (a == CSR_INFLIGHT0 + 16'(8 * c + 4))   rd = c_ifl[c][63:32];
                end
            end
        endcase
    end

    always_ff @(posedge clk) begin
        if (!rst_n) begin
            s_axil_rvalid <= 1'b0;
            s_axil_rresp  <= 2'b00;
            s_axil_rdata  <= 32'h0;
        end else begin
            if (s_axil_arvalid && s_axil_arready) begin
                s_axil_rvalid <= 1'b1;
                s_axil_rresp  <= 2'b00;
                s_axil_rdata  <= rd;
            end else if (s_axil_rvalid && s_axil_rready) begin
                s_axil_rvalid <= 1'b0;
            end
        end
    end

endmodule

`default_nettype wire
