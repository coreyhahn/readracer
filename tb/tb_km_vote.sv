// SPDX-License-Identifier: Apache-2.0
// tb_km_vote: km_vote x 2 on one km_parent_ram (engine 0 on read port A, engine 1 on port B). docs/rtl.md §7, §9.2.
// Inputs from ref/gen_vote_tests.py in +dir=<tb/gen/vote>: phases.txt lists the phases; each phase loads its parent
// array through the write port (p<idx>.par), sets NODE_COUNT and MIN_HIT_GROUPS, clears the sticky errors, then sends
// its requests (p<idx>.req; request i to engine i % 2) and checks every response (lane, CALL bits [127:32]) in order
// per engine, the sticky taxon_err / depth_err (set by the time an erroring request's response appears; at the end
// of the phase exactly the OR of what the phase's requests expect), that no request takes more than BUDGET cycles
// (Review Focus 4: no hang), and the number of rows read against phases.txt.
// Mode 0 (measure): requests back to back, out_ready 1; the cycles per request are logged: c = (edge the response is
// registered) - (edge the request is accepted) + 1 = the accept-to-accept interval of a busy engine (sim).
// Mode 1 (stress): random input gaps and random out_ready.
// Drive and sample at negedge only (the lab's working rules, Verilator --timing).
`default_nettype none

module tb_km_vote #(
    parameter int P = 4                          // parent-RAM read latency of the DUTs (km_parent_ram needs >= 4)
);
    import km_pkg::*;

    localparam int NE     = 2;
    localparam int BUDGET = 1000;
    localparam int HB     = 128;               // histogram bins 0 .. HB-1 (the last also counts above)
    localparam int NCAT   = 12;                // D 0..8, 9 overflow, 10 TAXON_ERR / DEPTH_ERR, 11 MALFORMED / OVERSIZE

    typedef struct packed {
        vote_req_t          req;
        logic [LANE_W-1:0]  lane;
        call_body_t         exp;
        logic [1:0]         eerr;              // {depth_err, taxon_err}
    } tv_t;

    logic clk = 1'b0;
    initial forever #2 clk = ~clk;
    logic rst_n;
    int   cyc = 0;                             // posedges so far
    always @(posedge clk) cyc <= cyc + 1;

    // ---------------------------------------------------------------------------------------------- DUT
    logic                  wr_en;
    logic [NODE_BITS-1:0]  wr_addr, wr_data;
    logic [NE-1:0]         pr_en;
    logic [NODE_BITS-1:0]  pr_addr [NE];
    logic [NODE_BITS-1:0]  pr_data [NE];
    logic [NE-1:0]         in_valid, in_ready, out_valid, out_ready, taxon_err, depth_err;
    vote_req_t             in_req [NE];
    logic [LANE_W-1:0]     in_lane [NE];
    call_body_t            out_call [NE];
    logic [LANE_W-1:0]     out_lane [NE];
    logic [CNT_W-1:0]      mhg;
    logic [NODE_BITS:0]    node_count;
    logic                  err_clr;

    km_parent_ram #(.P(P)) u_ram (
        .clk, .wr_en, .wr_addr, .wr_data,
        .rd_en_a(pr_en[0]), .rd_addr_a(pr_addr[0]), .rd_data_a(pr_data[0]),
        .rd_en_b(pr_en[1]), .rd_addr_b(pr_addr[1]), .rd_data_b(pr_data[1]));

    for (genvar e = 0; e < NE; e++) begin : g_eng
        km_vote #(.P(P)) u_vote (
            .clk, .rst_n,
            .in_valid(in_valid[e]), .in_ready(in_ready[e]), .in_req(in_req[e]), .in_lane(in_lane[e]),
            .out_valid(out_valid[e]), .out_ready(out_ready[e]), .out_call(out_call[e]), .out_lane(out_lane[e]),
            .min_hit_groups(mhg), .node_count, .err_clr,
            .taxon_err(taxon_err[e]), .depth_err(depth_err[e]),
            .pr_en(pr_en[e]), .pr_addr(pr_addr[e]), .pr_data(pr_data[e]));
    end

    // ------------------------------------------------------------------------------------------ the run
    tv_t     tv [];
    int      acc [];                           // accept edge of each request
    longint  hist [3][HB];                     // groups: 0 all measured, 1 random, 2 real set
    longint  gsum [3], gn [3], gmax [3];
    longint  csum [NCAT], cn [NCAT], cmax [NCAT];

    function automatic logic [3:0] cat_of(input logic malf, input logic ovf, input logic [D_W-1:0] d,
                                          input logic [1:0] eerr);
        if (malf) return 4'd11;
        if (eerr != 2'b00) return 4'd10;
        if (ovf) return 4'd9;
        return d;
    endfunction

    initial begin
        string       dir, name, fn;
        int          pfd, fd, r, idx, mode, grp, npar, nreq, nph, ntot, seed, vec_cases, nvec;
        logic [31:0] ncnt, mh, a, b;
        logic [31:0] f [27];
        int          nin [NE], nout [NE], done, t0, k, c;
        logic [3:0]  ci;
        logic [NE-1:0] in_fire, out_fire, seen;
        logic [1:0]  eor [NE];
        longint      psum, pn, pmax;
        tv_t         t;
        vote_req_t   q;

        if (!$value$plusargs("dir=%s", dir)) $fatal(1, "tb_km_vote: +dir=<gen_vote output> missing");
        $display("tb_km_vote: parent-RAM latency P %0d", P);
        if (!$value$plusargs("seed=%d", seed)) seed = 1;
        if (!$value$plusargs("vec_cases=%d", vec_cases)) $fatal(1, "tb_km_vote: +vec_cases=<n> missing");
        void'($urandom(seed));
        for (int g = 0; g < 3; g++) begin
            gsum[g] = 0; gn[g] = 0; gmax[g] = 0;
            for (int h = 0; h < HB; h++) hist[g][h] = 0;
        end
        for (int i = 0; i < NCAT; i++) begin csum[i] = 0; cn[i] = 0; cmax[i] = 0; end
        rst_n = 1'b0; wr_en = 1'b0; wr_addr = '0; wr_data = '0; err_clr = 1'b0;
        mhg = '0; node_count = '0; in_valid = '0; out_ready = '0;
        for (int e = 0; e < NE; e++) begin in_req[e] = '0; in_lane[e] = '0; end
        repeat (4) @(negedge clk);
        rst_n = 1'b1;
        @(negedge clk);

        pfd = $fopen({dir, "/phases.txt"}, "r");
        if (pfd == 0) $fatal(1, "tb_km_vote: cannot open %s/phases.txt", dir);
        nph = 0; ntot = 0; nvec = 0;
        forever begin
            r = $fscanf(pfd, "%s %d %h %h %d %d %d %d", name, idx, ncnt, mh, mode, grp, npar, nreq);
            if (r != 8) break;
            // ---- the parent array, through the write port
            fn = $sformatf("%s/p%0d.par", dir, idx);
            fd = $fopen(fn, "r");
            if (fd == 0) $fatal(1, "tb_km_vote: cannot open %s", fn);
            k = 0;
            forever begin
                r = $fscanf(fd, "%h %h", a, b);
                if (r != 2) break;
                if (a >= 32'(1 << NODE_BITS) || b >= 32'(1 << NODE_BITS))
                    $fatal(1, "tb_km_vote: %s: row %0d (%h %h) over NODE_BITS", fn, k, a, b);
                @(negedge clk);
                wr_en = 1'b1; wr_addr = a[NODE_BITS-1:0]; wr_data = b[NODE_BITS-1:0];
                k++;
            end
            $fclose(fd);
            @(negedge clk);
            wr_en = 1'b0;
            if (k != npar) $fatal(1, "tb_km_vote: %s: %0d parent rows, phases.txt says %0d", fn, k, npar);
            // ---- the requests
            fn = $sformatf("%s/p%0d.req", dir, idx);
            fd = $fopen(fn, "r");
            if (fd == 0) $fatal(1, "tb_km_vote: cannot open %s", fn);
            tv = new[nreq];
            acc = new[nreq];
            k = 0;
            forever begin
                r = $fscanf(fd, "%h %h %h %h %h %h %h %h %h %h %h %h %h %h %h %h %h %h %h %h %h %h %h %h %h %h %h",
                            f[0], f[1], f[2], f[3], f[4], f[5], f[6], f[7], f[8], f[9], f[10], f[11], f[12], f[13],
                            f[14], f[15], f[16], f[17], f[18], f[19], f[20], f[21], f[22], f[23], f[24], f[25], f[26]);
                if (r != 27) break;
                if (k >= nreq) $fatal(1, "tb_km_vote: %s: more than %0d requests", fn, nreq);
                q = '0;
                for (int i = 0; i < T_MAX; i++) begin
                    q.tally[i].taxon = f[6 + 2*i];
                    q.tally[i].count = f[7 + 2*i][CNT_W-1:0];
                end
                q.d          = f[1][D_W-1:0];
                q.overflow   = f[2][0];
                q.kmer_count = f[3][CNT_W-1:0];
                q.hit_groups = f[4][CNT_W-1:0];
                q.fl         = f[5][3:0];
                t.req        = q;
                t.lane       = f[0][LANE_W-1:0];
                t.exp        = {f[25][15:0], f[24][CNT_W-1:0], f[23][CNT_W-1:0], f[22]};
                t.eerr       = f[26][1:0];
                tv[k] = t;
                k++;
            end
            $fclose(fd);
            if (k != nreq) $fatal(1, "tb_km_vote: %s: %0d requests read, phases.txt says %0d", fn, k, nreq);

            // ---- configure, clear the sticky errors
            @(negedge clk);
            node_count = ncnt[NODE_BITS:0];
            mhg = mh[CNT_W-1:0];
            err_clr = 1'b1;
            @(negedge clk);
            err_clr = 1'b0;
            if (taxon_err != '0 || depth_err != '0) $fatal(1, "tb_km_vote: %s: sticky errors not cleared", name);

            // ---- run
            for (int e = 0; e < NE; e++) begin nin[e] = e; nout[e] = e; eor[e] = 2'b00; end
            in_fire = '0; out_fire = '0; seen = '0; done = 0; t0 = cyc;
            psum = 0; pn = 0; pmax = 0;
            while (done < nreq) begin
                @(negedge clk);
                if (cyc - t0 > nreq * BUDGET + 1000) $fatal(1, "tb_km_vote: %s: phase hung", name);
                for (int e = 0; e < NE; e++) begin
                    // what fired at the last edge
                    if (in_fire[e]) begin
                        acc[nin[e]] = cyc;
                        nin[e] += NE;
                        in_valid[e] = 1'b0;
                    end
                    if (out_fire[e]) begin
                        nout[e] += NE;
                        done++;
                        seen[e] = 1'b0;
                    end
                    // input
                    if (!in_valid[e] && nin[e] < nreq && (mode == 0 || $urandom_range(3) != 0)) begin
                        in_valid[e] = 1'b1;
                        in_req[e]   = tv[nin[e]].req;
                        in_lane[e]  = tv[nin[e]].lane;
                    end
                    in_fire[e] = in_valid[e] && in_ready[e];
                    // output
                    out_ready[e] = (mode == 0) || ($urandom_range(2) != 0);
                    out_fire[e] = 1'b0;
                    if (out_valid[e]) begin
                        if (nout[e] >= nin[e])
                            $fatal(1, "tb_km_vote: %s: engine %0d response without a request", name, e);
                        t = tv[nout[e]];
                        if (!seen[e]) begin
                            seen[e] = 1'b1;
                            c = cyc - acc[nout[e]] + 1;
                            if (mode == 0) begin
                                psum += longint'(c); pn++; if (longint'(c) > pmax) pmax = longint'(c);
                                for (int g = 0; g < 3; g++) begin
                                    if (g == 0 || g == grp) begin
                                        gsum[g] += longint'(c); gn[g]++; if (longint'(c) > gmax[g]) gmax[g] = longint'(c);
                                        hist[g][(c < HB) ? c : HB - 1]++;
                                    end
                                end
                                if (grp == 1) begin
                                    ci = cat_of(t.req.fl.malformed || t.req.fl.oversize, t.req.overflow, t.req.d, t.eerr);
                                    csum[ci] += longint'(c);
                                    cn[ci]++;
                                    if (longint'(c) > cmax[ci]) cmax[ci] = longint'(c);
                                end
                            end
                        end
                        if (out_ready[e]) begin
                            if (out_lane[e] != t.lane || out_call[e] != t.exp)
                                $fatal(1, "tb_km_vote: %s request %0d (engine %0d): got lane %0d call %h, expected lane %0d call %h (taxon %h kmer %h hg %h flags %h)",
                                       name, nout[e], e, out_lane[e], out_call[e], t.lane, t.exp,
                                       t.exp.taxon, t.exp.kmer_count, t.exp.hit_groups, t.exp.flags);
                            if ((t.eerr[0] && !taxon_err[e]) || (t.eerr[1] && !depth_err[e]))
                                $fatal(1, "tb_km_vote: %s request %0d (engine %0d): sticky error %b not set (taxon_err %b depth_err %b)",
                                       name, nout[e], e, t.eerr, taxon_err[e], depth_err[e]);
                            eor[e] = eor[e] | t.eerr;
                            out_fire[e] = 1'b1;
                        end
                    end
                    // no hang (Review Focus 4)
                    if (nout[e] < nin[e] && cyc - acc[nout[e]] > BUDGET)
                        $fatal(1, "tb_km_vote: %s request %0d (engine %0d) not answered in %0d cycles",
                               name, nout[e], e, BUDGET);
                end
            end
            @(negedge clk);
            in_valid = '0; out_ready = '1;
            repeat (8) @(negedge clk);
            if (out_valid != '0) $fatal(1, "tb_km_vote: %s: response after the last request", name);
            for (int e = 0; e < NE; e++) begin
                if ({depth_err[e], taxon_err[e]} != eor[e])
                    $fatal(1, "tb_km_vote: %s engine %0d: sticky {depth_err, taxon_err} %b%b, expected %b",
                           name, e, depth_err[e], taxon_err[e], eor[e]);
            end
            if (mode == 0)
                $display("PHASE %s requests %0d parents %0d node_count %0d mhg %0d: cycles mean %0.3f max %0d, sticky e0 %b e1 %b",
                         name, nreq, npar, ncnt, mh, real'(psum) / real'(pn), pmax, eor[0], eor[1]);
            else
                $display("PHASE %s requests %0d parents %0d node_count %0d mhg %0d: stress (gaps, back-pressure) ok, sticky e0 %b e1 %b",
                         name, nreq, npar, ncnt, mh, eor[0], eor[1]);
            nph++;
            ntot += nreq;
            if (mode == 0 && name.substr(0, 3) == "vec_") nvec += nreq;
        end
        $fclose(pfd);
        if (nph == 0) $fatal(1, "tb_km_vote: no phases read");
        if (nvec != vec_cases) $fatal(1, "tb_km_vote: %0d vector-set cases, expected %0d", nvec, vec_cases);
        if (gn[1] == 0 || gn[2] == 0) $fatal(1, "tb_km_vote: no random or no real-set tallies measured");

        // ---- cycle statistics (sim)
        for (int g = 0; g < 3; g++) begin
            $display("CYCLES %s n %0d mean %0.3f max %0d", (g == 0) ? "all_measured" : (g == 1) ? "random" : "real",
                     gn[g], real'(gsum[g]) / real'(gn[g]), gmax[g]);
            for (int h = 0; h < HB; h++)
                if (hist[g][h] != 0)
                    $display("HIST %s %0d%s %0d", (g == 0) ? "all_measured" : (g == 1) ? "random" : "real",
                             h, (h == HB - 1) ? "+" : "", hist[g][h]);
        end
        for (int i = 0; i < NCAT; i++)
            if (cn[i] != 0)
                $display("BYCAT random %s n %0d mean %0.3f max %0d",
                         (i < 9) ? $sformatf("D%0d", i) : (i == 9) ? "overflow" : (i == 10) ? "taxon_or_depth_err"
                         : "malformed_or_oversize", cn[i], real'(csum[i]) / real'(cn[i]), cmax[i]);
        $display("PASS tb_km_vote %0d tallies, mean %0.3f cycles (%0d phases, %0d vector-set cases; random %0d mean %0.3f max %0d; real %0d mean %0.3f max %0d)",
                 ntot, real'(gsum[0]) / real'(gn[0]), nph, nvec, gn[1], real'(gsum[1]) / real'(gn[1]), gmax[1],
                 gn[2], real'(gsum[2]) / real'(gn[2]), gmax[2]);
        $finish;
    end
endmodule

`default_nettype wire
