// SPDX-License-Identifier: Apache-2.0
// variants of the 64 x 64 -> 64 constant multiply, each 6 registers after the product
module v_orig(input wire clk, input wire [63:0] a, output wire [63:0] y);  // as km_hash
 (* use_dsp="yes" *) logic [63:0] m[6]; always_ff @(posedge clk) begin m[0] <= a*64'hff51afd7ed558ccd; for(int i=1;i<6;i++) m[i]<=m[i-1]; end assign y=m[5]; endmodule
module v_areg(input wire clk, input wire [63:0] a, output wire [63:0] y);  // operand registered first
 logic [63:0] r; (* use_dsp="yes" *) logic [63:0] m[6]; always_ff @(posedge clk) begin r<=a; m[0] <= r*64'hff51afd7ed558ccd; for(int i=1;i<6;i++) m[i]<=m[i-1]; end assign y=m[5]; endmodule
module v_nopipe(input wire clk, input wire [63:0] a, output wire [63:0] y); // one register only
 (* use_dsp="yes" *) logic [63:0] m; always_ff @(posedge clk) m <= a*64'hff51afd7ed558ccd; assign y=m; endmodule
