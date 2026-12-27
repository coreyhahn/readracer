`timescale 1ns/1ps
module tbh; logic clk=0; always #2 clk=~clk; logic rst_n=0,v=0; logic [63:0] k=0; wire ra,rb,va,vb; wire [63:0] ha,hb; wire [8:0] ta,tb_; int n[3],w[3]; int gap; logic [63:0] hist[$];
 km_hash a(.clk,.rst_n,.in_valid(v),.in_ready(ra),.in_key(k),.in_tag(9'd5),.out_valid(va),.out_ready(1'b1),.out_hc(ha),.out_tag(ta));
 km_hash_net b(.clk,.rst_n,.in_valid(v),.in_ready(rb),.in_key(k),.in_tag(9'd5),.out_valid(vb),.out_ready(1'b1),.out_hc(hb),.out_tag(tb_));
 int ph=0; always @(negedge clk) if (va) begin n[ph]++; w[ph]+=(ha!==hb || !vb); end
 initial begin #202; @(negedge clk) rst_n=1; repeat(5) @(negedge clk);
  // phase 0: key held 30 cycles around its valid; 1: key random every cycle, valid 1 in 30; 2: key back to back
  for(int i=0;i<500;i++) begin k={$urandom,$urandom}; repeat(20) @(negedge clk); v=1; @(negedge clk); v=0; repeat(20) @(negedge clk); end ph=1;
  for(int i=0;i<15000;i++) begin k={$urandom,$urandom}; v=(i%30)==0 && i<14900; @(negedge clk); end v=0; ph=2;
  for(int i=0;i<3000;i++) begin k={$urandom,$urandom}; v=1; @(negedge clk); end v=0; repeat(30) @(negedge clk);
  $display("HASH wrong: held %0d/%0d, sparse %0d/%0d, streaming %0d/%0d", w[0],n[0],w[1],n[1],w[2],n[2]); $finish; end
endmodule
