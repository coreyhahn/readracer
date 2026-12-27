// SPDX-License-Identifier: Apache-2.0
// km_tokq: events + hc -> run-length tokens, tag allocation and the lookup issue FIFO. Spec: docs/rtl.md §6.1 (tag
// ring §6.2); contract arch.md §6 item 1 (the token stream of classify.cc:815-855).
//
//   Input: beats of up to two events (hevent_t, slot 0 first), the order of km_hash's output. A beat is offered when
//   in_valid != 0 (any slot pattern, 2'b10 included) and taken whole on in_valid != 0 && in_ready. in_ready is the
//   beat FIFO's (count < BEAT_DEPTH): it does not depend on in_valid. hc < MAH is computed here, at the input, for
//   GROUP events (the SKIP test of arch §4.3 with the CSR MAH; MAH = 0 skips nothing).
//
//   Tokens (km_pkg token_t), one per cycle at most, into the token FIFO (TOKQ_DEPTH 512):
//     - a segment's length is the next event's pos - its own pos, so a GROUP / REP / AMBIG is held as "pending"
//       until the next event of its fragment arrives;
//     - a skipped GROUP that follows a pending ZERO is absorbed into it (consecutive SKIP groups merge, §6.1);
//     - a non-skipped GROUP allocates tag = head of the 32-tag ring (stall while TAGS are in flight), pushes {hc, tag}
//       into the issue FIFO (ISSUE_DEPTH 16) at once and becomes the pending LOOKUP(tag);
//     - MATE and FEND emit the pending segment and are then emitted themselves with length 0 (FEND carries the
//       fragment flags in aux[2:0]); their own emission takes the next free token slot, without waiting for an event.
//   Per cycle: at most one token and one lookup; up to two events (a beat) when they need no more than that, which is
//   the common case (absorbed SKIP groups). A beat whose slot 1 cannot go in the same cycle as slot 0 is finished the
//   next cycle (done0).
//
//   Tags: allocated here in token order (head pointer), freed by km_replay in the same order (tag_free, one pulse per
//   replayed LOOKUP); infl = tags in flight. Simulation check: the token lengths of a fragment sum to its FEND pos
//   (= kmer_count, docs/rtl.md §6.3).

