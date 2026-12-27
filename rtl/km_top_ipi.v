// SPDX-License-Identifier: Apache-2.0
// Provenance: derived 2026-12-21 from cores/hbm_sweep/rtl/hs_port_ipi.v (the lab's own code): the wrapper pattern and the
//   interface attributes; the ports are km_top's.
// km_top_ipi: plain-Verilog wrapper for km_top (an IP Integrator module reference cannot have a SystemVerilog top,
//   filemgmt 56-195). Ports and attributes only, no logic. u_top/u_csr/calib_meta_reg is the target of
//   synth/constraints/km_shell_cdc.xdc: keep the instance name.
// m0..m3 are read-only AXI4 masters, one 64-byte beat per read (INCR; ARBURST is constant in km_top and is not brought out:
//   HAS_BURST 0). NUM_READ_THREADS is not declared here: synth/scripts/create_project.tcl sets it (KmReadThreads).

`default_nettype none

module km_top_ipi #(
    parameter [31:0] VERSION = 32'h0
) (
    (* X_INTERFACE_INFO = "xilinx.com:signal:clock:1.0 aclk CLK" *)
    (* X_INTERFACE_PARAMETER = "ASSOCIATED_BUSIF s_axil:s_axis:m_axis:m0:m1:m2:m3, ASSOCIATED_RESET aresetn" *)
    input  wire          aclk,
    (* X_INTERFACE_INFO = "xilinx.com:signal:reset:1.0 aresetn RST" *)
    (* X_INTERFACE_PARAMETER = "POLARITY ACTIVE_LOW" *)
    input  wire          aresetn,
    input  wire [3:0]    calib_in,
    output wire          eng_aborting,
    (* X_INTERFACE_INFO = "xilinx.com:interface:aximm:1.0 s_axil AWADDR" *)
    (* X_INTERFACE_PARAMETER = "PROTOCOL AXI4LITE, DATA_WIDTH 32, ADDR_WIDTH 16" *)
    input  wire [15:0]   s_axil_awaddr,
    (* X_INTERFACE_INFO = "xilinx.com:interface:aximm:1.0 s_axil AWVALID" *)
    input  wire          s_axil_awvalid,
    (* X_INTERFACE_INFO = "xilinx.com:interface:aximm:1.0 s_axil AWREADY" *)
    output wire          s_axil_awready,
    (* X_INTERFACE_INFO = "xilinx.com:interface:aximm:1.0 s_axil WDATA" *)
    input  wire [31:0]   s_axil_wdata,
    (* X_INTERFACE_INFO = "xilinx.com:interface:aximm:1.0 s_axil WSTRB" *)
    input  wire [3:0]    s_axil_wstrb,
    (* X_INTERFACE_INFO = "xilinx.com:interface:aximm:1.0 s_axil WVALID" *)
    input  wire          s_axil_wvalid,
    (* X_INTERFACE_INFO = "xilinx.com:interface:aximm:1.0 s_axil WREADY" *)
    output wire          s_axil_wready,
    (* X_INTERFACE_INFO = "xilinx.com:interface:aximm:1.0 s_axil BRESP" *)
    output wire [1:0]    s_axil_bresp,
    (* X_INTERFACE_INFO = "xilinx.com:interface:aximm:1.0 s_axil BVALID" *)
    output wire          s_axil_bvalid,
    (* X_INTERFACE_INFO = "xilinx.com:interface:aximm:1.0 s_axil BREADY" *)
    input  wire          s_axil_bready,
    (* X_INTERFACE_INFO = "xilinx.com:interface:aximm:1.0 s_axil ARADDR" *)
    input  wire [15:0]   s_axil_araddr,
    (* X_INTERFACE_INFO = "xilinx.com:interface:aximm:1.0 s_axil ARVALID" *)
    input  wire          s_axil_arvalid,
    (* X_INTERFACE_INFO = "xilinx.com:interface:aximm:1.0 s_axil ARREADY" *)
    output wire          s_axil_arready,
    (* X_INTERFACE_INFO = "xilinx.com:interface:aximm:1.0 s_axil RDATA" *)
    output wire [31:0]   s_axil_rdata,
    (* X_INTERFACE_INFO = "xilinx.com:interface:aximm:1.0 s_axil RRESP" *)
    output wire [1:0]    s_axil_rresp,
    (* X_INTERFACE_INFO = "xilinx.com:interface:aximm:1.0 s_axil RVALID" *)
    output wire          s_axil_rvalid,
    (* X_INTERFACE_INFO = "xilinx.com:interface:aximm:1.0 s_axil RREADY" *)
    input  wire          s_axil_rready,
    (* X_INTERFACE_INFO = "xilinx.com:interface:axis:1.0 s_axis TDATA" *)
    (* X_INTERFACE_PARAMETER = "TDATA_NUM_BYTES 32, HAS_TKEEP 1, HAS_TLAST 1, HAS_TREADY 1" *)
    input  wire [255:0]  s_axis_tdata,
    (* X_INTERFACE_INFO = "xilinx.com:interface:axis:1.0 s_axis TKEEP" *)
    input  wire [31:0]   s_axis_tkeep,
    (* X_INTERFACE_INFO = "xilinx.com:interface:axis:1.0 s_axis TLAST" *)
    input  wire          s_axis_tlast,
    (* X_INTERFACE_INFO = "xilinx.com:interface:axis:1.0 s_axis TVALID" *)
    input  wire          s_axis_tvalid,
    (* X_INTERFACE_INFO = "xilinx.com:interface:axis:1.0 s_axis TREADY" *)
    output wire          s_axis_tready,
    (* X_INTERFACE_INFO = "xilinx.com:interface:axis:1.0 m_axis TDATA" *)
    (* X_INTERFACE_PARAMETER = "TDATA_NUM_BYTES 32, HAS_TKEEP 1, HAS_TLAST 1, HAS_TREADY 1" *)
    output wire [255:0]  m_axis_tdata,
    (* X_INTERFACE_INFO = "xilinx.com:interface:axis:1.0 m_axis TKEEP" *)
    output wire [31:0]   m_axis_tkeep,
    (* X_INTERFACE_INFO = "xilinx.com:interface:axis:1.0 m_axis TLAST" *)
    output wire          m_axis_tlast,
    (* X_INTERFACE_INFO = "xilinx.com:interface:axis:1.0 m_axis TVALID" *)
    output wire          m_axis_tvalid,
    (* X_INTERFACE_INFO = "xilinx.com:interface:axis:1.0 m_axis TREADY" *)
    input  wire          m_axis_tready,
    (* X_INTERFACE_INFO = "xilinx.com:interface:aximm:1.0 m0 ARADDR" *)
    (* X_INTERFACE_PARAMETER = "PROTOCOL AXI4, READ_WRITE_MODE READ_ONLY, DATA_WIDTH 512, ADDR_WIDTH 34, ID_WIDTH 6, NUM_READ_OUTSTANDING 64, MAX_BURST_LENGTH 1, SUPPORTS_NARROW_BURST 0, HAS_BURST 0" *)
    output wire [33:0]   m0_araddr,
    (* X_INTERFACE_INFO = "xilinx.com:interface:aximm:1.0 m0 ARLEN" *)
    output wire [7:0]    m0_arlen,
    (* X_INTERFACE_INFO = "xilinx.com:interface:aximm:1.0 m0 ARSIZE" *)
    output wire [2:0]    m0_arsize,
    (* X_INTERFACE_INFO = "xilinx.com:interface:aximm:1.0 m0 ARID" *)
    output wire [5:0]    m0_arid,
    (* X_INTERFACE_INFO = "xilinx.com:interface:aximm:1.0 m0 ARVALID" *)
    output wire          m0_arvalid,
    (* X_INTERFACE_INFO = "xilinx.com:interface:aximm:1.0 m0 ARREADY" *)
    input  wire          m0_arready,
    (* X_INTERFACE_INFO = "xilinx.com:interface:aximm:1.0 m0 RID" *)
    input  wire [5:0]    m0_rid,
    (* X_INTERFACE_INFO = "xilinx.com:interface:aximm:1.0 m0 RDATA" *)
    input  wire [511:0]  m0_rdata,
    (* X_INTERFACE_INFO = "xilinx.com:interface:aximm:1.0 m0 RRESP" *)
    input  wire [1:0]    m0_rresp,
    (* X_INTERFACE_INFO = "xilinx.com:interface:aximm:1.0 m0 RLAST" *)
    input  wire          m0_rlast,
    (* X_INTERFACE_INFO = "xilinx.com:interface:aximm:1.0 m0 RVALID" *)
    input  wire          m0_rvalid,
    (* X_INTERFACE_INFO = "xilinx.com:interface:aximm:1.0 m0 RREADY" *)
    output wire          m0_rready,
    (* X_INTERFACE_INFO = "xilinx.com:interface:aximm:1.0 m1 ARADDR" *)
    (* X_INTERFACE_PARAMETER = "PROTOCOL AXI4, READ_WRITE_MODE READ_ONLY, DATA_WIDTH 512, ADDR_WIDTH 34, ID_WIDTH 6, NUM_READ_OUTSTANDING 64, MAX_BURST_LENGTH 1, SUPPORTS_NARROW_BURST 0, HAS_BURST 0" *)
    output wire [33:0]   m1_araddr,
    (* X_INTERFACE_INFO = "xilinx.com:interface:aximm:1.0 m1 ARLEN" *)
    output wire [7:0]    m1_arlen,
    (* X_INTERFACE_INFO = "xilinx.com:interface:aximm:1.0 m1 ARSIZE" *)
    output wire [2:0]    m1_arsize,
    (* X_INTERFACE_INFO = "xilinx.com:interface:aximm:1.0 m1 ARID" *)
    output wire [5:0]    m1_arid,
    (* X_INTERFACE_INFO = "xilinx.com:interface:aximm:1.0 m1 ARVALID" *)
    output wire          m1_arvalid,
    (* X_INTERFACE_INFO = "xilinx.com:interface:aximm:1.0 m1 ARREADY" *)
    input  wire          m1_arready,
    (* X_INTERFACE_INFO = "xilinx.com:interface:aximm:1.0 m1 RID" *)
    input  wire [5:0]    m1_rid,
    (* X_INTERFACE_INFO = "xilinx.com:interface:aximm:1.0 m1 RDATA" *)
    input  wire [511:0]  m1_rdata,
    (* X_INTERFACE_INFO = "xilinx.com:interface:aximm:1.0 m1 RRESP" *)
    input  wire [1:0]    m1_rresp,
    (* X_INTERFACE_INFO = "xilinx.com:interface:aximm:1.0 m1 RLAST" *)
    input  wire          m1_rlast,
    (* X_INTERFACE_INFO = "xilinx.com:interface:aximm:1.0 m1 RVALID" *)
    input  wire          m1_rvalid,
    (* X_INTERFACE_INFO = "xilinx.com:interface:aximm:1.0 m1 RREADY" *)
    output wire          m1_rready,
    (* X_INTERFACE_INFO = "xilinx.com:interface:aximm:1.0 m2 ARADDR" *)
    (* X_INTERFACE_PARAMETER = "PROTOCOL AXI4, READ_WRITE_MODE READ_ONLY, DATA_WIDTH 512, ADDR_WIDTH 34, ID_WIDTH 6, NUM_READ_OUTSTANDING 64, MAX_BURST_LENGTH 1, SUPPORTS_NARROW_BURST 0, HAS_BURST 0" *)
    output wire [33:0]   m2_araddr,
    (* X_INTERFACE_INFO = "xilinx.com:interface:aximm:1.0 m2 ARLEN" *)
    output wire [7:0]    m2_arlen,
    (* X_INTERFACE_INFO = "xilinx.com:interface:aximm:1.0 m2 ARSIZE" *)
    output wire [2:0]    m2_arsize,
    (* X_INTERFACE_INFO = "xilinx.com:interface:aximm:1.0 m2 ARID" *)
    output wire [5:0]    m2_arid,
    (* X_INTERFACE_INFO = "xilinx.com:interface:aximm:1.0 m2 ARVALID" *)
    output wire          m2_arvalid,
    (* X_INTERFACE_INFO = "xilinx.com:interface:aximm:1.0 m2 ARREADY" *)
    input  wire          m2_arready,
    (* X_INTERFACE_INFO = "xilinx.com:interface:aximm:1.0 m2 RID" *)
    input  wire [5:0]    m2_rid,
    (* X_INTERFACE_INFO = "xilinx.com:interface:aximm:1.0 m2 RDATA" *)
    input  wire [511:0]  m2_rdata,
    (* X_INTERFACE_INFO = "xilinx.com:interface:aximm:1.0 m2 RRESP" *)
    input  wire [1:0]    m2_rresp,
    (* X_INTERFACE_INFO = "xilinx.com:interface:aximm:1.0 m2 RLAST" *)
    input  wire          m2_rlast,
    (* X_INTERFACE_INFO = "xilinx.com:interface:aximm:1.0 m2 RVALID" *)
    input  wire          m2_rvalid,
    (* X_INTERFACE_INFO = "xilinx.com:interface:aximm:1.0 m2 RREADY" *)
    output wire          m2_rready,
    (* X_INTERFACE_INFO = "xilinx.com:interface:aximm:1.0 m3 ARADDR" *)
    (* X_INTERFACE_PARAMETER = "PROTOCOL AXI4, READ_WRITE_MODE READ_ONLY, DATA_WIDTH 512, ADDR_WIDTH 34, ID_WIDTH 6, NUM_READ_OUTSTANDING 64, MAX_BURST_LENGTH 1, SUPPORTS_NARROW_BURST 0, HAS_BURST 0" *)
    output wire [33:0]   m3_araddr,
    (* X_INTERFACE_INFO = "xilinx.com:interface:aximm:1.0 m3 ARLEN" *)
    output wire [7:0]    m3_arlen,
    (* X_INTERFACE_INFO = "xilinx.com:interface:aximm:1.0 m3 ARSIZE" *)
    output wire [2:0]    m3_arsize,
    (* X_INTERFACE_INFO = "xilinx.com:interface:aximm:1.0 m3 ARID" *)
    output wire [5:0]    m3_arid,
    (* X_INTERFACE_INFO = "xilinx.com:interface:aximm:1.0 m3 ARVALID" *)
    output wire          m3_arvalid,
    (* X_INTERFACE_INFO = "xilinx.com:interface:aximm:1.0 m3 ARREADY" *)
    input  wire          m3_arready,
    (* X_INTERFACE_INFO = "xilinx.com:interface:aximm:1.0 m3 RID" *)
    input  wire [5:0]    m3_rid,
    (* X_INTERFACE_INFO = "xilinx.com:interface:aximm:1.0 m3 RDATA" *)
    input  wire [511:0]  m3_rdata,
    (* X_INTERFACE_INFO = "xilinx.com:interface:aximm:1.0 m3 RRESP" *)
    input  wire [1:0]    m3_rresp,
    (* X_INTERFACE_INFO = "xilinx.com:interface:aximm:1.0 m3 RLAST" *)
    input  wire          m3_rlast,
    (* X_INTERFACE_INFO = "xilinx.com:interface:aximm:1.0 m3 RVALID" *)
    input  wire          m3_rvalid,
    (* X_INTERFACE_INFO = "xilinx.com:interface:aximm:1.0 m3 RREADY" *)
    output wire          m3_rready
);

    km_top #(.VERSION(VERSION)) u_top (
        .clk(aclk), .rst_n(aresetn),
        .calib_in(calib_in),
        .eng_aborting(eng_aborting),
        .s_axil_awaddr(s_axil_awaddr),
        .s_axil_awvalid(s_axil_awvalid),
        .s_axil_awready(s_axil_awready),
        .s_axil_wdata(s_axil_wdata),
        .s_axil_wstrb(s_axil_wstrb),
        .s_axil_wvalid(s_axil_wvalid),
        .s_axil_wready(s_axil_wready),
        .s_axil_bresp(s_axil_bresp),
        .s_axil_bvalid(s_axil_bvalid),
        .s_axil_bready(s_axil_bready),
        .s_axil_araddr(s_axil_araddr),
        .s_axil_arvalid(s_axil_arvalid),
        .s_axil_arready(s_axil_arready),
        .s_axil_rdata(s_axil_rdata),
        .s_axil_rresp(s_axil_rresp),
        .s_axil_rvalid(s_axil_rvalid),
        .s_axil_rready(s_axil_rready),
        .s_axis_tdata(s_axis_tdata),
        .s_axis_tkeep(s_axis_tkeep),
        .s_axis_tlast(s_axis_tlast),
        .s_axis_tvalid(s_axis_tvalid),
        .s_axis_tready(s_axis_tready),
        .m_axis_tdata(m_axis_tdata),
        .m_axis_tkeep(m_axis_tkeep),
        .m_axis_tlast(m_axis_tlast),
        .m_axis_tvalid(m_axis_tvalid),
        .m_axis_tready(m_axis_tready),
        .m0_araddr(m0_araddr),
        .m0_arlen(m0_arlen),
        .m0_arsize(m0_arsize),
        .m0_arid(m0_arid),
        .m0_arvalid(m0_arvalid),
        .m0_arready(m0_arready),
        .m0_rid(m0_rid),
        .m0_rdata(m0_rdata),
        .m0_rresp(m0_rresp),
        .m0_rlast(m0_rlast),
        .m0_rvalid(m0_rvalid),
        .m0_rready(m0_rready),
        .m1_araddr(m1_araddr),
        .m1_arlen(m1_arlen),
        .m1_arsize(m1_arsize),
        .m1_arid(m1_arid),
        .m1_arvalid(m1_arvalid),
        .m1_arready(m1_arready),
        .m1_rid(m1_rid),
        .m1_rdata(m1_rdata),
        .m1_rresp(m1_rresp),
        .m1_rlast(m1_rlast),
        .m1_rvalid(m1_rvalid),
        .m1_rready(m1_rready),
        .m2_araddr(m2_araddr),
        .m2_arlen(m2_arlen),
        .m2_arsize(m2_arsize),
        .m2_arid(m2_arid),
        .m2_arvalid(m2_arvalid),
        .m2_arready(m2_arready),
        .m2_rid(m2_rid),
        .m2_rdata(m2_rdata),
        .m2_rresp(m2_rresp),
        .m2_rlast(m2_rlast),
        .m2_rvalid(m2_rvalid),
        .m2_rready(m2_rready),
        .m3_araddr(m3_araddr),
        .m3_arlen(m3_arlen),
        .m3_arsize(m3_arsize),
        .m3_arid(m3_arid),
        .m3_arvalid(m3_arvalid),
        .m3_arready(m3_arready),
        .m3_rid(m3_rid),
        .m3_rdata(m3_rdata),
        .m3_rresp(m3_rresp),
        .m3_rlast(m3_rlast),
        .m3_rvalid(m3_rvalid),
        .m3_rready(m3_rready),
        .m0_arburst(),
        .m1_arburst(),
        .m2_arburst(),
        .m3_arburst()
    );

endmodule

`default_nettype wire
