// SPDX-License-Identifier: Apache-2.0
// km_lbuf: one lane's store-and-forward fragment buffer, and the symbol beats for km_scan.
// Spec: docs/rtl.md §2.1 (km_lbuf), §2.2 (lbuf -> scan, sym_beat_t), §6.5 (D10: whole fragments, MALFORMED known
// before the scan).
//
// Storage: LBUF_BYTES (16 KiB) as 2048 8-byte words in 4 banks of 512 x 64 b (bank = word address mod 4; one RAMB36
// each). A fragment is stored as its own 8-byte words from the header word on, so symbol j is nibble 8 + j of the
// fragment, ceil((8 + n) / 16) words. Write side (km_dispatch, registered there): wr_en writes the beat's words
// wr_first .. wr_last at consecutive addresses from the fragment's base (wr_start: the base is the commit pointer) —
// each bank takes at most one word per cycle. cm_valid with cm_desc (the final descriptor) ends the fragment: the
// descriptor goes into the descriptor FIFO (DESC_DEPTH) and the commit pointer advances by the fragment's words if it
// is to be scanned (not MALFORMED, not OVERSIZE, n > 0), else by 0 (a MALFORMED fragment's words are rolled back).
// km_dispatch guarantees room for every word and every descriptor (it counts them with rel_word / rel_desc).
//
// Read side: a fetcher walks the descriptor FIFO and reads each fragment's words, one per cycle, into a WF_DEPTH word
// FIFO (registered BRAM read, then the first word is shifted past the header and every word is cut to its symbols);
// rel_word pulses (registered) once per word read, rel_desc once per descriptor taken. An extractor turns the words
// into beats. The beat stream of a fragment (o_beat, valid/ready, sym_beat_t):
//   - sym[0 .. nvalid-1] are the fragment's next symbols (0-4), in order; sym[i] = 0 for i >= nvalid.
//   - a 5 (mate boundary) is a beat of its own: mate_bdry 1, nvalid 0.
//   - greedy: nvalid = min(4, symbols up to the next 5 or the fragment's end). So a beat with nvalid < 4 is the
//     fragment's last beat or is followed by the mate beat; at most 4 symbols per beat, one beat per cycle.
//   - frag_end marks the fragment's last beat (it may be the mate beat: the lone 5, or an empty mate 2).
//   - a fragment with nothing to scan (n = 0, MALFORMED, OVERSIZE) is one beat: nvalid 0, mate_bdry 0, frag_end 1.
//   - desc ({n, malformed, oversize, paired}, final) is constant over the fragment's beats.
//   o_valid does not depend on o_ready. The extractor runs at 4 symbols per cycle with no gap between fragments while
//   the word FIFO keeps up (a fragment's first beat can follow the previous fragment's last beat in the next cycle).

