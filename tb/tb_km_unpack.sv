// SPDX-License-Identifier: Apache-2.0
// tb_km_unpack (kmer Gate 1 Task 6): km_unpack -> km_dispatch -> km_lbuf x NL, the order FIFO and FRAMING_ERR.
// Spec: docs/rtl.md §2.5 (input stream, tlast vs N_FRAGS), §6.5 (flags), §2.2 (the lbuf -> scan beat).
//
// Inputs from ref/gen_unpack_tests.py (tb/gen/unpack/, +gen=<dir>): beats.txt (every beat of the run, the batches back
// to back), batches.txt (per batch N_FRAGS, the beat count consumed when it is over, FRAMING_ERR expected, GO timing),
// frags.txt (per fragment the expected descriptor and the FNV-1a 64 hash and length of the symbol stream its lane must
// deliver). The committed cases (vecfmt.parse_fragment) are streamed once per beat alignment; the directed batches
// cover docs/rtl.md §9.2's list.
//
// The AXIS driver runs through beats.txt from cycle 0 with random tvalid gaps, whether or not a batch is running: the
// DUT must take exactly the batch's beats (and a late tlast's drain) and nothing before GO. Every lane's ready and the
// order FIFO's ready are random (phases from always-ready to stalled, so lane buffers fill). Per beat: nvalid <= 4,
// symbols 0-4, sym[i] = 0 for i >= nvalid, a mate beat has nvalid 0, a beat with nvalid < 4 that is not the last is
// followed by a mate beat (greedy), desc constant over a fragment, a fragment with nothing to scan is one beat
// nvalid 0 frag_end 1. Per batch: the order FIFO lists one lane per fragment; walking it, each lane's k-th fragment is
// the next fragment in batch order sent to that lane, and its descriptor, length and hash must equal the reference;
// km_dispatch's fragment pulses and flags count the batch; FRAMING_ERR as expected; s_tready consumed exactly the
// batch's beats. Drive and sample at negedge only (the lab's working rules).

