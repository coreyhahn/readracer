// SPDX-License-Identifier: Apache-2.0
`timescale 1ns/1ps
module tbm; logic clk=0; always #2 clk=~clk; logic [63:0] a=0; wire [63:0] y[3]; localparam logic [63:0] C=64'hff51afd7ed558ccd;
 v_orig_net o(clk,a,y[0]); v_areg_net r(clk,a,y[1]); v_nopipe_net p(clk,a,y[2]); int hit[3][10]; logic [63:0] h[$];
 // drive and sample at negedge; hit[v][d] = outputs equal to the product of the input d edges ago
 initial begin #202; for(int i=0;i<3000;i++) begin @(negedge clk); if(i>20) for(int v=0;v<3;v++) for(int d=0;d<10;d++) hit[v][d]+=(y[v]===h[h.size()-1-d]*C); a={$urandom,$urandom}; h.push_back(a); end
  for(int v=0;v<3;v++) for(int d=0;d<10;d++) if(hit[v][d]) $display("STREAM v%0d latency %0d: %0d of 2979 right",v,d+1,hit[v][d]); $display("END"); $finish; end
endmodule
