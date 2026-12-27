// SPDX-License-Identifier: Apache-2.0
// tb_net_batch (kmer Gate 2 Task 12b): a synthesised netlist of the core (module `NET, default bd_kmer_0_0), or with -DUSE_RTL the RTL, on whole batches.
// Ports only, so that it runs on any netlist, in xsim (AMD's unisims) and in Verilator (prims_vl.v). It judges nothing but the bus rules: it
// writes the records and the counters to files, and batch.py judge compares them with the model's.
//   +dir=<batch.py prep's output>  +out=<directory>  [+lat=73] [+bp=<per mille of cycles the output is not ready>] [+gap=<per mille of
//   input bubbles>] [+ooo=1 answers out of order] [+rgap=<per mille>] [+arjit=<per mille ARREADY low>] [+seed=n]
//   regs.txt "<addr> <data>" (AXI-Lite writes in order), batches.txt "<n_frags> <trace> <beats> <last keep>", beats.hex (one 256-bit beat a line)
// The table is served by km_table_dpi.cc: the whole hash.k2d of the index, so also a wrong address gets the bytes the card's DDR4 would give.
// The clock is 4 ns; everything is driven and sampled at the falling edge. The DUT's inputs are the q_ registers, written by non-blocking
// assignments in one place (step): Verilator 5.020 does not re-evaluate logic behind an input that a process wrote with a blocking assignment
// after `@(negedge clk)` (seen on the RTL: an AND of x_rvalid stayed old until the next rising edge, README.md).
`timescale 1ns/1ps
`default_nettype none
`ifndef NET
`define NET bd_kmer_0_0
`endif
module tb_net_batch;
    import "DPI-C" function int  km_tab_open(input string meta);
    import "DPI-C" function int  km_tab_line(input int ch, input int unsigned line, output bit [511:0] d);
    logic clk = 1'b0, rst_n = 1'b0;
    initial begin
        #200;                                                     // the unisims' global reset lasts 100 ns
        forever #2 clk = ~clk;
    end
    logic [15:0] awaddr = '0, araddr = '0;
    logic        awvalid = 1'b0, wvalid = 1'b0, arvalid = 1'b0;
    logic [31:0] wdata = '0;
    wire         awready, wready, bvalid, arready, rvalid, eng_aborting;
    wire  [1:0]  bresp, rresp;
    wire  [31:0] rdata;
    logic [255:0] sd = '0;
    logic [31:0]  sk = '0;
    logic         sl = 1'b0, sv = 1'b0, mr = 1'b0;
    wire          sr, ml, mv;
    wire  [255:0] md;
    wire  [31:0]  mk;
    wire  [3:0][33:0]  aa;
    wire  [3:0][7:0]   al;
    wire  [3:0][2:0]   as;
    wire  [3:0][5:0]   ai;
    wire  [3:0]        av, rr;
    logic [3:0]        ar = '0, rv = '0;
    logic [3:0][5:0]   ri = '0;
    logic [3:0][511:0] rd = '0;
    logic [15:0]  q_awaddr = '0, q_araddr = '0;
    logic         q_awvalid = 1'b0, q_wvalid = 1'b0, q_arvalid = 1'b0, q_sl = 1'b0, q_sv = 1'b0, q_mr = 1'b0;
    logic [31:0]  q_wdata = '0, q_sk = '0;
    logic [255:0] q_sd = '0;
    logic [3:0]        q_ar = '0, q_rv = '0;
    logic [3:0][5:0]   q_ri = '0;
    logic [3:0][511:0] q_rd = '0;
`ifdef USE_RTL
    km_top_ipi
`else
    `NET