`default_nettype none

module tb_km_unpack;
    import km_pkg::*;

    localparam int NLANE = NL;

    logic clk = 1'b0;
    initial forever #2 clk = ~clk;

    // ------------------------------------------------------------------------------------------------ DUT
    logic                rst_n, go;
    logic [31:0]         n_frags;
    logic [AXIS_W-1:0]   s_tdata;
    logic [AXIS_KW-1:0]  s_tkeep;
    logic                s_tlast, s_tvalid, s_tready;
    logic                u_valid, u_ready;
    unpack_word_t        u_word;
    logic                busy, drain, framing_err;

    logic [NLANE-1:0]    lb_we, lb_cv, lb_rel_word, lb_rel_desc;
    logic [AXIS_W-1:0]   lb_wdata;
    logic [1:0]          lb_wfirst, lb_wlast;
    logic                lb_wstart;
    frag_desc_t          lb_cdesc;
    logic                ord_valid, ord_ready;
    logic [LANE_W-1:0]   ord_lane;
    logic                fd_valid;
    frag_flags_t         fd_fl;

    logic [NLANE-1:0]    lv, lr;
    sym_beat_t           lbeat [NLANE];

    km_unpack u_unpack (
        .clk, .rst_n, .go, .n_frags,
        .s_tdata, .s_tkeep, .s_tlast, .s_tvalid, .s_tready,
        .o_valid(u_valid), .o_ready(u_ready), .o_word(u_word),
        .busy, .drain, .framing_err);

    km_dispatch #(.NLANE(NLANE)) u_dispatch (
        .clk, .rst_n,
        .in_valid(u_valid), .in_ready(u_ready), .in_word(u_word),
        .lb_we, .lb_wdata, .lb_wfirst, .lb_wlast, .lb_wstart, .lb_cv, .lb_cdesc, .lb_rel_word, .lb_rel_desc,
        .ord_valid, .ord_ready, .ord_lane,
        .fd_valid, .fd_fl);

    for (genvar i = 0; i < NLANE; i++) begin : g_lane
        km_lbuf u_lbuf (
            .clk, .rst_n,
            .wr_en(lb_we[i]), .wr_data(lb_wdata), .wr_first(lb_wfirst), .wr_last(lb_wlast), .wr_start(lb_wstart),
            .cm_valid(lb_cv[i]), .cm_desc(lb_cdesc),
            .rel_word(lb_rel_word[i]), .rel_desc(lb_rel_desc[i]),
            .o_valid(lv[i]), .o_ready(lr[i]), .o_beat(lbeat[i]));
    end

    // ------------------------------------------------------------------------------------------------ inputs
    logic [AXIS_W-1:0] bdata [];
    bit                blast [];
    int                nbeats, nbatch, nfrag;
    string             b_name [];
    int                b_nf [], b_end [], b_fe [], b_goe [], b_gom [], b_align [], b_kind [], b_f0 [];
    int                b_hl [], b_ho [];
    int                f_batch [], f_cls [], f_n [], f_mal [], f_ovs [], f_pr [], f_len [];
    longint unsigned   f_hash [];
    string             f_id [];

    function automatic logic [31:0] xs32(input logic [31:0] x);
        logic [31:0] y;
        y = x ^ (x << 13);
        y = y ^ (y >> 17);
        return y ^ (y << 5);
    endfunction

    task automatic load_inputs(input string dir);
        int fd, r, k, t;
        string s;
        fd = $fopen({dir, "/beats.txt"}, "r");
        if (fd == 0) $fatal(1, "cannot open %s/beats.txt (run make -C tb gen_unpack)", dir);
        r = $fscanf(fd, "%d\n", nbeats);
        if (r != 1 || nbeats < 1) $fatal(1, "beats.txt: bad count line");
        bdata = new[nbeats];
        blast = new[nbeats];
        for (k = 0; k < nbeats; k++) begin
            r = $fscanf(fd, "%h %d\n", bdata[k], t);
            if (r != 2) $fatal(1, "beats.txt: row %0d unreadable (%0d of %0d)", k, k, nbeats);
            blast[k] = t[0];
        end
        r = $fscanf(fd, "%s", s);
        if (r == 1) $fatal(1, "beats.txt: more rows than its count %0d (next: %s)", nbeats, s);
        $fclose(fd);

        fd = $fopen({dir, "/batches.txt"}, "r");
        if (fd == 0) $fatal(1, "cannot open %s/batches.txt", dir);
        r = $fscanf(fd, "%d\n", nbatch);
        if (r != 1 || nbatch < 1) $fatal(1, "batches.txt: bad count line");
        b_name = new[nbatch]; b_nf = new[nbatch]; b_end = new[nbatch]; b_fe = new[nbatch]; b_goe = new[nbatch];
        b_gom = new[nbatch]; b_align = new[nbatch]; b_kind = new[nbatch]; b_f0 = new[nbatch];
        b_hl = new[nbatch]; b_ho = new[nbatch];
        for (k = 0; k < nbatch; k++) begin
            r = $fscanf(fd, "%s %d %d %d %d %d %d %d %d %d\n", b_name[k], b_nf[k], b_end[k], b_fe[k], b_goe[k],
                        b_gom[k], b_align[k], b_kind[k], b_hl[k], b_ho[k]);
            if (r != 10) $fatal(1, "batches.txt: row %0d unreadable", k);
        end
        r = $fscanf(fd, "%s", s);
        if (r == 1) $fatal(1, "batches.txt: more rows than its count %0d (next: %s)", nbatch, s);
        $fclose(fd);

        fd = $fopen({dir, "/frags.txt"}, "r");
        if (fd == 0) $fatal(1, "cannot open %s/frags.txt", dir);
        r = $fscanf(fd, "%d\n", nfrag);
        if (r != 1 || nfrag < 1) $fatal(1, "frags.txt: bad count line");
        f_batch = new[nfrag]; f_cls = new[nfrag]; f_n = new[nfrag]; f_mal = new[nfrag]; f_ovs = new[nfrag];
        f_pr = new[nfrag]; f_len = new[nfrag]; f_hash = new[nfrag]; f_id = new[nfrag];
        for (k = 0; k < nfrag; k++) begin
            r = $fscanf(fd, "%d %d %d %d %d %d %d %h %s\n", f_batch[k], f_cls[k], f_n[k], f_mal[k], f_ovs[k],
                        f_pr[k], f_len[k], f_hash[k], f_id[k]);
            if (r != 9) $fatal(1, "frags.txt: row %0d unreadable", k);
        end
        r = $fscanf(fd, "%s", s);
        if (r == 1) $fatal(1, "frags.txt: more rows than its count %0d (next: %s)", nfrag, s);
        $fclose(fd);

        // cross-check the three files
        t = 0;
        for (k = 0; k < nbatch; k++) begin
            b_f0[k] = t;
            for (int j = t; j < t + b_nf[k]; j++)
                if (j >= nfrag || f_batch[j] != k) $fatal(1, "frags.txt: fragment %0d is not in batch %0d", j, k);
            t += b_nf[k];
            if (k > 0 && b_end[k] < b_end[k-1]) $fatal(1, "batches.txt: beat_end decreases at %0d", k);
        end
        if (t != nfrag) $fatal(1, "batches.txt counts %0d fragments, frags.txt holds %0d", t, nfrag);
        if (b_end[nbatch-1] != nbeats) $fatal(1, "batches.txt ends at beat %0d, beats.txt holds %0d", b_end[nbatch-1], nbeats);
    endtask

    // ------------------------------------------------------------------------------------------------ AXIS driver
    int     bidx;            // next beat to present
    longint consumed;        // beats taken
    logic   tb_fire;         // the beat driven now is taken at the coming posedge
    longint cyc;

    initial begin
        logic [31:0] rng;
        int pv;
        rng = 32'h6a09e667; pv = 100; bidx = 0; consumed = 0; tb_fire = 1'b0; cyc = 0;
        s_tvalid = 1'b0; s_tdata = '0; s_tlast = 1'b0; s_tkeep = '1;
        forever begin
            @(negedge clk);
            cyc++;
            if (tb_fire) begin bidx++; consumed++; end
            if (cyc % 500 == 0) begin
                rng = xs32(rng);
                case (rng % 5)
                    0, 1:    pv = 100;
                    2:       pv = 90;
                    3:       pv = 50;
                    default: pv = 20;
                endcase
            end
            rng = xs32(rng);
            s_tvalid = (bidx < nbeats) && ((rng % 100) < pv);
            s_tdata  = (bidx < nbeats) ? bdata[bidx] : '0;
            s_tlast  = (bidx < nbeats) ? blast[bidx] : 1'b0;
            rng = xs32(rng);
            s_tkeep  = rng;      // not checked by the DUT (docs/rtl.md §2.5)
            tb_fire  = s_tvalid && s_tready;
        end
    end

    // ------------------------------------------------------------------------------------------------ lane monitors
    // Written by the monitor process only, cumulative over the run (the control process reads them against the
    // values it noted at its batch's GO): results keyed lane * 65536 + (index of the fragment in that lane)
    longint unsigned  r_hash [int];
    int               r_len  [int];
    frag_desc_t       r_desc [int];
    int               lane_seq [NLANE];
    longint unsigned  cur_hash [NLANE];
    int               cur_len  [NLANE];
    int               cur_beats [NLANE];
    frag_desc_t       cur_desc [NLANE];
    bit               need_mate [NLANE];
    int               delivered;          // fragments completed
    longint           lane_beats;
    logic [NLANE-1:0] lanes_used;
    int               ord_q [$];          // every lane id the order FIFO gave, in order
    int               fd_cnt, fd_mal, fd_ovs, fd_pr;
    // coverage: a fragment waiting for lane room, input back-pressure inside a batch, mate beats, empty beats
    longint           cov_dwait, cov_room, cov_in_bp, cov_mate, cov_empty, cov_dfull, cov_ofull;
    // every lane's ready / the order FIFO's ready is held 0 while cyc < these (written by the control process only:
    // a variable written by two processes was seen stale under Verilator 5.020 --timing)
    longint           hold_l_end, hold_o_end;

    function automatic bit noscan(input frag_desc_t d);
        return d.fl.malformed || d.fl.oversize || d.n == '0;
    endfunction

    initial begin
        logic [31:0] rng;
        int          pr [NLANE];
        int          po, ph;
        int          key;
        sym_beat_t   b;
        rng = 32'hbb67ae85; po = 100;
        for (int l = 0; l < NLANE; l++) begin
            pr[l] = 100; lane_seq[l] = 0; cur_len[l] = 0; cur_beats[l] = 0; cur_hash[l] = 64'hcbf29ce484222325;
            need_mate[l] = 1'b0; cur_desc[l] = '0;
        end
        lr = '0; ord_ready = 1'b0; delivered = 0; lane_beats = 0; lanes_used = '0;
        fd_cnt = 0; fd_mal = 0; fd_ovs = 0; fd_pr = 0;
        cov_dwait = 0; cov_room = 0; cov_in_bp = 0; cov_dfull = 0; cov_ofull = 0; cov_mate = 0; cov_empty = 0;
        forever begin
            @(negedge clk);
            if (u_valid && u_word.frag_start && !u_ready) cov_dwait++;
            // (white box, coverage only) ... and not for the one-cycle spacing of starts or the order FIFO: no room
            if (u_valid && u_word.frag_start && !u_ready && !u_dispatch.started_r && u_dispatch.ord_in_ready
                && u_dispatch.best_ok_r) cov_room++;
            if (u_valid && u_word.frag_start && !u_ready && !u_dispatch.best_ok_r) cov_dfull++;
            if (u_valid && u_word.frag_start && !u_ready && !u_dispatch.ord_in_ready) cov_ofull++;
            if (busy && s_tvalid && !s_tready) cov_in_bp++;
            // km_dispatch's per-fragment pulse (registered: visible for this cycle)
            if (fd_valid) begin
                fd_cnt++;
                if (fd_fl.malformed) fd_mal++;
                if (fd_fl.oversize) fd_ovs++;
                if (fd_fl.paired) fd_pr++;
            end
            // random ready phases: per lane every ~1,000 cycles; 0 = stalled (fills the lane buffers)
            for (int l = 0; l < NLANE; l++) begin
                rng = xs32(rng);
                if (rng[9:0] == 10'd0) begin
                    rng = xs32(rng);
                    case (rng % 6)
                        0, 1:    pr[l] = 100;
                        2:       pr[l] = 70;
                        3:       pr[l] = 30;
                        4:       pr[l] = 5;
                        default: pr[l] = 0;
                    endcase
                end
                rng = xs32(rng);
                lr[l] = (rng % 100) < pr[l] && cyc >= hold_l_end;
            end
            rng = xs32(rng);
            if (rng[10:0] == 11'd0) begin
                rng = xs32(rng);
                ph = rng % 4;
                po = (ph == 0) ? 0 : (ph == 1) ? 30 : 100;
            end
            rng = xs32(rng);
            ord_ready = (rng % 100) < po && cyc >= hold_o_end;
            if (ord_valid && ord_ready) ord_q.push_back(int'(ord_lane));

            for (int l = 0; l < NLANE; l++) begin
                // full rate: once a fragment's first beat is out, the lane never lacks the next beat
                if (!lv[l] && cur_beats[l] != 0)
                    $fatal(1, "lane %0d: o_valid 0 inside a fragment (after %0d beats)", l, cur_beats[l]);
                if (!(lv[l] && lr[l])) continue;
                b = lbeat[l];
                lane_beats++;
                if (cur_beats[l] == 0) cur_desc[l] = b.desc;
                else if (b.desc !== cur_desc[l])
                    $fatal(1, "lane %0d: desc changed inside a fragment (%h -> %h)", l, cur_desc[l], b.desc);
                if (b.nvalid > 3'd4) $fatal(1, "lane %0d: nvalid %0d", l, b.nvalid);
                if (b.mate_bdry && b.nvalid != 3'd0) $fatal(1, "lane %0d: mate beat with nvalid %0d", l, b.nvalid);
                if (need_mate[l] && !b.mate_bdry)
                    $fatal(1, "lane %0d: a short beat (not the last) was not followed by a mate beat", l);
                need_mate[l] = !b.mate_bdry && !b.frag_end && b.nvalid != 3'd4;
                if (!b.mate_bdry && b.nvalid == 3'd0) begin
                    if (!(b.frag_end && cur_beats[l] == 0 && noscan(b.desc)))
                        $fatal(1, "lane %0d: empty beat (frag_end %b, beat %0d of the fragment, desc %h)", l,
                               b.frag_end, cur_beats[l], b.desc);
                end else if (noscan(b.desc))
                    $fatal(1, "lane %0d: symbols delivered for a fragment with nothing to scan (desc %h)", l, b.desc);
                for (int i = 0; i < W; i++) begin
                    if (i < int'(b.nvalid)) begin
                        if (b.sym[i] > 4'd4) $fatal(1, "lane %0d: symbol %0d at position %0d", l, b.sym[i], i);
                        cur_hash[l] = (cur_hash[l] ^ 64'(b.sym[i])) * 64'h100000001b3;
                        cur_len[l]++;
                    end else if (b.sym[i] != 4'd0)
                        $fatal(1, "lane %0d: sym[%0d] = %0d beyond nvalid %0d", l, i, b.sym[i], b.nvalid);
                end
                if (b.mate_bdry) cov_mate++;
                if (!b.mate_bdry && b.nvalid == 3'd0) cov_empty++;
                if (b.mate_bdry) begin
                    cur_hash[l] = (cur_hash[l] ^ 64'd5) * 64'h100000001b3;
                    cur_len[l]++;
                end
                cur_beats[l]++;
                if (b.frag_end) begin
                    key = l * 65536 + lane_seq[l];
                    r_hash[key] = cur_hash[l];
                    r_len[key]  = cur_len[l];
                    r_desc[key] = cur_desc[l];
                    lane_seq[l]++;
                    delivered++;
                    lanes_used[l] = 1'b1;
                    cur_hash[l] = 64'hcbf29ce484222325; cur_len[l] = 0; cur_beats[l] = 0;
                end
            end
        end
    end

    // ------------------------------------------------------------------------------------------------ control
    task automatic wait_cycles(input int n);
        repeat (n) @(negedge clk);
    endtask

    // the control process's marks at the GO of the first batch of a check group (a go_early batch and the batch after
    // it are one group: the next GO comes while the first one's drain is running, so both are checked together)
    int               base_del, base_ord, base_fd, base_mal, base_ovs, base_pr;
    int               base_seq [NLANE];

    function automatic int group_frags(input int b0, input int b1);
        int t;
        t = 0;
        for (int b = b0; b <= b1; b++) t += b_nf[b];
        return t;
    endfunction

    // batches b0 .. b1 (consecutive fragments b_f0[b0] ..): walk the order FIFO entries noted since the group's GO; each
    // lane's next delivered fragment must be the expected one
    task automatic check_group(input int b0, input int b1);
        int seen [NLANE];
        int key, l, f, tot, nf;
        frag_desc_t e;
        nf = group_frags(b0, b1);
        if (ord_q.size() - base_ord != nf)
            $fatal(1, "batch %s: order FIFO listed %0d lanes for %0d fragments", b_name[b1], ord_q.size() - base_ord, nf);
        for (l = 0; l < NLANE; l++) seen[l] = base_seq[l];
        for (int k = 0; k < nf; k++) begin
            f = b_f0[b0] + k;
            l = ord_q[base_ord + k];
            if (l >= NLANE) $fatal(1, "batch %s fragment %0d: order FIFO lane %0d", b_name[f_batch[f]], k, l);
            key = l * 65536 + seen[l];
            seen[l]++;
            if (r_len.exists(key) == 0)
                $fatal(1, "batch %s fragment %0d (%s): lane %0d delivered no fragment #%0d", b_name[f_batch[f]], k,
                       f_id[f], l, seen[l] - 1);
            e.n = 24'(f_n[f]);
            e.fl.malformed = f_mal[f][0];
            e.fl.oversize = f_ovs[f][0];
            e.fl.paired = f_pr[f][0];
            if (r_desc[key] !== e)
                $fatal(1, "batch %s fragment %0d (%s) lane %0d: desc n %0d mal %b ovs %b paired %b, expected n %0d mal %b ovs %b paired %b",
                       b_name[f_batch[f]], k, f_id[f], l, r_desc[key].n, r_desc[key].fl.malformed,
                       r_desc[key].fl.oversize, r_desc[key].fl.paired, e.n, e.fl.malformed, e.fl.oversize, e.fl.paired);
            if (r_len[key] != f_len[f] || r_hash[key] != f_hash[f])
                $fatal(1, "batch %s fragment %0d (%s) lane %0d: %0d symbols hash %h, expected %0d hash %h",
                       b_name[f_batch[f]], k, f_id[f], l, r_len[key], r_hash[key], f_len[f], f_hash[f]);
        end
        tot = 0;
        for (l = 0; l < NLANE; l++) begin
            if (seen[l] != lane_seq[l])
                $fatal(1, "batch %s: lane %0d delivered %0d fragments, the order FIFO sent it %0d", b_name[b1], l,
                       lane_seq[l] - base_seq[l], seen[l] - base_seq[l]);
            tot += seen[l] - base_seq[l];
        end
        if (tot != nf) $fatal(1, "batch %s: %0d fragments checked of %0d", b_name[b1], tot, nf);
    endtask

    initial begin
        string dir;
        int    exp_cases, exp_dir, n_cases, n_dir, n_goe, n_go_drain, n_overlap, k, fm, fo, fp, nf, g0;
        if (!$value$plusargs("gen=%s", dir)) dir = "gen/unpack";
        if (!$value$plusargs("exp_cases=%d", exp_cases)) exp_cases = 702;
        if (!$value$plusargs("exp_directed=%d", exp_dir)) exp_dir = -1;
        load_inputs(dir);
        n_cases = 0; n_dir = 0; n_goe = 0; n_go_drain = 0; n_overlap = 0;
        for (int f = 0; f < nfrag; f++) begin
            if (f_cls[f] == 0 && b_align[f_batch[f]] == 0) n_cases++;
            if (f_cls[f] == 1) n_dir++;
        end
        for (int b = 0; b < nbatch; b++) begin
            if (b_goe[b] != 0) n_goe++;
            if (b_goe[b] != 0 && (b + 1 >= nbatch || b_fe[b] == 0 || b_gom[b] != 0 || b_nf[b] == 0))
                $fatal(1, "batches.txt: go_early batch %s must be a late-tlast batch with fragments, not the last", b_name[b]);
        end
        if (n_cases != exp_cases) $fatal(1, "read %0d committed cases, expected %0d", n_cases, exp_cases);
        if (n_dir != exp_dir) $fatal(1, "read %0d directed fragments, expected %0d (+exp_directed)", n_dir, exp_dir);
        if (n_goe == 0) $fatal(1, "batches.txt: no batch issues its successor's GO during the drain");
        $display("tb_km_unpack: %0d beats, %0d batches, %0d fragments (%0d cases, %0d directed) from %s", nbeats, nbatch,
                 nfrag, n_cases, n_dir, dir);

        rst_n = 1'b0; go = 1'b0; n_frags = '0; hold_l_end = 0; hold_o_end = 0;
        wait_cycles(8);
        rst_n = 1'b1;
        wait_cycles(20);
        if (consumed != 0) $fatal(1, "%0d beats taken before the first GO", consumed);

        g0 = 0;
        for (int bi = 0; bi < nbatch; bi++) begin
            if (bi == g0) begin
                // the first batch of a check group: note where the monitor's records stand
                base_del = delivered; base_ord = ord_q.size();
                base_fd = fd_cnt; base_mal = fd_mal; base_ovs = fd_ovs; base_pr = fd_pr;
                for (int l = 0; l < NLANE; l++) base_seq[l] = lane_seq[l];
            end
            n_frags = 32'(b_nf[bi]);
            hold_l_end = cyc + longint'(b_hl[bi]); hold_o_end = cyc + longint'(b_ho[bi]);
            go = 1'b1;
            @(negedge clk);
            go = 1'b0;
            if (bi > 0 && b_goe[bi-1] != 0) begin
                // this GO came during the previous batch's drain: it must have been taken and cleared FRAMING_ERR
                if (busy !== 1'b1 || framing_err !== 1'b0)
                    $fatal(1, "batch %s: GO during the drain not taken (busy %b, FRAMING_ERR %b)", b_name[bi], busy,
                           framing_err);
                if (drain) n_overlap++;      // the new batch is armed while the old drain still runs
            end
            if (b_goe[bi] != 0) begin
                // late tlast: the next GO as soon as busy falls, while the drain still runs
                k = 0;
                while (busy) begin
                    @(negedge clk);
                    k++;
                    if (k > 5000000) $fatal(1, "batch %s: busy does not fall", b_name[bi]);
                end
                if (drain !== 1'b1) $fatal(1, "batch %s: busy fell with drain %b: the next GO is not during the drain",
                                           b_name[bi], drain);
                if (framing_err !== 1'b1) $fatal(1, "batch %s: FRAMING_ERR %b at the end, expected 1", b_name[bi],
                                                 framing_err);
                n_go_drain++;
                $display("batch %-18s parsed; next GO during the drain, cycle %0d", b_name[bi], cyc);
                continue;
            end
            nf = group_frags(g0, bi);
            k = 0;
            while (delivered - base_del < nf || ord_q.size() - base_ord < nf) begin
                @(negedge clk);
                k++;
                if (b_gom[bi] != 0 && k == 40) begin go = 1'b1; @(negedge clk); go = 1'b0; end   // ignored
                if (k > 5000000)
                    $fatal(1, "batch %s: timeout, %0d of %0d fragments delivered, %0d order entries, %0d beats taken",
                           b_name[bi], delivered - base_del, nf, ord_q.size() - base_ord, consumed);
            end
            if (b_nf[bi] == 0) wait_cycles(64);
            wait_cycles(2);      // the order and fragment pulses of the last fragment
            if (framing_err !== b_fe[bi][0])
                $fatal(1, "batch %s: FRAMING_ERR %b, expected %0d", b_name[bi], framing_err, b_fe[bi]);
            if (busy !== 1'b0) $fatal(1, "batch %s: busy after the last fragment", b_name[bi]);
            check_group(g0, bi);
            // (white box) km_dispatch's accounting is back to empty once every fragment is out
            for (int l = 0; l < NLANE; l++)
                if (u_dispatch.occ[l] != '0 || u_dispatch.dq[l] != '0)
                    $fatal(1, "batch %s: lane %0d left with occ %0d dq %0d", b_name[bi], l, u_dispatch.occ[l],
                           u_dispatch.dq[l]);
            fm = 0; fo = 0; fp = 0;
            for (int j = b_f0[g0]; j < b_f0[g0] + nf; j++) begin fm += f_mal[j]; fo += f_ovs[j]; fp += f_pr[j]; end
            if (fd_cnt - base_fd != nf || fd_mal - base_mal != fm || fd_ovs - base_ovs != fo || fd_pr - base_pr != fp)
                $fatal(1, "batch %s: dispatch pulses %0d (mal %0d ovs %0d paired %0d), expected %0d (%0d %0d %0d)",
                       b_name[bi], fd_cnt - base_fd, fd_mal - base_mal, fd_ovs - base_ovs, fd_pr - base_pr, nf,
                       fm, fo, fp);
            k = 0;
            while (drain) begin
                @(negedge clk);
                k++;
                if (k > 100000) $fatal(1, "batch %s: drain does not end", b_name[bi]);
            end
            wait_cycles(24);
            if (consumed != longint'(b_end[bi]))
                $fatal(1, "batch %s: %0d beats taken, expected %0d", b_name[bi], consumed, b_end[bi]);
            if (framing_err !== b_fe[bi][0]) $fatal(1, "batch %s: FRAMING_ERR changed while idle", b_name[bi]);
            if (delivered - base_del != nf || lv != '0) $fatal(1, "batch %s: lane output after the batch", b_name[bi]);
            for (int b = g0; b <= bi; b++)
                $display("batch %-18s %4d fragments ok, %6d beats taken, FRAMING_ERR %b, cycle %0d", b_name[b], b_nf[b],
                         b == bi ? consumed : longint'(b_end[b]), b_fe[b][0], cyc);
            g0 = bi + 1;
        end
        if (n_go_drain != n_goe) $fatal(1, "%0d GOs during a drain, expected %0d", n_go_drain, n_goe);
        if (n_overlap == 0) $fatal(1, "no GO left busy and drain both 1 (the drain outlasted no GO)");
        if (lanes_used != '1) $fatal(1, "not every lane received a fragment: %b", lanes_used);
        $display("coverage: %0d cycles a fragment waited (no lane with room %0d, no descriptor slot %0d, order FIFO full %0d), %0d cycles of input back-pressure in a batch, %0d mate beats, %0d empty-fragment beats, %0d GOs during a drain (%0d with busy and drain both 1 after it)",
                 cov_dwait, cov_room, cov_dfull, cov_ofull, cov_in_bp, cov_mate, cov_empty, n_go_drain, n_overlap);
        if (cov_room == 0 || cov_dfull == 0 || cov_ofull == 0 || cov_in_bp == 0 || cov_mate == 0 || cov_empty == 0)
            $fatal(1, "coverage: a case was not exercised");
        $display("PASS tb_km_unpack %0d cases + %0d directed (x4 alignments; %0d fragments, %0d batches, %0d beats, %0d lane beats, %0d GOs during a drain, %0d cycles)",
                 n_cases, n_dir, nfrag, nbatch, nbeats, lane_beats, n_go_drain, cyc);
        $finish;
    end
endmodule

`default_nettype wire
