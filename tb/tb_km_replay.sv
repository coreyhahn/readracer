// SPDX-License-Identifier: Apache-2.0
// tb_km_replay (Gate 1 Task 8): km_tokq + km_replay against Task 2's stage files and the vector sets
// (docs/rtl.md §6.1-§6.5, §9.2; contract arch.md §6, §8, §10.3).
//
// Input: events.txt with hc joined from hash.txt (in order, mm checked), as beats of 0, 1 or 2 events (slot patterns
// 01, 10, 11; fragments share beats), random gaps per batch. The TB answers each issued (hc, tag) from probe.txt after
// a random 1-300 cycle delay, one result per cycle, the due result picked at random (out of order).
// Checked, every one with $fatal:
//   - the issue: per fragment the MULTISET of hc equals the hash.txt rows with skip 0 (fragments attributed by count,
//     the issue order is not checked within a fragment), tags issued 0, 1, ..., 31, 0, ... (the ring), never a tag
//     still outstanding, never more than TAGS outstanding;
//   - every token at the tokq -> replay link against tokens.txt (kind, len; LOOKUP aux = its ring tag, FEND aux =
//     the fragment flags);
//   - every TRACE and END record, exactly, against the case's trace_hex in cases.txt (the vector, not the stage file),
//     and no trace write at all while TRACE_EN = 0;
//   - every vote request (vote_req_t, all bits: entries >= D are 0) against tally.txt + the FEND flags + the OR of
//     the probe overrun bits.
// MAH and TRACE_EN change only between batches, with the DUT idle (all vote requests of earlier batches received).
// Directed fragments (expected values written by hand from arch §6 / §10.3 and docs/rtl.md §6.3, MAH 2^63):
//   rep_last0_skip, rep_last0_miss (hc = MAH exactly: not skipped), rep_nonzero, mate_equal (not merged),
//   rep_across_mate (last_taxon kept over the border; a stream the scanner never emits), miss_skip_merge, nine_taxa (overflow, held keys keep counting), ring_full (40 lookups, results held until 32 are
//   outstanding, then 64 cycles with no further issue), flagged_empty (MALFORMED, OVERSIZE, the empty pair),
//   overrun, trace_off (the edge set again with TRACE_EN = 0).
// Drive and sample at negedge; every wait has a cycle budget.

