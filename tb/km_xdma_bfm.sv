// SPDX-License-Identifier: Apache-2.0
// km_xdma_bfm: the memory-mapped XDMA as km_buf's AXI4 slave port sees it (docs/rtl.md §13.2), kmer Gate 2 Task 3.
//   h2c(addr, bytes): writes h2c_buf[0 ..] to addr; c2h(addr, bytes): reads into c2h_buf[0 ..]. Both return when the
//   transfer is complete (last B / last R). h2c_start / c2h_start return at once; h2c_wait / c2h_wait wait.
//   The tasks only post a request (toggle); two clocked server processes drive the bus, one per direction, so the
//   directions overlap and the tasks stay small wherever they are called.
// A transfer is cut at every 4 KiB and at random points, its bursts are issued in shuffled address order with at most
// `max_out` (default 8, any number) outstanding, and AW, W, BREADY, AR, RREADY stall at random (`stall` per mille).
// Long response stalls: b_hold / r_hold > 0 keep BREADY / RREADY low for that many cycles at a stretch, then up for 1 .. 64;
// b_block / r_block keep it low until cleared. max_len bounds a burst (beats). W may precede the AW
// handshake of its burst. early_return: h2c returns when half of the W beats are sent, before the last B (what a
// completion not tied to the write response would look like); h2c_busy stays 1 until the last B.
// Error injection: bad_beat (this beat of the transfer goes out with strobe bad_strb), awr_size / awr_burst for both
// address channels, address bits [4:0] as given. h2c_err / c2h_err count SLVERR responses (bursts / beats).
// Checks: every response wait has a budget; RLAST on the last beat only; no response without a request. first_r_max,
// b_max: worst first-beat / B latency in cycles of a burst that was alone in flight.
`default_nettype none
/* verilator lint_off BLKSEQ */    // the servers' own state is blocking; every bus output is nonblocking

module km_xdma_bfm (
    input  wire          clk,
    input  wire          rst_n,
    output logic [21:0]  awaddr,
    output logic [7:0]   awlen,
    output logic [2:0]   awsize,
    output logic [1:0]   awburst,
    output logic         awvalid,
    input  wire          awready,
    output logic [255:0] wdata,
    output logic [31:0]  wstrb,
    output logic         wlast,
    output logic         wvalid,
    input  wire          wready,
    input  wire  [1:0]   bresp,
    input  wire          bvalid,
    output logic         bready,
    output logic [21:0]  araddr,
    output logic [7:0]   arlen,
    output logic [2:0]   arsize,
    output logic [1:0]   arburst,
    output logic         arvalid,
    input  wire          arready,
    input  wire  [255:0] rdata,
    input  wire  [1:0]   rresp,
    input  wire          rlast,
    input  wire          rvalid,
    output logic         rready,
    output logic         h2c_busy,
    output logic         c2h_busy
);
    localparam int NBUF   = 65536;
    localparam int NP     = 16384;         // pieces of one transfer
    localparam int BUDGET = 200000;        // cycles without progress
    localparam int TASK_BUDGET = 2000000;

    logic [255:0] h2c_buf [NBUF];
    logic [255:0] c2h_buf [NBUF];

    // knobs, set while idle
    int           stall        = 200;
    int           max_out      = 8;
    bit           whole        = 1'b0;     // cut at 4 KiB only (and at max_len)
    int           max_len      = 128;
    int           b_hold       = 0, r_hold = 0;
    bit           b_block      = 1'b0, r_block = 1'b0;
    bit           early_return = 1'b0;
    int           bad_beat     = -1;
    logic [31:0]  bad_strb     = 32'h0000_FFFF;
    logic [2:0]   ax_size      = 3'd5;
    logic [1:0]   ax_burst     = 2'b01;
    // statistics
    int           h2c_err = 0, c2h_err = 0, first_r_max = 0, b_max = 0;

    // requests: blocking at negedge from the tasks; the servers read them at posedge
    logic         h_req = 1'b0, c_req = 1'b0;
    logic [21:0]  h_addr = '0, c_addr = '0;
    int           h_beats = 0, c_beats = 0;
    logic         h_ack, h_early, c_ack;

    assign h2c_busy = h_req != h_ack;
    assign c2h_busy = c_req != c_ack;

    function automatic bit go_p(input logic [31:0] r);
        return int'(r % 1000) >= stall;
    endfunction

    task automatic h2c_start(input logic [21:0] addr, input int bytes);
        @(negedge clk);
        if (h2c_busy) $fatal(1, "km_xdma_bfm: h2c_start while busy");
        if (bytes <= 0 || bytes % 32 != 0 || bytes / 32 > NBUF) $fatal(1, "km_xdma_bfm: h2c of %0d bytes", bytes);
        h_addr  = addr;
        h_beats = bytes / 32;
        h_req   = !h_req;
        @(negedge clk);                    // h2c_busy is 1 from here
    endtask

    task automatic h2c_wait();
        int k = 0;
        while (h2c_busy) begin
            @(negedge clk);
            k++;
            if (k > TASK_BUDGET) $fatal(1, "km_xdma_bfm: h2c did not finish");
        end
    endtask

    task automatic h2c(input logic [21:0] addr, input int bytes);
        int k = 0;
        h2c_start(addr, bytes);
        while (h2c_busy && !(early_return && h_early)) begin
            @(negedge clk);
            k++;
            if (k > TASK_BUDGET) $fatal(1, "km_xdma_bfm: h2c did not return");
        end
    endtask

    task automatic c2h_start(input logic [21:0] addr, input int bytes);
        @(negedge clk);
        if (c2h_busy) $fatal(1, "km_xdma_bfm: c2h_start while busy");
        if (bytes <= 0 || bytes % 32 != 0 || bytes / 32 > NBUF) $fatal(1, "km_xdma_bfm: c2h of %0d bytes", bytes);
        c_addr  = addr;
        c_beats = bytes / 32;
        c_req   = !c_req;
        @(negedge clk);
    endtask

    task automatic c2h_wait();
        int k = 0;
        while (c2h_busy) begin
            @(negedge clk);
            k++;
            if (k > TASK_BUDGET) $fatal(1, "km_xdma_bfm: c2h did not finish");
        end
    endtask

    task automatic c2h(input logic [21:0] addr, input int bytes);
        c2h_start(addr, bytes);
        c2h_wait();
    endtask

    // ------------------------------------------------------------------ cutting and shuffling (one call per server)
    int hp_off [NP];
    int hp_len [NP];
    int cp_off [NP];
    int cp_len [NP];

    function automatic int piece(input logic [16:0] baddr, input int pos, input int total);
        int room, len;
        room = 128 - ((int'(baddr) + pos) % 128);
        len  = room;
        if (!whole && $urandom_range(1) == 1) len = $urandom_range(32'(room), 1);
        if (len > max_len) len = max_len;
        if (len > total - pos) len = total - pos;
        return len;
    endfunction

    // ------------------------------------------------------------------ write server
    int  b_t = 0, r_t = 0;                  // cycles left of the present low or high stretch
    bit  b_low = 1'b0, r_low = 1'b0;
    int  hn, h_aw, h_w, h_wb, h_b, h_sent, h_idle, h_lat;
    bit  h_on;

    always @(posedge clk) begin : p_h2c
        if (!rst_n) begin
            awvalid <= 1'b0;
            wvalid  <= 1'b0;
            bready  <= 1'b0;
            h_ack   <= 1'b0;
            h_early <= 1'b0;
            h_on     = 1'b0;
        end else begin
            if (!h_on && h_req != h_ack) begin
                int pos, t;
                logic [13:0] j;
                hn = 0;
                pos = 0;
                while (pos < h_beats) begin
                    if (hn >= NP) $fatal(1, "km_xdma_bfm: too many pieces");
                    hp_off[hn] = pos;
                    hp_len[hn] = piece(h_addr[21:5], pos, h_beats);
                    pos = pos + hp_len[hn];
                    hn = hn + 1;
                end
                for (int i = hn - 1; i > 0; i--) begin
                    j = 14'($urandom_range(32'(i)));
                    t = hp_off[i]; hp_off[i] = hp_off[j]; hp_off[j] = t;
                    t = hp_len[i]; hp_len[i] = hp_len[j]; hp_len[j] = t;
                end
                h_aw = 0; h_w = 0; h_wb = 0; h_b = 0; h_sent = 0; h_idle = 0; h_lat = 0;
                h_early <= 1'b0;
                h_on = 1'b1;
            end
            if (bvalid && bready) begin
                if (!h_on || h_b >= h_w) $fatal(1, "km_xdma_bfm: B without a finished burst");
                h_b = h_b + 1;
                h_idle = 0;
                if (bresp != 2'b00) h2c_err = h2c_err + 1;
            end
            if (h_on) begin
                h_idle = h_idle + 1;
                if (h_idle > BUDGET) $fatal(1, "km_xdma_bfm: write side made no progress for %0d cycles", BUDGET);
                // B latency of a lone burst: from its last W handshake
                if (h_w == h_b + 1 && h_aw == h_w && !(wvalid && !wready) && !bvalid) begin
                    h_lat = h_lat + 1;
                    if (h_lat > b_max) b_max = h_lat;
                end else h_lat = 0;
                if (!awvalid || awready) begin
                    awvalid <= 1'b0;
                    if (h_aw < hn && h_aw - h_b < max_out && go_p($urandom)) begin
                        awaddr  <= h_addr + 22'(hp_off[h_aw] * 32);
                        awlen   <= 8'(hp_len[h_aw] - 1);
                        awsize  <= ax_size;
                        awburst <= ax_burst;
                        awvalid <= 1'b1;
                        h_aw = h_aw + 1;
                        h_idle = 0;
                    end
                end
                if (!wvalid || wready) begin
                    wvalid <= 1'b0;
                    if (h_w < h_aw && go_p($urandom)) begin
                        wdata  <= h2c_buf[hp_off[h_w] + h_wb];
                        wstrb  <= (hp_off[h_w] + h_wb == bad_beat) ? bad_strb : 32'hFFFF_FFFF;
                        wlast  <= h_wb == hp_len[h_w] - 1;
                        wvalid <= 1'b1;
                        h_sent = h_sent + 1;
                        h_idle = 0;
                        if (h_wb == hp_len[h_w] - 1) begin
                            h_wb = 0;
                            h_w  = h_w + 1;
                        end else h_wb = h_wb + 1;
                    end
                end
                if (h_sent * 2 >= h_beats) h_early <= 1'b1;
                if (h_b == hn) begin
                    h_on = 1'b0;
                    h_ack <= h_req;
                end
            end
            if (b_hold == 0) begin
                b_t   = 0;
                b_low = 1'b0;
            end else begin
                if (b_t == 0) begin
                    b_low = !b_low;
                    b_t   = b_low ? b_hold : $urandom_range(64, 1);
                end
                b_t = b_t - 1;
            end
            bready <= !b_block && !b_low && go_p($urandom);
        end
    end

    // ------------------------------------------------------------------ read server
    int  cn, c_ar, c_r, c_rb, c_idle, c_lat;
    bit  c_on, c_first;

    always @(posedge clk) begin : p_c2h
        if (!rst_n) begin
            arvalid <= 1'b0;
            rready  <= 1'b0;
            c_ack   <= 1'b0;
            c_on     = 1'b0;
        end else begin
            if (!c_on && c_req != c_ack) begin
                int pos, t;
                logic [13:0] j;
                cn = 0;
                pos = 0;
                while (pos < c_beats) begin
                    if (cn >= NP) $fatal(1, "km_xdma_bfm: too many pieces");
                    cp_off[cn] = pos;
                    cp_len[cn] = piece(c_addr[21:5], pos, c_beats);
                    pos = pos + cp_len[cn];
                    cn = cn + 1;
                end
                for (int i = cn - 1; i > 0; i--) begin
                    j = 14'($urandom_range(32'(i)));
                    t = cp_off[i]; cp_off[i] = cp_off[j]; cp_off[j] = t;
                    t = cp_len[i]; cp_len[i] = cp_len[j]; cp_len[j] = t;
                end
                c_ar = 0; c_r = 0; c_rb = 0; c_idle = 0; c_lat = 0; c_first = 1'b1;
                c_on = 1'b1;
            end
            if (c_on && c_ar == c_r + 1 && c_first && !(arvalid && !arready) && !rvalid) begin
                c_lat = c_lat + 1;
                if (c_lat > first_r_max) first_r_max = c_lat;
            end else c_lat = 0;
            if (rvalid && rready) begin
                if (!c_on || c_r >= c_ar) $fatal(1, "km_xdma_bfm: R without a burst");
                if (rlast != (c_rb == cp_len[c_r] - 1)) $fatal(1, "km_xdma_bfm: RLAST wrong at beat %0d", c_rb);
                c2h_buf[cp_off[c_r] + c_rb] = rdata;
                if (rresp != 2'b00) c2h_err = c2h_err + 1;
                c_idle  = 0;
                c_first = rlast;
                if (rlast) begin
                    c_rb = 0;
                    c_r  = c_r + 1;
                end else c_rb = c_rb + 1;
            end
            if (c_on) begin
                c_idle = c_idle + 1;
                if (c_idle > BUDGET) $fatal(1, "km_xdma_bfm: read side made no progress for %0d cycles", BUDGET);
                if (!arvalid || arready) begin
                    arvalid <= 1'b0;
                    if (c_ar < cn && c_ar - c_r < max_out && go_p($urandom)) begin
                        araddr  <= c_addr + 22'(cp_off[c_ar] * 32);
                        arlen   <= 8'(cp_len[c_ar] - 1);
                        arsize  <= ax_size;
                        arburst <= ax_burst;
                        arvalid <= 1'b1;
                        c_ar = c_ar + 1;
                    end
                end
                if (c_r == cn) begin
                    c_on = 1'b0;
                    c_ack <= c_req;
                end
            end
            if (r_hold == 0) begin
                r_t   = 0;
                r_low = 1'b0;
            end else begin
                if (r_t == 0) begin
                    r_low = !r_low;
                    r_t   = r_low ? r_hold : $urandom_range(64, 1);
                end
                r_t = r_t - 1;
            end
            rready <= !r_block && !r_low && go_p($urandom);
        end
    end
endmodule

/* verilator lint_on BLKSEQ */
`default_nettype wire
