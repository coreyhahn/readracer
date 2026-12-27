// SPDX-License-Identifier: Apache-2.0
// Provenance: the bank structure (command register, 4-deep UltraRAM banks, a register after each bank, a registered
//   bank select) follows rtl/km_parent_ram.sv of this core (timing ruling T12-fix3), kmer Gate 2 Task 3. Changed: simple
//   dual port, 256-bit words written whole, no entry select, fixed latency.
// km_buf_ram: one ring memory of km_buf (docs/rtl.md §13.2): 2^LG words of 256 bits.
//   - Banks of 2^14 words (4 URAMs wide, 4 deep), so no URAM cascade is longer than 4. LG 16: 64 URAMs, LG 15: 32.
//   - Write: wr_en / wr_addr / wr_data presented at clock edge t are in the array after edge t + 1.
//   - Read: rd_en / rd_addr presented at edge t give rd_data after edge t + 3 (4 registers: command, URAM read, bank,
//     select). A read presented at edge t returns every write presented at edge t - 1 or earlier. A read and a write of
//     one address presented at the same edge are not defined; km_buf never does that (a beat is counted, and so
//     readable, only after its write).
//   - No reset: a word is read only after it was written, except by a host read outside the counted beats.
`default_nettype none

module km_buf_ram #(
    parameter int LG = 16                       // log2 words, >= 15
) (
    input  wire              clk,
    input  wire              wr_en,
    input  wire  [LG-1:0]    wr_addr,
    input  wire  [255:0]     wr_data,
    input  wire              rd_en,
    input  wire  [LG-1:0]    rd_addr,
    output logic [255:0]     rd_data
);
    localparam int BA_W  = 14;                  // word address in a bank
    localparam int BK_W  = LG - BA_W;
    localparam int NBANK = 1 << BK_W;

    if (LG < 15) begin : g_bad_lg
        $error("km_buf_ram: LG must be >= 15");
    end

    logic            we_r, re_r;
    logic [LG-1:0]   wa_r, ra_r;
    logic [255:0]    wd_r;
    logic [BK_W-1:0] bk1, bk2;                  // the read's bank, beside the data
    logic [255:0]    pq [NBANK];

    always_ff @(posedge clk) begin
        we_r <= wr_en;
        wa_r <= wr_addr;
        wd_r <= wr_data;
        re_r <= rd_en;
        ra_r <= rd_addr;
    end

    for (genvar k = 0; k < NBANK; k++) begin : g_bank
        (* ram_style = "ultra" *) logic [255:0] mem [2**BA_W];
        wire          we = we_r && (wa_r[LG-1:BA_W] == BK_W'(k));
        wire          re = re_r && (ra_r[LG-1:BA_W] == BK_W'(k));
        logic [255:0] q;

        always_ff @(posedge clk) begin
            if (we) mem[wa_r[BA_W-1:0]] <= wd_r;
        end
        always_ff @(posedge clk) begin
            if (re) q <= mem[ra_r[BA_W-1:0]];
        end
        always_ff @(posedge clk) pq[k] <= q;
    end

    always_ff @(posedge clk) begin
        bk1     <= ra_r[LG-1:BA_W];
        bk2     <= bk1;
        rd_data <= pq[bk2];
    end
endmodule

`default_nettype wire
