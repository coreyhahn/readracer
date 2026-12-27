// SPDX-License-Identifier: Apache-2.0
// km_dispatch: sends each fragment from km_unpack to one lane's km_lbuf and records the lane in the order FIFO.
// Spec: docs/rtl.md §2.1 (km_dispatch), §2.2, §6.4 (order FIFO, deadlock rule (c)), §6.5.
//
// Lane choice, at a fragment's first word: the least-loaded lane, i.e. the fewest buffer words held or reserved
// (occ), among the lanes whose descriptor FIFO has a free slot; ties go round-robin (the lane after the last chosen
// one first). The fragment waits until that lane has room for all its words (rule (c)): need = ceil((8 + n) / 16)
// words, or 0 for a fragment with nothing to store (header MALFORMED, OVERSIZE, n = 0: a descriptor only). If the
// least-loaded lane lacks room no lane has it. The choice is computed (registered) from the previous cycle's state, and
// a fragment never starts in the cycle right after another one did, so every choice sees all earlier reservations
// (frees seen one cycle late only make it conservative). The lane id is pushed into the order FIFO (ORDER_DEPTH x
// LANE_W, its head registered in a km_skid) at the choice; a full order FIFO also holds the fragment.
//
// Accounting: occ[i] += need at the choice, -= 1 per rel_word[i] pulse (km_lbuf fetched a word), and -= need when the
// fragment's last word says MALFORMED (symbol check; km_lbuf rolls its write pointer back); dq[i] (descriptors held
// or reserved) += 1 at the choice, -= 1 per rel_desc[i]. NLANE and DESC_DEPTH must match the km_lbuf instances.
//
// Lane write port (all outputs registered, one cycle after the word is taken): lb_we[i] with lb_wdata (the beat),
// lb_wfirst / lb_wlast (8-byte words of the beat that belong to the fragment), lb_wstart (first word of a fragment);
// lb_cv[i] with lb_cdesc (the final descriptor) on the fragment's last word (with or without a write in that cycle).
// fd_valid / fd_fl: one pulse per dispatched fragment with its final flags (for the FRAGS_IN / MALFORMED / OVERSIZE
// counters of km_csr).

