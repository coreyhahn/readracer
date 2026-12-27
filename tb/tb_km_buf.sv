// SPDX-License-Identifier: Apache-2.0
// tb_km_buf: km_buf (docs/rtl.md §13.2, §13.4) between km_xdma_bfm and a behavioural engine, kmer Gate 2 Task 3.
//   host (main process: AXI-Lite tasks + km_xdma_bfm) <-> km_buf <-> 8 km_skid each way <-> engine model
// ENGINE MODEL. After a GO it takes one batch (up to tlast), checking every beat, and emits `nout` beats, the last one
//   only after the batch's last input beat; DONE when that beat leaves the engine for the slices. ABORT follows §2.5: input
//   dropped with tready 1, AB_GATE, AB_RST >= 16 cycles, AB_TAIL with exactly one closing tlast beat for a running
//   batch at a random point of the state, idle rules as written. eng_aborting reaches km_buf 0-4 cycles late (0 as built).
// DATA. Every beat is a function of (epoch, index in the epoch), so a lost, repeated, stale or misplaced beat shows as a
//   wrong word. A new epoch starts after each recovery.
// CASES (one line each in the log): ptr_wrap, random, out_full, abort_random, errors, wr_lag, loopback, count_late,
//   abort_full, abort_loopback, flush_race, tlast_order, credits, flush_traffic. ptr_wrap is first: PTR_INIT is loaded by the reset only.
// MONITORS, all the time: stream stability on o_t; IN_TAIL = o_t handshakes; OUT_HEAD and IN_WR count a beat only when
//   it is in the RAM (backdoor compare); LAST_HEAD / LAST_INFO right in the cycle TLASTS moves; i_tready 1 in a flush;
//   a flush starts one cycle after eng_aborting and ends 16 .. 200 cycles after its fall, 16 after the last beat.
//   AXI service, in a flush too: with no B owed by the host beyond 8, a W beat is taken within 8 cycles and a B comes
//   within 8; an accepted read has data within 16; no register a host write can change moves in a flush.
// Everything is driven at negedge or by clocked models with nonblocking outputs; sampled at negedge.
// Plusargs: +verilator+seed+N; +nab=N aborts (500), +nrand=N batches of `random` (300).
`default_nettype none
/* verilator lint_off BLKSEQ */    // the models' own state is blocking; every bus output is nonblocking

module tb_km_buf;
    import km_buf_pkg::*;

    localparam logic [31:0] PTR0 = 32'hFFFF_F000;
    localparam int SL    = 8;                       // slices each way
    localparam int INB   = 65536;
    localparam int OUTB  = 32768;
    localparam int NTAB  = 4096;
    localparam logic [21:0] OUT_BASE = 22'h20_0000;

    logic clk = 1'b0;
    logic rst_n = 1'b0;
    always #2 clk = ~clk;
    int cyc = 0;
    always @(posedge clk) cyc <= cyc + 1;

    // ------------------------------------------------------------------ DUT and BFM
    logic [11:0]  l_awaddr = '0, l_araddr = '0;
    logic [31:0]  l_wdata = '0, l_rdata;
    logic [3:0]   l_wstrb = '0;
    logic         l_awvalid = 0, l_awready, l_wvalid = 0, l_wready, l_bvalid, l_bready = 0;
    logic         l_arvalid = 0, l_arready, l_rvalid, l_rready = 0;
    logic [1:0]   l_bresp, l_rresp;
    logic [21:0]  awaddr, araddr;
    logic [7:0]   awlen, arlen;
    logic [2:0]   awsize, arsize;
    logic [1:0]   awburst, arburst, bresp, rresp;
    logic         awvalid, awready, wlast, wvalid, wready, bvalid, bready;
    logic         arvalid, arready, rlast, rvalid, rready;
    logic [255:0] wdata, rdata;
    logic [31:0]  wstrb;
    logic [255:0] o_tdata, i_tdata;
    logic [31:0]  o_tkeep, i_tkeep;
    logic         o_tlast, o_tvalid, o_tready, i_tlast, i_tvalid, i_tready, ea;
    logic         h2c_busy, c2h_busy;

    km_buf #(.PTR_INIT(PTR0)) dut (
        .clk, .rst_n,
        .s_axil_awaddr(l_awaddr), .s_axil_awvalid(l_awvalid), .s_axil_awready(l_awready),
        .s_axil_wdata(l_wdata), .s_axil_wstrb(l_wstrb), .s_axil_wvalid(l_wvalid), .s_axil_wready(l_wready),
        .s_axil_bresp(l_bresp), .s_axil_bvalid(l_bvalid), .s_axil_bready(l_bready),
        .s_axil_araddr(l_araddr), .s_axil_arvalid(l_arvalid), .s_axil_arready(l_arready),
        .s_axil_rdata(l_rdata), .s_axil_rresp(l_rresp), .s_axil_rvalid(l_rvalid), .s_axil_rready(l_rready),
        .s_axi_awaddr(awaddr), .s_axi_awlen(awlen), .s_axi_awsize(awsize), .s_axi_awburst(awburst),
        .s_axi_awvalid(awvalid), .s_axi_awready(awready),
        .s_axi_wdata(wdata), .s_axi_wstrb(wstrb), .s_axi_wlast(wlast), .s_axi_wvalid(wvalid), .s_axi_wready(wready),
        .s_axi_bresp(bresp), .s_axi_bvalid(bvalid), .s_axi_bready(bready),
        .s_axi_araddr(araddr), .s_axi_arlen(arlen), .s_axi_arsize(arsize), .s_axi_arburst(arburst),
        .s_axi_arvalid(arvalid), .s_axi_arready(arready),
        .s_axi_rdata(rdata), .s_axi_rresp(rresp), .s_axi_rlast(rlast), .s_axi_rvalid(rvalid), .s_axi_rready(rready),
        .o_tdata, .o_tkeep, .o_tlast, .o_tvalid, .o_tready,
        .i_tdata, .i_tkeep, .i_tlast, .i_tvalid, .i_tready, .eng_aborting(ea));

    km_xdma_bfm bfm (.*);

    // ------------------------------------------------------------------ data
    int epoch = 0;
    function automatic logic [255:0] beat(input logic [31:0] salt, input int ep, input int idx);
        logic [255:0] b;
        logic [31:0]  x;
        for (int w = 0; w < 8; w++) begin
            x = salt ^ (32'(ep) * 32'h85EB_CA6B) ^ ((32'(idx) * 32'd8 + 32'(w)) * 32'h9E37_79B1);
            x = x ^ (x >> 15);
            b[32*w +: 32] = x * 32'hC2B2_AE35;
        end
        return b;
    endfunction
    function automatic logic [255:0] din(input int ep, input int idx);
        return beat(32'h1234_5678, ep, idx);
    endfunction
    function automatic logic [255:0] dout(input int ep, input int idx);
        return beat(32'hA5A5_0F0F, ep, idx);
    endfunction

    // ------------------------------------------------------------------ slices
    typedef struct packed { logic last; logic [31:0] keep; logic [255:0] data; } sbeat_t;
    logic   ev, er, mv, mr;
    sbeat_t ed, md;
    for (genvar g = 0; g <= SL; g++) begin : go              // go[g]: the link after g slices
        logic v, r;
        sbeat_t d;
    end
    for (genvar g = 0; g <= SL; g++) begin : gi
        logic v, r;
        sbeat_t d;
    end
    assign go[0].v = o_tvalid;
    assign go[0].d = {o_tlast, o_tkeep, o_tdata};
    assign o_tready = go[0].r;
    assign ev = go[SL].v;
    assign ed = go[SL].d;
    assign go[SL].r = er;
    assign gi[0].v = mv;
    assign gi[0].d = md;
    assign mr = gi[0].r;
    assign i_tvalid = gi[SL].v;
    assign {i_tlast, i_tkeep, i_tdata} = gi[SL].d;
    assign gi[SL].r = i_tready;
    for (genvar g = 0; g < SL; g++) begin : gs
        km_skid #(.WIDTH($bits(sbeat_t))) u_o (.clk, .rst_n, .in_valid(go[g].v), .in_ready(go[g].r), .in_data(go[g].d),
            .out_valid(go[g+1].v), .out_ready(go[g+1].r), .out_data(go[g+1].d));
        km_skid #(.WIDTH($bits(sbeat_t))) u_i (.clk, .rst_n, .in_valid(gi[g].v), .in_ready(gi[g].r), .in_data(gi[g].d),
            .out_valid(gi[g+1].v), .out_ready(gi[g+1].r), .out_data(gi[g+1].d));
    end

    // ------------------------------------------------------------------ engine model
    int   be [NTAB];                                 // cumulative input beats at the end of batch b (host writes it)
    int   tl_end [NTAB];                             // output index after the k-th tlast beat, its valid bytes
    int   tl_bytes [NTAB];
    int   tl_n = 0;
    bit   e_go_req = 0, e_ab_req = 0;                // toggles, from the host process at negedge
    int   e_nout = 0;
    int   e_istall = 100, e_ostall = 100;            // per mille
    int   e_abhold = 0;                              // extra cycles of the next ABORT
    bit   e_go_ack = 0, e_ab_ack = 0;
    int   e_st = 0, e_cnt = 0, e_dly = 0, e_idle = 0;
    int   ei = 0, ebi = 0, eo = 0, e_left = 0;       // input index, input batch, output index, output beats left
    bit   e_run = 0, e_indone = 0, e_close = 0, m_v = 0;
    sbeat_t m_d;
    logic e_busy, e_done;
    logic [4:0] ea_sr;                               // [0]: with the abort's first cycle, as km_top's registered output (0 added)
    logic [2:0] e_tap = '0;                          // added cycles, 0 .. 4
    int         n_tap [5] = '{0, 0, 0, 0, 0};
    int   n_close = 0, n_heldlast = 0;

    always @(posedge clk) begin : p_engine
        if (!rst_n) begin
            er <= 1'b0;
            mv <= 1'b0;
            e_busy <= 1'b0;
            e_done <= 1'b0;
            ea_sr  <= '0;
        end else begin
            // input
            if (ev && er && e_st == 0) begin
                if (!e_run || e_indone) $fatal(1, "engine: a beat taken outside a batch");
                if (ed.data != din(epoch, ei)) $fatal(1, "engine: epoch %0d beat %0d wrong", epoch, ei);
                if (ed.keep != '1) $fatal(1, "engine: tkeep %h", ed.keep);
                ei = ei + 1;
                if (ed.last != (ei == be[ebi % NTAB]))
                    $fatal(1, "engine: tlast %0d after beat %0d, batch %0d ends at %0d", ed.last, ei, ebi, be[ebi % NTAB]);
                if (ed.last) begin
                    ebi = ebi + 1;
                    e_indone = 1'b1;
                end
            end
            e_idle = ev ? 0 : e_idle + 1;
            // the output register
            if (mv && mr) begin
                m_v = 1'b0;
                if (md.last && e_run) begin
                    e_run = 1'b0;
                    e_done <= 1'b1;
                end
            end
            // GO
            if (e_go_req != e_go_ack) begin
                if (e_run) $fatal(1, "engine: GO while a batch runs");
                e_go_ack = e_go_req;
                if (e_st == 0) begin                        // a GO that meets the ABORT is refused
                    e_run    = 1'b1;
                    e_indone = 1'b0;
                    e_left   = e_nout;
                    e_done  <= 1'b0;
                end
            end
            // ABORT
            if (e_ab_req != e_ab_ack) begin
                e_ab_ack = e_ab_req;
                if (e_st == 0) begin
                    e_close = e_run && !(m_v && m_d.last);
                    if (e_run && !e_close) n_heldlast = n_heldlast + 1;
                    e_run = 1'b0;
                    e_st  = 1;
                    e_cnt = $urandom_range(10, 1) + e_abhold;
                    e_tap = 3'($urandom_range(4));
                    n_tap[e_tap] = n_tap[e_tap] + 1;
                    e_done <= 1'b0;
                end
            end else if (e_st == 1) begin
                e_cnt = e_cnt - 1;
                if (e_cnt == 0) begin
                    e_st  = 2;
                    e_cnt = $urandom_range(40, 16);
                end
            end else if (e_st == 2) begin
                e_cnt = e_cnt - 1;
                if (e_cnt == 0) begin
                    e_st  = 3;
                    e_dly = $urandom_range(24);
                end
            end else if (e_st == 3) begin
                e_cnt = e_cnt + 1;
                if (e_close && !m_v && e_cnt > e_dly) begin
                    m_d     = '{last: 1'b1, keep: 32'h0000_00FF, data: {192'd0, 64'hFF00_0000_5452_4241}};
                    m_v     = 1'b1;
                    e_close = 1'b0;
                    n_close = n_close + 1;
                end else if (!e_close && !m_v && e_cnt >= 16 && e_idle >= 16) begin
                    e_st = 0;
                end
            end
            // output
            if (e_st == 0 && e_run && !m_v && e_left > 0 && (e_left > 1 || e_indone)
                && int'($urandom_range(999)) >= e_ostall) begin
                m_d.data = dout(epoch, eo);
                m_d.last = e_left == 1;
                m_d.keep = '1;
                eo       = eo + 1;
                e_left   = e_left - 1;
                m_v      = 1'b1;
                if (m_d.last) begin
                    int nb;
                    nb = $urandom_range(32, 1);
                    m_d.keep = 32'hFFFF_FFFF >> (32 - nb);
                    tl_end[tl_n % NTAB]   = eo;
                    tl_bytes[tl_n % NTAB] = nb;
                    tl_n = tl_n + 1;
                end
            end
            er     <= e_st != 0 || (e_run && !e_indone && int'($urandom_range(999)) >= e_istall);
            mv     <= m_v;
            md     <= m_d;
            e_busy <= e_run || e_st != 0;
            ea_sr  <= {ea_sr[3:0], e_st != 0};
        end
    end
    assign ea = ea_sr[e_tap];

    // ------------------------------------------------------------------ monitors (negedge)
    logic [31:0]  base = PTR0;                       // pointer value of index 0 in this epoch
    logic [31:0]  mbase = PTR0;                      // the same, as the monitor knows it: 0 from the first flush on
    logic         p_ov = 0, p_ea = 0, p_fl = 0;
    logic [288:0] p_od = '0;
    logic [31:0]  p_oh = PTR0, p_iw = PTR0, p_tl = '0;
    logic [255:0] ox [64];
    logic [272:0] ix [64];
    int           oxw = 0, oxr = 0, ixw = 0, ixr = 0, iq = 0;
    bit           isync = 0;
    int           tk = 0, since_ea = 0, since_it = 0, n_flush = 0, fl_max = 0;

    function automatic logic [255:0] omem(input logic [14:0] a);
        return a[14] ? dut.u_oram.g_bank[1].mem[a[13:0]] : dut.u_oram.g_bank[0].mem[a[13:0]];
    endfunction
    function automatic logic [255:0] imem(input logic [15:0] a);
        case (a[15:14])
            2'd0:    return dut.u_iram.g_bank[0].mem[a[13:0]];
            2'd1:    return dut.u_iram.g_bank[1].mem[a[13:0]];
            2'd2:    return dut.u_iram.g_bank[2].mem[a[13:0]];
            default: return dut.u_iram.g_bank[3].mem[a[13:0]];
        endcase
    endfunction

    always @(negedge clk) if (rst_n) begin : p_mon
        // o_t: an offered beat stays
        if (p_ov && !(o_tvalid && {o_tlast, o_tkeep, o_tdata} == p_od)) $fatal(1, "mon: o_t beat withdrawn or changed");
        p_ov = o_tvalid && !o_tready;
        p_od = {o_tlast, o_tkeep, o_tdata};
        // flush
        since_ea++;                                          // cycles since the last one with eng_aborting 1, this one included
        if (p_ea && !dut.flushing) $fatal(1, "mon: no flush one cycle after eng_aborting");
        if (dut.flushing && !i_tready) $fatal(1, "mon: i_tready 0 in a flush");
        if (p_fl && !dut.flushing) begin
            if (since_ea < 16 || since_it < 16)
                $fatal(1, "mon: flush ended %0d cycles after eng_aborting, %0d after a beat", since_ea, since_it);
            if (since_ea > fl_max) fl_max = since_ea;
            n_flush++;
            mbase = '0;
        end
        if (dut.flushing && since_ea > 200) $fatal(1, "mon: FLUSHING still 1 200 cycles after eng_aborting fell");
        if (ea) since_ea = 0;                                // after the check: an ABORT may arrive as a flush ends
        if (i_tvalid) since_it = 0; else since_it++;
        // IN_TAIL
        if (dut.flushing) tk = 0;
        else if (!dut.loopback) begin
            if (dut.in_tail != mbase + 32'(tk)) $fatal(1, "mon: IN_TAIL %h, %0d beats taken", dut.in_tail, tk);
            if (o_tvalid && o_tready) tk++;
        end
        if (dut.loopback) begin
            if (!dut.flushing) tk = int'(dut.in_tail - mbase);
            if (o_tvalid) $fatal(1, "mon: o_tvalid in loopback");
        end
        // OUT_HEAD: counted only when in the RAM
        if (dut.flushing || dut.loopback) begin
            oxw = 0; oxr = 0;
        end else begin
            if (dut.out_head != p_oh && !p_fl) begin
                if (dut.out_head != p_oh + 32'd1) $fatal(1, "mon: OUT_HEAD jumped");
                if (oxr >= oxw || omem(p_oh[14:0]) != ox[oxr % 64]) $fatal(1, "mon: OUT_HEAD %h counted before its beat is in the RAM", dut.out_head);
                oxr++;
            end
            if (i_tvalid && i_tready) begin ox[oxw % 64] = i_tdata; oxw++; end
        end
        p_oh = dut.out_head;
        // IN_WR: the same; resynchronised when the write side is quiet after a flush
        if (wvalid && wready) iq = 0; else iq++;
        if (dut.flushing || p_fl) isync = 1'b0;
        if (!isync) begin
            if (iq > 4 && !dut.flushing) begin isync = 1'b1; ixw = 0; ixr = 0; end
        end else begin
            if (dut.in_wr != p_iw) begin
                if (dut.in_wr != p_iw + 32'd1) $fatal(1, "mon: IN_WR jumped");
                if (ixr >= ixw || imem(ix[ixr % 64][271:256]) != ix[ixr % 64][255:0]) $fatal(1, "mon: IN_WR counted before its beat is in the RAM");
                ixr++;
            end
            if (wvalid && wready && dut.w_good) begin ix[ixw % 64] = {dut.w_a, wdata}; ixw++; end
        end
        p_iw = dut.in_wr;
        // LAST_HEAD / LAST_INFO no later than TLASTS
        if (dut.tlasts != p_tl && !dut.flushing && !p_fl) begin
            int t;
            t = int'(dut.tlasts) - 1;
            if (dut.last_head != mbase + 32'(tl_end[t % NTAB]) || int'(dut.last_info) != tl_bytes[t % NTAB]
                || dut.out_head != dut.last_head)
                $fatal(1, "mon: TLASTS %0d with LAST_HEAD %h INFO %0d OUT_HEAD %h, want end %0d bytes %0d", dut.tlasts,
                       dut.last_head, dut.last_info, dut.out_head, tl_end[t % NTAB], tl_bytes[t % NTAB]);
        end
        p_tl = dut.tlasts;
        p_ea = ea;
        p_fl = dut.flushing;
    end

    // AXI service (handshakes counted here, not in the DUT), credit limits, host-written registers in a flush
    int  aw_n = 0, wl_n = 0, b_n = 0, ar_n = 0, rl_n = 0;    // AW, WLAST, B, AR, RLAST handshakes
    int  t_w = 0, t_b = 0, t_r = 0, t_aw = 0, t_ar = 0;      // cycles waited
    int  lim_b = 0, lim_r = 0, lim_s = 0;                    // cycles held back by the credit limit, the FIFO full
    int  fl_w = 0, fl_r = 0, fl_limb = 0, fl_limr = 0;       // W / R beats and credit limits seen in a flush
    int  ed_end = 0, ed_start = 0;                           // register writes across a flush's end / start
    bit  c_fl = 0;                                           // the last register write met FLUSHING when complete
    bit  q_fl = 0;
    logic [71:0] p_hw = '0, hw;

    always @(negedge clk) if (rst_n) begin : p_svc
        t_w  = (wvalid && !wready && wl_n - b_n < 8 && aw_n > wl_n) ? t_w + 1 : 0;
        t_b  = (wl_n > b_n && !bvalid) ? t_b + 1 : 0;
        t_r  = (ar_n > rl_n && !rvalid) ? t_r + 1 : 0;
        t_aw = (awvalid && !awready && aw_n == wl_n) ? t_aw + 1 : 0;
        t_ar = (arvalid && !arready && ar_n == rl_n) ? t_ar + 1 : 0;
        if (t_w > 8)   $fatal(1, "svc: W not taken for %0d cycles, flushing %0d", t_w, dut.flushing);
        if (t_b > 8)   $fatal(1, "svc: no B for %0d cycles, flushing %0d", t_b, dut.flushing);
        if (t_r > 16)  $fatal(1, "svc: no R for %0d cycles, flushing %0d", t_r, dut.flushing);
        if (t_aw > 4 || t_ar > 4) $fatal(1, "svc: an address is not taken, flushing %0d", dut.flushing);
        if (wl_n - b_n > 8) $fatal(1, "svc: %0d write bursts taken without their B", wl_n - b_n);
        if (wl_n - b_n == 8 && dut.bq_count == 4'd8 && dut.w_act && wvalid && !wready) begin
            lim_b++;
            if (dut.flushing) fl_limb++;
        end
        if (dut.rq_count == 5'd16 && dut.r_act && !dut.r_go) begin
            lim_r++;
            if (dut.flushing) fl_limr++;
        end
        if (dut.sq_count == 5'd16 && dut.f_act && dut.in_rd != dut.in_head && !dut.flushing && !dut.f_go) lim_s++;
        if (dut.flushing && wvalid && wready) fl_w++;
        if (dut.flushing && rvalid && rready) fl_r++;
        if (awvalid && awready)          aw_n++;
        if (wvalid && wready && wlast)   wl_n++;
        if (bvalid && bready)            b_n++;
        if (arvalid && arready)          ar_n++;
        if (rvalid && rready && rlast)   rl_n++;
        hw = {dut.in_head, dut.out_tail, dut.bq_w, dut.loopback, dut.st_db, dut.st_batch, dut.st_lag, dut.st_ctrl};
        if (q_fl && dut.flushing && hw != p_hw) $fatal(1, "svc: a register write took effect in a flush");
        p_hw = hw;
        q_fl = dut.flushing;
        if (dut.commit) c_fl = dut.flushing;
        if (dut.x3 && c_fl && !dut.flushing) ed_end++;
        if (dut.x3 && !c_fl && dut.flushing) ed_start++;
    end

    // ------------------------------------------------------------------ AXI-Lite: one server process
    bit          l_req = 0, l_ack = 0, l_wr = 0;
    logic [11:0] l_a = '0;
    logic [31:0] l_d = '0, l_q = '0;
    logic [3:0]  l_s = 4'hF;
    logic [1:0]  l_resp = '0;

    always begin : p_lite
        @(negedge clk);
        if (l_req != l_ack) begin
            int k, skew;
            bit aw, w;
            k = 0;
            if (l_wr) begin
                skew = $urandom_range(4);                   // AW first, together, or W first
                aw = 1'b0;
                w  = 1'b0;
                while (!aw || !w) begin
                    l_awaddr  = l_a;
                    l_wdata   = l_d;
                    l_wstrb   = l_s;
                    l_awvalid = !aw && (skew != 1 || k > 2);
                    l_wvalid  = !w && (skew != 2 || k > 2);
                    if (l_awvalid && l_awready) aw = 1'b1;
                    if (l_wvalid && l_wready)   w  = 1'b1;
                    @(negedge clk);
                    k++;
                    if (k > 100) $fatal(1, "lite: write hangs");
                end
                l_awvalid = 1'b0;
                l_wvalid  = 1'b0;
                while (!l_bvalid) begin @(negedge clk); k++; if (k > 100) $fatal(1, "lite: no B"); end
                l_resp   = l_bresp;
                l_bready = 1'b1;
                @(negedge clk);
                l_bready = 1'b0;
            end else begin
                l_araddr  = l_a;
                l_arvalid = 1'b1;
                while (!l_arready) begin @(negedge clk); k++; if (k > 100) $fatal(1, "lite: no ARREADY"); end
                @(negedge clk);
                l_arvalid = 1'b0;
                while (!l_rvalid) begin @(negedge clk); k++; if (k > 100) $fatal(1, "lite: no R"); end
                l_q      = l_rdata;
                l_resp   = l_rresp;
                l_rready = 1'b1;
                @(negedge clk);
                l_rready = 1'b0;
            end
            l_ack = l_req;
        end
    end

    task automatic lite();
        l_req = !l_req;
        while (l_ack != l_req) @(negedge clk);              // the server has the budget
    endtask
    task automatic lw(input logic [11:0] a, input logic [31:0] d);
        l_wr = 1'b1; l_a = a; l_d = d; l_s = 4'hF;
        lite();
        if (l_resp != 2'b00) $fatal(1, "lite: write %h BRESP %b", a, l_resp);
    endtask
    task automatic lr(input logic [11:0] a);                // result in l_q
        l_wr = 1'b0; l_a = a;
        lite();
        if (l_resp != 2'b00) $fatal(1, "lite: read %h RRESP %b", a, l_resp);
    endtask
    task automatic lx(input logic [11:0] a, input logic [31:0] want, input string what);
        lr(a);
        if (l_q != want) $fatal(1, "%s: register %h reads %h, want %h", what, a, l_q, want);
    endtask
    task automatic sticky(input logic [4:0] want, input string what);
        lr(KB_STATUS);
        if (l_q[12:8] != want) $fatal(1, "%s: sticky bits %b, want %b", what, l_q[12:8], want);
    endtask

    // ------------------------------------------------------------------ host
    int  hh, hn, tt, tn, pb, gb, nbt, ot, it;   // handed over, chunk in flight; consumed, read in flight; batches
                                                // pushed, started, total; output / input beats in total
    int  osz [NTAB];
    bit  stopread = 0, nogo = 0, lbmode = 0;
    int  ab_cnt = 0;                            // > 0: ABORT fires after so many cycles
    bit  ab_fired = 0;
    int  cov_h2c = 0, cov_full = 0, cov_hold = 0, cov_idle = 0, cov_run = 0, cov_c2h = 0;

    always @(negedge clk) if (ab_cnt > 0) begin : p_ab
        ab_cnt--;
        if (ab_cnt == 0) begin
            e_ab_req = !e_ab_req;
            ab_fired = 1'b1;
            if (h2c_busy) cov_h2c++;
            if (c2h_busy) cov_c2h++;
            if (dut.used[15]) cov_full++;
            if (o_tvalid && !o_tready) cov_hold++;
            if (e_busy) cov_run++; else cov_idle++;
        end
    end

    function automatic int rnd(input int lo, input int hi);
        return int'($urandom_range(32'(hi), 32'(lo)));
    endfunction
    function automatic int imin(input int a, input int b);
        return a < b ? a : b;
    endfunction
    function automatic logic [21:0] iaddr(input int idx);
        return {1'b0, 16'(base + 32'(idx)), 5'd0};
    endfunction
    function automatic logic [21:0] oaddr(input int idx);
        return OUT_BASE | {2'b00, 15'(base + 32'(idx)), 5'd0};
    endfunction

    task automatic new_epoch(input logic [31:0] b);         // engine idle, km_buf flushed
        epoch++;
        base = b;
        hh = 0; hn = 0; tt = 0; tn = 0; pb = 0; gb = 0; nbt = 0; ot = 0; it = 0;
        ei = 0; ebi = 0; eo = 0; tl_n = 0;
        stopread = 0; nogo = 0; lbmode = 0; ab_fired = 0;
    endtask

    task automatic add_batch(input int isz, input int os);
        it += isz;
        be[nbt % NTAB]  = it;
        osz[nbt % NTAB] = os;
        ot += os;
        if (lbmode) begin
            tl_end[nbt % NTAB]   = it;
            tl_bytes[nbt % NTAB] = 32;
        end
        nbt++;
    endtask

    // fill the BFM's buffer with input beats [first, first + n)
    task automatic fill(input int first, input int n);
        for (int i = 0; i < n; i++) bfm.h2c_buf[i] = din(epoch, first + i);
    endtask

    task automatic check_out();                             // the tn beats just read
        logic [255:0] w;
        for (int i = 0; i < tn; i++) begin
            w = lbmode ? din(epoch, tt + i) : dout(epoch, tt + i);
            if (bfm.c2h_buf[i] != w) begin
                for (int e = epoch; e >= 0 && e > epoch - 4; e--)     // which beat is it?
                    for (int j = 0; j < INB; j++) begin
                        if (bfm.c2h_buf[i] == din(e, j)) $display("  it is input beat %0d of epoch %0d", j, e);
                        if (bfm.c2h_buf[i] == dout(e, j)) $display("  it is output beat %0d of epoch %0d", j, e);
                    end
                $fatal(1, "host: output beat %0d (epoch %0d, read %0d + %0d, abort fired %0d) wrong", tt + i, epoch, tt, tn, ab_fired);
            end
        end
    endtask

    task automatic go_batch();
        e_nout   = osz[gb % NTAB];
        e_go_req = !e_go_req;
        gb++;
        repeat (2) @(negedge clk);
    endtask

    // Runs until every added batch is streamed, answered and read back, or an ABORT fired. With stopread the host
    // never reads the output (the caller ends it by an ABORT).
    task automatic traffic(input int chunk);
        int  k, oh, n, sp;
        bit  over, fin;
        k = 0;
        over = 1'b0;
        fin = 1'b0;
        while (!fin && !ab_fired) begin
            k++;
            if (k > 2000000) $fatal(1, "host: traffic does not finish (in %0d/%0d out %0d/%0d)", hh, it, tt, ot);
            // batch counts, before or after their beats
            if (pb < nbt && rnd(0, 1) == 1) begin
                lr(KB_BATCHES);
                if (int'(l_q[18:16]) < KB_QDEPTH) begin
                    lw(KB_BATCH_BEATS, 32'(be[pb % NTAB] - (pb == 0 ? 0 : be[(pb - 1) % NTAB])));
                    pb++;
                end
            end
            // input chunks
            if (!h2c_busy && hn > 0) begin
                hh += hn;
                hn = 0;
                lw(KB_IN_HEAD, base + 32'(hh));
            end
            if (!h2c_busy && hn == 0 && hh < it) begin
                lr(KB_IN_TAIL);
                sp = INB - (hh - int'(l_q - base));
                n  = imin(imin(rnd(1, chunk), sp), it - hh);
                n  = imin(n, INB - int'((base + 32'(hh)) & 32'h0000_FFFF));
                if (n > 0) begin
                    fill(hh, n);
                    hn = n;
                    bfm.h2c_start(iaddr(hh), n * 32);
                end
            end
            // GO: at once when the engine is free, or only after the previous batch is complete (§13.4)
            if (!lbmode && !nogo && gb < nbt && !e_busy) begin
                if (gb > 0 && !over) begin
                    lr(KB_TLASTS);
                    if (int'(l_q) == gb) begin
                        lr(KB_LAST_HEAD);
                        if (l_q == base + 32'(tt)) begin
                            if (tt != tl_end[(gb - 1) % NTAB]) $fatal(1, "host: batch complete at %0d, ends at %0d", tt, tl_end[(gb - 1) % NTAB]);
                            go_batch();
                            over = rnd(0, 1) == 1;
                        end
                    end
                end else begin
                    go_batch();
                    over = rnd(0, 1) == 1;
                end
            end
            // output
            if (!c2h_busy && tn > 0) begin
                check_out();
                tt += tn;
                tn = 0;
                lw(KB_OUT_TAIL, base + 32'(tt));
            end
            if (!stopread && !c2h_busy && tn == 0) begin
                lr(KB_OUT_HEAD);
                oh = int'(l_q - base);
                if (oh > ot || oh < tt || oh - tt > OUTB) $fatal(1, "host: OUT_HEAD %0d, consumed %0d, total %0d", oh, tt, ot);
                n = imin(oh - tt, OUTB - int'((base + 32'(tt)) & 32'h0000_7FFF));
                n = imin(n, rnd(1, 2 * chunk));
                if (n > 0) begin
                    tn = n;
                    bfm.c2h_start(oaddr(tt), n * 32);
                end
            end
            if (rnd(0, 7) == 0) repeat (rnd(0, 40)) @(negedge clk);
            @(negedge clk);
            fin = hh == it && pb == nbt && tt == ot && (lbmode || (gb == nbt && !e_busy)) && !h2c_busy && !c2h_busy;
        end
    endtask

    task automatic quiet(input string what);                // all traffic done: registers and sticky bits
        lx(KB_IN_HEAD, base + 32'(it), what);
        lx(KB_IN_TAIL, base + 32'(it), what);
        lx(KB_IN_WR, base + 32'(it), what);
        lx(KB_OUT_HEAD, base + 32'(ot), what);
        lx(KB_OUT_TAIL, base + 32'(ot), what);
        lx(KB_LAST_HEAD, base + 32'(ot), what);
        lx(KB_LAST_INFO, 32'(tl_bytes[(nbt - 1) % NTAB]), what);
        lx(KB_TLASTS, 32'(nbt), what);
        lx(KB_BATCHES, 32'(nbt), what);
        lx(KB_STATUS, 32'h0000_000C, what);
    endtask

    task automatic wait_idle();
        int k;
        k = 0;
        repeat (2) @(negedge clk);
        while (e_busy) begin
            @(negedge clk);
            k++;
            if (k > 5000) $fatal(1, "host: BUSY does not fall after ABORT");
        end
    endtask

    // §13.4 "Recovery"; fired = the first ABORT was already sent
    task automatic recover(input bit fired, input string what);
        int k;
        if (!fired) begin @(negedge clk); e_ab_req = !e_ab_req; end
        wait_idle();
        if (rnd(0, 3) == 0) begin                           // a dying host's late register writes
            lw(KB_IN_HEAD, base + 32'(hh + hn));
            lw(KB_BATCH_BEATS, 32'd7);
        end
        bfm.h2c_wait();
        bfm.c2h_wait();
        @(negedge clk);
        e_ab_req = !e_ab_req;
        wait_idle();
        k = 0;
        lr(KB_STATUS);
        while (l_q[KB_ST_FLUSHING]) begin
            lr(KB_STATUS);
            k++;
            if (k > 200) $fatal(1, "%s: FLUSHING does not fall", what);
        end
        lx(KB_STATUS, 32'h0000_000C, what);
        lx(KB_IN_HEAD, 0, what);
        lx(KB_IN_TAIL, 0, what);
        lx(KB_IN_WR, 0, what);
        lx(KB_OUT_HEAD, 0, what);
        lx(KB_OUT_TAIL, 0, what);
        lx(KB_LAST_HEAD, 0, what);
        lx(KB_LAST_INFO, 0, what);
        lx(KB_TLASTS, 0, what);
        lx(KB_BATCHES, 0, what);
        lx(KB_CTRL, 0, what);
        new_epoch(32'd0);
    endtask

    task automatic small_exact(input string what);          // the next batches after a recovery are exact
        int n;
        n = rnd(1, 2);
        for (int i = 0; i < n; i++) add_batch(rnd(1, 200), rnd(1, 200));
        traffic(100);
        quiet(what);
    endtask

    // ------------------------------------------------------------------ errors: one refused action, one sticky bit
    logic [31:0] sn [9];
    localparam logic [11:0] SNA [9] = '{KB_CTRL, KB_IN_HEAD, KB_IN_TAIL, KB_IN_WR, KB_BATCHES, KB_OUT_HEAD, KB_OUT_TAIL,
                                        KB_LAST_HEAD, KB_TLASTS};
    int n_err = 0;
    task automatic snap(input string what);
        sticky(5'd0, what);
        for (int i = 0; i < 9; i++) begin lr(SNA[i]); sn[i] = l_q; end
    endtask
    task automatic refused(input int b, input string what);
        sticky(5'(1 << (b - 8)), what);
        for (int i = 0; i < 9; i++) lx(SNA[i], sn[i], what);
        n_err++;
        recover(1'b0, what);
    endtask
    task automatic put(input int n);                        // n beats written and handed over
        fill(hh, n);
        bfm.h2c(iaddr(hh), n * 32);
        hh += n;
        lw(KB_IN_HEAD, base + 32'(hh));
    endtask
    task automatic out_batch(input int n);                  // one batch, n output beats left unread
        it = hh + 4; nbt = 1; be[0] = it; osz[0] = n; ot = n;
        lw(KB_BATCH_BEATS, 32'd4);
        put(4);
        pb = 1;
        go_batch();
        wait_idle();
        wait_tlasts(1);
    endtask
    task automatic wait_tlasts(input int n);
        int k;
        k = 0;
        lr(KB_TLASTS);
        while (int'(l_q) != n) begin
            lr(KB_TLASTS);
            k++;
            if (k > 100000) $fatal(1, "host: TLASTS does not reach %0d", n);
        end
    endtask

    task automatic errors_case();
        logic [255:0] w;
        // doorbells
        put(10); snap("head back"); lw(KB_IN_HEAD, 32'd5); refused(KB_ST_DB_ERR, "head back");
        for (int i = 0; i < 4; i++) put(16384);
        sticky(5'd0, "head = tail + 65,536");
        snap("head past the ring"); lw(KB_IN_HEAD, 32'd65537); refused(KB_ST_DB_ERR, "head past the ring");
        put(3); snap("same head"); lw(KB_IN_HEAD, 32'd3); sticky(5'd0, "same head"); recover(1'b0, "same head");
        out_batch(10); snap("tail past head"); lw(KB_OUT_TAIL, 32'd11); refused(KB_ST_DB_ERR, "tail past head");
        out_batch(10); lw(KB_OUT_TAIL, 32'd6); snap("tail back"); lw(KB_OUT_TAIL, 32'd5); refused(KB_ST_DB_ERR, "tail back");
        // batch counts
        for (int i = 0; i < 4; i++) lw(KB_BATCH_BEATS, 32'd100);
        lx(KB_BATCHES, 32'h0004_0000, "four batches");
        lx(KB_STATUS, 32'h0000_000E, "four batches");
        snap("fifth batch"); lw(KB_BATCH_BEATS, 32'd100); refused(KB_ST_BATCH_ERR, "fifth batch");
        snap("0 beats"); lw(KB_BATCH_BEATS, 32'd0); refused(KB_ST_BATCH_ERR, "0 beats");
        // a partial strobe: the beat is refused, the ring keeps its old beat, the others of the transfer land
        put(8);
        snap("partial strobe");
        fill(5, 1);
        bfm.h2c_buf[0] = ~bfm.h2c_buf[0];
        bfm.bad_beat = 0;
        bfm.h2c_err  = 0;
        bfm.h2c(iaddr(5), 32);
        bfm.bad_beat = -1;
        if (bfm.h2c_err != 1) $fatal(1, "partial strobe: %0d SLVERR", bfm.h2c_err);
        if (imem(16'd5) != din(epoch, 5)) $fatal(1, "partial strobe: the ring changed");
        refused(KB_ST_AXI_ERR, "partial strobe");
        bfm.whole = 1'b1;
        bfm.bad_beat = 0;                                   // the first of 8 beats: the burst's B still says so
        bfm.h2c_err  = 0;
        fill(0, 8);
        bfm.h2c(iaddr(0), 8 * 32);
        bfm.bad_beat = -1;
        if (bfm.h2c_err != 1) $fatal(1, "bad first beat: %0d SLVERR", bfm.h2c_err);
        lx(KB_IN_WR, 32'd7, "bad first beat");
        bfm.h2c(iaddr(0), 8 * 32);                          // and the next burst's does not
        if (bfm.h2c_err != 1) $fatal(1, "good burst after a bad one: SLVERR");
        sticky(5'b00100, "bad first beat");
        n_err++;
        recover(1'b0, "bad first beat");
        bfm.bad_beat = 2;
        bfm.h2c_err  = 0;
        fill(0, 4);
        bfm.h2c(iaddr(0), 4 * 32);
        bfm.bad_beat = -1;
        if (bfm.h2c_err != 1) $fatal(1, "partial strobe in a burst: %0d SLVERR", bfm.h2c_err);
        lx(KB_IN_WR, 32'd3, "partial strobe in a burst");
        sticky(5'b00100, "partial strobe in a burst");
        n_err++;
        recover(1'b0, "partial strobe in a burst");
        // a write outside the input ring; the output ring keeps its beats
        for (int r = 0; r < 2; r++) begin
            out_batch(10);
            snap("write outside");
            fill(0, 10);
            bfm.h2c_err = 0;
            bfm.h2c(r == 0 ? OUT_BASE : 22'h30_0000, 320);
            if (bfm.h2c_err != 1) $fatal(1, "write outside: %0d SLVERR", bfm.h2c_err);
            for (int i = 0; i < 10; i++) if (omem(15'(i)) != dout(epoch, i)) $fatal(1, "write outside: the output ring changed");
            if (imem(16'd0) != din(epoch, 0)) $fatal(1, "write outside: the input ring changed");
            refused(KB_ST_AXI_ERR, "write outside");
        end
        // a read outside the output ring: SLVERR, no data
        for (int r = 0; r < 2; r++) begin
            put(10);
            snap("read outside");
            bfm.c2h_err = 0;
            bfm.c2h(r == 0 ? 22'd0 : 22'h30_0000, 320);
            if (bfm.c2h_err != 10) $fatal(1, "read outside: %0d SLVERR", bfm.c2h_err);
            for (int i = 0; i < 10; i++) if (bfm.c2h_buf[i] != '0) $fatal(1, "read outside returns data");
            refused(KB_ST_AXI_ERR, "read outside");
        end
        // burst shapes: 16 B beats, FIXED, an address inside a beat
        for (int r = 0; r < 6; r++) begin
            logic [21:0] a;
            out_batch(10);
            snap("burst shape");
            w = imem(16'd8);
            bfm.ax_size  = r[2:1] == 2'd0 ? 3'd4 : 3'd5;
            bfm.ax_burst = r[2:1] == 2'd1 ? 2'b00 : 2'b01;
            a = r[2:1] == 2'd2 ? 22'd16 : 22'd0;
            bfm.h2c_err = 0;
            bfm.c2h_err = 0;
            if (r[0]) bfm.c2h(OUT_BASE | a, 128);
            else begin
                fill(100, 4);
                bfm.h2c(22'h100 | a, 128);
            end
            bfm.ax_size  = 3'd5;
            bfm.ax_burst = 2'b01;
            if (bfm.h2c_err != (r[0] ? 0 : 1) || bfm.c2h_err != (r[0] ? 4 : 0))
                $fatal(1, "burst shape %0d: SLVERR %0d / %0d", r, bfm.h2c_err, bfm.c2h_err);
            if (imem(16'd8) != w) $fatal(1, "burst shape %0d: the ring changed", r);
            refused(KB_ST_AXI_ERR, "burst shape");
        end
        bfm.whole = 1'b0;
        // LOOPBACK changed while not empty: input ring, queue, output ring; then the change back
        put(4); snap("loopback, input"); lw(KB_CTRL, 32'd1); refused(KB_ST_CTRL_ERR, "loopback, input");
        lw(KB_BATCH_BEATS, 32'd4); snap("loopback, queue"); lw(KB_CTRL, 32'd1); refused(KB_ST_CTRL_ERR, "loopback, queue");
        out_batch(3); snap("loopback, output"); lw(KB_CTRL, 32'd1); refused(KB_ST_CTRL_ERR, "loopback, output");
        lw(KB_CTRL, 32'd1);
        put(4);
        snap("loopback, back"); lw(KB_CTRL, 32'd0); refused(KB_ST_CTRL_ERR, "loopback, back");
        put(4); lw(KB_CTRL, 32'd0); sticky(5'd0, "loopback, no change"); recover(1'b0, "loopback, no change");
        // AXI-Lite: identity, unlisted and write-only reads, a write to a read-only register, a partial strobe
        lx(KB_ID, 32'h4B42_0001, "id");
        lx(KB_CAPS, 32'h0004_0F10, "caps");
        lx(12'h024, 32'hDEAD_C0DE, "unlisted");
        lx(KB_BATCH_BEATS, 32'hDEAD_C0DE, "write only");
        put(5);
        lw(KB_IN_TAIL, 32'd3);
        lx(KB_IN_TAIL, 32'd0, "read only");
        l_wr = 1'b1; l_a = KB_IN_HEAD; l_d = 32'd4; l_s = 4'h3;
        lite();
        if (l_resp != 2'b10) $fatal(1, "lite partial strobe: BRESP %b", l_resp);
        lx(KB_IN_HEAD, 32'd5, "lite partial strobe");
        sticky(5'd0, "lite partial strobe");
        recover(1'b0, "lite");
    endtask

    // ------------------------------------------------------------------ credits, flushes with host traffic
    task automatic plain_bus();
        bfm.stall = 200; bfm.max_out = 8; bfm.max_len = 128; bfm.whole = 1'b0;
        bfm.b_hold = 0; bfm.r_hold = 0; bfm.b_block = 1'b0; bfm.r_block = 1'b0;
        e_abhold = 0;
    endtask
    task automatic abort_now();                             // returns with FLUSHING = 1
        int k;
        k = 0;
        @(negedge clk);
        e_ab_req = !e_ab_req;
        while (!dut.flushing) begin @(negedge clk); k++; if (k > 20) $fatal(1, "abort: no flush"); end
    endtask
    task automatic flush_over(input int budget);
        int k;
        k = 0;
        while (e_busy || ea || dut.flushing) begin @(negedge clk); k++; if (k > budget) $fatal(1, "abort: the flush does not end"); end
    endtask

    task automatic credits_case();
        int w0;
        bfm.stall = 0;
        bfm.max_out = 32;
        // B: exactly 8 bursts are taken while the host keeps BREADY low; one B frees exactly one more
        bfm.max_len = 1;
        bfm.b_block = 1'b1;
        repeat (3) @(negedge clk);
        w0 = wl_n;
        add_batch(100, 200);
        fill(0, 100);
        bfm.h2c_start(iaddr(0), 100 * 32);
        repeat (500) @(negedge clk);
        if (wl_n - w0 != 8 || !bvalid || !wvalid || wready || dut.bq_count != 4'd8)
            $fatal(1, "credits: B limit: %0d bursts taken, want 8", wl_n - w0);
        bfm.b_block = 1'b0;
        @(negedge clk);
        bfm.b_block = 1'b1;
        repeat (100) @(negedge clk);
        if (wl_n - w0 != 9 || dut.bq_count != 4'd8) $fatal(1, "credits: one B: %0d bursts taken, want 9", wl_n - w0);
        bfm.b_block = 1'b0;
        bfm.h2c_wait();
        // stream: no GO, the slices fill, then 16 beats wait in km_buf
        lw(KB_BATCH_BEATS, 32'd100);
        pb = 1;
        lw(KB_IN_HEAD, 32'd100);
        hh = 100;
        repeat (300) @(negedge clk);
        if (dut.in_rd - dut.in_tail != 32'd16 || dut.sq_count != 5'd16)
            $fatal(1, "credits: stream limit: %0d beats read ahead, want 16", dut.in_rd - dut.in_tail);
        go_batch();
        wait_tlasts(1);
        // R: 16 beats are read ahead while the host keeps RREADY low
        bfm.max_len = 128;
        bfm.r_block = 1'b1;
        repeat (3) @(negedge clk);
        tn = 200;
        bfm.c2h_start(oaddr(0), 200 * 32);
        for (int i = 0; i < 2; i++) begin
            repeat (500) @(negedge clk);
            if (dut.rq_count != 5'd16 || dut.r_cred != 5'd16 || !dut.r_act)
                $fatal(1, "credits: R limit: %0d beats waiting, want 16", dut.rq_count);
            bfm.r_block = i[0];
            @(negedge clk);
            bfm.r_block = !i[0];
        end
        bfm.r_block = 1'b0;
        bfm.c2h_wait();
        check_out();
        tt = 200;
        tn = 0;
        lw(KB_OUT_TAIL, 32'd200);
        // traffic with stalls of 400 cycles; every limit is met again
        lim_b = 0; lim_r = 0; lim_s = 0;
        bfm.max_len = 3;
        bfm.b_hold  = 400;
        bfm.r_hold  = 400;
        e_istall    = 900;
        for (int i = 0; i < 6; i++) add_batch(rnd(500, 1500), rnd(500, 1500));
        traffic(1024);
        quiet("credits");
        if (lim_b == 0 || lim_r == 0 || lim_s == 0) $fatal(1, "credits: a limit was not reached (%0d, %0d, %0d)", lim_b, lim_r, lim_s);
        e_istall = 100;
        plain_bus();
    endtask

    // Host transfers across an ABORT of thousands of cycles. mode 0: running when it comes, no stalls; 1: started in the flush;
    // 2: BREADY and RREADY low from before the flush until after it; 3: stalls of 300 cycles throughout.
    task automatic flush_traffic_case();
        int n, nr;
        for (int r = 0; r < 16; r++) begin
            nr = 3000;
            out_batch(nr);
            n = r % 4 == 3 ? 1500 : 4000;
            fill(4, n);
            bfm.stall    = r % 4 == 3 ? 200 : 0;
            bfm.max_out  = 32;
            bfm.max_len  = r % 4 >= 2 ? 4 : 128;
            bfm.b_block  = r % 4 == 2;
            bfm.r_block  = r % 4 == 2;
            bfm.b_hold   = r % 4 == 3 ? 300 : 0;
            bfm.r_hold   = r % 4 == 3 ? 300 : 0;
            e_abhold     = r % 4 < 2 ? 14000 : 3000;
            repeat (3) @(negedge clk);
            if (r % 4 == 1) abort_now();
            bfm.h2c_start(iaddr(4), n * 32);
            bfm.c2h_start(oaddr(0), nr * 32);
            if (r % 4 != 1) begin
                repeat (rnd(5, 200)) @(negedge clk);
                abort_now();
            end
            // register writes in the flush: OKAY (lw checks it), no effect, no sticky bit
            repeat (rnd(0, 100)) @(negedge clk);
            lw(KB_IN_HEAD, 32'd8);
            lw(KB_BATCH_BEATS, 32'd5);
            lw(KB_OUT_TAIL, 32'd3);
            lw(KB_CTRL, 32'd1);
            lx(KB_IN_HEAD, 32'd4, "flush_traffic");
            lx(KB_BATCHES, 32'd1, "flush_traffic");
            lx(KB_OUT_TAIL, 32'd0, "flush_traffic");
            lx(KB_CTRL, 32'd0, "flush_traffic");
            sticky(5'd0, "flush_traffic");
            if (!l_q[KB_ST_FLUSHING]) $fatal(1, "flush_traffic: FLUSHING fell early");
            if (r % 4 < 2) begin                            // both transfers finish inside the flush
                bfm.h2c_wait();
                bfm.c2h_wait();
                if (!dut.flushing) $fatal(1, "flush_traffic: the transfers did not finish in the flush");
            end else if (r % 4 == 2) begin                  // the credits stay used up across the end of the flush
                flush_over(5000);
                if (wl_n - b_n != 8 || dut.rq_count != 5'd16) $fatal(1, "flush_traffic: %0d B and %0d R waiting", wl_n - b_n, dut.rq_count);
                bfm.b_block = 1'b0;
                bfm.r_block = 1'b0;
            end
            bfm.h2c_wait();
            bfm.c2h_wait();
            tn = nr;
            check_out();
            for (int i = 0; i < n; i++)
                if (imem(16'(4 + i)) != din(epoch, 4 + i)) $fatal(1, "flush_traffic: written beat %0d is not in the ring", i);
            flush_over(20000);
            lr(KB_IN_WR);                                   // beats that landed after the flush count again (§13.4)
            if (r % 4 < 2 ? l_q != 0 : r % 4 == 2 && (l_q == 0 || int'(l_q) >= n)) $fatal(1, "flush_traffic: IN_WR %0d", l_q);
            plain_bus();
            recover(1'b1, "flush_traffic");
        end
        if (fl_w == 0 || fl_r == 0 || fl_limb == 0 || fl_limr == 0) $fatal(1, "flush_traffic: a coverage count is 0");
        small_exact("flush_traffic");
    endtask

    // Register writes around the end (4 x 24 delays) and the start (4 x 12) of a flush, one register at a time. Before the
    // flush IN_HEAD = IN_TAIL = 4 and OUT_HEAD = 10, so a verdict from the old pointers differs from one on the zeroed ones.
    localparam int NRV = 6;
    localparam logic [11:0] RVA [NRV] = '{KB_IN_HEAD, KB_IN_HEAD, KB_IN_HEAD, KB_BATCH_BEATS, KB_OUT_TAIL, KB_CTRL};
    localparam logic [31:0] RVD [NRV] = '{32'd10, 32'd2, 32'd65538, 32'd7, 32'd5, 32'd1};
    localparam logic [4:0]  RVS [NRV] = '{5'b01000, 5'b01000, 5'b00001, 5'd0, 5'b00001, 5'd0};   // judged after the flush
    task automatic race_state(input int v, input bit judged, input string what);
        lx(KB_IN_HEAD, judged && v < 2 ? RVD[v] : 32'd0, what);
        lx(KB_BATCHES, judged && v == 3 ? 32'h0001_0000 : 32'd0, what);
        lx(KB_OUT_TAIL, 32'd0, what);
        lx(KB_CTRL, judged && v == 5 ? 32'd1 : 32'd0, what);
        sticky(judged ? RVS[v] : 5'd0, what);
    endtask
    int race_n [2] = '{0, 0};
    task automatic race_regs();
        int e0, hits [2];
        for (int v = 0; v < NRV; v++) begin
            e0 = ed_end;
            hits = '{0, 0};
            for (int d = 0; d < 96; d++) begin
                out_batch(10);
                @(negedge clk);
                e_ab_req = !e_ab_req;
                wait_idle();
                while (ea) @(negedge clk);
                repeat (d % 24) @(negedge clk);
                lw(RVA[v], RVD[v]);
                hits[c_fl ? 0 : 1]++;
                flush_over(200);
                race_state(v, !c_fl, $sformatf("flush end, write %0d", v));
                recover(1'b0, "flush end");
            end
            if (hits[0] == 0 || hits[1] == 0 || ed_end == e0) $fatal(1, "flush end, write %0d: coverage %0d %0d %0d", v, hits[0], hits[1], ed_end - e0);
            race_n[0] += ed_end - e0;
            e0 = ed_start;
            for (int d = 0; d < 48; d++) begin
                if (v != 5) out_batch(10);                  // LOOPBACK changes only with both rings empty
                l_wr = 1'b1; l_a = RVA[v]; l_d = RVD[v]; l_s = 4'hF;
                l_req = !l_req;
                repeat (d % 12) @(negedge clk);
                e_ab_req = !e_ab_req;
                while (l_ack != l_req) @(negedge clk);
                if (l_resp != 2'b00) $fatal(1, "flush start: BRESP %b", l_resp);
                wait_idle();
                flush_over(200);
                race_state(v, 1'b0, $sformatf("flush start, write %0d", v));
                recover(1'b1, "flush start");
            end
            if (ed_start == e0) $fatal(1, "flush start, write %0d: no write met it", v);
            race_n[1] += ed_start - e0;
        end
    endtask

    // ------------------------------------------------------------------ main
    int ncase = 0, t0 = 0, nab = 500, nrand = 300;
    task automatic done(input string name, input string note);
        ncase++;
        $display("CASE %-14s ok  %8d cycles  %s", name, cyc - t0, note);
        t0 = cyc;
    endtask

    initial begin : p_main
        int k, x, lat, rt_w, rt_s, rt_r;
        int hit [2];
        if ($value$plusargs("nab=%d", nab)) begin end
        if ($value$plusargs("nrand=%d", nrand)) begin end
        repeat (10) @(negedge clk);
        rst_n = 1'b1;
        repeat (5) @(negedge clk);
        new_epoch(PTR0);

        // ---- ptr_wrap: 20,000 beats each way across 2^32
        lx(KB_IN_HEAD, PTR0, "ptr_wrap");
        lx(KB_OUT_TAIL, PTR0, "ptr_wrap");
        for (int i = 0; i < 5; i++) add_batch(4000, 4000);
        fill(0, 4096);                                      // IN_WR past the wrap, doorbells still before it: no lag
        bfm.h2c(iaddr(0), 4096 * 32);
        fill(4096, 904);
        bfm.h2c(iaddr(4096), 904 * 32);
        lx(KB_IN_WR, 32'd904, "ptr_wrap");
        lw(KB_IN_HEAD, PTR0 + 32'd1000);
        lw(KB_IN_HEAD, 32'd0);
        lw(KB_IN_HEAD, 32'd904);
        hh = 5000;
        sticky(5'd0, "ptr_wrap");
        traffic(4096);
        quiet("ptr_wrap");
        if (base + 32'(it) >= PTR0) $fatal(1, "ptr_wrap: no wrap");
        done("ptr_wrap", "20000 beats each way, PTR_INIT FFFFF000");
        recover(1'b0, "ptr_wrap");

        // ---- random
        for (int i = 0; i < nrand; i++) add_batch(rnd(1, 5000), rnd(1, 5000));
        e_istall = 50; e_ostall = 50;
        traffic(8192);
        quiet("random");
        done("random", $sformatf("%0d batches, %0d beats in, %0d out", nbt, it, ot));
        recover(1'b0, "random");
        e_istall = 100; e_ostall = 100;

        // ---- out_full: both rings full, the slave answers
        add_batch(INB, 40000);
        for (int i = 0; i < 4; i++) put(16384);
        go_batch();
        k = 0;
        while (i_tready) begin @(negedge clk); k++; if (k > 100000) $fatal(1, "out_full: i_tready stays 1"); end
        repeat (4) @(negedge clk);                          // the last beats reach the RAM
        lx(KB_OUT_HEAD, 32'd32768, "out_full");
        lx(KB_IN_TAIL, 32'd0, "out_full");
        bfm.stall = 0;
        bfm.max_out = 1;
        bfm.first_r_max = 0;
        bfm.b_max = 0;
        for (int i = 0; i < 20; i++) begin
            bfm.c2h(oaddr(i * 100), 128 * 32);
            for (int j = 0; j < 128; j++) if (bfm.c2h_buf[j] != dout(epoch, i * 100 + j)) $fatal(1, "out_full: read wrong");
        end
        sticky(5'd0, "out_full");
        fill(500, 64);
        bfm.h2c(iaddr(500), 64 * 32);                       // the same beats again: the ring content does not change
        repeat (500) @(negedge clk);
        if (i_tready) $fatal(1, "out_full: i_tready rose");
        repeat (4) @(negedge clk);                          // the last beats reach the RAM
        lx(KB_OUT_HEAD, 32'd32768, "out_full");
        lat = bfm.first_r_max;
        if (lat < 1 || lat > 64 || bfm.b_max < 1 || bfm.b_max > 64) $fatal(1, "out_full: first beat %0d, B %0d cycles", lat, bfm.b_max);
        x = bfm.b_max;
        bfm.stall = 200;
        bfm.max_out = 8;
        // now the host drains and the batch count arrives: everything exact
        traffic(8192);
        lx(KB_OUT_TAIL, 32'd40000, "out_full");
        lx(KB_IN_TAIL, 32'd65536, "out_full");
        sticky(5'd0, "out_full");
        bfm.c2h_err = 0;
        bfm.first_r_max = 0;
        bfm.max_out = 1;
        bfm.c2h(22'd0, 32 * 32);                            // a read of the input ring is answered as fast
        bfm.max_out = 8;
        if (bfm.c2h_err != 32 || bfm.first_r_max > 64) $fatal(1, "out_full: input-ring read");
        done("out_full", $sformatf("first R beat <= %0d cycles, B <= %0d", lat, x));
        recover(1'b0, "out_full");

        // ---- count_late: beats wait for a batch count
        for (int r = 0; r < 2; r++) begin                   // to the engine, then in loopback
            if (r == 1) begin
                lw(KB_CTRL, 32'd1);
                lbmode = 1;
            end
            add_batch(40, r == 1 ? 40 : 7);
            add_batch(60, r == 1 ? 60 : 9);
            put(100);
            for (int i = 0; i < 500; i++) begin
                @(negedge clk);
                if (o_tvalid || dut.in_rd != dut.in_tail) $fatal(1, "count_late: a beat moved without a count");
            end
            lx(KB_IN_TAIL, 32'd0, "count_late");
            lx(KB_STATUS, 32'h0000_0008, "count_late");
            lw(KB_BATCH_BEATS, 32'd40);
            pb = 1;
            if (r == 0) go_batch();
            repeat (400) @(negedge clk);
            lx(KB_IN_TAIL, 32'd40, "count_late");           // exactly the count, then it waits again
            lx(KB_BATCHES, 32'd1, "count_late");
            lx(KB_OUT_HEAD, r == 1 ? 32'd40 : 32'd7, "count_late");
            traffic(100);
            quiet("count_late");
            recover(1'b0, "count_late");
        end
        done("count_late", "500 cycles without a count, streams and loopback");

        // ---- abort_full: ABORT with a full output ring
        for (int i = 0; i < 4; i++) begin
            add_batch(20, 33500);
            stopread = 1;
            ab_cnt = 45000;
            traffic(100);
            if (!dut.flushing) begin
                k = 0;
                while (!dut.flushing) begin @(negedge clk); k++; if (k > 10) $fatal(1, "abort_full: no flush"); end
            end
            if (dut.used != 16'd32768) $fatal(1, "abort_full: the ring was not full (%0d)", dut.used);
            recover(1'b1, "abort_full");
            small_exact("abort_full");
        end
        done("abort_full", "4 aborts with 32768 beats unread");
        recover(1'b0, "abort_full");

        // ---- abort_random
        cov_h2c = 0; cov_full = 0; cov_hold = 0; cov_idle = 0; cov_run = 0; cov_c2h = 0;
        for (int i = 0; i < nab; i++) begin
            x = rnd(0, 99);
            bfm.stall = rnd(0, 1) == 1 ? 200 : 20;
            if (rnd(0, 3) == 0) begin                       // long response stalls, many short bursts, a long ABORT
                bfm.max_out = 32;
                bfm.max_len = rnd(2, 32);
                bfm.b_hold  = rnd(50, 300);
                bfm.r_hold  = rnd(50, 300);
                e_abhold    = rnd(0, 1500);
            end
            if (x < 8) begin                                // the output ring full, or nearly
                stopread = 1;
                e_ostall = 0;
                if (rnd(0, 1) == 1) begin
                    add_batch(rnd(1, 3000), 34000);
                    ab_cnt = rnd(32000, 35500);
                end else begin                              // ring + 2 per slice + 1: the tlast beat is the held one
                    add_batch(rnd(1, 3000), OUTB + 2 * SL + 1);
                    ab_cnt = rnd(34000, 35500);
                end
            end else begin
                if (x < 35) e_istall = 1000;                // the engine takes nothing
                if (x > 60) e_istall = 0;
                if (x > 85) stopread = 1;
                for (int j = rnd(1, 4); j > 0; j--) add_batch(rnd(1, 2500), rnd(1, 2500));
                ab_cnt = x == 99 ? rnd(1, 40) : rnd(1, 5000);
            end
            traffic(2048);
            k = 0;
            while (!ab_fired) begin @(negedge clk); k++; if (k > 60000) $fatal(1, "abort_random: ABORT not fired"); end
            e_istall = 100;
            e_ostall = 100;
            recover(1'b1, "abort_random");
            plain_bus();
            small_exact("abort_random");
        end
        bfm.stall = 200;
        $display("ABORT coverage: h2c in progress %0d, c2h %0d, ring full %0d, o_t beat held %0d, batch running %0d, idle %0d; closing beats %0d, held tlast %0d; eng_aborting 0..4 cycles late %0d %0d %0d %0d %0d",
                 cov_h2c, cov_c2h, cov_full, cov_hold, cov_run, cov_idle, n_close, n_heldlast,
                 n_tap[0], n_tap[1], n_tap[2], n_tap[3], n_tap[4]);
        if (nab >= 200 && (cov_h2c == 0 || cov_c2h == 0 || cov_full == 0 || cov_hold == 0 || cov_idle == 0 || cov_run == 0
                           || n_tap[0] == 0 || n_tap[1] == 0 || n_tap[2] == 0 || n_tap[3] == 0 || n_tap[4] == 0))
            $fatal(1, "COVERAGE: abort_random: a count is 0");
        done("abort_random", $sformatf("%0d aborts, FLUSHING falls <= %0d cycles after eng_aborting", nab, fl_max));
        recover(1'b0, "abort_random");

        // ---- errors
        errors_case();
        done("errors", $sformatf("%0d refusals, one sticky bit each", n_err));

        // ---- wr_lag
        bfm.early_return = 1'b1;
        fill(0, 1024);
        bfm.h2c(iaddr(0), 1024 * 32);
        if (!h2c_busy) $fatal(1, "wr_lag: the transfer was already complete");
        lw(KB_IN_HEAD, 32'd1024);
        sticky(5'b01000, "wr_lag");
        lx(KB_IN_HEAD, 32'd1024, "wr_lag");                 // flagged, not refused
        bfm.early_return = 1'b0;
        bfm.h2c_wait();
        sticky(5'b01000, "wr_lag");
        recover(1'b0, "wr_lag");
        put(1024);
        sticky(5'd0, "wr_lag");                             // head = IN_WR is in order
        lw(KB_IN_HEAD, 32'd1025);                           // one beat ahead is not
        sticky(5'b01000, "wr_lag");
        recover(1'b0, "wr_lag");
        put(100);                                           // the known limit (§13.2): beats written twice hide a lag
        bfm.h2c(iaddr(0), 100 * 32);
        lw(KB_IN_HEAD, 32'd150);                            // 50 beats that were never written
        sticky(5'd0, "wr_lag, rewritten");
        lx(KB_IN_WR, 32'd200, "wr_lag, rewritten");         // IN_WR != IN_HEAD is what shows it
        recover(1'b0, "wr_lag");
        done("wr_lag", "early return flagged, exact doorbell not, one beat ahead flagged; a lag behind rewritten beats is not");

        // ---- loopback: 1 MiB through both rings, then more than the output ring
        lw(KB_CTRL, 32'd1);
        lbmode = 1;
        add_batch(32768, 32768);
        traffic(16384);
        quiet("loopback");
        for (int i = 0; i < 4; i++) add_batch(rnd(1, 20000), 0);
        ot = it;
        traffic(16384);
        quiet("loopback");
        lw(KB_CTRL, 32'd0);
        lx(KB_CTRL, 32'd0, "loopback");
        lbmode = 0;
        x = it - 32768;
        recover(1'b0, "loopback");
        // rate: 1 beat per cycle through each path, no stalls (30,000 beats, 1 % + 100 cycles allowed)
        bfm.stall = 0;
        bfm.whole = 1'b1;
        lw(KB_CTRL, 32'd1);
        lbmode = 1;
        add_batch(30000, 30000);
        fill(0, 30000);
        k = cyc;
        bfm.h2c(iaddr(0), 30000 * 32);
        rt_w = cyc - k;
        lw(KB_IN_HEAD, 32'd30000);
        hh = 30000;
        k = cyc;
        lw(KB_BATCH_BEATS, 32'd30000);
        pb = 1;
        while (dut.out_head != 32'd30000) begin @(negedge clk); if (cyc - k > 40000) $fatal(1, "loopback: rate"); end
        rt_s = cyc - k;
        k = cyc;
        bfm.c2h(oaddr(0), 30000 * 32);
        rt_r = cyc - k;
        tn = 30000;
        check_out();
        if (rt_w > 30400 || rt_s > 30400 || rt_r > 30400) $fatal(1, "loopback: %0d / %0d / %0d cycles", rt_w, rt_s, rt_r);
        bfm.stall = 200;
        bfm.whole = 1'b0;
        done("loopback", $sformatf("1 MiB, then %0d beats in 4 batches; 30000 beats: write %0d, stream %0d, read %0d cycles",
                                   x, rt_w, rt_s, rt_r));
        recover(1'b0, "loopback");

        // ---- abort_loopback
        for (int i = 0; i < 4; i++) begin
            lw(KB_CTRL, 32'd1);
            lbmode = 1;
            add_batch(40000, 40000);
            stopread = i[0];
            ab_cnt = i[0] ? 90000 : rnd(500, 20000);
            traffic(16384);
            k = 0;
            while (!ab_fired) begin @(negedge clk); k++; if (k > 100000) $fatal(1, "abort_loopback: not fired"); end
            recover(1'b1, "abort_loopback");                // checks KB_CTRL = 0
            small_exact("abort_loopback");
            recover(1'b0, "abort_loopback");                // loopback data checks need equal input and output indexes
        end
        done("abort_loopback", "4 aborts, 2 with the output ring full; LOOPBACK 0 after each");

        // ---- flush_race: a doorbell around the end of a flush is dropped whole or judged whole against the zeroed
        // pointers (then IN_HEAD 10 is ahead of IN_WR 0: WR_LAG), never judged before and applied after
        hit = '{0, 0};
        for (int d = 0; d < 48; d++) begin
            put(10);
            @(negedge clk);
            e_ab_req = !e_ab_req;
            wait_idle();
            while (ea) @(negedge clk);                      // at most 4 cycles after BUSY
            repeat (d) @(negedge clk);
            lw(KB_IN_HEAD, 32'd10);
            repeat (60) @(negedge clk);
            lr(KB_IN_HEAD);
            x = int'(l_q);
            if (x != 0 && x != 10) $fatal(1, "flush_race: IN_HEAD %0d", x);
            hit[x / 10]++;
            sticky(x == 10 ? 5'b01000 : 5'd0, "flush_race");
            recover(1'b0, "flush_race");
        end
        if (hit[0] == 0 || hit[1] == 0) $fatal(1, "flush_race: only one side of the end was hit");
        race_regs();
        done("flush_race", $sformatf("48 delays: %0d dropped, %0d judged after the flush; 6 writes to 4 registers x 144: %0d across an end, %0d across a start",
                                     hit[0], hit[1], race_n[0], race_n[1]));

        // ---- tlast_order: DONE while the tlast beat waits in the slices behind a full ring
        add_batch(10, 32768 + 5);
        lw(KB_BATCH_BEATS, 32'd10);
        pb = 1;
        put(10);
        go_batch();
        k = 0;
        while (!e_done) begin @(negedge clk); k++; if (k > 100000) $fatal(1, "tlast_order: no DONE"); end
        repeat (100) @(negedge clk);
        lx(KB_TLASTS, 32'd0, "tlast_order");
        lx(KB_LAST_HEAD, 32'd0, "tlast_order");             // = OUT_TAIL: LAST_HEAD alone would call it complete
        lx(KB_OUT_HEAD, 32'd32768, "tlast_order");
        traffic(4096);
        quiet("tlast_order");
        for (int i = 0; i < 100; i++) begin                 // short batches: TLASTS polled, then LAST_HEAD at once
            add_batch(1, rnd(1, 3));
            lw(KB_BATCH_BEATS, 32'd1);
            pb++;
            put(1);
            go_batch();
            wait_tlasts(nbt);
            lx(KB_LAST_HEAD, 32'(ot), "tlast_order");
            lx(KB_LAST_INFO, 32'(tl_bytes[nbt - 1]), "tlast_order");
            traffic(16);
        end
        quiet("tlast_order");
        done("tlast_order", "DONE before the beat is in the ring; 100 polled batches");
        recover(1'b0, "tlast_order");

        // ---- credits
        credits_case();
        done("credits", $sformatf("8 B, 16 R, 16 stream beats exactly; in traffic at the limit for %0d / %0d / %0d cycles", lim_b, lim_r, lim_s));
        recover(1'b0, "credits");

        // ---- flush_traffic
        fl_w = 0; fl_r = 0; fl_limb = 0; fl_limr = 0;
        flush_traffic_case();
        done("flush_traffic", $sformatf("16 flushes: %0d W and %0d R beats in them, at the B / R limit for %0d / %0d cycles",
                                        fl_w, fl_r, fl_limb, fl_limr));

        repeat (100) @(negedge clk);
        $display("PASS tb_km_buf %0d cases, %0d aborts, %0d flushes, %0d cycles", ncase, nab, n_flush, cyc);
        $finish;
    end
endmodule

`default_nettype wire
