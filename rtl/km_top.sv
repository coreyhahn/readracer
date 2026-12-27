// SPDX-License-Identifier: Apache-2.0
// km_top: the kmer classification engine (docs/rtl.md §1, §2; arch.md §10, §12). One clock, synchronous active-low
// reset.
//
//   s_axis -> km_unpack -> km_dispatch -> NLANE x km_lane -> km_net -> 4 x km_probe -> m0..m3 (AXI4 read)
//                                  |            |  ^ results
//                                  | order      v vote requests (NLANE / NVOTE lanes per km_vote, round-robin)
//                                  |        NVOTE x km_vote <-> ceil(NVOTE / 2) x km_parent_ram (2 engines each)
//                                  v            | CALLs into the requesting lane's call FIFO
//                               km_rec <-- the lanes' trace and call FIFOs --> m_axis
//   km_csr: AXI4-Lite registers, configuration, counters, the parent-array write window (TAX_*).
//
// Vote arbiter (one per km_vote): round-robin over its lanes' vq_valid alone (a lane offers a request only with
// call-FIFO credit and holds vq_valid / vq until accepted, km_lane); the CALL comes back on out_lane.
// Parent array: TAX writes go to every copy (km_csr refuses them while BUSY, so a write never meets a vote read).
//
// Output slice u_mout (Gate 2): km_rec's beat and its four per-beat counts go through a km_skid; m_axis is its output,
// and every output event (CALLS_OUT, OVERRUN, MALFORMED, OVERSIZE, OUT_STALL, `done`) is taken at its output handshake.
//
// ABORT (docs/rtl.md §2.5 "Recovery"; Gate 2 rule). It is accepted in the cycle ab_req is 1. From that cycle on no record
// beat enters u_mout, and what u_mout holds (at most 2 beats) stays offered until taken. From the next cycle until
// AB_IDLE s_axis_tready is 1 and the input beats are dropped. States:
//   AB_GATE  closes each channel's AR as soon as it holds no AR waiting for ARREADY (no ARVALID withdrawn);
//   AB_RST   every engine module in reset (km_rst: 2 cycles later); the R beats of the reads still outstanding are taken
//            and dropped (counted per channel: AR handshakes - R handshakes with RLAST); >= 16 cycles and none outstanding;
//   AB_TAIL  the reset is released. If a batch was running at the ABORT and no tlast beat has left since (tail_due), the
//            closing beat KM_ABORT_TAIL enters u_mout once u_mout is empty. Back to AB_IDLE when u_mout is empty, no tail
//            is due, the state has lasted >= 16 cycles (so the late reset release is long past) and s_axis_tvalid has
//            been 0 for 16 consecutive cycles, this one included.
// The CSRs, the configuration and the parent array (no reset) are kept.
//
// Reset (Gate 2, carry I2): km_rst copies, one per lane, one for km_net, one per probe, one per vote pair, one for unpack /
// dispatch / rec; they follow rst_n and AB_RST by 2 cycles. km_csr, and u_mout with the abort FSM, have their own copies,
// which follow rst_n only.
//
// Counters: the [t_start, t_stop] window (ENG_CYC, IN_STARVE, OUT_STALL, AR_STALL, INFLIGHT) opens at the batch's first
// input handshake (not one of a drain to an earlier batch's late tlast) and closes at the output handshake of the tlast
// beat (km_csr's `done`). FRAGS_IN with BASES, and AR_STALL with INFLIGHT, are registered here and counted one cycle late:
// at DONE nothing is in flight, so the freeze loses no increment. The probe counters are snapshot while a batch runs
// (frozen at DONE and at ABORT; 0 at GO).

