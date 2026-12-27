`timescale 1ns/1ps
// `N`: netlist module (renamed *_net) beside the RTL, same inputs; hash and home also against direct arithmetic.
module tb; import km_pkg::*;
  logic clk=0; always #2 clk=~clk; logic rst_n=0; int n=0, bad=0, badr=0; logic v=0; logic [63:0] k=0; logic [8:0] tg=0;
  wire ra, rb, va, vb; logic [63:0] q[$];
  function automatic logic [63:0] fm(input logic [63:0] x); x^=x>>33; x*=64'hff51afd7ed558ccd; x^=x>>33; x*=64'hc4ceb9fe1a85ec53; x^=x>>33; return x; endfunction
`ifdef HASH
  wire [63:0] ha,hb; wire [8:0] ta,tb_;
  km_hash a(.clk,.rst_n,.in_valid(v),.in_ready(ra),.in_key(k),.in_tag(tg),.out_valid(va),.out_ready(1'b1),.out_hc(ha),.out_tag(ta));
  km_hash_net b(.clk,.rst_n,.in_valid(v),.in_ready(rb),.in_key(k),.in_tag(tg),.out_valid(vb),.out_ready(1'b1),.out_hc(hb),.out_tag(tb_));
  wire [63:0] ea = q.size()? fm(q[0]) : 0;
  wire [72:0] oa={ha,ta}, ob={hb,tb_}; wire rtlbad = ha !== fm(q[0]);
`else
  localparam logic [63:0] C64=64'd4000000000; wire [31:0] ho,hn,ka,kb; wire [1:0] ca,cb; wire [25:0] la,lb; wire [3:0] fa,fb; wire [8:0] ta,tb_;
  km_home a(.clk,.rst_n,.C(32'd4000000000),.M(64'd4611686018),.VMASK(32'd65535),.L1(28'd62500000),.L2(28'd125000000),.L3(28'd187500000),.in_valid(v),.in_ready(ra),.in_hc(k),.in_tag(tg),.out_valid(va),.out_ready(1'b1),.out_home(ho),.out_channel(ca),.out_local_line(la),.out_off(fa),.out_keyfield(ka),.out_tag(ta));
  km_home_net b(.clk,.rst_n,.C(32'd4000000000),.M(64'd4611686018),.VMASK(32'd65535),.L1(28'd62500000),.L2(28'd125000000),.L3(28'd187500000),.in_valid(v),.in_ready(rb),.in_hc(k),.in_tag(tg),.out_valid(vb),.out_ready(1'b1),.out_home(hn),.out_channel(cb),.out_local_line(lb),.out_off(fb),.out_keyfield(kb),.out_tag(tb_));
  wire [104:0] oa={ho,ca,la,fa,ka,ta}, ob={hn,cb,lb,fb,kb,tb_}; wire rtlbad = ho !== 32'(q[0] % C64);
`endif
  always @(negedge clk) if (rst_n) begin
    if (va!==vb || ra!==rb) begin bad++; if (bad<4) $display("CTRL differs va %b vb %b ra %b rb %b", va,vb,ra,rb); end
    if (va) begin n++; if (rtlbad) begin badr++; if (badr<4) $display("RTL WRONG in %h home %0d want %0d", q[0], oa[104:73], q[0] % 64'd4000000000); end
      if (oa!==ob) begin bad++; if (bad<6) $display("NETLIST DIFFERS in %h rtl %h net %h", q[0],oa,ob); end
      void'(q.pop_front()); end
    if (n>=20000) begin $display("RESULT n %0d rtl_wrong %0d netlist_wrong %0d", n,badr,bad); $finish; end
    if (v && ra) q.push_back(k);   // accepted at the next posedge: v, k held until then
  end
  always @(posedge clk) if (rst_n) begin #0.1; v = ($urandom%4)!=0; k = {$urandom,$urandom}; tg=$urandom; end
  initial begin #200; @(posedge clk); #0.1 rst_n=1; #2000000 $display("TIMEOUT n %0d",n); $finish; end
endmodule