`default_nettype none

module km_tokq
    import km_pkg::*;
#(
    parameter int BEAT_DEPTH = 4                  // input beat FIFO (decouples in_ready from the sequencer)
) (
    input  wire                   clk,
    input  wire                   rst_n,
    input  wire  [HC_W-1:0]       mah,            // CSR MAH (static while BUSY)

    input  wire  [1:0]            in_valid,       // per slot; a beat is offered when != 0
    output logic                  in_ready,
    input  wire  hevent_t [1:0]   in_ev,          // slot 0 is the older event

    output logic                  iss_valid,      // lookup issue (to km_home via km_net)
    input  wire                   iss_ready,
    output logic [HC_W-1:0]       iss_hc,
    output logic [TAG_W-1:0]      iss_tag,

    output logic                  tok_valid,      // token FIFO head (to km_replay)
    input  wire                   tok_ready,
    output token_t                tok,

    input  wire                   tag_free        // km_replay replayed a LOOKUP: its tag is free
);
    // ------------------------------------------------------------------------------------------ input beat FIFO
    typedef struct packed {
        logic               v;
        ev_kind_e           kind;
        logic [CNT_W-1:0]   pos;
        frag_flags_t        fl;
        logic               skip;     // GROUP with hc < MAH
        logic [HC_W-1:0]    hc;
    } slot_t;

    slot_t [1:0] bin, bh;
    logic        bq_out_valid, bq_pop;
    logic [$clog2(BEAT_DEPTH):0] bq_count;

    always_comb begin
        for (int i = 0; i < 2; i++) begin
            bin[i].v    = in_valid[i];
            bin[i].kind = in_ev[i].ev.kind;
            bin[i].pos  = in_ev[i].ev.pos;
            bin[i].fl   = in_ev[i].ev.fl;
            bin[i].skip = in_ev[i].hc < mah;
            bin[i].hc   = in_ev[i].hc;
        end
    end

    km_fifo #(.WIDTH($bits(slot_t) * 2), .DEPTH(BEAT_DEPTH)) u_beatq (
        .clk, .rst_n,
        .in_valid(in_valid != 2'b00), .in_ready, .in_data(bin),
        .out_valid(bq_out_valid), .out_ready(bq_pop), .out_data(bh), .count(bq_count));

    // -------------------------------------------------------------------------------------------- state
    typedef struct packed {
        logic                  v;
        logic                  cmp;     // MATE / FEND: complete (length 0), emitted at the next free token slot
        tok_kind_e             kind;
        logic [CNT_W-1:0]      pos;
        logic [TOK_AUX_W-1:0]  aux;
    } pend_t;

    pend_t            p_q, p_d;
    logic             done0_q, done0_d;
    logic [TAG_W-1:0] head_q;
    logic [TAG_W:0]   infl_q;

    logic             tq_in_ready, iq_in_ready;
    logic             tok_push, iss_push;
    token_t           tok_d;
    logic [CNT_W-1:0] tok_pos;          // the emitted segment's own pos (FEND: kmer_count), simulation check only
    logic [HC_W-1:0]  iss_hc_d;
    logic [1:0]       take;

    // ------------------------------------------------------------------------------------------- sequencer
    always_comb begin
        pend_t p;
        logic  tok_av, lk_av, blk, absorb, need_tok, need_lk;
        slot_t s;

        p        = p_q;
        tok_av   = tq_in_ready;
        lk_av    = iq_in_ready && (infl_q < (TAG_W+1)'(TAGS));
        blk      = !bq_out_valid;
        take     = 2'b00;
        tok_push = 1'b0;
        tok_d    = '0;
        tok_pos  = '0;
        iss_push = 1'b0;
        iss_hc_d = '0;
        absorb   = 1'b0;
        need_tok = 1'b0;
        need_lk  = 1'b0;

        for (int i = 0; i < 2; i++) begin
            s = bh[i];
            if (!blk) begin
                if (!s.v || (i == 0 && done0_q)) begin
                    take[i] = 1'b1;                                     // empty slot, or done last cycle
                end else begin
                    absorb   = s.kind == EV_GROUP && s.skip && p.v && !p.cmp && p.kind == TK_ZERO;
                    need_tok = p.v && !absorb;                          // the pending token is emitted
                    need_lk  = s.kind == EV_GROUP && !s.skip;
                    if ((need_tok && !tok_av) || (need_lk && !lk_av)) begin
                        blk = 1'b1;                                     // this slot and the later one wait
                    end else begin
                        take[i] = 1'b1;
                        if (need_tok) begin
                            tok_push   = 1'b1;
                            tok_av     = 1'b0;
                            tok_d.kind = p.kind;
                            tok_d.len  = p.cmp ? '0 : s.pos - p.pos;
                            tok_d.aux  = p.aux;
                            tok_pos    = p.pos;
                        end
                        if (need_lk) begin
                            iss_push = 1'b1;
                            iss_hc_d = s.hc;
                            lk_av    = 1'b0;
                        end
                        if (!absorb) begin
                            p.v   = 1'b1;
                            p.pos = s.pos;
                            p.aux = '0;
                            case (s.kind)
                                EV_GROUP: begin
                                    p.cmp  = 1'b0;
                                    p.kind = s.skip ? TK_ZERO : TK_LOOKUP;
                                    if (!s.skip) p.aux = TOK_AUX_W'(head_q);
                                end
                                EV_REP:   begin p.cmp = 1'b0; p.kind = TK_REP;   end
                                EV_AMBIG: begin p.cmp = 1'b0; p.kind = TK_AMBIG; end
                                EV_MATE:  begin p.cmp = 1'b1; p.kind = TK_MATE;  end
                                default:  begin                                  // EV_FEND
                                    p.cmp  = 1'b1;
                                    p.kind = TK_FEND;
                                    p.aux  = TOK_AUX_W'(s.fl);
                                end
                            endcase
                        end
                    end
                end
            end
        end

        // a complete MATE / FEND goes out on its own when no event used the token slot
        if (p.v && p.cmp && tok_av) begin
            tok_push   = 1'b1;
            tok_d.kind = p.kind;
            tok_d.len  = '0;
            tok_d.aux  = p.aux;
            tok_pos    = p.pos;
            p.v        = 1'b0;
        end

        p_d     = p;
        bq_pop  = bq_out_valid && take == 2'b11;
        done0_d = bq_out_valid && !bq_pop && take[0];
    end

    always_ff @(posedge clk) begin
        if (!rst_n) begin
            p_q     <= '0;
            done0_q <= 1'b0;
            head_q  <= '0;
            infl_q  <= '0;
        end else begin
            p_q     <= p_d;
            done0_q <= done0_d;
            if (iss_push) head_q <= head_q + TAG_W'(1);
            infl_q  <= infl_q + (TAG_W+1)'(iss_push) - (TAG_W+1)'(tag_free);
        end
    end

    // ------------------------------------------------------------------------------------- issue and token FIFOs
    issue_t iq_in, iq_out;
    assign iq_in.hc  = iss_hc_d;
    assign iq_in.tag = head_q;

    km_fifo #(.WIDTH($bits(issue_t)), .DEPTH(ISSUE_DEPTH)) u_issq (
        .clk, .rst_n,
        .in_valid(iss_push), .in_ready(iq_in_ready), .in_data(iq_in),
        .out_valid(iss_valid), .out_ready(iss_ready), .out_data(iq_out),
        // verilator lint_off PINCONNECTEMPTY
        .count());
        // verilator lint_on PINCONNECTEMPTY
    assign iss_hc  = iq_out.hc;
    assign iss_tag = iq_out.tag;

    km_fifo #(.WIDTH($bits(token_t)), .DEPTH(TOKQ_DEPTH)) u_tokq (
        .clk, .rst_n,
        .in_valid(tok_push), .in_ready(tq_in_ready), .in_data(tok_d),
        .out_valid(tok_valid), .out_ready(tok_ready), .out_data(tok),
        // verilator lint_off PINCONNECTEMPTY
        .count());
        // verilator lint_on PINCONNECTEMPTY

    // ------------------------------------------------------------------------------------ simulation checks
`ifndef SYNTHESIS
    logic [CNT_W-1:0] sum_q;     // token lengths of the current fragment so far
    always_ff @(posedge clk) begin
        if (!rst_n) begin
            sum_q <= '0;
        end else begin
            if (tok_push) begin
                if (tok_d.kind == TK_FEND) begin
                    if (sum_q != tok_pos)
                        $fatal(1, "km_tokq: token lengths sum to %0d, FEND pos (kmer_count) %0d", sum_q, tok_pos);
                    sum_q <= '0;
                end else begin
                    sum_q <= sum_q + tok_d.len;
                end
            end
            if (tag_free && infl_q == '0)
                $fatal(1, "km_tokq: tag_free with no tag in flight");
        end
    end
`endif

    wire unused = &{1'b0, bq_count};

endmodule

`default_nettype wire
