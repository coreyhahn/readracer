// SPDX-License-Identifier: Apache-2.0
// The trigger: a 64 x 64 -> 64 bit constant multiply, then REGS - 1 plain registers for the tool to pull into the
// DSP blocks. y must equal (a * C) mod 2^64, REGS clock edges after a.
`default_nettype none
module mul_inferred #(
    parameter logic [63:0] C    = 64'hff51afd7ed558ccd,
    parameter int          REGS = 6
) (
    input  wire         clk,
    input  wire  [63:0] a,
    output wire  [63:0] y
);
    (* use_dsp = "yes" *) logic [63:0] m [REGS];
    always_ff @(posedge clk) begin
        m[0] <= a * C;
        for (int i = 1; i < REGS; i++) m[i] <= m[i-1];
    end
    assign y = m[REGS-1];
endmodule
`default_nettype wire
