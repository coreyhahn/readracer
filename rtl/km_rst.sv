// SPDX-License-Identifier: Apache-2.0
// km_rst: the registered reset tree of km_top (kmer Gate 2 Task 2, carry I2; docs/rtl.md §2.5 "Recovery").
//   One registered root (rst_n and not force_rst), then N registered copies, one per reset group, so no reset net is
//   combinational from a port or from the abort FSM and none spans the engine. dont_touch keeps Vivado from merging the
//   copies (they are equivalent registers) or replacing them by one global buffer net.
//   Assertion and release both reach every out_rst_n[i] 2 cycles after the input, all copies in the same cycle.
//   Both start at 0 (configuration value), so the engine is in reset from the first clock edge on.
//   Synchronous reset throughout: rst_n comes from the shell's reset logic in the same clock domain.

`default_nettype none

module km_rst #(
    parameter int N = 1
) (
    input  wire          clk,
    input  wire          rst_n,
    input  wire          force_rst,      // 1: reset the copies while rst_n is 1 (the abort)
    output logic [N-1:0] out_rst_n
);
    (* dont_touch = "true" *) logic         root_q = 1'b0;
    (* dont_touch = "true" *) logic [N-1:0] copy_q = '0;

    always_ff @(posedge clk) begin
        root_q <= rst_n && !force_rst;
        copy_q <= {N{root_q}};
    end

    assign out_rst_n = copy_q;

endmodule

`default_nettype wire
