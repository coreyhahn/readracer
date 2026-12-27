// SPDX-License-Identifier: Apache-2.0
// tb_km_home: km_home (fixed-shift Barrett hc % C, keyfield, channel, local line; docs/rtl.md §4.2, §9.2).
//   part 1  XW 16, CW 8: every x < 2^16 for every 1 <= C < 2^8 (16,711,680 cases) against x % C;
//   part 2  XW 64, CW 32, directed: C in {1, 2, 3, 2^k, 2^k + 1 (k <= 31), 2^k - 1 (k <= 32), 4000000000, 166112914,
//           72411, 14994, 4500} x x in {0, 1, 2^64 - 1 - j (j < 4), q*C - 1, q*C, q*C + 1 for q in 1, 2, 3 and
//           M - 2, M - 1, M}; the Barrett correction (r^ >= C) must fire at least once here;
//   part 3  XW 64: +n=<count> (default 10^7) seeded random (x, C), in blocks of 64 x per C;
//   part 4  XW 64: +rows=<file> (ref/gen_home_tests.py): the boundary homes L_c*16 - 1, L_c*16 (and 0, C - 1) of
//           every vector database's layout and every LOOKUP row of tb/gen/<set>/stages/home.txt, against the
//           model's home cell, keyfield, channel, local line and offset.
// In every part every output field is checked against this TB's reference (x % C; keyfield = x[63:32] & ~VMASK;
// channel = (line >= L1) + (line >= L2) + (line >= L3), line = home / 16; local line = line - L_channel), with
// L1..L3 = c * ceil(C / 16) / 4 (the layout rule) in parts 1-3, and the tag (a sequence number) checks the order.
// CSR values change only with the unit empty (the TB drains first). in_valid / out_ready follow random phases of
// 1,000 cycles as in tb_km_hash, with the same full-rate check in stream phases; the latency is logged.
// Drive and sample at negedge only (the lab's working rules, Verilator --timing).

