// SPDX-License-Identifier: Apache-2.0
// km_events: REPEAT detection and event generation of one lane, and its 4-bank event FIFO. Spec: docs/rtl.md §5.3
// (events, REPEAT without a W-wide prefix scan), §5.2 (MATE, FEND, MALFORMED / OVERSIZE), §2.2 (scan_out_t in,
// event_t out); contract arch.md §6 item 1 (classify.cc:815-855).
//
// Per mate: last_mm = the minimizer of the mate's last clean item (UINT64_MAX at the mate's start, classify.cc:830:
// lm_v = 0), and the state of the mate's previous item (none / ambiguous / clean). Per item i of a beat (in order):
//   prev item  = item i-1 of the beat if there is one, else the carried state;
//   eq_i       = mm_i equals the last clean minimizer: mm_{i-1} if item i-1 is in the beat and clean, else last_mm.
//                (A clean item after an ambiguous one is at least 34 items after the last clean one, W = 4 < 34: the
//                last clean minimizer is then always last_mm; four 62-bit equality compares, no chain.)
//   AMBIG(pos) at an ambiguous item that is the mate's first or follows a clean one;
//   GROUP(pos, mm) at a clean item with !eq_i;  REP(pos) at a clean item with eq_i that follows an ambiguous one;
//   MATE(pos) on the mate_bdry beat; FEND(pos = kmer_count, fl = desc.fl) on the frag_end beat, after its items.
//   A MALFORMED or OVERSIZE fragment's FEND carries that flag alone (arch.md §10.2), whatever desc.fl says (a 5 may
//   have been seen before the fragment was found MALFORMED): MALFORMED clears oversize and paired, OVERSIZE clears
//   paired (MALFORMED wins, the check order of arch.md §10.1); km_replay passes the flags on unchanged.
// pos counts the fragment's items (both mates; the border is not an item). mm is 0 except on GROUP, fl 0 except on
// FEND (the stage-file encoding). Items of a mate_bdry beat are ignored (km_scan gives none).
//
// Pipeline: EA (decode, combinational on in_scan and the carried state) -> EB register (up to NS = 6 sources: four
// items, MATE, FEND; with their FIFO slots) -> written into the FIFO, up to 4 entries per cycle (bank (wr + k) mod 4
// takes slot k). A beat has at most 5 events (4 items + FEND; MATE comes alone or with FEND); a 5-event beat is
// written in two cycles and in_ready is 0 while it waits (one bubble). Latency: an accepted beat's events are at the
// output 2 cycles later.
// Output: out_valid[0] = count >= 1, out_valid[1] = count >= 2; out_ev[0] is the head, out_ev[1] the next. A consumer
// takes the head with out_ready[0] and, in the same cycle, the next with out_ready[1]: out_ready[1] alone takes
// nothing. out_valid / out_ev depend on registers only (LUTRAM read at a registered address).
// in_ready = space_ok (a register: room for 10 more entries after this cycle's writes and pops, i.e. for EB's rest
// plus a new 5-event beat) && EB holds no 5-event beat; it does not depend on in_valid, in_scan or out_ready.

