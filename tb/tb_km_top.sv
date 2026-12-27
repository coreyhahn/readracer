// SPDX-License-Identifier: Apache-2.0
// tb_km_top (kmer Gate 1 Task 10): the whole engine, km_top, against the committed vector sets and the directed cases
// of ref/gen_directed.py (docs/rtl.md §2.3, §2.5, §6.4, §9.3; arch.md §10; PLAN_GATE1.md Review Focus 1-5).
//
// DUT km_top #(NLANE, NVOTE, NHM) with four km_axi_rd_bfm memories (Task 4), one per channel, each holding its
// channel's image (img_c<c>.txt) at BASE_c; CSRs (csr.txt) and the parent array (parent.txt) are written through
// AXI-Lite. Memory models (docs/rtl.md §9.3, Review Focus 1):
//   M0 in order, latency 20;  M1 in order, latency 50-400;  M2 M1 + ID reordering;  M3 M2 + AR and R gaps 12.5 %.
// Seed 0 takes the output at once; seed 1 back-pressures it 30 % of the cycles.
//
// Runs (plusargs):
//   +run=set +set=<s> +model=<m>   one set, both seeds; per database (the edge set's two run one after the other,
//                                   K-31(5)): the cases as one batch with TRACE_EN 1 and 0, and as 3 shuffled sub-batches
//                                   with TRACE_EN 0 and 1 (read_index restarts at 0 in every batch);
//   +run=all +model=<m> [+seeds=n] the five sets in one simulation (the NL = 16 runs);
//   +run=dir +dir=<d>              one directed case (below).
//
// Checked per batch, each with $fatal:
//   - km_mon (ports only): every CALL / TRACE / END record exactly, in fragment order; output beat packing, tkeep,
//     tlast; AXI-Stream stability; every AR in its slice (no AR at or beyond BASE_c + S_c * 64), ARLEN 0;
//   - per fragment, the multiset of (channel, home cell, cells probed): a lookup is attributed to its fragment from the
//     lane's buffer commits (km_dispatch's lb_cv, in fragment order) and the lane's issue handshakes (the lane issues
//     its fragments' lookups in order), its home from the probe request (channel, local line, off, L_c), its cells
//     from the probe result (hierarchical reads of km_top's internal links; km_mon stays port-only);
//   - the lines each channel read (km_mon's multiset of local lines) equal the expected lines of those lookups
//     (lines home_line .. (home + cells - 1) / 16, arch.md §10.4); unloaded-line reads 0 (the BFMs' counters);
//   - every input beat taken, none extra; STATUS = DONE plus the expected sticky errors; the counters: FRAGS_IN =
//     CALLS_OUT = N, BASES, OVERRUN / MALFORMED / OVERSIZE from the expected flags, LOOKUPS[c] / LINES[c] the multiset
//     sums, PROBE_OVR[c] expected, 1 <= PROBE_HWM[c] <= 64, ENG_CYC / IN_STARVE / OUT_STALL / AR_STALL[c] / INFLIGHT[c]
//     equal to km_mon's port measurements; GO_COUNT, T_GO, UPTIME, MAGIC, VERSION, SCRATCH.
// Directed (+dir): malformed_mix oversize probe_overrun taxon_err depth_err (gen_directed sets, TRACE 1 under M3 with
//   back-pressure, then TRACE 0 under M1); long_trace (fragment 0 holds 1,394 TRACE records: the output is held until
//   the input has stalled 3,000 cycles with the head lane's 1,024-entry trace FIFO full, then released; back-pressure
//   cycles on that FIFO counted); long_probe (39-cell probes, the head one among them, the same hold);
//   two_batches (GO twice back to back; the first with an early tlast, an SLVERR line, refused writes while BUSY);
//   empty_batch (N_FRAGS = 0 twice, a beat offered meanwhile is not taken); abort (a stream cut short leaves BUSY,
//   ABORT recovers it; an ABORT mid-batch with reads outstanding; then a clean batch); csr (shell registers, write
//   strobes, refused NODE_COUNT / S_c, TAX_ADDR auto-increment, unmapped reads).
//   Gate 2: abort_hold (ABORT with the output not ready and one or two beats held: each stays until taken, then the closing
//   beat, BUSY until that is taken); abort_last (ABORT while the batch's own tlast beat is offered, and accepted 3 cycles
//   before to 2 cycles after the cycle it is taken: one tlast beat, never a closing beat); abort_drain (40 input beats
//   arrive during the abort); abort_random (200 ABORTs at random cycles, each followed by a GO in the first cycle after
//   BUSY reads 0, or in the first cycle after eng_aborting falls); calib_gate (a GO refused with CALIB 0x7).
//   abort_push (ab_req in each of the cycles -4 .. +4 around the push of the batch's tlast beat into u_mout, with the output
//   ready, not ready for that beat, and not ready from the beat before it: own tlast beat after the push, else the closing beat).
//   Every run starts with an AXI-Lite write and a read offered from the first cycle with rst_n 1.
// Testbench discipline: drive at negedge, sample at negedge + 1 (after the drives: the values the next posedge uses);
// one writer per variable; every wait has a budget; bus work in server processes (p_seq executes the operations
// p_ctrl requests).

`default_nettype none

// testbench locals: loop indices and parsed fields are wider than the bits used
// verilator lint_off UNUSEDSIGNAL
// Task 13: -DKM_RATE_BFM replaces the four memory models by km_rate_bfm (fixed latency, token-bucket rate) and
// -DKM_PERF adds the throughput monitor (km_perf.svh) and +run=perf; neither changes any other build.
`ifdef KM_RATE_BFM
`define KM_BFM km_rate_bfm
`else
`define KM_BFM km_axi_rd_bfm
`endif

