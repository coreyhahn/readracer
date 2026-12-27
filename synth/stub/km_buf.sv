// SPDX-License-Identifier: Apache-2.0
// km_buf port stub (kmer Gate 2 Task 5): the exact ports of docs/rtl.md, no logic. Used only by KM_STUB=1 (synth/scripts/
//   elab_ipi.tcl and create_project.tcl), to check the wrappers and the block design without the RTL. A project made
//   with it is marked and build.tcl refuses it.
`default_nettype none
(* black_box *)
module km_buf #(
    parameter int          IN_LG    = 16,
    parameter int          OUT_LG   = 15,
    parameter logic [31:0] PTR_INIT = 32'h0
) (
    input  wire          clk,
    input  wire          rst_n,
    input  wire          eng_aborting,
    input  wire [11:0]   s_axil_awaddr,
    input  wire          s_axil_awvalid,
    output wire          s_axil_awready,
    input  wire [31:0]   s_axil_wdata,
    input  wire [3:0]    s_axil_wstrb,
    input  wire          s_axil_wvalid,
    output wire          s_axil_wready,
    output wire [1:0]    s_axil_bresp,
    output wire          s_axil_bvalid,
    input  wire          s_axil_bready,
    input  wire [11:0]   s_axil_araddr,
    input  wire          s_axil_arvalid,
    output wire          s_axil_arready,
    output wire [31:0]   s_axil_rdata,
    output wire [1:0]    s_axil_rresp,
    output wire          s_axil_rvalid,
    input  wire          s_axil_rready,
    input  wire [21:0]   s_axi_awaddr,
    input  wire [7:0]    s_axi_awlen,
    input  wire [2:0]    s_axi_awsize,
    input  wire [1:0]    s_axi_awburst,
    input  wire          s_axi_awvalid,
    output wire          s_axi_awready,
    input  wire [255:0]  s_axi_wdata,
    input  wire [31:0]   s_axi_wstrb,
    input  wire          s_axi_wlast,
    input  wire          s_axi_wvalid,
    output wire          s_axi_wready,
    output wire [1:0]    s_axi_bresp,
    output wire          s_axi_bvalid,
    input  wire          s_axi_bready,
    input  wire [21:0]   s_axi_araddr,
    input  wire [7:0]    s_axi_arlen,
    input  wire [2:0]    s_axi_arsize,
    input  wire [1:0]    s_axi_arburst,
    input  wire          s_axi_arvalid,
    output wire          s_axi_arready,
    output wire [255:0]  s_axi_rdata,
    output wire [1:0]    s_axi_rresp,
    output wire          s_axi_rlast,
    output wire          s_axi_rvalid,
    input  wire          s_axi_rready,
    output wire [255:0]  o_tdata,
    output wire [31:0]   o_tkeep,
    output wire          o_tlast,
    output wire          o_tvalid,
    input  wire          o_tready,
    input  wire [255:0]  i_tdata,
    input  wire [31:0]   i_tkeep,
    input  wire          i_tlast,
    input  wire          i_tvalid,
    output wire          i_tready
);
endmodule
`default_nettype wire
