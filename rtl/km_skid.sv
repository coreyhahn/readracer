// SPDX-License-Identifier: Apache-2.0
// km_skid: 2-entry valid/ready register slice (skid buffer). Spec: docs/rtl.md §2.4.
//   Every output is a flip-flop: out_valid, out_data and in_ready break the valid, data and ready paths, so a link
//   can be cut anywhere (SLR crossings, rtl.md §11.2) without changing what crosses it. Full rate: one word per cycle
//   in and out. in_ready = fewer than 2 words held; out_valid = at least one held.

`default_nettype none

module km_skid #(
    parameter int WIDTH = 32
) (
    input  wire              clk,
    input  wire              rst_n,
    input  wire              in_valid,
    output logic             in_ready,
    input  wire  [WIDTH-1:0] in_data,
    output logic             out_valid,
    input  wire              out_ready,
    output logic [WIDTH-1:0] out_data
);
    logic             v1;        // the skid word d1 is held (then v0 is too)
    logic [WIDTH-1:0] d1;

    wire push = in_valid && in_ready;
    wire pop  = out_valid && out_ready;

    assign in_ready = !v1;

    // control (reset)
    always_ff @(posedge clk) begin
        if (!rst_n) begin
            out_valid <= 1'b0;
            v1        <= 1'b0;
        end else begin
            case ({push, pop})
                2'b01:   if (v1) v1 <= 1'b0; else out_valid <= 1'b0;   // pop only
                2'b10:   if (out_valid) v1 <= 1'b1; else out_valid <= 1'b1;  // push only
                default: ;                       // neither, or both (v1 is 0: a push needs in_ready)
            endcase
        end
    end

    // data (no reset)
    always_ff @(posedge clk) begin
        if (push && (pop || !out_valid)) out_data <= in_data;   // straight to the output register
        else if (pop && v1)              out_data <= d1;        // the skid word moves up
        if (push && !pop && out_valid)   d1 <= in_data;         // output busy: park in the skid register
    end

endmodule

`default_nettype wire