`default_nettype none

module km_lbuf
    import km_pkg::*;
#(
    parameter int DESC_DEPTH = LBUF_DESC_DEPTH,   // = km_dispatch DESC_DEPTH
    parameter int WF_DEPTH   = 4
) (
    input  wire                 clk,
    input  wire                 rst_n,
    input  wire                 wr_en,
    input  wire  [AXIS_W-1:0]   wr_data,
    input  wire  [1:0]          wr_first,
    input  wire  [1:0]          wr_last,
    input  wire                 wr_start,
    input  wire                 cm_valid,
    input  frag_desc_t          cm_desc,
    output logic                rel_word,
    output logic                rel_desc,
    output logic                o_valid,
    input  wire                 o_ready,
    output sym_beat_t           o_beat
);
    localparam int LBW  = LBUF_BYTES / 8;    // 2048 words
    localparam int AW   = $clog2(LBW);       // 11
    localparam int ROWS = LBW / 4;           // per bank
    localparam int RW   = AW - 2;

    function automatic logic [AW-1:0] nwords(input logic [CNT_W-1:0] n);   // ceil((8 + n) / 16), n <= FRAG_MAX_SYM
        return AW'(({1'b0, n} + 25'd23) >> 4);
    endfunction
    function automatic logic noscan(input frag_desc_t d);
        return d.fl.malformed || d.fl.oversize || d.n == '0;
    endfunction

    // ------------------------------------------------------------------------------------------------- write
    logic [AW-1:0] wr_commit, wr_cur;
    wire  [AW-1:0] base = wr_start ? wr_commit : wr_cur;
    wire  [1:0]    wspan = wr_last - wr_first;         // words - 1

    logic [3:0]          bwe;
    logic [RW-1:0]       bwrow [4];
    logic [63:0]         bwdat [4];
    always_comb begin
        for (int b = 0; b < 4; b++) begin
            logic [1:0]    o;
            logic [1:0]    w;
            o = 2'(b) - base[1:0];                     // this bank's word is the o-th of the write
            w = wr_first + o;
            bwe[b] = wr_en && o <= wspan;
            bwrow[b] = RW'((base + AW'(o)) >> 2);
            bwdat[b] = wr_data[64*w +: 64];
        end
    end

    always_ff @(posedge clk) begin
        if (!rst_n) begin
            wr_commit <= '0; wr_cur <= '0;
        end else begin
            if (wr_en) wr_cur <= base + AW'(wspan) + AW'(1);
            if (cm_valid && !noscan(cm_desc)) wr_commit <= wr_commit + nwords(cm_desc.n);
        end
    end

    // descriptor FIFO
    logic       dv, dpop, d_in_ready;
    frag_desc_t dh;
    logic [$clog2(DESC_DEPTH):0] d_count;
    km_fifo #(.WIDTH($bits(frag_desc_t)), .DEPTH(DESC_DEPTH)) u_desc (
        .clk, .rst_n,
        .in_valid(cm_valid), .in_ready(d_in_ready), .in_data(cm_desc),
        .out_valid(dv), .out_ready(dpop), .out_data(dh), .count(d_count));

    // ------------------------------------------------------------------------------------------------- fetch
    typedef struct packed {
        logic [63:0] d;          // the word's symbols from nibble 0, cut to ns nibbles (upper nibbles 0)
        logic [4:0]  ns;         // symbols in d (0 .. 16)
        logic        last;       // the fragment's last word
        frag_desc_t  desc;
    } wentry_t;

    localparam int WFC_W = $clog2(WF_DEPTH) + 1;
    logic [AW-1:0]  ra, fw;          // read address; word index in the current fragment
    logic           s1_v, s1_rd, s1_first, s1_last;
    logic [4:0]     s1_ns;
    logic [15:0]    s1_nmask;        // nibble i of the word is a symbol iff s1_nmask[i] (i < s1_ns)
    logic [1:0]     s1_bank;
    frag_desc_t     s1_desc;
    logic [63:0]    bq [4];          // bank read registers
    logic [WFC_W-1:0] wf_count;
    logic           wf_in_ready, wf_v, wf_pop;
    wentry_t        wf_in, wf_out;

    wire            h_noscan = noscan(dh);
    wire [AW-1:0]   h_nw     = nwords(dh.n);
    wire            h_lastw  = h_noscan || fw == h_nw - AW'(1);
    wire            space    = ({1'b0, wf_count} + (WFC_W+1)'(s1_v)) < (WFC_W+1)'(WF_DEPTH);
    wire            issue    = dv && space;
    wire            rd_en    = issue && !h_noscan;
    assign dpop = issue && h_lastw;

    logic [4:0] h_ns;
    always_comb begin
        if (h_noscan)                h_ns = 5'd0;
        else if (fw == '0)           h_ns = (dh.n >= CNT_W'(8)) ? 5'd8 : 5'(dh.n[3:0]);
        else if (h_lastw)            h_ns = 5'(({1'b0, dh.n[3:0]} + 5'd7) & 5'd15) + 5'd1;
        else                         h_ns = 5'd16;
    end
    // the same count as a nibble thermometer, decoded here and registered (T12-fix1: the stage-1 decode
    // 64'd1 << 4 * ns, minus 1, was a 15-CARRY8 path into the word FIFO, WNS -1.80 ns post-route OOC at 4.000 ns)
    logic [15:0] h_nmask;
    always_comb
        for (int i = 0; i < 16; i++) h_nmask[i] = 5'(i) < h_ns;

    for (genvar b = 0; b < 4; b++) begin : g_bank
        logic [63:0] mem [ROWS];
        always_ff @(posedge clk) begin
            if (bwe[b]) mem[bwrow[b]] <= bwdat[b];
            if (rd_en && ra[1:0] == 2'(b)) bq[b] <= mem[ra[AW-1:2]];
        end
    end

    always_ff @(posedge clk) begin
        if (!rst_n) begin
            ra <= '0; fw <= '0; s1_v <= 1'b0; rel_word <= 1'b0; rel_desc <= 1'b0;
        end else begin
            s1_v <= issue;
            rel_word <= rd_en;
            rel_desc <= dpop;
            if (rd_en) ra <= ra + AW'(1);
            if (issue) fw <= h_lastw ? '0 : fw + AW'(1);
        end
        s1_rd <= rd_en; s1_first <= fw == '0; s1_last <= h_lastw; s1_ns <= h_ns; s1_nmask <= h_nmask;
        s1_bank <= ra[1:0]; s1_desc <= dh;
    end

    always_comb begin
        logic [63:0] raw, sh, mask;
        raw = s1_rd ? bq[s1_bank] : 64'd0;
        sh = s1_first ? (raw >> 32) : raw;
        for (int i = 0; i < 16; i++) mask[4*i +: 4] = {4{s1_nmask[i]}};
        wf_in.d = sh & mask;
        wf_in.ns = s1_ns;
        wf_in.last = s1_last;
        wf_in.desc = s1_desc;
    end

    km_fifo #(.WIDTH($bits(wentry_t)), .DEPTH(WF_DEPTH)) u_wf (
        .clk, .rst_n,
        .in_valid(s1_v), .in_ready(wf_in_ready), .in_data(wf_in),
        .out_valid(wf_v), .out_ready(wf_pop), .out_data(wf_out), .count(wf_count));

    // ------------------------------------------------------------------------------------------------- extract
    localparam int SQN = 23;                 // nibbles held: up to 7 + 16
    logic             x_act, x_all;          // a fragment is in the extractor; its last word is in sq
    logic [4*SQN-1:0] sq;                    // its next symbols, nibble 0 first; nibbles >= sc are 0
    logic [4:0]       sc;
    frag_desc_t       xd;

    logic [3:0] is5;
    logic [2:0] m, k, c;
    logic       mate, bv, fe;
    always_comb begin
        for (int i = 0; i < 4; i++) is5[i] = sq[4*i +: 4] == SYM_MATE;
        m = (sc >= 5'd4) ? 3'd4 : sc[2:0];
        k = 3'd0;
        if (m >= 3'd1 && !is5[0]) begin
            k = 3'd1;
            if (m >= 3'd2 && !is5[1]) begin
                k = 3'd2;
                if (m >= 3'd3 && !is5[2]) begin
                    k = 3'd3;
                    if (m >= 3'd4 && !is5[3]) k = 3'd4;
                end
            end
        end
        mate = sc != 5'd0 && is5[0];
        if (!x_act) begin
            bv = 1'b0; c = 3'd0; fe = 1'b0;
        end else if (sc == 5'd0) begin       // a fragment with nothing to scan (or waiting for its next word)
            bv = x_all; c = 3'd0; fe = 1'b1;
        end else if (mate) begin
            bv = 1'b1; c = 3'd1; fe = x_all && sc == 5'd1;
        end else begin
            bv = k < m || k == 3'd4 || x_all; c = k; fe = x_all && 5'(k) == sc;
        end
    end

    always_comb begin
        o_valid = bv;
        o_beat.desc = xd;
        o_beat.mate_bdry = mate;
        o_beat.frag_end = fe;
        o_beat.nvalid = mate ? 3'd0 : k;
        for (int i = 0; i < W; i++) o_beat.sym[i] = (!mate && 3'(i) < k) ? sq[4*i +: 4] : 4'd0;
    end

    wire        fire   = bv && o_ready;
    wire [2:0]  cf     = fire ? c : 3'd0;
    wire        fin    = fire && fe;
    wire        new_ok = !x_act || fin;
    wire        app_ok = x_act && !x_all && sc <= 5'd7;
    assign wf_pop = wf_v && (new_ok || app_ok);

    always_ff @(posedge clk) begin
        if (!rst_n) begin
            x_act <= 1'b0; x_all <= 1'b0; sq <= '0; sc <= '0; xd <= '0;
        end else if (new_ok) begin
            if (wf_v) begin
                x_act <= 1'b1;
                x_all <= wf_out.last;
                sq <= (4*SQN)'(wf_out.d);
                sc <= wf_out.ns;
                xd <= wf_out.desc;
            end else begin
                x_act <= 1'b0;
                sq <= '0;
                sc <= '0;
            end
        end else if (app_ok && wf_v) begin
            sq <= (sq | ((4*SQN)'(wf_out.d) << (4 * sc))) >> (4 * cf);
            sc <= sc + wf_out.ns - 5'(cf);
            x_all <= wf_out.last;
        end else begin
            sq <= sq >> (4 * cf);
            sc <= sc - 5'(cf);
        end
    end

    // km_dispatch's accounting guarantees a free slot for every descriptor and the fetcher's space rule for every word;
    // a violated guarantee would lose a fragment silently, so the simulation stops on it (not synthesised)
    // synthesis translate_off
    always_ff @(posedge clk) begin
        if (rst_n && cm_valid && !d_in_ready) $fatal(1, "km_lbuf: descriptor pushed into a full descriptor FIFO");
        if (rst_n && s1_v && !wf_in_ready) $fatal(1, "km_lbuf: word pushed into a full word FIFO");
    end
    // synthesis translate_on

    // verilator lint_off UNUSEDSIGNAL
    wire unused_ok = ^d_count;
    // verilator lint_on UNUSEDSIGNAL

endmodule

`default_nettype wire
