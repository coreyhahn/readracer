// SPDX-License-Identifier: Apache-2.0
// km_unpack: the batch's input byte stream (arch.md §10.1, packed per docs/rtl.md §2.5 / ruling G1-10) into one
// fragment's slice of one 256-bit beat per cycle (unpack_word_t), with the header and symbol checks of docs/rtl.md
// §6.5 and FRAMING_ERR (§2.5). Spec: docs/rtl.md §2.1 (km_unpack), §2.2 (unpack -> dispatch), §2.5, §6.5.
//
// Framing (ruling K-11): n = header bits [23:0] whatever bits [31:24] hold; the fragment is ceil((8 + n) / 16) 8-byte
// words (header word included); the next header follows. Fragments are 8-byte aligned, so a beat holds 4 words and a
// fragment occupies words first_w .. last_w of a beat. One output word per cycle covers one fragment's words of one
// beat, so a beat holding the ends or starts of k fragments takes k cycles (one fragment start per cycle).
//
// Output words (o_word, valid/ready):
//   - word = the beat; first_byte = 8 * first_w, last_byte = 8 * last_w + 7 (the fragment's words in this beat; the
//     first word of a fragment is its header word); frag_start on its first word, frag_end on its last.
//   - header bits [31:24] nonzero (MALFORMED, any n) or n > FRAG_MAX_SYM (OVERSIZE): ONE word, frag_start =
//     frag_end = 1, desc {n, malformed | oversize} final, no bytes to store; the fragment's other words are consumed
//     and dropped (docs/rtl.md §6.5 order: the reserved-bits check precedes OVERSIZE).
//   - otherwise every word of the fragment is sent; desc = {n, 0, 0, 0} on all but the last word; on the frag_end word
//     desc is final: malformed = a symbol 6-15 or a second 5 among the fragment's n symbols (padding not examined),
//     paired = exactly one 5 and not malformed. km_dispatch therefore knows n (its buffer need) at frag_start and
//     the symbol verdict at frag_end (store-and-forward, docs/rtl.md D10).
// tkeep is not checked (§2.5). N_FRAGS (n_frags, sampled at go) is authoritative:
//   - go while busy is ignored (km_csr also refuses it, BUSY_ERR). go clears framing_err. N_FRAGS 0 takes no beat.
//   - A beat with tlast taken before the beat holding fragment N-1's last byte sets framing_err; the batch goes on.
//   - The beat holding fragment N-1's last byte ends the batch (busy falls); if its tlast is 0, framing_err is set and
//     the beats up to and including the next tlast beat are discarded (drain = 1); busy does not wait for that. A go
//     during the drain is accepted: the new batch starts at the beat after the drain's tlast beat.
//   - s_tready is 0 unless a batch or a drain is running. The input skid (km_skid) stops taking beats after a tlast
//     beat until the parser has taken that beat, so no beat after a batch's last beat is taken before the next go.
// Pipeline: input skid -> parse (R1) -> symbol check (R2) -> verdict + output skid. Latency from a beat's skid head to
// its first output word: 3 cycles.