`default_nettype none

module tb_km_replay;
    import km_pkg::*;

    // ------------------------------------------------------------------------------------------------- DUT
    logic clk, rst_n;
    initial begin
        clk = 1'b0;
        forever #2 clk = ~clk;
    end

    logic [HC_W-1:0]    mah;
    logic               trace_en;
    logic [1:0]         in_valid;
    logic               in_ready;
    hevent_t [1:0]      in_ev;
    logic               iss_valid, iss_ready;
    logic [HC_W-1:0]    iss_hc;
    logic [TAG_W-1:0]   iss_tag;
    logic               tok_valid, tok_ready;
    token_t             tok;
    logic               tag_free;
    logic               ret_valid;
    logic [TAG_W-1:0]   ret_tag;
    logic [TAXON_W-1:0] ret_taxon;
    logic               ret_overrun;
    logic               tr_valid, tr_ready;
    trace_rec_t         tr_rec;
    logic               vq_valid, vq_ready;
    vote_req_t          vq;

    km_tokq u_tokq (
        .clk, .rst_n, .mah,
        .in_valid, .in_ready, .in_ev,
        .iss_valid, .iss_ready, .iss_hc, .iss_tag,
        .tok_valid, .tok_ready, .tok,
        .tag_free);

    km_replay u_replay (
        .clk, .rst_n, .trace_en,
        .tok_valid, .tok_ready, .tok,
        .ret_valid, .ret_tag, .ret_taxon, .ret_overrun,
        .tag_free,
        .tr_valid, .tr_ready, .tr_rec,
        .vq_valid, .vq_ready, .vq);

    // ------------------------------------------------------------------------------------------- the stimulus
    // fragments
    string            f_name [$];
    int               f_ev0 [$], f_evn [$], f_lk0 [$], f_lkn [$];
    vote_req_t        f_vote [$];
    // events (in stream order)
    logic [2:0]       e_kind [$];
    logic [CNT_W-1:0] e_pos [$];
    logic [MM_W-1:0]  e_mm [$];
    logic [2:0]       e_fl [$];
    logic [HC_W-1:0]  e_hc [$];
    // lookups (per fragment ranges): the expected issue multiset and the answers
    logic [HC_W-1:0]  l_hc [$];
    logic [TAXON_W-1:0] l_tax [$];
    logic             l_ovr [$];
    bit               l_used [$];
    // expected tokens (all fragments, in order); LOOKUP aux is checked against the ring tag instead
    logic [2:0]       x_tk_kind [$];
    logic [CNT_W-1:0] x_tk_len [$];
    logic [TOK_AUX_W-1:0] x_tk_aux [$];
    int               x_tk_frag [$];
    // expected trace records (fragments of TRACE_EN batches only)
    logic [63:0]      x_tr [$];
    int               x_tr_frag [$];
    // batches: fragments [b_f0, b_f0 + b_fn) with one MAH, one TRACE_EN, one responder mode (0 normal, 1 ring_full)
    logic [HC_W-1:0]  b_mah [$];
    bit               b_tren [$];
    int               b_mode [$], b_f0 [$], b_fn [$];

    int n_cases, n_directed;

    function automatic void new_frag(input string name, input logic [HC_W-1:0] m, input bit tren, input int mode);
        int nb;
        nb = b_mah.size();
        if (nb == 0 || b_mah[nb-1] != m || b_tren[nb-1] != tren || b_mode[nb-1] != mode || mode != 0) begin
            b_mah.push_back(m);
            b_tren.push_back(tren);
            b_mode.push_back(mode);
            b_f0.push_back(f_name.size());
            b_fn.push_back(0);
            nb++;
        end
        b_fn[nb-1] = b_fn[nb-1] + 1;
        f_name.push_back(name);
        f_ev0.push_back(e_kind.size());
        f_evn.push_back(0);
        f_lk0.push_back(l_hc.size());
        f_lkn.push_back(0);
        f_vote.push_back('0);
    endfunction

    function automatic void add_ev(input logic [2:0] kind, input logic [CNT_W-1:0] pos, input logic [2:0] fl,
                                   input logic [MM_W-1:0] mm, input logic [HC_W-1:0] hc);
        e_kind.push_back(kind);
        e_pos.push_back(pos);
        e_fl.push_back(fl);
        e_mm.push_back(mm);
        e_hc.push_back(hc);
        f_evn[f_evn.size()-1] = f_evn[f_evn.size()-1] + 1;
    endfunction

    function automatic void add_lk(input logic [HC_W-1:0] hc, input logic [TAXON_W-1:0] tax, input logic ovr);
        l_hc.push_back(hc);
        l_tax.push_back(tax);
        l_ovr.push_back(ovr);
        l_used.push_back(1'b0);
        f_lkn[f_lkn.size()-1] = f_lkn[f_lkn.size()-1] + 1;
    endfunction

    function automatic void add_tk(input logic [2:0] kind, input logic [CNT_W-1:0] len, input logic [TOK_AUX_W-1:0] aux);
        x_tk_kind.push_back(kind);
        x_tk_len.push_back(len);
        x_tk_aux.push_back(aux);
        x_tk_frag.push_back(f_name.size() - 1);
    endfunction

    function automatic void add_tr(input rec_kind_e kind, input logic [CNT_W-1:0] run, input logic [TAXON_W-1:0] taxon);
        trace_rec_t r;
        r.kind  = kind;
        r.run   = run;
        r.taxon = taxon;
        x_tr.push_back(r);
        x_tr_frag.push_back(f_name.size() - 1);
    endfunction

    // the vote request of the current fragment: tally given as taxon/count pairs (first-seen order)
    function automatic void set_vote(input int d, input bit of, input logic [CNT_W-1:0] kc, input logic [CNT_W-1:0] hg, input lane_flags_t fl,
                                     input logic [TAXON_W-1:0] t [T_MAX], input int c [T_MAX]);
        vote_req_t v;
        v = '0;
        for (int i = 0; i < T_MAX; i++)
            if (i < d) begin
                v.tally[i].taxon = t[i];
                v.tally[i].count = CNT_W'(c[i]);
            end
        v.d          = D_W'(d);
        v.overflow   = of;
        v.kmer_count = kc;
        v.hit_groups = hg;
        v.fl         = fl;
        f_vote[f_vote.size()-1] = v;
    endfunction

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

    // reads every non-comment line of a file into lines[]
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
    // one vector set: cases.txt + <db>/csr.txt + stages/{events,hash,probe,tokens,tally}.txt
    task automatic load_set(input string gen, input string set, input bit tren, input int want);
        string dir, id;
        string c_id [$], c_db [$];
        int    c_tr0 [$], c_trn [$];
        logic [63:0] c_tr [$];
        logic [HC_W-1:0] dbmah [string];
        // stage rows
        string ev_c [$], hs_c [$], pr_c [$], tk_c [$], tl_c [$];
        logic [2:0] ev_k [$], ev_f [$], tk_k [$];
        logic [CNT_W-1:0] ev_p [$], tk_l [$];
        logic [63:0] ev_m [$], hs_m [$], hs_h [$];
        bit hs_s [$];
        logic [TAXON_W-1:0] pr_t [$];
        bit pr_o [$];
        string tl_line [$], cl [$];
        int ei, hi, pi, ti, li, nt, n0;
        dir = {gen, "/", set};
        // these locals persist between calls under Verilator 5.020: empty them
        c_id.delete(); c_db.delete(); c_tr0.delete(); c_trn.delete(); c_tr.delete(); dbmah.delete();
        ev_c.delete(); hs_c.delete(); pr_c.delete(); tk_c.delete(); tl_c.delete(); ev_k.delete(); ev_f.delete();
        tk_k.delete(); ev_p.delete(); tk_l.delete(); ev_m.delete(); hs_m.delete(); hs_h.delete(); hs_s.delete();
        pr_t.delete(); pr_o.delete(); tl_line.delete(); cl.delete();

        read_lines({dir, "/cases.txt"});
        cl = lines;                                     // read_lines is reused for csr.txt below
        foreach (cl[k]) begin
            split(cl[k]);
            if (toks.size() < 8) $fatal(1, "%s/cases.txt line %0d: %0d fields", set, k, toks.size());
            c_id.push_back(toks[0]);
            c_db.push_back(toks[1]);
            nt = toks[6].atoi();
            c_tr0.push_back(c_tr.size());
            c_trn.push_back(nt);
            for (int j = 0; j < nt; j++) c_tr.push_back({<<8{hex64(toks[7 + j])}});   // byte 0 first -> LE
            if (dbmah.exists(toks[1]) == 0) begin
                read_lines({dir, "/", toks[1], "/csr.txt"});
                foreach (lines[j]) begin
                    split(lines[j]);
                    if (toks.size() == 2 && toks[0] == "MAH") dbmah[c_db[c_db.size()-1]] = hex64(toks[1]);
                end
                if (dbmah.exists(c_db[c_db.size()-1]) == 0) $fatal(1, "%s: no MAH in %s/csr.txt", set, c_db[c_db.size()-1]);
            end
        end
        if (c_id.size() != want) $fatal(1, "%s: %0d cases, the full set has %0d", set, c_id.size(), want);

        read_lines({dir, "/stages/events.txt"});
        foreach (lines[k]) begin
            logic [63:0] a, b, c, d;
            if ($sscanf(lines[k], "%s %h %h %h %h", id, a, b, c, d) != 5) $fatal(1, "%s events line %0d", set, k);
            ev_c.push_back(id); ev_k.push_back(a[2:0]); ev_p.push_back(b[CNT_W-1:0]); ev_m.push_back(c);
            ev_f.push_back(d[2:0]);
        end
        read_lines({dir, "/stages/hash.txt"});
        foreach (lines[k]) begin
            logic [63:0] a, b, c;
            if ($sscanf(lines[k], "%s %h %h %h", id, a, b, c) != 4) $fatal(1, "%s hash line %0d", set, k);
            hs_c.push_back(id); hs_m.push_back(a); hs_h.push_back(b); hs_s.push_back(c[0]);
        end
        read_lines({dir, "/stages/probe.txt"});
        foreach (lines[k]) begin
            logic [63:0] a, b, c, d, e, f, g;
            if ($sscanf(lines[k], "%s %h %h %h %h %h %h %h", id, a, b, c, d, e, f, g) != 8)
                $fatal(1, "%s probe line %0d", set, k);
            pr_c.push_back(id); pr_t.push_back(e[TAXON_W-1:0]); pr_o.push_back(g[0]);
        end
        read_lines({dir, "/stages/tokens.txt"});
        foreach (lines[k]) begin
            logic [63:0] a, b, c;
            if ($sscanf(lines[k], "%s %h %h %h", id, a, b, c) != 4) $fatal(1, "%s tokens line %0d", set, k);
            tk_c.push_back(id); tk_k.push_back(a[2:0]); tk_l.push_back(b[CNT_W-1:0]);
        end
        read_lines({dir, "/stages/tally.txt"});
        foreach (lines[k]) tl_line.push_back(lines[k]);

        ei = 0; hi = 0; pi = 0; ti = 0; li = 0;
        foreach (c_id[c]) begin
            logic [2:0] ffl;
            logic       ovr;
            logic [TAXON_W-1:0] tt [T_MAX];
            int         cc [T_MAX];
            logic [63:0] v [21];
            lane_flags_t lf;
            new_frag({set, "/", c_id[c]}, dbmah[c_db[c]], tren, 0);
            ffl = 3'b000;
            ovr = 1'b0;
            n0 = 0;
            for (int g = 0; g < 1000000; g++) begin
                if (ei >= ev_c.size() || ev_c[ei] != c_id[c]) break;
                if (ev_k[ei] == 3'(EV_GROUP)) begin
                    if (hi >= hs_c.size() || hs_c[hi] != c_id[c] || hs_m[hi] != ev_m[ei])
                        $fatal(1, "%s %s: hash row %0d does not join event %0d", set, c_id[c], hi, ei);
                    if (hs_s[hi] != (hs_h[hi] < dbmah[c_db[c]]))
                        $fatal(1, "%s %s: hash row %0d skip %0d disagrees with MAH", set, c_id[c], hi, hs_s[hi]);
                    add_ev(ev_k[ei], ev_p[ei], ev_f[ei], ev_m[ei][MM_W-1:0], hs_h[hi]);
                    if (!hs_s[hi]) begin
                        if (pi >= pr_c.size() || pr_c[pi] != c_id[c])
                            $fatal(1, "%s %s: no probe row for hash row %0d", set, c_id[c], hi);
                        add_lk(hs_h[hi], pr_t[pi], pr_o[pi]);
                        ovr = ovr | pr_o[pi];
                        pi++;
                    end
                    hi++;
                end else begin
                    add_ev(ev_k[ei], ev_p[ei], ev_f[ei], '0, 64'h0123_4567_89ab_cdef);   // hc unused
                end
                if (ev_k[ei] == 3'(EV_FEND)) begin
                    ffl = ev_f[ei];
                    n0++;
                end
                ei++;
            end
            if (n0 != 1 || e_kind[e_kind.size()-1] != 3'(EV_FEND))
                $fatal(1, "%s %s: %0d FEND events, or not last", set, c_id[c], n0);
            for (int g = 0; g < 1000000; g++) begin
                if (ti >= tk_c.size() || tk_c[ti] != c_id[c]) break;
                add_tk(tk_k[ti], tk_l[ti], tk_k[ti] == 3'(TK_FEND) ? TOK_AUX_W'(ffl) : '0);
                ti++;
            end
            if (tren)
                for (int j = 0; j < c_trn[c]; j++) begin
                    x_tr.push_back(c_tr[c_tr0[c] + j]);
                    x_tr_frag.push_back(f_name.size() - 1);
                end
            // tally.txt: case D overflow kmer_count hit_groups (taxon count) x D
            if (li >= tl_line.size()) $fatal(1, "%s %s: no tally row", set, c_id[c]);
            foreach (v[j]) v[j] = '0;
            n0 = $sscanf(tl_line[li], "%s %h %h %h %h %h %h %h %h %h %h %h %h %h %h %h %h %h %h %h %h %h", id,
                         v[0], v[1], v[2], v[3], v[4], v[5], v[6], v[7], v[8], v[9], v[10], v[11], v[12], v[13],
                         v[14], v[15], v[16], v[17], v[18], v[19], v[20]);
            if (id != c_id[c] || n0 != 5 + 2 * int'(v[0])) $fatal(1, "%s %s: tally row %0d", set, c_id[c], li);
            for (int j = 0; j < T_MAX; j++) begin
                tt[j] = v[4 + 2 * j][TAXON_W-1:0];
                cc[j] = int'(v[5 + 2 * j]);
            end
            lf.paired    = ffl[0];
            lf.overrun   = ovr;
            lf.malformed = ffl[2];
            lf.oversize  = ffl[1];
            set_vote(int'(v[0]), v[1][0], v[2][CNT_W-1:0], v[3][CNT_W-1:0], lf, tt, cc);
            li++;
        end
        if (ei != ev_c.size() || hi != hs_c.size() || pi != pr_c.size() || ti != tk_c.size() || li != tl_line.size())
            $fatal(1, "%s: rows left over: events %0d/%0d hash %0d/%0d probe %0d/%0d tokens %0d/%0d tally %0d/%0d",
                   set, ei, ev_c.size(), hi, hs_c.size(), pi, pr_c.size(), ti, tk_c.size(), li, tl_line.size());
        $display("LOADED %s %0d cases (TRACE_EN %0d): %0d events, %0d lookups, %0d tokens, %0d trace records",
                 set, c_id.size(), tren, ev_c.size(), pi, ti, tren ? c_tr.size() : 0);
    endtask
    // verilator lint_on UNUSEDSIGNAL

    // -------------------------------------------------------------------------------------- directed fragments
    localparam logic [HC_W-1:0] DMAH = 64'h8000_0000_0000_0000;
    function automatic logic [HC_W-1:0] hs(input int i);   // skipped hc (< DMAH)
        return 64'h0000_5a5a_0000_0000 + 64'(i);
    endfunction
    function automatic logic [HC_W-1:0] hl(input int i);   // looked-up hc (>= DMAH)
        return 64'h9000_0000_0000_0000 + 64'(i);
    endfunction

    task automatic build_directed();
        logic [TAXON_W-1:0] t [T_MAX];
        int c [T_MAX];
        lane_flags_t f0, fp;
        f0 = '0;
        fp = '0;
        fp.paired = 1'b1;
        foreach (t[i]) begin t[i] = '0; c[i] = 0; end

        // 1. REP after an AMBIG span, last_taxon 0 from a SKIP: ZERO 3, AMBIG 34, REP 5 (taxon 0)
        new_frag("dir/rep_last0_skip", DMAH, 1'b1, 0);
        add_ev(EV_GROUP, 0, 3'b0, 62'h1, hs(1));
        add_ev(EV_AMBIG, 3, 3'b0, '0, '0);
        add_ev(EV_REP, 37, 3'b0, '0, '0);
        add_ev(EV_FEND, 42, 3'b0, '0, '0);
        add_tk(TK_ZERO, 3, '0); add_tk(TK_AMBIG, 34, '0); add_tk(TK_REP, 5, '0); add_tk(TK_FEND, 0, '0);
        add_tr(RK_TAXON, 3, 0); add_tr(RK_AMBIG, 34, 0); add_tr(RK_TAXON, 5, 0); add_tr(RK_END, 3, 0);
        set_vote(0, 1'b0, 42, 0, f0, t, c);
        n_directed++;

        // 2. the same with last_taxon 0 from a miss; hc = MAH exactly is not skipped (hc < MAH is the SKIP test)
        new_frag("dir/rep_last0_miss", DMAH, 1'b1, 0);
        add_ev(EV_GROUP, 0, 3'b0, 62'h2, DMAH);
        add_lk(DMAH, 0, 1'b0);
        add_ev(EV_AMBIG, 2, 3'b0, '0, '0);
        add_ev(EV_REP, 36, 3'b0, '0, '0);
        add_ev(EV_FEND, 40, 3'b0, '0, '0);
        add_tk(TK_LOOKUP, 2, '0); add_tk(TK_AMBIG, 34, '0); add_tk(TK_REP, 4, '0); add_tk(TK_FEND, 0, '0);
        add_tr(RK_TAXON, 2, 0); add_tr(RK_AMBIG, 34, 0); add_tr(RK_TAXON, 4, 0); add_tr(RK_END, 3, 0);
        set_vote(0, 1'b0, 40, 0, f0, t, c);
        n_directed++;

        // 3. REP after an AMBIG span with last_taxon 7: the REP run merges with the following LOOKUP of 7
        new_frag("dir/rep_nonzero", DMAH, 1'b1, 0);
        add_ev(EV_GROUP, 0, 3'b0, 62'h3, hl(1));   add_lk(hl(1), 7, 1'b0);
        add_ev(EV_AMBIG, 2, 3'b0, '0, '0);
        add_ev(EV_REP, 36, 3'b0, '0, '0);
        add_ev(EV_GROUP, 40, 3'b0, 62'h4, hl(2));  add_lk(hl(2), 7, 1'b0);
        add_ev(EV_FEND, 42, 3'b0, '0, '0);
        add_tk(TK_LOOKUP, 2, '0); add_tk(TK_AMBIG, 34, '0); add_tk(TK_REP, 4, '0); add_tk(TK_LOOKUP, 2, '0);
        add_tk(TK_FEND, 0, '0);
        add_tr(RK_TAXON, 2, 7); add_tr(RK_AMBIG, 34, 0); add_tr(RK_TAXON, 6, 7); add_tr(RK_END, 3, 0);
        t[0] = 7; c[0] = 8;
        set_vote(1, 1'b0, 42, 2, f0, t, c);
        n_directed++;

        // 4. a MATE between two runs of one taxon: never merged
        new_frag("dir/mate_equal", DMAH, 1'b1, 0);
        add_ev(EV_GROUP, 0, 3'b0, 62'h5, hl(3));   add_lk(hl(3), 5, 1'b0);
        add_ev(EV_MATE, 10, 3'b0, '0, '0);
        add_ev(EV_GROUP, 10, 3'b0, 62'h6, hl(4));  add_lk(hl(4), 5, 1'b0);
        add_ev(EV_FEND, 20, 3'b001, '0, '0);
        add_tk(TK_LOOKUP, 10, '0); add_tk(TK_MATE, 0, '0); add_tk(TK_LOOKUP, 10, '0); add_tk(TK_FEND, 0, 5'b001);
        add_tr(RK_TAXON, 10, 5); add_tr(RK_MATE, 1, 0); add_tr(RK_TAXON, 10, 5); add_tr(RK_END, 3, 0);
        t[0] = 5; c[0] = 20;
        set_vote(1, 1'b0, 20, 2, fp, t, c);
        n_directed++;

        // 4b. last_taxon is not reset at MATE (classify.cc:865): a REP right after the border repeats mate 1's taxon.
        //     The scanner never emits this stream (last_minimizer is reset per mate, so mate 2 starts with a GROUP or
        //     an AMBIG); it is the replay's rule, checked at the unit (rtl.md §9.4 mutant "last_taxon reset at MATE").
        new_frag("dir/rep_across_mate", DMAH, 1'b1, 0);
        add_ev(EV_GROUP, 0, 3'b0, 62'hc, hl(7));    add_lk(hl(7), 7, 1'b0);
        add_ev(EV_MATE, 4, 3'b0, '0, '0);
        add_ev(EV_REP, 4, 3'b0, '0, '0);
        add_ev(EV_FEND, 9, 3'b001, '0, '0);
        add_tk(TK_LOOKUP, 4, '0); add_tk(TK_MATE, 0, '0); add_tk(TK_REP, 5, '0); add_tk(TK_FEND, 0, 5'b001);
        add_tr(RK_TAXON, 4, 7); add_tr(RK_MATE, 1, 0); add_tr(RK_TAXON, 5, 7); add_tr(RK_END, 3, 0);
        t[0] = 7; c[0] = 9;
        set_vote(1, 1'b0, 9, 1, fp, t, c);
        n_directed++;

        // 5. SKIP groups merge into one ZERO; a miss (taxon 0) merges with the SKIP runs in TRACE
        new_frag("dir/miss_skip_merge", DMAH, 1'b1, 0);
        add_ev(EV_GROUP, 0, 3'b0, 62'h7, hs(2));
        add_ev(EV_GROUP, 2, 3'b0, 62'h8, hs(3));
        add_ev(EV_GROUP, 5, 3'b0, 62'h9, hl(5));   add_lk(hl(5), 0, 1'b0);
        add_ev(EV_GROUP, 6, 3'b0, 62'ha, hs(4));
        add_ev(EV_GROUP, 9, 3'b0, 62'hb, hl(6));   add_lk(hl(6), 3, 1'b0);
        add_ev(EV_FEND, 12, 3'b0, '0, '0);
        add_tk(TK_ZERO, 5, '0); add_tk(TK_LOOKUP, 1, '0); add_tk(TK_ZERO, 3, '0); add_tk(TK_LOOKUP, 3, '0);
        add_tk(TK_FEND, 0, '0);
        add_tr(RK_TAXON, 9, 0); add_tr(RK_TAXON, 3, 3); add_tr(RK_END, 2, 0);
        t[0] = 3; c[0] = 3;
        set_vote(1, 1'b0, 12, 1, f0, t, c);
        n_directed++;

        // 6. nine distinct taxa: overflow; the held key 100 keeps counting after it
        new_frag("dir/nine_taxa", DMAH, 1'b1, 0);
        for (int i = 0; i < 9; i++) begin
            add_ev(EV_GROUP, CNT_W'(i), 3'b0, {30'd0, 32'(16 + i)}, hl(16 + i));
            add_lk(hl(16 + i), TAXON_W'(100 + i), 1'b0);
            add_tk(TK_LOOKUP, 1, '0);
            add_tr(RK_TAXON, 1, TAXON_W'(100 + i));
        end
        add_ev(EV_GROUP, 9, 3'b0, 62'h30, hl(48));  add_lk(hl(48), 100, 1'b0);
        add_ev(EV_FEND, 12, 3'b0, '0, '0);
        add_tk(TK_LOOKUP, 3, '0); add_tk(TK_FEND, 0, '0);
        add_tr(RK_TAXON, 3, 100); add_tr(RK_END, 10, 0);
        for (int i = 0; i < T_MAX; i++) begin t[i] = TAXON_W'(100 + i); c[i] = 1; end
        c[0] = 4;
        set_vote(8, 1'b1, 12, 10, f0, t, c);
        n_directed++;

        // 8. flagged and empty fragments: MALFORMED, OVERSIZE (END 0, no lookup), the pair of empty mates (MATE only)
        new_frag("dir/flag_malformed", DMAH, 1'b1, 0);
        add_ev(EV_FEND, 0, 3'b100, '0, '0);
        add_tk(TK_FEND, 0, 5'b100);
        add_tr(RK_END, 0, 0);
        foreach (t[i]) begin t[i] = '0; c[i] = 0; end
        begin lane_flags_t lf; lf = '0; lf.malformed = 1'b1; set_vote(0, 1'b0, 0, 0, lf, t, c); end
        new_frag("dir/flag_oversize", DMAH, 1'b1, 0);
        add_ev(EV_FEND, 0, 3'b010, '0, '0);
        add_tk(TK_FEND, 0, 5'b010);
        add_tr(RK_END, 0, 0);
        begin lane_flags_t lf; lf = '0; lf.oversize = 1'b1; set_vote(0, 1'b0, 0, 0, lf, t, c); end
        new_frag("dir/empty_pair", DMAH, 1'b1, 0);
        add_ev(EV_MATE, 0, 3'b0, '0, '0);
        add_ev(EV_FEND, 0, 3'b001, '0, '0);
        add_tk(TK_MATE, 0, '0); add_tk(TK_FEND, 0, 5'b001);
        add_tr(RK_MATE, 1, 0); add_tr(RK_END, 1, 0);
        set_vote(0, 1'b0, 0, 0, fp, t, c);
        n_directed++;

        // 9. a result with overrun: the fragment's overrun flag, taxon as produced (0)
        new_frag("dir/overrun", DMAH, 1'b1, 0);
        add_ev(EV_GROUP, 0, 3'b0, 62'h40, hl(64));  add_lk(hl(64), 0, 1'b1);
        add_ev(EV_GROUP, 3, 3'b0, 62'h41, hl(65));  add_lk(hl(65), 9, 1'b0);
        add_ev(EV_FEND, 5, 3'b0, '0, '0);
        add_tk(TK_LOOKUP, 3, '0); add_tk(TK_LOOKUP, 2, '0); add_tk(TK_FEND, 0, '0);
        add_tr(RK_TAXON, 3, 0); add_tr(RK_TAXON, 2, 9); add_tr(RK_END, 2, 0);
        t[0] = 9; c[0] = 2;
        begin lane_flags_t lf; lf = '0; lf.overrun = 1'b1; set_vote(1, 1'b0, 5, 1, lf, t, c); end
        n_directed++;

        // 7. the tag ring full: 40 lookups, results held until TAGS are outstanding (own batch, mode 1)
        new_frag("dir/ring_full", DMAH, 1'b1, 1);
        for (int i = 0; i < 40; i++) begin
            add_ev(EV_GROUP, CNT_W'(i), 3'b0, {30'd0, 32'(256 + i)}, hl(256 + i));
            add_lk(hl(256 + i), TAXON_W'(i % 3 + 1), 1'b0);
            add_tk(TK_LOOKUP, 1, '0);
            add_tr(RK_TAXON, 1, TAXON_W'(i % 3 + 1));
        end
        add_ev(EV_FEND, 40, 3'b0, '0, '0);
        add_tk(TK_FEND, 0, '0);
        add_tr(RK_END, 40, 0);
        foreach (t[i]) begin t[i] = '0; c[i] = 0; end
        t[0] = 1; c[0] = 14; t[1] = 2; c[1] = 13; t[2] = 3; c[2] = 13;
        set_vote(3, 1'b0, 40, 40, f0, t, c);
        n_directed++;
    endtask

    // ------------------------------------------------------------------------------------------- run control
    localparam int CYC_MAX = 20_000_000;
    int  cyc;
    int  votes_got, tk_ptr, tr_ptr, n_issued, n_ret, outstanding, n_lk_tok;
    int  gap_pct, iss_pct, tr_pct, vq_pct;
    bit  hold, full_seen;
    int  hold_cnt;
    int  max_out;

    // the responder's pending results
    int               p_due [$];
    logic [TAG_W-1:0] p_tag [$];
    logic [TAXON_W-1:0] p_tax [$];
    logic             p_ovr [$];
    bit               tag_busy [TAGS];
    int               iss_frag, iss_in_frag;

    initial begin
        cyc = 0;
        forever begin
            @(negedge clk);
            cyc++;
            if (cyc > CYC_MAX) $fatal(1, "cycle budget %0d exhausted", CYC_MAX);
        end
    end

    // driver: batches of events
    initial begin
        string gen;
        string sets [6];
        int    want [6];
        bit    tren [6];
        int    ep, eend, nb, k, r, f_last;
        bit    holding;
        if (!$value$plusargs("gen=%s", gen)) $fatal(1, "missing +gen=<tb/gen dir>");
        sets = '{"synth", "edge", "layout", "paired", "real", "edge"};
        want = '{240, 70, 30, 62, 300, 70};
        tren = '{1'b1, 1'b1, 1'b1, 1'b1, 1'b1, 1'b0};
        n_cases = 0;
        n_directed = 0;
        for (int s = 0; s < 6; s++) begin
            load_set(gen, sets[s], tren[s], want[s]);
            if (s < 5) n_cases += want[s];
        end
        n_directed++;                                   // trace_off: the edge set again with TRACE_EN 0
        build_directed();
        $display("LOADED %0d fragments in %0d batches, %0d events, %0d lookups, %0d tokens, %0d trace records",
                 f_name.size(), b_mah.size(), e_kind.size(), l_hc.size(), x_tk_kind.size(), x_tr.size());

        rst_n = 1'b0; mah = '0; trace_en = 1'b0; in_valid = 2'b00; in_ev = '0;
        hold = 1'b0;
        gap_pct = 0; iss_pct = 100; tr_pct = 100; vq_pct = 100;
        repeat (5) @(negedge clk);
        rst_n = 1'b1;

        for (int b = 0; b < b_mah.size(); b++) begin
            // the DUT is idle once every earlier fragment's vote request was received
            k = 0;
            while (votes_got != b_f0[b]) begin
                @(negedge clk);
                k++;
                if (k > 2_000_000) $fatal(1, "batch %0d: %0d / %0d vote requests before the budget", b, votes_got, b_f0[b]);
            end
            @(negedge clk);
            mah      = b_mah[b];
            trace_en = b_tren[b];
            case (b % 4)
                0: begin gap_pct = 0;  iss_pct = 100; tr_pct = 100; vq_pct = 100; end
                1: begin gap_pct = 30; iss_pct = 70;  tr_pct = 60;  vq_pct = 50;  end
                2: begin gap_pct = 5;  iss_pct = 90;  tr_pct = 25;  vq_pct = 20;  end
                default: begin gap_pct = 60; iss_pct = 40; tr_pct = 90; vq_pct = 90; end
            endcase
            if (b_mode[b] == 1) begin
                hold = 1'b1;
                iss_pct = 100;
            end
            f_last = b_f0[b] + b_fn[b] - 1;
            ep   = f_ev0[b_f0[b]];
            eend = f_ev0[f_last] + f_evn[f_last];
            holding = 1'b0;
            nb = 0;
            k = 0;
            while (ep < eend) begin
                @(negedge clk);
                k++;
                if (k > 4_000_000) $fatal(1, "batch %0d: input stalled at event %0d", b, ep);
                if (!holding) begin
                    r = int'($urandom_range(99));
                    in_valid = 2'b00;
                    in_ev = '0;
                    if (r >= gap_pct) begin
                        nb = (eend - ep >= 2 && $urandom_range(2) != 0) ? 2 : 1;
                        for (int j = 0; j < nb; j++) begin
                            in_ev[j].ev.kind = ev_kind_e'(e_kind[ep + j]);
                            in_ev[j].ev.pos  = e_pos[ep + j];
                            in_ev[j].ev.mm   = e_mm[ep + j];
                            in_ev[j].ev.fl   = e_fl[ep + j];
                            in_ev[j].hc      = e_hc[ep + j];
                        end
                        if (nb == 2) in_valid = 2'b11;
                        else if ($urandom_range(1) != 0) in_valid = 2'b01;
                        else begin                       // one event in slot 1 alone
                            in_valid = 2'b10;
                            in_ev[1] = in_ev[0];
                            in_ev[0] = '0;
                        end
                    end
                end
                if (in_valid != 2'b00 && in_ready) begin
                    ep += nb;
                    holding = 1'b0;
                end else begin
                    holding = in_valid != 2'b00;
                end
            end
            @(negedge clk);
            in_valid = 2'b00;
            in_ev = '0;
        end

        k = 0;
        while (votes_got != f_name.size()) begin
            @(negedge clk);
            k++;
            if (k > 2_000_000) $fatal(1, "end: %0d / %0d vote requests before the budget", votes_got, f_name.size());
        end
        repeat (50) @(negedge clk);
        if (tk_ptr != x_tk_kind.size()) $fatal(1, "end: %0d / %0d tokens", tk_ptr, x_tk_kind.size());
        if (tr_ptr != x_tr.size()) $fatal(1, "end: %0d / %0d trace records", tr_ptr, x_tr.size());
        if (n_issued != l_hc.size() || n_ret != n_issued || outstanding != 0 || p_due.size() != 0)
            $fatal(1, "end: %0d / %0d issued, %0d returned, %0d outstanding", n_issued, l_hc.size(), n_ret, outstanding);
        foreach (l_used[i]) if (!l_used[i]) $fatal(1, "end: lookup %0d never issued", i);
        if (!full_seen) $fatal(1, "ring_full: %0d outstanding never reached", TAGS);
        if (iss_valid || tok_valid || tr_valid || vq_valid) $fatal(1, "end: the DUT is not idle");
        $display("PASS tb_km_replay %0d cases + %0d directed, %0d fragments, %0d tokens, %0d lookups (max %0d out), %0d trace records, %0d cycles",
                 n_cases, n_directed, f_name.size(), tk_ptr, n_issued, max_out, tr_ptr, cyc);
        $finish;
    end

    // responder: takes issues, checks the per-fragment multiset, returns results out of order after 1-300 cycles
    initial begin
        int nd, pick, fi, lo, hi_;
        bit found;
        votes_got = 0; tk_ptr = 0; tr_ptr = 0; n_issued = 0; n_ret = 0; outstanding = 0; n_lk_tok = 0;
        full_seen = 1'b0; hold_cnt = 0; max_out = 0;
        iss_frag = 0; iss_in_frag = 0;
        foreach (tag_busy[i]) tag_busy[i] = 1'b0;
        iss_ready = 1'b0; ret_valid = 1'b0; ret_tag = '0; ret_taxon = '0; ret_overrun = 1'b0;
        forever begin
            @(negedge clk);
            // issue side
            iss_ready = int'($urandom_range(99)) < iss_pct;
            if (rst_n && iss_valid && iss_ready) begin
                for (int g = 0; g < 1000000; g++) begin
                    if (iss_frag >= f_name.size() || iss_in_frag < f_lkn[iss_frag]) break;
                    iss_frag++;
                    iss_in_frag = 0;
                end
                if (iss_frag >= f_name.size()) $fatal(1, "issue %0d: hc %h beyond the last expected lookup", n_issued, iss_hc);
                fi = iss_frag;
                if (iss_tag != TAG_W'(n_issued)) $fatal(1, "%s: issue %0d with tag %0d (ring order)", f_name[fi], n_issued, iss_tag);
                if (tag_busy[iss_tag]) $fatal(1, "%s: tag %0d issued while outstanding", f_name[fi], iss_tag);
                lo = f_lk0[fi];
                hi_ = f_lk0[fi] + f_lkn[fi];
                found = 1'b0;
                for (int j = lo; j < hi_; j++)
                    if (!found && !l_used[j] && l_hc[j] == iss_hc) begin
                        found = 1'b1;
                        l_used[j] = 1'b1;
                        p_due.push_back(cyc + int'($urandom_range(300, 1)));
                        p_tag.push_back(iss_tag);
                        p_tax.push_back(l_tax[j]);
                        p_ovr.push_back(l_ovr[j]);
                    end
                if (!found) $fatal(1, "%s: issued hc %h is not in the fragment's lookup multiset", f_name[fi], iss_hc);
                tag_busy[iss_tag] = 1'b1;
                iss_in_frag++;
                n_issued++;
                outstanding++;
                if (outstanding > max_out) max_out = outstanding;
                if (outstanding > TAGS) $fatal(1, "%s: %0d lookups outstanding", f_name[fi], outstanding);
            end
            // ring_full: hold every result until TAGS are outstanding, then 64 more cycles
            if (hold) begin
                if (outstanding == TAGS) full_seen = 1'b1;
                if (full_seen) hold_cnt++;
                if (hold_cnt > 64) hold = 1'b0;
            end
            // result side: one per cycle, a random due one
            ret_valid = 1'b0;
            if (!hold) begin
                nd = 0;
                foreach (p_due[j]) if (p_due[j] <= cyc) nd++;
                if (nd > 0) begin
                    pick = int'($urandom_range(nd - 1));
                    for (int j = 0; j < p_due.size(); j++)
                        if (p_due[j] <= cyc) begin
                            if (pick == 0) begin
                                ret_valid   = 1'b1;
                                ret_tag     = p_tag[j];
                                ret_taxon   = p_tax[j];
                                ret_overrun = p_ovr[j];
                                tag_busy[p_tag[j]] = 1'b0;
                                p_due.delete(j);
                                p_tag.delete(j);
                                p_tax.delete(j);
                                p_ovr.delete(j);
                                n_ret++;
                                outstanding--;
                                break;
                            end
                            pick--;
                        end
                end
            end
        end
    end

    // token monitor (tokq -> replay)
    initial begin
        forever begin
            @(negedge clk);
            if (rst_n && tok_valid && tok_ready) begin
                if (tk_ptr >= x_tk_kind.size()) $fatal(1, "token %0d beyond the expected %0d", tk_ptr, x_tk_kind.size());
                if (3'(tok.kind) != x_tk_kind[tk_ptr] || tok.len != x_tk_len[tk_ptr])
                    $fatal(1, "%s: token %0d kind %0d len %0d, expected kind %0d len %0d", f_name[x_tk_frag[tk_ptr]],
                           tk_ptr, tok.kind, tok.len, x_tk_kind[tk_ptr], x_tk_len[tk_ptr]);
                if (tok.kind == TK_LOOKUP) begin
                    if (tok.aux != TOK_AUX_W'(n_lk_tok % TAGS))
                        $fatal(1, "%s: LOOKUP token %0d tag %0d, ring order %0d", f_name[x_tk_frag[tk_ptr]], tk_ptr,
                               tok.aux, n_lk_tok % TAGS);
                    n_lk_tok++;
                end else if (tok.aux != x_tk_aux[tk_ptr]) begin
                    $fatal(1, "%s: token %0d aux %b, expected %b", f_name[x_tk_frag[tk_ptr]], tk_ptr, tok.aux,
                           x_tk_aux[tk_ptr]);
                end
                tk_ptr++;
            end
        end
    end

    // trace monitor
    initial begin
        tr_ready = 1'b0;
        forever begin
            @(negedge clk);
            tr_ready = int'($urandom_range(99)) < tr_pct;
            if (rst_n && tr_valid) begin
                if (!trace_en) $fatal(1, "trace write with TRACE_EN 0: %h", tr_rec);
                if (tr_ready) begin
                    if (tr_ptr >= x_tr.size()) $fatal(1, "trace record %0d beyond the expected %0d: %h", tr_ptr, x_tr.size(), tr_rec);
                    if (tr_rec !== x_tr[tr_ptr])
                        $fatal(1, "%s: trace record %0d = %h, expected %h", f_name[x_tr_frag[tr_ptr]], tr_ptr, tr_rec,
                               x_tr[tr_ptr]);
                    tr_ptr++;
                end
            end
        end
    end

    // vote monitor
    initial begin
        vq_ready = 1'b0;
        forever begin
            @(negedge clk);
            vq_ready = int'($urandom_range(99)) < vq_pct;
            if (rst_n && vq_valid && vq_ready) begin
                if (votes_got >= f_name.size()) $fatal(1, "vote request %0d beyond the expected", votes_got);
                if (vq !== f_vote[votes_got])
                    $fatal(1, "%s: vote request\n  got      %h\n  expected %h", f_name[votes_got], vq, f_vote[votes_got]);
                votes_got++;
            end
        end
    end

endmodule

`default_nettype wire
