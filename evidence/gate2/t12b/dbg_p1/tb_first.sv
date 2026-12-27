// SPDX-License-Identifier: Apache-2.0
`timescale 1ns/1ps
module tbm; logic clk=0; always #2 clk=~clk; logic [63:0] a=0; wire [63:0] y0,y1,y2; localparam logic [63:0] C=64'hff51afd7ed558ccd;
 v_orig_net o(clk,a,y0); v_areg_net r(clk,a,y1); v_nopipe_net p(clk,a,y2); int w0=0,w1=0,w2=0,s0=0,s1=0,s2=0; logic [63:0] h[$];
 initial begin #200; // held inputs
  for(int i=0;i<3000;i++) begin @(posedge clk); #0.1 a={$urandom,$urandom}; repeat(12) @(posedge clk); #0.1; w0+=(y0!==a*C); w1+=(y1!==a*C); w2+=(y2!==a*C);
   if(i<3) $display("held a %h want %h orig %h", a, a*C, y0); end
  for(int b=0;b<64;b++) begin @(posedge clk); #0.1 a=64'd1<<b; repeat(12) @(posedge clk); #0.1; if(y0!==a*C) $display("bit %0d want %h got %h diff %h", b, a*C, y0, a*C-y0); end
  $display("HELD wrong: orig %0d areg %0d nopipe %0d of 3000", w0,w1,w2);
  for(int i=0;i<3020;i++) begin @(posedge clk); #0.1; if(i>20) begin s0+=(y0!==h[$-5]*C); s1+=(y1!==h[$-6]*C); s2+=(y2!==h[$]*C); end a={$urandom,$urandom}; h.push_back(a); end
  $display("STREAM wrong: orig %0d areg %0d nopipe %0d", s0,s1,s2); $finish; end
endmodule
