// SPDX-License-Identifier: Apache-2.0
// km_replay: in-order replay of a lane's tokens against the tag ring's result RAM. Spec: docs/rtl.md §6.2 (scoreboard),
// §6.3 (replay), §6.5 (flags); contract arch.md §6 item 3 (classify.cc:863-908), §7 (T_MAX), §10.3 (TRACE / END,
// ruling K-8).
//
//   Scoreboard: result RAM res[TAGS] = {taxon 32, overrun 1} and valid bits vld[TAGS]. A result (ret_*, always
//   accepted, any order) writes res[ret_tag] and sets vld[ret_tag]. The replay takes a LOOKUP token only when
//   vld[tag]; it then clears vld[tag] and pulses tag_free (km_tokq's ring frees in the same order it allocated).
//
//   One token per 2 cycles: S_FETCH takes the token (and its result), S_EXEC applies it. Per fragment:
//     last_taxon (0 at fragment start, not reset at MATE), kmer_count (+= len for every token), hit_groups (+1 per
//     LOOKUP with taxon != 0), overrun (OR of the results' overrun bits; the taxon is used as produced), the tally
//     {taxon, count} x T_MAX in first-seen order + D + overflow (a 9th distinct taxon sets overflow; held keys keep
//     counting), and the current TRACE run {kind, taxon, len}.
//       ZERO(n)   taxon 0,          last_taxon <- 0      TRACE n x 0
//       LOOKUP(n) taxon = result,   last_taxon <- result TRACE n x result; hit_groups +1 and tally += n if != 0
//       REP(n)    taxon = last_taxon                     TRACE n x last_taxon; tally += n if != 0
//       AMBIG(n)                                         TRACE n x AMBIG
//       MATE                                             TRACE 1 x MATE (never merged, either side)
//       FEND      close the run, END(count), vote request, then the next fragment
//     An element equal to the current run's {kind, taxon} extends it, else the run is written and a new one starts:
//     a miss merges with a neighbouring ZERO run, AMBIG never merges with a taxon run (AddHitlistString, arch §8).
//   Records go to the trace FIFO (tr_*, 64-bit trace_rec_t = arch §10.3) only when trace_en; the replay waits on
//   tr_ready for each one. END's run field = the TRACE records of the fragment before it (0 for an empty fragment).
//   The vote request (vq_*, vote_req_t, Task 5's km_vote input) is held until vq_ready; tally entries >= d are 0;
//   fl = {paired, overrun, malformed, oversize} from FEND's flags (aux[2:0] = frag_flags_t) and the overrun OR.
//   FEND costs 2 + END + vote cycles.

