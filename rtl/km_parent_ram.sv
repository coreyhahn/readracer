// SPDX-License-Identifier: Apache-2.0
// km_parent_ram: the vote engines' parent array, parent[node] for node < 2^NODE_BITS. Spec: docs/rtl.md §7.4
// (and §7.2 for the walks that read it); ruling G1-3 (NODE_BITS 18); timing rulings T12-fix2 / T12-fix3.
//   - One copy: 2^NODE_BITS 18-bit entries packed 4 per 72-bit word (2^16 words = 16 URAMs), (* ram_style = "ultra" *).
//     Entry j of a word is bits [18j+17:18j], i.e. bytes 2j and 2j+1 of the URAM's eight 9-bit bytes, so a write
//     uses the URAM byte-write enables and never reads the word first.
//   - The 2^16 words are NBANK = 4 explicit banks of 2^14 words (4 URAMs each, so no URAM cascade is longer than 4;
//     T12-fix3: a 16-deep inferred cascade cost 7 URAM288 hops + a LUT into the first fabric register, -0.62 ns at
//     4.000 ns in km_top). Bank = word address [15:14].
//   - Two read ports A and B, total read latency P (>= 4): rd_addr_x presented with rd_en_x at clock edge t gives
//     rd_data_x valid after edge t + P. The stages: 1 command register (address, enable; T12-fix3: the read address
//     no longer enters the URAM cascade from km_vote's next-address logic), 1 URAM read register per bank,
//     P - 3 pipeline registers per bank, 1 register after the 16:1 bank-and-entry select. Vivado may absorb a bank's
//     first pipeline register into the URAM output register (OREG): in the routed vote OOC run (out_ooc_vote_02) it
//     did so in bank 0 only; banks 1-3 keep it in fabric. rd_data_x is undefined in other cycles.
//   - One write port (wr_en, wr_addr, wr_data), the TAX_DATA loader's: km_top broadcasts it to every copy. It shares
//     port A's command register (a write takes precedence over a read on A in the same cycle; the loader writes only
//     while the engine is idle, before GO); a write lands one edge after it is presented. No reset: the array is loaded
//     before use, and entries never loaded are never read (a tally key >= NODE_COUNT is refused by km_vote, and every
//     node below it is loaded).
`default_nettype none

module km_parent_ram
    import km_pkg::*;
#(
    parameter int P = 4                      // total read latency, >= 4
) (
    input  wire                     clk,
    // loader write (broadcast)
    input  wire                     wr_en,
    input  wire  [NODE_BITS-1:0]    wr_addr,
    input  wire  [NODE_BITS-1:0]    wr_data,
    // read port A
    input  wire                     rd_en_a,
    input  wire  [NODE_BITS-1:0]    rd_addr_a,
    output logic [NODE_BITS-1:0]    rd_data_a,
    // read port B
    input  wire                     rd_en_b,
    input  wire  [NODE_BITS-1:0]    rd_addr_b,
    output logic [NODE_BITS-1:0]    rd_data_b
);
    localparam int NPW    = 4;                  // entries per word
    localparam int SEL_W  = $clog2(NPW);        // 2
    localparam int WA_W   = NODE_BITS - SEL_W;  // word address: 16
    localparam int NBANK  = 4;                  // banks (4 URAMs each)
    localparam int BK_W   = $clog2(NBANK);      // 2
    localparam int BA_W   = WA_W - BK_W;        // word address in a bank: 14
    localparam int DW     = NPW * NODE_BITS;    // 72
    localparam int NB     = DW / 9;             // 9-bit bytes per word: 8
    localparam int NPB    = P - 3;              // pipeline registers per bank after the URAM read register
    localparam int BT_W  = BK_W + SEL_W;       // bank and entry, carried beside the data

    if (P < 4) begin : g_bad_p
        $error("km_parent_ram: P must be >= 4");
    end

    // ------------------------------------------------------------------------- command registers (stage 1)
    logic             en_a_r, en_b_r;
    logic [WA_W-1:0]  wa_a_r, wa_b_r;           // word address
    logic [SEL_W-1:0] se_a_r, se_b_r;           // entry in the word
    // the write data and byte enables are the same in every copy: without dont_touch Vivado merges them across the copies
    // and one copy's registers drive the URAM cascades of the others (Gate 1's din_a_r path, +0.065 ns; Gate 2 P2-7)
    (* dont_touch = "true" *) logic [NB-1:0] we_a_r;
    (* dont_touch = "true" *) logic [DW-1:0] din_a_r;

    always_ff @(posedge clk) begin
        en_a_r  <= wr_en || rd_en_a;
        wa_a_r  <= wr_en ? wr_addr[NODE_BITS-1:SEL_W] : rd_addr_a[NODE_BITS-1:SEL_W];
        se_a_r  <= rd_addr_a[SEL_W-1:0];
        we_a_r  <= wr_en ? (NB'(2'b11) << (2 * wr_addr[SEL_W-1:0])) : '0;
        din_a_r <= {NPW{wr_data}};
        en_b_r  <= rd_en_b;
        wa_b_r  <= rd_addr_b[NODE_BITS-1:SEL_W];
        se_b_r  <= rd_addr_b[SEL_W-1:0];
    end

    wire [BK_W-1:0] bk_a = wa_a_r[WA_W-1:BA_W];
    wire [BK_W-1:0] bk_b = wa_b_r[WA_W-1:BA_W];

    // ------------------------------------------------------------------- banks (stage 2 and the bank pipeline)
    // per bank the UG901 UltraRAM byte-write template: one enable per port, a byte-wide write, a read only when no
    // byte is written (NO_CHANGE), each in its own process; then NPB registers (the first may become the URAM's
    // OREG; header).
    logic [DW-1:0] pq_a [NBANK];                // the last bank pipeline register of each bank
    logic [DW-1:0] pq_b [NBANK];

    for (genvar k = 0; k < NBANK; k++) begin : g_bank
        (* ram_style = "ultra" *) logic [DW-1:0] mem [2**BA_W];
        wire              ena = en_a_r && (bk_a == BK_W'(k));
        wire              enb = en_b_r && (bk_b == BK_W'(k));
        wire  [BA_W-1:0]  aa  = wa_a_r[BA_W-1:0];
        wire  [BA_W-1:0]  ab  = wa_b_r[BA_W-1:0];
        logic [DW-1:0]    q_a, q_b;
        logic [DW-1:0]    pa [NPB];
        logic [DW-1:0]    pb [NPB];

        always_ff @(posedge clk) begin
            if (ena) begin
                for (int b = 0; b < NB; b++) begin
                    if (we_a_r[b]) mem[aa][9*b +: 9] <= din_a_r[9*b +: 9];
                end
            end
        end

        always_ff @(posedge clk) begin
            if (ena) begin
                if (~|we_a_r) q_a <= mem[aa];
            end
        end

        always_ff @(posedge clk) begin
            if (enb) q_b <= mem[ab];
        end

        always_ff @(posedge clk) begin
            pa[0] <= q_a;
            pb[0] <= q_b;
            for (int j = 1; j < NPB; j++) begin
                pa[j] <= pa[j-1];
                pb[j] <= pb[j-1];
            end
        end

        assign pq_a[k] = pa[NPB-1];
        assign pq_b[k] = pb[NPB-1];
    end

    // ---------------------------------------------------------------------- bank and entry tags, select
    logic [BT_W-1:0] tg_a [NPB+1];             // {bank, entry} beside the data: [0] at the read register
    logic [BT_W-1:0] tg_b [NPB+1];

    always_ff @(posedge clk) begin
        tg_a[0] <= {bk_a, se_a_r};
        tg_b[0] <= {bk_b, se_b_r};
        for (int j = 1; j <= NPB; j++) begin
            tg_a[j] <= tg_a[j-1];
            tg_b[j] <= tg_b[j-1];
        end
    end

    wire [DW-1:0] w_a = pq_a[tg_a[NPB][BT_W-1:SEL_W]];
    wire [DW-1:0] w_b = pq_b[tg_b[NPB][BT_W-1:SEL_W]];

    always_ff @(posedge clk) begin
        rd_data_a <= w_a[NODE_BITS*tg_a[NPB][SEL_W-1:0] +: NODE_BITS];
        rd_data_b <= w_b[NODE_BITS*tg_b[NPB][SEL_W-1:0] +: NODE_BITS];
    end
endmodule

`default_nettype wire
