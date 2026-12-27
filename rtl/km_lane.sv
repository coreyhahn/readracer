// SPDX-License-Identifier: Apache-2.0
// km_lane: one lane of the kmer engine. Spec: docs/rtl.md §2.1 (km_lane), §2.2 (links), §5 (scanner), §6.1-§6.4
// (tokens, tag ring, replay, order and the deadlock rules).
//
//   km_lbuf -> km_scan -> km_events -> km_hash x NH_LANE (2) -> km_tokq -> km_replay, plus the trace FIFO
//   (TRACE_DEPTH 1024 x 64 b trace_rec_t) and the call FIFO (CALL_DEPTH 32 x 96 b call_body_t = CALL bits [127:32]).
//
//   Event order across the two hash units (ruling T8-c). km_events offers up to two events per cycle (slot 1 only
//   with slot 0). Strict round-robin both ways: event number e of the lane goes to km_hash[e mod 2] (pointer dp: the
//   unit that takes the next event), and the beats for km_tokq are read back the same way (pointer cp: the unit that
//   holds the next event; slot 0 = that unit's head, slot 1 = the other unit's head, offered only together with
//   slot 0). Each km_hash is in order, so the event stream reaching km_tokq is km_events' stream exactly. Every event
//   passes through a hash unit (non-GROUP events with key 0), so no event can overtake another. The hash tag carries
//   {kind, pos, fl}; mm is not needed after the hash (hevent_t.ev.mm is 0 at km_tokq).
//
//   Lookups leave on iss_* (issue_t {hc, tag}; km_tokq's issue FIFO head, in tag order) to km_net; results come back
//   on ret_* (lret_t), always accepted (km_replay's result RAM).
//
//   Vote request and the call FIFO (deadlock rule (a), rtl.md §6.4): a vote request is offered (vq_valid) only while
//   the call FIFO has room for its CALL counting every request already accepted whose CALL has not been written yet:
//   credit = cf_count + pend < CALL_DEPTH. The vote side writes the CALL into cw_* (cw_ready is 1 whenever a
//   request was accepted: the credit reserved the slot; a write without a pending request or into a full FIFO stops
//   the simulation). Once vq_valid is 1 it stays 1 until vq_ready (the credit can only grow while a request waits:
//   a CALL is written only for an accepted request, which frees one pend for the slot it takes), so a vote arbiter
//   may treat it as a plain valid. vq_valid is the request "with credit": nothing else needs to be checked.
//
//   km_rec reads the trace FIFO (tf_*) up to and including a fragment's END (only when TRACE_EN) and then the call
//   FIFO (cf_*). Buffer write port and rel_* pulses: km_lbuf's (km_dispatch drives them).
//   T12-fix4: tf_* and cf_* leave through a km_skid each (every output a flip-flop, full rate, +1 cycle FIFO to km_rec),
//   so km_rec's 16-lane select and pop decode no longer reach the FIFOs' pointers and read addresses. The call
//   credit still counts the call FIFO only (a word in the skid has left it): the FIFO's room is what the credit guards.
//   CSRs (static while BUSY): cfg_mah (km_tokq SKIP test), cfg_trace_en (km_replay). cfg_mah is registered in each lane
//   (mah_q, Gate 2 carry I1): km_csr's register to 16 SKIP compares was the worst path of Gate 1's km_top.

