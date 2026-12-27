// SPDX-License-Identifier: Apache-2.0
// Provenance: the instances and their wiring, the AXI-Lite handshake (p_reg) and km_chain are tb/tb_km_shell.sv's of this core
//   (Gate 2 Task 4, commit 646d3b77); the memory model's settings are its +model=3. New: the link, the DDR4 side of the DMA.
// tb_km_live (kmer Gate 2 Task 11b): km_buf and km_top as the shell connects them (docs/rtl.md §13), driven by host processes.
//
//   km_host --backend sim:<socket>, sw/km_sim_card.py  <-Unix socket->  km_live_dpi.cc  <-DPI->  p_reg, p_h2c, p_c2h
//   p_reg: AXI-Lite   0x00000 km_top, 0x10000 km_buf (§13.3)
//   p_h2c, p_c2h: DMA addresses below 16 GiB are the four DDR4 channels (km_axi_rd_bfm's memory, the one km_probe reads),
//     0x4_0000_0000 is km_buf through km_xdma_bfm. One transfer per direction at a time; both directions and the
//     registers at once.
// Nothing is loaded here: every table line, CSR and parent entry comes over the link. A line nobody wrote reads as the memory
// model's filler and is counted.
// TIME. The clock runs on whether or not a request is there, as fast as the simulator can. Host time is wall time; the ratio is
//   measured (INFO: cycles) and is no figure of the card. A host timeout of T seconds is T seconds of wall time.
// CALIB comes up channel by channel, +calib (default 1000) cycles after the first register access.
// Checked here with $fatal: km_mon (no expected records: beat packing, stream and AXI rules, abort rule, every AR inside the slice the
//   host wrote), stream stability at km_buf's ports, AXI-Lite responses. Counted, for the driver to judge (INFO, order in INFO_*
//   of km_sim_card.py): lines read that nobody wrote, DMA before CALIB, accesses outside the map, SLVERR.
// THE HOST'S PACE. Without delays a register access takes some 16 cycles here and a DMA call little more than its beats, so the
//   engine never waits for the host. Op SET (km_sim_card.SETTINGS) puts cycles into every register access (half before it, half
//   after) and before the answer of every km_buf H2C and C2H, holds one read of the output ring until the ring is full, and
//   clears the maxima below.
// FAULTS OF THE MEMORY, also by SET: in the batch with a chosen GO_COUNT every read beat of channel 0 answers SLVERR (with the right
//   data), or channel 0 takes no address, so the engine stops for good. 0: none.
// A line "BATCH <GO_COUNT> ..." for every batch that ended: km_mon's own count of what the engine's cycle counters count.
// Plusargs: +sock=<path> [+idle=600 seconds without a request] [+calib=1000] [+axl_gap=12] [+verilator+seed+N]
`default_nettype none
// verilator lint_off UNUSEDSIGNAL

module tb_km_live;
    import km_pkg::*;
    import km_buf_pkg::*;
    import "DPI-C" function int  km_live_open(input string path, input int idle_s);
    import "DPI-C" function int  km_live_poll(input int ch, output int op, output longint addr, output longint n, output int unsigned wdata);
    import "DPI-C" function void km_live_get(input int beat, output bit [255:0] d);
    import "DPI-C" function void km_live_put(input int beat, input bit [255:0] d);
    import "DPI-C" function void km_live_info(input longint v);
    import "DPI-C" function void km_live_done(input int ch, input longint status, input int unsigned value);
    import "DPI-C" function void km_live_close();
    import "DPI-C" function int  km_live_orphans(input int ch);
    localparam int OP_RD = 1, OP_WR = 2, OP_INFO = 5, OP_QUIT = 6, OP_SET = 7;

    parameter int NLANE = 16;
    parameter int NVOTE = 8;
    parameter int NHM   = 4;
    parameter int SL    = 4;                         // slices each way on the streams, AR and R
    localparam logic [31:0] VER = 32'hC0DE_0B11;
    localparam longint KBUF_BASE = 64'h4_0000_0000, KBUF_SIZE = 64'h40_0000;

    logic clk = 1'b0, rst_n = 1'b0, bfm_rst_n = 1'b0;
    logic [3:0] calib = '0;
    initial forever #2 clk = ~clk;
    longint cyc = 0;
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

    int batch;                                       // u_top's GO_COUNT: a new one with every accepted GO
    // ---------------------------------------------------------------------------------------------- slices
    km_chain #(.WIDTH($bits(sbeat_t)), .N(SL)) u_so (.clk, .rst_n, .in_valid(o_v), .in_ready(o_r), .in_data(o_d),
        .out_valid(s_v), .out_ready(s_r), .out_data(s_d));
    km_chain #(.WIDTH($bits(sbeat_t)), .N(SL)) u_si (.clk, .rst_n, .in_valid(m_v), .in_ready(m_r), .in_data(m_d),
        .out_valid(i_v), .out_ready(i_r), .out_data(i_d));

    assign ea_buf = ea_top;                          // as built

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
    logic [NCH-1:0]             bfm_arr;
    logic [NCH-1:0][1:0]        bfm_resp;
    int   slverr_go = 0, block_go = 0;               // op SET: the GO_COUNT of the batch with the fault
    wire  slverr   = slverr_go != 0 && batch == slverr_go;
    wire  ar_block = block_go != 0 && batch == block_go;
    int unsigned bfm_unl [NCH], bfm_ar [NCH], bfm_beats [NCH], bfm_gaps [NCH];
    for (genvar c = 0; c < NCH; c++) begin : g_ch
        km_chain #(.WIDTH($bits(ar_t)), .N(SL)) u_ar (.clk, .rst_n, .in_valid(ar_v[c]), .in_ready(ar_r[c]), .in_data(ar_d[c]),
            .out_valid(far_v[c]), .out_ready(far_r[c]), .out_data(far_d[c]));
        km_chain #(.WIDTH($bits(r_t)), .N(SL)) u_r (.clk, .rst_n, .in_valid(fr_v[c]), .in_ready(fr_r[c]), .in_data(fr_d[c]),
            .out_valid(r_v[c]), .out_ready(r_r[c]), .out_data(r_d[c]));
        km_axi_rd_bfm #(.SEED(c + 1)) u_mem (.clk, .rst_n(bfm_rst_n),
            .araddr(far_d[c].addr), .arlen(far_d[c].len), .arid(far_d[c].id), .arsize(far_d[c].size), .arburst(far_d[c].burst),
            .arvalid(far_v[c] && !(c == 0 && ar_block)), .arready(bfm_arr[c]), .rid(fr_d[c].id), .rdata(fr_d[c].data), .rresp(bfm_resp[c]),
            .rlast(fr_d[c].last), .rvalid(fr_v[c]), .rready(fr_r[c]),
            .n_unloaded_reads(bfm_unl[c]), .n_ar_accepted(bfm_ar[c]), .n_beats_sent(bfm_beats[c]), .n_rgap_cycles(bfm_gaps[c]));
        assign far_r[c]     = bfm_arr[c] && !(c == 0 && ar_block);
        assign fr_d[c].resp = c == 0 && slverr ? 2'b10 : bfm_resp[c];
        assign mar_addr[c]  = ar_d[c].addr;
        assign mar_len[c]   = ar_d[c].len;
        assign mar_size[c]  = ar_d[c].size;
        assign mar_burst[c] = ar_d[c].burst;
        assign mr_last[c]   = r_d[c].last;
    end

    // ---------------------------------------------------------------------------------------------- km_top
    km_top #(.NLANE(NLANE), .NVOTE(NVOTE), .NHM(NHM), .VERSION(VER)) u_top (
        .clk, .rst_n, .calib_in(calib), .eng_aborting(ea_top),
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

    // ---------------------------------------------------------------------------------------------- monitors
    assign batch = int'(u_top.u_csr.go_count);
    km_mon #(.MAXW(4)) u_mon (
        .clk, .batch, .s_tvalid(s_v), .s_tready(s_r), .m_tdata(m_d.data), .m_tkeep(m_d.keep), .m_tlast(m_d.last),
        .m_tvalid(m_v), .m_tready(m_r), .araddr(mar_addr), .arlen(mar_len), .arsize(mar_size), .arburst(mar_burst),
        .arvalid(ar_v), .arready(ar_r), .rvalid(r_v), .rready(r_r), .rlast(mr_last), .eng_aborting(ea_top));
    initial begin : p_stab
        bit     ov, iv;
        sbeat_t od, id;
        ov = 1'b0; iv = 1'b0; od = '0; id = '0;
        forever begin
            @(negedge clk);
            #1;
            if (!rst_n) continue;
            if (ov && (!o_v || o_d != od)) $fatal(1, "live: km_buf changed or withdrew an offered input beat");
            if (iv && (!i_v || i_d != id)) $fatal(1, "live: an offered output beat changed before km_buf took it");
            ov = o_v && !o_r; od = o_d;
            iv = i_v && !i_r; id = i_d;
        end
    end

    // ---------------------------------------------------------------------------------------------- counts for INFO
    bit     h_on = 1'b0, c_on = 1'b0, r_on = 1'b0;   // a DMA or a register access is in progress
    longint n_both = 0;                              // cycles with a DMA in each direction in progress
    longint n_reg = 0, n_reg_dma = 0;                // register accesses; those made while a DMA was in progress
    longint n_h2c = 0, n_c2h = 0, n_ddr_wr = 0, n_ddr_rd = 0;    // transfers; bytes to and from the DDR4
    longint n_uncal = 0, n_range = 0;                // DMA before CALIB = 0xF; accesses outside the map or not in whole beats
    longint n_nolines = 0;                           // DDR4 lines read by a C2H that nobody had written
    always @(posedge clk) if (h_on && c_on) n_both <= n_both + 1;
    // settings of the host's pace (op SET), and what the output ring and its reads came to
    localparam longint OUT_BASE = 64'h20_0000, OUT_SIZE = 64'h10_0000;           // the output ring in km_buf
    localparam int FULL_BUDGET = 3_000_000, FULL_MORE = 2000;
    int     reg_delay = 0, h2c_hold = 0, c2h_hold = 0;
    bit     wait_full = 1'b0;                        // the next read of the output ring is held until the ring is full
    longint n_full = 0;                              // cycles with a full output ring
    longint c2h_max = 0, c2h_end_max = 0;            // the largest read of the output ring; and of those that end at its end
    always @(posedge clk) if (rst_n && u_buf.used[15]) n_full <= n_full + 1;
    initial begin : p_batch
        bit was;
        was = 1'b0;
        forever begin
            @(negedge clk);
            #2;
            if (u_mon.stopped && !was) begin
                $display("BATCH %0d %0d %0d %0d  %0d %0d %0d %0d  %0d %0d %0d %0d", u_mon.cur, u_mon.eng_cyc, u_mon.in_starve, u_mon.out_stall,
                         u_mon.ar_stall[0], u_mon.ar_stall[1], u_mon.ar_stall[2], u_mon.ar_stall[3],
                         u_mon.inflight[0], u_mon.inflight[1], u_mon.inflight[2], u_mon.inflight[3]);
                $fflush();
            end
            was = u_mon.stopped;
        end
    end

    // ---------------------------------------------------------------------------------------------- start
    int idle_s = 600, calib_n = 1000, axl_gap = 12;
    bit touched = 1'b0;
    initial begin : p_start
        string sock;
        if (!$value$plusargs("sock=%s", sock)) $fatal(1, "live: +sock missing");
        void'($value$plusargs("idle=%d", idle_s));
        void'($value$plusargs("calib=%d", calib_n));
        void'($value$plusargs("axl_gap=%d", axl_gap));
        u_mon.rec_check = 1'b0;                      // the host tools judge the records
        u_mon.exp_w[0] = '0;
        u_mon.partial_ok = 1'b1;                     // an ABORT may come at any time
        g_ch[0].u_mem.configure(32'd17, 50, 350, 1, 1, 125, 125);
        g_ch[1].u_mem.configure(32'd18, 50, 350, 1, 1, 125, 125);
        g_ch[2].u_mem.configure(32'd19, 50, 350, 1, 1, 125, 125);
        g_ch[3].u_mem.configure(32'd20, 50, 350, 1, 1, 125, 125);
        repeat (20) @(negedge clk);
        bfm_rst_n = 1'b1;
        rst_n = 1'b1;
        repeat (20) @(negedge clk);
        if (km_live_open(sock, idle_s) != 0) $fatal(1, "live: cannot listen on %s", sock);
        $display("LIVE tb_km_live NL%0d listens", NLANE);
        $fflush();
        while (!touched) @(negedge clk);
        for (int c = 0; c < 4; c++) begin
            repeat (calib_n) @(negedge clk);
            calib[c] = 1'b1;
        end
    end

    // ---------------------------------------------------------------------------------------------- registers
    logic [31:0] ax_rd = '0;
    task automatic axl(input bit we, input bit sel, input logic [15:0] a, input logic [31:0] d);
        bit aw, w, ar, done;
        int k;
        if (axl_gap > 0) repeat ($urandom_range(32'(axl_gap))) @(negedge clk);
        aw = 1'b0; w = 1'b0; ar = 1'b0; done = 1'b0; k = 0;
        l_sel = sel; l_awaddr = a; l_araddr = a; l_wdata = d;
        while (!done) begin
            l_awv = we && !aw;
            l_wv  = we && !w;
            l_arv = !we && !ar;
            #1;
            if (l_awv && (sel ? b_awr : t_awr)) aw = 1'b1;
            if (l_wv && (sel ? b_wr : t_wr)) w = 1'b1;
            if (sel ? b_bv : t_bv) begin
                if (!we || !aw || !w || (sel ? b_bresp : t_bresp) != 2'b00) $fatal(1, "live: AXI-Lite write %h: bad response", a);
                done = 1'b1;
            end
            if (sel ? b_rv : t_rv) begin
                if (we || !ar || (sel ? b_rresp : t_rresp) != 2'b00) $fatal(1, "live: AXI-Lite read %h: bad response", a);
                ax_rd = sel ? b_rdata : t_rdata;
                done = 1'b1;
            end
            if (l_arv && (sel ? b_arr : t_arr)) ar = 1'b1;
            k++;
            if (k > 100) $fatal(1, "live: AXI-Lite %h: no response in %0d cycles", a, k);
            @(negedge clk);
        end
        l_awv = 1'b0; l_wv = 1'b0; l_arv = 1'b0;
    endtask

    initial begin : p_reg
        int op;
        longint addr, n;
        int unsigned wd;
        forever begin
            @(negedge clk);
            if (km_live_poll(0, op, addr, n, wd) == 0) continue;
            if (op == OP_RD || op == OP_WR) begin
                touched = 1'b1;
                r_on = 1'b1;
                repeat (reg_delay / 2) @(negedge clk);
                n_reg++;
                if (h_on || c_on) n_reg_dma++;
                if (addr[1:0] != 2'b00 || addr < 0 || addr >= 64'h1_1000) begin
                    n_range++;
                    ax_rd = '1;
                end else begin
                    if (op == OP_WR && addr >= 64'(CSR_S0) && addr < 64'(CSR_S0) + 64'(4 * NCH)) u_mon.slice[addr[3:2]] = SLICE_W'(wd);
                    axl(op == OP_WR, addr[16], addr[15:0], wd);
                end
                repeat (reg_delay - reg_delay / 2) @(negedge clk);
                r_on = 1'b0;
                km_live_done(0, 4, ax_rd);
            end else if (op == OP_INFO) begin
                km_live_info(cyc);
                km_live_info(n_reg); km_live_info(n_reg_dma);
                km_live_info(n_h2c); km_live_info(n_c2h); km_live_info(n_both);
                km_live_info(n_ddr_wr); km_live_info(n_ddr_rd); km_live_info(n_nolines);
                km_live_info(n_uncal); km_live_info(n_range);
                km_live_info(longint'(u_xdma.h2c_err)); km_live_info(longint'(u_xdma.c2h_err));
                km_live_info(u_mon.ar_total); km_live_info(u_mon.n_tails);
                for (int c = 0; c < NCH; c++) km_live_info(longint'(bfm_unl[c]));
                km_live_info(n_full); km_live_info(c2h_max); km_live_info(c2h_end_max);
                km_live_info(longint'(h_on)); km_live_info(longint'(c_on));
                km_live_info(longint'(km_live_orphans(1))); km_live_info(longint'(km_live_orphans(2)));
                km_live_done(0, 0, 0);
            end else if (op == OP_SET) begin
                case (addr)
                    0: reg_delay = int'(wd);
                    1: h2c_hold  = int'(wd);
                    2: c2h_hold  = int'(wd);
                    3: wait_full = wd[0];
                    4: begin c2h_max = 0; c2h_end_max = 0; end
                    5: slverr_go = int'(wd);
                    6: block_go  = int'(wd);
                    default: $fatal(1, "live: no setting %0d", addr);
                endcase
                km_live_done(0, 0, 0);
            end else if (op == OP_QUIT) begin
                km_live_done(0, 0, 0);
                km_live_close();
                $display("PASS tb_km_live NL%0d (%0d cycles, %0d GOs, %0d register accesses, %0d during a DMA; %0d H2C, %0d C2H, both at once in %0d cycles; %0d closing beats; unloaded reads %0d)",
                         NLANE, cyc, batch, n_reg, n_reg_dma, n_h2c, n_c2h, n_both, u_mon.n_tails, bfm_unl[0] + bfm_unl[1] + bfm_unl[2] + bfm_unl[3]);
                $finish;
            end else begin
                $fatal(1, "live: no request for %0d s", idle_s);
            end
        end
    end

    // ---------------------------------------------------------------------------------------------- the DDR4 as the DMA sees it
    // Read, then undo if the line was not there: see km_axi_rd_bfm on a guarded read of a missing key.
    logic [511:0] mv [2];                            // one per direction: the line read, and whether somebody wrote it
    bit           mh [2];
`define LIVE_MEM(C) begin mh[d] = g_ch[C].u_mem.has_line(l); mv[d] = g_ch[C].u_mem.mem[l]; if (!mh[d]) g_ch[C].u_mem.mem.delete(l); end
    task automatic ddr_get(input bit d, input logic [1:0] c, input logic [27:0] l);
        case (c)
            2'd0: `LIVE_MEM(0)
            2'd1: `LIVE_MEM(1)
            2'd2: `LIVE_MEM(2)
            default: `LIVE_MEM(3)
        endcase
        if (!mh[d]) mv[d] = {8{64'hBAD0_BAD0_BAD0_BAD0}} ^ 512'(l);
    endtask
    task automatic ddr_put(input logic [1:0] c, input logic [27:0] l, input logic [511:0] v);
        case (c)
            2'd0: g_ch[0].u_mem.poke_line(l, v);
            2'd1: g_ch[1].u_mem.poke_line(l, v);
            2'd2: g_ch[2].u_mem.poke_line(l, v);
            default: g_ch[3].u_mem.poke_line(l, v);
        endcase
    endtask

    // -> 0: refused with this errno; 1: DDR4; 2: km_buf
    function automatic int target(input longint addr, input longint n, output int err);
        err = 0;
        if (addr[4:0] != '0 || n[4:0] != '0 || addr < 0) err = 22;                                   // EINVAL: not modelled
        else if (addr + n <= KBUF_BASE) begin
            if (calib == 4'hF) return 1;
            n_uncal++;
            err = 5;
        end else if (addr >= KBUF_BASE && addr + n <= KBUF_BASE + KBUF_SIZE && n <= 64'h20_0000) return 2;
        else err = 5;
        n_range += longint'(calib == 4'hF);
        return 0;
    endfunction

    initial begin : p_h2c
        int op, err, e0, tg;
        longint addr, n, a;
        int unsigned wd;
        bit [255:0] bt;
        forever begin
            @(negedge clk);
            if (km_live_poll(1, op, addr, n, wd) == 0) continue;
            h_on = 1'b1;
            n_h2c++;
            tg = target(addr, n, err);
            if (tg == 2) begin
                for (int i = 0; i < int'(n >> 5); i++) begin
                    km_live_get(i, bt);
                    u_xdma.h2c_buf[i] = bt;
                end
                e0 = u_xdma.h2c_err;
                u_xdma.h2c(addr[21:0], int'(n));
                if (u_xdma.h2c_err != e0) err = 5;
                repeat (h2c_hold) @(negedge clk);
            end else if (tg == 1) begin
                repeat (4 + int'(n >> 6)) @(negedge clk);
                for (int i = 0; i < int'(n >> 5); i++) begin
                    km_live_get(i, bt);
                    a = addr + 64'(i) * 32;
                    if (!a[5] && i + 1 < int'(n >> 5)) begin             // a whole line
                        mv[0][255:0] = bt;
                        i++;
                        km_live_get(i, bt);
                        mv[0][511:256] = bt;
                    end else begin
                        ddr_get(1'b0, a[33:32], {2'b00, a[31:6]});
                        if (a[5]) mv[0][511:256] = bt; else mv[0][255:0] = bt;
                    end
                    ddr_put(a[33:32], {2'b00, a[31:6]}, mv[0]);
                end
                n_ddr_wr += n;
            end
            h_on = 1'b0;
            km_live_done(1, err != 0 ? -64'(err) : n, 0);
        end
    end

    initial begin : p_c2h
        int op, err, e0, tg, k;
        longint addr, n, a;
        int unsigned wd;
        forever begin
            @(negedge clk);
            if (km_live_poll(2, op, addr, n, wd) == 0) continue;
            c_on = 1'b1;
            n_c2h++;
            tg = target(addr, n, err);
            if (tg == 2) begin
                e0 = u_xdma.c2h_err;
                u_xdma.c2h(addr[21:0], int'(n));
                if (u_xdma.c2h_err != e0) err = 5;
                else for (int i = 0; i < int'(n >> 5); i++) km_live_put(i, u_xdma.c2h_buf[i]);
                a = addr - KBUF_BASE - OUT_BASE;
                if (a >= 0 && a + n <= OUT_SIZE) begin
                    if (n > c2h_max) c2h_max = n;
                    if (a + n == OUT_SIZE && n > c2h_end_max) c2h_end_max = n;
                    if (wait_full) begin
                        wait_full = 1'b0;
                        k = 0;
                        while (!u_buf.used[15] && k < FULL_BUDGET) begin
                            @(negedge clk);
                            k++;
                        end
                        repeat (FULL_MORE) @(negedge clk);
                    end
                end
                repeat (c2h_hold) @(negedge clk);
            end else if (tg == 1) begin
                repeat (4 + int'(n >> 6)) @(negedge clk);
                for (int i = 0; i < int'(n >> 5); i++) begin
                    a = addr + 64'(i) * 32;
                    if (i == 0 || !a[5]) begin
                        ddr_get(1'b1, a[33:32], {2'b00, a[31:6]});
                        if (!mh[1]) n_nolines++;
                    end
                    km_live_put(i, a[5] ? mv[1][511:256] : mv[1][255:0]);
                end
                n_ddr_rd += n;
            end
            c_on = 1'b0;
            km_live_done(2, err != 0 ? -64'(err) : n, 0);
        end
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
`default_nettype wire
