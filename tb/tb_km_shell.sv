// SPDX-License-Identifier: Apache-2.0
// Provenance: set loader, database loader and memory-model settings from tb/tb_km_top.sv of this core (Gate 1 Task 10,
//   2026-12-21 state); the slice generate blocks follow tb/tb_km_buf.sv (Gate 2 Task 3).
// tb_km_shell (kmer Gate 2 Task 4): km_buf and km_top together, as the shell connects them (docs/rtl.md §13).
//
//   p_host -> p_axl (one AXI-Lite master) -> km_top CSRs, km_buf registers
//          -> km_xdma_bfm -> km_buf o_t* -> SL x km_skid -> km_top s_axis      m_axis -> SL x km_skid -> km_buf i_t*
//             km_top eng_aborting -> 0..4 flip-flops -> km_buf                  m<c> AR, R -> SL x km_skid each -> km_axi_rd_bfm
//
// HOST. p_host is one polling loop that follows §13.4 to the letter. A run is a plan of batches. In every pass of the loop
//   it does, in a rotating order: push the next batch count (before or after the batch's data, queue of 4); ring
//   IN_HEAD for the pwrite that has returned, then start the next one (a random chunk, split at the ring's end, any number
//   of batches ahead of the engine); GO when BUSY is 0 and the previous batch's counters are read; ring OUT_TAIL for the
//   pread that has returned, then start the next one. A batch is complete at DONE = 1, then KB_TLASTS = the
//   non-empty batches GO'ed since the flush, then the drain up to KB_LAST_HEAD; the next batch can run during that drain.
//   KB_IN_WR = KB_IN_HEAD is required after every doorbell. Recovery (also the start of every session): ABORT; BUSY = 0;
//   every pwrite and pread back; ABORT; BUSY = 0 and FLUSHING = 0; pointers 0. No km_buf register is written in between.
// EXPECTED VALUES come from tb/gen/<set>, the committed vector sets flattened by ref/tbprep.py. Checked per batch: every record
//   byte the host reads back, LAST_HEAD, LAST_INFO, STATUS, KB_STATUS, every counter of docs/rtl.md §2.3 (the cycle
//   counters against km_mon at km_top's ports), the lines each channel read. km_mon also checks the records, the abort rule and the AXI
//   reads at km_top's ports; monitors here check stream stability at km_buf's ports and the abort states' lengths.
//
// Runs (plusargs; +gen=<tb/gen>, +verilator+seed+N, +model=0..3 as in tb_km_top, default 3; BASE_c = 0 as in §13.3):
//   +run=set +set=<s>     per seed (2) and database: one plan of 9 batches: TRACE 1, TRACE 0, an empty batch, 3 shuffled parts
//                         TRACE 0, 3 shuffled parts TRACE 1. Seed 0 with a fast host, seed 1 with a slow one.
//   +run=abort +nab=N     N times: a plan of 3 batches (one in 5: 2 batches of 480 fragments, so that the ABORT meets a running input
//                         stream), ABORT at a random cycle of it (up to 5 % after its end), recovery, then a clean plan of 1 batch,
//                         bit-exact with exact counters. N / 5 more during a pwrite, N / 5 during a pread, 2 right after a GO, 2 in a running
//                         input. p_if counts what every ABORT met (ph); from N = 50 on a 0 fails the run.
//   +run=edge             the ABORT's write from 11 cycles before to 23 after the cycle in which the batch's own tlast beat is
//                         offered at m_axis, eng_aborting 0, 1 and 4 cycles late. Counted and required: the beat is in a slice, in
//                         km_buf's write stages, in the ring when the flush starts. (It cannot still be at m_axis then: the ABORT that
//                         lets it out comes no earlier than its first offer, the flush 2 cycles later, and m_axis_tready is 1 unless
//                         the ring is full; that case is `full`'s.)
//   +run=full             one batch of 36 x the real set (45,585 output beats) and a host that does not read: the output
//                         ring fills, the engine stops. (1) ABORT then: the held beats and the closing beat must leave through
//                         a full ring. (2) after the recovery the same again, but the host resumes: bit-exact. (3) the same batch
//                         once more in the same session, so both rings pass their end.
//   +run=long             batches longer than the input ring: 120 x and 58 x the real set, TRACE 0 (142,470 and 68,861 beats; ring
//                         65,536). Each batch's count is written once more than half a ring (32,768 beats) of the batch has been sent, so
//                         before the ring is full; no GO before the ring is full. ABORT with the ring full before the GO, ABORT with
//                         it full while the engine runs, then the whole plan, bit-exact.
//   file mode (Task 11):  +in_bin=<file> +batches=<file> +db=<tb/gen set or database dir> +out_bin=<file> +counters=<file>
//                         batches: lines "n_frags n_bytes trace" (km_host pack). out_bin: each batch's record bytes, one
//                         after the other; counters: JSON with km_host's names (km_check.host_counters reads a batch).
//                         Nothing is compared: error bits and unloaded lines are reported in the JSON, not fatal.
// Discipline: driven at negedge, sampled at negedge + 1; every wait has a budget; bus work in server processes.
`default_nettype none
// verilator lint_off UNUSEDSIGNAL

module tb_km_shell;
    import km_pkg::*;
    import km_buf_pkg::*;

    parameter int NLANE = 16;
    parameter int NVOTE = 8;
    parameter int NHM   = 4;
    parameter int SL    = 4;                         // slices each way on the streams, AR and R
    localparam logic [31:0] VER = 32'hC0DE_0A10;
    localparam int MAXF  = 4096, MAXFW = 1 << 16, MAXT = 1 << 16, MAXL = 1 << 16;    // the loaded set
    localparam int MAXPL = 1 << 16;                  // fragments of a plan
    localparam int MAXNB = 64;                       // batches of a plan
    localparam int MAXIB = 1 << 18;                  // input beats of a plan
    localparam int MAXOB = 1 << 18;                  // output beats of a plan
    localparam int MAXW  = 1 << 18;                  // output words of a batch
    localparam int INB   = 65536, OUTB = 32768;
    localparam logic [21:0] OUT_BASE = 22'h20_0000;
    localparam int BUDGET   = 1000000;               // cycles without progress
    localparam int AB_LIMIT = 100000;                // cycles for BUSY or FLUSHING to fall

    logic clk = 1'b0, rst_n = 1'b0, bfm_rst_n = 1'b0;
    initial forever #2 clk = ~clk;
    int cyc = 0;
    always @(posedge clk) cyc <= cyc + 1;

    // ---------------------------------------------------------------------------------------------- AXI-Lite (p_axl)
    logic [15:0] l_awaddr = '0, l_araddr = '0;
    logic [31:0] l_wdata = '0;
    logic        l_awv = 1'b0, l_wv = 1'b0, l_arv = 1'b0, l_sel = 1'b0;      // l_sel: 1 km_buf, 0 km_top
    logic        t_awr, t_wr, t_bv, t_arr, t_rv, b_awr, b_wr, b_bv, b_arr, b_rv;
    logic [1:0]  t_bresp, t_rresp, b_bresp, b_rresp;
    logic [31:0] t_rdata, b_rdata;

    // ---------------------------------------------------------------------------------------------- XDMA and km_buf
    logic [21:0]  x_awaddr, x_araddr;
    logic [7:0]   x_awlen, x_arlen;
    logic [2:0]   x_awsize, x_arsize;
    logic [1:0]   x_awburst, x_arburst, x_bresp, x_rresp;
    logic         x_awvalid, x_awready, x_wlast, x_wvalid, x_wready, x_bvalid, x_bready;
    logic         x_arvalid, x_arready, x_rlast, x_rvalid, x_rready, h2c_busy, c2h_busy;
    logic [255:0] x_wdata, x_rdata;
    logic [31:0]  x_wstrb;
    typedef struct packed { logic last; logic [31:0] keep; logic [255:0] data; } sbeat_t;
    sbeat_t       o_d, i_d, s_d, m_d;
    logic         o_v, o_r, i_v, i_r, s_v, s_r, m_v, m_r;
    logic         ea_top, ea_buf;

    km_xdma_bfm u_xdma (.clk, .rst_n,
        .awaddr(x_awaddr), .awlen(x_awlen), .awsize(x_awsize), .awburst(x_awburst), .awvalid(x_awvalid), .awready(x_awready),
        .wdata(x_wdata), .wstrb(x_wstrb), .wlast(x_wlast), .wvalid(x_wvalid), .wready(x_wready),
        .bresp(x_bresp), .bvalid(x_bvalid), .bready(x_bready),
        .araddr(x_araddr), .arlen(x_arlen), .arsize(x_arsize), .arburst(x_arburst), .arvalid(x_arvalid), .arready(x_arready),
        .rdata(x_rdata), .rresp(x_rresp), .rlast(x_rlast), .rvalid(x_rvalid), .rready(x_rready), .h2c_busy, .c2h_busy);

    km_buf u_buf (.clk, .rst_n,
        .s_axil_awaddr(l_awaddr[11:0]), .s_axil_awvalid(l_awv && l_sel), .s_axil_awready(b_awr),
        .s_axil_wdata(l_wdata), .s_axil_wstrb(4'hF), .s_axil_wvalid(l_wv && l_sel), .s_axil_wready(b_wr),
        .s_axil_bresp(b_bresp), .s_axil_bvalid(b_bv), .s_axil_bready(1'b1),
        .s_axil_araddr(l_araddr[11:0]), .s_axil_arvalid(l_arv && l_sel), .s_axil_arready(b_arr),
        .s_axil_rdata(b_rdata), .s_axil_rresp(b_rresp), .s_axil_rvalid(b_rv), .s_axil_rready(1'b1),
        .s_axi_awaddr(x_awaddr), .s_axi_awlen(x_awlen), .s_axi_awsize(x_awsize), .s_axi_awburst(x_awburst),
        .s_axi_awvalid(x_awvalid), .s_axi_awready(x_awready),
        .s_axi_wdata(x_wdata), .s_axi_wstrb(x_wstrb), .s_axi_wlast(x_wlast), .s_axi_wvalid(x_wvalid), .s_axi_wready(x_wready),
        .s_axi_bresp(x_bresp), .s_axi_bvalid(x_bvalid), .s_axi_bready(x_bready),
        .s_axi_araddr(x_araddr), .s_axi_arlen(x_arlen), .s_axi_arsize(x_arsize), .s_axi_arburst(x_arburst),
        .s_axi_arvalid(x_arvalid), .s_axi_arready(x_arready),
        .s_axi_rdata(x_rdata), .s_axi_rresp(x_rresp), .s_axi_rlast(x_rlast), .s_axi_rvalid(x_rvalid), .s_axi_rready(x_rready),
        .o_tdata(o_d.data), .o_tkeep(o_d.keep), .o_tlast(o_d.last), .o_tvalid(o_v), .o_tready(o_r),
        .i_tdata(i_d.data), .i_tkeep(i_d.keep), .i_tlast(i_d.last), .i_tvalid(i_v), .i_tready(i_r),
        .eng_aborting(ea_buf));

    // ---------------------------------------------------------------------------------------------- slices
    km_chain #(.WIDTH($bits(sbeat_t)), .N(SL)) u_so (.clk, .rst_n, .in_valid(o_v), .in_ready(o_r), .in_data(o_d),
        .out_valid(s_v), .out_ready(s_r), .out_data(s_d));
    km_chain #(.WIDTH($bits(sbeat_t)), .N(SL)) u_si (.clk, .rst_n, .in_valid(m_v), .in_ready(m_r), .in_data(m_d),
        .out_valid(i_v), .out_ready(i_r), .out_data(i_d));

    logic [3:0] ea_sr = '0;                          // eng_aborting reaches km_buf ea_lat cycles late: 0 as built, at most 4 (§13.2)
    int         ea_lat = 0;                          // p_host, changed only between runs
    always_ff @(posedge clk) ea_sr <= rst_n ? {ea_sr[2:0], ea_top} : '0;
    assign ea_buf = ea_lat == 0 ? ea_top : ea_sr[2'(ea_lat - 1)];

    typedef struct packed { logic [ADDR_W-1:0] addr; logic [7:0] len; logic [2:0] size; logic [1:0] burst; logic [CTX_W-1:0] id; } ar_t;
    typedef struct packed { logic [CTX_W-1:0] id; logic [AXI_DW-1:0] data; logic [1:0] resp; logic last; } r_t;
    ar_t            ar_d [NCH];
    ar_t            far_d [NCH];
    r_t             r_d [NCH];
    r_t             fr_d [NCH];
    logic [NCH-1:0] ar_v, ar_r, r_v, r_r, far_v, far_r, fr_v, fr_r;
    logic [NCH-1:0][ADDR_W-1:0] mar_addr;
    logic [NCH-1:0][7:0]        mar_len;
    logic [NCH-1:0][2:0]        mar_size;
    logic [NCH-1:0][1:0]        mar_burst;
    logic [NCH-1:0]             mr_last;
    int unsigned bfm_unl [NCH], bfm_ar [NCH], bfm_beats [NCH], bfm_gaps [NCH];
    for (genvar c = 0; c < NCH; c++) begin : g_ch
        km_chain #(.WIDTH($bits(ar_t)), .N(SL)) u_ar (.clk, .rst_n, .in_valid(ar_v[c]), .in_ready(ar_r[c]), .in_data(ar_d[c]),
            .out_valid(far_v[c]), .out_ready(far_r[c]), .out_data(far_d[c]));
        km_chain #(.WIDTH($bits(r_t)), .N(SL)) u_r (.clk, .rst_n, .in_valid(fr_v[c]), .in_ready(fr_r[c]), .in_data(fr_d[c]),
            .out_valid(r_v[c]), .out_ready(r_r[c]), .out_data(r_d[c]));
        km_axi_rd_bfm #(.SEED(c + 1)) u_mem (.clk, .rst_n(bfm_rst_n),
            .araddr(far_d[c].addr), .arlen(far_d[c].len), .arid(far_d[c].id), .arsize(far_d[c].size), .arburst(far_d[c].burst),
            .arvalid(far_v[c]), .arready(far_r[c]), .rid(fr_d[c].id), .rdata(fr_d[c].data), .rresp(fr_d[c].resp),
            .rlast(fr_d[c].last), .rvalid(fr_v[c]), .rready(fr_r[c]),
            .n_unloaded_reads(bfm_unl[c]), .n_ar_accepted(bfm_ar[c]), .n_beats_sent(bfm_beats[c]), .n_rgap_cycles(bfm_gaps[c]));
        assign mar_addr[c]  = ar_d[c].addr;
        assign mar_len[c]   = ar_d[c].len;
        assign mar_size[c]  = ar_d[c].size;
        assign mar_burst[c] = ar_d[c].burst;
        assign mr_last[c]   = r_d[c].last;
    end

    // ---------------------------------------------------------------------------------------------- km_top
    km_top #(.NLANE(NLANE), .NVOTE(NVOTE), .NHM(NHM), .VERSION(VER)) u_top (
        .clk, .rst_n, .calib_in(4'hF), .eng_aborting(ea_top),
        .s_axil_awaddr(l_awaddr), .s_axil_awvalid(l_awv && !l_sel), .s_axil_awready(t_awr),
        .s_axil_wdata(l_wdata), .s_axil_wstrb(4'hF), .s_axil_wvalid(l_wv && !l_sel), .s_axil_wready(t_wr),
        .s_axil_bresp(t_bresp), .s_axil_bvalid(t_bv), .s_axil_bready(1'b1),
        .s_axil_araddr(l_araddr), .s_axil_arvalid(l_arv && !l_sel), .s_axil_arready(t_arr),
        .s_axil_rdata(t_rdata), .s_axil_rresp(t_rresp), .s_axil_rvalid(t_rv), .s_axil_rready(1'b1),
        .s_axis_tdata(s_d.data), .s_axis_tkeep(s_d.keep), .s_axis_tlast(s_d.last), .s_axis_tvalid(s_v), .s_axis_tready(s_r),
        .m_axis_tdata(m_d.data), .m_axis_tkeep(m_d.keep), .m_axis_tlast(m_d.last), .m_axis_tvalid(m_v), .m_axis_tready(m_r),
        .m0_araddr(ar_d[0].addr), .m0_arlen(ar_d[0].len), .m0_arsize(ar_d[0].size), .m0_arburst(ar_d[0].burst),
        .m0_arid(ar_d[0].id), .m0_arvalid(ar_v[0]), .m0_arready(ar_r[0]), .m0_rid(r_d[0].id), .m0_rdata(r_d[0].data),
        .m0_rresp(r_d[0].resp), .m0_rlast(r_d[0].last), .m0_rvalid(r_v[0]), .m0_rready(r_r[0]),
        .m1_araddr(ar_d[1].addr), .m1_arlen(ar_d[1].len), .m1_arsize(ar_d[1].size), .m1_arburst(ar_d[1].burst),
        .m1_arid(ar_d[1].id), .m1_arvalid(ar_v[1]), .m1_arready(ar_r[1]), .m1_rid(r_d[1].id), .m1_rdata(r_d[1].data),
        .m1_rresp(r_d[1].resp), .m1_rlast(r_d[1].last), .m1_rvalid(r_v[1]), .m1_rready(r_r[1]),
        .m2_araddr(ar_d[2].addr), .m2_arlen(ar_d[2].len), .m2_arsize(ar_d[2].size), .m2_arburst(ar_d[2].burst),
        .m2_arid(ar_d[2].id), .m2_arvalid(ar_v[2]), .m2_arready(ar_r[2]), .m2_rid(r_d[2].id), .m2_rdata(r_d[2].data),
        .m2_rresp(r_d[2].resp), .m2_rlast(r_d[2].last), .m2_rvalid(r_v[2]), .m2_rready(r_r[2]),
        .m3_araddr(ar_d[3].addr), .m3_arlen(ar_d[3].len), .m3_arsize(ar_d[3].size), .m3_arburst(ar_d[3].burst),
        .m3_arid(ar_d[3].id), .m3_arvalid(ar_v[3]), .m3_arready(ar_r[3]), .m3_rid(r_d[3].id), .m3_rdata(r_d[3].data),
        .m3_rresp(r_d[3].resp), .m3_rlast(r_d[3].last), .m3_rvalid(r_v[3]), .m3_rready(r_r[3]));

    int batch = 0;                                   // p_host
    km_mon #(.MAXW(MAXW)) u_mon (
        .clk, .batch, .s_tvalid(s_v), .s_tready(s_r), .m_tdata(m_d.data), .m_tkeep(m_d.keep), .m_tlast(m_d.last),
        .m_tvalid(m_v), .m_tready(m_r), .araddr(mar_addr), .arlen(mar_len), .arsize(mar_size), .arburst(mar_burst),
        .arvalid(ar_v), .arready(ar_r), .rvalid(r_v), .rready(r_r), .rlast(mr_last), .eng_aborting(ea_top));

    // ------------------------------------------------------------------------------ interface monitor (p_if)
    int n_drop = 0;                                  // engine output beats km_buf took while it flushed
    // what the first ABORT of a recovery met, from the ports and km_mon (p_host sets cls just before it writes the ABORT)
    localparam int NPH = 11;
    localparam int PH_IDLE = 0, PH_NOIN = 1, PH_IN = 2, PH_WORK = 3, PH_TLAST = 4, PH_AFTER = 5, PH_READS = 6, PH_OFFER = 7, PH_OHELD = 8, PH_IHELD = 9, PH_RING = 10;
    bit    cls = 1'b0, cls_run = 1'b0, cls_more = 1'b0;   // a batch GO'ed and not completed; batches left in the plan
    int    cls_nin = 0;                              // input beats of that batch
    int    ph [NPH];
    int    c_tl = 0;                                 // cycle in which the batch's tlast beat was first offered
    int    in_lvl = 0, out_lvl = 0;                  // beats in the rings at the last classified ABORT
    // where the batch's own tlast beat was in the first cycle of a flush: offered at m_axis, slices, km_buf's write stages, ring; [4] not out yet
    int    tp_n [5][5];                              // [ea_lat][position]
    function automatic string ph_str();
        return $sformatf("ABORT met: no batch running %0d, GO'ed without an input beat %0d, input running %0d, input all in %0d, tlast beat out %0d, plan finished %0d; reads outstanding %0d, output beat offered %0d, output beat held at m_axis %0d, km_buf beat held %0d, unread beats in the output ring %0d",
                         ph[0], ph[1], ph[2], ph[3], ph[4], ph[5], ph[6], ph[7], ph[8], ph[9], ph[10]);
    endfunction
    initial begin : p_if
        bit     ov, iv, pg;
        sbeat_t od, id;
        logic [1:0] ps;
        int     len, quiet, tp, tb;
        bit     pmv;                             // m_axis_tvalid in the cycle before (ab_req's): without back-pressure the last one with a beat
        bit     pf, tpa;                         // tpa: the flush of a classified ABORT is still to come
        for (int i = 0; i < NPH; i++) ph[i] = 0;
        for (int i = 0; i < 5; i++) for (int j = 0; j < 5; j++) tp_n[i][j] = 0;
        pmv = 1'b0; pf = 1'b0; tpa = 1'b0; tp = 0; tb = -1;
        ov = 1'b0; iv = 1'b0; od = '0; id = '0; ps = 2'd0; len = 0; quiet = 0; pg = 1'b0;
        forever begin
            @(negedge clk);
            #1;
            if (!rst_n) continue;
            if (ov && (!o_v || o_d != od)) $fatal(1, "shell: km_buf changed or withdrew an offered input beat");
            if (iv && (!i_v || i_d != id)) $fatal(1, "shell: an offered output beat changed before km_buf took it");
            ov = o_v && !o_r; od = o_d;
            iv = i_v && !i_r; id = i_d;
            if (o_v && o_d.keep != '1) $fatal(1, "shell: km_buf tkeep %h", o_d.keep);
            if (i_v && i_r && u_buf.flushing) n_drop++;
            // §2.5: AB_RST and AB_TAIL last >= 16 cycles; no read is outstanding after AB_RST; the end needs 16 cycles of s_axis_tvalid 0
            if (u_top.ab_st != ps) begin
                if (ps == 2'd0) begin                // transfers in flight in the cycle the ABORT takes effect
                    if (h2c_busy) st_h2c++;
                    if (c2h_busy) st_c2h++;
                    if (cls) begin
                        cls = 1'b0; tpa = 1'b1;
                        ph[!cls_run ? (cls_more ? PH_IDLE : PH_AFTER) : u_mon.got_last ? PH_TLAST : u_mon.in_beats == 0 ? PH_NOIN : u_mon.in_beats < cls_nin ? PH_IN : PH_WORK]++;
                        in_lvl  = int'(u_buf.in_head - u_buf.in_tail);
                        out_lvl = int'(u_buf.out_head - u_buf.out_tail);
                        if (u_mon.ar_out != 0) ph[PH_READS]++;
                        if (pmv) ph[PH_OFFER]++;
                        if (m_v && !m_r) ph[PH_OHELD]++;
                        if (o_v && !o_r) ph[PH_IHELD]++;
                        if (out_lvl != 0) ph[PH_RING]++;
                    end
                end
                if (ps == 2'd2 && (len < 16 || u_mon.ar_out != 0)) $fatal(1, "shell: AB_RST lasted %0d cycles, %0d reads outstanding", len, u_mon.ar_out);
                if (ps == 2'd3 && len < 16) $fatal(1, "shell: AB_TAIL lasted %0d cycles", len);
                if (ps == 2'd3 && quiet < 16) $fatal(1, "shell: the abort ended %0d cycles after an input beat", quiet);
                len = 0;
            end
            ps = u_top.ab_st;
            pmv = m_v;
            len++;
            quiet = s_v ? 0 : quiet + 1;
            // the tlast beat's way, as it stands in this cycle; then this cycle's handshakes
            if (batch != tb) begin tb = batch; tp = 0; c_tl = 0; end
            if (m_v && m_d.last && c_tl == 0) c_tl = cyc;
            if (u_buf.flushing && !pf && tpa) begin
                tpa = 1'b0;
                tp_n[ea_lat][tp == 0 ? (m_v && m_d.last ? 0 : 4) : tp == 1 ? 1 : (u_buf.o1_v && u_buf.o1_l) || (u_buf.o2_v && u_buf.o2_l) ? 2 : 3]++;
            end
            pf = u_buf.flushing;
            if (i_v && i_r && i_d.last) tp = 2;
            else if (m_v && m_r && m_d.last) tp = 1;
            if (ps != 2'd0 && !ea_top) $fatal(1, "shell: eng_aborting 0 with the abort in state %0d", ps);
            if (ps == 2'd0 && ea_top) $fatal(1, "shell: eng_aborting 1 with no abort running");
        end
    end

    // ------------------------------------------------------------------------------ AXI-Lite server (p_axl)
    bit          ax_req = 1'b0, ax_ack = 1'b0, ax_we = 1'b0, ax_sel = 1'b0, ax_timed = 1'b0;
    logic [15:0] ax_addr = '0;
    logic [31:0] ax_wd = '0, ax_rd = '0;
    int          ax_dly = 0;                         // timed write: W goes ax_dly cycles after the batch's tlast beat is offered at m_axis
    int          ax_at = 0;                          // not 0: from this cycle instead
    int          ax_gap = 0;                         // idle cycles before a transfer: 0 .. ax_gap at random
    initial begin : p_axl
        bit aw, w, ar, done;
        int k, d;
        forever begin
            @(negedge clk);
            if (ax_req == ax_ack) continue;
            if (ax_gap > 0) repeat ($urandom_range(ax_gap)) @(negedge clk);
            aw = 1'b0; w = 1'b0; ar = 1'b0; done = 1'b0; k = 0;
            d = ax_timed ? -1 : 0;
            l_sel = ax_sel; l_awaddr = ax_addr; l_araddr = ax_addr; l_wdata = ax_wd;
            while (!done) begin
                l_awv = ax_we && !aw;
                l_wv  = ax_we && !w && d == 0;
                l_arv = !ax_we && !ar;
                #1;
                if (d > 0) d--;
                else if (d < 0 && (ax_at != 0 ? cyc >= ax_at : m_v && m_d.last)) d = ax_dly;
                if (l_awv && (ax_sel ? b_awr : t_awr)) aw = 1'b1;
                if (l_wv && (ax_sel ? b_wr : t_wr)) w = 1'b1;
                if (ax_sel ? b_bv : t_bv) begin
                    if (!ax_we || !aw || !w || (ax_sel ? b_bresp : t_bresp) != 2'b00) $fatal(1, "shell: AXI-Lite write %h: bad response", ax_addr);
                    done = 1'b1;
                end
                if (ax_sel ? b_rv : t_rv) begin
                    if (ax_we || !ar || (ax_sel ? b_rresp : t_rresp) != 2'b00) $fatal(1, "shell: AXI-Lite read %h: bad response", ax_addr);
                    ax_rd = ax_sel ? b_rdata : t_rdata;
                    done = 1'b1;
                end
                if (l_arv && (ax_sel ? b_arr : t_arr)) ar = 1'b1;
                k++;
                if (k > (ax_timed ? BUDGET : 100)) $fatal(1, "shell: AXI-Lite %h: no response in %0d cycles", ax_addr, k);
                @(negedge clk);
            end
            l_awv = 1'b0; l_wv = 1'b0; l_arv = 1'b0;
            ax_ack = ax_req;
        end
    end

    task automatic bus(input bit sel, input bit we, input logic [15:0] a, input logic [31:0] d);
        int k;
        k = 0;
        ax_sel = sel; ax_we = we; ax_addr = a; ax_wd = d;
        ax_req = !ax_req;
        while (ax_ack != ax_req) begin
            @(negedge clk);
            k++;
            if (k > 2 * BUDGET) $fatal(1, "shell: register access %h did not finish", a);
        end
    endtask
    task automatic erd(input logic [15:0] a, output logic [31:0] d); bus(1'b0, 1'b0, a, '0); d = ax_rd; endtask
    task automatic ewr(input logic [15:0] a, input logic [31:0] d); bus(1'b0, 1'b1, a, d); endtask
    task automatic krd(input logic [11:0] a, output logic [31:0] d); bus(1'b1, 1'b0, 16'(a), '0); d = ax_rd; endtask
    // §13.4: the host writes no km_buf register from an ABORT until it has read FLUSHING = 0
    bit kb_locked = 1'b1;
    task automatic kwr(input logic [11:0] a, input logic [31:0] d);
        if (kb_locked) $fatal(1, "shell: TB: km_buf write %h outside a session", a);
        bus(1'b1, 1'b1, 16'(a), d);
    endtask
    task automatic erd64(input logic [15:0] a, output logic [63:0] v);
        logic [31:0] lo, hi;
        erd(a, lo);
        erd(a + 16'd4, hi);
        v = {hi, lo};
    endtask

    // ------------------------------------------------------------------------------ the loaded set (as tb_km_top)
    string        f_name [MAXF];
    int           f_db [MAXF], f_n [MAXF], f_w0 [MAXF], f_nw [MAXF], f_t0 [MAXF], f_tn [MAXF], f_l0 [MAXF], f_ln [MAXF];
    logic [15:0]  f_flags [MAXF];
    call_body_t   f_call [MAXF];
    logic [63:0]  w_data [MAXFW];
    logic [63:0]  t_rec [MAXT];
    int           x_ch [MAXL], x_cells [MAXL];
    logic [31:0]  x_home [MAXL];
    int           nf = 0, nwd = 0, ntr = 0, nlk = 0;
    string        d_name [4];
    int           ndb = 0, cur_db = -1;
    logic [LINE_W-1:0] cur_l [NCH];
    logic [31:0]  sh_cfg [logic [15:0]];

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
        if ($sscanf(s, "%h", v) != 1) $fatal(1, "shell: TB: not hex: '%s'", s);
        return v;
    endfunction
    string lines [$];
    task automatic read_lines(input string fn);
        int    fd, r;
        string line;
        lines.delete();
        fd = $fopen(fn, "r");
        if (fd == 0) $fatal(1, "shell: TB: cannot open %s", fn);
        forever begin
            line = "";
            r = $fgets(line, fd);
            if (r == 0) break;
            if (line.len() == 0 || line.getc(0) == 8'h23) continue;
            lines.push_back(line);
        end
        $fclose(fd);
    endtask

    // ------------------------------------------------------------------------------ the plan of a run (p_ctrl fills pl_*)
    int          np = 0;                             // batches
    int          pl [MAXPL];                         // fragment ids, batch after batch
    int          b_p0 [MAXNB], b_n [MAXNB];          // first index in pl, fragments
    bit          b_tr [MAXNB];                       // TRACE_EN
    int          b_nby [MAXNB];                      // file mode: input bytes
    // p_host: layout of the plan in the session's streams, in beats from the start of the run
    int          b_i1 [MAXNB], b_o1 [MAXNB], b_ow [MAXNB];   // end of the batch's input / output, output words
    bit          b_late [MAXNB], b_golate [MAXNB];
    logic [255:0] in_d [MAXIB];
    logic [255:0] ox_d [MAXOB];                      // expected (file mode: received) output beats
    int          in_end = 0, out_end = 0;
    bit          file_mode = 1'b0;
    int          fd_cnt = 0, fd_out = 0;

    // run options (p_ctrl)
    int          ab_mode = 0;                        // 0 none, 1 at cycle ab_at of the run, 2 timed to the tlast beat (ax_dly), 3 once the output ring is full,
                                                     // 4 during the pwrite that brings the input sent to >= ab_at beats,
                                                     // 5 during a pread, >= ab_at output beats read before it
                                                     // 6 input ring full before the first GO, 7 input ring full while the engine takes the stream
                                                     // 8 right after the first GO, before any input is handed over; 9 once a batch has taken ab_at input beats
    int          ab_at = 0;
    bit          hold = 1'b0;                        // read no output until the ring is full and the engine has stopped
    int          go_rel = 0;                         // ab_mode 2: not 0: the ABORT goes go_rel cycles after the GO
    int          c_go = 0;                           // cycle in which the last GO had been written
    bit          go_last = 1'b0;                     // repeatable: whole pwrites, the count at once, every GO after both
    bit          go_full = 1'b0;                     // no GO before the input ring is full
    bit          late_all = 1'b0;                    // every batch count late: after the batch's data, or once more than INB / 2 beats of it are sent
    int          chunk_max = 512;                    // beats of a pwrite / pread
    // results (p_host)
    int          run_cyc = 0;                        // length of the last whole run
    int          st_batches = 0, st_frags = 0, st_words = 0, st_empty = 0, st_overlap = 0, st_iwrap = 0, st_owrap = 0;
    longint      st_cycles = 0, st_inb = 0;
    int          st_room = 0, st_room0 = 0, st_cforce = 0;   // input: no space for the next pwrite, no space at all, counts that had to go before the data
    int          st_ab = 0, st_tail = 0, st_own = 0, st_idle = 0, st_h2c = 0, st_c2h = 0, st_abmax = 0, st_full = 0;

    // session state (p_host): the host's copies of its pointers, 0 after a recovery
    logic [31:0] k_head = '0, k_tail = '0, k_tl = '0, k_bat = '0;

    localparam int OP_LOAD = 1, OP_DB = 2, OP_MODEL = 3, OP_RUN = 4, OP_RECOVER = 5;
    int          op_req = 0, op_ack = 0, op_kind = 0, op_a = 0, op_b = 0;
    string       op_str;
    task automatic op(input int kind);
        op_kind = kind;
        op_req++;
        while (op_ack != op_req) @(negedge clk);     // every wait inside an operation has its own budget
    endtask

    // expected line multiset and counters of the batch being run
    int          el [logic [27:0]];
    longint      x_bases, x_lk [NCH], x_ln [NCH];
    int          x_fl [3];                           // OVERRUN, MALFORMED, OVERSIZE

    // the plan's input beats and expected output beats
    task automatic lay_out();
        int nwi, nwo;
        in_end = 0; out_end = 0;
        if (file_mode) begin
            for (int b = 0; b < np; b++) begin in_end += (b_nby[b] + 31) / 32; b_i1[b] = in_end; b_o1[b] = -1; end
            return;
        end
        for (int b = 0; b < np; b++) begin
            nwi = 0; nwo = 0;
            for (int p = 0; p < b_n[b]; p++) begin
                int f;
                call_rec_t cr;
                f = pl[b_p0[b] + p];
                if (f_db[f] != cur_db) $fatal(1, "shell: TB: fragment %s of another database", f_name[f]);
                if (in_end + (nwi + f_nw[f]) / 4 + 1 >= MAXIB || out_end + (nwo + f_tn[f] + 2) / 4 + 1 >= MAXOB) $fatal(1, "shell: TB: plan too large");
                for (int j = 0; j < f_nw[f]; j++) begin
                    if (nwi % 4 == 0) in_d[in_end + nwi / 4] = '0;
                    in_d[in_end + nwi / 4][64 * (nwi % 4) +: 64] = w_data[f_w0[f] + j];
                    nwi++;
                end
                if (b_tr[b]) for (int j = 0; j < f_tn[f]; j++) begin
                    ox_d[out_end + nwo / 4][64 * (nwo % 4) +: 64] = t_rec[f_t0[f] + j];
                    nwo++;
                end
                cr.body = f_call[f];
                cr.read_index = 32'(p);
                ox_d[out_end + nwo / 4][64 * (nwo % 4) +: 64] = cr[63:0];
                nwo++;
                ox_d[out_end + nwo / 4][64 * (nwo % 4) +: 64] = cr[127:64];
                nwo++;
            end
            if (nwo >= MAXW) $fatal(1, "shell: TB: batch of %0d output words", nwo);
            in_end += (nwi + 3) / 4;
            out_end += (nwo + 3) / 4;
            b_i1[b] = in_end; b_o1[b] = out_end; b_ow[b] = nwo;
        end
    endtask

    // expected counters and lines of batch b, and km_mon's expected words
    task automatic arm_batch(input int b);
        int o0;
        el.delete();
        x_bases = 0;
        for (int c = 0; c < NCH; c++) begin x_lk[c] = 0; x_ln[c] = 0; end
        for (int i = 0; i < 3; i++) x_fl[i] = 0;
        u_mon.partial_ok = 1'b0;
        u_mon.rec_check = !file_mode;
        if (file_mode) return;
        o0 = b == 0 ? 0 : b_o1[b - 1];
        for (int w = 0; w < b_ow[b]; w++) u_mon.exp_w[w] = ox_d[o0 + w / 4][64 * (w % 4) +: 64];
        u_mon.exp_n = b_ow[b];
        for (int p = 0; p < b_n[b]; p++) begin
            int f;
            f = pl[b_p0[b] + p];
            x_fl[0] += int'(f_flags[f][FLAG_PROBE_OVERRUN]);
            x_fl[1] += int'(f_flags[f][FLAG_MALFORMED]);
            x_fl[2] += int'(f_flags[f][FLAG_OVERSIZE]);
            if (!f_flags[f][FLAG_MALFORMED] && !f_flags[f][FLAG_OVERSIZE]) x_bases += longint'(f_n[f]) - longint'(f_flags[f][FLAG_PAIRED]);
            for (int j = f_l0[f]; j < f_l0[f] + f_ln[f]; j++) begin
                int c;
                c = x_ch[j];
                x_lk[c]++;
                for (logic [31:0] ln = x_home[j] >> 4; ln <= (x_home[j] + 32'(x_cells[j]) - 32'd1) >> 4; ln++) begin
                    logic [31:0] loc;
                    loc = ln - (c == 0 ? 32'd0 : 32'(cur_l[c]));
                    el[{2'(c), loc[25:0]}] = el[{2'(c), loc[25:0]}] + 1;
                    x_ln[c]++;
                end
            end
        end
    endtask

    // the counters of the batch that has just finished (read before the next GO); file mode: into the JSON
    task automatic chk(input string nm, input logic [63:0] got, input logic [63:0] want);
        if (got != want) $fatal(1, "shell: batch %0d: %s %0d, expected %0d", batch, nm, got, want);
    endtask
    task automatic counters(input int b, input logic [31:0] st, input logic [31:0] ks, input int obytes);
        logic [63:0] v [9];
        logic [63:0] w [NCH][6];
        logic [31:0] t;
        erd64(CSR_ENG_CYC, v[0]);
        erd(CSR_FRAGS_IN, t);  v[1] = 64'(t);
        erd(CSR_CALLS_OUT, t); v[2] = 64'(t);
        erd64(CSR_BASES, v[3]);
        erd64(CSR_IN_STARVE, v[4]);
        erd64(CSR_OUT_STALL, v[5]);
        erd(CSR_OVERRUN, t);   v[6] = 64'(t);
        erd(CSR_MALFORMED, t); v[7] = 64'(t);
        erd(CSR_OVERSIZE, t);  v[8] = 64'(t);
        for (int c = 0; c < NCH; c++) begin
            erd64(CSR_LOOKUPS0 + 16'(8 * c), w[c][0]);
            erd64(CSR_LINES0 + 16'(8 * c), w[c][1]);
            erd(CSR_PROBE_OVR0 + 16'(4 * c), t); w[c][2] = 64'(t);
            erd(CSR_PROBE_HWM0 + 16'(4 * c), t); w[c][3] = 64'(t);
            erd64(CSR_AR_STALL0 + 16'(8 * c), w[c][4]);
            erd64(CSR_INFLIGHT0 + 16'(8 * c), w[c][5]);
        end
        // the cycle counters against km_mon's measurement at km_top's ports, in every mode
        chk("ENG_CYC", v[0], 64'(u_mon.eng_cyc));
        chk("IN_STARVE", v[4], 64'(u_mon.in_starve));
        chk("OUT_STALL", v[5], 64'(u_mon.out_stall));
        for (int c = 0; c < NCH; c++) begin
            chk("LINES against km_mon", w[c][1], 64'(u_mon.n_ar[c]));
            chk("AR_STALL", w[c][4], 64'(u_mon.ar_stall[c]));
            chk("INFLIGHT", w[c][5], 64'(u_mon.inflight[c]));
        end
        if (file_mode) begin
            $fwrite(fd_cnt, "%s\n{\"batch\": %0d, \"n_frags\": %0d, \"trace\": %0d, \"in_bytes\": %0d, \"out_bytes\": %0d, \"status\": %0d, \"kb_status\": %0d",
                    b == 0 ? "" : ",", b, b_n[b], b_tr[b], b_nby[b], obytes, st, ks);
            $fwrite(fd_cnt, ", \"ENG_CYC\": %0d, \"FRAGS_IN\": %0d, \"CALLS_OUT\": %0d, \"BASES\": %0d, \"IN_STARVE\": %0d, \"OUT_STALL\": %0d, \"OVERRUN\": %0d, \"MALFORMED\": %0d, \"OVERSIZE\": %0d",
                    v[0], v[1], v[2], v[3], v[4], v[5], v[6], v[7], v[8]);
            for (int c = 0; c < NCH; c++)
                $fwrite(fd_cnt, ", \"LOOKUPS%0d\": %0d, \"LINES%0d\": %0d, \"PROBE_OVR%0d\": %0d, \"PROBE_HWM%0d\": %0d, \"AR_STALL%0d\": %0d, \"INFLIGHT%0d\": %0d",
                        c, w[c][0], c, w[c][1], c, w[c][2], c, w[c][3], c, w[c][4], c, w[c][5]);
            $fwrite(fd_cnt, "}");
        end else begin
            chk("FRAGS_IN", v[1], 64'(b_n[b]));
            chk("CALLS_OUT", v[2], 64'(b_n[b]));
            chk("BASES", v[3], 64'(x_bases));
            chk("OVERRUN", v[6], 64'(x_fl[0]));
            chk("MALFORMED", v[7], 64'(x_fl[1]));
            chk("OVERSIZE", v[8], 64'(x_fl[2]));
            for (int c = 0; c < NCH; c++) begin
                chk("LOOKUPS", w[c][0], 64'(x_lk[c]));
                chk("LINES", w[c][1], 64'(x_ln[c]));
                chk("PROBE_OVR", w[c][2], 64'd0);
                if (w[c][3] > 64'(KCTX) || (w[c][3] != 0) != (x_lk[c] != 0)) $fatal(1, "shell: batch %0d: PROBE_HWM[%0d] %0d", batch, c, w[c][3]);
                if (bfm_unl[c] != 0) $fatal(1, "shell: ch%0d: %0d reads of lines not in the image", c, bfm_unl[c]);
            end
            if (u_mon.got_lines.size() != el.size()) $fatal(1, "shell: batch %0d: %0d distinct lines read, %0d expected", batch, u_mon.got_lines.size(), el.size());
            foreach (el[key]) if (u_mon.got_lines.exists(key) == 0 || u_mon.got_lines[key] != el[key])
                $fatal(1, "shell: batch %0d: ch%0d line %0d not read %0d times", batch, key[27:26], key[25:0], el[key]);
        end
    endtask

    // ABORT and wait for BUSY = 0; mode timed: the write lands around the batch's tlast beat
    task automatic abort_once(input bit timed, output logic [31:0] st);
        int t0;
        kb_locked = 1'b1;
        ax_timed = timed;
        ewr(CSR_ABORT, 32'd1);
        ax_timed = 1'b0;
        t0 = cyc;
        forever begin
            erd(CSR_STATUS, st);
            if (!st[ST_BUSY]) break;
            if (cyc - t0 > AB_LIMIT) $fatal(1, "shell: recovery: BUSY did not fall (STATUS %h, km_buf flushing %0d)", st, u_buf.flushing);
        end
        if (cyc - t0 > st_abmax) st_abmax = cyc - t0;
        if ((st & ~32'(1 << ST_ABORT_TAIL)) != 0) $fatal(1, "shell: STATUS %h after an ABORT", st);
    endtask

    task automatic recover(input bit timed, input bit started);
        logic [31:0] st, v;
        bit was, tail;
        int t0;
        u_mon.partial_ok = 1'b1;
        was = started && !u_mon.got_last;           // a tlast beat may still leave before the write lands
        abort_once(timed, st);
        tail = u_mon.got_tail;
        if (started && !u_mon.got_last) $fatal(1, "shell: no tlast beat left km_top for an aborted batch");
        if (st[ST_ABORT_TAIL] != (started && tail)) $fatal(1, "shell: ABORT_TAIL %0d, closing beat seen %0d", st[ST_ABORT_TAIL], tail);
        if (started) begin
            if (tail) st_tail++; else if (was) st_own++; else st_idle++;
        end
        t0 = cyc;
        while (h2c_busy || c2h_busy) begin
            @(negedge clk);
            if (cyc - t0 > BUDGET) $fatal(1, "shell: recovery: a transfer did not return");
        end
        abort_once(1'b0, st);
        if (st[ST_ABORT_TAIL]) $fatal(1, "shell: the second ABORT sent a closing beat");
        t0 = cyc;
        forever begin
            krd(KB_STATUS, v);
            if (!v[KB_ST_FLUSHING]) break;
            if (cyc - t0 > AB_LIMIT) $fatal(1, "shell: recovery: FLUSHING did not fall");
        end
        if (v != 32'((1 << KB_ST_IN_EMPTY) | (1 << KB_ST_OUT_EMPTY))) $fatal(1, "shell: KB_STATUS %h after the recovery", v);
        krd(KB_IN_HEAD, v);  if (v != 0) $fatal(1, "shell: IN_HEAD %0d after the recovery", v);
        krd(KB_IN_WR, v);    if (v != 0) $fatal(1, "shell: IN_WR %0d after the recovery", v);
        krd(KB_OUT_HEAD, v); if (v != 0) $fatal(1, "shell: OUT_HEAD %0d after the recovery", v);
        krd(KB_TLASTS, v);   if (v != 0) $fatal(1, "shell: TLASTS %0d after the recovery", v);
        krd(KB_BATCHES, v);  if (v != 0) $fatal(1, "shell: BATCHES %h after the recovery", v);
        kb_locked = 1'b0;
        k_head = '0; k_tail = '0; k_tl = '0; k_bat = '0;
    endtask

    // ------------------------------------------------------------------------------ the host (p_host)
    initial begin : p_host
        logic [31:0] v, st;
        logic [31:0] gos;
        bit          any_go;                       // a GO since the last recovery
        any_go = 1'b0;
        gos = '0;
        for (int c = 0; c < NCH; c++) cur_l[c] = '0;
        forever begin
            @(negedge clk);
            if (op_req == op_ack) continue;
            case (op_kind)
            OP_MODEL: begin
                // op_a = model, op_b = seed; called with nothing outstanding
                int unsigned rl, rj, oo, gp;
                if (u_mon.ar_out != 0) $fatal(1, "shell: model change with reads outstanding");
                rl = (op_a == 0) ? 20 : 50; rj = (op_a == 0) ? 0 : 350; oo = (op_a >= 2) ? 1 : 0; gp = (op_a == 3) ? 125 : 0;
                bfm_rst_n = 1'b0;
                g_ch[0].u_mem.configure(32'(op_b * 16 + 1), rl, rj, oo, 32'(op_a == 3), gp, gp);
                g_ch[1].u_mem.configure(32'(op_b * 16 + 2), rl, rj, oo, 32'(op_a == 3), gp, gp);
                g_ch[2].u_mem.configure(32'(op_b * 16 + 3), rl, rj, oo, 32'(op_a == 3), gp, gp);
                g_ch[3].u_mem.configure(32'(op_b * 16 + 4), rl, rj, oo, 32'(op_a == 3), gp, gp);
                repeat (4) @(negedge clk);
                bfm_rst_n = 1'b1;
                repeat (2) @(negedge clk);
            end
            OP_LOAD: begin
                nf = 0; nwd = 0; ntr = 0; nlk = 0; ndb = 0;
                read_lines({op_str, "/cases.txt"});
                foreach (lines[k]) begin
                    string fh;
                    logic [63:0] w0;
                    logic [127:0] chx;
                    int nb, nt, nl, di;
                    split(lines[k]);
                    if (toks.size() < 8) $fatal(1, "shell: TB: %s/cases.txt line %0d: %0d fields", op_str, k, toks.size());
                    di = -1;
                    for (int d = 0; d < ndb; d++) if (d_name[d] == toks[1]) di = d;
                    if (di < 0) begin
                        if (ndb == 4) $fatal(1, "shell: TB: more than 4 databases");
                        d_name[ndb] = toks[1];
                        di = ndb;
                        ndb++;
                    end
                    nb = toks[3].atoi();
                    fh = toks[4];
                    nt = toks[6].atoi();
                    nl = toks[7 + nt].atoi();
                    if (nb % 8 != 0 || fh.len() != 2 * nb || toks.size() != 8 + nt + 3 * nl) $fatal(1, "shell: TB: %s: bad case line", toks[0]);
                    if (nf >= MAXF || nwd + nb / 8 > MAXFW || ntr + nt > MAXT || nlk + nl > MAXL) $fatal(1, "shell: TB: set too large");
                    f_name[nf] = toks[0];
                    f_db[nf] = di;
                    w0 = {<<8{hex64(fh.substr(0, 15))}};
                    f_n[nf] = int'(w0[23:0]);
                    f_w0[nf] = nwd; f_nw[nf] = nb / 8;
                    for (int j = 0; j < nb / 8; j++) begin w_data[nwd] = {<<8{hex64(fh.substr(16 * j, 16 * j + 15))}}; nwd++; end
                    if ($sscanf(toks[5], "%h", chx) != 1) $fatal(1, "shell: TB: %s: call_hex", toks[0]);
                    chx = {<<8{chx}};
                    f_call[nf] = chx[127:32];
                    f_flags[nf] = chx[127:112];
                    f_t0[nf] = ntr; f_tn[nf] = nt;
                    for (int j = 0; j < nt; j++) begin t_rec[ntr] = {<<8{hex64(toks[7 + j])}}; ntr++; end
                    f_l0[nf] = nlk; f_ln[nf] = nl;
                    for (int j = 0; j < nl; j++) begin
                        x_ch[nlk] = toks[8 + nt + 3 * j].atoi();
                        x_home[nlk] = 32'(toks[9 + nt + 3 * j].atoi());
                        x_cells[nlk] = toks[10 + nt + 3 * j].atoi();
                        nlk++;
                    end
                    nf++;
                end
                $display("LOADED %s: %0d fragments, %0d databases", op_str, nf, ndb);
            end
            OP_DB: begin
                // op_str = the database directory, op_a = its index in the loaded set. After a recovery: BUSY is 0
                int npar, fd, r, nlines;
                logic [31:0] pid, ppar, nexta;
                logic [63:0] cs [12];                // tbprep.CSR_NAMES order: C M MAH VMASK L1 L2 L3 S0 S1 S2 S3 NODE_COUNT
                cur_db = op_a;
                read_lines({op_str, "/csr.txt"});
                if (lines.size() != 12) $fatal(1, "shell: TB: %s/csr.txt: %0d lines", op_str, lines.size());
                foreach (lines[j]) begin
                    string nm;
                    if ($sscanf(lines[j], "%s %h", nm, cs[j]) != 2) $fatal(1, "shell: TB: csr.txt line %0d", j);
                end
                cur_l[1] = cs[4][LINE_W-1:0]; cur_l[2] = cs[5][LINE_W-1:0]; cur_l[3] = cs[6][LINE_W-1:0];
                sh_cfg[CSR_C] = cs[0][31:0];
                sh_cfg[CSR_M] = cs[1][31:0];   sh_cfg[CSR_M + 16'd4] = cs[1][63:32];
                sh_cfg[CSR_MAH] = cs[2][31:0]; sh_cfg[CSR_MAH + 16'd4] = cs[2][63:32];
                sh_cfg[CSR_VMASK] = cs[3][31:0];
                sh_cfg[CSR_L1] = cs[4][31:0]; sh_cfg[CSR_L2] = cs[5][31:0]; sh_cfg[CSR_L3] = cs[6][31:0];
                for (int c = 0; c < NCH; c++) begin
                    sh_cfg[CSR_S0 + 16'(4 * c)] = cs[7 + c][31:0];
                    sh_cfg[CSR_BASE0 + 16'(8 * c)] = 32'd0;
                    sh_cfg[CSR_BASE0 + 16'(8 * c + 4)] = 32'd0;
                    u_mon.base[c] = '0;
                    u_mon.slice[c] = cs[7 + c][SLICE_W-1:0];
                end
                sh_cfg[CSR_NODE_COUNT] = cs[11][31:0];
                sh_cfg[CSR_MIN_HIT_GROUPS] = 32'd2;
                foreach (sh_cfg[a]) ewr(a, sh_cfg[a]);
                fd = $fopen({op_str, "/parent.txt"}, "r");
                if (fd == 0) $fatal(1, "shell: TB: cannot open %s/parent.txt", op_str);
                npar = 0; nexta = 32'hFFFF_FFFF;
                forever begin
                    r = $fscanf(fd, "%h %h\n", pid, ppar);
                    if (r != 2) break;
                    if (pid != nexta) ewr(CSR_TAX_ADDR, pid);
                    ewr(CSR_TAX_DATA, ppar);
                    nexta = pid + 32'd1;
                    npar++;
                end
                $fclose(fd);
                if (npar < 2) $fatal(1, "shell: TB: parent.txt: %0d rows", npar);
                foreach (sh_cfg[a]) begin
                    erd(a, v);
                    if (v != sh_cfg[a]) $fatal(1, "shell: config %h reads %h, written %h", a, v, sh_cfg[a]);
                end
                g_ch[0].u_mem.clear_mem(); g_ch[1].u_mem.clear_mem(); g_ch[2].u_mem.clear_mem(); g_ch[3].u_mem.clear_mem();
                g_ch[0].u_mem.load_img({op_str, "/img_c0.txt"}, 28'd0, nlines);
                g_ch[1].u_mem.load_img({op_str, "/img_c1.txt"}, 28'd0, nlines);
                g_ch[2].u_mem.load_img({op_str, "/img_c2.txt"}, 28'd0, nlines);
                g_ch[3].u_mem.load_img({op_str, "/img_c3.txt"}, 28'd0, nlines);
            end
            OP_RECOVER: begin
                // the start of a session: CALIB, KB_ID, then the recovery (ABORT while idle)
                erd(CSR_CALIB, v);  if (v != 32'hF) $fatal(1, "shell: CALIB %h", v);
                erd(CSR_MAGIC, v);  if (v != KM_MAGIC) $fatal(1, "shell: MAGIC %h", v);
                krd(KB_ID, v);      if (v != KB_ID_VALUE) $fatal(1, "shell: KB_ID %h", v);
                recover(1'b0, any_go);
                any_go = 1'b0;
            end
            OP_RUN: begin
                int  av_q, cp, gp, in_sent, in_db, out_rd, hn, cn, t0, t_mv, stuck, rot, tl, od;
                bit  h_act, c_act, run, dn, aborted, held, rel, ifull;
                logic [31:0] b0, o0;
                lay_out();
                for (int b = 0; b < np; b++) begin b_late[b] = !go_last && (late_all || $urandom_range(2) == 0); b_golate[b] = ab_mode != 8 && (go_last || $urandom_range(3) == 0); end
                av_q = 0; cp = 0; gp = 0; in_sent = 0; in_db = 0; out_rd = 0; hn = 0; cn = 0; stuck = 0; tl = 0; od = 0;
                h_act = 1'b0; c_act = 1'b0; run = 1'b0; dn = 1'b0; aborted = 1'b0; held = hold; rel = 1'b0; ifull = 1'b0;
                b0 = k_head; o0 = k_tail;
                t0 = cyc; t_mv = cyc; rot = 0;
                while (!aborted) begin
                    @(negedge clk);
                    if (cyc - t_mv > BUDGET)
                        $fatal(1, "shell: no progress: batch %0d of %0d (running %0d, done %0d), counts %0d, input %0d / %0d of %0d beats, output %0d of %0d",
                               gp, np, run, dn, cp, in_db, in_sent, in_end, out_rd, out_end);
                    if (ab_mode == 1 && cyc - t0 >= ab_at) begin aborted = 1'b1; break; end
                    if (ab_mode == 2 && run && !dn && gp == np - 1 && cp == np && in_db == in_end) begin aborted = 1'b1; break; end
                    if (ab_mode == 3 && rel) begin aborted = 1'b1; break; end
                    if (ab_mode == 4 && h2c_busy && in_sent >= ab_at) begin aborted = 1'b1; break; end
                    if (ab_mode == 5 && c2h_busy && out_rd >= ab_at) begin aborted = 1'b1; break; end
                    if (ab_mode == 8 && run && in_db == 0) begin aborted = 1'b1; break; end
                    if (ab_mode == 6 && ifull && !run) begin aborted = 1'b1; break; end
                    if (ab_mode == 9 && run && u_mon.in_beats >= ab_at) begin aborted = 1'b1; break; end
                    if (ab_mode == 7 && ifull && run && u_mon.in_beats > ab_at) begin aborted = 1'b1; break; end
                    if (ab_mode != 1 && gp == np && in_db == in_end && (file_mode ? out_rd == b_o1[np - 1] : out_rd == out_end) && !c_act) break;
                    rot = rot + 1;
                    case (rot % 4)
                    0: begin                                     // ---- a batch count
                        while (cp < np && b_i1[cp] == (cp == 0 ? 0 : b_i1[cp - 1])) cp++;      // an empty batch has none
                        if (cp < np && (!b_late[cp] || in_db >= b_i1[cp] || in_sent - (cp == 0 ? 0 : b_i1[cp - 1]) > INB / 2)) begin
                            krd(KB_BATCHES, v);
                            if (v[18:16] > 3'd4) $fatal(1, "shell: %0d batches queued", v[18:16]);
                            if (v[18:16] < 3'd4) begin
                                kwr(KB_BATCH_BEATS, 32'(b_i1[cp] - (cp == 0 ? 0 : b_i1[cp - 1])));
                                k_bat++;
                                if (b_late[cp] && in_db < b_i1[cp]) st_cforce++;
                                cp++;
                                t_mv = cyc;
                            end
                        end
                    end
                    1: begin                                     // ---- input
                        if (h_act && !h2c_busy) begin
                            h_act = 1'b0;
                            in_db = in_sent;
                            k_head = b0 + 32'(in_db);
                            kwr(KB_IN_HEAD, k_head);
                            krd(KB_IN_WR, v);
                            if (v != k_head) $fatal(1, "shell: IN_WR %0d with IN_HEAD %0d and no pwrite in flight", v, k_head);
                            t_mv = cyc;
                        end
                        if (!h_act && in_sent < in_end) begin
                            int room;
                            krd(KB_IN_TAIL, v);
                            if (k_head - v > 32'(INB)) $fatal(1, "shell: IN_TAIL %0d with IN_HEAD %0d", v, k_head);
                            room = INB - int'(k_head - v);
                            hn = go_last ? chunk_max : $urandom_range(32'(chunk_max), 1);
                            if (hn > in_end - in_sent) hn = in_end - in_sent;
                            if (hn > INB - int'(k_head[15:0])) hn = INB - int'(k_head[15:0]);
                            if (hn > room) begin
                                st_room++;
                                if ($urandom_range(1) == 0) hn = room;       // or wait for the space
                            end
                            ifull = room == 0;
                            if (room == 0) st_room0++;
                            if (hn != 0 && hn <= room) begin
                                for (int j = 0; j < hn; j++) u_xdma.h2c_buf[j] = in_d[in_sent + j];
                                u_xdma.h2c_start({1'b0, k_head[15:0], 5'd0}, hn * 32);
                                in_sent += hn;
                                if (int'(k_head[15:0]) + hn == INB) st_iwrap++;
                                h_act = 1'b1;
                                if (gp + 1 < np && run && in_sent > b_i1[gp]) st_overlap++;
                                t_mv = cyc;
                            end
                        end
                    end
                    2: begin                                     // ---- the engine
                        if (!run && gp < np && ab_mode != 6 && (!go_full || gp > 0 || ifull) && (!b_golate[gp] || go_full || (cp > gp && in_db >= b_i1[gp]))) begin
                            erd(CSR_STATUS, st);
                            if (st[ST_BUSY]) $fatal(1, "shell: BUSY before a GO (STATUS %h)", st);
                            ewr(CSR_N_FRAGS, 32'(b_n[gp]));
                            ewr(CSR_CTRL, 32'(b_tr[gp]));
                            arm_batch(gp);
                            batch++;
                            erd(CSR_GO_COUNT, gos);
                            ewr(CSR_GO, 32'd1);
                            c_go = cyc;
                            ax_at = go_rel == 0 ? 0 : cyc + go_rel;
                            any_go = 1'b1;
                            erd(CSR_GO_COUNT, v);
                            if (v != gos + 32'd1) $fatal(1, "shell: GO refused");
                            run = 1'b1; dn = 1'b0;
                            tl = b_n[gp] != 0 ? 1 : 0;
                            t_mv = cyc;
                        end else if (run) begin
                            erd(CSR_STATUS, st);
                            if (!st[ST_DONE] && st != 32'(1 << ST_BUSY) && !file_mode) $fatal(1, "shell: batch %0d: STATUS %h while running", batch, st);
                            if (st[ST_DONE] && !dn) begin dn = 1'b1; t_mv = cyc; end
                            if (dn) krd(KB_TLASTS, v);
                            if (dn && v == k_tl + 32'(tl)) begin
                                int nby;
                                logic [31:0] ks;
                                nby = 0;
                                if (st != 32'(1 << ST_DONE) && !file_mode) $fatal(1, "shell: batch %0d: STATUS %h at DONE", batch, st);
                                k_tl += 32'(tl);
                                od = gp == 0 ? 0 : b_o1[gp - 1];
                                if (tl != 0) begin
                                    krd(KB_LAST_HEAD, v);
                                    if (file_mode) b_o1[gp] = int'(v - o0);
                                    if (v != o0 + 32'(b_o1[gp])) $fatal(1, "shell: batch %0d: LAST_HEAD %0d, expected %0d", batch, v, o0 + 32'(b_o1[gp]));
                                    krd(KB_LAST_INFO, v);
                                    nby = (b_o1[gp] - od - 1) * 32 + int'(v);
                                    if (!file_mode && nby != b_ow[gp] * 8) $fatal(1, "shell: batch %0d: LAST_INFO %0d, %0d bytes expected", batch, v, b_ow[gp] * 8);
                                end else begin
                                    if (file_mode) b_o1[gp] = od;
                                    st_empty++;
                                end
                                krd(KB_STATUS, ks);
                                if (ks[12:8] != 0) $fatal(1, "shell: batch %0d: KB_STATUS %h", batch, ks);
                                counters(gp, st, ks, nby);
                                b_ow[gp] = nby / 8;
                                st_batches++; st_frags += b_n[gp]; st_words += nby / 8; st_cycles += u_mon.eng_cyc;
                                run = 1'b0;
                                gp++;
                                t_mv = cyc;
                            end
                        end
                    end
                    default: begin                               // ---- output
                        if (c_act && !c2h_busy) begin
                            c_act = 1'b0;
                            for (int j = 0; j < cn; j++) begin
                                if (file_mode) ox_d[out_rd + j] = u_xdma.c2h_buf[j];
                                else begin
                                    logic [255:0] m;
                                    int eb;
                                    m = '1;
                                    for (int b = 0; b < np; b++) if (out_rd + j == b_o1[b] - 1 && (b == 0 || b_o1[b] != b_o1[b - 1])) begin
                                        eb = b_n[b] == 0 ? 0 : wpart(b);
                                        for (int w = eb; w < 4; w++) m[64 * w +: 64] = '0;
                                    end
                                    if (((u_xdma.c2h_buf[j] ^ ox_d[out_rd + j]) & m) != '0)
                                        $fatal(1, "shell: output beat %0d of the run reads %h, expected %h (valid bits %h)", out_rd + j, u_xdma.c2h_buf[j], ox_d[out_rd + j], m);
                                end
                            end
                            out_rd += cn;
                            k_tail = o0 + 32'(out_rd);
                            kwr(KB_OUT_TAIL, k_tail);
                            t_mv = cyc;
                        end
                        if (!c_act) begin
                            int av;
                            krd(KB_OUT_HEAD, v);
                            av = int'(v - k_tail);
                            if (av < 0 || av > OUTB) $fatal(1, "shell: OUT_HEAD %0d with OUT_TAIL %0d", v, k_tail);
                            if (!file_mode && out_rd + av > (gp < np ? b_o1[gp] : out_end)) $fatal(1, "shell: OUT_HEAD is beyond the batches GO'ed so far");
                            if (held) begin
                                if (av != av_q) t_mv = cyc;
                                av_q = av;
                                // full, and the engine refused for 2,000 cycles
                                stuck = av == OUTB && m_v && !m_r ? stuck + 1 : 0;
                                if (stuck == 1) begin
                                    int nb;
                                    nb = u_mon.out_beats;
                                    repeat (2000) @(negedge clk);
                                    if (u_mon.out_beats != nb || !m_v || m_r || i_r) $fatal(1, "shell: the engine's output moves with the ring full");
                                    st_full++;
                                    held = 1'b0;
                                    rel = 1'b1;
                                    t_mv = cyc;
                                end
                            end else if (av > 0) begin
                                cn = $urandom_range(32'(chunk_max), 1);
                                if (cn > av) cn = av;
                                if (cn > OUTB - int'(k_tail[14:0])) cn = OUTB - int'(k_tail[14:0]);
                                if (int'(k_tail[14:0]) + cn == OUTB) st_owrap++;   // as st_iwrap: every transfer that reaches the end
                                if (out_rd + cn > MAXOB) $fatal(1, "shell: TB: more output than the testbench holds");
                                u_xdma.c2h_start(OUT_BASE + {2'b00, k_tail[14:0], 5'd0}, cn * 32);
                                c_act = 1'b1;
                                t_mv = cyc;
                            end
                        end
                    end
                    endcase
                    if (ab_mode == 1 && gp == np && in_db == in_end && out_rd == out_end && !c_act) rot = 0;   // finished: idle until the ABORT
                end
                if (aborted) begin
                    st_ab++;
                    cls_run = run; cls_more = gp < np; cls_nin = gp == np ? 0 : b_i1[gp] - (gp == 0 ? 0 : b_i1[gp - 1]);
                    cls = 1'b1;
                    recover(ab_mode == 2, any_go);
                    any_go = 1'b0;
                end else begin
                    // the end of the session's work so far: everything handed over, taken, received and read
                    krd(KB_IN_HEAD, v);   if (v != k_head) $fatal(1, "shell: IN_HEAD %0d, written %0d", v, k_head);
                    krd(KB_IN_WR, v);     if (v != k_head) $fatal(1, "shell: IN_WR %0d, IN_HEAD %0d", v, k_head);
                    krd(KB_IN_TAIL, v);   if (v != k_head) $fatal(1, "shell: IN_TAIL %0d, IN_HEAD %0d", v, k_head);
                    krd(KB_OUT_HEAD, v);  if (v != k_tail) $fatal(1, "shell: OUT_HEAD %0d after the drain to %0d", v, k_tail);
                    krd(KB_LAST_HEAD, v); if (v != k_tail) $fatal(1, "shell: LAST_HEAD %0d, OUT_TAIL %0d", v, k_tail);
                    krd(KB_BATCHES, v);   if (v != {16'd0, k_bat[15:0]}) $fatal(1, "shell: BATCHES %h, %0d pushed", v, k_bat);
                    krd(KB_STATUS, v);    if (v != 32'((1 << KB_ST_IN_EMPTY) | (1 << KB_ST_OUT_EMPTY))) $fatal(1, "shell: KB_STATUS %h at the end", v);
                    run_cyc = cyc - t0;
                    st_inb += longint'(in_end);
                end
            end
            default: $fatal(1, "shell: TB: unknown operation");
            endcase
            op_ack = op_req;
        end
    end

    // valid words of batch b's last beat (vector mode; b_ow is the batch's word count before and after its completion)
    function automatic int wpart(input int b);
        return (b_ow[b] + 3) % 4 + 1;
    endfunction

    // ------------------------------------------------------------------------------ p_ctrl
    string gen, run_s, set_s;
    int    model = 3, nab = 200, perm [MAXF], nperm = 0, npl = 0;
    int    spans [2][2];                 // abort: length of the plan, [small, large batches][fast, slow host]
    int    big, naim, tl_rel;

    task automatic list_db(input int d, input bit shuffle);
        nperm = 0;
        for (int f = 0; f < nf; f++) if (f_db[f] == d) begin perm[nperm] = f; nperm++; end
        if (shuffle) for (int i = nperm - 1; i > 0; i--) begin
            int j, t;
            j = $urandom_range(32'(i));
            t = perm[i]; perm[i] = perm[j]; perm[j] = t;
        end
    endtask
    task automatic plan_clear(); np = 0; npl = 0; endtask
    // one more batch: perm[a .. b-1], rep times over
    task automatic plan_add(input int a, input int b, input int rep, input bit tr);
        if (np >= MAXNB || npl + (b - a) * rep > MAXPL) $fatal(1, "shell: TB: plan too long");
        b_p0[np] = npl; b_tr[np] = tr;
        for (int r = 0; r < rep; r++) for (int i = a; i < b; i++) begin pl[npl] = perm[i]; npl++; end
        b_n[np] = (b - a) * rep;
        np++;
    endtask
    // the host's speed: 0 fast, 1 slow and irregular
    task automatic host_speed(input int s);
        u_xdma.stall = s == 0 ? 0 : 400;
        ax_gap = s == 0 ? 0 : 40;
        chunk_max = s == 0 ? 1024 : 40;
        ea_lat = int'($urandom_range(4));
    endtask
    task automatic do_op(input int k, input string s, input int a, input int b);
        op_str = s; op_a = a; op_b = b;
        op(k);
    endtask

    initial begin : p_ctrl
        string s1, s2, s3, s4, s5;
        if (!$value$plusargs("gen=%s", gen)) gen = ".";
        if (!$value$plusargs("run=%s", run_s)) run_s = "file";
        void'($value$plusargs("model=%d", model));
        void'($value$plusargs("nab=%d", nab));
        if (model < 0 || model > 3) $fatal(1, "shell: TB: model %0d", model);
        repeat (5) @(negedge clk);
        rst_n = 1'b1;
        repeat (5) @(negedge clk);
        do_op(OP_MODEL, "", model, 0);
        do_op(OP_RECOVER, "", 0, 0);
        if (run_s == "set") begin
            if (!$value$plusargs("set=%s", set_s)) $fatal(1, "shell: TB: +set missing");
            do_op(OP_LOAD, {gen, "/", set_s}, 0, 0);
            for (int sd = 0; sd < 2; sd++) begin
                do_op(OP_RECOVER, "", 0, 0);
                do_op(OP_MODEL, "", model, sd);
                host_speed(sd);
                for (int d = 0; d < ndb; d++) begin
                    do_op(OP_DB, {gen, "/", set_s, "/", d_name[d]}, d, 0);
                    plan_clear();
                    list_db(d, 1'b0);
                    plan_add(0, nperm, 1, 1'b1);
                    plan_add(0, nperm, 1, 1'b0);
                    plan_add(0, 0, 1, 1'b1);
                    for (int t = 0; t < 2; t++) begin
                        list_db(d, 1'b1);
                        for (int q = 0; q < 3; q++) plan_add(q * nperm / 3, (q + 1) * nperm / 3, 1, t == 1);
                    end
                    do_op(OP_RUN, "", 0, 0);
                end
            end
            if (st_overlap == 0) $fatal(1, "shell: COVERAGE: no input was ever sent ahead of the running batch");
            $display("PASS tb_km_shell set %s NL%0d M%0d (%0d cases; %0d batches, %0d of them empty, %0d fragments, %0d record words, %0d engine cycles; %0d pwrites ahead of the running batch)",
                     set_s, NLANE, model, nf, st_batches, st_empty, st_frags, st_words, st_cycles, st_overlap);
        end else if (run_s == "abort") begin
            do_op(OP_LOAD, {gen, "/synth"}, 0, 0);
            do_op(OP_DB, {gen, "/synth/", d_name[0]}, 0, 0);
            for (int i = 0; i < 2; i++) for (int j = 0; j < 2; j++) spans[i][j] = 0;
            naim = nab / 5;                                       // then naim during a pwrite, naim during a pread, 2 right after a GO, 2 in a running input
            for (int q = 0; q < nab + 2 * naim + 4; q++) begin
                host_speed(q % 2);
                list_db(0, 1'b1);
                plan_clear();
                big = (q < nab && q % 5 == 4) || q >= nab + 2 * naim + 2 ? 1 : 0;              // one plan in 5 has batches the engine cannot take in at once
                if (big == 1) for (int b = 0; b < 2; b++) plan_add(0, nperm, 2, 1'($urandom_range(1)));
                else          for (int b = 0; b < 3; b++) plan_add(40 * b, 40 * (b + 1), 1, 1'($urandom_range(1)));
                if (q < nab && (spans[big][q % 2] == 0 || (big == 0 && q % 25 < 2))) begin
                    ab_mode = 0; do_op(OP_RUN, "", 0, 0);         // the plan's own length at this host speed
                    spans[big][q % 2] = run_cyc;
                end
                ab_mode = q < nab ? 1 : q < nab + naim ? 4 : q < nab + 2 * naim ? 5 : q < nab + 2 * naim + 2 ? 8 : 9;
                ab_at = q < nab ? int'($urandom_range(32'(spans[big][q % 2] * 21 / 20), 1)) : int'($urandom_range(ab_mode == 4 ? 250 : ab_mode == 9 ? 400 : 40, 1));
                do_op(OP_RUN, "", 0, 0);
                ab_mode = 0;
                list_db(0, 1'b1);
                plan_clear();
                plan_add(0, 40, 1, 1'($urandom_range(1)));
                do_op(OP_RUN, "", 0, 0);
            end
            if (st_ab != nab + 2 * naim + 4 || st_tail < nab / 3) $fatal(1, "shell: COVERAGE: %0d aborts, %0d closing beats", st_ab, st_tail);
            if (nab >= 50 && (st_h2c < nab / 10 || st_c2h == 0 || n_drop == 0)) $fatal(1, "shell: COVERAGE: aborts with a pwrite %0d, a pread %0d in flight, %0d beats dropped", st_h2c, st_c2h, n_drop);
            $display("%s", ph_str());
            if (nab >= 50 && (ph[PH_IDLE] == 0 || ph[PH_NOIN] == 0 || ph[PH_IN] == 0 || ph[PH_WORK] == 0 || ph[PH_READS] == 0 || ph[PH_IHELD] == 0 || ph[PH_RING] == 0))
                $fatal(1, "shell: COVERAGE: abort: a state the ABORTs must meet has count 0: %s", ph_str());
            $display("PASS tb_km_shell abort NL%0d M%0d (%0d ABORTs at random cycles and %0d aimed at a pwrite, a pread, a GO or a running input, each recovered and followed by a bit-exact batch; %0d closing beats, %0d own tlast beats around the ABORT, %0d after or between batches; %0d with a pwrite and %0d with a pread in flight; %0d output beats dropped by km_buf; BUSY fell within %0d cycles; %0d whole batches)",
                     NLANE, model, nab, st_ab - nab, st_tail, st_own, st_idle, st_h2c, st_c2h, n_drop, st_abmax, st_batches);
        end else if (run_s == "edge") begin
            do_op(OP_LOAD, {gen, "/synth"}, 0, 0);
            do_op(OP_DB, {gen, "/synth/", d_name[0]}, 0, 0);
            // with the same memory seed, order and data in the ring before the GO the engine repeats itself: learn the tlast beat's cycle
            host_speed(0);
            list_db(0, 1'b1);
            go_last = 1'b1; u_xdma.whole = 1'b1;
            for (int q = -33; q < 72; q++) begin
                do_op(OP_MODEL, "", model, 0);
                ea_lat = q == -33 ? 0 : (q + 33) % 3 == 0 ? 0 : (q + 33) % 3 == 1 ? 1 : 4;
                plan_clear();
                plan_add(0, 40, 1, 1'b1);
                if (q == -33) begin
                    do_op(OP_RUN, "", 0, 0);
                    tl_rel = c_tl - c_go;
                    do_op(OP_RECOVER, "", 0, 0);
                    do_op(OP_MODEL, "", model, 0);
                end
                ab_mode = 2;
                ax_dly = q < 0 ? 0 : q / 3;
                go_rel = q < 0 ? tl_rel - 1 - (q + 33) / 3 : 0;   // the write goes 1 .. 11 cycles before the tlast beat's cycle
                do_op(OP_RUN, "", 0, 0);
                if (q >= 0 && c_tl - c_go != tl_rel) $fatal(1, "shell: COVERAGE: edge: the tlast beat came %0d cycles after the GO, learnt %0d", c_tl - c_go, tl_rel);
                ab_mode = 0; go_rel = 0;
                plan_clear();
                plan_add(40, 80, 1, 1'b0);
                do_op(OP_RUN, "", 0, 0);
                do_op(OP_RECOVER, "", 0, 0);
            end
            for (int i = 0; i < 5; i++) if (i < 2 || i == 4)
                $display("eng_aborting %0d cycles late: at the start of the flush the tlast beat was at m_axis %0d, in the slices %0d, in km_buf's write stages %0d, in the ring %0d, not out yet %0d",
                         i, tp_n[i][0], tp_n[i][1], tp_n[i][2], tp_n[i][3], tp_n[i][4]);
            $display("%s", ph_str());
            // What these counts depend on. Let t be the cycle in which the tlast beat is offered at m_axis. The ABORT that still lets it
            // out has ab_req at t or later, and `flushing` rises 2 + ea_lat cycles after ab_req. The beat is in the SL = 4 slices in t+1 .. t+4,
            // in the write stages in t+5 and t+6. The sweep takes every cycle once per ea_lat, so the slices are met 3 - ea_lat times and
            // the write stages twice (ea_lat 0, 1). RTL with d more cycles from ab_req to `flushing` has 3 - ea_lat - d: with d = 2 the count
            // for ea_lat 1 is 0 and correct RTL fails here. Then the bound has to follow the new latency; it is not an RTL fault.
            for (int i = 0; i < 2; i++) if (tp_n[i][1] == 0 || tp_n[i][2] == 0)
                $fatal(1, "shell: COVERAGE: edge: eng_aborting %0d cycles late: no flush with the tlast beat in the slices (%0d) or in km_buf's write stages (%0d)", i, tp_n[i][1], tp_n[i][2]);
            if (tp_n[0][3] == 0 || tp_n[1][3] == 0 || tp_n[4][3] == 0 || ph[PH_OFFER] == 0 || ph[PH_TLAST] == 0)
                $fatal(1, "shell: COVERAGE: edge: no flush with the tlast beat in the ring, or no ABORT with an output beat offered: %s", ph_str());
            if (st_ab != 105 || st_own < 72 || st_tail == 0 || st_own + st_tail != 105) $fatal(1, "shell: COVERAGE: edge: %0d aborts, %0d own tlast beats, %0d closing beats", st_ab, st_own, st_tail);
            $display("PASS tb_km_shell edge NL%0d M%0d (105 ABORTs, the write from 11 cycles before to 23 after the cycle in which the batch's own tlast beat is offered, eng_aborting 0, 1 and 4 cycles late; %0d own tlast beats, %0d closing beats; each recovered and followed by a bit-exact batch)", NLANE, model, st_own, st_tail);
        end else if (run_s == "full") begin
            do_op(OP_LOAD, {gen, "/real"}, 0, 0);
            do_op(OP_DB, {gen, "/real/", d_name[0]}, 0, 0);
            host_speed(0);
            list_db(0, 1'b0);
            plan_clear();
            plan_add(0, nperm, 36, 1'b1);
            hold = 1'b1;
            ab_mode = 3; do_op(OP_RUN, "", 0, 0);
            if (st_tail != 1 || ph[PH_OHELD] != 1 || out_lvl != OUTB) $fatal(1, "shell: COVERAGE: full: %0d closing beats, output beat held at m_axis %0d, %0d beats in the ring", st_tail, ph[PH_OHELD], out_lvl);
            ab_mode = 0; do_op(OP_RUN, "", 0, 0);
            hold = 1'b0;
            do_op(OP_RUN, "", 0, 0);
            if (st_full != 2 || st_iwrap == 0 || st_owrap < 2) $fatal(1, "shell: COVERAGE: full: ring full %0d times, input ring end %0d, output ring end %0d", st_full, st_iwrap, st_owrap);
            $display("PASS tb_km_shell full NL%0d M%0d (output ring full and the engine stopped twice: ABORT with the ring full recovered in %0d cycles, %0d beats dropped; then drained; %0d batches of %0d fragments, %0d record words bit-exact; input ring end passed %0d times, output ring end %0d times)",
                     NLANE, model, st_abmax, n_drop, st_batches, b_n[0], st_words, st_iwrap, st_owrap);
        end else if (run_s == "long") begin
            int l1;
            do_op(OP_LOAD, {gen, "/real"}, 0, 0);
            do_op(OP_DB, {gen, "/real/", d_name[0]}, 0, 0);
            host_speed(0);
            list_db(0, 1'b0);
            plan_clear();
            plan_add(0, nperm, 120, 1'b0);
            plan_add(0, nperm, 58, 1'b0);
            go_full = 1'b1; late_all = 1'b1;
            ab_mode = 6; do_op(OP_RUN, "", 0, 0);
            l1 = in_lvl;
            ab_mode = 7; ab_at = 2000; do_op(OP_RUN, "", 0, 0);
            if (l1 != INB || in_lvl < INB - 2048 || ph[PH_IDLE] != 1 || ph[PH_IN] != 1)
                $fatal(1, "shell: COVERAGE: long: ABORTs with %0d and %0d beats in the input ring, %s", l1, in_lvl, ph_str());
            ab_mode = 0; st_room = 0; st_room0 = 0; st_cforce = 0; st_iwrap = 0;
            do_op(OP_RUN, "", 0, 0);
            if (b_i1[0] < 2 * INB || b_i1[1] - b_i1[0] <= INB || st_room0 == 0 || st_room == 0 || st_cforce != 2 || st_iwrap < 3)
                $fatal(1, "shell: COVERAGE: long: batches of %0d and %0d beats, ring full %0d times, too full %0d times, %0d counts before their data, ring end %0d", b_i1[0], b_i1[1] - b_i1[0], st_room0, st_room, st_cforce, st_iwrap);
            $display("PASS tb_km_shell long NL%0d M%0d (ABORT with %0d beats in the input ring before the GO and with %0d while the engine ran, recovered; then batches of %0d and %0d input beats, %0d fragments, %0d record words bit-exact, exact counters; no space for the next pwrite %0d times, none at all %0d times; ring end passed %0d times; %0d cycles)",
                     NLANE, model, l1, in_lvl, b_i1[0], b_i1[1] - b_i1[0], st_frags, st_words, st_room, st_room0, st_iwrap, run_cyc);
        end else if (run_s == "file") begin
            int fd, r, a, b, c, tot, o;
            if (!$value$plusargs("in_bin=%s", s1) || !$value$plusargs("batches=%s", s2) || !$value$plusargs("db=%s", s3)
                || !$value$plusargs("out_bin=%s", s4) || !$value$plusargs("counters=%s", s5))
                $fatal(1, "shell: TB: +run missing; file mode needs +in_bin +batches +db +out_bin +counters");
            file_mode = 1'b1;
            fd = $fopen({s3, "/csr.txt"}, "r");
            if (fd != 0) $fclose(fd); else s3 = {s3, "/db"};
            do_op(OP_DB, s3, 0, 0);
            fd = $fopen(s2, "r");
            if (fd == 0) $fatal(1, "shell: TB: cannot open %s", s2);
            plan_clear();
            forever begin
                r = $fscanf(fd, "%d %d %d\n", a, b, c);
                if (r != 3) break;
                if (np >= MAXNB || b % 8 != 0 || (a == 0) != (b == 0) || c < 0 || c > 1) $fatal(1, "shell: TB: %s: batch %0d: %0d %0d %0d", s2, np, a, b, c);
                b_n[np] = a; b_nby[np] = b; b_tr[np] = c == 1;
                np++;
            end
            if ($feof(fd) == 0 || np == 0) $fatal(1, "shell: TB: %s: not lines of 'n_frags n_bytes trace'", s2);
            $fclose(fd);
            fd = $fopen(s1, "rb");
            if (fd == 0) $fatal(1, "shell: TB: cannot open %s", s1);
            tot = 0;
            for (int k = 0; k < np; k++) begin
                if (tot + (b_nby[k] + 31) / 32 > MAXIB) $fatal(1, "shell: TB: more than %0d input beats", MAXIB);
                for (int j = 0; j < b_nby[k]; j++) begin
                    a = $fgetc(fd);
                    if (a < 0) $fatal(1, "shell: TB: %s ends in batch %0d", s1, k);
                    if (j % 32 == 0) in_d[tot + j / 32] = '0;
                    in_d[tot + j / 32][8 * (j % 32) +: 8] = 8'(a);
                end
                tot += (b_nby[k] + 31) / 32;
            end
            if ($fgetc(fd) >= 0) $fatal(1, "shell: TB: %s is longer than its batches", s1);
            $fclose(fd);
            fd_out = $fopen(s4, "wb");
            fd_cnt = $fopen(s5, "w");
            if (fd_out == 0 || fd_cnt == 0) $fatal(1, "shell: TB: cannot write %s or %s", s4, s5);
            $fwrite(fd_cnt, "{\"source\": \"tb_km_shell file mode (sim)\", \"batches\": [");
            host_speed(0);
            do_op(OP_RUN, "", 0, 0);
            o = 0;
            for (int k = 0; k < np; k++) begin
                for (int j = 0; j < b_ow[k] * 8; j++) $fwrite(fd_out, "%c", ox_d[o + j / 32][8 * (j % 32) +: 8]);
                o = b_o1[k];
            end
            $fclose(fd_out);
            $fwrite(fd_cnt, "\n], \"unloaded_reads\": [%0d, %0d, %0d, %0d]}\n", bfm_unl[0], bfm_unl[1], bfm_unl[2], bfm_unl[3]);
            $fclose(fd_cnt);
            $display("PASS tb_km_shell file NL%0d M%0d (%0d batches, %0d fragments, %0d record bytes; not compared here; unloaded reads %0d)",
                     NLANE, model, np, st_frags, st_words * 8, bfm_unl[0] + bfm_unl[1] + bfm_unl[2] + bfm_unl[3]);
        end else $fatal(1, "shell: TB: unknown run %s", run_s);
        $finish;
    end
endmodule

// N km_skid slices in a row
// verilator lint_off DECLFILENAME
module km_chain #(
    parameter int WIDTH = 8,
    parameter int N     = 4
) (
    input  wire              clk,
    input  wire              rst_n,
    input  wire              in_valid,
    output logic             in_ready,
    input  wire  [WIDTH-1:0] in_data,
    output logic             out_valid,
    input  wire              out_ready,
    output logic [WIDTH-1:0] out_data
);
    logic [N:0]            v, r;
    logic [N:0][WIDTH-1:0] d;
    assign v[0] = in_valid;
    assign d[0] = in_data;
    assign in_ready = r[0];
    assign out_valid = v[N];
    assign out_data = d[N];
    assign r[N] = out_ready;
    for (genvar g = 0; g < N; g++) begin : gs
        km_skid #(.WIDTH(WIDTH)) u (.clk, .rst_n, .in_valid(v[g]), .in_ready(r[g]), .in_data(d[g]),
            .out_valid(v[g+1]), .out_ready(r[g+1]), .out_data(d[g+1]));
    end
endmodule
// verilator lint_on DECLFILENAME
// verilator lint_on UNUSEDSIGNAL
`default_nettype wire