`default_nettype none

module km_lane
    import km_pkg::*;
#(
    parameter int DESC_DEPTH = LBUF_DESC_DEPTH    // = km_dispatch DESC_DEPTH
) (
    input  wire                 clk,
    input  wire                 rst_n,
    // configuration
    input  wire  [HC_W-1:0]     cfg_mah,
    input  wire                 cfg_trace_en,
    // buffer write (km_dispatch)
    input  wire                 wr_en,
    input  wire  [AXIS_W-1:0]   wr_data,
    input  wire  [1:0]          wr_first,
    input  wire  [1:0]          wr_last,
    input  wire                 wr_start,
    input  wire                 cm_valid,
    input  frag_desc_t          cm_desc,
    output logic                rel_word,
    output logic                rel_desc,
    // lookup issue (to km_net)
    output logic                iss_valid,
    input  wire                 iss_ready,
    output issue_t              iss,
    // lookup result (from km_net), always accepted
    input  wire                 ret_valid,
    input  lret_t               ret,
    // vote request (offered only with call-FIFO credit)
    output logic                vq_valid,
    input  wire                 vq_ready,
    output vote_req_t           vq,
    // call FIFO write (km_vote's response for this lane)
    input  wire                 cw_valid,
    output logic                cw_ready,
    input  call_body_t          cw_data,
    // call FIFO read (km_rec)
    output logic                cf_valid,
    input  wire                 cf_ready,
    output call_body_t          cf_data,
    // trace FIFO read (km_rec)
    output logic                tf_valid,
    input  wire                 tf_ready,
    output trace_rec_t          tf_data
);
    if (NH_LANE != 2) begin : g_bad_nh
        $error("km_lane: the event distribution is written for NH_LANE = 2 (km_events gives two events per cycle)");
    end

    // ------------------------------------------------------------------------------------- buffer and scanner
    logic       sb_valid, sb_ready;
    sym_beat_t  sb;
    logic       so_valid, so_ready;
    scan_out_t  so;
    logic [1:0] ev_valid, ev_ready;
    event_t [1:0] ev;

    km_lbuf #(.DESC_DEPTH(DESC_DEPTH)) u_lbuf (
        .clk, .rst_n,
        .wr_en, .wr_data, .wr_first, .wr_last, .wr_start, .cm_valid, .cm_desc,
        .rel_word, .rel_desc,
        .o_valid(sb_valid), .o_ready(sb_ready), .o_beat(sb));

    km_scan u_scan (
        .clk, .rst_n,
        .in_valid(sb_valid), .in_ready(sb_ready), .in_beat(sb),
        .out_valid(so_valid), .out_ready(so_ready), .out_scan(so));

    km_events u_events (
        .clk, .rst_n,
        .in_valid(so_valid), .in_ready(so_ready), .in_scan(so),
        .out_valid(ev_valid), .out_ready(ev_ready), .out_ev(ev));

    // ------------------------------------------------------------------------------------------ hash pair
    typedef struct packed {
        ev_kind_e          kind;
        logic [CNT_W-1:0]  pos;
        frag_flags_t       fl;
    } evtag_t;
    localparam int ET_W = $bits(evtag_t);

    logic          dp, cp;                     // distribution / collection pointers (unit of the next event)
    logic [1:0]    h_in_valid, h_in_ready, h_out_valid, h_out_ready;
    logic [63:0]   h_in_key [2];
    evtag_t        h_in_tag [2];
    logic [63:0]   h_out_hc [2];
    evtag_t        h_out_tag [2];

    // distribution: slot 0 -> unit dp, slot 1 -> unit !dp (only together with slot 0)
    wire r_a = dp ? h_in_ready[1] : h_in_ready[0];     // unit for slot 0
    wire r_b = dp ? h_in_ready[0] : h_in_ready[1];     // unit for slot 1
    wire t0  = ev_valid[0] && r_a;
    wire t1  = ev_valid[1] && r_a && r_b;
    assign ev_ready = {r_a && r_b, r_a};

    always_comb begin
        evtag_t g0, g1;
        g0 = '{kind: ev[0].kind, pos: ev[0].pos, fl: ev[0].fl};
        g1 = '{kind: ev[1].kind, pos: ev[1].pos, fl: ev[1].fl};
        h_in_valid[0] = dp ? (ev_valid[1] && r_a) : ev_valid[0];
        h_in_valid[1] = dp ? ev_valid[0] : (ev_valid[1] && r_a);
        h_in_key[0]   = {2'b00, dp ? ev[1].mm : ev[0].mm};
        h_in_key[1]   = {2'b00, dp ? ev[0].mm : ev[1].mm};
        h_in_tag[0]   = dp ? g1 : g0;
        h_in_tag[1]   = dp ? g0 : g1;
    end

    for (genvar u = 0; u < 2; u++) begin : g_hash
        km_hash #(.T(ET_W)) u_hash (
            .clk, .rst_n,
            .in_valid(h_in_valid[u]), .in_ready(h_in_ready[u]), .in_key(h_in_key[u]), .in_tag(h_in_tag[u]),
            .out_valid(h_out_valid[u]), .out_ready(h_out_ready[u]), .out_hc(h_out_hc[u]), .out_tag(h_out_tag[u]));
    end

    // collection: slot 0 = unit cp's head, slot 1 = the other unit's head (offered only with slot 0)
    logic [1:0]      tq_in_valid;
    logic            tq_in_ready;
    hevent_t [1:0]   tq_in_ev;
    wire a_v = cp ? h_out_valid[1] : h_out_valid[0];
    wire b_v = cp ? h_out_valid[0] : h_out_valid[1];
    assign tq_in_valid = {a_v && b_v, a_v};

    always_comb begin
        hevent_t e0, e1;
        e0.ev.kind = h_out_tag[0].kind; e0.ev.pos = h_out_tag[0].pos; e0.ev.mm = '0; e0.ev.fl = h_out_tag[0].fl;
        e0.hc      = h_out_hc[0];
        e1.ev.kind = h_out_tag[1].kind; e1.ev.pos = h_out_tag[1].pos; e1.ev.mm = '0; e1.ev.fl = h_out_tag[1].fl;
        e1.hc      = h_out_hc[1];
        tq_in_ev[0] = cp ? e1 : e0;
        tq_in_ev[1] = cp ? e0 : e1;
        h_out_ready[0] = cp ? (tq_in_ready && a_v) : tq_in_ready;
        h_out_ready[1] = cp ? tq_in_ready : (tq_in_ready && a_v);
    end

    always_ff @(posedge clk) begin
        if (!rst_n) begin
            dp <= 1'b0;
            cp <= 1'b0;
        end else begin
            dp <= dp ^ (t0 && !t1);                              // an odd number of events went in
            cp <= cp ^ (tq_in_ready && a_v && !b_v);             // an odd number of events came out
        end
    end

    // ------------------------------------------------------------------------------------- tokens and replay
    logic         tok_valid, tok_ready, tag_free;
    token_t       tok;
    logic [HC_W-1:0]  iss_hc;
    logic [TAG_W-1:0] iss_tag;

    (* dont_touch = "true" *) logic [HC_W-1:0] mah_q;      // this lane's copy of MAH, one cycle late (static while BUSY)
    always_ff @(posedge clk) mah_q <= cfg_mah;

    km_tokq u_tokq (
        .clk, .rst_n, .mah(mah_q),
        .in_valid(tq_in_valid), .in_ready(tq_in_ready), .in_ev(tq_in_ev),
        .iss_valid, .iss_ready, .iss_hc, .iss_tag,
        .tok_valid, .tok_ready, .tok,
        .tag_free);
    assign iss.hc  = iss_hc;
    assign iss.tag = iss_tag;

    logic         tr_valid, tr_ready;
    trace_rec_t   tr_rec;
    logic         rp_vq_valid, rp_vq_ready;

    km_replay u_replay (
        .clk, .rst_n, .trace_en(cfg_trace_en),
        .tok_valid, .tok_ready, .tok,
        .ret_valid, .ret_tag(ret.tag), .ret_taxon(ret.taxon), .ret_overrun(ret.overrun),
        .tag_free,
        .tr_valid, .tr_ready, .tr_rec,
        .vq_valid(rp_vq_valid), .vq_ready(rp_vq_ready), .vq);

    // ----------------------------------------------------------------------------------------- trace FIFO
    logic       tq_valid, tq_ready;            // trace FIFO head -> output skid (T12-fix4)
    trace_rec_t tq_data;

    km_fifo #(.WIDTH($bits(trace_rec_t)), .DEPTH(TRACE_DEPTH)) u_trace (
        .clk, .rst_n,
        .in_valid(tr_valid), .in_ready(tr_ready), .in_data(tr_rec),
        .out_valid(tq_valid), .out_ready(tq_ready), .out_data(tq_data),
        // verilator lint_off PINCONNECTEMPTY
        .count());
        // verilator lint_on PINCONNECTEMPTY

    km_skid #(.WIDTH($bits(trace_rec_t))) u_trace_out (
        .clk, .rst_n,
        .in_valid(tq_valid), .in_ready(tq_ready), .in_data(tq_data),
        .out_valid(tf_valid), .out_ready(tf_ready), .out_data(tf_data));

    // ------------------------------------------------------------------------------- call FIFO and its credit
    localparam int CC_W = $clog2(CALL_DEPTH) + 1;
    logic [CC_W-1:0] cf_count;
    logic [CC_W-1:0] pend;                     // requests accepted whose CALL is not written yet
    logic            cf_in_ready;
    logic            cq_valid, cq_ready;           // call FIFO head -> output skid (T12-fix4)
    call_body_t      cq_data;

    wire credit = ({1'b0, cf_count} + {1'b0, pend}) < (CC_W+1)'(CALL_DEPTH);
    assign vq_valid    = rp_vq_valid && credit;
    assign rp_vq_ready = vq_ready && credit;
    assign cw_ready    = cf_in_ready;

    km_fifo #(.WIDTH($bits(call_body_t)), .DEPTH(CALL_DEPTH)) u_call (
        .clk, .rst_n,
        .in_valid(cw_valid), .in_ready(cf_in_ready), .in_data(cw_data),
        .out_valid(cq_valid), .out_ready(cq_ready), .out_data(cq_data), .count(cf_count));

    km_skid #(.WIDTH($bits(call_body_t))) u_call_out (
        .clk, .rst_n,
        .in_valid(cq_valid), .in_ready(cq_ready), .in_data(cq_data),
        .out_valid(cf_valid), .out_ready(cf_ready), .out_data(cf_data));

    always_ff @(posedge clk) begin
        if (!rst_n) pend <= '0;
        else        pend <= pend + CC_W'(vq_valid && vq_ready) - CC_W'(cw_valid && cf_in_ready);
    end

`ifndef SYNTHESIS
    always_ff @(posedge clk) begin
        if (rst_n && cw_valid && !cf_in_ready) $fatal(1, "km_lane: CALL written into a full call FIFO");
        if (rst_n && cw_valid && pend == '0 && !(vq_valid && vq_ready))
            $fatal(1, "km_lane: CALL written with no vote request pending");
    end
`endif

endmodule

`default_nettype wire