`default_nettype none

module km_dispatch
    import km_pkg::*;
#(
    parameter int NLANE      = NL,
    parameter int DESC_DEPTH = LBUF_DESC_DEPTH   // = km_lbuf DESC_DEPTH
) (
    input  wire                     clk,
    input  wire                     rst_n,
    input  wire                     in_valid,
    output logic                    in_ready,
    input  unpack_word_t            in_word,
    output logic [NLANE-1:0]        lb_we,
    output logic [AXIS_W-1:0]       lb_wdata,
    output logic [1:0]              lb_wfirst,
    output logic [1:0]              lb_wlast,
    output logic                    lb_wstart,
    output logic [NLANE-1:0]        lb_cv,
    output frag_desc_t              lb_cdesc,
    input  wire  [NLANE-1:0]        lb_rel_word,
    input  wire  [NLANE-1:0]        lb_rel_desc,
    output logic                    ord_valid,
    input  wire                     ord_ready,
    output logic [LANE_W-1:0]       ord_lane,
    output logic                    fd_valid,
    output frag_flags_t             fd_fl
);
    localparam int LBW   = LBUF_BYTES / 8;          // buffer words per lane (2048)
    localparam int OCC_W = $clog2(LBW) + 1;         // 0 .. LBW
    localparam int DQ_W  = $clog2(DESC_DEPTH) + 1;  // 0 .. DESC_DEPTH
    localparam int NEED_W = $clog2(LBW / 2) + 1;    // 0 .. 1024 words (FRAG_MAX_SYM)

    if (NLANE < 2 || NLANE > (1 << LANE_W)) begin : g_bad_nlane
        $error("km_dispatch: NLANE must be 2 .. 2^LANE_W");
    end

    logic [OCC_W-1:0]    occ [NLANE];
    logic [DQ_W-1:0]     dq  [NLANE];
    logic [LANE_W-1:0]   rr;                 // round-robin: this lane is first among equals
    logic [LANE_W-1:0]   best_r;
    logic [OCC_W-1:0]    best_free_r;
    logic                best_ok_r;          // best lane has a descriptor slot
    logic                started_r;          // a fragment started last cycle
    logic [LANE_W-1:0]   cur_lane;
    logic [NEED_W-1:0]   cur_need;
    logic                ord_in_ready;

    // ------------------------------------------------------------------------------------------ the choice
    // pairwise: i beats j iff {dq full, occ} of i is smaller, or equal and i comes first in round-robin order
    logic [NLANE-1:0]    elig;
    logic [NLANE-1:0]    win;
    always_comb begin
        logic beats [NLANE][NLANE];
        for (int i = 0; i < NLANE; i++) elig[i] = dq[i] < DQ_W'(DESC_DEPTH);
        for (int i = 0; i < NLANE; i++)
            for (int j = 0; j < NLANE; j++) beats[i][j] = 1'b0;
        for (int i = 0; i < NLANE; i++)
            for (int j = i + 1; j < NLANE; j++) begin
                logic [OCC_W:0] ki, kj;
                logic first_i;               // i before j counting from rr
                ki = {!elig[i], occ[i]};
                kj = {!elig[j], occ[j]};
                first_i = (int'(rr) <= i) || (int'(rr) > j);
                beats[i][j] = (ki < kj) || (ki == kj && first_i);
                beats[j][i] = !beats[i][j];
            end
        for (int i = 0; i < NLANE; i++) begin
            win[i] = 1'b1;
            for (int j = 0; j < NLANE; j++)
                if (j != i) win[i] = win[i] && beats[i][j];
        end
    end

    logic [LANE_W-1:0]   best_c;
    logic [OCC_W-1:0]    best_free_c;
    logic                best_ok_c;
    always_comb begin
        best_c = '0; best_free_c = '0; best_ok_c = 1'b0;
        for (int i = 0; i < NLANE; i++)
            if (win[i]) begin
                best_c = LANE_W'(i);
                best_free_c = OCC_W'(LBW) - occ[i];
                best_ok_c = elig[i];
            end
    end

    // ------------------------------------------------------------------------------------------ input word
    wire                 w_noscan = in_word.desc.fl.malformed || in_word.desc.fl.oversize || in_word.desc.n == '0;
    wire [NEED_W-1:0]    w_nw     = NEED_W'(({1'b0, in_word.desc.n} + 25'd23) >> 4);
    wire [NEED_W-1:0]    need     = w_noscan ? '0 : w_nw;
    wire                 can_start = !started_r && best_ok_r && (best_free_r >= OCC_W'(need)) && ord_in_ready;
    assign in_ready = !in_word.frag_start || can_start;
    wire                 take   = in_valid && in_ready;
    wire                 start  = take && in_word.frag_start;
    wire [LANE_W-1:0]    lane   = in_word.frag_start ? best_r : cur_lane;
    wire [NEED_W-1:0]    need_w = in_word.frag_start ? need : cur_need;
    wire                 rollback = take && in_word.frag_end && !in_word.frag_start && in_word.desc.fl.malformed
                                    && cur_need != '0;

    // ------------------------------------------------------------------------------------------ state
    always_ff @(posedge clk) begin
        if (!rst_n) begin
            for (int i = 0; i < NLANE; i++) begin occ[i] <= '0; dq[i] <= '0; end
            rr <= '0; best_r <= '0; best_free_r <= '0; best_ok_r <= 1'b0; started_r <= 1'b0;
            cur_lane <= '0; cur_need <= '0;
        end else begin
            for (int i = 0; i < NLANE; i++) begin
                logic hit;
                hit = LANE_W'(i) == lane;
                occ[i] <= occ[i] + ((start && hit) ? OCC_W'(need) : '0)
                                 - ((rollback && hit) ? OCC_W'(cur_need) : '0)
                                 - OCC_W'(lb_rel_word[i]);
                dq[i] <= dq[i] + DQ_W'(start && hit) - DQ_W'(lb_rel_desc[i]);
            end
            best_r <= best_c;
            best_free_r <= best_free_c;
            best_ok_r <= best_ok_c;
            started_r <= start;
            if (start) begin
                rr <= (int'(best_r) == NLANE - 1) ? '0 : best_r + LANE_W'(1);
                cur_lane <= best_r;
                cur_need <= need;
            end
        end
    end

    // ------------------------------------------------------------------------------------------ lane ports
    always_ff @(posedge clk) begin
        if (!rst_n) begin
            lb_we <= '0; lb_cv <= '0; fd_valid <= 1'b0;
        end else begin
            for (int i = 0; i < NLANE; i++) begin
                lb_we[i] <= take && need_w != '0 && LANE_W'(i) == lane;
                lb_cv[i] <= take && in_word.frag_end && LANE_W'(i) == lane;
            end
            fd_valid <= take && in_word.frag_end;
        end
        lb_wdata  <= in_word.word;
        lb_wfirst <= in_word.first_byte[4:3];
        lb_wlast  <= in_word.last_byte[4:3];
        lb_wstart <= in_word.frag_start;
        lb_cdesc  <= in_word.desc;
        fd_fl     <= in_word.desc.fl;
    end

    // ------------------------------------------------------------------------------------------ order FIFO
    // The head goes through a km_skid (T12-fix2) so the consumer (km_rec's 16-way lane decode) starts from flops: the
    // FIFO's read data to the lanes' call/trace FIFOs was 12 levels, WNS -0.637 ns post-route OOC at 4.000 ns (km_top
    // NL16). Full rate, one cycle more latency, ORDER_DEPTH + 2 lane ids held in all.
    logic [$clog2(ORDER_DEPTH):0] ord_count;
    logic                         oh_valid, oh_ready;
    logic [LANE_W-1:0]            oh_lane;
    km_fifo #(.WIDTH(LANE_W), .DEPTH(ORDER_DEPTH)) u_ord (
        .clk, .rst_n,
        .in_valid(start), .in_ready(ord_in_ready), .in_data(best_r),
        .out_valid(oh_valid), .out_ready(oh_ready), .out_data(oh_lane), .count(ord_count));
    km_skid #(.WIDTH(LANE_W)) u_ord_head (
        .clk, .rst_n,
        .in_valid(oh_valid), .in_ready(oh_ready), .in_data(oh_lane),
        .out_valid(ord_valid), .out_ready(ord_ready), .out_data(ord_lane));

    // verilator lint_off UNUSEDSIGNAL
    wire unused_ok = ^ord_count ^ ^in_word.first_byte[2:0] ^ ^in_word.last_byte[2:0];
    // verilator lint_on UNUSEDSIGNAL

endmodule

`default_nettype wire
