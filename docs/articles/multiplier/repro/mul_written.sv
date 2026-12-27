// SPDX-License-Identifier: Apache-2.0
// Copy of cores/kmer/rtl/km_mulc64.sv under another name, so that this directory stands alone.
// mul_written: p = (a * C) mod 2^64, REGS cycles after a, one per cycle, no reset. a = {12, 26, 26} bits and
// C = {13, 17, 17, 17} bits give the eight partial products below 2^64 (each fits one DSP48E2 as 27 x 18 signed);
// product register, a second one, then a three-level adder tree in fabric and REGS - 5 plain registers.

`default_nettype none

module mul_written #(
    parameter logic [63:0] C    = 64'd1,
    parameter int          REGS = 6           // >= 5
) (
    input  wire         clk,
    input  wire  [63:0] a,
    output logic [63:0] p
);
    localparam int NP = 8;
    localparam int AI [NP] = '{0, 0, 0, 0, 1, 1, 1, 2};      // limb of a (26 bits each)
    localparam int CI [NP] = '{0, 1, 2, 3, 0, 1, 2, 0};      // limb of C (17 bits each)

    logic [63:0] pp [NP];                                    // partial products at their weight
    for (genvar g = 0; g < NP; g++) begin : g_pp
        localparam int          SH = 26 * AI[g] + 17 * CI[g];
        localparam logic [16:0] CL = 17'(C >> (17 * CI[g]));
        (* use_dsp = "yes" *) logic [42:0] m0;
        logic [42:0] m1;
        wire  [25:0] al = 26'(a >> (26 * AI[g]));
        always_ff @(posedge clk) begin
            m0 <= 43'(al) * 43'(CL);
            m1 <= m0;
        end
        assign pp[g] = 64'(m1) << SH;
    end

    (* use_dsp = "no" *) logic [63:0] s4 [4];
    (* use_dsp = "no" *) logic [63:0] s2 [2];
    (* use_dsp = "no" *) logic [63:0] s1 [REGS-4];
    always_ff @(posedge clk) begin
        for (int i = 0; i < 4; i++) s4[i] <= pp[i] + pp[i+4];
        for (int i = 0; i < 2; i++) s2[i] <= s4[i] + s4[i+2];
        s1[0] <= s2[0] + s2[1];
        for (int i = 1; i < REGS - 4; i++) s1[i] <= s1[i-1];
    end
    assign p = s1[REGS-5];
endmodule

`default_nettype wire
