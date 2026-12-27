// SPDX-License-Identifier: Apache-2.0
// tb_km_bfm: self-test of tb/km_axi_rd_bfm.sv (docs/rtl.md §9.2, Gate 1 Task 4 Step 2).
//   1. loader round trip: load_img of tb/gen/layout/db/img_c0.txt (463 lines expected) at a nonzero base line; two
//      words of the file's first line checked against constants typed from the file; then every loaded line read
//      back through AR / R under three service models and compared with the TB's own parse of the file;
//   2. an unloaded line read is flagged: sentinel data {8{BAD0..}} ^ line, n_unloaded_reads + 1, and the line is
//      still absent afterwards (the associative-read insertion hazard);
//   3. reorder seen: in-order model (ooo 0) returns every burst in AR order; ooo 1 with latency jitter returns some
//      out of order, per-ID order always kept; interleave 1 with 4-beat bursts interleaves beats of different IDs;
//      rgap > 0 takes R gap cycles.
// Drive and sample at negedge; the AR driver and the R checker are server processes fed from arrays.
// Run: make -C tb bfm (logs evidence/gate1/t4/sim_tb_km_bfm.log).

`default_nettype none

module tb_km_bfm;
    logic clk = 1'b0;
    initial forever #2 clk = ~clk;

    localparam string IMG       = "gen/layout/db/img_c0.txt";
    localparam int    IMG_LINES = 463;
    localparam logic [27:0] BASE_LINE = 28'h0123_457;    // global line of local line 0
    localparam logic [27:0] SYN_LINE  = 28'h0800_000;    // 64 synthetic lines for the burst test (4-aligned)
    localparam int    MAXAR = 4096;
    localparam int    RING  = 16;                        // outstanding bursts per ID the TB tracks

    logic              rst_n;
    logic [33:0]       araddr;
    logic [7:0]        arlen;
    logic [5:0]        arid;
    logic              arvalid, arready;
    logic [5:0]        rid;
    logic [511:0]      rdata;
    logic [1:0]        rresp;
    logic              rlast, rvalid, rready;
    int unsigned       n_unl, n_ar, n_beats, n_gap;

    km_axi_rd_bfm #(.SEED(7), .ID_W(6)) u_bfm (
        .clk, .rst_n, .araddr, .arlen, .arid, .arsize(3'b110), .arburst(2'b01), .arvalid, .arready,
        .rid, .rdata, .rresp, .rlast, .rvalid, .rready,
        .n_unloaded_reads(n_unl), .n_ar_accepted(n_ar), .n_beats_sent(n_beats), .n_rgap_cycles(n_gap));

    function automatic logic [31:0] xs32(input logic [31:0] x);
        logic [31:0] y;
        y = x ^ (x << 13);
        y = y ^ (y >> 17);
        return y ^ (y << 5);
    endfunction

    // the TB's own copy of the expected memory
    logic [511:0] ref_mem [logic [27:0]];

    // ---------------------------------------------------------------- the AR list (written by the main process)
    logic [27:0] l_line [MAXAR];
    logic [7:0]  l_len  [MAXAR];
    logic [5:0]  l_id   [MAXAR];
    int          n_list;
    logic        go;               // run the list
    int          rr_pm;            // RREADY probability per mille

    // ---------------------------------------------------------------- per-ID rings (driver writes wr, checker rd)
    logic [27:0] ring_line [64][RING];
    logic [7:0]  ring_len  [64][RING];
    int          ring_seq  [64][RING];
    int          ring_wr   [64];
    int          ring_rd   [64];
    bit          compl_seq [MAXAR];

    // checker state / results
    int          bursts_done, beats_chk, reordered, interleaved, oldest, n_slverr;
    logic [27:0] slv_line = 28'hFFF_FFFF;          // the line the BFM answers with SLVERR (none by default)
    int          beat_in_burst [64];

    // ---------------------------------------------------------------- AR driver (server process)
    initial begin : p_ar
        logic [31:0] rng;
        int          i;
        logic [5:0]  id;
        bit          taken;            // the AR presented over the last edge was accepted
        rng = 32'h1234_5678;
        taken = 1'b0;
        arvalid = 1'b0; araddr = '0; arlen = '0; arid = '0;
        forever begin
            @(negedge clk);
            if (taken) begin
                arvalid = 1'b0;
                taken = 1'b0;
            end
            if (!go) begin
                arvalid = 1'b0;
                i = 0;
                for (int k = 0; k < 64; k++) ring_wr[k] = 0;
                continue;
            end
            if (!arvalid && i < n_list) begin
                id = l_id[i];
                // only if the ID's ring has room
                if (ring_wr[id] - ring_rd[id] < RING) begin
                    rng = xs32(rng);
                    if (rng % 8 != 0) begin
                        arvalid = 1'b1;
                        araddr  = {l_line[i], 6'd0};
                        arlen   = l_len[i];
                        arid    = l_id[i];
                    end
                end
            end
            if (arvalid && arready) begin       // handshake at the coming edge
                id = arid;
                ring_line[id][ring_wr[id] % RING] = araddr[33:6];
                ring_len[id][ring_wr[id] % RING]  = arlen;
                ring_seq[id][ring_wr[id] % RING]  = i;
                ring_wr[id] = ring_wr[id] + 1;
                i++;
                taken = 1'b1;                    // ARVALID held over the edge, dropped at the next negedge
            end
        end
    end

    // ---------------------------------------------------------------- R checker (server process)
    initial begin : p_r
        logic [31:0] rng;
        logic [5:0]  id;
        logic [3:0]  slot;
        int          seq, cur_id;
        logic [27:0] line;
        logic [511:0] exp_d;
        bit          hit;
        rng = 32'h8765_4321;
        rready = 1'b0;
        cur_id = -1;
        forever begin
            @(negedge clk);
            if (!go) begin
                rready = 1'b0;
                bursts_done = 0; beats_chk = 0; reordered = 0; interleaved = 0; oldest = 0; cur_id = -1;
                n_slverr = 0;
                for (int k = 0; k < 64; k++) begin ring_rd[k] = 0; beat_in_burst[k] = 0; end
                for (int k = 0; k < MAXAR; k++) compl_seq[k] = 1'b0;
                continue;
            end
            rng = xs32(rng);
            rready = (rng % 1000) < rr_pm;
            if (rvalid && rready) begin
                id = rid;
                if (ring_rd[id] == ring_wr[id]) $fatal(1, "R beat on ID %0d with no outstanding AR", id);
                slot = 4'(ring_rd[id] % RING);
                seq  = ring_seq[id][slot];
                line = ring_line[id][slot] + 28'(beat_in_burst[id]);
                if (beat_in_burst[id] == 0 && seq != oldest) reordered++;
                if (cur_id >= 0 && cur_id != int'(id)) interleaved++;
                // read unconditionally, then undo (Verilator may evaluate a guarded associative read
                // speculatively, and a read of a missing key inserts it; the BFM's own note)
                hit   = ref_mem.exists(line) != 0;
                exp_d = ref_mem[line];
                if (!hit) begin
                    ref_mem.delete(line);
                    exp_d = {8{64'hBAD0_BAD0_BAD0_BAD0}} ^ 512'(line);
                end
                if (rdata !== exp_d) $fatal(1, "line 0x%h (ID %0d): data %h, expected %h", line, id, rdata, exp_d);
                if (rresp != (line == slv_line ? 2'b10 : 2'b00))
                    $fatal(1, "line 0x%h: RRESP %0d (SLVERR line 0x%h)", line, rresp, slv_line);
                if (rresp != 2'b00) n_slverr++;
                if (rlast !== (beat_in_burst[id] == int'(ring_len[id][slot])))
                    $fatal(1, "line 0x%h: RLAST %b at beat %0d of %0d", line, rlast, beat_in_burst[id],
                           int'(ring_len[id][slot]) + 1);
                beats_chk++;
                if (rlast) begin
                    beat_in_burst[id] = 0;
                    ring_rd[id] = ring_rd[id] + 1;
                    compl_seq[seq] = 1'b1;
                    while (oldest < MAXAR && compl_seq[oldest]) oldest++;
                    bursts_done++;
                    cur_id = -1;
                end else begin
                    beat_in_burst[id] = beat_in_burst[id] + 1;
                    cur_id = int'(id);
                end
            end
        end
    end

    // ---------------------------------------------------------------- main
    task automatic run_list(input string name);
        int k;
        go = 1'b1;
        k = 0;
        while (bursts_done < n_list) begin
            @(negedge clk);
            k++;
            if (k > 400 * n_list + 10000) $fatal(1, "%s: timeout, %0d of %0d bursts (arvalid %b arready %b rvalid %b ARs %0d beats %0d rst_n %b go %b)", name, bursts_done, n_list, arvalid, arready, rvalid, n_ar, n_beats, rst_n, go);
        end
        repeat (4) @(negedge clk);
        if (rvalid) $fatal(1, "%s: extra R beat", name);
        if (int'(n_ar) != n_list || int'(n_beats) != beats_chk)
            $fatal(1, "%s: BFM counted %0d ARs and %0d beats, TB %0d and %0d", name, n_ar, n_beats, n_list, beats_chk);
        $display("%s: %0d bursts, %0d beats checked, reordered %0d, interleaved %0d, R gap cycles %0d, unloaded %0d",
                 name, bursts_done, beats_chk, reordered, interleaved, n_gap, n_unl);
    endtask

    task automatic reset_bfm(input int unsigned rlat, input int unsigned rjit, input int unsigned ooo,
                             input int unsigned il, input int unsigned argap, input int unsigned rgap);
        go = 1'b0;
        rst_n = 1'b0;
        u_bfm.configure(32'd11, rlat, rjit, ooo, il, argap, rgap);
        repeat (3) @(negedge clk);
        rst_n = 1'b1;
        @(negedge clk);
    endtask

    initial begin
        int          fd, r, nl, n_ok;
        logic [31:0] ll;
        logic [511:0] d;
        logic [31:0] rng;
        logic [27:0] keys [$];
        go = 1'b0; rst_n = 1'b0; rr_pm = 1000; n_list = 0;
        repeat (2) @(negedge clk);

        // ---------------- 1. loader
        u_bfm.clear_mem();
        u_bfm.load_img(IMG, BASE_LINE, nl);
        if (nl != IMG_LINES) $fatal(1, "load_img: %0d lines, expected %0d", nl, IMG_LINES);
        fd = $fopen(IMG, "r");
        if (fd == 0) $fatal(1, "cannot open %s", IMG);
        n_ok = 0;
        forever begin
            r = $fscanf(fd, "%h %h\n", ll, d);
            if (r != 2) break;
            if (ll[31:26] != '0) $fatal(1, "TB parse: local line 0x%h", ll);
            ref_mem[BASE_LINE + 28'(ll)] = d;
            keys.push_back(BASE_LINE + 28'(ll));
            n_ok++;
        end
        $fclose(fd);
        if (n_ok != IMG_LINES) $fatal(1, "TB parse: %0d lines, expected %0d", n_ok, IMG_LINES);
        // first line of the file: "00000000 d858e087...c3e4091a": bits [31:0] are the last 8 hex digits (cell 0)
        if (ref_mem[BASE_LINE][31:0] !== 32'hc3e4091a || ref_mem[BASE_LINE][511:480] !== 32'hd858e087)
            $fatal(1, "line 0 parsed as %h", ref_mem[BASE_LINE]);
        for (int k = 0; k < IMG_LINES; k++)
            if (!u_bfm.has_line(keys[k])) $fatal(1, "BFM is missing line 0x%h", keys[k]);
        // synthetic lines for the burst test
        for (int k = 0; k < 64; k++) begin
            d = {16{32'(k) ^ 32'h5A5A_0000}};
            u_bfm.poke_line(SYN_LINE + 28'(k), d);
            ref_mem[SYN_LINE + 28'(k)] = d;
        end

        // ---------------- round trip, every loaded line, three service models
        n_list = IMG_LINES;
        rng = 32'h0bad_cafe;
        for (int k = 0; k < IMG_LINES; k++) begin
            rng = xs32(rng);
            l_line[k] = keys[k]; l_len[k] = 8'd0; l_id[k] = 6'(rng % 64);
        end
        reset_bfm(20, 0, 0, 0, 0, 0);
        run_list("M0 in order, latency 20");
        if (reordered != 0) $fatal(1, "M0: %0d bursts out of order", reordered);
        if (n_unl != 0) $fatal(1, "M0: %0d unloaded reads", n_unl);
        reset_bfm(50, 350, 1, 0, 0, 0);
        rr_pm = 875;
        run_list("M2 reorder, latency 50-400");
        if (reordered == 0) $fatal(1, "M2: no reorder seen");
        if (n_unl != 0) $fatal(1, "M2: %0d unloaded reads", n_unl);
        reset_bfm(50, 350, 1, 1, 125, 125);
        run_list("M3 reorder + interleave + gaps");
        if (reordered == 0) $fatal(1, "M3: no reorder seen");
        if (n_gap == 0) $fatal(1, "M3: no R gap cycle");
        if (n_unl != 0) $fatal(1, "M3: %0d unloaded reads", n_unl);

        // ---------------- 4-beat bursts on 16 IDs, interleave 1
        n_list = 16;
        for (int k = 0; k < 16; k++) begin
            l_line[k] = SYN_LINE + 28'(4 * k); l_len[k] = 8'd3; l_id[k] = 6'(k);
        end
        reset_bfm(50, 350, 1, 1, 0, 0);
        rr_pm = 1000;
        run_list("M3 4-beat bursts, interleave");
        if (interleaved == 0) $fatal(1, "interleave 1: no interleaved beats seen");
        reset_bfm(50, 350, 1, 0, 0, 0);
        run_list("M2 4-beat bursts, no interleave");
        if (interleaved != 0) $fatal(1, "interleave 0: %0d interleaved beats", interleaved);

        // ---------------- per-ID order: 64 reads on one ID under heavy jitter
        n_list = 64;
        for (int k = 0; k < 64; k++) begin
            l_line[k] = SYN_LINE + 28'(k); l_len[k] = 8'd0; l_id[k] = 6'd9;
        end
        reset_bfm(50, 350, 1, 1, 125, 125);
        run_list("one ID, jitter");
        if (reordered != 0) $fatal(1, "one ID: %0d bursts out of order", reordered);

        // ---------------- 2. an unloaded line
        n_list = 1;
        l_line[0] = 28'h3FF_FF00; l_len[0] = 8'd0; l_id[0] = 6'd3;
        if (ref_mem.exists(l_line[0]) != 0 || u_bfm.has_line(l_line[0])) $fatal(1, "test line unexpectedly loaded");
        reset_bfm(20, 0, 0, 0, 0, 0);
        run_list("unloaded line");
        if (n_unl != 1) $fatal(1, "unloaded read counted %0d times, expected 1", n_unl);
        if (u_bfm.has_line(l_line[0])) $fatal(1, "reading an unloaded line inserted it");

        // ---------------- 3. SLVERR injection: one line of the image, read 8 times among 64 others; data unchanged
        n_list = 72;
        for (int k = 0; k < 64; k++) begin
            l_line[k] = keys[k]; l_len[k] = 8'd0; l_id[k] = 6'(k);
        end
        for (int k = 64; k < 72; k++) begin
            l_line[k] = keys[5]; l_len[k] = 8'd0; l_id[k] = 6'(k - 60);
        end
        slv_line = keys[5];
        u_bfm.inject_slverr(1'b1, keys[5]);
        reset_bfm(50, 350, 1, 1, 125, 125);
        run_list("SLVERR on one line");
        if (n_slverr != 9) $fatal(1, "SLVERR beats %0d, expected 9", n_slverr);
        u_bfm.inject_slverr(1'b0, keys[5]);
        slv_line = 28'hFFF_FFFF;
        reset_bfm(20, 0, 0, 0, 0, 0);
        run_list("SLVERR off again");
        if (n_slverr != 0) $fatal(1, "SLVERR beats %0d after the injection was turned off", n_slverr);

        $display("PASS tb_km_bfm loader %0d lines round trip x3 models, unloaded read flagged, reorder + interleave + R gaps seen, SLVERR injected",
                 IMG_LINES);
        $finish;
    end
endmodule

`default_nettype wire