`default_nettype none

module km_replay
    import km_pkg::*;
(
    input  wire                   clk,
    input  wire                   rst_n,
    input  wire                   trace_en,       // CSR CTRL[0] (static while BUSY)

    input  wire                   tok_valid,      // token FIFO head (km_tokq)
    output logic                  tok_ready,
    input  wire  token_t          tok,

    input  wire                   ret_valid,      // lookup result (km_net), always accepted
    input  wire  [TAG_W-1:0]      ret_tag,
    input  wire  [TAXON_W-1:0]    ret_taxon,
    input  wire                   ret_overrun,

    output logic                  tag_free,       // to km_tokq: one LOOKUP replayed, its tag is free

    output logic                  tr_valid,       // trace FIFO write
    input  wire                   tr_ready,
    output trace_rec_t            tr_rec,

    output logic                  vq_valid,       // vote request (km_vote)
    input  wire                   vq_ready,
    output vote_req_t             vq
);
    // ----------------------------------------------------------------------------------------- scoreboard
    logic [TAXON_W:0] res [TAGS];        // {overrun, taxon}; LUTRAM, written out of order, read by the replay
    logic [TAGS-1:0]  vld;

    // ------------------------------------------------------------------------------------------- state
    typedef enum logic [1:0] { S_FETCH, S_EXEC, S_END, S_VOTE } st_e;
    st_e                 st_q;
    token_t              t_q;            // the token being applied
    logic [TAXON_W-1:0]  rtax_q;         // its result (LOOKUP)
    logic [TAXON_W-1:0]  et_q;           // T12-fix4: its element taxon, registered at fetch (see below)
    logic                rovr_q;

    logic [TAXON_W-1:0]  last_q;
    logic [CNT_W-1:0]    kc_q, hg_q, nrec_q;
    logic                ovr_q, of_q;
    tally_ent_t [T_MAX-1:0] tal_q;
    logic [D_W-1:0]      d_q;
    frag_flags_t         fl_q;
    logic                run_v_q;
    logic [1:0]          run_k_q;        // 0 taxon, 1 AMBIG, 2 MATE
    logic [TAXON_W-1:0]  run_t_q;
    logic [CNT_W-1:0]    run_n_q;

    wire [TAG_W-1:0] ttag  = tok.aux[TAG_W-1:0];
    wire             fetch = st_q == S_FETCH && tok_valid && tok_ready;

    assign tok_ready = st_q == S_FETCH && (tok.kind != TK_LOOKUP || vld[ttag]);
    assign tag_free  = fetch && tok.kind == TK_LOOKUP;

    // -------------------------------------------------------------------------------------- the element (S_EXEC)
    logic [1:0]         ek;              // element kind
    logic [TAXON_W-1:0] et;              // element taxon (kind 0)
    logic [CNT_W-1:0]   en;              // element run length
    logic               is_fend, same, wr_run, hit_any, go;
    logic [T_MAX-1:0]   hit;

    // T12-fix4: the element taxon (ZERO 0, LOOKUP the result, REP last_taxon, else 0) is registered at fetch (et_q),
    // so the tally compare starts from a flip-flop, not from t_q.kind's decode. Same value: last_q and the result
    // do not change between S_FETCH and S_EXEC (last_q is written only in S_EXEC and S_VOTE).
    logic [TAXON_W-1:0] et_f;            // the element taxon of the token being fetched
    always_comb begin
        case (tok.kind)
            TK_LOOKUP: et_f = res[ttag][TAXON_W-1:0];
            TK_REP:    et_f = last_q;
            default:   et_f = '0;
        endcase
    end

    always_comb begin
        ek      = 2'd0;
        et      = et_q;
        en      = t_q.len;
        is_fend = 1'b0;
        case (t_q.kind)
            TK_ZERO, TK_LOOKUP, TK_REP: ;
            TK_AMBIG:  ek = 2'd1;
            TK_MATE:   begin ek = 2'd2; en = CNT_W'(1); end
            default:   is_fend = 1'b1;                    // TK_FEND
        endcase
        same    = run_v_q && run_k_q == ek && run_t_q == et && ek != 2'd2;
        wr_run  = is_fend ? run_v_q : (run_v_q && !same);
        for (int i = 0; i < T_MAX; i++) hit[i] = (D_W'(i) < d_q) && tal_q[i].taxon == et;
        hit_any = |hit;
        go      = !(trace_en && wr_run) || tr_ready;
    end

    // ------------------------------------------------------------------------------------------- outputs
    always_comb begin
        tr_valid = 1'b0;
        tr_rec   = '0;
        case (st_q)
            S_EXEC: begin
                tr_valid     = trace_en && wr_run;
                tr_rec.kind  = run_k_q == 2'd1 ? RK_AMBIG : run_k_q == 2'd2 ? RK_MATE : RK_TAXON;
                tr_rec.run   = run_n_q;
                tr_rec.taxon = run_k_q == 2'd0 ? run_t_q : '0;
            end
            S_END: begin
                tr_valid     = trace_en;
                tr_rec.kind  = RK_END;
                tr_rec.run   = nrec_q;
            end
            default: ;
        endcase
    end

    assign vq_valid      = st_q == S_VOTE;
    assign vq.tally      = tal_q;
    assign vq.d          = d_q;
    assign vq.overflow   = of_q;
    assign vq.kmer_count = kc_q;
    assign vq.hit_groups = hg_q;
    assign vq.fl.paired    = fl_q.paired;
    assign vq.fl.overrun   = ovr_q;
    assign vq.fl.malformed = fl_q.malformed;
    assign vq.fl.oversize  = fl_q.oversize;

    // ---------------------------------------------------------------------------------------------- update
    always_ff @(posedge clk) begin
        if (ret_valid) res[ret_tag] <= {ret_overrun, ret_taxon};
    end

    always_ff @(posedge clk) begin
        if (!rst_n) begin
            vld <= '0;
        end else begin
            for (int i = 0; i < TAGS; i++) begin
                if (ret_valid && ret_tag == TAG_W'(i))  vld[i] <= 1'b1;
                else if (tag_free && ttag == TAG_W'(i)) vld[i] <= 1'b0;
            end
        end
    end

    // Gate 2 (carry I1): loaded in every S_FETCH cycle, whether or not the token is taken, so the clock enable is the
    // state alone and not the token FIFO's BRAM output (tok_ready decodes tok.kind and the tag's vld). st_q is the
    // registered valid: S_EXEC follows only a taken token, and nothing reads these registers in S_FETCH.
    always_ff @(posedge clk) begin
        if (st_q == S_FETCH) begin
            t_q    <= tok;
            rtax_q <= res[ttag][TAXON_W-1:0];
            rovr_q <= res[ttag][TAXON_W];
            et_q   <= et_f;
        end
    end

    always_ff @(posedge clk) begin
        if (!rst_n) begin
            st_q    <= S_FETCH;
            last_q  <= '0;
            kc_q    <= '0;
            hg_q    <= '0;
            nrec_q  <= '0;
            ovr_q   <= 1'b0;
            of_q    <= 1'b0;
            tal_q   <= '0;
            d_q     <= '0;
            fl_q    <= '0;
            run_v_q <= 1'b0;
            run_k_q <= '0;
            run_t_q <= '0;
            run_n_q <= '0;
        end else begin
            case (st_q)
                S_FETCH: if (fetch) st_q <= S_EXEC;

                S_EXEC: if (go) begin
                    kc_q <= kc_q + t_q.len;
                    if (wr_run) nrec_q <= nrec_q + CNT_W'(1);
                    if (is_fend) begin
                        fl_q    <= frag_flags_t'(t_q.aux[2:0]);
                        run_v_q <= 1'b0;
                        st_q    <= S_END;
                    end else begin
                        // the TRACE run
                        if (same) begin
                            run_n_q <= run_n_q + en;
                        end else begin
                            run_v_q <= 1'b1;
                            run_k_q <= ek;
                            run_t_q <= et;
                            run_n_q <= en;
                        end
                        // last_taxon, hit groups, overrun
                        if (t_q.kind == TK_ZERO) last_q <= '0;
                        if (t_q.kind == TK_LOOKUP) begin
                            last_q <= rtax_q;
                            if (rtax_q != '0) hg_q <= hg_q + CNT_W'(1);
                            ovr_q  <= ovr_q | rovr_q;
                        end
                        // the tally (taxon elements with a nonzero taxon)
                        if (ek == 2'd0 && et != '0) begin
                            if (hit_any) begin
                                for (int i = 0; i < T_MAX; i++)
                                    if (hit[i]) tal_q[i].count <= tal_q[i].count + t_q.len;
                            end else if (d_q < D_W'(T_MAX)) begin
                                tal_q[d_q[$clog2(T_MAX)-1:0]] <= '{taxon: et, count: t_q.len};
                                d_q <= d_q + D_W'(1);
                            end else begin
                                of_q <= 1'b1;
                            end
                        end
                        st_q <= S_FETCH;
                    end
                end

                S_END: if (!trace_en || tr_ready) st_q <= S_VOTE;

                default: if (vq_ready) begin            // S_VOTE: the request is taken; the next fragment starts
                    st_q    <= S_FETCH;
                    last_q  <= '0;
                    kc_q    <= '0;
                    hg_q    <= '0;
                    nrec_q  <= '0;
                    ovr_q   <= 1'b0;
                    of_q    <= 1'b0;
                    tal_q   <= '0;
                    d_q     <= '0;
                    fl_q    <= '0;
                end
            endcase
        end
    end

    // ------------------------------------------------------------------------------------ simulation checks
`ifndef SYNTHESIS
    always_ff @(posedge clk) begin
        if (rst_n && ret_valid && vld[ret_tag])
            $fatal(1, "km_replay: result for tag %0d, which already holds an unreplayed result", ret_tag);
    end
`endif

    wire unused = &{1'b0, t_q.aux[TOK_AUX_W-1:3]};

endmodule

`default_nettype wire