`default_nettype none

module km_top
    import km_pkg::*;
#(
    parameter int          NLANE   = NL,
    parameter int          NVOTE   = NV,
    parameter int          NHM     = NHOME,
    parameter logic [31:0] VERSION = 32'h0
) (
    input  wire                 clk,
    input  wire                 rst_n,
    // AXI4-Lite
    input  wire  [AXIL_AW-1:0]  s_axil_awaddr,
    input  wire                 s_axil_awvalid,
    output logic                s_axil_awready,
    input  wire  [AXIL_DW-1:0]  s_axil_wdata,
    input  wire  [3:0]          s_axil_wstrb,
    input  wire                 s_axil_wvalid,
    output logic                s_axil_wready,
    output logic [1:0]          s_axil_bresp,
    output logic                s_axil_bvalid,
    input  wire                 s_axil_bready,
    input  wire  [AXIL_AW-1:0]  s_axil_araddr,
    input  wire                 s_axil_arvalid,
    output logic                s_axil_arready,
    output logic [AXIL_DW-1:0]  s_axil_rdata,
    output logic [1:0]          s_axil_rresp,
    output logic                s_axil_rvalid,
    input  wire                 s_axil_rready,
    // input records stream
    input  wire  [AXIS_W-1:0]   s_axis_tdata,
    input  wire  [AXIS_KW-1:0]  s_axis_tkeep,
    input  wire                 s_axis_tlast,
    input  wire                 s_axis_tvalid,
    output logic                s_axis_tready,
    // output records stream
    output logic [AXIS_W-1:0]   m_axis_tdata,
    output logic [AXIS_KW-1:0]  m_axis_tkeep,
    output logic                m_axis_tlast,
    output logic                m_axis_tvalid,
    input  wire                 m_axis_tready,
    // four AXI4 read masters (one per DDR4 channel)
    output logic [ADDR_W-1:0]   m0_araddr,
    output logic [7:0]          m0_arlen,
    output logic [2:0]          m0_arsize,
    output logic [1:0]          m0_arburst,
    output logic [CTX_W-1:0]    m0_arid,
    output logic                m0_arvalid,
    input  wire                 m0_arready,
    input  wire  [CTX_W-1:0]    m0_rid,
    input  wire  [AXI_DW-1:0]   m0_rdata,
    input  wire  [1:0]          m0_rresp,
    input  wire                 m0_rlast,
    input  wire                 m0_rvalid,
    output logic                m0_rready,
    output logic [ADDR_W-1:0]   m1_araddr,
    output logic [7:0]          m1_arlen,
    output logic [2:0]          m1_arsize,
    output logic [1:0]          m1_arburst,
    output logic [CTX_W-1:0]    m1_arid,
    output logic                m1_arvalid,
    input  wire                 m1_arready,
    input  wire  [CTX_W-1:0]    m1_rid,
    input  wire  [AXI_DW-1:0]   m1_rdata,
    input  wire  [1:0]          m1_rresp,
    input  wire                 m1_rlast,
    input  wire                 m1_rvalid,
    output logic                m1_rready,
    output logic [ADDR_W-1:0]   m2_araddr,
    output logic [7:0]          m2_arlen,
    output logic [2:0]          m2_arsize,
    output logic [1:0]          m2_arburst,
    output logic [CTX_W-1:0]    m2_arid,
    output logic                m2_arvalid,
    input  wire                 m2_arready,
    input  wire  [CTX_W-1:0]    m2_rid,
    input  wire  [AXI_DW-1:0]   m2_rdata,
    input  wire  [1:0]          m2_rresp,
    input  wire                 m2_rlast,
    input  wire                 m2_rvalid,
    output logic                m2_rready,
    output logic [ADDR_W-1:0]   m3_araddr,
    output logic [7:0]          m3_arlen,
    output logic [2:0]          m3_arsize,
    output logic [1:0]          m3_arburst,
    output logic [CTX_W-1:0]    m3_arid,
    output logic                m3_arvalid,
    input  wire                 m3_arready,
    input  wire  [CTX_W-1:0]    m3_rid,
    input  wire  [AXI_DW-1:0]   m3_rdata,
    input  wire  [1:0]          m3_rresp,
    input  wire                 m3_rlast,
    input  wire                 m3_rvalid,
    output logic                m3_rready,
    // shell (Gate 2)
    input  wire  [3:0]          calib_in,          // DDR4 calibration of channels 3..0, asynchronous (from the MIGs)
    output logic                eng_aborting       // registered: 1 while an abort runs (km_buf flushes on it)
);

    localparam int LPE   = NLANE / NVOTE;          // lanes per vote engine
    localparam int NCOPY = (NVOTE + 1) / 2;        // parent-array copies (two read ports each)
    localparam int NVR   = (NVOTE + 1) / 2;        // vote reset groups (one per vote pair)
    localparam int PRL   = 4;                      // parent-RAM read latency, the minimum (T12-fix3: address reg + URAM read + bank reg + select)

    // ----------------------------------------------------------------------------------------- abort control
    typedef enum logic [1:0] { AB_IDLE = 2'd0, AB_GATE = 2'd1, AB_RST = 2'd2, AB_TAIL = 2'd3 } ab_e;
    ab_e              ab_st, ab_nx;
    logic [4:0]       ab_cnt;                      // cycles in AB_RST / AB_TAIL, saturating
    logic [3:0]       s_quiet;                     // consecutive cycles with s_axis_tvalid 0, saturating at 15
    logic             tail_due;                    // the aborted batch still owes a tlast beat
    logic             tail_sent;                   // STATUS ABORT_TAIL
    logic [NCH-1:0]   ar_closed;
    logic [NCH-1:0][6:0] outst;
    wire              ab_idle = ab_st == AB_IDLE;
    wire              aborting = !ab_idle;

    // ---------------------------------------------------------------------------------------------- resets
    logic             csr_rst_n, ctl_rst_n;        // follow rst_n only
    logic [NLANE-1:0] lane_rst_n;
    logic             net_rst_n, io_rst_n;         // io: unpack, dispatch, rec
    logic [NCH-1:0]   probe_rst_n;
    logic [NVR-1:0]   vote_rst_n;
    km_rst #(.N(2)) u_rst_ctl (.clk, .rst_n, .force_rst(1'b0), .out_rst_n({ctl_rst_n, csr_rst_n}));
    km_rst #(.N(NLANE + NCH + NVR + 2)) u_rst_eng (
        .clk, .rst_n, .force_rst(ab_st == AB_RST), .out_rst_n({io_rst_n, net_rst_n, vote_rst_n, probe_rst_n, lane_rst_n}));

    // ------------------------------------------------------------------------------------------------ CSRs
    km_cfg_t              cfg;
    logic                 go, ab_req, batch, tax_we, tax_we_q, done;
    logic [NODE_BITS-1:0] tax_waddr, tax_data, tax_waddr_q, tax_data_q;
    logic                 framing_err, taxon_err, depth_err, read_err;
    logic                 ev_eng, ev_starve, ev_stall;
    logic                 ev_frag;
    logic [CNT_W-1:0]     ev_bases;
    logic [NCH-1:0]       ev_ar_stall;
    logic [NCH-1:0][6:0]  ev_inflight;
    logic [NCH-1:0][63:0] snap_lookups, snap_lines;
    logic [NCH-1:0][31:0] snap_ovr;
    logic [NCH-1:0][6:0]  snap_hwm;
    wire                  out_hs = m_axis_tvalid && m_axis_tready;
    logic [1:0]           r_ncall, r_novr, r_nmal, r_novs;
    logic                 fd_valid;
    frag_flags_t          fd_fl;
    frag_desc_t           lb_cdesc;

    km_csr #(.VERSION(VERSION)) u_csr (
        .clk, .rst_n(csr_rst_n),
        .s_axil_awaddr, .s_axil_awvalid, .s_axil_awready, .s_axil_wdata, .s_axil_wstrb, .s_axil_wvalid,
        .s_axil_wready, .s_axil_bresp, .s_axil_bvalid, .s_axil_bready, .s_axil_araddr, .s_axil_arvalid,
        .s_axil_arready, .s_axil_rdata, .s_axil_rresp, .s_axil_rvalid, .s_axil_rready,
        .cfg, .go, .ab_req, .batch, .tax_we, .tax_waddr, .tax_data,
        .aborting, .done, .framing_err, .taxon_err, .depth_err, .read_err,
        .ab_st(ab_st), .ab_tail(tail_sent), .calib_in,
        .ev_eng, .ev_starve, .ev_stall, .ev_frag, .ev_bases,
        .ev_ncall(out_hs ? r_ncall : 2'd0),
        .ev_novr(out_hs ? r_novr : 2'd0),
        .ev_nmal(out_hs ? r_nmal : 2'd0),
        .ev_novs(out_hs ? r_novs : 2'd0), .ev_ar_stall, .ev_inflight,
        .pr_lookups(snap_lookups), .pr_lines(snap_lines), .pr_ovr(snap_ovr), .pr_hwm(snap_hwm));

    // ------------------------------------------------------------------------------------------- unpack
    logic          up_tready, up_valid, up_ready, up_busy, up_drain;
    unpack_word_t  up_word;
    km_unpack u_unpack (
        .clk, .rst_n(io_rst_n), .go, .n_frags(cfg.n_frags),
        .s_tdata(s_axis_tdata), .s_tkeep(s_axis_tkeep), .s_tlast(s_axis_tlast), .s_tvalid(s_axis_tvalid && ab_idle),
        .s_tready(up_tready),
        .o_valid(up_valid), .o_ready(up_ready), .o_word(up_word), .busy(up_busy), .drain(up_drain),
        .framing_err);
    assign s_axis_tready = up_tready || !ab_idle;   // an abort takes and drops the input

    // ----------------------------------------------------------------------------------------- dispatch
    logic [NLANE-1:0]   lb_we, lb_cv, lb_rel_word, lb_rel_desc;
    logic [AXIS_W-1:0]  lb_wdata;
    logic [1:0]         lb_wfirst, lb_wlast;
    logic               lb_wstart;
    logic               ord_valid, ord_ready;
    logic [LANE_W-1:0]  ord_lane;
    km_dispatch #(.NLANE(NLANE)) u_disp (
        .clk, .rst_n(io_rst_n), .in_valid(up_valid), .in_ready(up_ready), .in_word(up_word),
        .lb_we, .lb_wdata, .lb_wfirst, .lb_wlast, .lb_wstart, .lb_cv, .lb_cdesc,
        .lb_rel_word, .lb_rel_desc, .ord_valid, .ord_ready, .ord_lane, .fd_valid, .fd_fl);

    // BASES: symbols 0-4 of a fragment neither MALFORMED nor OVERSIZE (lb_cdesc is the final descriptor with fd_valid)
    // registered with their valid (Gate 2 P2-7): FRAGS_IN and BASES count the same fragments wherever they freeze
    always_ff @(posedge clk) begin
        ev_frag  <= fd_valid;
        ev_bases <= (fd_valid && !fd_fl.malformed && !fd_fl.oversize) ? lb_cdesc.n - CNT_W'(fd_fl.paired) : '0;
    end

    // -------------------------------------------------------------------------------------------- lanes
    logic [NLANE-1:0]  iss_valid, iss_ready, ret_valid, vq_valid, vq_ready, cw_valid, cw_ready;
    logic [NLANE-1:0]  cf_valid, cf_ready, tf_valid, tf_ready;
    issue_t     [NLANE-1:0] iss;
    lret_t      [NLANE-1:0] ret;
    vote_req_t  [NLANE-1:0] vq;
    call_body_t [NLANE-1:0] cw_data, cf_data;
    trace_rec_t [NLANE-1:0] tf_data;

    for (genvar i = 0; i < NLANE; i++) begin : g_lane
        km_lane u_lane (
            .clk, .rst_n(lane_rst_n[i]), .cfg_mah(cfg.mah), .cfg_trace_en(cfg.trace_en),
            .wr_en(lb_we[i]), .wr_data(lb_wdata), .wr_first(lb_wfirst), .wr_last(lb_wlast), .wr_start(lb_wstart),
            .cm_valid(lb_cv[i]), .cm_desc(lb_cdesc), .rel_word(lb_rel_word[i]), .rel_desc(lb_rel_desc[i]),
            .iss_valid(iss_valid[i]), .iss_ready(iss_ready[i]), .iss(iss[i]),
            .ret_valid(ret_valid[i]), .ret(ret[i]),
            .vq_valid(vq_valid[i]), .vq_ready(vq_ready[i]), .vq(vq[i]),
            .cw_valid(cw_valid[i]), .cw_ready(cw_ready[i]), .cw_data(cw_data[i]),
            .cf_valid(cf_valid[i]), .cf_ready(cf_ready[i]), .cf_data(cf_data[i]),
            .tf_valid(tf_valid[i]), .tf_ready(tf_ready[i]), .tf_data(tf_data[i]));
    end

    // ---------------------------------------------------------------------------------------------- net
    logic [NCH-1:0]              prq_valid, prq_ready, prs_valid, prs_ready, prs_ovr;
    logic [NCH-1:0][LLINE_W-1:0] prq_ll;
    logic [NCH-1:0][OFF_W-1:0]   prq_off;
    logic [NCH-1:0][31:0]        prq_key;
    logic [NCH-1:0][RT_W-1:0]    prq_tag, prs_tag;
    logic [NCH-1:0][TAXON_W-1:0] prs_taxon;
    logic [NCH-1:0][CELLS_W-1:0] prs_cells;
    km_net #(.NLANE(NLANE), .NHM(NHM)) u_net (
        .clk, .rst_n(net_rst_n), .cfg_c(cfg.c), .cfg_m(cfg.m), .cfg_vmask(cfg.vmask), .cfg_first_line(cfg.first_line),
        .iss_valid, .iss_ready, .iss, .ret_valid, .ret,
        .req_valid(prq_valid), .req_ready(prq_ready), .req_local_line(prq_ll), .req_off(prq_off),
        .req_keyfield(prq_key), .req_tag(prq_tag),
        .res_valid(prs_valid), .res_ready(prs_ready), .res_tag(prs_tag), .res_taxon(prs_taxon),
        .res_cells(prs_cells), .res_overrun(prs_ovr));

    // ------------------------------------------------------------------------------------------- probes
    logic [NCH-1:0][ADDR_W-1:0] p_araddr;
    logic [NCH-1:0][7:0]        p_arlen;
    logic [NCH-1:0][2:0]        p_arsize;
    logic [NCH-1:0][1:0]        p_arburst;
    logic [NCH-1:0][CTX_W-1:0]  p_arid, x_rid;
    logic [NCH-1:0]             p_arvalid, p_rready, x_arready, x_rvalid, x_rlast;
    logic [NCH-1:0][AXI_DW-1:0] x_rdata;
    logic [NCH-1:0][1:0]        x_rresp;
    logic [NCH-1:0][63:0]       pr_lookups, pr_lines;
    logic [NCH-1:0][31:0]       pr_ovr;
    logic [NCH-1:0][6:0]        pr_hwm;
    logic [NCH-1:0]             pr_rerr;
    logic [NCH-1:0]             o_arvalid, o_rready;

    assign x_arready = {m3_arready, m2_arready, m1_arready, m0_arready};
    assign x_rvalid  = {m3_rvalid, m2_rvalid, m1_rvalid, m0_rvalid};
    assign x_rlast   = {m3_rlast, m2_rlast, m1_rlast, m0_rlast};
    assign x_rid     = {m3_rid, m2_rid, m1_rid, m0_rid};
    assign x_rdata   = {m3_rdata, m2_rdata, m1_rdata, m0_rdata};
    assign x_rresp   = {m3_rresp, m2_rresp, m1_rresp, m0_rresp};

    for (genvar c = 0; c < NCH; c++) begin : g_probe
        km_probe u_probe (
            .clk, .rst_n(probe_rst_n[c]), .cfg_base(cfg.base[c]), .cfg_s(cfg.slice_lines[c]), .cfg_vmask(cfg.vmask),
            .clr(go),
            .req_valid(prq_valid[c]), .req_ready(prq_ready[c]), .req_local_line(prq_ll[c]), .req_off(prq_off[c]),
            .req_keyfield(prq_key[c]), .req_tag(prq_tag[c]),
            .res_valid(prs_valid[c]), .res_ready(prs_ready[c]), .res_tag(prs_tag[c]), .res_taxon(prs_taxon[c]),
            .res_cells(prs_cells[c]), .res_overrun(prs_ovr[c]),
            .m_araddr(p_araddr[c]), .m_arlen(p_arlen[c]), .m_arsize(p_arsize[c]), .m_arburst(p_arburst[c]),
            .m_arid(p_arid[c]), .m_arvalid(p_arvalid[c]), .m_arready(x_arready[c] && !ar_closed[c]),
            .m_rid(x_rid[c]), .m_rdata(x_rdata[c]), .m_rresp(x_rresp[c]), .m_rlast(x_rlast[c]),
            .m_rvalid(x_rvalid[c] && ab_st != AB_RST), .m_rready(p_rready[c]),
            .lookups(pr_lookups[c]), .lines(pr_lines[c]), .overruns(pr_ovr[c]), .hwm_inflight(pr_hwm[c]),
            .rresp_err(pr_rerr[c]));
        assign o_arvalid[c] = p_arvalid[c] && !ar_closed[c];
        assign o_rready[c]  = ab_st == AB_RST ? 1'b1 : p_rready[c];
    end
    assign read_err = |pr_rerr;

    assign {m3_araddr, m2_araddr, m1_araddr, m0_araddr}     = p_araddr;
    assign {m3_arlen, m2_arlen, m1_arlen, m0_arlen}         = p_arlen;
    assign {m3_arsize, m2_arsize, m1_arsize, m0_arsize}     = p_arsize;
    assign {m3_arburst, m2_arburst, m1_arburst, m0_arburst} = p_arburst;
    assign {m3_arid, m2_arid, m1_arid, m0_arid}             = p_arid;
    assign {m3_arvalid, m2_arvalid, m1_arvalid, m0_arvalid} = o_arvalid;
    assign {m3_rready, m2_rready, m1_rready, m0_rready}     = o_rready;

    // probe counter snapshot: follows the probes while a batch runs and no abort runs; 0 at GO
    always_ff @(posedge clk) begin
        if (!ctl_rst_n || go) begin
            snap_lookups <= '0; snap_lines <= '0; snap_ovr <= '0; snap_hwm <= '0;
        end else if (batch && ab_idle) begin
            snap_lookups <= pr_lookups; snap_lines <= pr_lines; snap_ovr <= pr_ovr; snap_hwm <= pr_hwm;
        end
    end

    // ------------------------------------------------------------------------------- votes and parent RAM
    logic [NVOTE-1:0]               vo_valid, vo_ready, vi_valid, vi_ready, pr_en;
    call_body_t  [NVOTE-1:0]        vo_call;
    logic [NVOTE-1:0][LANE_W-1:0]   vo_lane, vi_lane;
    vote_req_t   [NVOTE-1:0]        vi_req;
    logic [NVOTE-1:0][NODE_BITS-1:0] pr_addr, pr_data;
    logic [NVOTE-1:0]               v_terr, v_derr;

    for (genvar g = 0; g < NVOTE; g++) begin : g_vote
        // round-robin over the engine's lanes (vq_valid alone, carry (c) of Task 9)
        localparam int SW = $clog2(LPE + 1);
        logic [SW-1:0]            rr, sel;
        logic                     any;
        always_comb begin
            any = 1'b0;
            sel = rr;
            for (int k = LPE - 1; k >= 0; k--) begin
                int j;
                j = (int'(rr) + k) % LPE;
                if (vq_valid[g * LPE + j]) begin any = 1'b1; sel = SW'(j); end
            end
        end
        assign vi_valid[g] = any;
        assign vi_req[g]   = vq[g * LPE + int'(sel)];
        assign vi_lane[g]  = LANE_W'(g * LPE + int'(sel));
        for (genvar j = 0; j < LPE; j++) begin : g_vq
            assign vq_ready[g * LPE + j] = vi_ready[g] && any && int'(sel) == j;
        end
        always_ff @(posedge clk) begin
            if (!vote_rst_n[g / 2]) rr <= '0;
            else if (vi_valid[g] && vi_ready[g]) rr <= (int'(sel) == LPE - 1) ? '0 : sel + SW'(1);
        end

        km_vote #(.P(PRL)) u_vote (
            .clk, .rst_n(vote_rst_n[g / 2]), .in_valid(vi_valid[g]), .in_ready(vi_ready[g]), .in_req(vi_req[g]),
            .in_lane(vi_lane[g]), .out_valid(vo_valid[g]), .out_ready(vo_ready[g]), .out_call(vo_call[g]),
            .out_lane(vo_lane[g]), .min_hit_groups(cfg.min_hit_groups), .node_count(cfg.node_count),
            .err_clr(go), .taxon_err(v_terr[g]), .depth_err(v_derr[g]),
            .pr_en(pr_en[g]), .pr_addr(pr_addr[g]), .pr_data(pr_data[g]));

        // the CALL into its lane's call FIFO
        logic rdy;
        always_comb begin
            rdy = 1'b0;
            for (int j = 0; j < LPE; j++) if (vo_lane[g] == LANE_W'(g * LPE + j)) rdy = cw_ready[g * LPE + j];
        end
        assign vo_ready[g] = rdy;
        for (genvar j = 0; j < LPE; j++) begin : g_cw
            assign cw_valid[g * LPE + j] = vo_valid[g] && vo_lane[g] == LANE_W'(g * LPE + j);
            assign cw_data[g * LPE + j]  = vo_call[g];
        end
    end
    assign taxon_err = |v_terr;
    assign depth_err = |v_derr;

    // the TAX write bus, one more register before the copies (Gate 2 P2-7); no write is accepted while BUSY, and a GO comes
    // at least 2 cycles after the last one
    always_ff @(posedge clk) begin
        tax_we_q    <= tax_we;
        tax_waddr_q <= tax_waddr;
        tax_data_q  <= tax_data;
    end

    for (genvar k = 0; k < NCOPY; k++) begin : g_pram
        logic [NODE_BITS-1:0] rd_b;
        km_parent_ram #(.P(PRL)) u_pram (
            .clk, .wr_en(tax_we_q), .wr_addr(tax_waddr_q), .wr_data(tax_data_q),
            .rd_en_a(pr_en[2 * k]), .rd_addr_a(pr_addr[2 * k]), .rd_data_a(pr_data[2 * k]),
            .rd_en_b(2 * k + 1 < NVOTE ? pr_en[(2 * k + 1) % NVOTE] : 1'b0),
            .rd_addr_b(pr_addr[(2 * k + 1) % NVOTE]), .rd_data_b(rd_b));
        if (2 * k + 1 < NVOTE) begin : g_b
            assign pr_data[2 * k + 1] = rd_b;
        end else begin : g_nob
            // verilator lint_off UNUSEDSIGNAL
            wire unused_b = ^rd_b;
            // verilator lint_on UNUSEDSIGNAL
        end
    end

    // ---------------------------------------------------------------------------------------- record merger
    logic               rec_tvalid, rec_tready, rec_tlast;
    logic [AXIS_W-1:0]  rec_tdata;
    logic [AXIS_KW-1:0] rec_tkeep;
    logic [1:0]         rec_ncall, rec_novr, rec_nmal, rec_novs;
    km_rec #(.NLANE(NLANE)) u_rec (
        .clk, .rst_n(io_rst_n), .go, .n_frags(cfg.n_frags), .trace_en(cfg.trace_en),
        .ord_valid, .ord_ready, .ord_lane,
        .cf_valid, .cf_ready, .cf_data, .tf_valid, .tf_ready, .tf_data,
        .m_tdata(rec_tdata), .m_tkeep(rec_tkeep), .m_tlast(rec_tlast), .m_tvalid(rec_tvalid), .m_tready(rec_tready),
        .m_ncall(rec_ncall), .m_novr(rec_novr), .m_nmal(rec_nmal), .m_novs(rec_novs));

    // the output slice: km_rec's beats, closed from the ABORT on; then the closing beat of an aborted batch
    localparam int MOW = AXIS_W + AXIS_KW + 1 + 8;
    logic           mo_in_ready;
    wire            mo_open   = ab_idle && !ab_req;
    wire            tail_push = ab_st == AB_TAIL && tail_due && !m_axis_tvalid;   // u_mout empty: in_ready is 1
    wire  [MOW-1:0] mo_rec    = {rec_tdata, rec_tkeep, rec_tlast, rec_ncall, rec_novr, rec_nmal, rec_novs};
    wire  [MOW-1:0] mo_tail   = {AXIS_W'(KM_ABORT_TAIL), AXIS_KW'(8'hFF), 1'b1, 8'd0};
    assign rec_tready = mo_in_ready && mo_open;
    km_skid #(.WIDTH(MOW)) u_mout (
        .clk, .rst_n(ctl_rst_n), .in_valid(ab_idle ? rec_tvalid && mo_open : tail_push), .in_ready(mo_in_ready),
        .in_data(ab_idle ? mo_rec : mo_tail),
        .out_valid(m_axis_tvalid), .out_ready(m_axis_tready),
        .out_data({m_axis_tdata, m_axis_tkeep, m_axis_tlast, r_ncall, r_novr, r_nmal, r_novs}));

    // ------------------------------------------------------------------------------------------ the window
    wire  in_hs  = s_axis_tvalid && s_axis_tready;
    logic win;                                      // t_start seen in this batch
    wire  in_win = batch && (win || (in_hs && !up_drain));
    assign done      = out_hs && m_axis_tlast;
    assign ev_eng    = in_win;
    assign ev_starve = in_win && s_axis_tready && !s_axis_tvalid;
    assign ev_stall  = in_win && m_axis_tvalid && !m_axis_tready;
    always_ff @(posedge clk) begin
        if (!ctl_rst_n || go || !batch) win <= 1'b0;
        else if (in_hs && !up_drain) win <= 1'b1;
    end

    // per channel, over the same window: cycles with an AR refused, and the reads outstanding (Gate 2; registered). In the
    // window's last cycle every read is back, so the event lost to DONE's freeze is 0.
    always_ff @(posedge clk) begin
        for (int c = 0; c < NCH; c++) begin
            ev_ar_stall[c] <= in_win && o_arvalid[c] && !x_arready[c];
            ev_inflight[c] <= in_win ? outst[c] : '0;
        end
    end

    // --------------------------------------------------------------------------------------- abort sequence
    always_comb begin
        ab_nx = ab_st;
        case (ab_st)
            AB_IDLE: if (ab_req) ab_nx = AB_GATE;
            AB_GATE: if (&ar_closed) ab_nx = AB_RST;
            AB_RST:  if (ab_cnt >= 5'd16 && outst == '0) ab_nx = AB_TAIL;
            default: if (ab_cnt >= 5'd15 && !m_axis_tvalid && !tail_due && s_quiet == 4'd15 && !s_axis_tvalid) ab_nx = AB_IDLE;
        endcase
    end

    always_ff @(posedge clk) begin
        if (!ctl_rst_n) begin
            ab_st <= AB_IDLE;
            eng_aborting <= 1'b0;
            ab_cnt <= '0;
            s_quiet <= '0;
            tail_due <= 1'b0;
            tail_sent <= 1'b0;
            ar_closed <= '0;
            outst <= '0;
        end else begin
            ab_st <= ab_nx;
            eng_aborting <= ab_nx != AB_IDLE;
            if (ab_nx != ab_st)       ab_cnt <= '0;
            else if (ab_cnt != 5'd31) ab_cnt <= ab_cnt + 5'd1;
            if (s_axis_tvalid)         s_quiet <= '0;
            else if (s_quiet != 4'd15) s_quiet <= s_quiet + 4'd1;
            // a batch whose tlast beat leaves in the ABORT's own cycle owes nothing
            if (ab_req)                 tail_due <= batch && !done;
            else if (done || tail_push) tail_due <= 1'b0;
            if (go || ab_req)   tail_sent <= 1'b0;
            else if (tail_push) tail_sent <= 1'b1;
            for (int c = 0; c < NCH; c++)
                outst[c] <= outst[c] + 7'(o_arvalid[c] && x_arready[c]) - 7'(x_rvalid[c] && o_rready[c] && x_rlast[c]);
            if (ab_st == AB_GATE) begin
                for (int c = 0; c < NCH; c++) if (!(p_arvalid[c] && !x_arready[c])) ar_closed[c] <= 1'b1;
            end else if (ab_nx == AB_IDLE) begin
                ar_closed <= '0;
            end
        end
    end

    // verilator lint_off UNUSEDSIGNAL
    wire unused_ok = up_busy;
    // verilator lint_on UNUSEDSIGNAL

`ifndef SYNTHESIS
    // sim only: at DONE every stage has drained (BUSY falls with nothing left in flight, carry 1 of Task 10), and so
    // have every FIFO of the lanes (descriptor, window, event, hash output with the pipeline before it, beat, issue, token,
    // trace, call) and the order FIFO (carry M4)
    logic done_q;
    logic [NLANE-1:0] lane_held;
    for (genvar i = 0; i < NLANE; i++) begin : g_held
        assign lane_held[i] = |g_lane[i].u_lane.u_tokq.u_beatq.count || |g_lane[i].u_lane.u_tokq.u_issq.count
                              || |g_lane[i].u_lane.u_tokq.u_tokq.count || |g_lane[i].u_lane.u_trace.count
                              || |g_lane[i].u_lane.u_call.count
                              || |g_lane[i].u_lane.u_lbuf.u_desc.count || |g_lane[i].u_lane.u_lbuf.u_wf.count
                              || |g_lane[i].u_lane.u_events.count
                              || |g_lane[i].u_lane.g_hash[0].u_hash.u_obuf.count || |g_lane[i].u_lane.g_hash[0].u_hash.inflight
                              || |g_lane[i].u_lane.g_hash[1].u_hash.u_obuf.count || |g_lane[i].u_lane.g_hash[1].u_hash.inflight;
    end
    always_ff @(posedge clk) begin
        done_q <= ctl_rst_n && done && batch && !ab_req;
        if (ctl_rst_n && done_q && (|iss_valid || |prq_valid || |prs_valid || |ret_valid || |vq_valid || |cf_valid || |tf_valid
                       || up_valid || ord_valid || |vo_valid || outst != '0 || rec_tvalid || m_axis_tvalid
                       || |lane_held || |u_disp.u_ord.count))
            $fatal(1, "km_top: DONE with work in flight (iss %b prq %b prs %b ret %b vq %b cf %b tf %b up %b ord %b vo %b rec %b out %b lane FIFOs %b order FIFO %0d)",
                   iss_valid, prq_valid, prs_valid, ret_valid, vq_valid, cf_valid, tf_valid, up_valid, ord_valid,
                   vo_valid, rec_tvalid, m_axis_tvalid, lane_held, u_disp.u_ord.count);
    end

    // sim only: every engine reset copy is 0 when an abort leaves AB_RST, and 1 when it returns to AB_IDLE
    wire [NLANE+NCH+NVR+1:0] eng_rst_all = {io_rst_n, net_rst_n, vote_rst_n, probe_rst_n, lane_rst_n};
    always_ff @(posedge clk) begin
        if (ctl_rst_n && ab_st == AB_RST && ab_nx == AB_TAIL && |eng_rst_all)
            $fatal(1, "km_top: AB_RST ends with a block not in reset (%b)", eng_rst_all);
        if (ctl_rst_n && ab_st == AB_TAIL && ab_nx == AB_IDLE && !(&eng_rst_all))
            $fatal(1, "km_top: the abort ends with a block still in reset (%b)", eng_rst_all);
    end
`endif

endmodule

`default_nettype wire
