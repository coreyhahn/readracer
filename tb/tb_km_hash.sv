// SPDX-License-Identifier: Apache-2.0
// tb_km_hash: km_hash (fmix64, docs/rtl.md §4.1) against
//   - the known answers of the model (cht.murmur_hash3) in +kat=<file> (ref/gen_home_tests.py: 0, 1, 2^63,
//     2^64 - 1 and 12 more), each also checked against this TB's own fmix64 function;
//   - +n=<count> seeded random keys (default 10^7; full 64-bit, 62-bit minimizers, small values, one-hot)
//     against the TB's fmix64 function.
// Every output is checked in order (hc and the sideband tag, a sequence number). in_valid and out_ready follow
// random phases of 1,000 cycles (random 50/50, fill 90/10, drain 10/90, stream 100/100, hold 100/0, 0/100); in a
// stream phase in_ready must stay 1 once both have been 1 for 40 cycles (one key per cycle). The latency (input
// handshake edge to out_valid) is measured on every key and logged (min / max).
// Drive and sample at negedge only (the lab's working rules, Verilator --timing).

`default_nettype none

module tb_km_hash;
    localparam int          T         = 24;
    localparam int          QMAX      = 256;          // generator run-ahead
    localparam longint      CYC_LIMIT = 200_000_000;

    logic clk = 1'b0;
    initial forever #2 clk = ~clk;

    logic          rst_n, in_valid, in_ready, out_valid, out_ready;
    logic [63:0]   in_key, out_hc;
    logic [T-1:0]  in_tag, out_tag;

    km_hash #(.T(T)) u_dut (
        .clk, .rst_n, .in_valid, .in_ready, .in_key, .in_tag, .out_valid, .out_ready, .out_hc, .out_tag);

    // ----------------------------------------------------------------------------------------- references
    function automatic logic [63:0] fmix64(input logic [63:0] k0);
        logic [63:0] k;
        k = k0;
        k = k ^ (k >> 33);
        k = k * 64'hff51afd7ed558ccd;
        k = k ^ (k >> 33);
        k = k * 64'hc4ceb9fe1a85ec53;
        k = k ^ (k >> 33);
        return k;
    endfunction

    function automatic logic [63:0] xs64(input logic [63:0] x);
        logic [63:0] y;
        y = x ^ (x << 13);
        y = y ^ (y >> 7);
        return y ^ (y << 17);
    endfunction

    // ------------------------------------------------------------------------------------------ generator
    logic [63:0] stim_key [$];
    logic [63:0] stim_hc  [$];
    bit          gen_done = 1'b0;
    int          n_kat = 0, n_rand = 0;

    initial begin : gen
        string       kat;
        int          fd, n, nkat_hdr, k;
        logic [63:0] key, hc, rng;
        if (!$value$plusargs("kat=%s", kat)) $fatal(1, "tb_km_hash: +kat=<file> missing");
        if (!$value$plusargs("n=%d", n)) n = 10_000_000;
        if (!$value$plusargs("seed=%h", rng)) rng = 64'h9e3779b97f4a7c15;
        if (rng == 64'd0) rng = 64'd1;
        fd = $fopen(kat, "r");
        if (fd == 0) $fatal(1, "tb_km_hash: cannot open %s", kat);
        if ($fscanf(fd, "%d", nkat_hdr) != 1) $fatal(1, "tb_km_hash: %s: no count line", kat);
        for (int i = 0; i < nkat_hdr; i++) begin
            if ($fscanf(fd, "%h %h", key, hc) != 2) $fatal(1, "tb_km_hash: %s: row %0d unreadable", kat, i);
            if (fmix64(key) !== hc)
                $fatal(1, "tb_km_hash: TB reference fmix64(%h) = %h, model %h", key, fmix64(key), hc);
            stim_key.push_back(key);
            stim_hc.push_back(hc);
            n_kat++;
        end
        $fclose(fd);
        if (n_kat != nkat_hdr || n_kat < 4) $fatal(1, "tb_km_hash: read %0d known answers, header %0d", n_kat, nkat_hdr);
        while (n_rand < n) begin
            k = 0;
            while (stim_key.size() >= QMAX) begin
                @(negedge clk);
                k++;
                if (k > 100000) $fatal(1, "tb_km_hash: generator stalled");
            end
            rng = xs64(rng);
            key = rng;
            case (rng[63:61])
                3'd0:    key = {2'b00, rng[61:0]};                 // a 62-bit minimizer
                3'd1:    key = 64'(rng[15:0]);                     // small
                3'd2:    key = 64'd1 << rng[5:0];                  // one-hot
                3'd3:    key = ~(64'd1 << rng[5:0]);
                default: key = xs64(rng ^ 64'h5555555555555555);   // full 64-bit
            endcase
            stim_key.push_back(key);
            stim_hc.push_back(fmix64(key));
            n_rand++;
        end
        gen_done = 1'b1;
    end

    // --------------------------------------------------------------------------- drive, check, measure
    logic [63:0]  exp_hc  [$];
    logic [T-1:0] exp_tag [$];
    longint       exp_t   [$];
    longint       cyc = 0, last_out = 0;
    logic [63:0]  rng_e = 64'h0123456789abcdef;
    int           pin = 100, pout = 100, run = 0, lat_min = 1 << 30, lat_max = 0;
    bit           stream = 1'b1;
    logic [T-1:0] seq = '0;
    int           n_out = 0;

    initial begin
        rst_n = 1'b0; in_valid = 1'b0; out_ready = 1'b0; in_key = '0; in_tag = '0;
        repeat (4) @(negedge clk);
        rst_n = 1'b1;
        forever begin
            @(negedge clk);
            cyc++;
            if (cyc > CYC_LIMIT) $fatal(1, "tb_km_hash: cycle budget exhausted (%0d keys out)", n_out);
            // phases (the first 2,000 cycles stream, so the latency is measured on an idle unit first)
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
            // output side
            rng_e = xs64(rng_e);
            out_ready = (rng_e[31:0] % 100) < 32'(pout);
            if (out_valid && exp_hc.size() == 0) $fatal(1, "tb_km_hash: cycle %0d: out_valid with nothing in flight", cyc);
            // first cycle each in-flight key is visible at the output: the latency
            if (out_valid && exp_t.size() != 0 && exp_t[0] >= 0) begin
                if (int'(cyc - exp_t[0]) < lat_min) lat_min = int'(cyc - exp_t[0]);
                if (int'(cyc - exp_t[0]) > lat_max) lat_max = int'(cyc - exp_t[0]);
                exp_t[0] = -1;
            end
            if (out_valid && out_ready) begin
                if (out_hc !== exp_hc[0] || out_tag !== exp_tag[0])
                    $fatal(1, "tb_km_hash: key #%0d: hc %h tag %h, expected %h tag %h", n_out, out_hc, out_tag,
                           exp_hc[0], exp_tag[0]);
                exp_hc.pop_front();
                exp_tag.pop_front();
                exp_t.pop_front();
                n_out++;
                last_out = cyc;
            end
            if (exp_hc.size() == 0) last_out = cyc;
            if (cyc - last_out > 20000)
                $fatal(1, "tb_km_hash: no output for 20000 cycles with %0d in flight", exp_hc.size());
            // input side (hold in_valid while not accepted)
            if (!(in_valid && !in_ready)) begin
                rng_e = xs64(rng_e);
                in_valid = stim_key.size() != 0 && (rng_e[31:0] % 100) < 32'(pin);
                if (in_valid) begin
                    in_key = stim_key[0];
                    in_tag = seq;
                end
            end
            // one key per cycle once streaming
            if (stream && in_valid && out_ready) begin
                if (run > 40 && !in_ready) $fatal(1, "tb_km_hash: cycle %0d: in_ready 0 while streaming", cyc);
                run++;
            end else run = 0;
            if (in_valid && in_ready) begin
                exp_hc.push_back(stim_hc[0]);
                exp_tag.push_back(seq);
                exp_t.push_back(cyc);
                stim_key.pop_front();
                stim_hc.pop_front();
                seq = seq + 1'b1;
            end
            if (gen_done && stim_key.size() == 0 && exp_hc.size() == 0 && !in_valid) begin
                if (n_out != n_kat + n_rand) $fatal(1, "tb_km_hash: %0d keys out, %0d in", n_out, n_kat + n_rand);
                $display("tb_km_hash: %0d known answers, %0d random keys, %0d cycles, latency min %0d max %0d cycles",
                         n_kat, n_rand, cyc, lat_min, lat_max);
                $display("PASS tb_km_hash %0d keys (%0d known answers + %0d random), latency %0d cycles, full rate",
                         n_out, n_kat, n_rand, lat_min);
                $finish;
            end
        end
    end

endmodule

`default_nettype wire