module tb_km_top;
    import km_pkg::*;

    parameter int NLANE = 4;
    parameter int NVOTE = 2;
    parameter int NHM   = 1;
    localparam logic [31:0] VER = 32'hC0DE_0A10;
    // sizes of the loaded set (Task 13's throughput sets need larger ones: -GMAXF=... -GMAXFW=... on the build)
    parameter int MAXF  = 4096;           // fragments of a loaded set
    parameter int MAXFW = 1 << 16;        // their 64-bit words
    parameter int MAXT  = 1 << 16;        // trace records
    parameter int MAXL  = 1 << 16;        // expected lookups
    parameter int MAXB  = 1 << 15;        // input beats of a batch
    parameter int MAXW  = 1 << 17;        // output words of a batch
    localparam int NTG   = NLANE * TAGS;
    localparam int BATCH_BUDGET = 8000000;
    localparam int HOLD_STALL = 3000;

    // ------------------------------------------------------------------------------------------------- DUT
    logic clk = 1'b0, rst_n = 1'b0, bfm_rst_n = 1'b0;
    initial forever #2 clk = ~clk;

    logic [15:0] awaddr = '0, araddr_l = '0;
    logic        awvalid = 1'b0, wvalid = 1'b0, bready = 1'b1, arvalid_l = 1'b0, rready_l = 1'b1;
    logic [31:0] wdata = '0;
    logic [3:0]  wstrb = '0;
    logic        awready, wready, bvalid, arready_l, rvalid_l;
    logic [1:0]  bresp, rresp_l;
    logic [31:0] rdata_l;

    logic [AXIS_W-1:0]  s_tdata = '0;
    logic [AXIS_KW-1:0] s_tkeep = '0;
    logic               s_tlast = 1'b0, s_tvalid = 1'b0, s_tready;
    logic [AXIS_W-1:0]  m_tdata;
    logic [AXIS_KW-1:0] m_tkeep;
    logic               m_tlast, m_tvalid, m_tready = 1'b0;

    logic [NCH-1:0][ADDR_W-1:0] ar_addr;
    logic [NCH-1:0][7:0]        ar_len;
    logic [NCH-1:0][2:0]        ar_size;
    logic [NCH-1:0][1:0]        ar_burst;
    logic [NCH-1:0][CTX_W-1:0]  ar_id, r_id;
    logic [NCH-1:0]             ar_valid, ar_ready, r_valid, r_ready, r_last;
    logic [NCH-1:0][AXI_DW-1:0] r_data;
    logic [NCH-1:0][1:0]        r_resp;

    logic [3:0]                 calib = 4'hF;            // p_ctrl
    logic                       eng_aborting;

    km_top #(.NLANE(NLANE), .NVOTE(NVOTE), .NHM(NHM), .VERSION(VER)) u_dut (
        .clk, .rst_n, .calib_in(calib), .eng_aborting,
        .s_axil_awaddr(awaddr), .s_axil_awvalid(awvalid), .s_axil_awready(awready),
        .s_axil_wdata(wdata), .s_axil_wstrb(wstrb), .s_axil_wvalid(wvalid), .s_axil_wready(wready),
        .s_axil_bresp(bresp), .s_axil_bvalid(bvalid), .s_axil_bready(bready),
        .s_axil_araddr(araddr_l), .s_axil_arvalid(arvalid_l), .s_axil_arready(arready_l),
        .s_axil_rdata(rdata_l), .s_axil_rresp(rresp_l), .s_axil_rvalid(rvalid_l), .s_axil_rready(rready_l),
        .s_axis_tdata(s_tdata), .s_axis_tkeep(s_tkeep), .s_axis_tlast(s_tlast), .s_axis_tvalid(s_tvalid),
        .s_axis_tready(s_tready),
        .m_axis_tdata(m_tdata), .m_axis_tkeep(m_tkeep), .m_axis_tlast(m_tlast), .m_axis_tvalid(m_tvalid),
        .m_axis_tready(m_tready),
        .m0_araddr(ar_addr[0]), .m0_arlen(ar_len[0]), .m0_arsize(ar_size[0]), .m0_arburst(ar_burst[0]),
        .m0_arid(ar_id[0]), .m0_arvalid(ar_valid[0]), .m0_arready(ar_ready[0]), .m0_rid(r_id[0]),
        .m0_rdata(r_data[0]), .m0_rresp(r_resp[0]), .m0_rlast(r_last[0]), .m0_rvalid(r_valid[0]), .m0_rready(r_ready[0]),
        .m1_araddr(ar_addr[1]), .m1_arlen(ar_len[1]), .m1_arsize(ar_size[1]), .m1_arburst(ar_burst[1]),
        .m1_arid(ar_id[1]), .m1_arvalid(ar_valid[1]), .m1_arready(ar_ready[1]), .m1_rid(r_id[1]),
        .m1_rdata(r_data[1]), .m1_rresp(r_resp[1]), .m1_rlast(r_last[1]), .m1_rvalid(r_valid[1]), .m1_rready(r_ready[1]),
        .m2_araddr(ar_addr[2]), .m2_arlen(ar_len[2]), .m2_arsize(ar_size[2]), .m2_arburst(ar_burst[2]),
        .m2_arid(ar_id[2]), .m2_arvalid(ar_valid[2]), .m2_arready(ar_ready[2]), .m2_rid(r_id[2]),
        .m2_rdata(r_data[2]), .m2_rresp(r_resp[2]), .m2_rlast(r_last[2]), .m2_rvalid(r_valid[2]), .m2_rready(r_ready[2]),
        .m3_araddr(ar_addr[3]), .m3_arlen(ar_len[3]), .m3_arsize(ar_size[3]), .m3_arburst(ar_burst[3]),
        .m3_arid(ar_id[3]), .m3_arvalid(ar_valid[3]), .m3_arready(ar_ready[3]), .m3_rid(r_id[3]),
        .m3_rdata(r_data[3]), .m3_rresp(r_resp[3]), .m3_rlast(r_last[3]), .m3_rvalid(r_valid[3]), .m3_rready(r_ready[3]));

    int unsigned bfm_unl [NCH], bfm_ar [NCH], bfm_beats [NCH], bfm_gaps [NCH];
    `KM_BFM #(.SEED(1)) u_bfm0 (.clk, .rst_n(bfm_rst_n),
        .araddr(ar_addr[0]), .arlen(ar_len[0]), .arid(ar_id[0]), .arsize(ar_size[0]), .arburst(ar_burst[0]),
        .arvalid(ar_valid[0]), .arready(ar_ready[0]), .rid(r_id[0]), .rdata(r_data[0]), .rresp(r_resp[0]),
        .rlast(r_last[0]), .rvalid(r_valid[0]), .rready(r_ready[0]),
        .n_unloaded_reads(bfm_unl[0]), .n_ar_accepted(bfm_ar[0]), .n_beats_sent(bfm_beats[0]), .n_rgap_cycles(bfm_gaps[0]));
    `KM_BFM #(.SEED(2)) u_bfm1 (.clk, .rst_n(bfm_rst_n),
        .araddr(ar_addr[1]), .arlen(ar_len[1]), .arid(ar_id[1]), .arsize(ar_size[1]), .arburst(ar_burst[1]),
        .arvalid(ar_valid[1]), .arready(ar_ready[1]), .rid(r_id[1]), .rdata(r_data[1]), .rresp(r_resp[1]),
        .rlast(r_last[1]), .rvalid(r_valid[1]), .rready(r_ready[1]),
        .n_unloaded_reads(bfm_unl[1]), .n_ar_accepted(bfm_ar[1]), .n_beats_sent(bfm_beats[1]), .n_rgap_cycles(bfm_gaps[1]));
    `KM_BFM #(.SEED(3)) u_bfm2 (.clk, .rst_n(bfm_rst_n),
        .araddr(ar_addr[2]), .arlen(ar_len[2]), .arid(ar_id[2]), .arsize(ar_size[2]), .arburst(ar_burst[2]),
        .arvalid(ar_valid[2]), .arready(ar_ready[2]), .rid(r_id[2]), .rdata(r_data[2]), .rresp(r_resp[2]),
        .rlast(r_last[2]), .rvalid(r_valid[2]), .rready(r_ready[2]),
        .n_unloaded_reads(bfm_unl[2]), .n_ar_accepted(bfm_ar[2]), .n_beats_sent(bfm_beats[2]), .n_rgap_cycles(bfm_gaps[2]));
    `KM_BFM #(.SEED(4)) u_bfm3 (.clk, .rst_n(bfm_rst_n),
        .araddr(ar_addr[3]), .arlen(ar_len[3]), .arid(ar_id[3]), .arsize(ar_size[3]), .arburst(ar_burst[3]),
        .arvalid(ar_valid[3]), .arready(ar_ready[3]), .rid(r_id[3]), .rdata(r_data[3]), .rresp(r_resp[3]),
        .rlast(r_last[3]), .rvalid(r_valid[3]), .rready(r_ready[3]),
        .n_unloaded_reads(bfm_unl[3]), .n_ar_accepted(bfm_ar[3]), .n_beats_sent(bfm_beats[3]), .n_rgap_cycles(bfm_gaps[3]));

    int batch = 0;                           // written by p_seq only
    km_mon #(.MAXW(MAXW)) u_mon (
        .clk, .batch, .s_tvalid, .s_tready, .m_tdata, .m_tkeep, .m_tlast, .m_tvalid, .m_tready,
        .araddr(ar_addr), .arlen(ar_len), .arsize(ar_size), .arburst(ar_burst), .arvalid(ar_valid),
        .arready(ar_ready), .rvalid(r_valid), .rready(r_ready), .rlast(r_last),
        .eng_aborting);

    // internal links read by the lookup monitor and the coverage monitor (never by km_mon)
    logic [NLANE-1:0] mon_trbp;
    for (genvar i = 0; i < NLANE; i++) begin : g_lmon
        assign mon_trbp[i] = u_dut.g_lane[i].u_lane.tr_valid && !u_dut.g_lane[i].u_lane.tr_ready;
    end

    // -------------------------------------------------------------------------------------- the loaded data
    // fragments of the loaded set (written by p_seq's loader only; read by everyone between loads)
    string        f_name [MAXF];
    int           f_db [MAXF], f_n [MAXF], f_w0 [MAXF], f_nw [MAXF], f_t0 [MAXF], f_tn [MAXF], f_l0 [MAXF], f_ln [MAXF];
    logic [15:0]  f_flags [MAXF];
    call_body_t   f_call [MAXF];
    logic [63:0]  w_data [MAXFW];
    logic [63:0]  t_rec [MAXT];
    int           x_ch [MAXL], x_cells [MAXL];
    logic [31:0]  x_home [MAXL];
    int           nf = 0, nwd = 0, ntr = 0, nlk = 0;
    // databases of the loaded set
    string        d_name [4];
    int           ndb = 0;
    logic [63:0]  d_csr [4][12];             // tbprep.CSR_NAMES order: C M MAH VMASK L1 L2 L3 S0 S1 S2 S3 NODE_COUNT
    // expect.txt of a directed set
    int           x_povr [NCH];
    int           x_sterr = 0, x_head_trace = 0, x_head_cells = 0, x_nfrags = -1;

    // ---------------------------------------------------------------------------- requests p_ctrl -> p_seq
    localparam int OP_LOAD = 1, OP_DB = 2, OP_MODEL = 3, OP_BATCH = 4, OP_WR = 5, OP_RD = 6, OP_IDLE = 7;
    int          op_req = 0, op_kind = 0;
    string       op_str;
    int          op_a = 0, op_b = 0;
    logic [15:0] op_addr = '0;
    logic [31:0] op_data = '0;
    logic [3:0]  op_strb = 4'hF;
    // batch options (p_ctrl)
    int          bl [MAXF];                  // fragment ids, batch order
    int          bl_n = 0;
    bit          rq_trace = 1'b1;
    int          rq_bp = 0;                  // output back-pressure, per mille
    int          rq_hold = 0;                // 1: hold the output until the input stalls HOLD_STALL cycles
    int          rq_gap = 50;                // input bubbles, per mille of the beats
    int          rq_early = -1;              // a beat (index) that also carries tlast
    int          rq_abort = 0;               // 1: stream cut at rq_cut beats, then ABORT; 2: ABORT mid-batch;
                                             // 3: output held, ABORT rq_cut cycles after a beat is offered (-1: once u_mout is full);
                                             // 4: ABORT around the handshake of the batch's tlast beat (rq_aboff);
                                             // 5: ABORT with rq_abin input beats still arriving;
                                             // 7: ABORT rq_cut cycles (-4 .. 4) after the tlast beat's push into u_mout, with
                                             //    the output ready for all but the last rq_aboff beats (0-2);
                                             // 6: ABORT rq_cut cycles after GO, then GO again at once (the same batch, clean)
    int          rq_cut = 0;
    int          rq_aboff = 0;               // mode 4: -1 ABORT with the beat held, -2 with it held behind another beat,
                                             // else the cycle (1-8) it is let go;
                                             // mode 6: 0 GO after STATUS reads BUSY 0, 1 GO at the fall of eng_aborting
    int          rq_abin = 0;                // input beats taken during the abort before the stream stops
    bit          rq_late = 1'b0;             // the batch's last beat has tlast 0: FRAMING_ERR, the engine drains to a tlast
    int          rq_pre = 0;                 // drain beats (ending in tlast) sent ahead of this batch's beats, after its GO
    bit          rq_busyw = 1'b0;            // refused writes while BUSY
    bit          rq_slverr = 1'b0;           // SLVERR on one line the batch reads
    int          rq_sterr = 0;               // STATUS sticky bits expected besides DONE
    // results (p_seq)
    int          op_ack = 0;
    logic [31:0] op_rdata;
    int          st_batches = 0, st_frags = 0, st_words = 0, st_lookups = 0;
    longint      st_cycles = 0;
    int          st_holds = 0, st_trbp_max = 0, st_full_lanes_min = 1 << 30, st_aborts = 0, st_abort_out = 0;
    int          st_maxcells = 0, st_slverr = 0, st_busyw = 0, st_axl_w = 0, st_axl_r = 0, st_quiet = 0;
    longint      st_arstall = 0, st_inflight = 0;
    int          st_fill = 0;                // abort_hold: cycles from the first beat offered to a full slice
    int          st_abstat = 0;              // STATUS values checked right after an abort
    int          sweep_ref = 0;              // abort_push: cycle of the tlast beat's push after GO, learnt (p_ctrl)
    int          sw_own [3] = '{0, 0, 0}, sw_tail [3] = '{0, 0, 0}, sw_held = 0;
    bit          ab_gt = 1'b0;
    int          st_tails = 0, st_abidle = 0, st_offs = 0, st_held = 0, st_abin = 0;   // st_offs: bit (ABORT cycle - tlast cycle + 4) seen

    task automatic op(input int kind);
        int k;
        op_kind = kind;
        op_req++;
        k = 0;
        while (op_ack != op_req) begin
            @(negedge clk);
            k++;
            if (k > 50000000) $fatal(1, "tb: operation %0d did not finish", kind);
        end
    endtask

    task automatic wr(input logic [15:0] a, input logic [31:0] d);
        op_addr = a; op_data = d; op_strb = 4'hF;
        op(OP_WR);
    endtask

    task automatic rd(input logic [15:0] a, output logic [31:0] d);
        op_addr = a;
        op(OP_RD);
        d = op_rdata;
    endtask

    task automatic expect_rd(input logic [15:0] a, input logic [31:0] want, input string what);
        logic [31:0] d;
        rd(a, d);
        if (d != want) $fatal(1, "tb: %s: CSR 0x%04h reads %h, expected %h", what, a, d, want);
    endtask

    // ----------------------------------------------------------------------------- input stream (p_in)
    logic [AXIS_W-1:0]  in_d [MAXB];
    logic [AXIS_KW-1:0] in_k [MAXB];
    bit                 in_l [MAXB];
    int                 in_n = 0, in_gap = 0;     // p_seq
    int                 in_req = 0;               // p_seq
    int                 in_ab_max = 0;            // p_seq: beats handed over during an abort before the stream stops
    bit                 in_offer = 1'b0;          // p_ctrl
    int                 in_ack = 0;               // p_in
    initial begin : p_in
        // an abort stops the stream once in_ab_max beats were taken during it; an offered beat is never withdrawn
        int idx, cur, abn;
        bit hs, hs_ab, kill_seen;
        idx = 0; cur = 0; hs = 1'b0; hs_ab = 1'b0; abn = 0; kill_seen = 1'b0;
        forever begin
            @(negedge clk);
            if (hs) idx++;
            if (hs_ab) abn++;
            if (in_req != cur) begin cur = in_req; idx = 0; abn = 0; kill_seen = 1'b0; end
            else if (eng_aborting && abn >= in_ab_max) kill_seen = 1'b1;
            if (cur != in_ack && (idx >= in_n || (kill_seen && (!s_tvalid || hs)))) in_ack = cur;
            if (idx < in_n && cur != in_ack) begin
                if (s_tvalid && !hs) begin
                    // offered and not taken: offered again unchanged
                end else if (($urandom % 1000) < in_gap) begin
                    s_tvalid = 1'b0;
                end else begin
                    s_tvalid = 1'b1;
                    s_tdata = in_d[idx];
                    s_tkeep = in_k[idx];
                    s_tlast = in_l[idx];
                end
            end else if (in_offer && cur == in_ack) begin
                // a beat offered with no batch running (empty_batch): it must not be taken
                s_tvalid = 1'b1;
                s_tdata = in_d[0];
                s_tkeep = '1;
                s_tlast = 1'b0;
            end else begin
                s_tvalid = 1'b0;
            end
            #1;
            hs = s_tvalid && s_tready;
            hs_ab = hs && eng_aborting;
            if (hs && in_offer && cur == in_ack) $fatal(1, "tb: a beat offered with no batch running was taken");
        end
    end

    // ------------------------------------------------------------------------- output back-pressure (p_bp)
    int bp_pm = 0;            // p_seq
    bit bp_hold = 1'b0;       // p_seq
    int bp_allow = 0;         // p_seq: with bp_hold, output beats of the batch that may be taken
    int bp_taken = 0;         // p_bp: output beats taken in this batch
    initial begin : p_bp
        int lb;
        lb = -1;
        forever begin
            @(negedge clk);
            if (batch != lb) begin lb = batch; bp_taken = 0; end
            m_tready = bp_hold ? bp_taken < bp_allow : ($urandom % 1000) >= bp_pm;
            #1;
            if (m_tvalid && m_tready) bp_taken++;
        end
    end

    // ------------------------------------------------- cycles since GO of the tlast beat at u_mout, and of ab_req (p_push)
    int pu_t = 0;             // cycles since the last accepted GO
    int pu_seen = -1;         // km_rec offers the tlast beat to u_mout (first cycle)
    int pu_push = -1;         // u_mout takes it
    int pu_ab = -1;           // ab_req
    int n_abreq = 0;          // ab_req pulses, never cleared
    initial begin : p_push
        forever begin
            @(negedge clk);
            #1;
            pu_t++;
            if (u_dut.go) begin pu_t = 0; pu_seen = -1; pu_push = -1; pu_ab = -1; end
            if (u_dut.rec_tvalid && u_dut.rec_tlast && pu_seen < 0) pu_seen = pu_t;
            if (u_dut.rec_tvalid && u_dut.rec_tlast && u_dut.rec_tready) pu_push = pu_t;
            if (u_dut.ab_req) begin pu_ab = pu_t; n_abreq++; end
        end
    end

    // ---------------------------------------------------------------------- AXI-Lite master (part of p_seq)
    // axl_rand (p_ctrl): AW and W each delayed 0-3 cycles (either may come first), BREADY / RREADY random 50 %
    bit axl_rand = 1'b0;
    task automatic axl_wr(input logic [15:0] a, input logic [31:0] d, input logic [3:0] s);
        bit aw_done, w_done;
        int k, daw, dw;
        daw = axl_rand ? int'($urandom % 4) : 0;
        dw  = axl_rand ? int'($urandom % 4) : 0;
        aw_done = 1'b0; w_done = 1'b0; k = 0;
        forever begin
            @(negedge clk);
            awaddr = a; wdata = d; wstrb = s;
            awvalid = !aw_done && k >= daw;
            wvalid  = !w_done && k >= dw;
            bready  = axl_rand ? 1'($urandom % 2) : 1'b1;
            #1;
            if (bvalid && bready) begin
                if (bresp != 2'b00) $fatal(1, "tb: AXI-Lite write 0x%04h: BRESP %0d", a, bresp);
                if (!(aw_done && w_done)) $fatal(1, "tb: AXI-Lite write 0x%04h: B before AW and W", a);
                break;
            end
            if (awvalid && awready) aw_done = 1'b1;
            if (wvalid && wready) w_done = 1'b1;
            k++;
            if (k > 400) $fatal(1, "tb: AXI-Lite write 0x%04h: no response in 400 cycles", a);
        end
        @(negedge clk);
        awvalid = 1'b0; wvalid = 1'b0; bready = 1'b1;
        if (axl_rand) st_axl_w++;
    endtask

    task automatic axl_rd(input logic [15:0] a, output logic [31:0] d);
        bit ar_done;
        int k;
        ar_done = 1'b0; k = 0;
        forever begin
            @(negedge clk);
            araddr_l = a;
            arvalid_l = !ar_done;
            rready_l = axl_rand ? 1'($urandom % 2) : 1'b1;
            #1;
            if (rvalid_l && rready_l) begin
                if (rresp_l != 2'b00) $fatal(1, "tb: AXI-Lite read 0x%04h: RRESP %0d", a, rresp_l);
                if (!ar_done) $fatal(1, "tb: AXI-Lite read 0x%04h: R before AR", a);
                d = rdata_l;
                break;
            end
            if (arvalid_l && arready_l) ar_done = 1'b1;
            k++;
            if (k > 400) $fatal(1, "tb: AXI-Lite read 0x%04h: no response in 400 cycles", a);
        end
        @(negedge clk);
        arvalid_l = 1'b0; rready_l = 1'b1;
        if (axl_rand) st_axl_r++;
    endtask

    // a 64-bit counter (LO then HI; read only while it is frozen)
    task automatic axl_rd64(input logic [15:0] a, output logic [63:0] v);
        logic [31:0] lo, hi;
        axl_rd(a, lo);
        axl_rd(a + 16'd4, hi);
        v = {hi, lo};
    endtask

    // every counter, in a fixed order (for the frozen-at-ABORT check)
    localparam int NCNT = 9 + 6 * NCH;
    task automatic read_counters(output logic [63:0] v [NCNT]);
        logic [31:0] w;
        axl_rd64(CSR_ENG_CYC, v[0]);
        axl_rd64(CSR_IN_STARVE, v[1]);
        axl_rd64(CSR_OUT_STALL, v[2]);
        axl_rd64(CSR_BASES, v[3]);
        axl_rd(CSR_FRAGS_IN, w);  v[4] = 64'(w);
        axl_rd(CSR_CALLS_OUT, w); v[5] = 64'(w);
        axl_rd(CSR_OVERRUN, w);   v[6] = 64'(w);
        axl_rd(CSR_MALFORMED, w); v[7] = 64'(w);
        axl_rd(CSR_OVERSIZE, w);  v[8] = 64'(w);
        for (int c = 0; c < NCH; c++) begin
            axl_rd64(CSR_LOOKUPS0 + 16'(8 * c), v[9 + c]);
            axl_rd64(CSR_LINES0 + 16'(8 * c), v[9 + NCH + c]);
            axl_rd(CSR_PROBE_OVR0 + 16'(4 * c), w); v[9 + 2 * NCH + c] = 64'(w);
            axl_rd(CSR_PROBE_HWM0 + 16'(4 * c), w); v[9 + 3 * NCH + c] = 64'(w);
            axl_rd64(CSR_AR_STALL0 + 16'(8 * c), v[9 + 4 * NCH + c]);
            axl_rd64(CSR_INFLIGHT0 + 16'(8 * c), v[9 + 5 * NCH + c]);
        end
    endtask

    // ---------------------------------------------------------------------- lookup monitor (p_look)
    // results (written only here)
    int          lk_iss [MAXF];          // lookups issued per batch position
    bit          x_used [MAXL];
    int          lk_done = 0, lk_maxcells = 0, lk_n39 = 0, head_lane = -1, com_n = 0;
    int          sb [MAXF];              // the running batch's fragment ids (p_seq)
    int          sb_n = 0;               // (p_seq)
    logic [LINE_W-1:0] cur_l [NCH];      // L_0 = 0, L1..L3 of the running database (p_seq)
    initial begin : p_look
        int lq [NLANE][MAXF];
        int lq_h [NLANE], lq_t [NLANE];
        int tag_pos [NTG], rq_ch [NTG];
        bit tag_busy [NTG], rq_seen [NTG];
        logic [31:0] rq_home [NTG];
        int lb;
        lb = -1;
        forever begin
            @(negedge clk);
            #1;
            if (batch != lb) begin
                lb = batch;
                for (int i = 0; i < NLANE; i++) begin lq_h[i] = 0; lq_t[i] = 0; end
                for (int t = 0; t < NTG; t++) begin tag_busy[t] = 1'b0; rq_seen[t] = 1'b0; end
                for (int p = 0; p < sb_n; p++) begin
                    lk_iss[p] = 0;
                    for (int j = 0; j < f_ln[sb[p]]; j++) x_used[f_l0[sb[p]] + j] = 1'b0;
                end
                lk_done = 0; lk_maxcells = 0; lk_n39 = 0; head_lane = -1; com_n = 0;
            end
            if (!rst_n) continue;
            // buffer commits: one per fragment, in fragment order
            for (int i = 0; i < NLANE; i++) if (u_dut.lb_cv[i]) begin
                if (com_n >= sb_n) $fatal(1, "tb: commit %0d beyond the batch's %0d fragments", com_n, sb_n);
                if (com_n == 0) head_lane = i;
                lq[i][lq_t[i]] = com_n;
                lq_t[i]++;
                com_n++;
            end
            // probe results
            for (int c = 0; c < NCH; c++) if (u_dut.prs_valid[c] && u_dut.prs_ready[c]) begin
                int ti, fid, hit;
                ti = int'(u_dut.prs_tag[c][RT_W-1:TAG_W]) * TAGS + int'(u_dut.prs_tag[c][TAG_W-1:0]);
                if (ti >= NTG || !tag_busy[ti] || !rq_seen[ti] || rq_ch[ti] != c)
                    $fatal(1, "tb: ch%0d result for tag %h not requested on this channel", c, u_dut.prs_tag[c]);
                fid = sb[tag_pos[ti]];
                hit = -1;
                for (int j = 0; j < f_ln[fid]; j++)
                    if (hit < 0 && !x_used[f_l0[fid] + j] && x_ch[f_l0[fid] + j] == c && x_home[f_l0[fid] + j] == rq_home[ti]
                        && x_cells[f_l0[fid] + j] == int'(u_dut.prs_cells[c])) hit = f_l0[fid] + j;
                if (hit < 0) $fatal(1, "tb: batch %0d fragment %0d (%s): lookup (ch %0d, home %0d, cells %0d) not in its multiset",
                                    batch, tag_pos[ti], f_name[fid], c, rq_home[ti], u_dut.prs_cells[c]);
                x_used[hit] = 1'b1;
                if (int'(u_dut.prs_cells[c]) > lk_maxcells) lk_maxcells = int'(u_dut.prs_cells[c]);
                if (x_head_cells != 0 && int'(u_dut.prs_cells[c]) == x_head_cells) lk_n39++;
                tag_busy[ti] = 1'b0;
                lk_done++;
            end
            // probe requests
            for (int c = 0; c < NCH; c++) if (u_dut.prq_valid[c] && u_dut.prq_ready[c]) begin
                int ti;
                ti = int'(u_dut.prq_tag[c][RT_W-1:TAG_W]) * TAGS + int'(u_dut.prq_tag[c][TAG_W-1:0]);
                if (ti >= NTG || !tag_busy[ti] || rq_seen[ti])
                    $fatal(1, "tb: ch%0d request for tag %h not issued, or requested twice", c, u_dut.prq_tag[c]);
                rq_seen[ti] = 1'b1;
                rq_ch[ti] = c;
                rq_home[ti] = ((c == 0 ? 32'd0 : 32'(cur_l[c])) + 32'(u_dut.prq_ll[c])) * 32'd16 + 32'(u_dut.prq_off[c]);
            end
            // lane issues: the lane's fragments in order
            for (int i = 0; i < NLANE; i++) if (u_dut.iss_valid[i] && u_dut.iss_ready[i]) begin
                int p, ti, k;
                k = 0;
                while (lq_h[i] < lq_t[i] && lk_iss[lq[i][lq_h[i]]] >= f_ln[sb[lq[i][lq_h[i]]]]) begin
                    lq_h[i]++;
                    k++;
                    if (k > MAXF) $fatal(1, "tb: lane queue walk");
                end
                if (lq_h[i] == lq_t[i]) $fatal(1, "tb: batch %0d lane %0d issued a lookup with no fragment owing one", batch, i);
                p = lq[i][lq_h[i]];
                lk_iss[p]++;
                ti = i * TAGS + int'(u_dut.iss[i].tag);
                if (tag_busy[ti]) $fatal(1, "tb: lane %0d tag %0d issued while outstanding", i, u_dut.iss[i].tag);
                tag_busy[ti] = 1'b1;
                rq_seen[ti] = 1'b0;
                tag_pos[ti] = p;
            end
        end
    end

    // --------------------------------------------------------------------------- coverage monitor (p_cov)
    int cov_stall = 0, cov_trbp = 0, cov_full_lanes = 0;   // written only here
    bit cov_snap = 1'b0;
    initial begin : p_cov
        int lb, run;
        lb = -1; run = 0;
        forever begin
            @(negedge clk);
            #1;
            if (batch != lb) begin lb = batch; run = 0; cov_stall = 0; cov_trbp = 0; cov_snap = 1'b0; cov_full_lanes = 0; end
            run = (s_tvalid && !s_tready) ? run + 1 : 0;
            if (run > cov_stall) cov_stall = run;
            if (head_lane >= 0) begin
                for (int i = 0; i < NLANE; i++) if (i == head_lane && mon_trbp[i]) cov_trbp++;
            end
            if (!cov_snap && run >= HOLD_STALL) begin
                cov_snap = 1'b1;
                cov_full_lanes = 0;
                for (int i = 0; i < NLANE; i++) if (u_dut.cf_valid[i]) cov_full_lanes++;
            end
        end
    end

    // ----------------------------------------------------------------------------------- the sequencer (p_seq)
    // file reading helpers (loader only)
    string toks [$];
    function automatic void split(input string s);
        int st;
        byte c;
        toks.delete();
        st = -1;
        for (int i = 0; i < s.len(); i++) begin
            c = s.getc(i);
            if (c == 8'h20 || c == 8'h0a || c == 8'h09 || c == 8'h0d) begin
                if (st >= 0) toks.push_back(s.substr(st, i - 1));
                st = -1;
            end else if (st < 0) begin
                st = i;
            end
        end
        if (st >= 0) toks.push_back(s.substr(st, s.len() - 1));
    endfunction

    function automatic logic [63:0] hex64(input string s);
        logic [63:0] v;
        if ($sscanf(s, "%h", v) != 1) $fatal(1, "not hex: '%s'", s);
        return v;
    endfunction

    string lines [$];
    task automatic read_lines(input string fn, input bit must);
        int    fd, r;
        string line;
        lines.delete();
        fd = $fopen(fn, "r");
        if (fd == 0) begin
            if (must) $fatal(1, "tb: cannot open %s", fn);
            return;
        end
        forever begin
            line = "";
            r = $fgets(line, fd);
            if (r == 0) break;
            if (line.len() == 0 || line.getc(0) == 8'h23) continue;
            lines.push_back(line);
        end
        $fclose(fd);
    endtask

    // the programmed configuration (p_seq), for read-back
    logic [31:0] sh_cfg [logic [15:0]];
    longint      go_count = 0;
    logic [63:0] last_tgo = '0, last_up = '0;
    logic [ADDR_W-1:0] cur_base [NCH];
    logic [SLICE_W-1:0] cur_s [NCH];
    int          cur_db = -1;

    function automatic logic [ADDR_W-1:0] base_of(input int c, input int dbi);
        return {2'(c), 32'h0012_3440} + ADDR_W'(dbi) * ADDR_W'(32'h0010_0000);
    endfunction

    initial begin : p_seq
        int ack;
        ack = 0;
        reset_release();
        forever begin
            @(negedge clk);
            if (op_req == ack) continue;
            ack = op_req;
            case (op_kind)
            OP_WR: begin
                axl_wr(op_addr, op_data, op_strb);
                if (op_addr == CSR_GO) begin
                    // a GO written directly (empty_batch): follow the counter it may have moved
                    logic [31:0] g;
                    axl_rd(CSR_GO_COUNT, g);
                    go_count = longint'(g);
                end
            end
            OP_RD: begin
                axl_rd(op_addr, op_rdata);
            end
            OP_IDLE: begin
                repeat (op_a) @(negedge clk);
            end
            OP_MODEL: begin
                // op_a = model, op_b = seed; the BFMs are reset with the new service model (DUT idle)
                int unsigned rl, rj, oo, gp;
                if (u_mon.ar_out != 0) $fatal(1, "tb: model change with %0d reads outstanding", u_mon.ar_out);
                rl = (op_a == 0) ? 20 : 50; rj = (op_a == 0) ? 0 : 350; oo = (op_a >= 2) ? 1 : 0; gp = (op_a == 3) ? 125 : 0;
                bfm_rst_n = 1'b0;
                u_bfm0.configure(32'(op_b * 16 + 1), rl, rj, oo, 32'(op_a == 3), gp, gp);
                u_bfm1.configure(32'(op_b * 16 + 2), rl, rj, oo, 32'(op_a == 3), gp, gp);
                u_bfm2.configure(32'(op_b * 16 + 3), rl, rj, oo, 32'(op_a == 3), gp, gp);
                u_bfm3.configure(32'(op_b * 16 + 4), rl, rj, oo, 32'(op_a == 3), gp, gp);
                repeat (4) @(negedge clk);
                bfm_rst_n = 1'b1;
                repeat (2) @(negedge clk);
            end
            OP_LOAD: begin
                // load the set directory op_str: cases.txt, the databases' csr.txt, expect.txt
                nf = 0; nwd = 0; ntr = 0; nlk = 0; ndb = 0;
                x_sterr = 0; x_head_trace = 0; x_head_cells = 0; x_nfrags = -1;
                for (int c = 0; c < NCH; c++) x_povr[c] = 0;
                read_lines({op_str, "/cases.txt"}, 1'b1);
                foreach (lines[k]) begin
                    string fh;
                    logic [63:0] w0;
                    logic [127:0] chx;
                    int nb, nw, nt, nl, di;
                    split(lines[k]);
                    if (toks.size() < 8) $fatal(1, "tb: %s/cases.txt line %0d: %0d fields", op_str, k, toks.size());
                    di = -1;
                    for (int d = 0; d < ndb; d++) if (d_name[d] == toks[1]) di = d;
                    if (di < 0) begin
                        if (ndb == 4) $fatal(1, "tb: %s: more than 4 databases", op_str);
                        d_name[ndb] = toks[1];
                        di = ndb;
                        ndb++;
                    end
                    if (nf >= MAXF) $fatal(1, "tb: more than %0d fragments", MAXF);
                    f_name[nf] = toks[0];
                    f_db[nf] = di;
                    nb = toks[3].atoi();
                    fh = toks[4];
                    if (nb % 8 != 0 || fh.len() != 2 * nb) $fatal(1, "tb: %s: n_bytes %0d, frag_hex %0d chars", toks[0], nb, fh.len());
                    w0 = {<<8{hex64(fh.substr(0, 15))}};
                    f_n[nf] = int'(w0[23:0]);
                    nw = nb / 8;
                    if (nwd + nw > MAXFW) $fatal(1, "tb: fragment words beyond %0d", MAXFW);
                    f_w0[nf] = nwd;
                    f_nw[nf] = nw;
                    for (int j = 0; j < nw; j++) begin w_data[nwd] = {<<8{hex64(fh.substr(16 * j, 16 * j + 15))}}; nwd++; end
                    if ($sscanf(toks[5], "%h", chx) != 1) $fatal(1, "tb: %s: call_hex", toks[0]);
                    chx = {<<8{chx}};
                    f_call[nf] = chx[127:32];
                    f_flags[nf] = chx[127:112];
                    if (chx[31:0] != 32'd0) $fatal(1, "tb: %s: read_index of a case is not 0", toks[0]);
                    nt = toks[6].atoi();
                    f_t0[nf] = ntr;
                    f_tn[nf] = nt;
                    if (ntr + nt > MAXT) $fatal(1, "tb: trace records beyond %0d", MAXT);
                    for (int j = 0; j < nt; j++) begin t_rec[ntr] = {<<8{hex64(toks[7 + j])}}; ntr++; end
                    if (t_rec[ntr - 1][63:56] != 8'(RK_END) || int'(t_rec[ntr - 1][55:32]) != nt - 1)
                        $fatal(1, "tb: %s: the last trace record is not END(%0d)", toks[0], nt - 1);
                    nl = toks[7 + nt].atoi();
                    if (toks.size() != 8 + nt + 3 * nl) $fatal(1, "tb: %s: %0d fields for %0d lookups", toks[0], toks.size(), nl);
                    if (nlk + nl > MAXL) $fatal(1, "tb: lookups beyond %0d", MAXL);
                    f_l0[nf] = nlk;
                    f_ln[nf] = nl;
                    for (int j = 0; j < nl; j++) begin
                        x_ch[nlk] = toks[8 + nt + 3 * j].atoi();
                        x_home[nlk] = 32'(toks[9 + nt + 3 * j].atoi());
                        x_cells[nlk] = toks[10 + nt + 3 * j].atoi();
                        nlk++;
                    end
                    nf++;
                end
                for (int d = 0; d < ndb; d++) begin
                    int kk;
                    read_lines({op_str, "/", d_name[d], "/csr.txt"}, 1'b1);
                    if (lines.size() != 12) $fatal(1, "tb: %s/%s/csr.txt: %0d lines", op_str, d_name[d], lines.size());
                    kk = 0;
                    foreach (lines[j]) begin
                        string nm;
                        logic [63:0] v;
                        if ($sscanf(lines[j], "%s %h", nm, v) != 2) $fatal(1, "tb: csr.txt line %0d", j);
                        d_csr[d][j] = v;
                        kk++;
                    end
                end
                read_lines({op_str, "/expect.txt"}, 1'b0);
                foreach (lines[j]) begin
                    split(lines[j]);
                    if (toks[0] == "PROBE_OVR") for (int c = 0; c < NCH; c++) x_povr[c] = toks[1 + c].atoi();
                    if (toks[0] == "STATUS_ERR") x_sterr = toks[1].atoi();
                    if (toks[0] == "HEAD_TRACE") x_head_trace = toks[1].atoi();
                    if (toks[0] == "HEAD_CELLS") x_head_cells = toks[1].atoi();
                    if (toks[0] == "N_FRAGS") x_nfrags = toks[1].atoi();
                end
                $display("LOADED %s: %0d fragments, %0d databases, %0d trace records, %0d lookups", op_str, nf, ndb, ntr, nlk);
            end
            OP_DB: begin
                // op_a = database index of the loaded set (op_str = the set directory): CSRs, parent array, images
                logic [31:0] v;
                int npar, fd, r, nlines;
                logic [31:0] pid, ppar, nexta;
                cur_db = op_a;
                for (int c = 0; c < NCH; c++) begin
                    cur_base[c] = base_of(c, op_a);
                    cur_s[c] = d_csr[op_a][7 + c][SLICE_W-1:0];
                end
                cur_l[0] = '0; cur_l[1] = d_csr[op_a][4][LINE_W-1:0]; cur_l[2] = d_csr[op_a][5][LINE_W-1:0];
                cur_l[3] = d_csr[op_a][6][LINE_W-1:0];
                sh_cfg[CSR_C] = d_csr[op_a][0][31:0];
                sh_cfg[CSR_M] = d_csr[op_a][1][31:0];       sh_cfg[CSR_M + 16'd4] = d_csr[op_a][1][63:32];
                sh_cfg[CSR_MAH] = d_csr[op_a][2][31:0];     sh_cfg[CSR_MAH + 16'd4] = d_csr[op_a][2][63:32];
                sh_cfg[CSR_VMASK] = d_csr[op_a][3][31:0];
                sh_cfg[CSR_L1] = d_csr[op_a][4][31:0]; sh_cfg[CSR_L2] = d_csr[op_a][5][31:0]; sh_cfg[CSR_L3] = d_csr[op_a][6][31:0];
                for (int c = 0; c < NCH; c++) begin
                    sh_cfg[CSR_S0 + 16'(4 * c)] = d_csr[op_a][7 + c][31:0];
                    sh_cfg[CSR_BASE0 + 16'(8 * c)] = cur_base[c][31:0];
                    sh_cfg[CSR_BASE0 + 16'(8 * c + 4)] = {30'd0, cur_base[c][33:32]};
                end
                sh_cfg[CSR_NODE_COUNT] = d_csr[op_a][11][31:0];
                sh_cfg[CSR_MIN_HIT_GROUPS] = 32'd2;
                foreach (sh_cfg[a]) axl_wr(a, sh_cfg[a], 4'hF);
                // parent array through TAX_ADDR / TAX_DATA (auto-increment)
                fd = $fopen({op_str, "/", d_name[op_a], "/parent.txt"}, "r");
                if (fd == 0) $fatal(1, "tb: cannot open parent.txt of %s", d_name[op_a]);
                npar = 0; nexta = 32'hFFFF_FFFF;
                forever begin
                    r = $fscanf(fd, "%h %h\n", pid, ppar);
                    if (r != 2) break;
                    if (pid != nexta) axl_wr(CSR_TAX_ADDR, pid, 4'hF);
                    axl_wr(CSR_TAX_DATA, ppar, 4'hF);
                    nexta = pid + 32'd1;
                    npar++;
                end
                $fclose(fd);
                if (npar < 2) $fatal(1, "tb: parent.txt of %s: %0d rows", d_name[op_a], npar);
                axl_rd(CSR_TAX_ADDR, v);
                if (v != {14'd0, nexta[17:0]}) $fatal(1, "tb: TAX_ADDR reads %h after the load, expected %h", v, nexta);
                sh_cfg[CSR_TAX_ADDR] = v;
                foreach (sh_cfg[a]) begin
                    axl_rd(a, v);
                    if (v != sh_cfg[a]) $fatal(1, "tb: config 0x%04h reads %h, written %h", a, v, sh_cfg[a]);
                end
                // images
                u_bfm0.clear_mem(); u_bfm1.clear_mem(); u_bfm2.clear_mem(); u_bfm3.clear_mem();
                u_bfm0.load_img({op_str, "/", d_name[op_a], "/img_c0.txt"}, cur_base[0][33:6], nlines);
                u_bfm1.load_img({op_str, "/", d_name[op_a], "/img_c1.txt"}, cur_base[1][33:6], nlines);
                u_bfm2.load_img({op_str, "/", d_name[op_a], "/img_c2.txt"}, cur_base[2][33:6], nlines);
                u_bfm3.load_img({op_str, "/", d_name[op_a], "/img_c3.txt"}, cur_base[3][33:6], nlines);
                for (int c = 0; c < NCH; c++) begin u_mon.base[c] = cur_base[c]; u_mon.slice[c] = cur_s[c]; end
                $display("DB %s/%s: %0d parent rows, CSRs read back", op_str, d_name[op_a], npar);
            end
            OP_BATCH: begin
                // one batch of bl[0 .. bl_n-1]
                int nwo, nbt, tr_exp, k, n_ovr, n_mal, n_ovs, slv_c;
                longint bases, lsum [NCH], lcnt [NCH];
                logic [31:0] st, lo, hi, gc;
                int el [logic [27:0]];
                logic [27:0] slv_key;
                // ---------------- input beats, expected words, expected lines and counters
                nwo = 0; nbt = 0; bases = 0; n_ovr = 0; n_mal = 0; n_ovs = 0;
                for (int c = 0; c < NCH; c++) begin lsum[c] = 0; lcnt[c] = 0; end
                el.delete();
                for (int p = 0; p < bl_n; p++) begin
                    int f;
                    f = bl[p];
                    if (f_db[f] != cur_db) $fatal(1, "tb: fragment %s of another database in the batch", f_name[f]);
                    sb[p] = f;
                    for (int j = 0; j < f_nw[f]; j++) begin
                        if (nwo % 4 == 0) begin in_d[nwo / 4] = '0; in_l[nwo / 4] = 1'b0; end
                        in_d[nwo / 4][64 * (nwo % 4) +: 64] = w_data[f_w0[f] + j];
                        nwo++;
                        if (nwo / 4 >= MAXB) $fatal(1, "tb: batch beyond %0d beats", MAXB);
                    end
                    if (rq_trace) for (int j = 0; j < f_tn[f]; j++) begin u_mon.exp_w[nbt] = t_rec[f_t0[f] + j]; nbt++; end
                    begin
                        call_rec_t cr;
                        cr.body = f_call[f];
                        cr.read_index = 32'(p);
                        u_mon.exp_w[nbt] = cr[63:0];
                        u_mon.exp_w[nbt + 1] = cr[127:64];
                        nbt += 2;
                    end
                    if (nbt >= MAXW - 4096) $fatal(1, "tb: batch beyond %0d output words", MAXW);
                    if (f_flags[f][FLAG_MALFORMED] || f_flags[f][FLAG_OVERSIZE]) begin
                        n_mal += int'(f_flags[f][FLAG_MALFORMED]);
                        n_ovs += int'(f_flags[f][FLAG_OVERSIZE]);
                    end else begin
                        bases += longint'(f_n[f]) - longint'(f_flags[f][FLAG_PAIRED]);
                    end
                    n_ovr += int'(f_flags[f][FLAG_PROBE_OVERRUN]);
                    for (int j = 0; j < f_ln[f]; j++) begin
                        int c;
                        logic [31:0] h0, h1;
                        c = x_ch[f_l0[f] + j];
                        h0 = x_home[f_l0[f] + j] >> 4;
                        h1 = (x_home[f_l0[f] + j] + 32'(x_cells[f_l0[f] + j]) - 32'd1) >> 4;
                        lcnt[c]++;
                        for (logic [31:0] ln = h0; ln <= h1; ln++) begin
                            logic [31:0] loc;
                            loc = ln - (c == 0 ? 32'd0 : 32'(cur_l[c]));
                            el[{2'(c), loc[25:0]}] = el[{2'(c), loc[25:0]}] + 1;
                            lsum[c]++;
                        end
                    end
                end
                sb_n = bl_n;
                in_n = (nwo + 3) / 4;
                for (int b = 0; b < in_n; b++) in_k[b] = '1;
                if (nwo % 4 != 0) in_k[in_n - 1] = AXIS_KW'((1 << (8 * (nwo % 4))) - 1);
                if (in_n > 0) in_l[in_n - 1] = 1'b1;
                if (rq_early >= 0 && rq_early < in_n - 1) in_l[rq_early] = 1'b1;
                if (rq_abort == 1) begin
                    if (rq_cut < 1 || rq_cut >= in_n) $fatal(1, "tb: cut %0d of %0d beats", rq_cut, in_n);
                    in_n = rq_cut;
                    in_l[in_n - 1] = 1'b1;
                end
                if (rq_late) in_l[in_n - 1] = 1'b0;
                if (rq_pre > 0) begin
                    // the previous batch's drain: rq_pre beats of filler, the last with tlast, then this batch's beats
                    if (in_n + rq_pre > MAXB) $fatal(1, "tb: batch beyond %0d beats", MAXB);
                    for (int b = in_n - 1; b >= 0; b--) begin
                        in_d[b + rq_pre] = in_d[b]; in_k[b + rq_pre] = in_k[b]; in_l[b + rq_pre] = in_l[b];
                    end
                    for (int b = 0; b < rq_pre; b++) begin
                        in_d[b] = {8{32'hD5A1_4E77}}; in_k[b] = '1; in_l[b] = b == rq_pre - 1;
                    end
                    in_n += rq_pre;
                end
                u_mon.t0_skip = rq_pre;
                u_mon.exp_n = nbt;
                u_mon.partial_ok = rq_abort != 0;
                tr_exp = nbt;
                // ---------------- SLVERR on one line the batch reads
                slv_c = -1; slv_key = '0;
                if (rq_slverr) begin
                    foreach (el[key]) if (slv_c < 0) begin slv_key = key; slv_c = int'(key[27:26]); end
                    if (slv_c < 0) $fatal(1, "tb: SLVERR batch reads no line");
                    case (slv_c)
                        0: u_bfm0.inject_slverr(1'b1, cur_base[0][33:6] + 28'(slv_key[25:0]));
                        1: u_bfm1.inject_slverr(1'b1, cur_base[1][33:6] + 28'(slv_key[25:0]));
                        2: u_bfm2.inject_slverr(1'b1, cur_base[2][33:6] + 28'(slv_key[25:0]));
                        default: u_bfm3.inject_slverr(1'b1, cur_base[3][33:6] + 28'(slv_key[25:0]));
                    endcase
                end
                // ---------------- GO
                axl_wr(CSR_N_FRAGS, 32'(bl_n), 4'hF);
                axl_wr(CSR_CTRL, {31'd0, rq_trace}, 4'hF);
                sh_cfg[CSR_N_FRAGS] = 32'(bl_n);
                sh_cfg[CSR_CTRL] = {31'd0, rq_trace};
                batch++;
                bp_pm = rq_bp;
                bp_hold = rq_hold != 0 || rq_abort == 3 || rq_abort == 4 || (rq_abort == 7 && rq_aboff != 0);
                bp_allow = rq_abort == 7 ? (nbt + 3) / 4 - rq_aboff : rq_abort == 4 ? (nbt + 3) / 4 - (rq_aboff == -2 ? 2 : 1) : 0;
                in_ab_max = rq_abin;
                in_gap = rq_gap;
                repeat (3) @(negedge clk);
                if (rq_pre > 0 && !u_dut.up_drain) $fatal(1, "tb: late tlast: the engine is not draining at the next GO");
                axl_wr(CSR_GO, 32'd1, 4'hF);
                go_count++;
                in_req++;
                // ---------------- while BUSY
                if (rq_busyw) begin
                    logic [15:0] aa [$];
                    aa = '{CSR_N_FRAGS, CSR_CTRL, CSR_MIN_HIT_GROUPS, CSR_NODE_COUNT, CSR_C, CSR_VMASK, CSR_M, CSR_M + 16'd4,
                           CSR_MAH, CSR_MAH + 16'd4, CSR_L1, CSR_L2, CSR_L3, CSR_S0, CSR_S0 + 16'd4, CSR_S0 + 16'd8,
                           CSR_S0 + 16'd12, CSR_BASE0, CSR_BASE0 + 16'd12, CSR_TAX_ADDR, CSR_TAX_DATA, CSR_GO};
                    foreach (aa[j]) axl_wr(aa[j], 32'h0000_0005 ^ 32'(j), 4'hF);
                    axl_rd(CSR_STATUS, st);
                    if (!st[ST_BUSY] || !st[ST_BUSY_ERR] || st[ST_DONE])
                        $fatal(1, "tb: refused writes: STATUS %h, expected BUSY and BUSY_ERR", st);
                    st_busyw++;
                end
                // ---------------- the abort variants
                if (rq_abort == 1) begin
                    int quiet, last_rx, cum;
                    k = 0;
                    while (in_ack != in_req) begin @(negedge clk); k++; if (k > BATCH_BUDGET) $fatal(1, "tb: cut stream not sent"); end
                    // the fragments wholly inside the cut, their record words, the words that fill whole beats
                    ab_ncomp = 0; ab_xw = 0; cum = 0;
                    for (int p = 0; p < bl_n; p++) begin
                        cum += f_nw[bl[p]];
                        if (cum > rq_cut * 4) break;
                        ab_ncomp++;
                        ab_xw += (rq_trace ? f_tn[bl[p]] : 0) + 2;
                    end
                    // the stuck state: no read outstanding and the output unchanged for 2,000 cycles
                    quiet = 0; last_rx = -1; k = 0;
                    while (quiet < 2000) begin
                        @(negedge clk);
                        quiet = (u_mon.ar_out == 0 && u_mon.rx_n == last_rx) ? quiet + 1 : 0;
                        last_rx = u_mon.rx_n;
                        k++;
                        if (k > BATCH_BUDGET) $fatal(1, "tb: cut stream: the engine never went quiet");
                    end
                    st_quiet = k;
                    if (u_mon.rx_n != ab_xw / 4 * 4)
                        $fatal(1, "tb: cut stream: %0d record words out when quiet, expected %0d (the %0d whole fragments, whole beats only)",
                               u_mon.rx_n, ab_xw / 4 * 4, ab_ncomp);
                    if (lk_done != nlk_of_prefix(ab_ncomp))
                        $fatal(1, "tb: cut stream: %0d lookups done when quiet, expected %0d", lk_done, nlk_of_prefix(ab_ncomp));
                    axl_rd(CSR_STATUS, st);
                    if (!st[ST_BUSY] || st[ST_DONE] || !st[ST_FRAMING_ERR])
                        $fatal(1, "tb: a stream cut short: STATUS %h, expected BUSY and FRAMING_ERR without DONE", st);
                    axl_rd(CSR_GO_COUNT, gc);
                    axl_wr(CSR_GO, 32'd1, 4'hF);
                    expect_rd_seq(CSR_GO_COUNT, gc, "GO while BUSY is not counted");
                    axl_rd(CSR_STATUS, st);
                    if (!st[ST_BUSY_ERR]) $fatal(1, "tb: GO while BUSY did not set BUSY_ERR (STATUS %h)", st);
                end
                if (rq_abort == 2) begin
                    k = 0;
                    while (u_mon.ar_out < 8 || u_mon.rx_n < 8) begin
                        @(negedge clk); k++;
                        if (k > BATCH_BUDGET) $fatal(1, "tb: abort: never 8 reads outstanding");
                    end
                end
                if (rq_abort == 3) begin
                    k = 0;
                    while (!m_tvalid) begin @(negedge clk); #1; k++; if (k > BATCH_BUDGET) $fatal(1, "tb: abort_hold: no output beat"); end
                    if (rq_cut >= 0) begin
                        repeat (rq_cut) @(negedge clk);
                    end else begin
                        // until u_mout holds two beats: under M3 the second can come hundreds of cycles after the first
                        k = 0;
                        while (u_dut.mo_in_ready) begin @(negedge clk); #1; k++; if (k > BATCH_BUDGET) $fatal(1, "tb: abort_hold: the slice never filled"); end
                        st_fill = k;
                    end
                end
                if (rq_abort == 4) begin
                    k = 0;
                    while (!(m_tvalid && bp_taken == bp_allow)) begin @(negedge clk); #1; k++; if (k > BATCH_BUDGET) $fatal(1, "tb: abort_last: no tlast beat"); end
                    if (rq_aboff == -2) repeat (3000) @(negedge clk);     // by then the slice holds the batch's last two beats
                    if (m_tlast != (rq_aboff != -2)) $fatal(1, "tb: abort_last: tlast %0d on the held beat", m_tlast);
                    if (bp_taken != bp_allow) $fatal(1, "tb: abort_last: %0d beats taken before the last, expected %0d", bp_taken, bp_allow);
                end
                if (rq_abort == 5) begin
                    k = 0;
                    while (u_mon.in_beats < 20) begin @(negedge clk); k++; if (k > BATCH_BUDGET) $fatal(1, "tb: abort_drain: input not taken"); end
                end
                if (rq_abort == 6) repeat (rq_cut) @(negedge clk);
                if (rq_abort == 6) begin
                    // ABORT, then the same batch again from a GO in the first cycle after BUSY reads 0 (N_FRAGS and CTRL are kept)
                    if (u_mon.got_last) st_abidle++;
                    axl_wr(CSR_ABORT, 32'd0, 4'hF);
                    k = 0;
                    if (rq_aboff == 0) begin
                        forever begin
                            axl_rd(CSR_STATUS, st);
                            if (!st[ST_BUSY]) break;
                            k++;
                            if (k > 100000) $fatal(1, "tb: ABORT: BUSY did not fall");
                        end
                        check_aborted_ports();
                        check_aborted_status(st, u_mon.got_tail);
                        batch++;
                        u_mon.partial_ok = 1'b0;
                        axl_wr(CSR_GO, 32'd1, 4'hF);
                    end else begin
                        // GO's address is latched during the abort; its data comes in the first cycle with eng_aborting 0
                        @(negedge clk);
                        awaddr = CSR_GO; awvalid = 1'b1;
                        #1;
                        if (!awready) $fatal(1, "tb: abort_random: AWREADY 0 with no write outstanding");
                        @(negedge clk);
                        awvalid = 1'b0;
                        while (eng_aborting) begin
                            @(negedge clk);
                            k++;
                            if (k > 1000000) $fatal(1, "tb: ABORT: eng_aborting did not fall");
                        end
                        // STATUS is read in the same cycle, so the read shows the state the GO finds
                        wvalid = 1'b1; wdata = 32'd1; wstrb = 4'hF; bready = 1'b1;
                        araddr_l = CSR_STATUS; arvalid_l = 1'b1; rready_l = 1'b1;
                        ab_gt = u_mon.got_tail;
                        check_aborted_ports();
                        batch++;
                        u_mon.partial_ok = 1'b0;
                        #1;
                        if (!wready) $fatal(1, "tb: abort_random: WREADY 0 with no write outstanding");
                        if (!arready_l) $fatal(1, "tb: abort_random: ARREADY 0 with no read outstanding");
                        @(negedge clk);
                        wvalid = 1'b0;
                        arvalid_l = 1'b0;
                        #1;
                        if (!rvalid_l) $fatal(1, "tb: abort_random: no read data one cycle after the read address");
                        check_aborted_status(rdata_l, ab_gt);
                        repeat (3) @(negedge clk);
                    end
                    st_aborts++;
                    go_count++;
                    in_req++;
                end
                if (rq_abort != 0 && rq_abort != 6) begin
                    st_abort_out = u_mon.ar_out;
                    if (rq_abort == 4 && rq_aboff >= 0) begin
                        // the ABORT write's data handshake in step 4, so ab_req in step 6; the tlast beat taken in step rq_aboff
                        int ka, kt;
                        ka = -1; kt = -1;
                        @(negedge clk);
                        awaddr = CSR_ABORT; awvalid = 1'b1; bready = 1'b1;
                        #1;
                        if (!awready) $fatal(1, "tb: abort_last: AWREADY 0 with no write outstanding");
                        for (int s = 0; s < 14; s++) begin
                            @(negedge clk);
                            awvalid = 1'b0;
                            wvalid = s == 4; wdata = 32'd0; wstrb = 4'hF;
                            #1;
                            if (u_dut.ab_req) ka = s;
                            if (m_tvalid && m_tready && m_tlast) kt = s;
                            if (s + 1 == rq_aboff) bp_allow++;
                        end
                        if (ka < 0 || kt < 0) $fatal(1, "tb: abort_last: ABORT in step %0d, tlast taken in step %0d", ka, kt);
                        if (ka - kt < -4 || ka - kt > 6) $fatal(1, "tb: abort_last: offset %0d", ka - kt);
                        st_offs |= 1 << (ka - kt + 4);
                    end else if (rq_abort == 7) begin
                        // AW now; W so that ab_req comes rq_cut cycles after the push cycle learnt from the same batch
                        int tgt;
                        tgt = sweep_ref + rq_cut;
                        @(negedge clk);
                        awaddr = CSR_ABORT; awvalid = 1'b1; bready = 1'b1;
                        #1;
                        if (!awready) $fatal(1, "tb: abort_push: AWREADY 0 with no write outstanding");
                        @(negedge clk);
                        awvalid = 1'b0;
                        if (pu_t >= tgt - 3) $fatal(1, "tb: abort_push: too late for cycle %0d (now %0d)", tgt, pu_t);
                        k = 0;
                        while (pu_t < tgt - 3) begin
                            @(negedge clk);
                            k++;
                            if (k > BATCH_BUDGET) $fatal(1, "tb: abort_push: cycle %0d not reached", tgt);
                        end
                        wvalid = 1'b1; wdata = 32'd0; wstrb = 4'hF;      // ab_req 2 cycles after this cycle's handshake
                        @(negedge clk);
                        wvalid = 1'b0;
                        repeat (6) @(negedge clk);
                        #1;
                        if (pu_ab != tgt) $fatal(1, "tb: abort_push: ab_req in cycle %0d, wanted %0d", pu_ab, tgt);
                        if (pu_push != (rq_cut > 0 ? sweep_ref : -1))
                            $fatal(1, "tb: abort_push: ABORT at %0d: tlast beat pushed in cycle %0d (learnt: %0d)", rq_cut, pu_push, sweep_ref);
                        // at 0 the refused beat was on offer in the ABORT's own cycle (before 0 an earlier beat may be the refused one)
                        if (rq_cut >= 0 && pu_seen != sweep_ref)
                            $fatal(1, "tb: abort_push: ABORT at %0d: tlast beat first offered in cycle %0d (learnt: %0d)", rq_cut, pu_seen, sweep_ref);
                        if (rq_aboff != 0) begin
                            // output not ready: BUSY stays up in AB_TAIL with the owed beat on offer
                            k = 0;
                            forever begin
                                axl_rd(CSR_STATUS, st);
                                if (!st[ST_BUSY] || st[ST_DONE]) begin
                                    if (u_mon.got_last && bp_taken <= bp_allow) break;     // the closing beat was within the allowance
                                    $fatal(1, "tb: abort_push: STATUS %h with a beat owed", st);
                                end
                                if (st[ST_AB_ST +: 2] == 2'd3) break;
                                k++;
                                if (k > 2000) $fatal(1, "tb: abort_push: AB_TAIL not reached (STATUS %h)", st);
                            end
                            repeat (60) @(negedge clk);
                            #1;
                            if (!u_mon.got_last) begin
                                if (!m_tvalid || !eng_aborting) $fatal(1, "tb: abort_push: tvalid %b eng_aborting %b with a beat owed", m_tvalid, eng_aborting);
                                sw_held++;
                            end else if (rq_cut >= 0) $fatal(1, "tb: abort_push: ABORT at %0d: the last beat was not held", rq_cut);
                            bp_hold = 1'b0;
                        end
                    end else begin
                        axl_wr(CSR_ABORT, 32'd0, 4'hF);
                    end
                    if (rq_abort == 2) begin
                        // an ABORT written while the abort runs is dropped: no second ab_req, no flag (BUSY_ERR is checked below)
                        int na;
                        na = n_abreq;
                        axl_wr(CSR_ABORT, 32'd0, 4'hF);
                        if (!eng_aborting) $fatal(1, "tb: abort: the second ABORT came after the first had finished");
                        repeat (3) @(negedge clk);
                        if (n_abreq != na) $fatal(1, "tb: abort: an ABORT during an abort was accepted");
                    end
                    if (rq_abort == 3 || (rq_abort == 4 && rq_aboff < 0)) begin
                        // the output stays not ready: the offered beat stays, BUSY stays; then beats are let go one at a time
                        int nb;
                        nb = bp_taken;
                        for (int q = 0; ; q++) begin
                            if (q == 0) begin
                                // GATE and RST last until every read is back; the held beat and BUSY must stay through them
                                k = 0;
                                forever begin
                                    axl_rd(CSR_STATUS, st);
                                    if (!st[ST_BUSY] || st[ST_DONE] || !m_tvalid) $fatal(1, "tb: held abort: STATUS %h tvalid %b before AB_TAIL", st, m_tvalid);
                                    if (st[ST_AB_ST +: 2] == 2'd3) break;
                                    k++;
                                    if (k > 2000) $fatal(1, "tb: held abort: AB_TAIL not reached (STATUS %h)", st);
                                end
                            end
                            repeat (60) @(negedge clk);
                            #1;
                            if (bp_taken != nb + q) $fatal(1, "tb: held abort: %0d beats taken, expected %0d", bp_taken, nb + q);
                            if (!m_tvalid || !eng_aborting) $fatal(1, "tb: held abort: tvalid %b eng_aborting %b with a beat still owed", m_tvalid, eng_aborting);
                            axl_rd(CSR_STATUS, st);
                            if (!st[ST_BUSY] || st[ST_DONE] || st[ST_AB_ST +: 2] != 2'd3) $fatal(1, "tb: held abort: STATUS %h, expected BUSY and AB_ST 3", st);
                            bp_allow++;
                            k = 0;
                            while (bp_taken < bp_allow) begin @(negedge clk); #1; k++; if (k > 10) $fatal(1, "tb: held abort: the offered beat was not taken"); end
                            @(negedge clk);
                            if (u_mon.got_last) break;
                            if (q > 2) $fatal(1, "tb: held abort: no tlast beat after %0d beats", q);
                        end
                        st_held = bp_taken - nb;
                    end
                    k = 0;
                    forever begin
                        axl_rd(CSR_STATUS, st);
                        if (!st[ST_BUSY]) break;
                        k++;
                        if (k > 100000) $fatal(1, "tb: ABORT: BUSY did not fall");
                    end
                    if (st[ST_DONE] || st[ST_FRAMING_ERR] || st[ST_TAXON_ERR] || st[ST_DEPTH_ERR] || st[ST_READ_ERR])
                        $fatal(1, "tb: after ABORT STATUS %h: DONE and the engine's sticky errors must be 0", st);
                    if (st[ST_BUSY_ERR] != (rq_abort == 1)) $fatal(1, "tb: after ABORT STATUS %h: BUSY_ERR", st);
                    check_aborted_ports();
                    check_aborted_status(st, u_mon.got_tail);
                    if (rq_abort == 7) begin
                        if (u_mon.got_tail) sw_tail[rq_aboff]++; else sw_own[rq_aboff]++;
                        if (u_mon.got_tail ? u_mon.rx_n >= u_mon.exp_n : u_mon.rx_n != u_mon.exp_n)
                            $fatal(1, "tb: abort_push: %0d of %0d record words, closing beat %0d", u_mon.rx_n, u_mon.exp_n, u_mon.got_tail);
                    end
                    if (u_mon.got_tail != (rq_abort == 7 ? rq_cut <= 0 : rq_abort != 4)) $fatal(1, "tb: after ABORT mode %0d: closing beat %0d", rq_abort, u_mon.got_tail);
                    if (rq_abort == 5 && u_mon.ab_in != rq_abin)
                        $fatal(1, "tb: abort_drain: %0d input beats taken during the abort, expected %0d", u_mon.ab_in, rq_abin);
                    st_abin = u_mon.ab_in;
                    repeat (50) @(negedge clk);
                    if (u_mon.ar_out != 0) $fatal(1, "tb: after ABORT %0d reads still outstanding", u_mon.ar_out);
                    if (u_mon.rx_n % 4 != 0 && u_mon.rx_n != u_mon.exp_n) $fatal(1, "tb: after ABORT a partial beat was counted");
                    for (int c = 0; c < NCH; c++) if (u_mon.n_ar[c] != u_mon.n_r[c])
                        $fatal(1, "tb: after ABORT ch%0d: %0d ARs, %0d R beats", c, u_mon.n_ar[c], u_mon.n_r[c]);
                    // the configuration survives an abort
                    foreach (sh_cfg[a]) if (a != CSR_TAX_ADDR) expect_rd_seq(a, sh_cfg[a], "configuration after ABORT");
                    // the counters are frozen where the batch stopped (rtl.md §2.5)
                    begin
                        logic [63:0] c1 [NCNT], c2 [NCNT];
                        int ncalls, cum;
                        read_counters(c1);
                        repeat (500) @(negedge clk);
                        read_counters(c2);
                        for (int i = 0; i < NCNT; i++)
                            if (c1[i] != c2[i]) $fatal(1, "tb: after ABORT counter %0d moved: %0d then %0d", i, c1[i], c2[i]);
                        if (c1[0] == 0) $fatal(1, "tb: after ABORT ENG_CYC is 0");
                        if (rq_abort == 2) begin
                            // a second ABORT after the first has finished: accepted, clears ABORT_TAIL, sends nothing, moves no counter
                            longint nt;
                            int na;
                            nt = u_mon.n_tails; na = n_abreq;
                            axl_rd(CSR_STATUS, st);
                            if (!st[ST_ABORT_TAIL]) $fatal(1, "tb: abort: ABORT_TAIL 0 before the second ABORT (STATUS %h)", st);
                            axl_wr(CSR_ABORT, 32'd0, 4'hF);
                            repeat (100) @(negedge clk);
                            axl_rd(CSR_STATUS, st);
                            if (st != 32'd0) $fatal(1, "tb: abort: STATUS %h after a second ABORT, expected 0", st);
                            if (n_abreq != na + 1 || u_mon.n_tails != nt) $fatal(1, "tb: abort: second ABORT: %0d ab_req, %0d closing beats", n_abreq - na, u_mon.n_tails - nt);
                            read_counters(c2);
                            for (int i = 0; i < NCNT; i++)
                                if (c1[i] != c2[i]) $fatal(1, "tb: the second ABORT moved counter %0d: %0d then %0d", i, c1[i], c2[i]);
                        end
                        ncalls = 0; cum = 0;
                        for (int p = 0; p < bl_n; p++) begin
                            cum += (rq_trace ? f_tn[bl[p]] : 0) + 2;
                            if (cum > u_mon.rx_n) break;
                            ncalls++;
                        end
                        if (rq_abort == 1) begin
                            // nothing moved after the engine went quiet: every counter is exact
                            longint xb, xlk [NCH], xln [NCH];
                            prefix_expect(ab_ncomp, xb, xlk, xln);
                            if (c1[4] != 64'(ab_ncomp) || c1[5] != 64'(ncalls) || c1[3] != 64'(xb))
                                $fatal(1, "tb: after ABORT FRAGS_IN %0d CALLS_OUT %0d BASES %0d, expected %0d %0d %0d", c1[4], c1[5],
                                       c1[3], ab_ncomp, ncalls, xb);
                            for (int c = 0; c < NCH; c++)
                                if (c1[9 + c] != 64'(xlk[c]) || c1[9 + NCH + c] != 64'(xln[c]) || c1[9 + NCH + c] != 64'(u_mon.n_ar[c]))
                                    $fatal(1, "tb: after ABORT ch%0d LOOKUPS %0d LINES %0d, expected %0d %0d (km_mon %0d ARs)", c,
                                           c1[9 + c], c1[9 + NCH + c], xlk[c], xln[c], u_mon.n_ar[c]);
                            for (int c = 0; c < NCH; c++)
                                if (c1[9 + 4 * NCH + c] != 64'(u_mon.ar_stall[c]) || c1[9 + 5 * NCH + c] != 64'(u_mon.inflight[c]))
                                    $fatal(1, "tb: after ABORT ch%0d AR_STALL %0d INFLIGHT %0d, km_mon %0d %0d", c, c1[9 + 4 * NCH + c],
                                           c1[9 + 5 * NCH + c], u_mon.ar_stall[c], u_mon.inflight[c]);
                        end else begin
                            // mid-batch: no more than the engine had done at the ABORT write
                            if (c1[4] > 64'(com_n) || c1[5] > 64'(ncalls))
                                $fatal(1, "tb: after ABORT FRAGS_IN %0d (> %0d dispatched) or CALLS_OUT %0d (> %0d out)", c1[4], com_n, c1[5], ncalls);
                            for (int c = 0; c < NCH; c++) if (c1[9 + NCH + c] > 64'(u_mon.n_ar[c]))
                                $fatal(1, "tb: after ABORT ch%0d LINES %0d > %0d ARs", c, c1[9 + NCH + c], u_mon.n_ar[c]);
                            for (int c = 0; c < NCH; c++)
                                if (c1[9 + 4 * NCH + c] > 64'(u_mon.ar_stall[c]) || c1[9 + 5 * NCH + c] > 64'(u_mon.inflight[c]))
                                    $fatal(1, "tb: after ABORT ch%0d AR_STALL %0d INFLIGHT %0d beyond km_mon's %0d %0d", c, c1[9 + 4 * NCH + c],
                                           c1[9 + 5 * NCH + c], u_mon.ar_stall[c], u_mon.inflight[c]);
                        end
                        ab_frags = int'(c1[4]); ab_calls = int'(c1[5]);
                    end
                    bp_hold = 1'b0;
                    st_aborts++;
                    if (rq_abort == 1 && st_abort_out != 0) $fatal(1, "tb: cut stream: %0d reads outstanding at the ABORT write", st_abort_out);
                    $display("ABORT mode %0d: %0d reads outstanding at the write, %0d of %0d record words out, %0d of %0d beats in; counters frozen (FRAGS_IN %0d, CALLS_OUT %0d; exact: %0d); closing beat %0d",
                             rq_abort, st_abort_out, u_mon.rx_n, tr_exp, u_mon.in_beats, in_n, ab_frags, ab_calls, rq_abort == 1, u_mon.got_tail);
                end else begin
                    // ---------------- hold the output until the engine is full (Review Focus 3)
                    if (rq_hold != 0) begin
                        k = 0;
                        // long_trace also waits until the head lane's trace FIFO is full (1,024 records) and pushes back
                        while (!cov_snap || (rq_hold == 2 && cov_trbp < 1000)) begin
                            @(negedge clk); k++;
                            if (k > 2000000) $fatal(1, "tb: hold: input stalled %0d cycles (want %0d), head-lane trace back-pressure %0d cycles",
                                                    cov_stall, HOLD_STALL, cov_trbp);
                        end
                        if (cov_full_lanes < NLANE - 1)
                            $fatal(1, "tb: hold: only %0d of %0d lanes hold a CALL while the input is stalled", cov_full_lanes, NLANE);
                        if (rq_hold == 2 && cov_trbp == 0) $fatal(1, "tb: hold: the head lane's trace FIFO never filled");
                        if (cov_full_lanes < st_full_lanes_min) st_full_lanes_min = cov_full_lanes;
                        $display("HOLD released: input stalled %0d cycles, %0d / %0d lanes hold a CALL, head lane %0d trace FIFO back-pressure %0d cycles",
                                 cov_stall, cov_full_lanes, NLANE, head_lane, cov_trbp);
                        bp_hold = 1'b0;
                        st_holds++;
                    end
                    // ---------------- wait for DONE
                    k = 0;
                    forever begin
                        axl_rd(CSR_STATUS, st);
                        if (st[ST_DONE]) break;
                        repeat (40) @(negedge clk);
                        k++;
                        if (k > BATCH_BUDGET / 40) $fatal(1, "tb: batch %0d: no DONE (STATUS %h, %0d of %0d words out)", batch, st, u_mon.rx_n, tr_exp);
                    end
                    if (st[ST_BUSY] || st[31:0] != (32'(1 << ST_DONE) | 32'(rq_sterr)))
                        $fatal(1, "tb: batch %0d: STATUS %h, expected %h", batch, st, 32'(1 << ST_DONE) | 32'(rq_sterr));
                    repeat (20) @(negedge clk);
                    // ---------------- the records, the input, the lookups, the lines
                    if (!u_mon.got_last || u_mon.rx_n != tr_exp) $fatal(1, "tb: batch %0d: %0d of %0d words, tlast %0d", batch, u_mon.rx_n, tr_exp, u_mon.got_last);
                    if (in_ack != in_req || u_mon.in_beats != in_n) $fatal(1, "tb: batch %0d: %0d of %0d input beats taken", batch, u_mon.in_beats, in_n);
                    if (lk_done != nlk_of_batch()) $fatal(1, "tb: batch %0d: %0d of %0d lookups seen", batch, lk_done, nlk_of_batch());
                    for (int p = 0; p < bl_n; p++) if (lk_iss[p] != f_ln[bl[p]])
                        $fatal(1, "tb: batch %0d fragment %0d (%s): %0d lookups issued, %0d expected", batch, p, f_name[bl[p]], lk_iss[p], f_ln[bl[p]]);
                    if (u_mon.got_lines.size() != el.size()) $fatal(1, "tb: batch %0d: %0d distinct lines read, %0d expected", batch, u_mon.got_lines.size(), el.size());
                    foreach (el[key]) begin
                        int g;
                        g = (u_mon.got_lines.exists(key) != 0) ? u_mon.got_lines[key] : -1;
                        if (g != el[key]) $fatal(1, "tb: batch %0d: ch%0d local line %0d read %0d times, expected %0d", batch, key[27:26], key[25:0], g, el[key]);
                    end
                    for (int c = 0; c < NCH; c++) if (bfm_unl[c] != 0) $fatal(1, "tb: ch%0d: %0d unloaded-line reads", c, bfm_unl[c]);
                    if (u_mon.ar_out != 0) $fatal(1, "tb: batch %0d: %0d reads outstanding after DONE", batch, u_mon.ar_out);
                    // ---------------- counters
                    axl_rd(CSR_ENG_CYC, lo); axl_rd(CSR_ENG_CYC + 16'd4, hi);
                    if ({hi, lo} != 64'(u_mon.eng_cyc)) $fatal(1, "tb: ENG_CYC %0d, km_mon measured %0d", {hi, lo}, u_mon.eng_cyc);
                    axl_rd(CSR_IN_STARVE, lo); axl_rd(CSR_IN_STARVE + 16'd4, hi);
                    if ({hi, lo} != 64'(u_mon.in_starve)) $fatal(1, "tb: IN_STARVE %0d, km_mon measured %0d", {hi, lo}, u_mon.in_starve);
                    axl_rd(CSR_OUT_STALL, lo); axl_rd(CSR_OUT_STALL + 16'd4, hi);
                    if ({hi, lo} != 64'(u_mon.out_stall)) $fatal(1, "tb: OUT_STALL %0d, km_mon measured %0d", {hi, lo}, u_mon.out_stall);
                    expect_rd_seq(CSR_FRAGS_IN, 32'(bl_n), "FRAGS_IN");
                    expect_rd_seq(CSR_CALLS_OUT, 32'(bl_n), "CALLS_OUT");
                    axl_rd(CSR_BASES, lo); axl_rd(CSR_BASES + 16'd4, hi);
                    if ({hi, lo} != 64'(bases)) $fatal(1, "tb: BASES %0d, expected %0d", {hi, lo}, bases);
                    expect_rd_seq(CSR_OVERRUN, 32'(n_ovr), "OVERRUN");
                    expect_rd_seq(CSR_MALFORMED, 32'(n_mal), "MALFORMED");
                    expect_rd_seq(CSR_OVERSIZE, 32'(n_ovs), "OVERSIZE");
                    for (int c = 0; c < NCH; c++) begin
                        axl_rd(CSR_LOOKUPS0 + 16'(8 * c), lo); axl_rd(CSR_LOOKUPS0 + 16'(8 * c + 4), hi);
                        if ({hi, lo} != 64'(lcnt[c])) $fatal(1, "tb: LOOKUPS[%0d] %0d, expected %0d", c, {hi, lo}, lcnt[c]);
                        axl_rd(CSR_LINES0 + 16'(8 * c), lo); axl_rd(CSR_LINES0 + 16'(8 * c + 4), hi);
                        if ({hi, lo} != 64'(lsum[c]) || {hi, lo} != 64'(u_mon.n_ar[c]))
                            $fatal(1, "tb: LINES[%0d] %0d, expected %0d, km_mon saw %0d ARs", c, {hi, lo}, lsum[c], u_mon.n_ar[c]);
                        expect_rd_seq(CSR_PROBE_OVR0 + 16'(4 * c), 32'(x_povr[c]), "PROBE_OVR");
                        axl_rd(CSR_PROBE_HWM0 + 16'(4 * c), lo);
                        if (lo > 32'(KCTX) || (lcnt[c] > 0) != (lo != 0)) $fatal(1, "tb: PROBE_HWM[%0d] %0d (%0d lookups)", c, lo, lcnt[c]);
                        axl_rd(CSR_AR_STALL0 + 16'(8 * c), lo); axl_rd(CSR_AR_STALL0 + 16'(8 * c + 4), hi);
                        if ({hi, lo} != 64'(u_mon.ar_stall[c])) $fatal(1, "tb: AR_STALL[%0d] %0d, km_mon measured %0d", c, {hi, lo}, u_mon.ar_stall[c]);
                        axl_rd(CSR_INFLIGHT0 + 16'(8 * c), lo); axl_rd(CSR_INFLIGHT0 + 16'(8 * c + 4), hi);
                        if ({hi, lo} != 64'(u_mon.inflight[c])) $fatal(1, "tb: INFLIGHT[%0d] %0d, km_mon measured %0d", c, {hi, lo}, u_mon.inflight[c]);
                        st_arstall += u_mon.ar_stall[c];
                        st_inflight += u_mon.inflight[c];
                    end
                    // ---------------- shell registers
                    expect_rd_seq(CSR_GO_COUNT, 32'(go_count), "GO_COUNT");
                    axl_rd(CSR_T_GO, lo); axl_rd(CSR_T_GO + 16'd4, hi);
                    if ({hi, lo} <= last_tgo) $fatal(1, "tb: T_GO %0d not after the previous %0d", {hi, lo}, last_tgo);
                    last_tgo = {hi, lo};
                    axl_rd(CSR_UPTIME + 16'd4, hi); axl_rd(CSR_UPTIME, lo);
                    if ({hi, lo} <= last_up || {hi, lo} <= last_tgo) $fatal(1, "tb: UPTIME %0d not increasing", {hi, lo});
                    last_up = {hi, lo};
                    expect_rd_seq(CSR_MAGIC, KM_MAGIC, "MAGIC");
                    expect_rd_seq(CSR_VERSION, VER, "VERSION");
                    foreach (sh_cfg[a]) expect_rd_seq(a, sh_cfg[a], "configuration after the batch");
                    st_batches++;
                    st_frags += bl_n;
                    st_words += nbt;
                    st_lookups += lk_done;
                    st_cycles += u_mon.eng_cyc;
                    if (lk_maxcells > st_maxcells) st_maxcells = lk_maxcells;
                    if (cov_trbp > st_trbp_max) st_trbp_max = cov_trbp;
                end
                if (rq_slverr) begin
                    st_slverr++;
                    u_bfm0.inject_slverr(1'b0, '0); u_bfm1.inject_slverr(1'b0, '0);
                    u_bfm2.inject_slverr(1'b0, '0); u_bfm3.inject_slverr(1'b0, '0);
                end
                bp_hold = 1'b0;
            end
            default: $fatal(1, "tb: unknown operation %0d", op_kind);
            endcase
            op_ack = ack;
        end
    end

    task automatic expect_rd_seq(input logic [15:0] a, input logic [31:0] want, input string what);
        logic [31:0] d;
        axl_rd(a, d);
        if (d != want) $fatal(1, "tb: %s: CSR 0x%04h reads %h, expected %h", what, a, d, want);
    endtask

    // right after an abort, before anything else runs: exactly one tlast beat came (the batch's own or the closing beat),
    // STATUS says which, every read is back and nothing is offered
    task automatic check_aborted_ports();
        if (eng_aborting) $fatal(1, "tb: after ABORT eng_aborting is 1 with BUSY 0");
        if (!u_mon.got_last) $fatal(1, "tb: after ABORT: no tlast beat (batch %0d)", batch);
        if (m_tvalid) $fatal(1, "tb: after ABORT a beat is offered");
        if (u_mon.ar_out != 0) $fatal(1, "tb: after ABORT %0d reads outstanding", u_mon.ar_out);
        st_tails += int'(u_mon.got_tail);
    endtask

    // STATUS as read right after an abort, before a GO; tail: km_mon saw the closing beat
    task automatic check_aborted_status(input logic [31:0] st, input bit tail);
        if (st[ST_BUSY] || st[ST_AB_ST +: 2] != 2'd0 || st[ST_CALIB_ERR] || st[ST_DONE]) $fatal(1, "tb: after ABORT STATUS %h", st);
        if (st[ST_ABORT_TAIL] != tail) $fatal(1, "tb: after ABORT ABORT_TAIL %0d, closing beat seen %0d", st[ST_ABORT_TAIL], tail);
        st_abstat++;
    endtask

    // the reset release: a write of SCRATCH and a read of MAGIC offered from the first cycle with rst_n 1. km_rst releases
    // 2 cycles late, so the ready signals are 0 in 2 cycles, and nothing offered in them may be lost
    int rst_wait = -1;         // cycles with rst_n 1 before AWREADY
    task automatic reset_release();
        bit aw, w, ar, b, r;
        int k;
        aw = 1'b0; w = 1'b0; ar = 1'b0; b = 1'b0; r = 1'b0; k = 0;
        repeat (5) @(negedge clk);          // p_ctrl raises rst_n at this same negedge
        while (!(b && r)) begin
            awaddr = CSR_SCRATCH; wdata = 32'hC0DE_2A55; wstrb = 4'hF; araddr_l = CSR_MAGIC;
            awvalid = !aw; wvalid = !w; arvalid_l = !ar; bready = 1'b1; rready_l = 1'b1;
            #1;
            if (k == 0 && !rst_n) $fatal(1, "tb: reset release: rst_n is still 0");
            if (awready != wready && !aw) $fatal(1, "tb: reset release: AWREADY %b WREADY %b", awready, wready);
            if (awvalid && awready) begin
                aw = 1'b1; rst_wait = k;
                if (!(&u_dut.lane_rst_n) || !(&u_dut.probe_rst_n) || !(&u_dut.vote_rst_n) || !u_dut.net_rst_n || !u_dut.io_rst_n)
                    $fatal(1, "tb: reset release: a CSR write accepted with an engine block still in reset");
            end
            if (wvalid && wready) w = 1'b1;
            if (arvalid_l && arready_l) ar = 1'b1;
            if (bvalid) begin if (!aw || !w) $fatal(1, "tb: reset release: B before AW and W"); b = 1'b1; end
            if (rvalid_l) begin
                if (!ar || rdata_l != KM_MAGIC) $fatal(1, "tb: reset release: MAGIC reads %h", rdata_l);
                r = 1'b1;
            end
            k++;
            if (k > 50) $fatal(1, "tb: reset release: a transfer offered at the release was lost (B %0d R %0d)", b, r);
            @(negedge clk);
        end
        awvalid = 1'b0; wvalid = 1'b0; arvalid_l = 1'b0;
        if (rst_wait != 2) $fatal(1, "tb: reset release: AWREADY after %0d cycles, expected 2", rst_wait);
        begin
            logic [31:0] v;
            axl_rd(CSR_SCRATCH, v);
            if (v != 32'hC0DE_2A55) $fatal(1, "tb: reset release: SCRATCH reads %h", v);
            axl_wr(CSR_SCRATCH, 32'd0, 4'hF);
        end
    endtask

    function automatic int n_head_cells();
        int s;
        s = 0;
        for (int j = 0; j < nlk; j++) if (x_cells[j] == x_head_cells) s++;
        return s;
    endfunction

    int ab_ncomp = 0, ab_xw = 0, ab_frags = 0, ab_calls = 0;   // p_seq

    function automatic int nlk_of_prefix(input int n);
        int s;
        s = 0;
        for (int p = 0; p < n; p++) s += f_ln[bl[p]];
        return s;
    endfunction

    // BASES, LOOKUPS[c] and LINES[c] of the first n fragments of the batch
    task automatic prefix_expect(input int n, output longint xb, output longint xlk [NCH], output longint xln [NCH]);
        xb = 0;
        for (int c = 0; c < NCH; c++) begin xlk[c] = 0; xln[c] = 0; end
        for (int p = 0; p < n; p++) begin
            int f;
            f = bl[p];
            if (!f_flags[f][FLAG_MALFORMED] && !f_flags[f][FLAG_OVERSIZE]) xb += longint'(f_n[f]) - longint'(f_flags[f][FLAG_PAIRED]);
            for (int j = 0; j < f_ln[f]; j++) begin
                int c;
                c = x_ch[f_l0[f] + j];
                xlk[c]++;
                begin
                    logic [31:0] h0, h1;
                    h0 = x_home[f_l0[f] + j] >> 4;
                    h1 = (x_home[f_l0[f] + j] + 32'(x_cells[f_l0[f] + j]) - 32'd1) >> 4;
                    xln[c] += longint'(32'(h1 - h0)) + 1;
                end
            end
        end
    endtask

    function automatic int nlk_of_batch();
        int s;
        s = 0;
        for (int p = 0; p < bl_n; p++) s += f_ln[bl[p]];
        return s;
    endfunction

`ifdef KM_PERF
`include "km_perf.svh"
`endif

    // ------------------------------------------------------------------------------------------- p_ctrl
    string gen, run, set_name, dir_name;
    int    model = 3, nseeds = 2;
    int    perm [MAXF];

    // the loaded set's fragments of database d, in set order (into bl), optionally shuffled
    task automatic list_db(input int d, input bit shuffle);
        int m;
        bl_n = 0;
        for (int f = 0; f < nf; f++) if (f_db[f] == d) begin bl[bl_n] = f; bl_n++; end
        if (shuffle) for (int i = bl_n - 1; i > 0; i--) begin
            int j, t;
            j = $urandom % (i + 1);
            t = bl[i]; bl[i] = bl[j]; bl[j] = t;
        end
        m = bl_n;
        for (int i = 0; i < m; i++) perm[i] = bl[i];
    endtask

    // perm[a .. b-1] as the batch list
    task automatic sub(input int a, input int b);
        bl_n = 0;
        for (int i = a; i < b; i++) begin bl[bl_n] = perm[i]; bl_n++; end
    endtask

    task automatic batch_opts(input bit tr, input int bpm);
        rq_trace = tr; rq_bp = bpm; rq_gap = 50; rq_hold = 0; rq_early = -1; rq_abort = 0; rq_cut = 0; rq_busyw = 1'b0;
        rq_late = 1'b0; rq_pre = 0; rq_aboff = 0; rq_abin = 0;
        rq_slverr = 1'b0; rq_sterr = 0;
    endtask

    // every database of the loaded set: one batch with TRACE 1 and 0, three shuffled sub-batches with TRACE 0 and 1
    task automatic run_loaded(input int seeds, input int m);
        for (int s = 0; s < seeds; s++) begin
            op_a = m; op_b = s; op(OP_MODEL);
            for (int d = 0; d < ndb; d++) begin
                int n;
                op_a = d; op(OP_DB);
                for (int t = 0; t < 2; t++) begin
                    list_db(d, 1'b0);
                    batch_opts(t == 0, s == 0 ? 0 : 300);
                    op(OP_BATCH);
                end
                for (int t = 0; t < 2; t++) begin
                    list_db(d, 1'b1);
                    n = bl_n;
                    for (int q = 0; q < 3; q++) begin
                        sub(q * n / 3, (q + 1) * n / 3);
                        batch_opts(t == 1, s == 0 ? 0 : 300);
                        if (bl_n > 0) op(OP_BATCH);
                    end
                end
            end
        end
    endtask

    task automatic load(input string dir);
        op_str = dir;
        op(OP_LOAD);
    endtask

    int   want_cases = 0;
`ifdef KM_PERF
    int   perf_frags = 10000;                // fragments of the perf set (+frags; Gate 2's single-end sets: 20000)
    bit   perf_se = 1'b0;                    // +se=1: a single-end set, one read per fragment (adds the PERF SE lines)
`endif
    initial begin : p_ctrl
        if (!$value$plusargs("gen=%s", gen)) $fatal(1, "tb: +gen=<tb/gen> missing");
        if (!$value$plusargs("run=%s", run)) run = "set";
        void'($value$plusargs("model=%d", model));
        void'($value$plusargs("seeds=%d", nseeds));
        void'($value$plusargs("cases=%d", want_cases));
        if (model < 0 || model > 3) $fatal(1, "tb: model %0d", model);
        repeat (5) @(negedge clk);
        rst_n = 1'b1;
        repeat (5) @(negedge clk);
        op_str = ""; op_a = 0; op_b = 0; op(OP_MODEL);
        if (run == "set") begin
            if (!$value$plusargs("set=%s", set_name)) $fatal(1, "tb: +set missing");
            load({gen, "/", set_name});
            if (want_cases != 0 && nf != want_cases) $fatal(1, "tb: %s: %0d cases, the full set has %0d", set_name, nf, want_cases);
            run_loaded(nseeds, model);
            $display("PASS tb_km_top NL%0d %s M%0d %0d cases x %0d seeds x 4 batchings (NV %0d, NHM %0d; %0d batches, %0d fragments, %0d record words, %0d lookups, %0d engine cycles)",
                     NLANE, set_name, model, nf, nseeds, NVOTE, NHM, st_batches, st_frags, st_words, st_lookups, st_cycles);
        end else if (run == "all") begin
            string sets [5];
            int tot;
            sets = '{"synth", "edge", "layout", "paired", "real"};
            tot = 0;
            foreach (sets[i]) begin
                load({gen, "/", sets[i]});
                tot += nf;
                run_loaded(nseeds, model);
            end
            if (want_cases != 0 && tot != want_cases) $fatal(1, "tb: %0d cases, expected %0d", tot, want_cases);
            if (st_inflight == 0 || (model == 3 && st_arstall == 0)) $fatal(1, "tb: AR_STALL / INFLIGHT never counted");
            $display("COUNTERS AR_STALL %0d INFLIGHT %0d summed over the channels and batches, each equal to km_mon's (mean read latency %0.1f cycles)",
                     st_arstall, st_inflight, real'(st_inflight) / real'(u_mon.ar_total));
            $display("PASS tb_km_top NL%0d %0d cases (NV %0d, NHM %0d, M%0d x %0d seeds x 4 batchings; %0d batches, %0d fragments, %0d record words, %0d lookups, %0d engine cycles; the %0d-lane return arbiter of km_net exercised)",
                     NLANE, tot, NVOTE, NHM, model, nseeds, st_batches, st_frags, st_words, st_lookups, st_cycles, NLANE);
`ifdef KM_PERF
        end else if (run == "perf") begin
            // Task 13: one throughput set (one database), one batch, TRACE 0, no back-pressure, no input bubbles
            if (!$value$plusargs("set=%s", set_name)) $fatal(1, "tb: +set missing");
            load({gen, "/", set_name});
            op_a = 0; op(OP_DB);
            list_db(0, 1'b0);
            void'($value$plusargs("frags=%d", perf_frags));
            void'($value$plusargs("se=%b", perf_se));
            if (ndb != 1 || nf != perf_frags || bl_n != perf_frags)
                $fatal(1, "tb: perf set: %0d databases, %0d fragments, %0d in the batch; want 1 / %0d / %0d", ndb, nf, bl_n, perf_frags, perf_frags);
            for (int f = 0; f < nf; f++)
                if (f_flags[f][FLAG_PAIRED] == perf_se) $fatal(1, "tb: perf set: fragment %0d PAIRED %0d with +se=%0d", f, f_flags[f][FLAG_PAIRED], perf_se);
            batch_opts(1'b0, 0);
            rq_gap = 0;
            op(OP_BATCH);
            if (perf_se) perf_report_se();
            perf_report(set_name);
            $display("PASS tb_km_top perf %s NL%0d NV %0d NHM %0d: %0d fragments, %0d record words, %0d lookups, %0d engine cycles, every record, lookup and line checked (km_rate_bfm)",
                     set_name, NLANE, NVOTE, NHM, st_frags, st_words, st_lookups, st_cycles);
`endif
        end else if (run == "dir") begin
            if (!$value$plusargs("dir=%s", dir_name)) $fatal(1, "tb: +dir missing");
            run_dir(dir_name);
        end else $fatal(1, "tb: +run=%s", run);
        $finish;
    end

    // ---------------------------------------------------------------------------------- directed cases
    task automatic run_dir(input string d);
        logic [31:0] v, v2;
        if (d == "malformed_mix" || d == "oversize" || d == "probe_overrun" || d == "taxon_err" || d == "depth_err") begin
            load({gen, "/directed/", d});
            if (nf != x_nfrags) $fatal(1, "tb: %s: %0d fragments, gen_directed wrote %0d", d, nf, x_nfrags);
            for (int pass = 0; pass < 2; pass++) begin
                op_a = pass == 0 ? 3 : 1; op_b = pass; op(OP_MODEL);
                op_a = 0; op(OP_DB);
                list_db(0, 1'b0);
                batch_opts(pass == 0, pass == 0 ? 300 : 0);
                rq_sterr = x_sterr;
                op(OP_BATCH);
            end
            $display("PASS tb_km_top dir %s %0d fragments x 2 (TRACE 1 under M3 with 30 %% back-pressure, TRACE 0 under M1; STATUS errors %h; %0d lookups, max cells %0d)",
                     d, nf, x_sterr, st_lookups, st_maxcells);
        end else if (d == "long_trace" || d == "long_probe") begin
            load({gen, "/directed/", d});
            if (nf != x_nfrags) $fatal(1, "tb: %s: %0d fragments, gen_directed wrote %0d", d, nf, x_nfrags);
            op_a = d == "long_trace" ? 1 : 2; op_b = 0; op(OP_MODEL);
            op_a = 0; op(OP_DB);
            list_db(0, 1'b0);
            batch_opts(1'b1, 300);
            rq_hold = d == "long_trace" ? 2 : 1;
            op(OP_BATCH);
            if (d == "long_trace" && st_trbp_max == 0) $fatal(1, "tb: long_trace: no back-pressure on the head lane's trace FIFO");
            if (d == "long_probe" && (st_maxcells != x_head_cells || lk_n39 != n_head_cells()))
                $fatal(1, "tb: long_probe: max cells %0d (want %0d), %0d probes of %0d cells (want %0d)", st_maxcells,
                       x_head_cells, lk_n39, x_head_cells, n_head_cells());
            list_db(0, 1'b0);
            batch_opts(1'b0, 0);
            op(OP_BATCH);
            if (d == "long_trace")
                $display("PASS tb_km_top dir long_trace %0d fragments x 2 (head: %0d TRACE records; output held until the input stalled >= %0d cycles with %0d / %0d lanes holding a CALL and the head lane's 1,024-entry trace FIFO full, back-pressure on it %0d cycles; then TRACE 0)",
                         nf, x_head_trace, HOLD_STALL, st_full_lanes_min, NLANE, st_trbp_max);
            else
                $display("PASS tb_km_top dir long_probe %0d fragments x 2 (longest probe %0d cells, %0d probes of %0d cells incl. the head fragment's; output held until the input stalled >= %0d cycles with %0d / %0d lanes holding a CALL; then TRACE 0)",
                         nf, st_maxcells, n_head_cells(), x_head_cells, HOLD_STALL, st_full_lanes_min, NLANE);
        end else if (d == "two_batches") begin
            logic [31:0] gc0, gc1, t0lo, t1lo;
            load({gen, "/synth"});
            axl_rand = 1'b1;
            op_a = 2; op_b = 0; op(OP_MODEL);
            op_a = 0; op(OP_DB);
            op_addr = CSR_SCRATCH; op_data = 32'h5A5A_1234; op_strb = 4'hF; op(OP_WR);
            // batch 1: early tlast (FRAMING_ERR), an SLVERR line (READ_ERR), refused writes while BUSY (BUSY_ERR)
            list_db(0, 1'b0); sub(0, 120);
            batch_opts(1'b1, 300);
            rq_early = 3; rq_slverr = 1'b1; rq_busyw = 1'b1;
            rq_sterr = (1 << ST_FRAMING_ERR) | (1 << ST_READ_ERR) | (1 << ST_BUSY_ERR);
            op(OP_BATCH);
            rd(CSR_GO_COUNT, gc0); rd(CSR_T_GO, t0lo);
            // batch 2 at once: every sticky bit and counter cleared, read_index from 0, the shell kept
            list_db(0, 1'b0); sub(120, 240);
            batch_opts(1'b0, 0);
            op(OP_BATCH);
            rd(CSR_GO_COUNT, gc1); rd(CSR_T_GO, t1lo);
            if (gc1 != gc0 + 32'd1) $fatal(1, "tb: two_batches: GO_COUNT %0d then %0d", gc0, gc1);
            if (t1lo == t0lo) $fatal(1, "tb: two_batches: T_GO not latched again");
            expect_rd(CSR_SCRATCH, 32'h5A5A_1234, "SCRATCH kept by GO");
            $display("PASS tb_km_top dir two_batches 120 + 120 fragments (batch 1: early tlast, SLVERR line, %0d refused writes while BUSY; batch 2: STATUS DONE only, counters of batch 2 only, read_index from 0, GO_COUNT %0d, shell kept; %0d AXI-Lite writes and %0d reads with random AW / W skew and B / R back-pressure)",
                     22, gc1, st_axl_w, st_axl_r);
        end else if (d == "empty_batch") begin
            logic [31:0] gc0;
            load({gen, "/synth"});
            op_a = 1; op_b = 0; op(OP_MODEL);
            op_a = 0; op(OP_DB);
            // a refused write leaves CFG_ERR; the empty GO must clear it
            wr(CSR_NODE_COUNT, 32'h0004_0001);
            rd(CSR_STATUS, v);
            if (!v[ST_CFG_ERR]) $fatal(1, "tb: empty_batch: CFG_ERR not set (STATUS %h)", v);
            rd(CSR_GO_COUNT, gc0);
            for (int e = 0; e < 2; e++) begin
                wr(CSR_N_FRAGS, 32'd0);
                wr(CSR_GO, 32'd1);
                rd(CSR_STATUS, v);
                if (v != 32'(1 << ST_DONE)) $fatal(1, "tb: empty batch %0d: STATUS %h, expected DONE only", e, v);
                expect_rd(CSR_ENG_CYC, 32'd0, "ENG_CYC of an empty batch");
                expect_rd(CSR_FRAGS_IN, 32'd0, "FRAGS_IN of an empty batch");
                expect_rd(CSR_CALLS_OUT, 32'd0, "CALLS_OUT of an empty batch");
                expect_rd(CSR_LINES0, 32'd0, "LINES[0] of an empty batch");
                expect_rd(CSR_GO_COUNT, gc0 + 32'(e) + 32'd1, "GO_COUNT after an empty batch");
            end
            // the next batch's stream is offered before its GO: nothing may be taken
            list_db(0, 1'b0); sub(0, 60);
            batch_opts(1'b1, 300);
            dir_empty_check();
            $display("PASS tb_km_top dir empty_batch (2 x N_FRAGS = 0: DONE at once, counters 0, CFG_ERR cleared, no beat taken in 2,000 cycles with a beat offered, no output; then 60 fragments)");
        end else if (d == "abort") begin
            load({gen, "/synth"});
            op_a = 1; op_b = 0; op(OP_MODEL);
            op_a = 0; op(OP_DB);
            // an ABORT while idle is harmless
            wr(CSR_ABORT, 32'd1);
            op_a = 100; op(OP_IDLE);
            rd(CSR_STATUS, v);
            if (v != 32'd0) $fatal(1, "tb: ABORT while idle: STATUS %h, expected 0", v);
            if (u_mon.n_tails != 0 || m_tvalid) $fatal(1, "tb: ABORT while idle sent a beat");
            // 1: the stream ends early (tlast before N_FRAGS) and no more beats: BUSY stays, ABORT recovers
            list_db(0, 1'b0); sub(0, 100);
            batch_opts(1'b1, 0);
            rq_abort = 1; rq_cut = 120;
            op(OP_BATCH);
            v = 32'(st_quiet);
            list_db(0, 1'b0);
            batch_opts(1'b1, 300);
            op(OP_BATCH);
            // 2: ABORT in the middle of a batch with reads outstanding
            op_a = 3; op_b = 1; op(OP_MODEL);
            list_db(0, 1'b0);
            batch_opts(1'b1, 300);
            rq_abort = 2;
            op(OP_BATCH);
            v2 = 32'(st_abort_out);
            list_db(0, 1'b0);
            batch_opts(1'b0, 0);
            op(OP_BATCH);
            $display("PASS tb_km_top dir abort NL%0d (1: stream cut short; stuck state reached %0d cycles after the last beat (no read outstanding and the output unchanged for 2,000 cycles, every whole fragment's records out), BUSY held, GO refused, ABORT -> idle with every counter frozen and exact; 2: ABORT mid-batch with %0d reads outstanding, counters frozen; a second ABORT during it dropped without a flag, a third after it clears ABORT_TAIL and sends no beat; each followed by a clean 240-fragment batch)",
                     NLANE, v, v2);
        end else if (d == "late_tlast") begin
            // the batch's last beat without tlast: FRAMING_ERR, the engine drains to the next tlast; the next GO comes
            // during the drain, its stream starts with the drain's 3 beats (ENG_CYC opens after them)
            load({gen, "/synth"});
            axl_rand = 1'b1;
            op_a = 2; op_b = 0; op(OP_MODEL);
            op_a = 0; op(OP_DB);
            list_db(0, 1'b0); sub(0, 80);
            batch_opts(1'b1, 300);
            rq_late = 1'b1;
            rq_sterr = 1 << ST_FRAMING_ERR;
            op(OP_BATCH);
            list_db(0, 1'b0); sub(80, 160);
            batch_opts(1'b0, 300);
            rq_pre = 3;
            op(OP_BATCH);
            list_db(0, 1'b0); sub(160, 240);
            batch_opts(1'b1, 0);
            op(OP_BATCH);
            $display("PASS tb_km_top dir late_tlast 80 + 80 + 80 fragments (batch 1 last beat tlast 0: FRAMING_ERR, drain; GO 2 during the drain, 3 drain beats ahead of batch 2's stream, ENG_CYC / IN_STARVE / OUT_STALL equal to km_mon's window opened after them; batch 3 clean; %0d AXI-Lite writes and %0d reads with random AW / W skew and B / R back-pressure)",
                     st_axl_w, st_axl_r);
        end else if (d == "csr") begin
            run_csr();
        end else if (d == "abort_hold") begin
            int h0;
            load({gen, "/synth"});
            op_a = 3; op_b = 0; op(OP_MODEL);
            op_a = 0; op(OP_DB);
            h0 = 0;
            for (int q = 0; q < 6; q++) begin
                // ABORT 0, 1, 2 .. cycles after the first beat is offered, and with the slice full (-1)
                list_db(0, 1'b0);
                batch_opts(q[0] == 1'b0, 0);
                rq_abort = 3; rq_cut = q == 5 ? -1 : q;
                op(OP_BATCH);
                if (st_held < 2 || st_held > 3 || (q == 5 && st_held != 3)) $fatal(1, "tb: abort_hold: %0d beats after the ABORT", st_held);
                h0 = st_held;
                list_db(0, 1'b0); sub(0, 60);
                batch_opts(1'b1, 300);
                op(OP_BATCH);
            end
            $display("PASS tb_km_top dir abort_hold (6 ABORTs with the output not ready, 0-4 cycles after the first beat was offered and once the slice was full, %0d cycles after it: each held beat stable until taken, %0d closing beats, BUSY 1 with AB_ST 3 until the closing beat is taken, ABORT_TAIL 1; slice full: %0d record beats then the closing beat; each followed by a clean 60-fragment batch)",
                     st_fill, st_tails, h0 - 1);
        end else if (d == "abort_last") begin
            load({gen, "/synth"});
            op_a = 2; op_b = 0; op(OP_MODEL);
            op_a = 0; op(OP_DB);
            for (int q = 0; q < 10; q++) begin
                list_db(0, 1'b0); sub(0, 30 + q);
                batch_opts(q[0], 0);
                rq_abort = 4; rq_aboff = q == 0 ? -1 : q == 9 ? -2 : q;
                op(OP_BATCH);
                if ((q == 0 && st_held != 1) || (q == 9 && st_held != 2)) $fatal(1, "tb: abort_last: %0d beats after the ABORT", st_held);
                list_db(0, 1'b0); sub(30, 90);
                batch_opts(1'b1, 300);
                op(OP_BATCH);
            end
            if ((st_offs & 32'h7C) != 32'h7C) $fatal(1, "tb: abort_last: offsets seen %b, want -2 .. +2", st_offs);
            if (st_tails != 0) $fatal(1, "tb: abort_last: %0d closing beats", st_tails);
            $display("PASS tb_km_top dir abort_last NL%0d (ABORT with the batch's tlast beat held, alone and behind another beat, and ABORT accepted -2 .. +5 cycles after the cycle it was taken (offset mask %b, bit 4 = the same cycle, bit 5 = one cycle after): one tlast beat each time, no closing beat, ABORT_TAIL 0, DONE 0; each followed by a clean 60-fragment batch)", NLANE, st_offs);
        end else if (d == "abort_push") begin
            load({gen, "/synth"});
            op_a = 0; op_b = 0; op(OP_MODEL);               // fixed latency, no gaps: the same batch takes the same cycles
            op_a = 0; op(OP_DB);
            for (int h = 0; h < 3; h++) begin
                for (int q = -5; q <= 4; q++) begin
                    // an idle ABORT first: every arbiter starts from reset, as in the batch the push cycle is learnt from
                    wr(CSR_ABORT, 32'd0);
                    op_a = 100; op(OP_IDLE);
                    list_db(0, 1'b0); sub(0, 30);
                    batch_opts(h[0], 0);
                    rq_gap = 0;
                    if (q == -5) begin
                        op(OP_BATCH);
                        sweep_ref = pu_push;
                        if (sweep_ref < 50 || pu_seen != pu_push) $fatal(1, "tb: abort_push: learnt push cycle %0d (offered %0d)", sweep_ref, pu_seen);
                        continue;
                    end
                    rq_abort = 7; rq_cut = q; rq_aboff = h;
                    op(OP_BATCH);
                    list_db(0, 1'b0); sub(30, 60);
                    batch_opts(1'b1, 300);
                    op(OP_BATCH);
                end
                if (sw_own[h] == 0 || sw_tail[h] == 0) $fatal(1, "tb: abort_push: output variant %0d: %0d own tlast beats, %0d closing beats: both must occur", h, sw_own[h], sw_tail[h]);
                if (sw_own[h] != 4 || sw_tail[h] != 5) $fatal(1, "tb: abort_push: output variant %0d: %0d own tlast beats, %0d closing beats, expected 4 and 5", h, sw_own[h], sw_tail[h]);
            end
            $display("PASS tb_km_top dir abort_push NL%0d (ab_req -4 .. +4 cycles around the push of the batch's tlast beat into u_mout, each offset hit exactly; output ready: %0d own tlast beats, %0d closing beats; not ready for the last beat: %0d, %0d; not ready for the last two: %0d, %0d; closing beat for -4 .. 0, own tlast for +1 .. +4, exactly one tlast beat each time, ABORT_TAIL as read; %0d aborts held in AB_TAIL with BUSY 1; each followed by a clean 30-fragment batch)",
                     NLANE, sw_own[0], sw_tail[0], sw_own[1], sw_tail[1], sw_own[2], sw_tail[2], sw_held);
        end else if (d == "abort_drain") begin
            load({gen, "/synth"});
            op_a = 3; op_b = 0; op(OP_MODEL);
            op_a = 0; op(OP_DB);
            for (int q = 0; q < 4; q++) begin
                list_db(0, 1'b0);
                batch_opts(q[0], q[1] ? 300 : 0);
                rq_abort = 5; rq_abin = 40; rq_gap = q[0] ? 300 : 0;
                op(OP_BATCH);
                if (st_abin != 40) $fatal(1, "tb: abort_drain: %0d beats", st_abin);
                list_db(0, 1'b0);
                batch_opts(1'b1, 300);
                op(OP_BATCH);
            end
            $display("PASS tb_km_top dir abort_drain (4 ABORTs, %0d input beats taken and dropped during each, with 0 and 30 %% bubbles; the next 240-fragment batch bit-exact)", st_abin);
        end else if (d == "abort_random") begin
            int span, nrun;
            load({gen, "/synth"});
            op_a = 3; op_b = 0; op(OP_MODEL);
            op_a = 0; op(OP_DB);
            nrun = 200;
            for (int q = 0; q < nrun; q++) begin
                list_db(0, 1'b1); sub(0, 40);
                batch_opts(q[1], 300);
                if (q % 50 == 0) begin
                    // the span of the random cycle: this batch's own length (TRACE 1 and 0 alike), and 5 % beyond DONE
                    longint c0;
                    c0 = st_cycles;
                    op(OP_BATCH);
                    span = int'(st_cycles - c0) * 21 / 20;
                end
                rq_abort = 6; rq_aboff = int'(q[0]);
                rq_cut = $urandom % span;
                rq_abin = $urandom % 30;
                op(OP_BATCH);
            end
            if (st_aborts != nrun || st_tails + st_abidle < nrun - 10 || st_abstat != nrun || st_tails < nrun / 2 || st_abidle == 0)
                $fatal(1, "tb: abort_random: %0d aborts, %0d closing beats, %0d after DONE", st_aborts, st_tails, st_abidle);
            $display("PASS tb_km_top dir abort_random NL%0d (%0d ABORTs at random cycles under M3 with 30 %% output back-pressure: %0d closing beats, %0d own tlast beats held or taken around the ABORT, %0d after DONE; each followed by a GO at once (100 after STATUS reads BUSY 0, 100 in the first cycle after eng_aborting falls with STATUS read in the GO's own cycle) and the 40-fragment batch bit-exact with exact counters)",
                     NLANE, st_aborts, st_tails, nrun - st_tails - st_abidle, st_abidle);
        end else if (d == "calib_gate") begin
            logic [31:0] gc0;
            load({gen, "/synth"});
            op_a = 1; op_b = 0; op(OP_MODEL);
            op_a = 0; op(OP_DB);
            list_db(0, 1'b0); sub(0, 40);
            batch_opts(1'b1, 0);
            wr(CSR_N_FRAGS, 32'd40);
            rd(CSR_GO_COUNT, gc0);
            foreach (calib_bad[i]) begin
                calib = calib_bad[i];
                op_a = 5; op(OP_IDLE);
                expect_rd(CSR_CALIB, {28'd0, calib_bad[i]}, "CALIB");
                wr(CSR_GO, 32'd1);
                expect_rd(CSR_STATUS, 32'(1 << ST_CALIB_ERR), "STATUS after a GO with CALIB != 0xF");
                expect_rd(CSR_GO_COUNT, gc0, "GO_COUNT after a refused GO");
            end
            op_a = 200; op(OP_IDLE);
            if (u_mon.ar_total != 0 || u_mon.in_total != 0 || m_tvalid) $fatal(1, "tb: calib_gate: the refused GO started the engine");
            calib = 4'hF;
            op_a = 5; op(OP_IDLE);
            expect_rd(CSR_CALIB, 32'hF, "CALIB");
            expect_rd(CSR_STATUS, 32'(1 << ST_CALIB_ERR), "CALIB_ERR is sticky");
            op(OP_BATCH);
            $display("PASS tb_km_top dir calib_gate (CALIB 0x7 0xE 0x0: GO refused, BUSY 0, CALIB_ERR 1, GO_COUNT unchanged, no read; then CALIB 0xF: CALIB_ERR sticky until the GO, 40 fragments, STATUS DONE only)");
        end else $fatal(1, "tb: unknown directed case %s", d);
    endtask

    task automatic dir_empty_check();
        // a beat is offered for 2,000 cycles with no batch running: nothing is taken, nothing comes out
        logic [31:0] v;
        longint in0;
        in0 = u_mon.in_total;
        in_offer = 1'b1;
        op_a = 2000; op(OP_IDLE);
        in_offer = 1'b0;
        op_a = 2; op(OP_IDLE);
        if (u_mon.in_total != in0) $fatal(1, "tb: empty batch: %0d beats taken without a batch", u_mon.in_total - in0);
        if (u_mon.out_beats != 0) $fatal(1, "tb: empty batch: an output beat");
        rd(CSR_STATUS, v);
        if (v != 32'(1 << ST_DONE)) $fatal(1, "tb: empty batch: STATUS %h after the wait", v);
        op(OP_BATCH);
    endtask

    task automatic run_csr();
        logic [31:0] v;
        load({gen, "/synth"});
        axl_rand = 1'b1;
        op_a = 1; op_b = 0; op(OP_MODEL);
        op_a = 0; op(OP_DB);
        expect_rd(CSR_MAGIC, KM_MAGIC, "MAGIC");
        expect_rd(CSR_VERSION, VER, "VERSION");
        expect_rd(CSR_CALIB, 32'hF, "CALIB");
        wr(CSR_MAGIC, 32'h1111_1111);
        expect_rd(CSR_MAGIC, KM_MAGIC, "MAGIC after a write");
        wr(CSR_SCRATCH, 32'hA5A5_A5A5);
        op_addr = CSR_SCRATCH; op_data = 32'h1234_5678; op_strb = 4'b0101; op(OP_WR);
        expect_rd(CSR_SCRATCH, 32'hA534_A578, "SCRATCH byte strobes");
        foreach (unmapped[i]) expect_rd(unmapped[i], CSR_UNMAPPED, "unmapped address");
        expect_rd(CSR_GO, CSR_UNMAPPED, "GO reads as unmapped");
        expect_rd(CSR_ABORT, CSR_UNMAPPED, "ABORT reads as unmapped");
        expect_rd(CSR_TAX_DATA, 32'd0, "TAX_DATA reads 0");
        rd(CSR_UPTIME, v);
        op_a = 100; op(OP_IDLE);
        begin
            logic [31:0] v2;
            rd(CSR_UPTIME, v2);
            if (v2 - v < 100) $fatal(1, "tb: UPTIME advanced %0d in more than 100 cycles", v2 - v);
        end
        // configuration byte strobes: C keeps bytes 0 and 2
        rd(CSR_C, v);
        op_addr = CSR_C; op_data = 32'hFFEE_DDCC; op_strb = 4'b1010; op(OP_WR);
        expect_rd(CSR_C, {8'hFF, v[23:16], 8'hDD, v[7:0]}, "C byte strobes");
        wr(CSR_C, v);
        // refused values (CFG_ERR), accepted limits
        rd(CSR_NODE_COUNT, v);
        wr(CSR_NODE_COUNT, 32'h0004_0001);
        expect_rd(CSR_NODE_COUNT, v, "NODE_COUNT = 2^18 + 1 refused");
        wr(CSR_NODE_COUNT, 32'h0008_0000);
        expect_rd(CSR_NODE_COUNT, v, "NODE_COUNT = 2^19 refused");
        expect_rd(CSR_STATUS, 32'(1 << ST_CFG_ERR), "CFG_ERR after refused NODE_COUNT");
        wr(CSR_NODE_COUNT, 32'h0004_0000);
        expect_rd(CSR_NODE_COUNT, 32'h0004_0000, "NODE_COUNT = 2^18 accepted");
        wr(CSR_NODE_COUNT, v);
        rd(CSR_S0 + 16'd8, v);
        wr(CSR_S0 + 16'd8, 32'h0400_0001);
        expect_rd(CSR_S0 + 16'd8, v, "S2 = 2^26 + 1 refused");
        wr(CSR_S0 + 16'd8, 32'h0400_0000);
        expect_rd(CSR_S0 + 16'd8, 32'h0400_0000, "S2 = 2^26 accepted");
        wr(CSR_S0 + 16'd8, v);
        // BASE bits [5:0] read 0; TAX_ADDR auto-increment
        rd(CSR_BASE0, v);
        wr(CSR_BASE0, v | 32'h3F);
        expect_rd(CSR_BASE0, v, "BASE0 bits [5:0] ignored");
        rd(CSR_TAX_ADDR, v);
        wr(CSR_TAX_ADDR, 32'h0003_FFFE);
        expect_rd(CSR_TAX_ADDR, 32'h0003_FFFE, "TAX_ADDR");
        wr(CSR_TAX_DATA, 32'd0); wr(CSR_TAX_DATA, 32'd0); wr(CSR_TAX_DATA, 32'd0);
        expect_rd(CSR_TAX_ADDR, 32'h0000_0001, "TAX_ADDR auto-increment wraps at 2^18");
        wr(CSR_TAX_ADDR, v);
        // GO clears CFG_ERR; a clean batch afterwards (the configuration is intact)
        rd(CSR_STATUS, v);
        if (v != 32'(1 << ST_CFG_ERR) && v != (32'(1 << ST_CFG_ERR) | 32'(1 << ST_DONE)))
            $fatal(1, "tb: csr: STATUS %h before GO", v);
        list_db(0, 1'b0); sub(0, 40);
        batch_opts(1'b1, 0);
        op(OP_BATCH);
        $display("PASS tb_km_top dir csr (MAGIC VERSION SCRATCH strobes, %0d unmapped reads, UPTIME, C strobes, NODE_COUNT / S_c refused and limits, BASE low bits, TAX_ADDR auto-increment, CFG_ERR cleared by GO; 40 fragments; %0d AXI-Lite writes and %0d reads with random AW / W skew and B / R back-pressure)",
                 $size(unmapped) + 2, st_axl_w, st_axl_r);
    endtask

    logic [3:0]  calib_bad [3] = '{4'h7, 4'hE, 4'h0};
    logic [15:0] unmapped [7] = '{16'h0018, 16'h03E0, 16'h0034, 16'h00FC, 16'h0138, 16'h0204, 16'hFFFC};

endmodule
// verilator lint_on UNUSEDSIGNAL

`default_nettype wire