`default_nettype none

// the checker harness lives in this file with the testbench that instantiates it
// verilator lint_off DECLFILENAME
module km_home_chk #(
    parameter int  XW   = 64,
    parameter int  CW   = 32,
    parameter bit  FULL = 1'b1         // 1: parts 2, 3, 4 at full width; 0: part 1 (reduced width)
) (
    input  wire  clk,
    output bit   done,
    output int   n_case [5],           // cases checked per part (index 1..4)
    output int   n_corr [5],           // Barrett corrections per part
    output int   n_stage,              // part 4 rows from the stage files
    output int   lat_min
);
    localparam int     T         = 32;
    localparam int     MUL1      = 6;
    localparam int     MUL2      = 4;
    localparam int     S_R_IDX   = 1 + MUL1 + MUL2 + 2 - 1;   // v[] index of km_home's r stage (S_R - 1)
    localparam int     QMAX      = 256;
    localparam longint CYC_LIMIT = 400_000_000;

    // ------------------------------------------------------------------------------------------------ DUT
    logic          rst_n, in_valid, in_ready, out_valid, out_ready;
    logic [XW-1:0] in_hc;
    logic [T-1:0]  in_tag, out_tag;
    logic [CW-1:0] csr_c, out_home;
    logic [XW-1:0] csr_m;
    logic [31:0]   csr_vmask, out_keyfield;
    logic [27:0]   csr_l1, csr_l2, csr_l3;
    logic [1:0]    out_channel;
    logic [25:0]   out_local_line;
    logic [3:0]    out_off;

    km_home #(.XW(XW), .CW(CW), .T(T), .MUL1_REGS(MUL1), .MUL2_REGS(MUL2)) u_dut (
        .clk, .rst_n, .C(csr_c), .M(csr_m), .VMASK(csr_vmask), .L1(csr_l1), .L2(csr_l2), .L3(csr_l3),
        .in_valid, .in_ready, .in_hc, .in_tag,
        .out_valid, .out_ready, .out_home, .out_channel, .out_local_line, .out_off, .out_keyfield, .out_tag);

    // ------------------------------------------------------------------------------------------ the items
    localparam logic [1:0] K_DATA = 2'd0, K_CSR = 2'd1, K_PART = 2'd2;
    typedef struct packed {
        logic [1:0]    kind;
        logic [2:0]    part;       // K_PART: the part that starts
        logic [XW-1:0] x;          // K_DATA: hc; K_CSR: M
        logic [CW-1:0] c;          // K_CSR
        logic [31:0]   vmask;      // K_CSR
        logic [27:0]   l1, l2, l3; // K_CSR
        logic          has_exp;    // K_DATA from a file: the model's values follow
        logic [CW-1:0] e_home;
        logic [31:0]   e_kf;
        logic [1:0]    e_ch;
        logic [25:0]   e_ll;
        logic [3:0]    e_off;
        logic [63:0]   t_in;       // the input handshake cycle (filled by the driver)
    } item_t;

    item_t stim [$];               // generator -> driver
    item_t expq [$];               // accepted, not yet out
    bit    gen_done = 1'b0;
    int    ns_count = 0;           // part 4 rows from the stage files

    function automatic logic [63:0] xs64(input logic [63:0] x);
        logic [63:0] y;
        y = x ^ (x << 13);
        y = y ^ (y >> 7);
        return y ^ (y << 17);
    endfunction

    // L_k of the layout rule: k * ceil(C / 16) / 4 (layout.Layout, L_0 .. L_4)
    function automatic logic [27:0] lrule(input logic [CW-1:0] c, input int k);
        logic [63:0] n;
        n = (64'(c) + 64'd15) >> 4;
        return 28'((64'(k) * n) >> 2);
    endfunction

    function automatic item_t csr_item(input logic [CW-1:0] c, input logic [31:0] vmask);
        item_t it;
        it       = '0;
        it.kind  = K_CSR;
        it.c     = c;
        it.x     = {XW{1'b1}} / XW'(c);          // M = floor((2^XW - 1) / C)
        it.vmask = vmask;
        it.l1    = lrule(c, 1);
        it.l2    = lrule(c, 2);
        it.l3    = lrule(c, 3);
        return it;
    endfunction

    function automatic item_t data_item(input logic [XW-1:0] x);
        item_t it;
        it      = '0;
        it.kind = K_DATA;
        it.x    = x;
        return it;
    endfunction

    function automatic item_t part_item(input logic [2:0] p);
        item_t it;
        it      = '0;
        it.kind = K_PART;
        it.part = p;
        return it;
    endfunction

    task automatic throttle();
        int k;
        k = 0;
        while (stim.size() >= QMAX) begin
            @(negedge clk);
            k++;
            if (k > 200000) $fatal(1, "km_home_chk XW %0d: generator stalled", XW);
        end
    endtask

    // ------------------------------------------------------------------------------------------ generators
    if (!FULL) begin : g_part1
        initial begin
            stim.push_back(part_item(3'd1));
            for (int c = 1; c < (1 << CW); c++) begin
                throttle();
                stim.push_back(csr_item(CW'(c), 32'h0000000f));
                for (int x = 0; x < (1 << XW); x++) begin
                    throttle();
                    stim.push_back(data_item(XW'(x)));
                end
            end
            gen_done = 1'b1;
        end
    end else begin : g_parts234
        initial begin
            logic [63:0] cl [$];
            logic [63:0] ql [$];
            logic [63:0] rng, c64, m64, x64, q;
            logic [31:0] vm;
            int          n, nb_hdr, ns_hdr, nb, fd, src;
            string       rows;
            logic [63:0] f [13];
            item_t       it, cur;

            if (!$value$plusargs("n=%d", n)) n = 10_000_000;
            if (!$value$plusargs("seed=%h", rng)) rng = 64'hd1b54a32d192ed03;
            if (rng == 64'd0) rng = 64'd1;
            if (!$value$plusargs("rows=%s", rows)) $fatal(1, "tb_km_home: +rows=<file> missing");

            // part 2: directed
            stim.push_back(part_item(3'd2));
            cl.push_back(64'd1);
            cl.push_back(64'd2);
            cl.push_back(64'd3);
            cl.push_back(64'd4000000000);
            cl.push_back(64'd166112914);
            cl.push_back(64'd72411);
            cl.push_back(64'd14994);
            cl.push_back(64'd4500);
            for (int k = 0; k <= 31; k++) cl.push_back(64'd1 << k);
            for (int k = 0; k <= 31; k++) cl.push_back((64'd1 << k) + 64'd1);
            for (int k = 1; k <= 32; k++) cl.push_back((64'd1 << k) - 64'd1);
            foreach (cl[i]) begin
                c64 = cl[i];
                vm  = (i % 3 == 0) ? 32'h0 : (i % 3 == 1) ? 32'h0000ffff : 32'h0000003f;
                throttle();
                stim.push_back(csr_item(CW'(c64), vm));
                m64 = 64'hffffffffffffffff / c64;
                ql.delete();
                ql.push_back(64'd1);
                ql.push_back(64'd2);
                ql.push_back(64'd3);
                ql.push_back(m64 - 64'd2);
                ql.push_back(m64 - 64'd1);
                ql.push_back(m64);
                for (int j = 0; j < 4; j++) stim.push_back(data_item(64'hffffffffffffffff - 64'(j)));
                stim.push_back(data_item(64'd0));
                stim.push_back(data_item(64'd1));
                foreach (ql[a]) begin
                    q = ql[a];
                    throttle();
                    stim.push_back(data_item(q * c64 - 64'd1));
                    stim.push_back(data_item(q * c64));
                    stim.push_back(data_item(q * c64 + 64'd1));
                end
            end

            // part 3: random (x, C), 64 x per C
            stim.push_back(part_item(3'd3));
            for (int i = 0; i < n; i++) begin
                if (i % 64 == 0) begin
                    rng = xs64(rng);
                    c64 = 64'(rng[31:0]) >> rng[36:32];       // shifts 0..31: every magnitude of C
                    if (c64 == 64'd0) c64 = 64'd1;
                    rng = xs64(rng);
                    vm  = (32'd1 << rng[4:0]) - 32'd1;
                    throttle();
                    stim.push_back(csr_item(CW'(c64), vm));
                    m64 = 64'hffffffffffffffff / c64;
                end
                rng = xs64(rng);
                case (rng[63:62])
                    2'd0, 2'd1: x64 = xs64(rng ^ 64'ha5a5a5a5a5a5a5a5);              // uniform
                    2'd2: begin                                                    // q*C + d, d in -2..2
                        q   = (m64 == '1) ? xs64(rng) : xs64(rng) % (m64 + 64'd1);
                        x64 = q * c64 + 64'(rng[2:0]) % 64'd5 - 64'd2;
                    end
                    default: x64 = 64'hffffffffffffffff - 64'(rng[7:0]);            // the top of the range
                endcase
                throttle();
                stim.push_back(data_item(x64));
            end

            // part 4: boundary homes and the stage file rows (the model's values)
            stim.push_back(part_item(3'd4));
            fd = $fopen(rows, "r");
            if (fd == 0) $fatal(1, "tb_km_home: cannot open %s", rows);
            if ($fscanf(fd, "%d %d", nb_hdr, ns_hdr) != 2) $fatal(1, "tb_km_home: %s: no count line", rows);
            nb = 0;
            cur = '0;
            for (int r = 0; r < nb_hdr + ns_hdr; r++) begin
                if ($fscanf(fd, "%h %h %h %h %h %h %h %h %h %h %h %h %h", f[0], f[1], f[2], f[3], f[4], f[5], f[6],
                            f[7], f[8], f[9], f[10], f[11], f[12]) != 13)
                    $fatal(1, "tb_km_home: %s: row %0d unreadable", rows, r);
                src = int'(f[0]);
                if ((r < nb_hdr) != (src == 0)) $fatal(1, "tb_km_home: %s: row %0d has src %0d", rows, r, src);
                if (src == 0) nb++; else ns_count++;
                it       = '0;
                it.kind  = K_CSR;
                it.c     = CW'(f[1]);
                it.x     = XW'(f[2]);
                it.vmask = f[3][31:0];
                it.l1    = f[4][27:0];
                it.l2    = f[5][27:0];
                it.l3    = f[6][27:0];
                if (it != cur) begin
                    throttle();
                    stim.push_back(it);
                    cur = it;
                end
                it         = data_item(XW'(f[7]));
                it.has_exp = 1'b1;
                it.e_home  = CW'(f[8]);
                it.e_kf    = f[9][31:0];
                it.e_ch    = f[10][1:0];
                it.e_ll    = f[11][25:0];
                it.e_off   = f[12][3:0];
                throttle();
                stim.push_back(it);
            end
            $fclose(fd);
            if (nb != nb_hdr || ns_count != ns_hdr || nb == 0)
                $fatal(1, "tb_km_home: %s: read %0d boundary + %0d stage rows, header %0d + %0d", rows, nb, ns_count,
                       nb_hdr, ns_hdr);
            gen_done = 1'b1;
        end
    end

    // --------------------------------------------------------------------------- drive, check, measure
    longint      cyc = 0, last_out = 0;
    logic [63:0] rng_e = 64'h0123456789abcdef ^ 64'(XW);
    int          pin = 100, pout = 100, run = 0, part = 0, n_out = 0, lat_max = 0;
    bit          stream = 1'b1;
    logic [T-1:0] seq = '0;
    item_t       h;
    logic [CW-1:0] r_home;
    logic [63:0]   r_x64;
    logic [31:0]   r_kf;
    logic [27:0]   r_line, r_lsel;
    logic [1:0]    r_ch;
    logic [25:0]   r_ll;

    initial begin
        done = 1'b0; lat_min = 1 << 30; n_stage = 0;

        for (int i = 0; i < 5; i++) begin n_case[i] = 0; n_corr[i] = 0; end
        rst_n = 1'b0; in_valid = 1'b0; out_ready = 1'b0; in_hc = '0; in_tag = '0;
        csr_c = CW'(1); csr_m = '1; csr_vmask = '0; csr_l1 = '0; csr_l2 = '0; csr_l3 = '0;
        repeat (4) @(negedge clk);
        rst_n = 1'b1;
        while (!done) begin
            @(negedge clk);
            cyc++;
            // the Barrett correction, seen in km_home's r stage (each item passes it once: the pipeline never stalls)
            if (u_dut.v[S_R_IDX] && u_dut.corr) n_corr[part]++;
            if (cyc > CYC_LIMIT) $fatal(1, "km_home_chk XW %0d: cycle budget exhausted (%0d out)", XW, n_out);
            if (cyc % 1000 == 0 && cyc >= 2000) begin
                rng_e = xs64(rng_e);
                stream = 1'b0;
                case (rng_e % 8)
                    0: begin pin = 50;  pout = 50;  end
                    1: begin pin = 90;  pout = 10;  end
                    2: begin pin = 10;  pout = 90;  end
                    3: begin pin = 100; pout = 0;   end
                    4: begin pin = 0;   pout = 100; end
                    default: begin pin = 100; pout = 100; stream = 1'b1; end
                endcase
            end
            // ---- output side
            rng_e = xs64(rng_e);
            out_ready = (rng_e[31:0] % 100) < 32'(pout);
            if (out_valid && expq.size() == 0)
                $fatal(1, "km_home_chk XW %0d: cycle %0d: out_valid with nothing in flight", XW, cyc);
            if (out_valid && expq[0].t_in != '1) begin
                if (int'(cyc - longint'(expq[0].t_in)) < lat_min) lat_min = int'(cyc - longint'(expq[0].t_in));
                if (int'(cyc - longint'(expq[0].t_in)) > lat_max) lat_max = int'(cyc - longint'(expq[0].t_in));
                expq[0].t_in = '1;
            end
            if (out_valid && out_ready) begin
                h      = expq[0];
                r_home = CW'(h.x % XW'(csr_c));
                r_x64  = 64'(h.x);
                r_kf   = 32'(r_x64 >> 32) & ~csr_vmask;
                r_line = 28'(64'(r_home) >> 4);
                r_ch   = 2'(r_line >= csr_l1) + 2'(r_line >= csr_l2) + 2'(r_line >= csr_l3);
                r_lsel = (r_ch == 2'd0) ? 28'd0 : (r_ch == 2'd1) ? csr_l1 : (r_ch == 2'd2) ? csr_l2 : csr_l3;
                r_ll   = 26'(r_line - r_lsel);
                if (out_home !== r_home || out_keyfield !== r_kf || out_channel !== r_ch || out_local_line !== r_ll
                    || out_off !== r_home[3:0] || out_tag !== seq - T'(expq.size()))
                    $fatal(1, "km_home_chk XW %0d part %0d case %0d: x %h C %0d M %h: home %0d kf %h ch %0d ll %0d off %0d tag %0d; expected home %0d kf %h ch %0d ll %0d off %0d tag %0d",
                           XW, part, n_case[part], h.x, csr_c, csr_m, out_home, out_keyfield, out_channel,
                           out_local_line, out_off, out_tag, r_home, r_kf, r_ch, r_ll, r_home[3:0],
                           seq - T'(expq.size()));
                if (h.has_exp && (h.e_home !== r_home || h.e_kf !== r_kf || h.e_ch !== r_ch || h.e_ll !== r_ll
                                  || h.e_off !== r_home[3:0]))
                    $fatal(1, "km_home_chk: part 4 case %0d: hc %h: model home %0d kf %h ch %0d ll %0d off %0d, RTL and TB reference home %0d kf %h ch %0d ll %0d",
                           n_case[part], h.x, h.e_home, h.e_kf, h.e_ch, h.e_ll, h.e_off, r_home, r_kf, r_ch, r_ll);
                expq.pop_front();
                n_case[part]++;
                n_out++;
            end
            if (expq.size() == 0) last_out = cyc;
            if (out_valid && out_ready) last_out = cyc;
            if (cyc - last_out > 20000)
                $fatal(1, "km_home_chk XW %0d: no output for 20000 cycles with %0d in flight", XW, expq.size());
            // ---- input side: hold in_valid while not accepted; markers wait for an empty unit
            if (!(in_valid && !in_ready)) begin
                in_valid = 1'b0;
                for (int k = 0; k < 4; k++) begin
                    if (stim.size() != 0 && stim[0].kind != K_DATA && expq.size() == 0) begin
                        if (stim[0].kind == K_CSR) begin
                            csr_c     = stim[0].c;
                            csr_m     = stim[0].x;
                            csr_vmask = stim[0].vmask;
                            csr_l1    = stim[0].l1;
                            csr_l2    = stim[0].l2;
                            csr_l3    = stim[0].l3;
                        end else begin
                            part = int'(stim[0].part);
                        end
                        stim.pop_front();
                    end
                end
                rng_e = xs64(rng_e);
                if (stim.size() != 0 && stim[0].kind == K_DATA && (rng_e[31:0] % 100) < 32'(pin)) begin
                    in_valid = 1'b1;
                    in_hc    = stim[0].x;
                    in_tag   = seq;
                end
            end
            if (stream && in_valid && out_ready) begin
                if (run > 40 && !in_ready)
                    $fatal(1, "km_home_chk XW %0d: cycle %0d: in_ready 0 while streaming", XW, cyc);
                run++;
            end else run = 0;
            if (in_valid && in_ready) begin
                h      = stim[0];
                h.t_in = 64'(cyc);
                expq.push_back(h);
                stim.pop_front();
                seq = seq + 1'b1;
            end
            if (gen_done && stim.size() == 0 && expq.size() == 0 && !in_valid) begin
                $display("km_home_chk XW %0d CW %0d: %0d cases, %0d cycles, latency min %0d max %0d cycles", XW, CW,
                         n_out, cyc, lat_min, lat_max);
                n_stage = ns_count;
                done = 1'b1;
            end
        end
    end

endmodule
// verilator lint_on DECLFILENAME

module tb_km_home;
    logic clk = 1'b0;
    initial forever #2 clk = ~clk;

    bit done_s, done_f;
    int case_s [5], corr_s [5], stage_s, lat_s;
    int case_f [5], corr_f [5], stage_f, lat_f;

    km_home_chk #(.XW(16), .CW(8),  .FULL(1'b0)) u_small (
        .clk, .done(done_s), .n_case(case_s), .n_corr(corr_s), .n_stage(stage_s), .lat_min(lat_s));
    km_home_chk #(.XW(64), .CW(32), .FULL(1'b1)) u_full (
        .clk, .done(done_f), .n_case(case_f), .n_corr(corr_f), .n_stage(stage_f), .lat_min(lat_f));

    initial begin
        int n, k;
        k = 0;
        while (!(done_s && done_f)) begin
            @(negedge clk);
            k++;
            if (k > 450_000_000) $fatal(1, "tb_km_home: did not finish");
        end
        if (case_s[1] != 255 * 65536) $fatal(1, "tb_km_home: part 1 checked %0d cases, not %0d", case_s[1], 255 * 65536);
        if (corr_f[2] == 0) $fatal(1, "tb_km_home: the Barrett correction never fired in part 2 (directed)");
        if (stage_s != 0) $fatal(1, "tb_km_home: the reduced-width harness read %0d stage rows", stage_s);
        if (lat_s != lat_f) $fatal(1, "tb_km_home: latency %0d at XW 16, %0d at XW 64", lat_s, lat_f);
        for (int p = 1; p <= 4; p++)
            $display("tb_km_home: part %0d: %0d cases, correction fired %0d", p, (p == 1) ? case_s[p] : case_f[p],
                     (p == 1) ? corr_s[p] : corr_f[p]);
        $display("tb_km_home: part 4: %0d boundary rows + %0d stage-file rows (home.txt LOOKUP rows)",
                 case_f[4] - stage_f, stage_f);
        $display("tb_km_home: latency %0d cycles (input handshake edge to out_valid)", lat_f);
        n = case_s[1] + case_f[2] + case_f[3] + case_f[4];
        $display("PASS tb_km_home %0d cases, correction fired %0d (part 2: %0d), stage rows %0d, latency %0d cycles",
                 n, corr_s[1] + corr_f[2] + corr_f[3] + corr_f[4], corr_f[2], stage_f, lat_f);
        $finish;
    end
endmodule

`default_nettype wire
