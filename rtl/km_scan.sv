// SPDX-License-Identifier: Apache-2.0
// km_scan: the minimizer scanner of one lane, W = 4 symbols per cycle. Spec: docs/rtl.md §5.1 (the windowed
// formulation), §5.2 (datapath), §2.2 (lbuf -> scan, sym_beat_t; scan -> events, scan_out_t); contract arch.md §3.
//
// Per mate, position e = 0, 1, ... and run(e) = consecutive base symbols (0-3) ending at e (a 4, the mate start or the
// fragment start resets it; saturating at K-1 = 34):
//   - an item (a k-mer) ends at e iff e >= K-1 = 34;  it is ambiguous iff run(e) < 34;
//   - the l-mer ending at e is valid iff run(e) >= L = 31; cand(e) = (min(fwd, rc) & SEED) ^ TOGGLE62, with bit 62 set
//     when the l-mer is invalid (+inf);
//   - mm(e) = min(cand(e-4 .. e)) ^ TOGGLE62 (meaningful for a clean item only).
// Every item's window e-4 .. e lies inside its mate (e >= 34), so neither the history nor the carried candidates
// need clearing for correctness; they are cleared at a mate / fragment end anyway (run = 0 makes the l-mers across
// the boundary invalid).
//
// Input beats (km_lbuf): sym[0 .. nvalid-1] in order (nvalid 0-4; any beat may be partial); a mate_bdry beat is the
// 5 alone (its sym / nvalid are ignored) and ends mate 1; frag_end ends the fragment after the beat's symbols. The
// beat of a MALFORMED or OVERSIZE fragment (desc.fl) is passed on with no item and no mate_bdry: km_events then
// emits only FEND(0, fl). nvalid > 4 is taken as 4.
//
// Pipeline (one 62/63-bit compare-mux level per stage, docs/rtl.md §5.2), all stages advancing together:
//   S0 (input)  run(e), e, item / amb / l-mer-valid per position, the 34-base window vector (history 30 + 4 new)
//   S1          four canonical l-mers: fwd < rc compare + mux; & SEED and ^ TOGGLE62 are wiring and inverters
//   S2          m2[j] = min(c[j], c[j+1]), j = 0..5, over c = 4 carried candidates ++ 4 new ones
//   S3          m4[i] = min(m2[i], m2[i+2])
//   S4          m5[i] = min(m4[i], c[i+4]); mm = m5 ^ TOGGLE62 -> the output register
// Latency: an accepted beat is at the output 5 cycles later (5 register stages). Throughput: one beat per cycle.
// Flow control: adv = !out_valid || out_ready; every pipeline register is enabled by adv; in_ready = adv (it depends
// on out_valid, a register, and on out_ready only; km_events' in_ready is a register).

