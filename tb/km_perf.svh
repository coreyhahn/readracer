// SPDX-License-Identifier: Apache-2.0
// km_perf.svh (kmer Gate 1 Task 13): the throughput monitor of tb_km_top's +run=perf. Included inside tb_km_top
// (with -DKM_PERF); it reads km_top's internals hierarchically (u_dut.*) and writes nothing the checks read. Everything is
// counted in the engine window (ENG_CYC: the batch's first input handshake to the output handshake of the tlast beat,
// km_top's ev_eng). Sampling at negedge + 1 like the other monitors. Printed by perf_report() as `PERF key value ...`
// lines (**sim**, host path excluded).
//
// Lane replay classes (km_replay's state, per lane per cycle; they sum to NLANE x window cycles):
//   F_IDLE  S_FETCH, no token             (the lane has nothing to replay: starved by the input or by lookups)
//   F_WAIT  S_FETCH, token waiting for its lookup result      (latency or rate bound: the memory)
//   FETCH   S_FETCH taking a token        (useful, 1 of the 2 cycles per token)
//   EXEC    S_EXEC                        (useful, the other cycle; includes a FEND token's EXEC)
//   END     S_END                         (the END record cycle; TRACE_EN 0 still spends it)
//   VOTE    S_VOTE                        (the vote request waiting for credit / a free vote engine, plus the accept cycle)
// FEND = the fragment's FEND token (FETCH + EXEC), END and VOTE: the per-fragment overhead of docs/rtl.md §6.3.

localparam int PF_BINS = 130;                 // lookups-in-flight histogram bins (0 .. 129)
longint pf_up_words, pf_up_first, pf_up_last;  // km_unpack output words taken; window cycle of the first and the last
longint pf_cyc, pf_in_stall, pf_in_starve, pf_up_stall;
longint pf_ar [NCH], pf_ifl_sum [NCH];
int     pf_ifl [NCH];
longint pf_hist [NCH][PF_BINS];
int     pf_ifl_max [NCH];
longint pf_cls [6];                           // F_IDLE F_WAIT FETCH EXEC END VOTE, summed over the lanes
longint pf_fend_fetch, pf_fend_exec;          // FEND token's FETCH and EXEC cycles (inside FETCH / EXEC)
longint pf_vote_wait_credit, pf_vote_wait_engine;
longint pf_iss_blk, pf_tq_blk, pf_sb_stall;   // lane-cycles: issue not accepted by km_net; hash->token FIFO blocked; scanner blocked
longint pf_lane_cls [NLANE][6];
longint pf_hol, pf_head_wait, pf_ord_idle, pf_rec_out_stall;
longint pf_vbusy [NVOTE], pf_votes [NVOTE], pf_vwait [NVOTE], pf_vout_stall [NVOTE];
longint pf_all_sum;
longint pf_now;                               // free-running cycle count
longint pf_arq [NCH][256];                    // ring of AR handshake cycles waiting for their R beat (the BFM answers in order;
                                              // no array of queues: Verilator 5.020 loses data on q[var].push_back)
int     pf_arh [NCH], pf_art [NCH];           // ring head / tail (free running, index mod 256)
longint pf_lat_min [NCH];                     // minimum AR handshake to R handshake, in cycles
int     pf_all, pf_all_max;
longint pf_all_cap;
longint pf_tokens;                            // tokens fetched
longint pf_cf_full;                           // lane-cycles with the call FIFO without credit