`default_nettype none

module km_events
    import km_pkg::*;
#(
    parameter int DEPTH = 64        // event FIFO entries: 4 banks of DEPTH / 4 (LUTRAM); a power of two >= 16
) (
    input  wire              clk,
    input  wire              rst_n,
    input  wire              in_valid,
    output logic             in_ready,
    input  wire scan_out_t   in_scan,
    output logic [1:0]       out_valid,
    input  wire  [1:0]       out_ready,
    output event_t [1:0]     out_ev
);
    localparam int NS  = W + 2;             // event sources of a beat: items 0..3, MATE, FEND
    localparam int AW  = $clog2(DEPTH);
    localparam int BD  = DEPTH / 4;
    localparam int BW  = AW - 2;
    localparam int CW  = AW + 1;
    localparam int S_MATE = W;
    localparam int S_FEND = W + 1;
    localparam int EVW = $bits(event_t);

    if (DEPTH < 16 || (1 << AW) != DEPTH) begin : g_bad_param
        $error("km_events: DEPTH must be a power of two >= 16");
    end

    wire in_fire = in_valid && in_ready;

    // ------------------------------------------------------------------------------------ EA: decode
    logic [MM_W-1:0]  last_mm;      // the mate's last clean minimizer
    logic             lm_v;         // ... exists (else UINT64_MAX)
    logic             pv;           // the mate has had an item
    logic             pa;           // ... and its last item was ambiguous
    logic [CNT_W-1:0] pos_cnt;      // items of the fragment before this beat

    logic [W-1:0]     it, am;
    logic [W-1:0]     eq, pex, pam;
    logic [NS-1:0]    src_v;
    event_t           src_ev  [NS];
    logic [2:0]       src_slot [NS];
    logic [2:0]       n_src;
    logic [2:0]       n_it;
    logic             any_it, any_clean;
    logic [MM_W-1:0]  mm_lastclean;
    logic             am_lastit;

    always_comb begin
        logic [2:0] k;
        it = in_scan.mate_bdry ? '0 : in_scan.item;
        am = in_scan.amb;
        k  = '0;
        for (int i = 0; i < W; i++) begin
            if (i > 0 && it[i-1]) begin
                pex[i] = 1'b1;
                pam[i] = am[i-1];
                eq[i]  = am[i-1] ? (lm_v && in_scan.mm[i] == last_mm) : (in_scan.mm[i] == in_scan.mm[i-1]);
            end else begin
                pex[i] = pv;
                pam[i] = pa;
                eq[i]  = lm_v && in_scan.mm[i] == last_mm;
            end
            src_ev[i].pos = pos_cnt + CNT_W'(k);
            src_ev[i].fl  = '0;
            if (am[i]) begin
                src_v[i]       = it[i] && (!pex[i] || !pam[i]);
                src_ev[i].kind = EV_AMBIG;
                src_ev[i].mm   = '0;
            end else if (!eq[i]) begin
                src_v[i]       = it[i];
                src_ev[i].kind = EV_GROUP;
                src_ev[i].mm   = in_scan.mm[i];
            end else begin
                src_v[i]       = it[i] && pam[i];
                src_ev[i].kind = EV_REP;
                src_ev[i].mm   = '0;
            end
            k = k + 3'(it[i]);
        end
        n_it = k;
        src_v[S_MATE]  = in_scan.mate_bdry;
        src_ev[S_MATE] = '{kind: EV_MATE, pos: pos_cnt, mm: '0, fl: '0};
        src_v[S_FEND]  = in_scan.frag_end;
        src_ev[S_FEND] = '{kind: EV_FEND, pos: pos_cnt + CNT_W'(n_it), mm: '0,
                           fl: '{malformed: in_scan.desc.fl.malformed,
                                 oversize:  in_scan.desc.fl.oversize && !in_scan.desc.fl.malformed,
                                 paired:    in_scan.desc.fl.paired && !in_scan.desc.fl.malformed
                                            && !in_scan.desc.fl.oversize}};
        k = '0;
        for (int s = 0; s < NS; s++) begin
            src_slot[s] = k;
            k = k + 3'(src_v[s]);
        end
        n_src = k;
        // the carried state after this beat
        any_it = 1'b0;
        any_clean = 1'b0;
        am_lastit = 1'b0;
        mm_lastclean = last_mm;
        for (int i = 0; i < W; i++) begin
            if (it[i]) begin
                any_it    = 1'b1;
                am_lastit = am[i];
                if (!am[i]) begin
                    any_clean    = 1'b1;
                    mm_lastclean = in_scan.mm[i];
                end
            end
        end
    end

    always_ff @(posedge clk) begin
        if (!rst_n) begin
            lm_v    <= 1'b0;
            pv      <= 1'b0;
            pa      <= 1'b0;
            pos_cnt <= '0;
        end else if (in_fire) begin
            if (in_scan.mate_bdry || in_scan.frag_end) begin
                lm_v <= 1'b0;
                pv   <= 1'b0;
                pa   <= 1'b0;
            end else if (any_it) begin
                pv <= 1'b1;
                pa <= am_lastit;
                if (any_clean) lm_v <= 1'b1;
            end
            pos_cnt <= in_scan.frag_end ? '0 : pos_cnt + CNT_W'(n_it);
        end
    end

    always_ff @(posedge clk) begin
        if (in_fire && any_clean && !in_scan.mate_bdry && !in_scan.frag_end) last_mm <= mm_lastclean;
    end

    // -------------------------------------------------------------------------- EB: the beat's events
    logic [NS-1:0] eb_v;
    event_t        eb_ev   [NS];
    logic [2:0]    eb_slot [NS];
    logic [2:0]    pend;            // events in EB not yet written (0..5)
    logic [2:0]    nw;              // written this cycle (0..4)
    logic          space_ok;

    assign nw       = (pend > 3'd4) ? 3'd4 : pend;
    assign in_ready = space_ok && pend != 3'd5;

    always_ff @(posedge clk) begin
        if (!rst_n) begin
            eb_v <= '0;
            pend <= '0;
        end else if (in_fire) begin
            eb_v <= src_v;
            pend <= n_src;
        end else if (pend > 3'd4) begin             // the 5th event (slot 4) stays for the next cycle
            for (int s = 0; s < NS; s++) eb_v[s] <= eb_v[s] && eb_slot[s][2];
            pend <= pend - 3'd4;
        end else begin
            eb_v <= '0;
            pend <= '0;
        end
    end

    always_ff @(posedge clk) begin
        if (in_fire) begin
            for (int s = 0; s < NS; s++) begin
                eb_ev[s]   <= src_ev[s];
                eb_slot[s] <= src_slot[s];
            end
        end else if (pend > 3'd4) begin
            for (int s = 0; s < NS; s++) eb_slot[s] <= {1'b0, eb_slot[s][1:0]};
        end
    end

    // ---------------------------------------------------------------------------- the event FIFO
    logic [AW-1:0]  wr, rd;
    logic [CW-1:0]  count;
    logic [1:0]     npop;
    logic [CW-1:0]  count_nx;
    event_t         rdata [4];

    assign out_valid[0] = count != '0;
    assign out_valid[1] = count > CW'(1);
    assign npop = (out_valid[0] && out_ready[0]) ? ((out_valid[1] && out_ready[1]) ? 2'd2 : 2'd1) : 2'd0;
    assign count_nx = count + CW'(nw) - CW'(npop);

    for (genvar j = 0; j < 4; j++) begin : g_bank
        (* ram_style = "distributed" *)
        logic [EVW-1:0] mem [BD];       // a plain vector array: Vivado infers LUTRAM (a struct array was not)
        logic [1:0]    kj;              // the slot this bank takes this cycle
        logic [1:0]    kr;              // the read slot this bank serves (0: the head)
        logic          wc, rc;          // wr[1:0] + kj > 3, rd[1:0] + kr > 3: the bank's slot is in the next row
        logic          we;
        event_t        wdata;
        logic [BW-1:0] waddr, raddr;

        always_comb begin
            kj    = 2'(j) - wr[1:0];
            kr    = 2'(j) - rd[1:0];
            wc    = kj > ~wr[1:0];
            rc    = kr > ~rd[1:0];
            we    = {1'b0, kj} < nw;
            wdata = '0;
            for (int s = 0; s < NS; s++)
                if (eb_v[s] && eb_slot[s][1:0] == kj && !eb_slot[s][2]) wdata = wdata | eb_ev[s];
            waddr = wr[AW-1:2] + BW'(wc);
            raddr = rd[AW-1:2] + BW'(rc);
        end

        always_ff @(posedge clk) begin
            if (we) mem[waddr] <= EVW'(wdata);
        end

        assign rdata[j] = event_t'(mem[raddr]);
    end

    assign out_ev[0] = rdata[rd[1:0]];
    assign out_ev[1] = rdata[rd[1:0] + 2'd1];

    always_ff @(posedge clk) begin
        if (!rst_n) begin
            wr       <= '0;
            rd       <= '0;
            count    <= '0;
            space_ok <= 1'b0;
        end else begin
            wr       <= wr + AW'(nw);
            rd       <= rd + AW'(npop);
            count    <= count_nx;
            space_ok <= count_nx + CW'(10) <= CW'(DEPTH);
        end
    end

endmodule

`default_nettype wire