`default_nettype none

module km_scan
    import km_pkg::*;
(
    input  wire              clk,
    input  wire              rst_n,
    input  wire              in_valid,
    output logic             in_ready,
    input  wire sym_beat_t   in_beat,
    output logic             out_valid,
    input  wire              out_ready,
    output scan_out_t        out_scan
);
    localparam int HB  = L - 1;                    // 30 bases of history
    localparam int NB  = HB + W;                   // 34 bases in the window vector
    localparam int CW  = MM_W + 1;                 // a candidate: bit 62 set = invalid l-mer (+inf)
    localparam int RW  = 6;                        // run / e counters, saturating at AMB_RUN = 34
    localparam logic [RW-1:0]   SAT   = RW'(AMB_RUN);
    localparam logic [MM_W-1:0] SEED62 = SEED[MM_W-1:0];
    localparam logic [CW-1:0]   INF   = {1'b1, {MM_W{1'b1}}};

    function automatic logic [CW-1:0] cmin(input logic [CW-1:0] a, input logic [CW-1:0] b);
        return (b < a) ? b : a;
    endfunction

    // reverse complement of a 31-base l-mer (first base most significant): base k of rc = 3 - base 30-k
    function automatic logic [MM_W-1:0] revcomp(input logic [MM_W-1:0] f);
        logic [MM_W-1:0] r;
        for (int k = 0; k < L; k++) r[2*(L-1-k) +: 2] = ~f[2*k +: 2];
        return r;
    endfunction

    wire adv     = !out_valid || out_ready;
    wire in_fire = in_valid && adv;
    assign in_ready = adv;

    // ------------------------------------------------------------------------------------------- S0
    logic [2*HB-1:0] hist;          // the last 30 bases of the mate, oldest most significant
    logic [RW-1:0]   run;           // run(e) of the last position
    logic [RW-1:0]   ecnt;          // symbols of the mate so far (saturating at 34)

    wire skip_frag = in_beat.desc.fl.malformed || in_beat.desc.fl.oversize;
    wire bdry0     = in_beat.mate_bdry && !skip_frag;
    logic [2:0]      nv0;
    logic [2*NB-1:0] vec0;          // hist ++ sym[0..3] (base codes; a non-base's code is never used)
    logic [W-1:0]    item0, amb0, lv0;
    logic [RW-1:0]   run_i [W];
    logic [RW-1:0]   run_nx, ecnt_nx;
    logic [2*HB-1:0] hist_nx;

    always_comb begin
        logic [RW-1:0] r;
        nv0 = (skip_frag || in_beat.mate_bdry) ? 3'd0 : (in_beat.nvalid > 3'd4) ? 3'd4 : in_beat.nvalid;
        vec0[2*NB-1 -: 2*HB] = hist;
        for (int i = 0; i < W; i++) vec0[2*(W-1-i) +: 2] = in_beat.sym[i][1:0];
        r = run;
        for (int i = 0; i < W; i++) begin
            if (in_beat.sym[i][3:2] != 2'b00) r = '0;          // 4 (and anything else) is not a base
            else if (r != SAT)               r = r + 1'b1;
            run_i[i] = r;
            item0[i] = (3'(i) < nv0) && ({1'b0, ecnt} + 7'(i) >= 7'(AMB_RUN));
            amb0[i]  = r < SAT;
            lv0[i]   = r >= RW'(L);
        end
        run_nx  = (nv0 == 3'd0) ? run : run_i[2'(nv0 - 3'd1)];
        ecnt_nx = ({1'b0, ecnt} + 7'(nv0) >= 7'(AMB_RUN)) ? SAT : ecnt + RW'(nv0);
        case (nv0)
            3'd0:    hist_nx = hist;
            3'd1:    hist_nx = vec0[2*NB-3 -: 2*HB];
            3'd2:    hist_nx = vec0[2*NB-5 -: 2*HB];
            3'd3:    hist_nx = vec0[2*NB-7 -: 2*HB];
            default: hist_nx = vec0[2*HB-1:0];
        endcase
    end

    always_ff @(posedge clk) begin
        if (!rst_n) begin
            run  <= '0;
            ecnt <= '0;
            hist <= '0;
        end else if (in_fire) begin
            if (bdry0 || in_beat.frag_end) begin
                run  <= '0;
                ecnt <= '0;
            end else begin
                run  <= run_nx;
                ecnt <= ecnt_nx;
                hist <= hist_nx;
            end
        end
    end

    // stage registers: the control word travels with each beat
    typedef struct packed {
        logic [W-1:0] item;
        logic [W-1:0] amb;
        logic [2:0]   nv;
        logic         bdry;
        logic         fend;
        frag_desc_t   desc;
    } ctl_t;

    logic            v1, v2, v3, v4;
    ctl_t            c1, c2, c3, c4;
    logic [2*NB-1:0] vec1;
    logic [W-1:0]    lv1;

    always_ff @(posedge clk) begin
        if (!rst_n) v1 <= 1'b0;
        else if (adv) v1 <= in_fire;
        if (adv) begin
            c1   <= '{item: item0, amb: amb0, nv: nv0, bdry: bdry0, fend: in_beat.frag_end, desc: in_beat.desc};
            vec1 <= vec0;
            lv1  <= lv0;
        end
    end

    // ------------------------------------------------------------------------------------------- S1
    logic [CW-1:0] cand1 [W];
    logic [CW-1:0] cand2 [W];

    always_comb begin
        for (int i = 0; i < W; i++) begin
            logic [MM_W-1:0] f, r, cn;
            f  = vec1[2*(NB-i)-1 -: MM_W];                      // bases i .. i+30 of the window vector
            r  = revcomp(f);
            cn = (f < r) ? f : r;                               // canonical (mmscanner.cc:218-221)
            cand1[i] = {!lv1[i], (cn & SEED62) ^ TOGGLE62};
        end
    end

    always_ff @(posedge clk) begin
        if (!rst_n) v2 <= 1'b0;
        else if (adv) v2 <= v1;
        if (adv) begin
            c2 <= c1;
            for (int i = 0; i < W; i++) cand2[i] <= cand1[i];
        end
    end

    // ------------------------------------------------------------------------------------------- S2
    logic [CW-1:0] carry [W];       // the candidates of the last 4 positions of the mate, oldest first
    logic [CW-1:0] cc    [2*W];     // carry ++ cand2
    logic [CW-1:0] m2_3  [W+2];
    logic [CW-1:0] cand3 [W];

    always_comb for (int j = 0; j < 2 * W; j++) cc[j] = (j < W) ? carry[j] : cand2[j-W];

    always_ff @(posedge clk) begin
        if (!rst_n) begin
            v3 <= 1'b0;
            for (int j = 0; j < W; j++) carry[j] <= INF;
        end else if (adv) begin
            v3 <= v2;
            if (v2) begin
                for (int j = 0; j < W; j++)
                    carry[j] <= (c2.bdry || c2.fend) ? INF : cc[32'(c2.nv) + j];
            end
        end
        if (adv) begin
            c3 <= c2;
            for (int j = 0; j < W + 2; j++) m2_3[j] <= cmin(cc[j], cc[j+1]);
            for (int i = 0; i < W; i++) cand3[i] <= cand2[i];
        end
    end

    // ------------------------------------------------------------------------------------------- S3
    logic [CW-1:0] m4_4  [W];
    logic [CW-1:0] cand4 [W];

    always_ff @(posedge clk) begin
        if (!rst_n) v4 <= 1'b0;
        else if (adv) v4 <= v3;
        if (adv) begin
            c4 <= c3;
            for (int i = 0; i < W; i++) begin
                m4_4[i]  <= cmin(m2_3[i], m2_3[i+2]);
                cand4[i] <= cand3[i];
            end
        end
    end

    // ------------------------------------------------------------------------------------------- S4
    logic [MM_W-1:0] mm4 [W];

    always_comb
        for (int i = 0; i < W; i++) mm4[i] = ((cand4[i] < m4_4[i]) ? cand4[i][MM_W-1:0] : m4_4[i][MM_W-1:0]) ^ TOGGLE62;

    // the last stage does not need the symbol count
    // verilator lint_off UNUSEDSIGNAL
    wire unused_ok = ^c4.nv;
    // verilator lint_on UNUSEDSIGNAL

    always_ff @(posedge clk) begin
        if (!rst_n) out_valid <= 1'b0;
        else if (adv) out_valid <= v4;
        if (adv) begin
            out_scan.item      <= c4.item;
            out_scan.amb       <= c4.amb;
            out_scan.mate_bdry <= c4.bdry;
            out_scan.frag_end  <= c4.fend;
            out_scan.desc      <= c4.desc;
            for (int i = 0; i < W; i++) out_scan.mm[i] <= mm4[i];
        end
    end

endmodule

`default_nettype wire