logic [NLANE-1:0][2:0] pf_cls_w;              // per lane: class (0 .. 5)
logic [NLANE-1:0]      pf_fend_f_w, pf_fend_e_w, pf_vq_nocred_w, pf_vq_wait_w, pf_iss_blk_w, pf_tq_blk_w, pf_sb_stall_w, pf_fetch_w, pf_nocred_w;
for (genvar i = 0; i < NLANE; i++) begin : g_pf
    wire [1:0] st = 2'(u_dut.g_lane[i].u_lane.u_replay.st_q);
    wire tv = u_dut.g_lane[i].u_lane.tok_valid;
    wire tr = u_dut.g_lane[i].u_lane.tok_ready;
    always_comb begin
        case (st)
            2'd0: pf_cls_w[i] = !tv ? 3'd0 : !tr ? 3'd1 : 3'd2;
            2'd1: pf_cls_w[i] = 3'd3;
            2'd2: pf_cls_w[i] = 3'd4;
            default: pf_cls_w[i] = 3'd5;
        endcase
    end
    assign pf_fetch_w[i]    = st == 2'd0 && tv && tr;
    assign pf_fend_f_w[i]   = st == 2'd0 && tv && tr && u_dut.g_lane[i].u_lane.tok.kind == TK_FEND;
    assign pf_fend_e_w[i]   = st == 2'd1 && u_dut.g_lane[i].u_lane.u_replay.t_q.kind == TK_FEND;
    assign pf_nocred_w[i]   = u_dut.g_lane[i].u_lane.rp_vq_valid && !u_dut.g_lane[i].u_lane.credit;
    assign pf_vq_nocred_w[i] = pf_nocred_w[i];
    assign pf_vq_wait_w[i]  = u_dut.g_lane[i].u_lane.vq_valid && !u_dut.g_lane[i].u_lane.vq_ready;
    assign pf_iss_blk_w[i]  = u_dut.iss_valid[i] && !u_dut.iss_ready[i];
    assign pf_tq_blk_w[i]   = (|u_dut.g_lane[i].u_lane.tq_in_valid) && !u_dut.g_lane[i].u_lane.tq_in_ready;
    assign pf_sb_stall_w[i] = u_dut.g_lane[i].u_lane.sb_valid && !u_dut.g_lane[i].u_lane.sb_ready;
end

