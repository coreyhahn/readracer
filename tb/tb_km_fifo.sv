// SPDX-License-Identifier: Apache-2.0
// tb_km_fifo: km_fifo at DEPTH 2, 16 and 512, and km_skid, each against a reference queue (docs/rtl.md §2.4).
// Each harness runs CYCLES cycles of random in_valid / out_ready in phases of 1,000 cycles (random 50/50, fill
// 90/10, drain 10/90, stream 100/100, fill-and-hold 100/0, drain-and-hold 0/100), with one reset in the middle.
// Every cycle it checks in_ready, out_valid, count and the head word against the queue, and at the end that it
// pushed against a full FIFO and popped from an empty one (the full and empty edges were exercised).
// Drive and sample at negedge only (the lab's working rules, Verilator --timing).

`default_nettype none

// the checker harness lives in this file with the testbench that instantiates it
// verilator lint_off DECLFILENAME
module km_fifo_chk #(
    parameter int          DEPTH  = 16,
    parameter bit          SKID   = 1'b0,    // check km_skid (2 entries) instead of km_fifo
    parameter int          CYCLES = 100000,
    parameter logic [31:0] SEED   = 32'h1
) (
    input  wire  clk,
    output logic done,
    output int   words,       // words popped and checked
    output int   push_full,   // cycles with in_valid while full
    output int   pop_empty    // cycles with out_ready while empty
);
    localparam int WIDTH = 37;
    localparam int CAP   = SKID ? 2 : DEPTH;

    logic             rst_n, in_valid, in_ready, out_valid, out_ready;
    logic [WIDTH-1:0] in_data, out_data;
    logic [$clog2(CAP):0] count;

    if (SKID) begin : g_dut
        km_skid #(.WIDTH(WIDTH)) u_dut (
            .clk, .rst_n, .in_valid, .in_ready, .in_data, .out_valid, .out_ready, .out_data);
        assign count = '0;      // km_skid has no count output; not checked
    end else begin : g_dut
        km_fifo #(.WIDTH(WIDTH), .DEPTH(DEPTH)) u_dut (
            .clk, .rst_n, .in_valid, .in_ready, .in_data, .out_valid, .out_ready, .out_data, .count);
    end

    function automatic logic [31:0] xs32(input logic [31:0] x);
        logic [31:0] y;
        y = x ^ (x << 13);
        y = y ^ (y >> 17);
        return y ^ (y << 5);
    endfunction

    logic [WIDTH-1:0] q [$];   // the reference
    logic [31:0]      rng, seq;
    int               pin, pout;

    initial begin
        done = 1'b0; words = 0; push_full = 0; pop_empty = 0;
        rng = SEED; seq = 32'd0; pin = 50; pout = 50;
        rst_n = 1'b0; in_valid = 1'b0; out_ready = 1'b0; in_data = '0;
        repeat (4) @(negedge clk);
        rst_n = 1'b1;
        for (int cyc = 0; cyc < CYCLES; cyc++) begin
            @(negedge clk);
            // the outputs after the last edge must describe the reference
            if (in_ready !== (q.size() < CAP))
                $fatal(1, "DEPTH %0d SKID %0d cycle %0d: in_ready %b with %0d held", DEPTH, SKID, cyc, in_ready, q.size());
            if (out_valid !== (q.size() != 0))
                $fatal(1, "DEPTH %0d SKID %0d cycle %0d: out_valid %b with %0d held", DEPTH, SKID, cyc, out_valid, q.size());
            if (!SKID && int'(count) != q.size())
                $fatal(1, "DEPTH %0d cycle %0d: count %0d, reference %0d", DEPTH, cyc, count, q.size());
            if (out_valid && out_data !== q[0])
                $fatal(1, "DEPTH %0d SKID %0d cycle %0d: head %h, expected %h", DEPTH, SKID, cyc, out_data, q[0]);
            // one reset in the middle, with words held: everything is dropped
            if (cyc == CYCLES / 2) begin
                rst_n = 1'b0; in_valid = 1'b0; out_ready = 1'b0;
                @(negedge clk);
                @(negedge clk);
                q.delete();
                rst_n = 1'b1;
                continue;
            end
            if (cyc % 1000 == 0) begin
                rng = xs32(rng);
                case (rng % 6)
                    0: begin pin = 50;  pout = 50;  end
                    1: begin pin = 90;  pout = 10;  end
                    2: begin pin = 10;  pout = 90;  end
                    3: begin pin = 100; pout = 100; end
                    4: begin pin = 100; pout = 0;   end
                    default: begin pin = 0; pout = 100; end
                endcase
            end
            rng = xs32(rng);
            in_valid = (rng % 100) < pin;
            rng = xs32(rng);
            out_ready = (rng % 100) < pout;
            rng = xs32(rng);
            in_data = {rng[4:0], seq};
            // the transfers of the coming edge
            if (in_valid && !in_ready) push_full++;
            if (out_ready && !out_valid) pop_empty++;
            if (out_valid && out_ready) begin
                void'(q.pop_front());
                words++;
            end
            if (in_valid && in_ready) begin
                q.push_back(in_data);
                seq = seq + 32'd1;
            end
        end
        if (push_full == 0 || pop_empty == 0)
            $fatal(1, "DEPTH %0d SKID %0d: an edge was not exercised (push while full %0d, pop while empty %0d)",
                   DEPTH, SKID, push_full, pop_empty);
        done = 1'b1;
    end
endmodule
// verilator lint_on DECLFILENAME

module tb_km_fifo;
    logic clk = 1'b0;
    initial forever #2 clk = ~clk;

    localparam int CYCLES = 100000;
    logic [3:0] done;
    int w0, w1, w2, w3, f0, f1, f2, f3, e0, e1, e2, e3;

    km_fifo_chk #(.DEPTH(2),   .CYCLES(CYCLES), .SEED(32'h0000_0001)) c_d2   (.clk, .done(done[0]), .words(w0), .push_full(f0), .pop_empty(e0));
    km_fifo_chk #(.DEPTH(16),  .CYCLES(CYCLES), .SEED(32'h1234_5678)) c_d16  (.clk, .done(done[1]), .words(w1), .push_full(f1), .pop_empty(e1));
    km_fifo_chk #(.DEPTH(512), .CYCLES(CYCLES), .SEED(32'h9e37_79b9)) c_d512 (.clk, .done(done[2]), .words(w2), .push_full(f2), .pop_empty(e2));
    km_fifo_chk #(.SKID(1'b1), .CYCLES(CYCLES), .SEED(32'hdead_beef)) c_skid (.clk, .done(done[3]), .words(w3), .push_full(f3), .pop_empty(e3));

    initial begin
        int k;
        k = 0;
        while (done != 4'hf) begin
            @(negedge clk);
            k++;
            if (k > 2 * CYCLES) $fatal(1, "timeout: done = %b", done);
        end
        $display("km_fifo DEPTH 2:   %0d words, push while full %0d, pop while empty %0d", w0, f0, e0);
        $display("km_fifo DEPTH 16:  %0d words, push while full %0d, pop while empty %0d", w1, f1, e1);
        $display("km_fifo DEPTH 512: %0d words, push while full %0d, pop while empty %0d", w2, f2, e2);
        $display("km_skid:           %0d words, push while full %0d, pop while empty %0d", w3, f3, e3);
        $display("PASS tb_km_fifo 3 depths + km_skid, %0d cycles each, %0d words", CYCLES, w0 + w1 + w2 + w3);
        $finish;
    end
endmodule

`default_nettype wire
