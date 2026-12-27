// SPDX-License-Identifier: Apache-2.0
// OOC wrapper (Task 12): one km_vote engine on read port A of one km_parent_ram copy, as km_top wires them
// (docs/rtl.md §7.4), so the parent-RAM read data -> km_vote paths are timed together. Port B idle. Not RTL of the core.
`default_nettype none
module km_vote_ooc
    import km_pkg::*;
(
    input  wire                     clk,
    input  wire                     rst_n,
    input  wire                     in_valid,
    output logic                    in_ready,
    input  wire vote_req_t          in_req,
    input  wire  [LANE_W-1:0]       in_lane,
    output logic                    out_valid,
    input  wire                     out_ready,
    output call_body_t              out_call,
    output logic [LANE_W-1:0]       out_lane,
    input  wire  [CNT_W-1:0]        min_hit_groups,
    input  wire  [NODE_BITS:0]      node_count,
    input  wire                     err_clr,
    output logic                    taxon_err,
    output logic                    depth_err,
    input  wire                     wr_en,
    input  wire  [NODE_BITS-1:0]    wr_addr,
    input  wire  [NODE_BITS-1:0]    wr_data
);
    logic                 pr_en;
    logic [NODE_BITS-1:0] pr_addr, pr_data, rd_b;
    km_vote #(.P(4)) u_vote (.*);
    km_parent_ram #(.P(4)) u_pram (
        .clk, .wr_en, .wr_addr, .wr_data,
        .rd_en_a(pr_en), .rd_addr_a(pr_addr), .rd_data_a(pr_data),
        .rd_en_b(1'b0), .rd_addr_b('0), .rd_data_b(rd_b));
    // verilator lint_off UNUSEDSIGNAL
    wire unused_b = ^rd_b;
    // verilator lint_on UNUSEDSIGNAL
endmodule
