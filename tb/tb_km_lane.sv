// SPDX-License-Identifier: Apache-2.0
// tb_km_lane (Gate 1 Task 9): NLN = 4 km_lane + km_net + four behavioural probes + a behavioural vote
// (docs/rtl.md §2.1, §2.2, §4.2, §6, §9.2).
//
// Stimulus: the five committed sets as one stream of batches (a batch = a run of consecutive cases of one database:
// the km_home CSRs C / M / VMASK / L1..L3 and the MAH differ between databases and are static while BUSY, so the TB
// drains between databases: synth 1, edge 4, layout 1, paired 1, real 1 = 8 batches), dispatched by a TB model of
// km_dispatch: a random lane among those with room for all the fragment's words and a descriptor slot, the words
// written as km_dispatch writes them (up to 4 per beat from a random word position, wr_start on the first, the
// commit with the final descriptor on the last; a fragment with nothing to scan is a commit alone), occupancy kept
// from the lanes' rel_word / rel_desc pulses.
//
// Behavioural probes (one per channel, km_probe's request / result interface): each request is answered from
// stages/probe.txt (key {channel, local_line, off, keyfield} -> taxon, cells, overrun) with
//   model 0: fixed latency FIX_LAT, in order, req_ready 1, km_rec and the vote with no back-pressure;
//   model 1: random latency 50-400 cycles, out of order (a random due result first), random req_ready, at most KCTX
//            in flight; km_rec back-pressured at random, with a long km_rec pause per batch (call-FIFO credit),
//            and request-freeze windows (every probe's req_ready held 0) to show the result return never waits on
//            the request side (below).
// The payload of a presented result is held until it is taken (the km_probe rule).
// Behavioural vote: NLN / LPE engines (LPE = lanes per engine = NL / NV: +lpe=4 is NV 4, +lpe=2 is NV 8), each one
// request at a time, round-robin over its lanes' vq_valid (which the lane offers only with call-FIFO credit); the
// CALL body is stages/vote.txt's call and flags with the request's kmer_count / hit_groups, written into the lane's
// call FIFO after 3 (model 0) or 2-60 (model 1) cycles.
// km_rec model: follows the dispatch order; per fragment pops the lane's trace FIFO up to its END, then its CALL.
//
// Checked, each with $fatal:
//   - every lookup at the probes: home cell rebuilt from the port's channel, local_line, off and the CSRs
//     (home = (L_c + local_line) * 16 + off), with the probe.txt answer's cells, matched against the fragment's
//     (channel, home, cells) multiset in cases.txt; the fragment from the {lane, tag} the request carries; at the
//     fragment's CALL every lookup of the fragment was seen; no tag issued while outstanding; every lane issue's hc
//     equals the fragment's next looked-up hash.txt hc;
//   - every result delivered to the lane named by its tag, for an outstanding tag, with the probe's taxon / overrun;
//   - event order across the two km_hash units (ruling T8-c): every event at each lane's km_tokq input (kind, pos,
//     flags, hc of a GROUP) equals the fragment's next events.txt / hash.txt row; slot 1 never without slot 0;
//   - every vote request (vote_req_t, all bits) against tally.txt + the FEND flags + the OR of the probe overruns;
//   - every TRACE / END record against cases.txt's trace_hex and every CALL body against call_hex [127:32];
//   - deadlock freedom of the result return: a presented result is taken within RES_STALL_MAX cycles, always; and
//     at the end of every request-freeze window (req_ready 0 on every probe for FREEZE_LEN cycles while lanes keep
//     issuing) every probe has delivered all its results (in-flight 0).
// Drive and sample at negedge; every wait has a cycle budget.

