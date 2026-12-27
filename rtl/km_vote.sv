// SPDX-License-Identifier: Apache-2.0
// km_vote: the LCA vote of one fragment's bounded tally, giving CALL bits [127:32]. Spec: docs/rtl.md §7 (§7.1
// order and fast paths, §7.2 scores by ancestor walks, §7.3 max and binary-search LCA of ties, §7.4 cycles);
// contract arch.md §7 (ResolveTree at confidence 0, hit-group rule, T_MAX escalation) and §10.2 (CALL fields and flags);
// rulings G1-2 (OVERSIZE), G1-3 (NODE_BITS, TAXON_ERR, DEPTH_ERR), G1-9 (MIN_HIT_GROUPS), T1-c (TAXON_ERR before D = 1).
//
// Order of decisions (rtl.md §7.1):
//   1. MALFORMED / OVERSIZE: taxon, kmer_count, hit_groups 0, flags = that flag only (no PAIRED, no PROBE_OVERRUN).
//   2. a tally key (entries 0 .. D-1, full 32 bits) >= node_count: sticky taxon_err, ESCALATE (D = 1 included).
//   3. overflow (a ninth distinct taxon): ESCALATE.
//   4. D = 0: call 0. D = 1: call = that key. (2 cycles, accept to accept.)
//   5. D >= 2: one walk per key, key -> parent -> ... -> 0 through the parent RAM read port (latency P); at each node
//      the walk adds the count of the key equal to it (keys are distinct), so score_i = sum of counts over the keys on
//      key i's root path = Kraken's IsAAncestorOfB score (parents are lower-numbered, arch.md §2.3). A walk not at 0
//      after MAX_DEPTH + 1 = 32 nodes (too deep, or a cycle) sets sticky depth_err and ESCALATEs; in-flight reads are
//      dropped (their delay-line valid bits are cleared), so nothing hangs and nothing leaks into the next request.
//      Walks are interleaved: a returning walk re-issues at once (bypass), a waiting walk takes any free slot.
//   6. tie mask = keys whose score is the maximum (S_MAX, pairwise compares); S_TIE registers the first tied walk,
//      whether it is alone and the shortest tied path; one -> its key; several -> the deepest node common to their
//      root-aligned paths (per-walk path LUTRAMs), by binary search on the depth (2 cycles per step: read and compare,
//      then update the bounds), = Kraken's LCA fold over the ties.
//   Cycles (accept to accept): 2 for MALFORMED / OVERSIZE / TAXON_ERR / overflow / D <= 1; for D >= 2,
//      2 + walks (about max(sum(depth_i + 1), P * max(depth_i + 1)) + P) + 3 + 2 per search step (ties only).
//   7. ESCALATE: taxon 0, CLASSIFIED 0, counts as given. Else the hit-group rule: call 0 if hit_groups < min_hit_groups.
//      CLASSIFIED = call != 0; PAIRED and PROBE_OVERRUN pass through.
// Valid/ready: in_ready = idle; one request at a time; the response is held in an output register (out_valid until
// out_ready). The caller must only offer a request whose lane's call FIFO has room (rtl.md §6.4 rule (a)).
// Taxonomies outside the contract (a forest, i.e. tied paths with different roots) give a defined but unspecified call.
`default_nettype none

module km_vote
    import km_pkg::*;
#(
    parameter int P = 4                      // parent-RAM read latency (km_parent_ram's P, which needs >= 4); >= 2 here
) (
    input  wire                     clk,
    input  wire                     rst_n,
    // request (km_replay)
    input  wire                     in_valid,
    output logic                    in_ready,
    input  wire vote_req_t          in_req,
    input  wire  [LANE_W-1:0]       in_lane,
    // response (the lane's call FIFO): CALL bits [127:32]
    output logic                    out_valid,
    input  wire                     out_ready,
    output call_body_t              out_call,
    output logic [LANE_W-1:0]       out_lane,
    // configuration (static while BUSY; node_count is registered here, nc_q, one cycle late: Gate 2 carry I1)
    input  wire  [CNT_W-1:0]        min_hit_groups,
    input  wire  [NODE_BITS:0]      node_count,
    // sticky errors, cleared by err_clr (GO); a set in the same cycle wins
    input  wire                     err_clr,
    output logic                    taxon_err,
    output logic                    depth_err,
    // parent-RAM read port (km_parent_ram, latency P)
    output logic                    pr_en,
    output logic [NODE_BITS-1:0]    pr_addr,
    input  wire  [NODE_BITS-1:0]    pr_data
);
    localparam int PL    = MAX_DEPTH + 1;            // nodes per path: 32
    localparam int LEN_W = $clog2(PL + 1);           // 0 .. 32
    localparam int DQ_W  = $clog2(PL);               // depth 0 .. 31
    localparam int ID_W  = $clog2(T_MAX);            // walk index
    localparam int SC_W  = CNT_W + ID_W;             // a sum of up to 8 counts

    if (T_MAX != 8) begin : g_bad_tmax
        $error("km_vote: the min tree is written for T_MAX = 8");
    end

    if (P < 2) begin : g_bad_p
        $error("km_vote: P must be >= 2");
    end

    typedef enum logic [3:0] {S_IDLE, S_CHECK, S_WALK, S_MAX, S_TIE, S_TIE2, S_LRD, S_LCMP, S_FIN} st_e;

    // ------------------------------------------------------------------------------------------------ state
    st_e                    st;
    vote_req_t              rq;                       // the request being voted (held)
    logic [LANE_W-1:0]      rq_lane;
    logic [T_MAX-1:0]       wt;                       // walk waiting for its first read
    logic [T_MAX-1:0]       act;                      // walk with a read in flight (until its parent 0 returns)
    logic [T_MAX-1:0]       tie;                      // walks at the maximum score
    logic [LEN_W-1:0]       len   [T_MAX];            // nodes on the path so far (key included)
    logic [SC_W-1:0]        score [T_MAX];
    logic [NODE_BITS-1:0]   last  [T_MAX];            // the last node visited (the root once the walk is done)
    logic                   eq_r;                     // LCA search: the tied paths agree at depth dq
    logic [NODE_BITS-1:0]   nf_r;                     //   and the first tied path's node there
    logic                   one_r;                    // a single tied walk
    logic [LEN_W-1:0]       minl_r;                   // shortest tied path
    logic [P-1:0]           dl_v;                     // read delay line: valid, walk id
    logic [ID_W-1:0]        dl_id [P];
    logic [DQ_W-1:0]        lo, hi, dq;               // LCA search: depth lo is common, hi the deepest candidate
    logic [ID_W-1:0]        f_r;                      // first tied walk
    logic [TAXON_W-1:0]     res_call;                 // candidate / held call
    logic                   res_esc;
    (* dont_touch = "true" *) logic [NODE_BITS:0] nc_q;   // this engine's copy of node_count
    always_ff @(posedge clk) nc_q <= node_count;

    // ------------------------------------------------------------------------------------- request decode
    logic [D_W-1:0]         d_eff;
    logic [T_MAX-1:0]       vm;                       // tally entries 0 .. D-1
    logic [T_MAX-1:0]       bad;                      // entry >= node_count
    logic [NODE_BITS-1:0]   key [T_MAX];
    logic [CNT_W-1:0]       cnt [T_MAX];
    wire                    malf = rq.fl.malformed || rq.fl.oversize;

    always_comb begin
        d_eff = (rq.d > D_W'(T_MAX)) ? D_W'(T_MAX) : rq.d;
        for (int i = 0; i < T_MAX; i++) begin
            vm[i]  = D_W'(i) < d_eff;
            bad[i] = rq.tally[i].taxon >= TAXON_W'(nc_q);
            key[i] = rq.tally[i].taxon[NODE_BITS-1:0];
            cnt[i] = rq.tally[i].count;
        end
    end
    wire terr = |(vm & bad);

    // ------------------------------------------------------------------------------------------ the walks
    wire                  ret_v    = (st == S_WALK) && dl_v[P-1];
    wire [ID_W-1:0]       ret_id   = dl_id[P-1];
    wire                  ret_zero = pr_data == '0;
    wire                  ret_full = len[ret_id] == LEN_W'(PL);
    wire                  ret_cont = ret_v && !ret_zero && !ret_full;
    wire                  ret_done = ret_v && ret_zero;
    wire                  ret_derr = ret_v && !ret_zero && ret_full;

    logic [ID_W-1:0]      wt_id;                      // lowest waiting walk
    logic [CNT_W-1:0]     msum;                       // count of the key equal to the returned node
    always_comb begin
        wt_id = '0;
        for (int i = T_MAX - 1; i >= 0; i--) if (wt[i]) wt_id = ID_W'(i);
        msum = '0;
        for (int k = 0; k < T_MAX; k++) if (vm[k] && key[k] == pr_data) msum = msum | cnt[k];
    end

    // per-walk path LUTRAM: path j = the j-th node from the key; one write port (the key at S_CHECK, then each
    // returned node at index len), one asynchronous read port (the node at depth dq from the root, for the LCA)
    logic [NODE_BITS-1:0] path_rd [T_MAX];
    for (genvar i = 0; i < T_MAX; i++) begin : g_path
        logic [NODE_BITS-1:0] pm [PL];
        wire                  we = (st == S_CHECK) || (ret_cont && ret_id == ID_W'(i));
        wire [DQ_W-1:0]       wa = (st == S_CHECK) ? '0 : len[i][DQ_W-1:0];
        wire [NODE_BITS-1:0]  wd = (st == S_CHECK) ? key[i] : pr_data;
        always_ff @(posedge clk) if (we) pm[wa] <= wd;
        assign path_rd[i] = pm[DQ_W'(len[i] - LEN_W'(1)) - dq];
    end

    wire                  issue    = (st == S_WALK) && !ret_derr && (ret_cont || wt != '0);
    wire [ID_W-1:0]       iss_id   = ret_cont ? ret_id : wt_id;
    assign pr_en   = issue;
    assign pr_addr = ret_cont ? pr_data : key[wt_id];

    // ----------------------------------------------------------------------------------- max and LCA search
    logic [T_MAX-1:0]     ismax;
    logic                 one_tie;
    logic [ID_W-1:0]      t_first;
    logic [LEN_W-1:0]     minl;
    logic [LEN_W-1:0]     ml0 [T_MAX];
    logic [LEN_W-1:0]     ml1 [T_MAX/2];
    logic [LEN_W-1:0]     ml2 [T_MAX/4];
    logic                 eq;
    logic [DQ_W-1:0]      lo_n, hi_n;
    logic [DQ_W-1:0]      mid_n;
    logic [NODE_BITS-1:0] cand_n;
    always_comb begin
        for (int i = 0; i < T_MAX; i++) begin
            ismax[i] = vm[i];
            for (int j = 0; j < T_MAX; j++) if (vm[j] && score[j] > score[i]) ismax[i] = 1'b0;
        end
        one_tie = (tie & (tie - T_MAX'(1))) == '0;
        t_first = '0;
        for (int i = T_MAX - 1; i >= 0; i--) if (tie[i]) t_first = ID_W'(i);
        // shortest tied path: a 3-level min tree (a linear min chain missed 4 ns by 1.7 ns, post-synth OOC)
        for (int i = 0; i < T_MAX; i++) ml0[i] = tie[i] ? len[i] : LEN_W'(PL);
        for (int i = 0; i < T_MAX / 2; i++) ml1[i] = (ml0[2*i] < ml0[2*i+1]) ? ml0[2*i] : ml0[2*i+1];
        for (int i = 0; i < T_MAX / 4; i++) ml2[i] = (ml1[2*i] < ml1[2*i+1]) ? ml1[2*i] : ml1[2*i+1];
        minl = (ml2[0] < ml2[1]) ? ml2[0] : ml2[1];
        eq = 1'b1;
        for (int i = 0; i < T_MAX; i++) if (tie[i] && path_rd[i] != path_rd[f_r]) eq = 1'b0;
        lo_n   = eq_r ? dq : lo;
        hi_n   = eq_r ? hi : dq - DQ_W'(1);
        mid_n  = DQ_W'(({1'b0, lo_n} + {1'b0, hi_n} + (DQ_W+1)'(1)) >> 1);   // ceil((lo + hi) / 2)
        cand_n = eq_r ? nf_r : res_call[NODE_BITS-1:0];
    end

    // ------------------------------------------------------------------------------------------- finishing
    logic                 fin_go, fin_esc;
    logic [TAXON_W-1:0]   fin_call;
    always_comb begin
        fin_go = 1'b0; fin_esc = 1'b0; fin_call = '0;
        case (st)
            S_CHECK: begin
                if (malf || terr || rq.overflow) begin
                    fin_go = 1'b1; fin_esc = !malf;
                end else if (d_eff == D_W'(0)) begin
                    fin_go = 1'b1;
                end else if (d_eff == D_W'(1)) begin
                    fin_go = 1'b1; fin_call = rq.tally[0].taxon;
                end
            end
            S_WALK:  if (ret_derr) begin fin_go = 1'b1; fin_esc = 1'b1; end
            S_TIE2: begin
                if (one_r) begin
                    fin_go = 1'b1; fin_call = rq.tally[f_r].taxon;
                end else if (minl_r == LEN_W'(1)) begin
                    fin_go = 1'b1; fin_call = TAXON_W'(last[f_r]);
                end
            end
            S_LCMP:  if (lo_n >= hi_n) begin fin_go = 1'b1; fin_call = TAXON_W'(cand_n); end
            S_FIN:   begin fin_go = 1'b1; fin_call = res_call; fin_esc = res_esc; end
            default: ;
        endcase
    end
    wire out_free = !out_valid || out_ready;

    function automatic call_body_t body(input lane_flags_t fl, input logic [CNT_W-1:0] kmer,
                                        input logic [CNT_W-1:0] hg, input logic esc,
                                        input logic [TAXON_W-1:0] call, input logic [CNT_W-1:0] mhg);
        call_body_t b;
        logic [TAXON_W-1:0] c;
        b = '0;
        if (fl.malformed || fl.oversize) begin
            b.flags[FLAG_MALFORMED] = fl.malformed;
            b.flags[FLAG_OVERSIZE]  = fl.oversize;
        end else begin
            c = (esc || hg < mhg) ? '0 : call;
            b.taxon      = c;
            b.kmer_count = kmer;
            b.hit_groups = hg;
            b.flags[FLAG_CLASSIFIED]    = c != '0;
            b.flags[FLAG_ESCALATE]      = esc;
            b.flags[FLAG_PROBE_OVERRUN] = fl.overrun;
            b.flags[FLAG_PAIRED]        = fl.paired;
        end
        return b;
    endfunction

    assign in_ready = st == S_IDLE;

    // ------------------------------------------------------------------------------- control (with reset)
    always_ff @(posedge clk) begin
        if (!rst_n) begin
            st        <= S_IDLE;
            out_valid <= 1'b0;
            taxon_err <= 1'b0;
            depth_err <= 1'b0;
            dl_v      <= '0;
            wt        <= '0;
            act       <= '0;
            tie       <= '0;
        end else begin
            if (out_valid && out_ready) out_valid <= 1'b0;
            if (err_clr) begin
                taxon_err <= 1'b0;
                depth_err <= 1'b0;
            end
            dl_v <= {dl_v[P-2:0], issue};
            case (st)
                S_IDLE:  if (in_valid) st <= S_CHECK;
                S_CHECK: begin
                    if (!malf && terr) taxon_err <= 1'b1;
                    if (!fin_go) begin
                        st   <= S_WALK;
                        wt   <= vm;
                        act  <= '0;
                        dl_v <= '0;
                    end
                end
                S_WALK: begin
                    if (ret_derr) begin
                        depth_err <= 1'b1;
                        dl_v      <= '0;               // drop the reads in flight
                        wt        <= '0;
                        act       <= '0;
                    end else begin
                        if (issue && !ret_cont) begin
                            wt[wt_id]  <= 1'b0;
                            act[wt_id] <= 1'b1;
                        end
                        if (ret_done) act[ret_id] <= 1'b0;
                        if (ret_done && wt == '0 && act == (T_MAX'(1) << ret_id)) st <= S_MAX;
                    end
                end
                S_MAX:   begin tie <= ismax; st <= S_TIE; end
                S_TIE:   st <= S_TIE2;
                S_TIE2:  if (!fin_go) st <= S_LRD;
                S_LRD:   st <= S_LCMP;
                S_LCMP:  if (!fin_go) st <= S_LRD;
                default: ;
            endcase
            if (fin_go) begin
                if (out_free) begin
                    out_valid <= 1'b1;
                    st        <= S_IDLE;
                end else begin
                    st        <= S_FIN;
                end
            end
        end
    end

    // ---------------------------------------------------------------------------------- datapath (no reset)
    always_ff @(posedge clk) begin
        if (in_valid && in_ready) begin
            rq      <= in_req;
            rq_lane <= in_lane;
        end
        dl_id[0] <= iss_id;
        for (int k = 1; k < P; k++) dl_id[k] <= dl_id[k-1];
        case (st)
            S_CHECK: begin
                for (int i = 0; i < T_MAX; i++) begin
                    len[i]     <= LEN_W'(1);
                    score[i]   <= SC_W'(cnt[i]);
                    last[i]    <= key[i];
                end
            end
            S_WALK: begin
                if (ret_cont) begin
                    len[ret_id]   <= len[ret_id] + LEN_W'(1);
                    score[ret_id] <= score[ret_id] + SC_W'(msum);
                    last[ret_id]  <= pr_data;
                end
            end
            S_TIE: begin
                f_r    <= t_first;
                one_r  <= one_tie;
                minl_r <= minl;
            end
            S_TIE2: begin
                lo       <= '0;
                hi       <= DQ_W'(minl_r - LEN_W'(1));
                dq       <= DQ_W'(minl_r >> 1);       // (0 + (minl - 1) + 1) / 2
                res_call <= TAXON_W'(last[f_r]);
            end
            S_LRD: begin
                eq_r <= eq;
                nf_r <= path_rd[f_r];
            end
            S_LCMP: begin
                lo       <= lo_n;
                hi       <= hi_n;
                dq       <= mid_n;
                res_call <= TAXON_W'(cand_n);
            end
            default: ;
        endcase
        if (fin_go) begin
            res_call <= fin_call;
            res_esc  <= fin_esc;
            if (out_free) begin
                out_call <= body(rq.fl, rq.kmer_count, rq.hit_groups, fin_esc, fin_call, min_hit_groups);
                out_lane <= rq_lane;
            end
        end
    end
endmodule

`default_nettype wire