initial begin : p_perf
    int lb;
    lb = -1;
    forever begin
        @(negedge clk);
        #1;
        if (batch != lb) begin
            lb = batch;
            pf_up_words = 0; pf_up_first = 0; pf_up_last = 0;
            pf_cyc = 0; pf_in_stall = 0; pf_in_starve = 0; pf_up_stall = 0; pf_all = 0; pf_all_sum = 0; pf_all_max = 0; pf_all_cap = 0;
            pf_fend_fetch = 0; pf_fend_exec = 0; pf_vote_wait_credit = 0; pf_vote_wait_engine = 0;
            pf_iss_blk = 0; pf_tq_blk = 0; pf_sb_stall = 0; pf_hol = 0; pf_head_wait = 0; pf_ord_idle = 0; pf_rec_out_stall = 0;
            pf_tokens = 0; pf_cf_full = 0;
            for (int c = 0; c < NCH; c++) begin
                pf_ar[c] = 0; pf_ifl_sum[c] = 0; pf_ifl[c] = 0; pf_ifl_max[c] = 0;
                for (int b = 0; b < PF_BINS; b++) pf_hist[c][b] = 0;
            end
            for (int k = 0; k < 6; k++) begin
                pf_cls[k] = 0;
                for (int i = 0; i < NLANE; i++) pf_lane_cls[i][k] = 0;
            end
            for (int g = 0; g < NVOTE; g++) begin pf_vbusy[g] = 0; pf_votes[g] = 0; pf_vwait[g] = 0; pf_vout_stall[g] = 0; end
        end
        if (!rst_n) continue;
        pf_now++;
        for (int c = 0; c < NCH; c++) begin
            if (ar_valid[c] && ar_ready[c]) begin pf_arq[c][pf_art[c] % 256] = pf_now; pf_art[c]++; end
            if (r_valid[c] && r_ready[c]) begin
                longint t0, l;
                if (pf_arh[c] == pf_art[c]) $fatal(1, "tb: perf: ch%0d R beat with no AR waiting", c);
                t0 = pf_arq[c][pf_arh[c] % 256];
                pf_arh[c]++;
                l = pf_now - t0;
                if (pf_lat_min[c] == 0 || l < pf_lat_min[c]) pf_lat_min[c] = l;
            end
        end
        // in-flight bookkeeping runs always (a lookup in flight when the window opens is impossible: the engine is idle)
        for (int c = 0; c < NCH; c++) begin
            if (u_dut.ev_eng) begin
                int b;
                b = pf_ifl[c] < PF_BINS ? pf_ifl[c] : PF_BINS - 1;
                pf_hist[c][b]++;
                pf_ifl_sum[c] += longint'(pf_ifl[c]);
                if (pf_ifl[c] > pf_ifl_max[c]) pf_ifl_max[c] = pf_ifl[c];
                if (ar_valid[c] && ar_ready[c]) pf_ar[c]++;
            end
            pf_ifl[c] += int'(u_dut.prq_valid[c] && u_dut.prq_ready[c]) - int'(u_dut.prs_valid[c] && u_dut.prs_ready[c]);
        end
        begin
            int d;
            d = 0;
            for (int i = 0; i < NLANE; i++) d += int'(u_dut.iss_valid[i] && u_dut.iss_ready[i]) - int'(u_dut.ret_valid[i]);
            if (u_dut.ev_eng) begin
                pf_all_sum += longint'(pf_all);
                if (pf_all > pf_all_max) pf_all_max = pf_all;
                if (pf_all >= NLANE * TAGS) pf_all_cap++;
            end
            pf_all += d;
        end
        if (u_dut.ev_eng) begin
            pf_cyc++;
            if (s_tvalid && !s_tready) pf_in_stall++;
            if (s_tready && !s_tvalid) pf_in_starve++;
            if (u_dut.up_valid && !u_dut.up_ready) pf_up_stall++;
            if (u_dut.up_valid && u_dut.up_ready) begin
                if (pf_up_words == 0) pf_up_first = pf_cyc;
                pf_up_last = pf_cyc;
                pf_up_words++;
            end
            for (int i = 0; i < NLANE; i++) begin
                pf_cls[int'(pf_cls_w[i])]++;
                pf_lane_cls[i][int'(pf_cls_w[i])]++;
                pf_fend_fetch += longint'(pf_fend_f_w[i]);
                pf_fend_exec  += longint'(pf_fend_e_w[i]);
                pf_tokens     += longint'(pf_fetch_w[i]);
                pf_vote_wait_credit += longint'(pf_vq_nocred_w[i]);
                pf_vote_wait_engine += longint'(pf_vq_wait_w[i]);
                pf_iss_blk += longint'(pf_iss_blk_w[i]);
                pf_tq_blk  += longint'(pf_tq_blk_w[i]);
                pf_sb_stall += longint'(pf_sb_stall_w[i]);
            end
            for (int g = 0; g < NVOTE; g++) begin
                if (!u_dut.vi_ready[g]) pf_vbusy[g]++;
                if (u_dut.vi_valid[g] && u_dut.vi_ready[g]) pf_votes[g]++;
                if (u_dut.vi_valid[g] && !u_dut.vi_ready[g]) pf_vwait[g]++;
                if (u_dut.vo_valid[g] && !u_dut.vo_ready[g]) pf_vout_stall[g]++;
            end
            if (u_dut.ord_valid && !u_dut.cf_valid[u_dut.ord_lane]) begin
                pf_head_wait++;
                if ((u_dut.cf_valid & ~(NLANE'(1) << u_dut.ord_lane)) != '0) pf_hol++;
            end
            if (!u_dut.ord_valid) pf_ord_idle++;
            if (u_dut.m_axis_tvalid && !u_dut.m_axis_tready) pf_rec_out_stall++;
        end
    end
end

function automatic real pf_pct(input longint a, input longint b);
    return b == 0 ? 0.0 : 100.0 * real'(a) / real'(b);
endfunction

task automatic perf_report(input string name);
    longint cyc, ntot_look, nl;
    real    cpp, pps, lines_pp, ncl;
    longint cl;
    cyc = longint'(u_mon.eng_cyc);
    if (cyc != pf_cyc) $fatal(1, "tb: perf: ENG_CYC %0d, the monitor counted %0d window cycles", cyc, pf_cyc);
    nl = longint'(nf);
    cpp = real'(cyc) / real'(nl);
    pps = 250.0e6 / cpp;
    ntot_look = 0;
    for (int c = 0; c < NCH; c++) ntot_look += longint'(pf_ar[c]);
    cl = 0;
    for (int k = 0; k < 6; k++) cl += pf_cls[k];
    $display("PERF set %s NL %0d NV %0d NHM %0d TAGS %0d KCTX %0d", name, NLANE, NVOTE, NHM, TAGS, KCTX);
    $display("PERF pairs %0d engine_cycles %0d cycles_per_pair %f pairs_per_s_at_250MHz %f M", nl, cyc, cpp, pps / 1.0e6);
    $display("PERF input_stall_cycles %0d (%f %%) input_starve_cycles %0d (%f %%) unpack_stall_cycles %0d out_stall_cycles %0d",
             pf_in_stall, pf_pct(pf_in_stall, cyc), pf_in_starve, pf_pct(pf_in_starve, cyc), pf_up_stall, pf_rec_out_stall);
    lines_pp = real'(ntot_look) / real'(nl);
    $display("PERF lines_read %0d lines_per_pair %f", ntot_look, lines_pp);
    for (int c = 0; c < NCH; c++)
        $display("PERF ch%0d lines %0d line_rate_M_per_s %f of_bucket_rate %f %% mean_in_flight %f max_in_flight %0d",
                 c, pf_ar[c], real'(pf_ar[c]) * 250.0 / real'(cyc), pf_pct(pf_ar[c], cyc) / 0.32164,
                 real'(pf_ifl_sum[c]) / real'(cyc), pf_ifl_max[c]);
    begin
        longint mx;
        real    bound;
        mx = 0;
        for (int c = 0; c < NCH; c++) if (pf_ar[c] > mx) mx = pf_ar[c];
        bound = real'(mx) * 25000.0 / 8041.0;      // the busiest channel at the bucket rate 8041 / 25000 lines per cycle
        $display("PERF memory_bound busiest_channel_lines %0d min_cycles %f (derived: lines / 0.32164 per cycle) engine_cycles_over_bound %f %% bound_pairs_per_s %f M",
                 mx, bound, 100.0 * real'(cyc) / bound, 250.0 * real'(nl) / bound);
    end
    for (int c = 0; c < NCH; c++) begin
        string row;
        row = "";
        for (int b = 0; b < 17; b++) begin
            longint s;
            s = 0;
            for (int j = 8 * b; j < 8 * b + 8 && j < PF_BINS; j++) s += pf_hist[c][j];
            row = {row, $sformatf(" %0d-%0d:%0.1f", 8 * b, 8 * b + 7, pf_pct(s, cyc))};
        end
        $display("PERF ch%0d in_flight_hist_pct(bins of 8):%s", c, row);
    end
    $display("PERF all_lanes in_flight mean %f max %0d at_cap(%0d)_cycles %0d", real'(pf_all_sum) / real'(cyc), pf_all_max, NLANE * TAGS, pf_all_cap);
    $display("PERF lane_cycles total %0d  F_IDLE %f %%  F_WAIT %f %%  FETCH %f %%  EXEC %f %%  END %f %%  VOTE %f %%",
             cl, pf_pct(pf_cls[0], cl), pf_pct(pf_cls[1], cl), pf_pct(pf_cls[2], cl), pf_pct(pf_cls[3], cl), pf_pct(pf_cls[4], cl),
             pf_pct(pf_cls[5], cl));
    $display("PERF tokens_fetched %0d tokens_per_pair %f busy_lane_cycles_per_pair %f (FETCH+EXEC+END+VOTE, all lanes; 2 per token + FEND overhead)",
             pf_tokens, real'(pf_tokens) / real'(nl), real'(cl - pf_cls[0] - pf_cls[1]) / real'(nl));
    $display("PERF FEND fetch+exec %0d + END %0d + VOTE %0d = %0d lane-cycles = %f %% of lane-cycles = %f cycles per pair per lane; vote_wait_no_credit %0d vote_wait_engine_busy %0d",
             pf_fend_fetch + pf_fend_exec, pf_cls[4], pf_cls[5], pf_fend_fetch + pf_fend_exec + pf_cls[4] + pf_cls[5],
             pf_pct(pf_fend_fetch + pf_fend_exec + pf_cls[4] + pf_cls[5], cl),
             real'(pf_fend_fetch + pf_fend_exec + pf_cls[4] + pf_cls[5]) / real'(nl), pf_vote_wait_credit, pf_vote_wait_engine);
    $display("PERF lane_blocks iss_not_accepted %f %% token_fifo_blocked %f %% scanner_blocked %f %% of lane-cycles",
             pf_pct(pf_iss_blk, cl), pf_pct(pf_tq_blk, cl), pf_pct(pf_sb_stall, cl));
    for (int i = 0; i < NLANE; i++)
        $display("PERF lane%0d F_IDLE %f F_WAIT %f FETCH %f EXEC %f END %f VOTE %f (%% of window)", i,
                 pf_pct(pf_lane_cls[i][0], cyc), pf_pct(pf_lane_cls[i][1], cyc), pf_pct(pf_lane_cls[i][2], cyc),
                 pf_pct(pf_lane_cls[i][3], cyc), pf_pct(pf_lane_cls[i][4], cyc), pf_pct(pf_lane_cls[i][5], cyc));
    for (int g = 0; g < NVOTE; g++)
        $display("PERF vote%0d busy %f %% votes %0d cycles_per_vote %f requests_waiting %f %% result_stall %0d",
                 g, pf_pct(pf_vbusy[g], cyc), pf_votes[g], pf_votes[g] == 0 ? 0.0 : real'(pf_vbusy[g]) / real'(pf_votes[g]),
                 pf_pct(pf_vwait[g], cyc), pf_vout_stall[g]);
    ncl = 0.0;
    $display("PERF order_fifo head_waiting %f %% head_of_line_blocked %f %% (head's CALL missing while another lane's CALL is ready) order_empty %f %%",
             pf_pct(pf_head_wait, cyc), pf_pct(pf_hol, cyc), pf_pct(pf_ord_idle, cyc));
    for (int c = 0; c < NCH; c++) $display("PERF ch%0d min_AR_to_R_latency_cycles %0d (%0d ns at 250 MHz; AR handshake to R handshake)", c, pf_lat_min[c], 4 * pf_lat_min[c]);
    $display("PERF end");
endtask

// Gate 2 (+se=1): the single-end summary, printed before perf_report's lines, whose word "pair" then means one read.
task automatic perf_report_se();
    longint cyc, vb, vn, ln, uw, off;
    real    cpv;
    cyc = longint'(u_mon.eng_cyc);
    vb = 0; vn = 0; ln = 0;
    for (int g = 0; g < NVOTE; g++) begin vb += pf_vbusy[g]; vn += pf_votes[g]; end
    for (int c = 0; c < NCH; c++) ln += pf_ar[c];
    cpv = real'(vb) / real'(vn);
    $display("PERF SE single-end set, one read per fragment: 'pair' in the PERF lines below means one READ");
    $display("PERF SE reads %0d engine_cycles %0d cycles_per_read %f reads_per_s_at_250MHz %f M lines_per_read %f",
             nf, cyc, real'(cyc) / real'(nf), 250.0 * real'(nf) / real'(cyc), real'(ln) / real'(nf));
    $display("PERF SE votes %0d cycles_per_vote %f vote_busy_mean %f %% vote_bound_reads_per_s %f M (derived: NV %0d x 250 MHz / cycles_per_vote)",
             vn, cpv, 100.0 * real'(vb) / real'(cyc) / real'(NVOTE), 250.0 * real'(NVOTE) / cpv, NVOTE);
    // km_unpack sends one fragment's part of one beat per cycle: its least cycles = the beats each fragment touches, summed
    uw = 0; off = 0;
    for (int p = 0; p < bl_n; p++) begin
        uw += (off + longint'(f_nw[bl[p]]) + 3) / 4;
        off = (off + longint'(f_nw[bl[p]])) % 4;
    end
    if (uw != pf_up_words) $fatal(1, "tb: perf: km_unpack sent %0d words, the framing gives %0d", pf_up_words, uw);
    $display("PERF SE unpack words %0d words_per_read %f first_cycle %0d last_cycle %0d busy_between %f %% stalled_by_dispatch %0d drain_after_last %0d unpack_bound_reads_per_s %f M (derived: 250 MHz / words_per_read)",
             uw, real'(uw) / real'(nf), pf_up_first, pf_up_last, pf_pct(pf_up_words, pf_up_last - pf_up_first + 1), pf_up_stall,
             cyc - pf_up_last, 250.0 * real'(nf) / real'(uw));
endtask