`endif
    u_dut (.aclk(clk), .aresetn(rst_n), .calib_in(4'hF), .eng_aborting,
        .s_axil_awaddr(q_awaddr), .s_axil_awvalid(q_awvalid), .s_axil_awready(awready), .s_axil_wdata(q_wdata), .s_axil_wstrb(4'hF),
        .s_axil_wvalid(q_wvalid), .s_axil_wready(wready), .s_axil_bresp(bresp), .s_axil_bvalid(bvalid), .s_axil_bready(1'b1),
        .s_axil_araddr(q_araddr), .s_axil_arvalid(q_arvalid), .s_axil_arready(arready), .s_axil_rdata(rdata), .s_axil_rresp(rresp),
        .s_axil_rvalid(rvalid), .s_axil_rready(1'b1),
        .s_axis_tdata(q_sd), .s_axis_tkeep(q_sk), .s_axis_tlast(q_sl), .s_axis_tvalid(q_sv), .s_axis_tready(sr),
        .m_axis_tdata(md), .m_axis_tkeep(mk), .m_axis_tlast(ml), .m_axis_tvalid(mv), .m_axis_tready(q_mr),
`define KM_M(C) .m``C``_araddr(aa[C]), .m``C``_arlen(al[C]), .m``C``_arsize(as[C]), .m``C``_arid(ai[C]), .m``C``_arvalid(av[C]), .m``C``_arready(q_ar[C]), \
        .m``C``_rid(q_ri[C]), .m``C``_rdata(q_rd[C]), .m``C``_rresp(2'b00), .m``C``_rlast(1'b1), .m``C``_rvalid(q_rv[C]), .m``C``_rready(rr[C])
        `KM_M(0), `KM_M(1), `KM_M(2), `KM_M(3));

    int lat = 73, bp = 0, gap = 0, ooo = 0, rgap = 0, arjit = 0;
    int unsigned prng = 32'h1;
    string dir, outd;
    longint cyc = 0;
    int fd_rec, fd_ar, fd_cnt;
    function automatic int unsigned rnd();
        prng = prng ^ (prng << 13); prng = prng ^ (prng >> 17); prng = prng ^ (prng << 5);
        return prng;
    endfunction
    function automatic bit pm(input int p);
        return p != 0 && int'(rnd() % 1000) < p;
    endfunction

    // ---------------------------------------------------------------------------------------- the memories (all in one process)
    longint q_t [4][64];                          // per channel and ID: when the answer is due (one read an ID at most, as km_probe has it)
    int unsigned q_l [4][64];
    bit     q_b [4][64];
    longint q_n [4][64];
    longint seq = 0;
    int     x_cnt = 0;
    task automatic mem_step();                     // called at the falling edge: the handshakes of the coming rising edge are settled after #1
        for (int c = 0; c < 4; c++) begin
            int best;
            best = -1;
            for (int i = 0; i < 64; i++) if (q_b[c][i] && q_t[c][i] <= cyc && (best < 0 || q_n[c][i] < q_n[c][best])) best = i;
            if (ooo != 0 && best >= 0) for (int k = 0; k < 4; k++) begin
                int i;
                i = int'(rnd() % 64);
                if (q_b[c][i] && q_t[c][i] <= cyc) best = i;
            end
            if (!rv[c] && best >= 0 && !pm(rgap)) begin
                bit [511:0] d;
                if (km_tab_line(c, q_l[c][best], d) != 0) $display("TAB OUTSIDE ch %0d line %0d", c, q_l[c][best]);
                rv[c] = 1'b1;
                ri[c] = 6'(best);
                rd[c] = d;
                q_b[c][best] = 1'b0;
            end
            ar[c] = !pm(arjit);
        end
    endtask
    bit [3:0] h_r = '0;
    task automatic mem_sample();
        for (int c = 0; c < 4; c++) begin
            h_r[c] = rv[c] && rr[c];
            if (av[c] === 1'bx || (rst_n && rr[c] === 1'bx)) begin x_cnt++; if (x_cnt < 20) $display("X on channel %0d at %0d", c, cyc); end
            if (av[c] && ar[c]) begin
                if (q_b[c][ai[c]] || (rv[c] && ri[c] == ai[c] && !h_r[c])) $fatal(1, "tb_net_batch: ch %0d: a second read of ID %0d", c, ai[c]);
                if (al[c] != 0 || as[c] != 3'd6 || aa[c][5:0] != 0 || aa[c][33:32] != 2'(c)) $fatal(1, "tb_net_batch: ch %0d: address %h len %0d size %0d", c, aa[c], al[c], as[c]);
                q_b[c][ai[c]] = 1'b1;
                q_l[c][ai[c]] = 32'(aa[c][31:6]);
                q_t[c][ai[c]] = cyc + 64'(lat);
                q_n[c][ai[c]] = seq;
                seq++;
                $fdisplay(fd_ar, "%0d %0d %0d", cyc, c, aa[c][31:6]);
            end
        end
    endtask

    // ---------------------------------------------------------------------------------------- one clock cycle: drive, settle, sample
    logic [255:0] in_d [$];
    int  in_i = 0, in_n = 0;
    logic [31:0] in_lastk = '1;
    bit  h_s = 1'b0, got_last = 1'b0;
    longint out_beats = 0;
    bit  hold_v = 1'b0;
    logic [288:0] hold_d = '0;
    task automatic step();
        @(negedge clk);
        cyc++;
        for (int c = 0; c < 4; c++) if (h_r[c]) rv[c] = 1'b0;
        if (h_s) in_i++;
        if (!sv || h_s) begin
            sv = in_i < in_n && !pm(gap);
            if (sv) begin sd = in_d[in_i]; sl = in_i == in_n - 1; sk = sl ? in_lastk : '1; end
        end
        mr = !pm(bp);
        mem_step();
        q_awaddr <= awaddr; q_araddr <= araddr; q_awvalid <= awvalid; q_wvalid <= wvalid; q_arvalid <= arvalid; q_wdata <= wdata;
        q_sd <= sd; q_sk <= sk; q_sl <= sl; q_sv <= sv; q_mr <= mr;
        q_ar <= ar; q_rv <= rv; q_ri <= ri; q_rd <= rd;
        #1;
        mem_sample();
        h_s = sv && sr;
        if (rst_n && (mv === 1'bx || sr === 1'bx)) begin x_cnt++; if (x_cnt < 20) $display("X on a stream at %0d", cyc); end
        if (hold_v && !(mv && {ml, mk, md} === hold_d)) $fatal(1, "tb_net_batch: an offered output beat changed");
        hold_v = mv && !mr;
        hold_d = {ml, mk, md};
        if (mv && mr) begin
            for (int w = 0; w < 4; w++) if (mk[8*w]) $fdisplay(fd_rec, "%h", md[64*w +: 64]);
            if (ml) begin $fdisplay(fd_rec, "LAST"); got_last = 1'b1; end
            out_beats++;
        end
    endtask
    task automatic wr(input logic [15:0] a, input logic [31:0] d);
        bit aw, w;
        aw = 1'b0; w = 1'b0;
        awaddr = a; wdata = d;
        for (int k = 0; ; k++) begin
            awvalid = !aw; wvalid = !w;
            step();
            if (awvalid && awready) aw = 1'b1;
            if (wvalid && wready) w = 1'b1;
            if (bvalid) break;
            if (k > 100) $fatal(1, "tb_net_batch: no write response");
        end
        if (bresp != 0) $fatal(1, "tb_net_batch: BRESP %0d", bresp);
        awvalid = 1'b0; wvalid = 1'b0;
        step();
    endtask
    task automatic rdr(input logic [15:0] a, output logic [31:0] d);
        bit done;
        done = 1'b0;
        araddr = a;
        for (int k = 0; ; k++) begin
            arvalid = !done;
            step();
            if (arvalid && arready) done = 1'b1;
            if (rvalid) break;
            if (k > 100) $fatal(1, "tb_net_batch: no read data");
        end
        d = rdata;
        arvalid = 1'b0;
        step();
    endtask

    initial begin : p_main
        int fd, fb, r, n, tr, nb, sd0;
        int nreg;
        logic [31:0] a, d, d1, keep;
        logic [255:0] beat;
        longint t_go;
        if (!$value$plusargs("dir=%s", dir) || !$value$plusargs("out=%s", outd)) $fatal(1, "tb_net_batch: +dir and +out");
        void'($value$plusargs("lat=%d", lat)); void'($value$plusargs("bp=%d", bp)); void'($value$plusargs("gap=%d", gap));
        void'($value$plusargs("ooo=%d", ooo)); void'($value$plusargs("rgap=%d", rgap)); void'($value$plusargs("arjit=%d", arjit));
        sd0 = 1;
        void'($value$plusargs("seed=%d", sd0));
        prng = 32'(sd0) * 32'h9E37_79B9 + 32'h1;
        if (km_tab_open({dir, "/table.txt"}) != 0) $fatal(1, "tb_net_batch: table");
        fd_rec = $fopen({outd, "/records.txt"}, "w"); fd_ar = $fopen({outd, "/ar.txt"}, "w"); fd_cnt = $fopen({outd, "/counters.txt"}, "w");
        repeat (20) step();
        rst_n <= 1'b1;
        repeat (40) step();
        rdr(16'h0000, d); rdr(16'h0004, d1);
        $display("MAGIC %h VERSION %h", d, d1);
        fd = $fopen({dir, "/regs.txt"}, "r");
        if (fd == 0) $fatal(1, "tb_net_batch: regs.txt");
        nreg = 0;
        while ($fscanf(fd, "%h %h\n", a, d) == 2) begin wr(a[15:0], d); nreg++; end
        $fclose(fd);
        $display("%0d registers written, cycle %0d", nreg, cyc);
        fd = $fopen({dir, "/batches.txt"}, "r");
        fb = $fopen({dir, "/beats.hex"}, "r");
        if (fd == 0 || fb == 0) $fatal(1, "tb_net_batch: batches.txt, beats.hex");
        n = 0;
        while ($fscanf(fd, "%d %d %d %h\n", r, tr, nb, keep) == 4) begin
            wr(16'h0100, 32'(r)); wr(16'h0104, 32'(tr)); wr(16'h0020, 32'd1);
            in_d.delete();
            for (int i = 0; i < nb; i++) begin
                if ($fscanf(fb, "%h\n", beat) != 1) $fatal(1, "tb_net_batch: beats.hex ends early");
                in_d.push_back(beat);
            end
            in_lastk = keep; got_last = 1'b0; t_go = cyc; h_s = 1'b0; in_i = 0; in_n = nb;
            while (!got_last) begin
                step();
                if (cyc - t_go > 64'd400000) $fatal(1, "tb_net_batch: batch %0d: no tlast in 400,000 cycles (%0d of %0d beats in, %0d out)", n, in_i, in_n, out_beats);
            end
            repeat (30) step();
            $fwrite(fd_cnt, "BATCH %0d", n);
            for (int i = 0; i < 56; i++) begin rdr(16'h0300 + 16'(4 * i), d); $fwrite(fd_cnt, " %h", d); end      // ENG_CYC .. PROBE_HWM, AR_STALL, INFLIGHT
            rdr(16'h0200, d);
            $fdisplay(fd_cnt, " %h", d);
            $display("batch %0d: %0d fragments, trace %0d, %0d cycles, STATUS %h", n, r, tr, cyc - t_go, d);
            n++;
        end
        $fclose(fd_rec); $fclose(fd_ar); $fclose(fd_cnt);
        $display("DONE tb_net_batch %0d batches, %0d cycles, %0d X", n, cyc, x_cnt);
        $finish;
    end
endmodule
`default_nettype wire
