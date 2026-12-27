// SPDX-License-Identifier: Apache-2.0
// One small top, so that one synthesis answers for all: y[64*(R-1) +: 64] is mul_inferred with REGS = R, R = 1..7;
// y[64*7 +: 64] is mul_written with REGS = 6; y[64*8 +: 64] is mul_inferred with REGS = 6 and another constant. The hierarchy is kept so that no instance shares logic with another.
`default_nettype none
module repro (
    input  wire          clk,
    input  wire  [63:0]  a,
    output wire  [575:0] y
);
    for (genvar r = 1; r <= 7; r++) begin : g_inf
        (* keep_hierarchy = "yes" *) mul_inferred #(.REGS(r)) u (.clk, .a, .y(y[64*(r-1) +: 64]));
    end
    (* keep_hierarchy = "yes" *) mul_written #(.C(64'hff51afd7ed558ccd), .REGS(6)) u_wr (.clk, .a, .p(y[64*7 +: 64]));
    (* keep_hierarchy = "yes" *) mul_inferred #(.C(64'hc4ceb9fe1a85ec53), .REGS(6)) u_c2 (.clk, .a, .y(y[64*8 +: 64]));
endmodule
`default_nettype wire