`default_nettype none

module km_unpack
    import km_pkg::*;
(
    input  wire                 clk,
    input  wire                 rst_n,
    input  wire                 go,          // one-cycle pulse from km_csr
    input  wire  [31:0]         n_frags,     // CSR N_FRAGS, sampled at go
    input  wire  [AXIS_W-1:0]   s_tdata,
    // verilator lint_off UNUSEDSIGNAL
    input  wire  [AXIS_KW-1:0]  s_tkeep,     // not checked (docs/rtl.md §2.5)
    // verilator lint_on UNUSEDSIGNAL
    input  wire                 s_tlast,
    input  wire                 s_tvalid,
    output logic                s_tready,
    output logic                o_valid,
    input  wire                 o_ready,
    output unpack_word_t        o_word,
    output logic                busy,        // from go to the beat holding fragment N-1's last byte
    output logic                drain,       // discarding beats up to a late tlast
    output logic                framing_err  // sticky; cleared by an accepted go
);
    localparam int NW_W = 21;                // fragment length in 8-byte words: (2^24 - 1 + 23) >> 4 < 2^21

    // ---------------------------------------------------------------------------------------------- input skid
    logic                act, tl_blk;
    logic                ib_in_ready, hb_v, hb_last, hb_pop;
    logic [AXIS_W-1:0]   hb_data;
    wire                 take_en = (act || drain) && !tl_blk;

    assign s_tready = ib_in_ready && take_en;

    km_skid #(.WIDTH(AXIS_W + 1)) u_ib (
        .clk, .rst_n,
        .in_valid(s_tvalid && take_en), .in_ready(ib_in_ready), .in_data({s_tlast, s_tdata}),
        .out_valid(hb_v), .out_ready(hb_pop), .out_data({hb_last, hb_data}));

    // ---------------------------------------------------------------------------------------------- parse state
    logic                st_body;            // inside a fragment's later words (else: a header at wpos)
    logic [1:0]          wpos;               // next 8-byte word of the head beat
    logic [NW_W-1:0]     rem;                // words of the current fragment not yet consumed (st_body)
    logic                skip;               // current fragment is descriptor-only: drop its words
    logic                cur_last;           // current fragment is N-1
    logic [CNT_W-1:0]    cur_n;
    logic [31:0]         left;               // fragments of the batch not yet started

    // pipeline registers
    logic                r1_v, r1_fs, r1_fe, r1_chk;
    logic [AXIS_W-1:0]   r1_word;
    logic [1:0]          r1_fw, r1_lw;
    frag_desc_t          r1_desc;
    logic [6:0]          r1_lo, r1_hi;       // symbol nibbles of this fragment in the beat: [lo, hi)
    logic                r2_v, r2_fs, r2_fe, r2_chk, r2_bad;
    logic [AXIS_W-1:0]   r2_word;
    logic [1:0]          r2_fw, r2_lw;
    frag_desc_t          r2_desc;
    logic [63:0]         r2_is5;
    logic                acc_bad;            // the fragment's earlier words: a symbol 6-15 seen
    logic [1:0]          acc5;               // ... number of 5s, saturating at 2
    logic                ob_in_ready;

    wire en = !r2_v || ob_in_ready;          // R1 and R2 advance together

    // header at wpos
    logic [31:0]         hdr;
    always_comb begin
        unique case (wpos)
            2'd0: hdr = hb_data[31:0];
            2'd1: hdr = hb_data[95:64];
            2'd2: hdr = hb_data[159:128];
            default: hdr = hb_data[223:192];
        endcase
    end
    wire [CNT_W-1:0]  h_n   = hdr[23:0];
    wire              h_res = |hdr[31:24];
    wire              h_ovs = !h_res && (h_n > CNT_W'(FRAG_MAX_SYM));
    wire [NW_W-1:0]   h_nw  = NW_W'(({1'b0, h_n} + 25'd23) >> 4);
    wire [2:0]        avail = 3'd4 - {1'b0, wpos};
    wire              h_ends = h_nw <= NW_W'(avail);
    wire              b_ends = rem <= NW_W'(4);
    wire [3:0]        h_tail = h_n[3:0] + 4'd7;     // (n + 7) mod 16: the last symbol's nibble in its word
    wire [3:0]        b_tail = cur_n[3:0] + 4'd7;

    // next state of one parse step
    logic                step, emit, batch_end;
    logic                n_fs, n_fe, n_chk;
    logic [1:0]          n_fw, n_lw;
    frag_desc_t          n_desc;
    logic [6:0]          n_lo, n_hi;

    always_comb begin
        step = 1'b0; emit = 1'b0; batch_end = 1'b0; hb_pop = 1'b0;
        n_fs = 1'b0; n_fe = 1'b0; n_chk = 1'b0; n_fw = 2'd0; n_lw = 2'd3; n_desc = '0; n_lo = '0; n_hi = '0;
        if (hb_v && drain) begin
            step = 1'b1;
            hb_pop = 1'b1;
        end else if (hb_v && act && !st_body) begin
            // a header at wpos: always one output word
            emit = 1'b1;
            step = en;
            n_fs = 1'b1;
            n_fw = wpos;
            n_lw = h_ends ? 2'(wpos + h_nw[1:0] - 2'd1) : 2'd3;
            n_fe = h_ends || h_res || h_ovs;
            n_chk = !(h_res || h_ovs);
            n_desc.n = h_n;
            n_desc.fl.malformed = h_res;
            n_desc.fl.oversize = h_ovs;
            n_lo = n_chk ? {1'b0, wpos, 4'd8} : 7'd0;
            n_hi = !n_chk ? 7'd0 : h_ends ? {1'b0, n_lw, 4'd0} + {3'b0, h_tail} + 7'd1 : 7'd64;
            if (h_ends) begin
                hb_pop = en && (({1'b0, wpos} + h_nw[2:0] == 3'd4) || left == 32'd1);
                batch_end = en && left == 32'd1;
            end else
                hb_pop = en;
        end else if (hb_v && act) begin
            // later words of the current fragment, from word 0
            emit = !skip;
            step = en || skip;
            n_fw = 2'd0;
            n_lw = b_ends ? 2'(rem[1:0] - 2'd1) : 2'd3;
            n_fe = b_ends;
            n_chk = 1'b1;
            n_desc.n = cur_n;
            n_lo = 7'd0;
            n_hi = b_ends ? {1'b0, n_lw, 4'd0} + {3'b0, b_tail} + 7'd1 : 7'd64;
            if (b_ends) begin
                hb_pop = step && (rem[2:0] == 3'd4 || cur_last);
                batch_end = step && cur_last;
            end else
                hb_pop = step;
        end
    end

    always_ff @(posedge clk) begin
        if (!rst_n) begin
            act <= 1'b0; drain <= 1'b0; tl_blk <= 1'b0; framing_err <= 1'b0;
            st_body <= 1'b0; wpos <= '0; rem <= '0; skip <= 1'b0; cur_last <= 1'b0; cur_n <= '0; left <= '0;
        end else begin
            // input skid: block after a tlast beat until the parser has taken it
            if (hb_pop && hb_last) tl_blk <= 1'b0;
            if (s_tvalid && s_tready && s_tlast) tl_blk <= 1'b1;

            if (go && !act) begin
                act <= n_frags != 32'd0;
                left <= n_frags;
                framing_err <= 1'b0;
                st_body <= 1'b0;
                wpos <= '0;
            end

            if (step && drain) begin
                if (hb_last) drain <= 1'b0;
            end else if (step && !st_body) begin
                left <= left - 32'd1;
                if (h_ends) begin
                    wpos <= 2'(wpos + h_nw[1:0]);
                end else begin
                    st_body <= 1'b1;
                    rem <= h_nw - NW_W'(avail);
                    skip <= h_res || h_ovs;
                    cur_n <= h_n;
                    cur_last <= left == 32'd1;
                    wpos <= '0;
                end
            end else if (step) begin
                if (b_ends) begin
                    st_body <= 1'b0;
                    wpos <= rem[1:0];
                end else
                    rem <= rem - NW_W'(4);
            end

            if (batch_end) begin
                act <= 1'b0;
                st_body <= 1'b0;
                wpos <= '0;
                if (!hb_last) begin
                    framing_err <= 1'b1;    // late: drain to the next tlast
                    drain <= 1'b1;
                end
            end else if (hb_pop && hb_last && !drain) begin
                framing_err <= 1'b1;        // early tlast: ignored otherwise
            end
        end
    end

    // ---------------------------------------------------------------------------------------------- R1: parse
    always_ff @(posedge clk) begin
        if (!rst_n) r1_v <= 1'b0;
        else if (en) r1_v <= step && emit && !drain;
        if (en) begin
            r1_word <= hb_data; r1_fs <= n_fs; r1_fe <= n_fe; r1_chk <= n_chk; r1_fw <= n_fw; r1_lw <= n_lw;
            r1_desc <= n_desc; r1_lo <= n_lo; r1_hi <= n_hi;
        end
    end

    // ---------------------------------------------------------------------------------------------- R2: symbols
    logic [63:0] c_is5, c_bad;
    always_comb begin
        for (int q = 0; q < 64; q++) begin
            logic in_range;
            logic [3:0] s;
            in_range = (7'(q) >= r1_lo) && (7'(q) < r1_hi);
            s = r1_word[4*q +: 4];
            c_is5[q] = in_range && s == SYM_MATE;
            c_bad[q] = in_range && s > SYM_MATE;
        end
    end

    always_ff @(posedge clk) begin
        if (!rst_n) r2_v <= 1'b0;
        else if (en) r2_v <= r1_v;
        if (en) begin
            r2_word <= r1_word; r2_fs <= r1_fs; r2_fe <= r1_fe; r2_chk <= r1_chk; r2_fw <= r1_fw; r2_lw <= r1_lw;
            r2_desc <= r1_desc; r2_is5 <= c_is5; r2_bad <= |c_bad;
        end
    end

    // ---------------------------------------------------------------------------------------------- verdict
    wire        any5  = |r2_is5;
    wire        multi5 = |(r2_is5 & (r2_is5 - 64'd1));
    wire [1:0]  base5 = r2_fs ? 2'd0 : acc5;
    wire [2:0]  sum5  = {1'b0, base5} + (multi5 ? 3'd2 : {2'b0, any5});
    wire [1:0]  tot5  = (sum5 >= 3'd2) ? 2'd2 : sum5[1:0];
    wire        totbad = (r2_fs ? 1'b0 : acc_bad) | r2_bad;

    unpack_word_t ow;
    always_comb begin
        ow.word = r2_word;
        ow.first_byte = {r2_fw, 3'b000};
        ow.last_byte = {r2_lw, 3'b111};
        ow.frag_start = r2_fs;
        ow.frag_end = r2_fe;
        ow.desc = r2_desc;
        if (r2_fe && r2_chk) begin
            ow.desc.fl.malformed = totbad || tot5 == 2'd2;
            ow.desc.fl.paired = !(totbad || tot5 == 2'd2) && tot5 == 2'd1;
        end
    end

    always_ff @(posedge clk) begin
        if (!rst_n) begin
            acc_bad <= 1'b0; acc5 <= '0;
        end else if (r2_v && ob_in_ready) begin
            acc_bad <= totbad;
            acc5 <= tot5;
        end
    end

    km_skid #(.WIDTH($bits(unpack_word_t))) u_ob (
        .clk, .rst_n,
        .in_valid(r2_v), .in_ready(ob_in_ready), .in_data(ow),
        .out_valid(o_valid), .out_ready(o_ready), .out_data(o_word));

    assign busy = act;

endmodule

`default_nettype wire
