// SPDX-License-Identifier: Apache-2.0
// The same testbench runs on the RTL and on the netlist; the reference is the simulator's own a * C.
// Inputs change and outputs are read at the falling edge. Latency d: the output after d rising edges.
//   held    a stays for 20 cycles, then the output is read
//   stream  a new random a every cycle; right at the latency the RTL has, and at any latency from 1 to 12
//   PULSE   one limb (17 bits of a) non-zero for one cycle, zeros around it: every non-zero output (decode.py)
`timescale 1ns/1ps
module tb;
    localparam int V = 9;                                       // the instances of repro.sv, in its order
    localparam int N = 3000;
    logic clk = 0;
    always #2 clk = ~clk;
    logic [63:0] a = 0, h [N], s;
    wire [64*V-1:0] y;
    repro dut (.clk(clk), .a(a), .y(y));
    int held [V], hit [V][13], lat, best, wrong = 0;
    function automatic logic [63:0] mul(input int v, input logic [63:0] x);
        return x * (v == 8 ? 64'hc4ceb9fe1a85ec53 : 64'hff51afd7ed558ccd);
    endfunction
    initial begin
        #202;                                                   // past the 100 ns global reset of glbl.v
        for (int n = 0; n < 500; n++) begin
            @(negedge clk) a = {$urandom, $urandom};
            repeat (20) @(negedge clk);
            for (int v = 0; v < V; v++) held[v] += int'(y[64*v +: 64] === mul(v, a));
        end
        for (int n = 0; n < N; n++) begin
            @(negedge clk);
            if (n >= 20) for (int v = 0; v < V; v++) for (int d = 1; d <= 12; d++)
                hit[v][d] += int'(y[64*v +: 64] === mul(v, h[n-d]));
            a = {$urandom, $urandom}; h[n] = a;
        end
        for (int v = 0; v < V; v++) begin
            lat = v >= 7 ? 6 : v + 1; best = 0; wrong += int'(hit[v][lat] != N - 20);
            for (int d = 1; d <= 12; d++) if (hit[v][d] > best) best = hit[v][d];
            $display("RESULT %0s REGS %0d: held %0d of 500 right; stream %0d of %0d right at latency %0d, best of latencies 1-12: %0d",
                     v == 7 ? "written" : v == 8 ? "inferred, second constant," : "inferred", lat, held[v], hit[v][lat], N - 20, lat, best);
        end
        $display("SUMMARY %0d of %0d instances wrong on a stream", wrong, V);
        for (int limb = 0; limb < 4; limb++) for (int k = 0; k < 3; k++) begin
            a = 0; repeat (20) @(negedge clk);
            s = 64'($urandom & (limb == 3 ? 32'h1fff : 32'h1ffff)) << (17 * limb);
            a = s; @(negedge clk); a = 0;
            for (int d = 1; d <= 14; d++) begin
                for (int v = 0; v < V; v++)
                    if (y[64*v +: 64] !== 64'd0) $display("PULSE %0d %0d %h %0d %h", v, limb, s, d, y[64*v +: 64]);
                @(negedge clk);
            end
        end
        $display("END");
        $finish;
    end
endmodule
