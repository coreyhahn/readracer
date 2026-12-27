// SPDX-License-Identifier: Apache-2.0
// km_hash: MurmurHash3 fmix64, fully pipelined, one key per cycle, in order. Spec: docs/rtl.md §4.1 (arch.md §4.1).
//   hc = fmix64(key): k ^= k>>33; k *= C1; k ^= k>>33; k *= C2; k ^= k>>33 (mod 2^64, km_pkg::FMIX_C1/C2).
//   - Valid/ready on both sides. The datapath is a free-running pipeline (no stall, no enable): every accepted key
//     reaches the output buffer (km_fifo, FIFO_DEPTH entries) LAT cycles later. in_ready is a credit check,
//     (buffered + in flight) < FIFO_DEPTH, so the buffer never overflows and out_ready reaches nothing but the
//     buffer: in_ready does not depend combinationally on in_valid or out_ready.
//   - Latency (input handshake edge to out_valid): 1 (xor-shift) + MUL_REGS + 1 (xor-shift) + MUL_REGS, the last
//     xor-shift written straight into the buffer = 2*MUL_REGS + 2 = 14 + 1 = 15 cycles at MUL_REGS 6 (logged by
//     tb_km_hash). Full rate needs FIFO_DEPTH > LAT.
//   - The multiplies are km_mulc64: written-out partial products. `m[0] <= k * C` followed by MUL_REGS - 1
//     plain registers, as it was, is right in simulation of the RTL but Vivado 2024.2 builds a DSP cascade from it that
//     adds partial products of different cycles: right for a held key, wrong for every key of a stream (found on
//     silicon 2026-12-22, reproduced with the synthesised netlist). Check any change here on the netlist.
//   - T: sideband (tag) width, carried unchanged.

`default_nettype none

module km_hash
    import km_pkg::*;
#(
    parameter int T          = 9,
    parameter int MUL_REGS   = 6,     // registers after each multiply (the first holds the product)
    parameter int FIFO_DEPTH = 32     // output buffer; power of two, > LAT
) (
    input  wire              clk,
    input  wire              rst_n,
    input  wire              in_valid,
    output logic             in_ready,
    input  wire  [63:0]      in_key,
    input  wire  [T-1:0]     in_tag,
    output logic             out_valid,
    input  wire              out_ready,
    output logic [63:0]      out_hc,
    output logic [T-1:0]     out_tag
);
    localparam int NST = 2 * MUL_REGS + 2;      // pipeline registers before the buffer
    localparam int LAT = NST + 1;               // input handshake to out_valid
    localparam int FW  = $clog2(FIFO_DEPTH) + 1;

    if (MUL_REGS < 5 || FIFO_DEPTH <= LAT) begin : g_bad_param
        $error("km_hash: MUL_REGS must be >= 5 and FIFO_DEPTH > the latency");
    end

    function automatic logic [63:0] xs33(input logic [63:0] k);
        return k ^ (k >> 33);
    endfunction

    // ---------------------------------------------------------------------------------------------- control
    logic [NST-1:0] v;            // v[i]: stage i+1 holds an item (free-running shift)
    logic [FW-1:0]  inflight;     // items in v
    logic [FW-1:0]  f_count;
    logic           f_in_ready;

    wire in_fire = in_valid && in_ready;
    wire leave   = v[NST-1];      // the item in the last stage enters the buffer at this edge

    assign in_ready = (f_count + inflight) < FW'(FIFO_DEPTH);

    always_ff @(posedge clk) begin
        if (!rst_n) begin
            v        <= '0;
            inflight <= '0;
        end else begin
            v        <= {v[NST-2:0], in_fire};
            inflight <= inflight + FW'(in_fire) - FW'(leave);
        end
    end

    // --------------------------------------------------------------------------------------------- datapath
    logic [63:0]  k1, k2;                                   // after the first and second xor-shift
    logic [63:0]  m1, m2;                                   // k1 * C1 and k2 * C2, MUL_REGS cycles later
    logic [T-1:0] tg [NST];

    always_ff @(posedge clk) begin
        k1    <= xs33(in_key);
        k2    <= xs33(m1);
        tg[0] <= in_tag;
        for (int i = 1; i < NST; i++) tg[i] <= tg[i-1];
    end

    km_mulc64 #(.C(FMIX_C1), .REGS(MUL_REGS)) u_mul1 (.clk, .a(k1), .p(m1));
    km_mulc64 #(.C(FMIX_C2), .REGS(MUL_REGS)) u_mul2 (.clk, .a(k2), .p(m2));

    // ------------------------------------------------------------------------------------- output buffer
    km_fifo #(.WIDTH(64 + T), .DEPTH(FIFO_DEPTH)) u_obuf (
        .clk, .rst_n,
        .in_valid (leave),
        .in_ready (f_in_ready),
        .in_data  ({xs33(m2), tg[NST-1]}),
        .out_valid,
        .out_ready,
        .out_data ({out_hc, out_tag}),
        .count    (f_count)
    );

`ifndef SYNTHESIS
    // the credit check makes this impossible; a simulation guard for edits to the accounting
    always_ff @(posedge clk) begin
        if (rst_n && leave && !f_in_ready) $fatal(1, "km_hash: output buffer overflow");
    end
`endif

endmodule

`default_nettype wire