`default_nettype none

module tb_km_lane;
    import km_pkg::*;

    parameter int NHM = 1;                      // km_home units (NLN / NHM lanes each)
    localparam int NLN  = 4;
    localparam int MAXF = 1024;                 // fragments per run (702)
    localparam int MAXL = 32768;                // lookups per run (16,482)
    localparam int NTG  = NLN * TAGS;
    localparam int FIX_LAT = 40;
    localparam int RES_STALL_MAX = 16;
    localparam int FREEZE_PER = 20000, FREEZE_LEN = 2000;
    localparam int PAUSE_AT = 2000, PAUSE_LEN = 15000;
    localparam int BATCH_BUDGET = 4000000;
    localparam int STALL_BUDGET = 60000;   // > PAUSE_LEN + FREEZE_LEN

    // ------------------------------------------------------------------------------------------------- DUT
    logic clk, rst_n;
    initial begin
        clk = 1'b0;
        forever #2 clk = ~clk;
    end
    int cyc = 0;
    always @(posedge clk) cyc <= cyc + 1;

    logic [HC_W-1:0]            mah;
    logic                       trace_en;
    logic [31:0]                cfg_c, cfg_vmask;
    logic [63:0]                cfg_m;
    logic [2:0][LINE_W-1:0]     cfg_fl;

    logic [NLN-1:0]             lb_we, lb_cv, rel_word, rel_desc;
    logic [AXIS_W-1:0]          lb_wdata;
    logic [1:0]                 lb_wfirst, lb_wlast;
    logic                       lb_wstart;
    frag_desc_t                 lb_cdesc;
    logic [NLN-1:0]             iss_valid, iss_ready, ret_valid;
    issue_t [NLN-1:0]           iss;
    lret_t [NLN-1:0]            ret;
    logic [NLN-1:0]             vq_valid, vq_ready, cw_valid, cw_ready, cf_valid, cf_ready, tf_valid, tf_ready;
    vote_req_t [NLN-1:0]        vq;
    call_body_t [NLN-1:0]       cw_data, cf_data;
    trace_rec_t [NLN-1:0]       tf_data;

    logic [NCH-1:0]                 req_valid, req_ready, res_valid, res_ready, res_overrun;
    logic [NCH-1:0][LLINE_W-1:0]    req_ll;
    logic [NCH-1:0][OFF_W-1:0]      req_off;
    logic [NCH-1:0][31:0]           req_kf;
    logic [NCH-1:0][RT_W-1:0]       req_tag, res_tag;
    logic [NCH-1:0][TAXON_W-1:0]    res_taxon;
    logic [NCH-1:0][CELLS_W-1:0]    res_cells;

    // lane internals watched by the order monitor (the km_tokq input) and for coverage
    logic [1:0]       mon_tq_v [NLN];
    logic             mon_tq_r [NLN];
    hevent_t [1:0]    mon_tq_ev [NLN];
    logic             mon_cblk [NLN];       // the replay has a vote request but no call-FIFO credit
    logic             mon_wait [NLN];       // the lane waits on the request side: issue refused or tag ring full

    for (genvar i = 0; i < NLN; i++) begin : g_lane
        km_lane u_lane (
            .clk, .rst_n, .cfg_mah(mah), .cfg_trace_en(trace_en),
            .wr_en(lb_we[i]), .wr_data(lb_wdata), .wr_first(lb_wfirst), .wr_last(lb_wlast), .wr_start(lb_wstart),
            .cm_valid(lb_cv[i]), .cm_desc(lb_cdesc), .rel_word(rel_word[i]), .rel_desc(rel_desc[i]),
            .iss_valid(iss_valid[i]), .iss_ready(iss_ready[i]), .iss(iss[i]),
            .ret_valid(ret_valid[i]), .ret(ret[i]),
            .vq_valid(vq_valid[i]), .vq_ready(vq_ready[i]), .vq(vq[i]),
            .cw_valid(cw_valid[i]), .cw_ready(cw_ready[i]), .cw_data(cw_data[i]),
            .cf_valid(cf_valid[i]), .cf_ready(cf_ready[i]), .cf_data(cf_data[i]),
            .tf_valid(tf_valid[i]), .tf_ready(tf_ready[i]), .tf_data(tf_data[i]));
        assign mon_tq_v[i]  = u_lane.tq_in_valid;
        assign mon_tq_r[i]  = u_lane.tq_in_ready;
        assign mon_tq_ev[i] = u_lane.tq_in_ev;
        assign mon_cblk[i]  = u_lane.rp_vq_valid && !u_lane.vq_valid;
        assign mon_wait[i]  = (iss_valid[i] && !iss_ready[i]) || u_lane.u_tokq.infl_q == (TAG_W+1)'(TAGS);
    end

    km_net #(.NLANE(NLN), .NHM(NHM)) u_net (
        .clk, .rst_n,
        .cfg_c, .cfg_m, .cfg_vmask, .cfg_first_line(cfg_fl),
        .iss_valid, .iss_ready, .iss,
        .ret_valid, .ret,
        .req_valid, .req_ready, .req_local_line(req_ll), .req_off, .req_keyfield(req_kf), .req_tag,
        .res_valid, .res_ready, .res_tag, .res_taxon, .res_cells, .res_overrun);

    // ------------------------------------------------------------------------------------------- the stimulus
    // fragments (global index f over the five sets, in stream order)
    string            f_name [$];
    int               f_b [$], f_n [$], f_paired [$], f_w0 [$], f_nw [$], f_e0 [$], f_en [$], f_l0 [$], f_ln [$];
    int               f_t0 [$], f_tn [$];
    vote_req_t        f_vote [$];
    call_body_t       f_call [$];
    logic [63:0]      w_data [$];                       // fragment words (byte 0 in [7:0])
    logic [2:0]       e_kind [$], e_fl [$];
    logic [CNT_W-1:0] e_pos [$];
    logic [HC_W-1:0]  e_hc [$];
    int               x_ch [$], x_cells [$];            // expected lookups (cases.txt): channel, home, cells
    logic [31:0]      x_home [$];
    logic [63:0]      p_key [$], p_ans [$], p_hc [$];   // probe.txt rows: key, {overrun, cells, taxon}, hash.txt hc
    logic [63:0]      t_rec [$];
    // batches: fragments [b_f0, b_f0 + b_fn) of one database
    string            b_name [$];
    int               b_f0 [$], b_fn [$];
    logic [31:0]      b_c [$], b_vmask [$];
    logic [63:0]      b_m [$], b_mah [$];
    logic [LINE_W-1:0] b_l1 [$], b_l2 [$], b_l3 [$];

    // verilator lint_off UNUSEDSIGNAL
    function automatic logic [63:0] pkey(input int ch, input logic [LLINE_W-1:0] ll, input logic [OFF_W-1:0] off,
                                         input logic [31:0] kf);
        return {CH_W'(ch), ll, off, kf};
    endfunction
    // verilator lint_on UNUSEDSIGNAL

    // --------------------------------------------------------------------------------------- file reading
    string toks [$];
    function automatic void split(input string s);
        int st;
        byte c;
        toks.delete();
        st = -1;
        for (int i = 0; i < s.len(); i++) begin
            c = s.getc(i);
            if (c == 8'h20 || c == 8'h0a || c == 8'h09 || c == 8'h0d) begin
                if (st >= 0) toks.push_back(s.substr(st, i - 1));
                st = -1;
            end else if (st < 0) begin
                st = i;
            end
        end
        if (st >= 0) toks.push_back(s.substr(st, s.len() - 1));
    endfunction

    function automatic logic [63:0] hex64(input string s);
        logic [63:0] v;
        if ($sscanf(s, "%h", v) != 1) $fatal(1, "not hex: '%s'", s);
        return v;
    endfunction

    string lines [$];
    task automatic read_lines(input string fn);
        int    fd, r;
        string line;
        lines.delete();
        fd = $fopen(fn, "r");
        if (fd == 0) $fatal(1, "cannot open %s", fn);
        forever begin
            line = "";
            r = $fgets(line, fd);
            if (r == 0) break;
            if (line.len() == 0 || line.getc(0) == 8'h23) continue;   // '#'
            lines.push_back(line);
        end
        $fclose(fd);
    endtask

    // verilator lint_off UNUSEDSIGNAL
    // (the $sscanf temporaries are 64 bits wide; only the fields' widths are used)
    task automatic load_set(input string gen, input string set, input int want);
        string dir, id, db_prev;
        string cl [$], tl_line [$], ev_c [$], hs_c [$], pr_c [$], vt_c [$];
        logic [2:0]  ev_k [$], ev_f [$];
        logic [CNT_W-1:0] ev_p [$];
        logic [63:0] hs_h [$], pr_key [$], pr_ans [$], vt_t [$], vt_f [$];
        bit          hs_s [$];
        int ei, hi, pi, li, vi, nt, nl, k0, ncase;
        dir = {gen, "/", set};
        cl.delete(); tl_line.delete(); ev_c.delete(); hs_c.delete(); pr_c.delete(); vt_c.delete(); ev_k.delete();
        ev_f.delete(); ev_p.delete(); hs_h.delete(); pr_key.delete(); pr_ans.delete(); vt_t.delete(); vt_f.delete();
        hs_s.delete();

        read_lines({dir, "/stages/events.txt"});
        foreach (lines[k]) begin
            logic [63:0] a, b, c, d;
            if ($sscanf(lines[k], "%s %h %h %h %h", id, a, b, c, d) != 5) $fatal(1, "%s events line %0d", set, k);
            ev_c.push_back(id); ev_k.push_back(a[2:0]); ev_p.push_back(b[CNT_W-1:0]); ev_f.push_back(d[2:0]);
        end
        read_lines({dir, "/stages/hash.txt"});
        foreach (lines[k]) begin
            logic [63:0] a, b, c;
            if ($sscanf(lines[k], "%s %h %h %h", id, a, b, c) != 4) $fatal(1, "%s hash line %0d", set, k);
            hs_c.push_back(id); hs_h.push_back(b); hs_s.push_back(c[0]);
        end
        read_lines({dir, "/stages/probe.txt"});
        foreach (lines[k]) begin
            logic [63:0] a, b, c, d, e, f, g;
            if ($sscanf(lines[k], "%s %h %h %h %h %h %h %h", id, a, b, c, d, e, f, g) != 8)
                $fatal(1, "%s probe line %0d", set, k);
            pr_c.push_back(id);
            pr_key.push_back(pkey(int'(a), b[LLINE_W-1:0], c[OFF_W-1:0], d[31:0]));
            pr_ans.push_back({15'd0, g[0], f[CELLS_W-1:0], e[TAXON_W-1:0]});
        end
        read_lines({dir, "/stages/vote.txt"});
        foreach (lines[k]) begin
            logic [63:0] a, b;
            if ($sscanf(lines[k], "%s %h %h", id, a, b) != 3) $fatal(1, "%s vote line %0d", set, k);
            vt_c.push_back(id); vt_t.push_back(a); vt_f.push_back(b);
        end
        read_lines({dir, "/stages/tally.txt"});
        foreach (lines[k]) tl_line.push_back(lines[k]);
        read_lines({dir, "/cases.txt"});
        cl = lines;

        ei = 0; hi = 0; pi = 0; li = 0; vi = 0; ncase = 0; db_prev = "";
        foreach (cl[c]) begin
            string fh;
            logic [63:0] w0, v [21];
            logic [127:0] chx;
            logic [2:0] ffl;
            logic       ovr;
            int nb, nw, n, nfe;
            vote_req_t vr;
            call_body_t cb;
            split(cl[c]);
            if (toks.size() < 8) $fatal(1, "%s/cases.txt line %0d: %0d fields", set, c, toks.size());
            id = toks[0];
            // a new batch at every change of database
            if (toks[1] != db_prev) begin
                b_name.push_back({set, "/", toks[1]});
                b_f0.push_back(f_name.size());
                b_fn.push_back(0);
                read_lines({dir, "/", toks[1], "/csr.txt"});
                b_c.push_back('0); b_vmask.push_back('0); b_m.push_back('0); b_mah.push_back('0);
                b_l1.push_back('0); b_l2.push_back('0); b_l3.push_back('0);
                k0 = 0;
                foreach (lines[j]) begin
                    logic [63:0] x;
                    if ($sscanf(lines[j], "%s %h", id, x) != 2) $fatal(1, "%s csr line %0d", toks[1], j);
                    k0++;
                    case (id)
                        "C":     b_c[b_c.size()-1] = x[31:0];
                        "M":     b_m[b_m.size()-1] = x;
                        "MAH":   b_mah[b_mah.size()-1] = x;
                        "VMASK": b_vmask[b_vmask.size()-1] = x[31:0];
                        "L1":    b_l1[b_l1.size()-1] = x[LINE_W-1:0];
                        "L2":    b_l2[b_l2.size()-1] = x[LINE_W-1:0];
                        "L3":    b_l3[b_l3.size()-1] = x[LINE_W-1:0];
                        default: k0 = k0 - 1;
                    endcase
                end
                if (k0 != 7) $fatal(1, "%s/%s/csr.txt: %0d of the 7 needed values", set, toks[1], k0);
                db_prev = toks[1];
                id = toks[0];
            end
            b_fn[b_fn.size()-1] = b_fn[b_fn.size()-1] + 1;
            // the fragment
            nb = toks[3].atoi();
            fh = toks[4];
            if (nb % 8 != 0 || fh.len() != 2 * nb) $fatal(1, "%s %s: n_bytes %0d, frag_hex %0d chars", set, id, nb, fh.len());
            w0 = {<<8{hex64(fh.substr(0, 15))}};
            n = int'(w0[23:0]);
            nw = nb / 8;
            if (w0[31:24] != 8'd0 || nw != (8 + n + 15) / 16) $fatal(1, "%s %s: header %h, %0d words", set, id, w0[31:0], nw);
            f_name.push_back({set, "/", id});
            f_b.push_back(b_name.size() - 1);
            f_n.push_back(n);
            f_paired.push_back(toks[2].atoi());
            f_w0.push_back(w_data.size());
            f_nw.push_back(nw);
            for (int j = 0; j < nw; j++) w_data.push_back({<<8{hex64(fh.substr(16 * j, 16 * j + 15))}});
            if ($sscanf(toks[5], "%h", chx) != 1) $fatal(1, "%s %s: call_hex", set, id);
            chx = {<<8{chx}};
            cb = chx[127:32];
            f_call.push_back(cb);
            nt = toks[6].atoi();
            f_t0.push_back(t_rec.size());
            f_tn.push_back(nt);
            for (int j = 0; j < nt; j++) t_rec.push_back({<<8{hex64(toks[7 + j])}});
            nl = toks[7 + nt].atoi();
            if (toks.size() != 8 + nt + 3 * nl) $fatal(1, "%s %s: %0d fields for %0d lookups", set, id, toks.size(), nl);
            f_l0.push_back(x_ch.size());
            f_ln.push_back(nl);
            for (int j = 0; j < nl; j++) begin
                x_ch.push_back(toks[8 + nt + 3 * j].atoi());
                x_home.push_back(32'(toks[9 + nt + 3 * j].atoi()));
                x_cells.push_back(toks[10 + nt + 3 * j].atoi());
            end
            // events + hash (GROUP) + probe (GROUP, skip 0)
            f_e0.push_back(e_kind.size());
            ffl = '0; ovr = 1'b0; nfe = 0; k0 = p_key.size();
            for (int g = 0; g < 1000000; g++) begin
                if (ei >= ev_c.size() || ev_c[ei] != id) break;
                e_kind.push_back(ev_k[ei]); e_pos.push_back(ev_p[ei]); e_fl.push_back(ev_f[ei]);
                if (ev_k[ei] == 3'(EV_GROUP)) begin
                    if (hi >= hs_c.size() || hs_c[hi] != id) $fatal(1, "%s %s: no hash row for event %0d", set, id, ei);
                    if (hs_s[hi] != (hs_h[hi] < b_mah[b_mah.size()-1])) $fatal(1, "%s %s: hash row %0d skip vs MAH", set, id, hi);
                    e_hc.push_back(hs_h[hi]);
                    if (!hs_s[hi]) begin
                        if (pi >= pr_c.size() || pr_c[pi] != id) $fatal(1, "%s %s: no probe row for hash row %0d", set, id, hi);
                        p_key.push_back(pr_key[pi]); p_ans.push_back(pr_ans[pi]); p_hc.push_back(hs_h[hi]);
                        ovr = ovr | pr_ans[pi][48];
                        pi++;
                    end
                    hi++;
                end else begin
                    e_hc.push_back('0);
                end
                if (ev_k[ei] == 3'(EV_FEND)) begin ffl = ev_f[ei]; nfe++; end
                ei++;
            end
            f_en.push_back(e_kind.size() - f_e0[f_e0.size()-1]);
            if (nfe != 1 || e_kind[e_kind.size()-1] != 3'(EV_FEND)) $fatal(1, "%s %s: %0d FEND events, or not last", set, id, nfe);
            if (p_key.size() - k0 != nl) $fatal(1, "%s %s: %0d probe rows, cases.txt has %0d lookups", set, id, p_key.size() - k0, nl);
            if (ffl != {2'b00, f_paired[f_paired.size()-1] != 0}) $fatal(1, "%s %s: FEND flags %b, paired %0d", set, id, ffl, f_paired[f_paired.size()-1]);
            // tally.txt: case D overflow kmer_count hit_groups (taxon count) x D
            if (li >= tl_line.size()) $fatal(1, "%s %s: no tally row", set, id);
            foreach (v[j]) v[j] = '0;
            n = $sscanf(tl_line[li], "%s %h %h %h %h %h %h %h %h %h %h %h %h %h %h %h %h %h %h %h %h %h", fh,
                        v[0], v[1], v[2], v[3], v[4], v[5], v[6], v[7], v[8], v[9], v[10], v[11], v[12], v[13],
                        v[14], v[15], v[16], v[17], v[18], v[19], v[20]);
            if (fh != id || n != 5 + 2 * int'(v[0])) $fatal(1, "%s %s: tally row %0d", set, id, li);
            vr = '0;
            for (int j = 0; j < T_MAX; j++)
                if (j < int'(v[0])) begin
                    vr.tally[j].taxon = v[4 + 2 * j][TAXON_W-1:0];
                    vr.tally[j].count = v[5 + 2 * j][CNT_W-1:0];
                end
            vr.d          = v[0][D_W-1:0];
            vr.overflow   = v[1][0];
            vr.kmer_count = v[2][CNT_W-1:0];
            vr.hit_groups = v[3][CNT_W-1:0];
            vr.fl.paired    = ffl[0];
            vr.fl.overrun   = ovr;
            vr.fl.malformed = ffl[2];
            vr.fl.oversize  = ffl[1];
            f_vote.push_back(vr);
            li++;
            // vote.txt and the CALL must agree (Task 2 guarantees it; checked so the vote model's source is sound)
            if (vi >= vt_c.size() || vt_c[vi] != id) $fatal(1, "%s %s: no vote row", set, id);
            if (cb.taxon != vt_t[vi][31:0] || cb.flags != vt_f[vi][15:0] || cb.kmer_count != vr.kmer_count
                || cb.hit_groups != vr.hit_groups)
                $fatal(1, "%s %s: call_hex %h disagrees with vote.txt / tally.txt", set, id, cb);
            vi++;
            ncase++;
        end
        if (ncase != want) $fatal(1, "%s: %0d cases, the full set has %0d", set, ncase, want);
        if (ei != ev_c.size() || hi != hs_c.size() || pi != pr_c.size() || li != tl_line.size() || vi != vt_c.size())
            $fatal(1, "%s: rows left over: events %0d/%0d hash %0d/%0d probe %0d/%0d tally %0d/%0d vote %0d/%0d",
                   set, ei, ev_c.size(), hi, hs_c.size(), pi, pr_c.size(), li, tl_line.size(), vi, vt_c.size());
        $display("LOADED %s %0d cases: %0d events, %0d lookups", set, ncase, ev_c.size(), pi);
    endtask
    // verilator lint_on UNUSEDSIGNAL

    // the servers below index with int temporaries (lane * TAGS + tag, channel numbers) whose upper bits are unused
    // verilator lint_off UNUSEDSIGNAL

    // ------------------------------------------------------------------------------------- run control (main)
    int  model = 0;         // 0 fixed latency, in order; 1 random latency, out of order, back-pressure
    int  run_id = 0;        // a new run (model) resets every server's state
    int  lpe = 4;           // lanes per vote engine
    int  b_seq = 0, b_cur = 0;
    int  nfrags = 0;

    // ------------------------------------------------------------------------------------- dispatch (km_dispatch)
    int  frag_lane [MAXF];
    int  lane_fr [NLN][MAXF];
    int  lane_nf [NLN];
    int  disp_cnt;          // fragments dispatched (assigned a lane) in this run
    int  d_run = -1, d_seq = 0, d_next = 0, d_end = 0, d_f = -1, d_wi = 0, d_pos = 0, d_lane = 0;
    int  occ [NLN], dq [NLN];

    initial begin : p_disp
        logic [NLN-1:0]    we, cv;
        logic [AXIS_W-1:0] wd;
        int nwr, need, cand, start;
        forever begin
            @(negedge clk);
            we = '0; cv = '0;
            wd = {$urandom(), $urandom(), $urandom(), $urandom(), $urandom(), $urandom(), $urandom(), $urandom()};
            if (d_run != run_id) begin
                d_run = run_id; d_seq = b_seq; d_next = 0; d_end = 0; d_f = -1; disp_cnt = 0;
                for (int i = 0; i < NLN; i++) begin occ[i] = 0; dq[i] = 0; lane_nf[i] = 0; end
            end
            if (rst_n) begin
                for (int i = 0; i < NLN; i++) begin
                    occ[i] = occ[i] - int'(rel_word[i]);
                    dq[i]  = dq[i] - int'(rel_desc[i]);
                    if (occ[i] < 0 || dq[i] < 0) $fatal(1, "dispatch: lane %0d released more than it held", i);
                end
                if (d_seq != b_seq) begin               // a new batch
                    d_seq = b_seq;
                    d_next = b_f0[b_cur];
                    d_end = b_f0[b_cur] + b_fn[b_cur];
                end
                if (d_f < 0 && d_next < d_end && (model == 0 || $urandom_range(0, 3) != 0)) begin
                    // choose a lane: random among those with room for every word and a descriptor slot
                    need = (f_n[d_next] == 0) ? 0 : f_nw[d_next];
                    start = $urandom_range(0, NLN - 1);
                    cand = -1;
                    for (int k = 0; k < NLN; k++) begin
                        int l;
                        l = (start + k) % NLN;
                        if (cand < 0 && occ[l] + need <= LBUF_BYTES / 8 && dq[l] < LBUF_DESC_DEPTH) cand = l;
                    end
                    if (cand >= 0) begin
                        d_f = d_next; d_next++; d_lane = cand; d_wi = 0; d_pos = $urandom_range(0, 3);
                        occ[cand] = occ[cand] + need;
                        dq[cand] = dq[cand] + 1;
                        frag_lane[d_f] = cand;
                        lane_fr[cand][lane_nf[cand]] = d_f;
                        lane_nf[cand] = lane_nf[cand] + 1;
                        disp_cnt++;
                    end
                end
                if (d_f >= 0) begin
                    need = (f_n[d_f] == 0) ? 0 : f_nw[d_f];
                    lb_wstart = d_wi == 0;
                    if (need == 0) begin
                        cv[d_lane] = 1'b1;
                        d_wi = 0;
                    end else begin
                        nwr = 4 - d_pos;
                        if (nwr > need - d_wi) nwr = need - d_wi;
                        for (int j = 0; j < nwr; j++) wd[64 * (d_pos + j) +: 64] = w_data[f_w0[d_f] + d_wi + j];
                        we[d_lane] = 1'b1;
                        lb_wfirst = 2'(d_pos);
                        lb_wlast = 2'(d_pos + nwr - 1);
                        d_wi = d_wi + nwr;
                        d_pos = 0;
                        if (d_wi == need) cv[d_lane] = 1'b1;
                    end
                    if (cv[d_lane]) begin
                        frag_desc_t dsc;
                        dsc.n = CNT_W'(f_n[d_f]);
                        dsc.fl.malformed = 1'b0;
                        dsc.fl.oversize = 1'b0;
                        dsc.fl.paired = f_paired[d_f] != 0;
                        lb_cdesc = dsc;
                        d_f = -1;
                    end
                end
            end
            lb_we = we;
            lb_cv = cv;
            lb_wdata = wd;
        end
    end

    // --------------------------------------------------------------------------- issue and result monitors
    int  tagmap [NTG];      // fragment of the lookup that holds {lane, tag}
    int  iss_cnt [NTG];     // issues per {lane, tag}
    int  ret_cnt [NTG];     // results delivered per {lane, tag}
    int  i_run = -1, i_j [NLN], i_k [NLN], n_issued = 0;
    int  r_run = -1, n_ret = 0;
    logic [63:0] ans_val [NTG];   // the probe's answer given to {lane, tag}: written by the probe server

    initial begin : p_iss
        int f, lt;
        forever begin
            @(negedge clk);
            if (i_run != run_id) begin
                i_run = run_id; n_issued = 0;
                for (int i = 0; i < NTG; i++) begin tagmap[i] = -1; iss_cnt[i] = 0; end
                for (int i = 0; i < NLN; i++) begin i_j[i] = 0; i_k[i] = 0; end
            end
            if (rst_n)
                for (int l = 0; l < NLN; l++)
                    if (iss_valid[l] && iss_ready[l]) begin
                        for (int g = 0; g < MAXF; g++) begin
                            if (i_j[l] >= lane_nf[l]) $fatal(1, "lane %0d issued a lookup beyond its fragments", l);
                            if (i_k[l] < f_ln[lane_fr[l][i_j[l]]]) break;
                            i_j[l] = i_j[l] + 1;
                            i_k[l] = 0;
                        end
                        f = lane_fr[l][i_j[l]];
                        lt = l * TAGS + int'(iss[l].tag);
                        if (iss_cnt[lt] != ret_cnt[lt])
                            $fatal(1, "lane %0d issued tag %0d while it is outstanding (%s)", l, iss[l].tag, f_name[f]);
                        if (iss[l].hc != p_hc[f_l0[f] + i_k[l]])
                            $fatal(1, "lane %0d %s lookup %0d: hc %h, expected %h", l, f_name[f], i_k[l], iss[l].hc,
                                   p_hc[f_l0[f] + i_k[l]]);
                        tagmap[lt] = f;
                        iss_cnt[lt] = iss_cnt[lt] + 1;
                        i_k[l] = i_k[l] + 1;
                        n_issued++;
                    end
        end
    end

    initial begin : p_ret
        int lt;
        forever begin
            @(negedge clk);
            if (r_run != run_id) begin
                r_run = run_id; n_ret = 0;
                for (int i = 0; i < NTG; i++) ret_cnt[i] = 0;
            end
            if (rst_n)
                for (int l = 0; l < NLN; l++)
                    if (ret_valid[l]) begin
                        lt = l * TAGS + int'(ret[l].tag);
                        if (ret_cnt[lt] + 1 != iss_cnt[lt])
                            $fatal(1, "lane %0d got a result for tag %0d, not outstanding (issued %0d, returned %0d)",
                                   l, ret[l].tag, iss_cnt[lt], ret_cnt[lt]);
                        if (ret[l].taxon != ans_val[lt][31:0] || ret[l].overrun != ans_val[lt][48])
                            $fatal(1, "lane %0d tag %0d: result taxon %h overrun %0d, the probe gave %h %0d", l, ret[l].tag,
                                   ret[l].taxon, ret[l].overrun, ans_val[lt][31:0], ans_val[lt][48]);
                        ret_cnt[lt] = ret_cnt[lt] + 1;
                        n_ret++;
                    end
        end
    end

    // ------------------------------------------------------------------------------- event order monitor (T8-c)
    int  o_run = -1, o_j [NLN], o_k [NLN], n_ev = 0, n_beat2 = 0;
    initial begin : p_order
        int f, e;
        forever begin
            @(negedge clk);
            if (o_run != run_id) begin
                o_run = run_id; n_ev = 0;
                for (int i = 0; i < NLN; i++) begin o_j[i] = 0; o_k[i] = 0; end
            end
            if (rst_n)
                for (int l = 0; l < NLN; l++)
                    if (mon_tq_v[l] != 2'b00 && mon_tq_r[l]) begin
                        if (mon_tq_v[l] == 2'b10) $fatal(1, "lane %0d: km_tokq slot 1 offered without slot 0", l);
                        if (mon_tq_v[l] == 2'b11) n_beat2++;
                        for (int s = 0; s < 2; s++)
                            if (mon_tq_v[l][s]) begin
                                if (o_j[l] >= lane_nf[l]) $fatal(1, "lane %0d: an event beyond its fragments", l);
                                f = lane_fr[l][o_j[l]];
                                e = f_e0[f] + o_k[l];
                                if (mon_tq_ev[l][s].ev.kind != ev_kind_e'(e_kind[e]) || mon_tq_ev[l][s].ev.pos != e_pos[e]
                                    || mon_tq_ev[l][s].ev.fl != frag_flags_t'(e_fl[e])
                                    || (e_kind[e] == 3'(EV_GROUP) && mon_tq_ev[l][s].hc != e_hc[e]))
                                    $fatal(1, "lane %0d %s event %0d (slot %0d): kind %0d pos %0d fl %b hc %h, expected %0d %0d %b %h",
                                           l, f_name[f], o_k[l], s, mon_tq_ev[l][s].ev.kind, mon_tq_ev[l][s].ev.pos,
                                           mon_tq_ev[l][s].ev.fl, mon_tq_ev[l][s].hc, e_kind[e], e_pos[e], e_fl[e], e_hc[e]);
                                n_ev++;
                                o_k[l] = o_k[l] + 1;
                                if (o_k[l] == f_en[f]) begin o_j[l] = o_j[l] + 1; o_k[l] = 0; end
                            end
                    end
        end
    end

    // ----------------------------------------------------------------------------- behavioural probes (4 channels)
    logic [63:0] ans_tab [logic [63:0]];        // this batch's probe.txt: key -> {overrun, cells, taxon}
    bit   x_used [MAXL];
    int   obs_n [MAXF];
    bit   sl_v [NCH][KCTX];
    int   sl_due [NCH][KCTX];
    logic [RT_W-1:0] sl_tag [NCH][KCTX];
    logic [63:0] sl_ans [NCH][KCTX];
    int   ring [NCH][KCTX];
    int   rg_rd [NCH], rg_wr [NCH], nfl [NCH], pr_s [NCH], stall [NCH];
    bit   pr_v [NCH], pfire [NCH];
    int   ctx_cap = KCTX;    // contexts per probe: KCTX, or 8 in model 1 odd batches (req_ready falls while results wait)
    int   p_run = -1, n_req = 0, n_res = 0, max_stall = 0, max_nfl = 0, n_freeze = 0, n_frz_block = 0, n_ctxfull = 0;

    initial begin : p_probe
        logic [NCH-1:0] rq, rv;
        logic [NCH-1:0][RT_W-1:0] rtg;
        logic [NCH-1:0][TAXON_W-1:0] rtx;
        logic [NCH-1:0][CELLS_W-1:0] rce;
        logic [NCH-1:0] rov;
        bit freeze;
        int s, f, lt, l0, m;
        logic [63:0] key, ans;
        logic [31:0] home;
        forever begin
            @(negedge clk);
            rq = '0; rv = '0; rtg = '0; rtx = '0; rce = '0; rov = '0;
            if (p_run != run_id) begin
                p_run = run_id; n_req = 0; n_res = 0;
                for (int i = 0; i < MAXL; i++) x_used[i] = 1'b0;
                for (int i = 0; i < MAXF; i++) obs_n[i] = 0;
                for (int c = 0; c < NCH; c++) begin
                    rg_rd[c] = 0; rg_wr[c] = 0; nfl[c] = 0; pr_v[c] = 1'b0; pfire[c] = 1'b0; stall[c] = 0;
                    for (int i = 0; i < KCTX; i++) sl_v[c][i] = 1'b0;
                end
            end
            freeze = model == 1 && (cyc % FREEZE_PER) >= FREEZE_PER - FREEZE_LEN;
            if (rst_n) begin
                if (freeze && (cyc % FREEZE_PER) == FREEZE_PER - 1) begin
                    // the end of a request freeze: every result has been delivered although no request was taken
                    for (int c = 0; c < NCH; c++)
                        if (nfl[c] != 0) $fatal(1, "freeze at cycle %0d: probe %0d still holds %0d results: the result return waits on the request side", cyc, c, nfl[c]);
                    n_freeze++;
                end
                if (freeze) for (int l = 0; l < NLN; l++) if (mon_wait[l]) begin n_frz_block++; break; end
                for (int c = 0; c < NCH; c++) begin
                    // results: the one presented at the last negedge was taken at the edge between iff pfire
                    if (pfire[c]) begin
                        sl_v[c][pr_s[c]] = 1'b0;
                        nfl[c] = nfl[c] - 1;
                        pr_v[c] = 1'b0;
                        n_res++;
                    end
                    if (!pr_v[c]) begin
                        if (model == 0) begin
                            if (rg_rd[c] != rg_wr[c] && sl_due[c][ring[c][rg_rd[c] % KCTX]] <= cyc) begin
                                pr_s[c] = ring[c][rg_rd[c] % KCTX];
                                rg_rd[c] = rg_rd[c] + 1;
                                pr_v[c] = 1'b1;
                            end
                        end else begin
                            l0 = $urandom_range(0, KCTX - 1);
                            for (int k = 0; k < KCTX; k++) begin
                                s = (l0 + k) % KCTX;
                                if (!pr_v[c] && sl_v[c][s] && sl_due[c][s] <= cyc) begin pr_s[c] = s; pr_v[c] = 1'b1; end
                            end
                        end
                    end
                    if (pr_v[c]) begin                              // held until taken
                        rv[c] = 1'b1;
                        rtg[c] = sl_tag[c][pr_s[c]];
                        rtx[c] = sl_ans[c][pr_s[c]][31:0];
                        rce[c] = sl_ans[c][pr_s[c]][47:32];
                        rov[c] = sl_ans[c][pr_s[c]][48];
                    end
                    pfire[c] = pr_v[c] && res_ready[c];
                    stall[c] = (pr_v[c] && !res_ready[c]) ? stall[c] + 1 : 0;
                    if (stall[c] > max_stall) max_stall = stall[c];
                    if (stall[c] > RES_STALL_MAX)
                        $fatal(1, "probe %0d: a result waited %0d cycles for km_net (cycle %0d)", c, stall[c], cyc);
                    // requests
                    if (nfl[c] >= ctx_cap && req_valid[c]) n_ctxfull++;
                    rq[c] = nfl[c] < ctx_cap && !freeze && (model == 0 || $urandom_range(0, 7) != 0);
                    if (rq[c] && req_valid[c]) begin
                        key = pkey(c, req_ll[c], req_off[c], req_kf[c]);
                        m = ans_tab.exists(key);
                        ans = ans_tab[key];
                        if (m == 0) begin
                            ans_tab.delete(key);
                            $fatal(1, "probe %0d: request ll %h off %h keyfield %h (tag %h) is not in probe.txt", c,
                                   req_ll[c], req_off[c], req_kf[c], req_tag[c]);
                        end
                        lt = int'(req_tag[c][RT_W-1:TAG_W]) * TAGS + int'(req_tag[c][TAG_W-1:0]);
                        if (int'(req_tag[c][RT_W-1:TAG_W]) >= NLN || iss_cnt[lt] != ret_cnt[lt] + 1 || tagmap[lt] < 0)
                            $fatal(1, "probe %0d: request tag %h is not an outstanding lookup", c, req_tag[c]);
                        f = tagmap[lt];
                        home = 32'((c == 0 ? 0 : c == 1 ? int'(cfg_fl[0]) : c == 2 ? int'(cfg_fl[1]) : int'(cfg_fl[2]))
                                   + int'(req_ll[c])) * 32'd16 + 32'(req_off[c]);
                        m = -1;
                        for (int j = 0; j < f_ln[f]; j++)
                            if (m < 0 && !x_used[f_l0[f] + j] && x_ch[f_l0[f] + j] == c && x_home[f_l0[f] + j] == home
                                && x_cells[f_l0[f] + j] == int'(ans[47:32])) m = j;
                        if (m < 0) $fatal(1, "probe %0d: %s has no unmatched lookup (ch %0d home %0d cells %0d)", c,
                                          f_name[f], c, home, ans[47:32]);
                        x_used[f_l0[f] + m] = 1'b1;
                        obs_n[f] = obs_n[f] + 1;
                        ans_val[lt] = ans;
                        // a free slot
                        s = -1;
                        for (int k = 0; k < KCTX; k++) if (s < 0 && !sl_v[c][k]) s = k;
                        sl_v[c][s] = 1'b1;
                        sl_tag[c][s] = req_tag[c];
                        sl_ans[c][s] = ans;
                        sl_due[c][s] = cyc + ((model == 0) ? FIX_LAT : $urandom_range(50, 400));
                        ring[c][rg_wr[c] % KCTX] = s;
                        rg_wr[c] = rg_wr[c] + 1;
                        nfl[c] = nfl[c] + 1;
                        if (nfl[c] > max_nfl) max_nfl = nfl[c];
                        n_req++;
                    end
                end
            end
            req_ready = rq;
            res_valid = rv;
            res_tag = rtg;
            res_taxon = rtx;
            res_cells = rce;
            res_overrun = rov;
        end
    end

    // ----------------------------------------------------------------------------- behavioural vote (vote.txt)
    int  v_run = -1, v_j [NLN], n_vote = 0, n_cblk = 0;
    int  eg_busy [NLN], eg_lane [NLN], eg_due [NLN], eg_rr [NLN];
    call_body_t eg_body [NLN];

    initial begin : p_vote
        logic [NLN-1:0] vr, cwv;
        call_body_t [NLN-1:0] cwd;
        int f, l;
        forever begin
            @(negedge clk);
            vr = '0; cwv = '0; cwd = '0;
            if (v_run != run_id) begin
                v_run = run_id; n_vote = 0;
                for (int i = 0; i < NLN; i++) begin v_j[i] = 0; eg_busy[i] = 0; eg_rr[i] = 0; end
            end
            if (rst_n) begin
                for (int i = 0; i < NLN; i++) if (mon_cblk[i]) n_cblk++;
                for (int e = 0; e < NLN / lpe; e++) begin
                    if (eg_busy[e] != 0 && eg_due[e] <= cyc) begin   // write the CALL into the lane's call FIFO
                        if (!cw_ready[eg_lane[e]]) $fatal(1, "lane %0d: call FIFO not ready for a granted CALL", eg_lane[e]);
                        cwv[eg_lane[e]] = 1'b1;
                        cwd[eg_lane[e]] = eg_body[e];
                        eg_busy[e] = 0;
                    end else if (eg_busy[e] == 0) begin              // round-robin over the engine's lanes
                        for (int k = 0; k < lpe; k++) begin
                            l = e * lpe + (eg_rr[e] + k) % lpe;
                            if (eg_busy[e] == 0 && vq_valid[l]) begin
                                vr[l] = 1'b1;
                                if (v_j[l] >= lane_nf[l]) $fatal(1, "lane %0d: a vote request beyond its fragments", l);
                                f = lane_fr[l][v_j[l]];
                                if (vq[l] != f_vote[f])
                                    $fatal(1, "lane %0d %s: vote request %h, expected %h", l, f_name[f], vq[l], f_vote[f]);
                                v_j[l] = v_j[l] + 1;
                                eg_busy[e] = 1;
                                eg_lane[e] = l;
                                eg_due[e] = cyc + ((model == 0) ? 3 : $urandom_range(2, 60));
                                eg_body[e].taxon = f_call[f].taxon;
                                eg_body[e].flags = f_call[f].flags;
                                eg_body[e].kmer_count = vq[l].kmer_count;
                                eg_body[e].hit_groups = vq[l].hit_groups;
                                eg_rr[e] = (l - e * lpe + 1) % lpe;
                                n_vote++;
                            end
                        end
                    end
                end
            end
            vq_ready = vr;
            cw_valid = cwv;
            cw_data = cwd;
        end
    end

    // --------------------------------------------------------------------------------------- km_rec model
    int  c_run = -1, rec_next = 0, rec_ph = 0, rec_k = 0, n_trace = 0, rec_pause_from = 0;
    initial begin : p_rec
        logic [NLN-1:0] tr, cr;
        int f, l;
        bit pause;
        forever begin
            @(negedge clk);
            tr = '0; cr = '0;
            if (c_run != run_id) begin
                c_run = run_id; rec_next = 0; rec_ph = 0; rec_k = 0; n_trace = 0;
            end
            pause = model == 1 && cyc >= rec_pause_from + PAUSE_AT && cyc < rec_pause_from + PAUSE_AT + PAUSE_LEN;
            if (rst_n) begin
                if (!trace_en && tf_valid != '0) $fatal(1, "a trace record with TRACE_EN 0");
                if (rec_next < disp_cnt && !pause) begin
                    f = rec_next;
                    l = frag_lane[f];
                    if (rec_ph == 0 && trace_en) begin
                        tr[l] = model == 0 || $urandom_range(0, 9) < 7;
                        if (tr[l] && tf_valid[l]) begin
                            if (rec_k >= f_tn[f]) $fatal(1, "%s (lane %0d): trace record %0d beyond the %0d expected", f_name[f], l, rec_k, f_tn[f]);
                            if (tf_data[l] != t_rec[f_t0[f] + rec_k])
                                $fatal(1, "%s (lane %0d): trace record %0d %h, expected %h", f_name[f], l, rec_k, tf_data[l],
                                       t_rec[f_t0[f] + rec_k]);
                            rec_k++;
                            n_trace++;
                            if (tf_data[l].kind == RK_END) begin
                                if (rec_k != f_tn[f]) $fatal(1, "%s: END after %0d records, expected %0d", f_name[f], rec_k, f_tn[f]);
                                rec_ph = 1;
                            end
                        end
                    end else begin
                        cr[l] = model == 0 || $urandom_range(0, 9) < 7;
                        if (cr[l] && cf_valid[l]) begin
                            if (cf_data[l] != f_call[f])
                                $fatal(1, "%s (lane %0d): CALL body %h, expected %h", f_name[f], l, cf_data[l], f_call[f]);
                            if (obs_n[f] != f_ln[f])
                                $fatal(1, "%s: CALL with %0d of its %0d lookups seen", f_name[f], obs_n[f], f_ln[f]);
                            rec_next++;
                            rec_ph = 0;
                            rec_k = 0;
                        end
                    end
                end
            end
            tf_ready = tr;
            cf_ready = cr;
        end
    end

    // verilator lint_on UNUSEDSIGNAL

    // ------------------------------------------------------------------------------------------------ main
    initial begin
        string gen;
        int k, last, idle, tot_ev, tot_lk, n_cblk_r1;
        if (!$value$plusargs("gen=%s", gen)) $fatal(1, "+gen=<tb/gen> missing");
        if ($value$plusargs("lpe=%d", k)) lpe = k;
        if (lpe < 1 || NLN % lpe != 0) $fatal(1, "+lpe=%0d does not divide %0d lanes", lpe, NLN);
        rst_n = 1'b0;
        trace_en = 1'b1;
        mah = '0; cfg_c = 32'd1; cfg_vmask = '0; cfg_m = '1; cfg_fl = '0;
        lb_wstart = 1'b0; lb_wfirst = '0; lb_wlast = '0; lb_cdesc = '0;
        load_set(gen, "synth", 240);
        load_set(gen, "edge", 70);
        load_set(gen, "layout", 30);
        load_set(gen, "paired", 62);
        load_set(gen, "real", 300);
        nfrags = f_name.size();
        if (nfrags != 702) $fatal(1, "%0d cases, the five sets have 702", nfrags);
        tot_ev = e_kind.size();
        tot_lk = p_key.size();
        n_cblk_r1 = 0;
        $display("STREAM %0d fragments, %0d batches, %0d events, %0d lookups, %0d trace records; NHM %0d (%0d lanes per km_home), %0d lanes per vote engine",
                 nfrags, b_name.size(), tot_ev, tot_lk, t_rec.size(), NHM, NLN / NHM, lpe);

        for (int m = 0; m < 2; m++) begin
            int t0;
            model = m;
            rst_n = 1'b0;
            @(negedge clk);
            run_id = m + 1;
            repeat (20) @(negedge clk);
            rst_n = 1'b1;
            repeat (5) @(negedge clk);
            t0 = cyc;
            foreach (b_name[b]) begin
                // configuration and this database's probe answers, with the engine idle
                cfg_c = b_c[b]; cfg_m = b_m[b]; cfg_vmask = b_vmask[b]; mah = b_mah[b];
                cfg_fl[0] = b_l1[b]; cfg_fl[1] = b_l2[b]; cfg_fl[2] = b_l3[b];
                ans_tab.delete();
                for (int f = b_f0[b]; f < b_f0[b] + b_fn[b]; f++)
                    for (int j = 0; j < f_ln[f]; j++) begin
                        if (ans_tab.exists(p_key[f_l0[f] + j]) != 0 && ans_tab[p_key[f_l0[f] + j]] != p_ans[f_l0[f] + j])
                            $fatal(1, "%s: probe.txt gives one key two answers", b_name[b]);
                        ans_tab[p_key[f_l0[f] + j]] = p_ans[f_l0[f] + j];
                    end
                ctx_cap = (m == 1 && b % 2 == 1) ? 8 : KCTX;
                @(negedge clk);
                rec_pause_from = cyc;
                b_cur = b;
                b_seq = b_seq + 1;
                k = 0;
                last = rec_next;
                idle = 0;
                while (rec_next < b_f0[b] + b_fn[b]) begin
                    @(negedge clk);
                    k++;
                    idle = (rec_next == last) ? idle + 1 : 0;
                    last = rec_next;
                    if (idle > STALL_BUDGET)
                        $fatal(1, "model %0d batch %s: no fragment recorded for %0d cycles (%0d of %0d recorded, %0d dispatched): hung",
                               m, b_name[b], idle, rec_next - b_f0[b], b_fn[b], disp_cnt - b_f0[b]);
                    if (k > BATCH_BUDGET)
                        $fatal(1, "model %0d batch %s: %0d of %0d fragments recorded after %0d cycles (dispatched %0d)",
                               m, b_name[b], rec_next - b_f0[b], b_fn[b], k, disp_cnt - b_f0[b]);
                end
                // drained: nothing left anywhere
                repeat (8) @(negedge clk);
                for (int c = 0; c < NCH; c++)
                    if (nfl[c] != 0 || req_valid[c]) $fatal(1, "batch %s: probe %0d not idle", b_name[b], c);
                if (iss_valid != '0 || ret_valid != '0 || vq_valid != '0 || cf_valid != '0 || tf_valid != '0)
                    $fatal(1, "batch %s: lanes not idle (iss %b ret %b vq %b cf %b tf %b)", b_name[b], iss_valid,
                           ret_valid, vq_valid, cf_valid, tf_valid);
                $display("model %0d batch %-16s %4d fragments done at cycle %0d", m, b_name[b], b_fn[b], cyc - t0);
            end
            if (n_ev != tot_ev || n_issued != tot_lk || n_req != tot_lk || n_res != tot_lk || n_ret != tot_lk
                || n_vote != nfrags || n_trace != t_rec.size())
                $fatal(1, "model %0d totals: events %0d/%0d issued %0d requests %0d results %0d delivered %0d of %0d, votes %0d/%0d, trace %0d/%0d",
                       m, n_ev, tot_ev, n_issued, n_req, n_res, n_ret, tot_lk, n_vote, nfrags, n_trace, t_rec.size());
            for (int i = 0; i < tot_lk; i++) if (!x_used[i]) $fatal(1, "model %0d: lookup %0d never seen", m, i);
            if (m == 1) begin
                n_cblk_r1 = n_cblk;
                if (n_freeze == 0 || n_frz_block == 0 || n_cblk == 0 || n_ctxfull == 0)
                    $fatal(1, "model 1 coverage: %0d freezes, %0d freeze cycles with a lane waiting on the request side, %0d credit-blocked vote cycles, %0d request cycles with every context held",
                           n_freeze, n_frz_block, n_cblk, n_ctxfull);
            end
            $display("MODEL %0d (%0s) %0d cycles: %0d events (%0d two-event beats), %0d lookups, %0d votes, %0d trace records; probe in-flight max %0d, result stall max %0d",
                     m, m == 0 ? "fixed latency, in order" : "random 50-400, out of order",
                     cyc - t0, n_ev, n_beat2, n_req, n_vote, n_trace, max_nfl, max_stall);
        end
        if (n_beat2 == 0) $fatal(1, "no two-event beat reached km_tokq");
        $display("COVER %0d request freezes (all results delivered; a lane waiting on the request side in %0d freeze cycles), %0d vote cycles held for call-FIFO credit, %0d probe-cycles with a request waiting and every context held",
                 n_freeze, n_frz_block, n_cblk_r1, n_ctxfull);
        $display("PASS tb_km_lane %0d cases x 2 latency models (NHM %0d, %0d lanes per vote engine; %0d lookups, %0d events, %0d trace records per model; result stall max %0d cycles)",
                 nfrags, NHM, lpe, tot_lk, tot_ev, t_rec.size(), max_stall);
        $finish;
    end

endmodule

`default_nettype wire
