// SPDX-License-Identifier: Apache-2.0
// km_fifo: synchronous show-ahead (first-word-fall-through) FIFO, valid/ready on both sides. Spec: docs/rtl.md §2.4.
//   - DEPTH is a power of two >= 2; count = entries held (0 .. DEPTH).
//   - in_ready = count < DEPTH; out_valid = count != 0; out_data is the head entry whenever out_valid.
//     Neither in_ready nor out_valid nor out_data depends combinationally on in_valid, in_data or out_ready.
//   - A word pushed at clock edge t is at the head (out_valid) from edge t on if the FIFO was empty: one cycle
//     from in_valid to out_valid, like a register. Push and pop in one cycle are allowed (not when full: in_ready 0).
//   - The storage is a plain array read through a register (BRAM / LUTRAM inference; no reset on the array);
//     a word written into the head's slot in the read cycle is forwarded by a bypass register.

`default_nettype none

module km_fifo #(
    parameter int WIDTH = 32,
    parameter int DEPTH = 16
) (
    input  wire                      clk,
    input  wire                      rst_n,
    input  wire                      in_valid,
    output logic                     in_ready,
    input  wire  [WIDTH-1:0]         in_data,
    output logic                     out_valid,
    input  wire                      out_ready,
    output logic [WIDTH-1:0]         out_data,
    output logic [$clog2(DEPTH):0]   count
);
    localparam int AW = $clog2(DEPTH);

    if (DEPTH < 2 || (DEPTH & (DEPTH - 1)) != 0) begin : g_bad_depth
        $error("km_fifo: DEPTH must be a power of two >= 2");
    end

    logic [WIDTH-1:0] mem [DEPTH];
    logic [AW:0]      wr_ptr, rd_ptr;        // one extra bit: full when the indexes match and the MSBs differ
    logic [WIDTH-1:0] ram_q, byp_q;
    logic             use_byp;

    wire push = in_valid && in_ready;
    wire pop  = out_valid && out_ready;
    wire [AW:0] rd_ptr_n = rd_ptr + {{AW{1'b0}}, pop};   // the head after this edge

    assign count     = wr_ptr - rd_ptr;
    assign in_ready  = !count[AW];                      // count < DEPTH (count <= DEPTH = 2^AW)
    assign out_valid = count != '0;
    assign out_data  = use_byp ? byp_q : ram_q;

    always_ff @(posedge clk) begin
        if (push) mem[wr_ptr[AW-1:0]] <= in_data;
        ram_q <= mem[rd_ptr_n[AW-1:0]];            // read-first: an old word if the slot is written this edge
    end

    always_ff @(posedge clk) begin
        if (!rst_n) begin
            wr_ptr  <= '0;
            rd_ptr  <= '0;
            use_byp <= 1'b0;
        end else begin
            if (push) wr_ptr <= wr_ptr + (AW+1)'(1);
            rd_ptr  <= rd_ptr_n;
            use_byp <= push && (wr_ptr[AW-1:0] == rd_ptr_n[AW-1:0]);
        end
        byp_q <= in_data;
    end

endmodule

`default_nettype wire
