// SPDX-License-Identifier: Apache-2.0
// tb_km_probe: four km_probe instances (one per channel, RT = 9 as km_net builds them) against four km_axi_rd_bfm
// memories (docs/rtl.md §8, §9.2; Gate 1 Task 4).
//
// Per memory model M0-M3 (below) x 2 seeds:
//   - every vector database (synth, edge db_capped, edge db_tiny, layout, paired, real): the channel images
//     tb/gen/<set>/<db>/img_c<c>.txt in the four BFMs at BASE_c, CSRs (VMASK, S_c) from csr.txt, and every row of
//     tb/gen/<set>/stages/probe.txt (Task 2: the model's request and result per lookup) driven into its channel's probe;
//   - layout db extras: on every channel a probe from the first cell of the longest occupied run held in the image
//     (channel 2: the 38-cell run of the layout db, asserted) with an absent key and with the run's last key; then
//     the fault image: the last OV = 4 lines of every slice overwritten with occupied non-matching cells, and probes
//     from S-4 (walks S-4 .. S-1, then S -> overrun), from S-1 off 15, and at S (no read);
//   - directed (a synthetic 8-line image, S = 8): home at off 15 (hit, miss into the next lines), a run ending exactly
//     at a line's last cell (by an empty cell 15, by a match at cell 15), empty-before-match, a value-0 cell whose key
//     matches, walk into S-1 then S -> overrun, a request at S and at 2^26-1 (no read), a hit at cell 15 of line S-1;
//     each list sent 4 times per channel;
//   - RRESP: the directed list with SLVERR injected on one line of ch 1 and of ch 3: results as read, rresp_err set on
//     those channels only, cleared by the next phase's clr;
//   - full pool: the directed list x4 with RES_READY held low until all 64 contexts sit in the result / overrun FIFOs;
//     req_ready must stay 0 and nothing be accepted or read for 200 cycles; then released, results exact;
//   - max slice: S = 2^26 with BASE_c = c * 2^32, a walk off line 2^26-1 (the continuation line needs 27 bits); the
//     same with an illegal S = 2^26 + 5 (a line >= 2^26 still overruns, no read of a truncated line);
//   - M0 only: a 4,192-line walk (cells saturate at 65,535, then overrun at S = 4,200).
// The probes are reset once per model x seed; between databases only `clr` clears the counters.
//
// Checks: every result by tag against the expected (taxon, cells, overrun): the file's values for probe.txt rows,
// which must also equal this TB's reference walk of the image (ref_walk); the reference walk for the extras (and
// hand-typed values for the synthetic list). With the tags of in-flight requests unique this is the per-channel
// multiset (local_line, off, keyfield) -> (taxon, cells, overrun) and more. Every request answered once, no extra
// result; a result offered and not taken stays offered with the same payload. rresp_err as expected per phase (0 except
// the SLVERR phase) and 0 after every clr. Per-db probe.txt row counts (edge: db_capped 50, db_tiny 1,076). Counters: lookups = requests, lines = the walk's line count = ARs seen = (for probe.txt rows) the arch.md
// §10.4 formula, overruns = expected overruns, hwm_inflight <= 64 (and = 64 in the M1-M3 synth runs). Every AR: ARLEN 0,
// inside [BASE_c, BASE_c + S_c * 64) and 64-B aligned ($fatal otherwise). No BFM read of an unloaded line. The
// probe's internal FIFOs are never pushed while full.
//
// Memory models (km_axi_rd_bfm configure):
//   M0 in order, latency 20, no gaps;   M1 in order, latency 50-400;   M2 M1 + ID reordering;
//   M3 M2 + interleave + AR gaps + R gaps (125 per mille each).
// Seed 0 takes every result at once; seed 1 back-pressures results (RES_READY 3/4).
// Drive and sample at negedge; per-channel driver and collector are server processes fed from arrays.
// Run: make -C tb probe (log evidence/gate1/t4/sim_tb_km_probe.log).

`default_nettype none

// int task arguments index the small per-channel / per-db arrays, and some ref_walk outputs are not needed by every
// caller: UNUSEDSIGNAL is waived in this testbench only (not in RTL)
// verilator lint_off UNUSEDSIGNAL
module tb_km_probe;
    import km_pkg::*;

    logic clk = 1'b0;
    initial forever #2 clk = ~clk;

    localparam int RT    = 9;          // {lane, tag}, as km_net builds km_probe
    localparam int NT    = 1 << RT;
    localparam int MAXR  = 8192;       // requests per channel per phase
    localparam int NDB   = 6;
    localparam int REP_D = 4;          // the synthetic directed list, times per channel

    // ------------------------------------------------------------------ the databases
    localparam string DB_SET  [NDB] = '{"synth", "edge", "edge", "layout", "paired", "real"};
    localparam string DB_NAME [NDB] = '{"db", "db_capped", "db_tiny", "db", "db", "db"};
    // committed counts (tb/vectors README; tbprep output): image lines per channel, cases and lookups per set
    localparam int IMG_N [NDB][4] = '{'{1134, 1135, 1126, 1132}, '{21, 21, 22, 24}, '{156, 172, 191, 170},
                                      '{463, 493, 450, 481}, '{927, 930, 912, 912}, '{1486, 1538, 1605, 1612}};
    localparam int SET_CASES [NDB] = '{240, 70, 70, 30, 62, 300};
    localparam int SET_LKUPS [NDB] = '{9445, 1126, 1126, 839, 2813, 2259};
    localparam int DB_ROWS   [NDB] = '{9445, 50, 1076, 839, 2813, 2259};   // probe.txt rows of each db

    // ------------------------------------------------------------------ configuration and control (main writes)
    logic        rst_n, bfm_rst_n, clr, run_go;
    logic        hold_res;             // RES_READY forced low (the full-pool phase)
    logic [33:0] cfg_base [4];
    logic [26:0] cfg_s    [4];
    logic [31:0] cfg_vmask;
    int          rr_pm;                // RES_READY probability per mille
    int          vp_pm;                // REQ_VALID probability per mille

    // request lists and expected results (main writes, servers read)
    logic [25:0] rq_line  [4][MAXR];
    logic [3:0]  rq_off   [4][MAXR];
    logic [31:0] rq_key   [4][MAXR];
    logic [31:0] ex_taxon [4][MAXR];
    logic [15:0] ex_cells [4][MAXR];
    logic        ex_ovr   [4][MAXR];
    int          n_rq     [4];
    longint      ex_lines [4];
    longint      ex_ovrs  [4];

    // the TB's image copy: key {channel, local line}
    logic [511:0] timg [logic [27:0]];

    function automatic logic [31:0] xs32(input logic [31:0] x);
        logic [31:0] y;
        y = x ^ (x << 13);
        y = y ^ (y >> 17);
        return y ^ (y << 5);
    endfunction

    // ------------------------------------------------------------------ per channel: DUT, BFM, servers
    for (genvar C = 0; C < 4; C++) begin : g_ch
        logic              req_valid, req_ready, res_valid, res_ready, res_overrun;
        logic [25:0]       req_local_line;
        logic [3:0]        req_off;
        logic [31:0]       req_keyfield, res_taxon;
        logic [RT-1:0]     req_tag, res_tag;
        logic [15:0]       res_cells;
        logic [33:0]       m_araddr;
        logic [7:0]        m_arlen;
        logic [2:0]        m_arsize;
        logic [1:0]        m_arburst, m_rresp;
        logic [CTX_W-1:0]  m_arid, m_rid;
        logic              m_arvalid, m_arready, m_rlast, m_rvalid, m_rready;
        logic [511:0]      m_rdata;
        logic [63:0]       lookups, lines;
        logic [31:0]       overruns;
        logic [6:0]        hwm_inflight;
        logic              rresp_err;
        int                n_stall_chk;     // cycles a held result was checked stable
        int unsigned       n_unl, n_bar, n_beats, n_gap;

        km_probe #(.RT(RT)) u_probe (
            .clk, .rst_n, .cfg_base(cfg_base[C]), .cfg_s(cfg_s[C]), .cfg_vmask, .clr,
            .req_valid, .req_ready, .req_local_line, .req_off, .req_keyfield, .req_tag,
            .res_valid, .res_ready, .res_tag, .res_taxon, .res_cells, .res_overrun,
            .m_araddr, .m_arlen, .m_arsize, .m_arburst, .m_arid, .m_arvalid, .m_arready,
            .m_rid, .m_rdata, .m_rresp, .m_rlast, .m_rvalid, .m_rready,
            .lookups, .lines, .overruns, .hwm_inflight, .rresp_err);

        km_axi_rd_bfm #(.SEED(C + 1), .ID_W(CTX_W)) u_bfm (
            .clk, .rst_n(bfm_rst_n), .araddr(m_araddr), .arlen(m_arlen), .arid(m_arid), .arsize(m_arsize),
            .arburst(m_arburst), .arvalid(m_arvalid), .arready(m_arready),
            .rid(m_rid), .rdata(m_rdata), .rresp(m_rresp), .rlast(m_rlast), .rvalid(m_rvalid), .rready(m_rready),
            .n_unloaded_reads(n_unl), .n_ar_accepted(n_bar), .n_beats_sent(n_beats), .n_rgap_cycles(n_gap));

        // state shared by this channel's servers
        int     tag_idx [NT];         // driver writes at acceptance, collector reads
        longint acc_cyc [MAXR];       // driver writes
        bit     done_q  [MAXR];       // collector writes, driver reads (tag reuse)
        int     n_acc, n_res, n_ar;
        longint cyc;
        longint lat_min, lat_max, lat_sum;

        // ---------------- request driver
        initial begin : p_drv
            logic [31:0] rng;
            bit          taken;
            int          ai;
            rng = 32'h1357_0000 + 32'(C);
            taken = 1'b0; ai = 0; n_acc = 0; cyc = 0;
            req_valid = 1'b0; req_local_line = '0; req_off = '0; req_keyfield = '0; req_tag = '0;
            forever begin
                @(negedge clk);
                cyc++;
                if (taken) begin
                    req_valid = 1'b0;
                    taken = 1'b0;
                end
                if (!run_go) begin
                    req_valid = 1'b0;
                    ai = 0;
                    n_acc = 0;
                    continue;
                end
                if (!req_valid && ai < n_rq[C] && (ai < NT || done_q[ai - NT])) begin
                    rng = xs32(rng);
                    if (int'(rng % 1000) < vp_pm) begin
                        req_valid      = 1'b1;
                        req_local_line = rq_line[C][ai];
                        req_off        = rq_off[C][ai];
                        req_keyfield   = rq_key[C][ai];
                        req_tag        = RT'(ai % NT);
                    end
                end
                if (req_valid && req_ready) begin        // accepted at the coming edge
                    tag_idx[int'(req_tag)] = ai;
                    acc_cyc[ai] = cyc;
                    ai++;
                    n_acc = ai;
                    taken = 1'b1;
                end
            end
        end

        // ---------------- result collector and AR monitor
        initial begin : p_col
            logic [31:0] rng;
            bit          was_go;
            int          idx;
            longint      lat;
            bit          stall_prev;
            logic [RT+TAXON_W+CELLS_W:0] pay, pay_prev;
            rng = 32'h2468_0000 + 32'(C);
            was_go = 1'b0; n_res = 0; n_ar = 0; stall_prev = 1'b0; pay_prev = '0; n_stall_chk = 0;
            res_ready = 1'b0;
            forever begin
                @(negedge clk);
                if (!run_go) begin
                    res_ready = 1'b0;
                    was_go = 1'b0;
                    stall_prev = 1'b0;
                    continue;
                end
                if (!was_go) begin
                    for (int k = 0; k < MAXR; k++) done_q[k] = 1'b0;
                    n_res = 0; n_ar = 0;
                    lat_min = 64'h7fff_ffff_ffff_ffff; lat_max = 0; lat_sum = 0;
                    was_go = 1'b1;
                end
                // AR monitor (handshake at the coming edge)
                if (m_arvalid && m_arready) begin
                    if (m_arlen != 8'd0) $fatal(1, "ch %0d: ARLEN %0d", C, m_arlen);
                    if (m_araddr[5:0] != 6'd0) $fatal(1, "ch %0d: ARADDR 0x%h not 64-B aligned", C, m_araddr);
                    if (m_araddr < cfg_base[C] || {1'b0, m_araddr} >= {1'b0, cfg_base[C]} + {1'b0, cfg_s[C], 6'd0})
                        $fatal(1, "ch %0d: ARADDR 0x%h outside [BASE 0x%h, BASE + S*64) (S 0x%h)", C, m_araddr,
                               cfg_base[C], cfg_s[C]);
                    n_ar++;
                end
                rng = xs32(rng);
                res_ready = (int'(rng % 1000) < rr_pm) && !hold_res;
                // a result offered and not taken stays offered, unchanged (valid/ready)
                pay = {res_tag, res_taxon, res_cells, res_overrun};
                if (stall_prev) begin
                    if (!res_valid || pay !== pay_prev)
                        $fatal(1, "ch %0d: result changed while stalled: valid %b %h, was %h", C, res_valid, pay,
                               pay_prev);
                    n_stall_chk++;
                end
                stall_prev = res_valid && !res_ready;
                pay_prev = pay;
                if (res_valid && res_ready) begin
                    idx = tag_idx[int'(res_tag)];
                    if (idx >= n_acc || done_q[idx] || int'(res_tag) != idx % NT)
                        $fatal(1, "ch %0d: result for tag %0d not outstanding (idx %0d, accepted %0d)", C, res_tag,
                               idx, n_acc);
                    if (res_taxon !== ex_taxon[C][idx] || res_cells !== ex_cells[C][idx]
                        || res_overrun !== ex_ovr[C][idx])
                        $fatal(1, "ch %0d request %0d (line 0x%h off %0d key %h): taxon %h cells %0d overrun %b, expected %h %0d %b",
                               C, idx, rq_line[C][idx], rq_off[C][idx], rq_key[C][idx], res_taxon, res_cells,
                               res_overrun, ex_taxon[C][idx], ex_cells[C][idx], ex_ovr[C][idx]);
                    done_q[idx] = 1'b1;
                    n_res++;
                    lat = cyc - acc_cyc[idx];
                    if (lat < lat_min) lat_min = lat;
                    if (lat > lat_max) lat_max = lat;
                    lat_sum += lat;
                end
            end
        end

        // ---------------- the probe's internal FIFOs are never pushed while full
        always @(negedge clk) begin
            if (rst_n && u_probe.u_cont.in_valid && !u_probe.u_cont.in_ready)
                $fatal(1, "ch %0d: continuation FIFO pushed while full", C);
            if (rst_n && u_probe.u_resq.in_valid && !u_probe.u_resq.in_ready)
                $fatal(1, "ch %0d: result FIFO pushed while full", C);
            if (rst_n && u_probe.u_ovrq.in_valid && !u_probe.u_ovrq.in_ready)
                $fatal(1, "ch %0d: overrun FIFO pushed while full", C);
            if (rst_n && u_probe.u_free.in_valid && !u_probe.u_free.in_ready)
                $fatal(1, "ch %0d: free-context FIFO pushed while full", C);
        end
    end

    // ================================================================== main
    // hierarchical access to the four channels by a variable index
    task automatic bfm_clear(input int c);
        case (c)
            0: g_ch[0].u_bfm.clear_mem();
            1: g_ch[1].u_bfm.clear_mem();
            2: g_ch[2].u_bfm.clear_mem();
            default: g_ch[3].u_bfm.clear_mem();
        endcase
    endtask
    task automatic bfm_load(input int c, input string path, input logic [27:0] bl, output int n);
        case (c)
            0: g_ch[0].u_bfm.load_img(path, bl, n);
            1: g_ch[1].u_bfm.load_img(path, bl, n);
            2: g_ch[2].u_bfm.load_img(path, bl, n);
            default: g_ch[3].u_bfm.load_img(path, bl, n);
        endcase
    endtask
    task automatic bfm_poke(input int c, input logic [27:0] l, input logic [511:0] d);
        case (c)
            0: g_ch[0].u_bfm.poke_line(l, d);
            1: g_ch[1].u_bfm.poke_line(l, d);
            2: g_ch[2].u_bfm.poke_line(l, d);
            default: g_ch[3].u_bfm.poke_line(l, d);
        endcase
    endtask
    task automatic bfm_cfg(input int c, input int unsigned seed, input int m);
        int unsigned rlat, rjit, ooo, il, gap;
        rlat = (m == 0) ? 20 : 50;
        rjit = (m == 0) ? 0 : 350;
        ooo  = (m >= 2) ? 1 : 0;
        il   = (m == 3) ? 1 : 0;
        gap  = (m == 3) ? 125 : 0;
        case (c)
            0: g_ch[0].u_bfm.configure(seed, rlat, rjit, ooo, il, gap, gap);
            1: g_ch[1].u_bfm.configure(seed, rlat, rjit, ooo, il, gap, gap);
            2: g_ch[2].u_bfm.configure(seed, rlat, rjit, ooo, il, gap, gap);
            default: g_ch[3].u_bfm.configure(seed, rlat, rjit, ooo, il, gap, gap);
        endcase
    endtask

    // set and the TB's image together
    task automatic poke(input int c, input logic [25:0] l, input logic [511:0] d);
        bfm_poke(c, cfg_base[c][33:6] + 28'(l), d);
        timg[{2'(c), l}] = d;
    endtask

    // the reference walk of arch.md §5 / §9 on the extended index: cells from (line, off) until an empty cell or a
    // match; a line >= S ends the walk with overrun before it is read
    task automatic ref_walk(input int c, input logic [25:0] line, input logic [3:0] off, input logic [31:0] key,
                            output logic [31:0] taxon, output logic [15:0] cells, output bit ovr,
                            output int nlines);
        logic [26:0]  l;
        int           o, n;
        bit           fin, hit;
        logic [511:0] d;
        logic [31:0]  cv;
        l = {1'b0, line}; o = int'(off); n = 0; nlines = 0; taxon = '0; ovr = 1'b0; fin = 1'b0;
        while (!fin) begin
            if (l >= cfg_s[c] || l[26]) begin             // a line >= 2^26 overruns whatever S says
                ovr = 1'b1;
                fin = 1'b1;
            end else begin
                hit = timg.exists({2'(c), l[25:0]}) != 0;
                d   = timg[{2'(c), l[25:0]}];          // read unconditionally, then undo (associative-read note)
                if (!hit) begin
                    timg.delete({2'(c), l[25:0]});
                    $fatal(1, "ref_walk: ch %0d line 0x%h is not in the image", c, l);
                end
                nlines++;
                for (int j = o; j < 16 && !fin; j++) begin
                    cv = d[32 * j +: 32];
                    n++;
                    if ((cv & cfg_vmask) == 0 || (cv & ~cfg_vmask) == key) begin
                        taxon = cv & cfg_vmask;
                        fin = 1'b1;
                    end
                end
                l = l + 27'd1;
                o = 0;
                if (nlines > 8000) $fatal(1, "ref_walk: ch %0d runaway walk from 0x%h", c, line);
            end
        end
        cells = (n > 65535) ? 16'hFFFF : 16'(n);
    endtask

    // append a request with the reference walk's expected result
    task automatic add_req(input int c, input logic [25:0] line, input logic [3:0] off, input logic [31:0] key,
                           output logic [31:0] taxon, output logic [15:0] cells, output bit ovr);
        int k, nl;
        k = n_rq[c];
        if (k >= MAXR) $fatal(1, "ch %0d: more than %0d requests", c, MAXR);
        ref_walk(c, line, off, key, taxon, cells, ovr, nl);
        rq_line[c][k] = line; rq_off[c][k] = off; rq_key[c][k] = key;
        ex_taxon[c][k] = taxon; ex_cells[c][k] = cells; ex_ovr[c][k] = ovr;
        ex_lines[c] += longint'(nl);
        if (ovr) ex_ovrs[c]++;
        n_rq[c] = k + 1;
    endtask

    // a directed request whose result is also typed by hand
    task automatic add_dir(input int c, input logic [25:0] line, input logic [3:0] off, input logic [31:0] key,
                           input logic [31:0] e_taxon, input int e_cells, input bit e_ovr, input string what);
        logic [31:0] t;
        logic [15:0] n;
        bit          o;
        add_req(c, line, off, key, t, n, o);
        if (t !== e_taxon || n !== 16'(e_cells) || o !== e_ovr)
            $fatal(1, "directed %s: reference walk gives taxon %h cells %0d overrun %b, typed %h %0d %b", what, t, n,
                   o, e_taxon, e_cells, e_ovr);
    endtask

    task automatic clear_reqs();
        for (int c = 0; c < 4; c++) begin
            n_rq[c] = 0; ex_lines[c] = 0; ex_ovrs[c] = 0;
        end
    endtask

    // ------------------------------------------------------------------ one phase: run the lists, check counters
    // initialised here, not in the main process: with `x = 0` in the main initial block and the updates in the tasks it
    // calls, Verilator 5.020 printed the summary as 0 (it propagated the main block's constant across the task calls)
    longint tot_lookups = 0, tot_lines = 0;
    int     n_phases = 0, hwm_max = 0;
    longint lat_min_m0 = 0, lat_mean_num = 0, lat_mean_den = 0;

    // One phase: clr, run the lists, check counters. A server process (one copy of the code), not a task inlined at
    // every call site: the inlined version grew one C++ unit past several minutes of g++ (lab note on task inlining).
    string      ph_name;
    bit         ph_full, ph_hold, ph_req = 1'b0, ph_done = 1'b0;
    logic [3:0] ph_rresp;

    // carry M6: every phase handshake has a cycle budget. The longest phase takes 121,619 cycles (sim, printed at the end);
    // the phase's own budget (300,000 + 50 per request, at most 1.95 M; +100,000 to fill the pool) ends first, with the detail
    localparam int PH_BUDGET = 2_500_000;
    int ph_longest = 0;          // cycles of the longest wait, printed in the summary
    task automatic ph_wait(input bit want_done, input string name);
        int k;
        k = 0;
        while (ph_done != want_done) begin
            @(negedge clk);
            k++;
            if (k > PH_BUDGET) $fatal(1, "%s: ph_done never became %0d", name, want_done);
        end
        if (k > ph_longest) ph_longest = k;
    endtask

    task automatic run_phase(input string name, input bit want_full_hwm, input logic [3:0] exp_rresp = 4'b0000,
                             input bit hold_first = 1'b0);
        ph_name = name; ph_full = want_full_hwm; ph_rresp = exp_rresp; ph_hold = hold_first;
        ph_req = 1'b1;
        ph_wait(1'b1, name);
        ph_req = 1'b0;
        ph_wait(1'b0, name);
    endtask

    initial begin : p_phase
        string      name;
        bit         want_full_hwm, hold_first;
        logic [3:0] exp_rresp;
        int     k, nres_all, nreq_all;
        logic [3:0] rerr;
        longint lk [4], ln [4], ov [4], na [4], nu [4], hw [4], lmin [4], lmax [4], lsum [4];
        forever begin
            k = 0;
            while (!ph_req) begin
                @(negedge clk);
                k++;
                if (k > PH_BUDGET) $fatal(1, "tb_km_probe: no phase requested in %0d cycles", PH_BUDGET);
            end
            name = ph_name; want_full_hwm = ph_full; exp_rresp = ph_rresp; hold_first = ph_hold;
            // clear the counters (no reset: clr alone must do it)
            clr = 1'b1;
            @(negedge clk);
            clr = 1'b0;
            @(negedge clk);
            if (g_ch[0].lookups != 0 || g_ch[1].lines != 0 || g_ch[2].overruns != 0 || g_ch[3].hwm_inflight != 0
                || g_ch[0].lines != 0 || g_ch[1].lookups != 0 || g_ch[3].overruns != 0 || g_ch[2].hwm_inflight != 0)
                $fatal(1, "%s: counters not cleared by clr", name);
            if ({g_ch[3].rresp_err, g_ch[2].rresp_err, g_ch[1].rresp_err, g_ch[0].rresp_err} != 4'b0000)
                $fatal(1, "%s: rresp_err not cleared by clr", name);
            nreq_all = n_rq[0] + n_rq[1] + n_rq[2] + n_rq[3];
            hold_res = hold_first;
            run_go = 1'b1;
            k = 0;
            if (hold_first) begin
                // results not taken: every context ends up in the result / overrun FIFOs, then requests stop
                while ((32'(g_ch[0].u_probe.fin_cnt) + 32'(g_ch[0].u_probe.ovr_cnt)) != KCTX
                       || (32'(g_ch[1].u_probe.fin_cnt) + 32'(g_ch[1].u_probe.ovr_cnt)) != KCTX
                       || (32'(g_ch[2].u_probe.fin_cnt) + 32'(g_ch[2].u_probe.ovr_cnt)) != KCTX
                       || (32'(g_ch[3].u_probe.fin_cnt) + 32'(g_ch[3].u_probe.ovr_cnt)) != KCTX) begin
                    @(negedge clk);
                    k++;
                    if (k > 100000) $fatal(1, "%s: the result FIFOs never held all %0d contexts", name, KCTX);
                end
                for (int w = 0; w < 200; w++) begin
                    @(negedge clk);
                    if (g_ch[0].req_ready || g_ch[1].req_ready || g_ch[2].req_ready || g_ch[3].req_ready)
                        $fatal(1, "%s: req_ready with all %0d contexts holding results", name, KCTX);
                    if (g_ch[0].n_acc != KCTX || g_ch[1].n_acc != KCTX || g_ch[2].n_acc != KCTX || g_ch[3].n_acc != KCTX
                        || g_ch[0].m_arvalid || g_ch[1].m_arvalid || g_ch[2].m_arvalid || g_ch[3].m_arvalid)
                        $fatal(1, "%s: a request accepted or a read issued with the pool full", name);
                end
                $display("%s: all %0d contexts held in the result FIFOs for 200 cycles, req_ready 0; released", name, KCTX);
                hold_res = 1'b0;
                k = 0;
            end
            nres_all = 0;
            while (nres_all < nreq_all) begin
                @(negedge clk);
                nres_all = g_ch[0].n_res + g_ch[1].n_res + g_ch[2].n_res + g_ch[3].n_res;
                k++;
                if (k > 50 * (nreq_all + 100) + 300000)
                    $fatal(1, "%s: timeout, %0d of %0d results (ch0 %0d/%0d ch1 %0d/%0d ch2 %0d/%0d ch3 %0d/%0d)", name,
                           nres_all, nreq_all, g_ch[0].n_res, n_rq[0], g_ch[1].n_res, n_rq[1], g_ch[2].n_res, n_rq[2],
                           g_ch[3].n_res, n_rq[3]);
            end
            repeat (40) @(negedge clk);
            if (g_ch[0].res_valid || g_ch[1].res_valid || g_ch[2].res_valid || g_ch[3].res_valid)
                $fatal(1, "%s: a result beyond the requests", name);
            if (g_ch[0].m_arvalid || g_ch[1].m_arvalid || g_ch[2].m_arvalid || g_ch[3].m_arvalid)
                $fatal(1, "%s: an AR after the last result", name);
            rerr = {g_ch[3].rresp_err, g_ch[2].rresp_err, g_ch[1].rresp_err, g_ch[0].rresp_err};
            if (rerr != exp_rresp) $fatal(1, "%s: rresp_err %b, expected %b", name, rerr, exp_rresp);
            lk = '{longint'(g_ch[0].lookups), longint'(g_ch[1].lookups), longint'(g_ch[2].lookups),
                   longint'(g_ch[3].lookups)};
            ln = '{longint'(g_ch[0].lines), longint'(g_ch[1].lines), longint'(g_ch[2].lines), longint'(g_ch[3].lines)};
            ov = '{longint'(g_ch[0].overruns), longint'(g_ch[1].overruns), longint'(g_ch[2].overruns),
                   longint'(g_ch[3].overruns)};
            na = '{longint'(g_ch[0].n_ar), longint'(g_ch[1].n_ar), longint'(g_ch[2].n_ar), longint'(g_ch[3].n_ar)};
            nu = '{longint'(g_ch[0].n_unl), longint'(g_ch[1].n_unl), longint'(g_ch[2].n_unl), longint'(g_ch[3].n_unl)};
            hw = '{longint'(g_ch[0].hwm_inflight), longint'(g_ch[1].hwm_inflight), longint'(g_ch[2].hwm_inflight),
                   longint'(g_ch[3].hwm_inflight)};
            lmin = '{g_ch[0].lat_min, g_ch[1].lat_min, g_ch[2].lat_min, g_ch[3].lat_min};
            lmax = '{g_ch[0].lat_max, g_ch[1].lat_max, g_ch[2].lat_max, g_ch[3].lat_max};
            lsum = '{g_ch[0].lat_sum, g_ch[1].lat_sum, g_ch[2].lat_sum, g_ch[3].lat_sum};
            for (int c = 0; c < 4; c++) begin
                if (lk[c] != longint'(n_rq[c]))
                    $fatal(1, "%s ch %0d: lookups %0d, requests %0d", name, c, lk[c], n_rq[c]);
                if (ln[c] != ex_lines[c] || na[c] != ex_lines[c])
                    $fatal(1, "%s ch %0d: lines %0d, ARs seen %0d, expected %0d", name, c, ln[c], na[c], ex_lines[c]);
                if (ov[c] != ex_ovrs[c])
                    $fatal(1, "%s ch %0d: overruns %0d, expected %0d", name, c, ov[c], ex_ovrs[c]);
                if (nu[c] != 0) $fatal(1, "%s ch %0d: %0d reads of unloaded lines", name, c, nu[c]);
                if (hw[c] > longint'(KCTX)) $fatal(1, "%s ch %0d: hwm_inflight %0d > %0d", name, c, hw[c], KCTX);
                if (n_rq[c] != 0 && hw[c] == 0) $fatal(1, "%s ch %0d: hwm_inflight 0 with requests", name, c);
                if (want_full_hwm && hw[c] != longint'(KCTX))
                    $fatal(1, "%s ch %0d: hwm_inflight %0d, expected all %0d contexts used", name, c, hw[c], KCTX);
                if (int'(hw[c]) > hwm_max) hwm_max = int'(hw[c]);
                tot_lookups += lk[c];
                tot_lines += ln[c];
                if (n_rq[c] != 0) begin
                    lat_mean_num += lsum[c];
                    lat_mean_den += longint'(n_rq[c]);
                end
            end
            $display("%s: lookups %0d/%0d/%0d/%0d lines %0d/%0d/%0d/%0d overruns %0d/%0d/%0d/%0d hwm %0d/%0d/%0d/%0d latency min %0d max %0d",
                     name, lk[0], lk[1], lk[2], lk[3], ln[0], ln[1], ln[2], ln[3], ov[0], ov[1], ov[2], ov[3],
                     hw[0], hw[1], hw[2], hw[3],
                     (lmin[0] < lmin[1] ? lmin[0] : lmin[1]) < (lmin[2] < lmin[3] ? lmin[2] : lmin[3])
                         ? (lmin[0] < lmin[1] ? lmin[0] : lmin[1]) : (lmin[2] < lmin[3] ? lmin[2] : lmin[3]),
                     (lmax[0] > lmax[1] ? lmax[0] : lmax[1]) > (lmax[2] > lmax[3] ? lmax[2] : lmax[3])
                         ? (lmax[0] > lmax[1] ? lmax[0] : lmax[1]) : (lmax[2] > lmax[3] ? lmax[2] : lmax[3]));
            run_go = 1'b0;
            @(negedge clk);
            n_phases++;
            ph_done = 1'b1;
            k = 0;
            while (ph_req) begin
                @(negedge clk);
                k++;
                if (k > 1000) $fatal(1, "%s: ph_req not withdrawn after ph_done", name);
            end
            ph_done = 1'b0;
        end
    end

    // ------------------------------------------------------------------ database setup from tb/gen
    string case_db [string];     // case id -> db name, for the current set

    task automatic read_csr(input string path);
        int          fd, r, n;
        string       nm;
        logic [63:0] v;
        fd = $fopen(path, "r");
        if (fd == 0) $fatal(1, "cannot open %s", path);
        n = 0;
        forever begin
            r = $fscanf(fd, "%s %h\n", nm, v);
            if (r != 2) break;
            n++;
            if ((nm == "VMASK" || nm[0] == "S") && v[63:32] != '0) $fatal(1, "%s: %s 0x%h too wide", path, nm, v);
            if (nm == "VMASK") cfg_vmask = v[31:0];
            else if (nm == "S0") cfg_s[0] = v[26:0];
            else if (nm == "S1") cfg_s[1] = v[26:0];
            else if (nm == "S2") cfg_s[2] = v[26:0];
            else if (nm == "S3") cfg_s[3] = v[26:0];
        end
        $fclose(fd);
        if (n != 12) $fatal(1, "%s: %0d registers, expected 12", path, n);
    endtask

    task automatic read_cases(input int d);
        int    fd, n, r;
        string ln, id, db;
        case_db.delete();
        fd = $fopen($sformatf("gen/%s/cases.txt", DB_SET[d]), "r");
        if (fd == 0) $fatal(1, "cannot open gen/%s/cases.txt", DB_SET[d]);
        n = 0;
        forever begin
            // no side-effecting call in a loop condition (Verilator 5.020: internal error)
            r = $fgets(ln, fd);
            if (r == 0) break;
            r = $sscanf(ln, "%s %s", id, db);
            if (r != 2) $fatal(1, "gen/%s/cases.txt: line %0d unreadable", DB_SET[d], n + 1);
            case_db[id] = db;
            n++;
        end
        $fclose(fd);
        if (n != SET_CASES[d] || case_db.num() != SET_CASES[d])
            $fatal(1, "gen/%s/cases.txt: %0d lines (%0d ids), expected %0d", DB_SET[d], n, case_db.num(), SET_CASES[d]);
    endtask

    // images, CSRs, and this db's probe.txt rows
    int n_rows_used;
    task automatic setup_db(input int d);
        int          fd, r, n, nrow, nl;
        string       hdr, cs;
        logic [31:0] ch, ll, off, key, taxon, cells, ovr;
        logic [31:0] t;
        logic [15:0] ce;
        bit          o;
        int          lines_formula;
        string       path;
        clear_reqs();
        timg.delete();
        read_csr($sformatf("gen/%s/%s/csr.txt", DB_SET[d], DB_NAME[d]));
        for (int c = 0; c < 4; c++) begin
            cfg_base[c] = {2'(c), 32'h0012_3440};
            path = $sformatf("gen/%s/%s/img_c%0d.txt", DB_SET[d], DB_NAME[d], c);
            bfm_clear(c);
            bfm_load(c, path, cfg_base[c][33:6], n);
            if (n != IMG_N[d][c]) $fatal(1, "%s: %0d lines, expected %0d", path, n, IMG_N[d][c]);
            // the TB's own copy
            fd = $fopen(path, "r");
            nl = 0;
            forever begin
                logic [511:0] dd;
                r = $fscanf(fd, "%h %h\n", ll, dd);
                if (r != 2) break;
                timg[{2'(c), ll[25:0]}] = dd;
                nl++;
            end
            $fclose(fd);
            if (nl != n) $fatal(1, "%s: TB read %0d lines, BFM %0d", path, nl, n);
        end
        read_cases(d);
        path = $sformatf("gen/%s/stages/probe.txt", DB_SET[d]);
        fd = $fopen(path, "r");
        if (fd == 0) $fatal(1, "cannot open %s (Task 2's stage files: ref/dump_stages.py)", path);
        if ($fgets(hdr, fd) == 0 || hdr.substr(0, 0) != "#") $fatal(1, "%s: no header line", path);
        nrow = 0;
        n_rows_used = 0;
        forever begin
            r = $fscanf(fd, "%s %h %h %h %h %h %h %h\n", cs, ch, ll, off, key, taxon, cells, ovr);
            if (r != 8) break;
            nrow++;
            if (case_db.exists(cs) == 0) $fatal(1, "%s row %0d: case %s not in cases.txt", path, nrow, cs);
            if (case_db[cs] != DB_NAME[d]) continue;
            if (ch > 3 || ll[31:26] != '0 || off > 15 || ovr > 1 || cells > 32'hffff)
                $fatal(1, "%s row %0d: field out of range", path, nrow);
            add_req(int'(ch), ll[25:0], off[3:0], key, t, ce, o);
            if (t !== taxon || ce !== cells[15:0] || o !== ovr[0])
                $fatal(1, "%s row %0d (%s): reference walk gives taxon %h cells %0d overrun %b, the file %h %0d %0d",
                       path, nrow, cs, t, ce, o, taxon, cells, ovr);
            // arch.md §10.4: lines home_line .. (home_cell + cells - 1) // 16
            lines_formula = (int'(off) + int'(cells) - 1) / 16 + 1;
            if (o == 1'b0 && lines_formula != 0) begin
                // the walk counted its lines in ex_lines; recompute this request's alone
                int nl2;
                logic [31:0] t2; logic [15:0] c2; bit o2;
                ref_walk(int'(ch), ll[25:0], off[3:0], key, t2, c2, o2, nl2);
                if (nl2 != lines_formula)
                    $fatal(1, "%s row %0d: walk read %0d lines, arch §10.4 formula %0d", path, nrow, nl2, lines_formula);
            end
            n_rows_used++;
        end
        if ($feof(fd) == 0) $fatal(1, "%s: parse error after row %0d", path, nrow);
        $fclose(fd);
        if (nrow != SET_LKUPS[d]) $fatal(1, "%s: %0d rows, expected %0d", path, nrow, SET_LKUPS[d]);
        if (n_rows_used != DB_ROWS[d])
            $fatal(1, "%s: %0d rows of %s, expected %0d", path, n_rows_used, DB_NAME[d], DB_ROWS[d]);
    endtask

    // ------------------------------------------------------------------ layout extras: longest run, fault image
    // the longest occupied run held in channel c's image, bounded by an empty cell on both sides
    task automatic longest_run(input int c, output logic [25:0] s_line, output logic [3:0] s_off, output int len);
        logic [26:0]  l, prev;
        int           run;
        bit           bounded, first;
        logic [25:0]  cl;
        logic [3:0]   co;
        logic [511:0] d;
        len = 0; s_line = '0; s_off = '0; run = 0; bounded = 1'b0; first = 1'b1; prev = '0; cl = '0; co = '0;
        for (l = 0; l < cfg_s[c]; l++) begin
            if (timg.exists({2'(c), l[25:0]}) == 0) continue;
            if (first || l != prev + 27'd1) begin
                run = 0;
                bounded = 1'b0;
            end
            first = 1'b0;
            prev = l;
            d = timg[{2'(c), l[25:0]}];
            for (int j = 0; j < 16; j++) begin
                if ((d[32 * j +: 32] & cfg_vmask) != 0) begin
                    if (run == 0) begin cl = l[25:0]; co = 4'(j); end
                    run++;
                end else begin
                    if (bounded && run > len) begin len = run; s_line = cl; s_off = co; end
                    run = 0;
                    bounded = 1'b1;
                end
            end
        end
    endtask

    // a key matching none of the walked cells: the walk then ends at the first empty cell
    function automatic logic [31:0] absent_key(input logic [31:0] seed);
        return (xs32(seed ^ 32'h6a09_e667) | 32'h8000_0000) & ~cfg_vmask;
    endfunction

    task automatic layout_extras();
        logic [25:0]  sl;
        logic [3:0]   so;
        int           len;
        logic [31:0]  t, key, kk;
        logic [15:0]  ce;
        bit           o;
        logic [511:0] d;
        longint       sv_lines, sv_ovrs;
        int           tries;
        for (int c = 0; c < 4; c++) begin
            longest_run(c, sl, so, len);
            if (len < 2) $fatal(1, "layout ch %0d: no run found", c);
            if (c == 2 && len != 38) $fatal(1, "layout ch 2: longest run %0d cells, expected the 38-cell run", len);
            kk = 32'(c);
            key = absent_key(kk);
            sv_lines = ex_lines[c];
            sv_ovrs = ex_ovrs[c];
            add_req(c, sl, so, key, t, ce, o);
            tries = 0;
            while (t != 0 || ce != 16'(len + 1)) begin             // a key of the run: undo, try another
                n_rq[c]--;
                ex_lines[c] = sv_lines;
                ex_ovrs[c] = sv_ovrs;
                tries++;
                if (tries > 64) $fatal(1, "layout ch %0d: no absent key in 64 tries", c);
                kk = kk + 32'd17;
                key = absent_key(kk);
                add_req(c, sl, so, key, t, ce, o);
            end
            if (o) $fatal(1, "layout ch %0d: run probe overran", c);
            // the run's last key
            begin
                int cell_i;
                logic [25:0] ll;
                cell_i = int'(so) + len - 1;
                ll = sl + 26'(cell_i / 16);
                d = timg[{2'(c), ll}];
                key = d[32 * (cell_i % 16) +: 32] & ~cfg_vmask;
                add_req(c, sl, so, key, t, ce, o);
                if (t == 0 || int'(ce) > len) $fatal(1, "layout ch %0d: last-key probe gives taxon 0 or %0d cells", c, ce);
            end
            $display("layout ch %0d: longest run %0d cells from local line 0x%h off %0d", c, len, sl, so);
        end
    endtask

    // the fault image: the last OV = 4 lines of every slice occupied, non-matching
    task automatic layout_fault();
        logic [511:0] d;
        logic [26:0]  s;
        logic [31:0]  key;
        clear_reqs();
        for (int c = 0; c < 4; c++) begin
            s = cfg_s[c];
            for (int k = 1; k <= 4; k++) begin
                for (int j = 0; j < 16; j++)
                    d[32 * j +: 32] = ((32'h0abc_0000 + 32'(k * 16 + j)) << 6) | 32'h1;
                poke(c, 26'(s - 27'(k)), d & {16{32'hffff_ffc0 | cfg_vmask}});
            end
            key = 32'h7fff_ff00 & ~cfg_vmask;
            add_dir(c, 26'(s - 27'd4), 4'd0, key, 32'd0, 64, 1'b1, "fault: S-4 off 0 walks into S");
            add_dir(c, 26'(s - 27'd1), 4'd15, key, 32'd0, 1, 1'b1, "fault: S-1 off 15");
            add_dir(c, 26'(s), 4'd0, key, 32'd0, 0, 1'b1, "fault: at S");
            add_dir(c, 26'(s - 27'd2), 4'd7, key, 32'd0, 25, 1'b1, "fault: S-2 off 7");
        end
    endtask

    // ------------------------------------------------------------------ the synthetic directed image (S = 8)
    function automatic logic [31:0] kc(input int k, input int v);   // a cell: key k, value v (VMASK 0x3f)
        return (32'(k) << 6) | 32'(v);
    endfunction

    task automatic directed_setup();
        logic [511:0] d;
        timg.delete();
        clear_reqs();
        cfg_vmask = 32'h0000_003f;
        for (int c = 0; c < 4; c++) begin
            cfg_s[c] = 27'd8;
            cfg_base[c] = {2'(c), 32'h0040_0000} + 34'(c * 64 * 1024);
            bfm_clear(c);
            // line 0: cells 0-14 empty, cell 15 key 0xA value 5
            d = '0; d[32 * 15 +: 32] = kc(32'hA, 5); poke(c, 26'd0, d);
            // line 1: all occupied, keys 0x100+j values j+1
            for (int j = 0; j < 16; j++) d[32 * j +: 32] = kc(32'h100 + j, j + 1);
            poke(c, 26'd1, d);
            // line 2: cell 0 key 0x2FF value 0 (empty), the rest occupied, keys 0x200+j
            for (int j = 0; j < 16; j++) d[32 * j +: 32] = kc(32'h200 + j, 20 + j);
            d[31:0] = kc(32'h2FF, 0);
            poke(c, 26'd2, d);
            // line 3: cells 0-14 occupied keys 0x300+j, cell 15 empty
            for (int j = 0; j < 16; j++) d[32 * j +: 32] = kc(32'h300 + j, 40 + j);
            d[32 * 15 +: 32] = '0;
            poke(c, 26'd3, d);
            // lines 4-7: all occupied, keys 0x100*l + j
            for (int l = 4; l < 8; l++) begin
                for (int j = 0; j < 16; j++) d[32 * j +: 32] = kc(32'h100 * l + j, 1 + j + l);
                poke(c, 26'(l), d);
            end
        end
    endtask

    // the synthetic directed list: one add_dir call in a loop (each call site inlines the reference walk)
    typedef struct {
        logic [25:0] line;
        logic [3:0]  off;
        logic [31:0] key;
        logic [31:0] taxon;
        int          cells;
        bit          ovr;
    } dir_t;
    localparam int ND = 17;
    dir_t  dl [ND];
    string dn [ND];
    initial begin : p_dir_table
        logic [31:0] ab;
        ab = 32'h3FFFF << 6;                     // a key in no cell
        dl[0] = '{26'd0, 4'd15, kc(32'hA, 0), 32'd5, 1, 1'b0}; dn[0] = "off 15 hit (ends at the line's last cell)";
        dl[1] = '{26'd0, 4'd15, ab, 32'd0, 18, 1'b0}; dn[1] = "off 15 miss through line 1 to line 2 cell 0";
        dl[2] = '{26'd0, 4'd15, kc(32'h105, 0), 32'd6, 7, 1'b0}; dn[2] = "off 15, hit in the next line";
        dl[3] = '{26'd0, 4'd3, ab, 32'd0, 1, 1'b0}; dn[3] = "empty home cell";
        dl[4] = '{26'd3, 4'd0, ab, 32'd0, 16, 1'b0}; dn[4] = "run ends at the empty last cell of the line";
        dl[5] = '{26'd3, 4'd0, kc(32'h30E, 0), 32'd54, 15, 1'b0}; dn[5] = "hit at cell 14";
        dl[6] = '{26'd1, 4'd0, kc(32'h10F, 0), 32'd16, 16, 1'b0}; dn[6] = "hit at cell 15 (no continuation)";
        dl[7] = '{26'd1, 4'd4, kc(32'h205, 0), 32'd0, 13, 1'b0}; dn[7] = "empty (line 2 cell 0) before the match";
        dl[8] = '{26'd2, 4'd0, kc(32'h2FF, 0), 32'd0, 1, 1'b0}; dn[8] = "value-0 cell whose key matches";
        dl[9] = '{26'd2, 4'd0, kc(32'h205, 0), 32'd0, 1, 1'b0}; dn[9] = "empty home cell, match behind it";
        dl[10] = '{26'd4, 4'd5, ab, 32'd0, 59, 1'b1}; dn[10] = "walk 4..7 = S-1, then S: overrun";
        dl[11] = '{26'd7, 4'd15, ab, 32'd0, 1, 1'b1}; dn[11] = "S-1 off 15, then S: overrun";
        dl[12] = '{26'd7, 4'd15, kc(32'h70F, 0), 32'd23, 1, 1'b0}; dn[12] = "hit at cell 15 of line S-1";
        dl[13] = '{26'd6, 4'd0, kc(32'h70F, 0), 32'd23, 32, 1'b0}; dn[13] = "hit at the last cell of the slice";
        dl[14] = '{26'd8, 4'd0, ab, 32'd0, 0, 1'b1}; dn[14] = "request at S: no read";
        dl[15] = '{26'h3FF_FFFF, 4'd15, ab, 32'd0, 0, 1'b1}; dn[15] = "request at 2^26-1 > S: no read";
        dl[16] = '{26'd5, 4'd2, kc(32'h603, 0), 32'd10, 18, 1'b0}; dn[16] = "two lines, hit at cell 3";
    end

    task automatic directed_list(input int c);
        for (int i = 0; i < ND; i++)
            add_dir(c, dl[i].line, dl[i].off, dl[i].key, dl[i].taxon, dl[i].cells, dl[i].ovr, dn[i]);
    endtask

    // S = 2^26: the continuation off the last local line must not wrap. Also run with an illegal S > 2^26 (km_csr is to
    // refuse it, Task 10): a line >= 2^26 still overruns, never a read of a truncated line.
    task automatic maxslice_setup(input logic [26:0] s);
        logic [511:0] d;
        timg.delete();
        clear_reqs();
        cfg_vmask = 32'h0000_003f;
        for (int c = 0; c < 4; c++) begin
            cfg_s[c] = s;
            cfg_base[c] = {2'(c), 32'h0};
            bfm_clear(c);
            for (int j = 0; j < 16; j++) d[32 * j +: 32] = kc(32'h900 + j, 3 + j);
            poke(c, 26'h3FF_FFFF, d);
            poke(c, 26'h3FF_FFFE, d);
            poke(c, 26'd0, '0);      // a wrapped continuation would end here with cells 17, not overrun
            add_dir(c, 26'h3FF_FFFF, 4'd0, 32'h3FFFF << 6, 32'd0, 16, 1'b1, "max slice: walk off line 2^26-1");
            add_dir(c, 26'h3FF_FFFE, 4'd8, 32'h3FFFF << 6, 32'd0, 24, 1'b1, "max slice: 2^26-2 off 8");
            add_dir(c, 26'h3FF_FFFF, 4'd0, kc(32'h903, 0), 32'd6, 4, 1'b0, "max slice: hit in line 2^26-1");
        end
    endtask

    // a 4,192-line walk: cells saturate
    task automatic saturate_setup();
        logic [511:0] d;
        timg.delete();
        clear_reqs();
        cfg_vmask = 32'h0000_003f;
        for (int c = 0; c < 4; c++) begin
            cfg_s[c] = 27'd4200;
            cfg_base[c] = {2'(c), 32'h1000_0000};
            bfm_clear(c);
            for (int l = 8; l < 4200; l++) begin
                for (int j = 0; j < 16; j++) d[32 * j +: 32] = kc(32'h1000 + j + 16 * (l % 64), 1);
                poke(c, 26'(l), d);
            end
            add_dir(c, 26'd8, 4'd0, 32'h3FFFF << 6, 32'd0, 65535, 1'b1, "4192-line walk, cells saturate");
        end
    endtask

    // ------------------------------------------------------------------ main sequence
    initial begin
        string       mname;
        rst_n = 1'b0; bfm_rst_n = 1'b0; clr = 1'b0; run_go = 1'b0; hold_res = 1'b0; rr_pm = 1000; vp_pm = 875;
        cfg_vmask = '0;
        for (int c = 0; c < 4; c++) begin cfg_base[c] = '0; cfg_s[c] = '0; n_rq[c] = 0; end
        for (int m = 0; m < 4; m++) begin
            for (int sd = 0; sd < 2; sd++) begin
                mname = $sformatf("M%0d seed %0d", m, sd);
                // reset probes and memories, new service model
                rst_n = 1'b0; bfm_rst_n = 1'b0;
                for (int c = 0; c < 4; c++) bfm_cfg(c, 32'(1000 * m + 10 * sd + c + 1), m);
                rr_pm = (sd == 0) ? 1000 : 750;
                repeat (4) @(negedge clk);
                rst_n = 1'b1; bfm_rst_n = 1'b1;
                @(negedge clk);
                for (int d = 0; d < NDB; d++) begin
                    setup_db(d);
                    if (DB_SET[d] == "layout") layout_extras();
                    run_phase($sformatf("%s %s/%s (%0d probe.txt rows)", mname, DB_SET[d], DB_NAME[d], n_rows_used),
                              m != 0 && d == 0);
                    if (DB_SET[d] == "layout") begin
                        layout_fault();
                        run_phase($sformatf("%s layout fault image", mname), 1'b0);
                    end
                end
                directed_setup();
                for (int r = 0; r < REP_D; r++) for (int c = 0; c < 4; c++) directed_list(c);
                run_phase($sformatf("%s directed x%0d", mname, REP_D), 1'b0);
                // RRESP: SLVERR on ch 1 line 1 and ch 3 line 5 (each walked by several directed probes): results as
                // read, rresp_err set on those channels only; the next phase's clr must clear it
                clear_reqs();
                for (int c = 0; c < 4; c++) directed_list(c);
                g_ch[1].u_bfm.inject_slverr(1'b1, cfg_base[1][33:6] + 28'd1);
                g_ch[3].u_bfm.inject_slverr(1'b1, cfg_base[3][33:6] + 28'd5);
                run_phase($sformatf("%s directed, SLVERR on ch 1 and 3", mname), 1'b0, 4'b1010);
                g_ch[1].u_bfm.inject_slverr(1'b0, '0);
                g_ch[3].u_bfm.inject_slverr(1'b0, '0);
                // results held back until all 64 contexts sit in the result FIFOs, then released
                clear_reqs();
                for (int r = 0; r < REP_D; r++) for (int c = 0; c < 4; c++) directed_list(c);
                run_phase($sformatf("%s directed, results held until the pool is full", mname), 1'b1, 4'b0000, 1'b1);
                if (m == 0 && sd == 0) begin
                    // latency of a one-line probe with nothing else in flight (M0: memory latency 20)
                    clear_reqs();
                    directed_list(0);
                    n_rq[0] = 1;
                    ex_lines[0] = 1;
                    ex_ovrs[0] = 0;
                    vp_pm = 1000;
                    run_phase("M0 single one-line probe (latency)", 1'b0);
                    lat_min_m0 = g_ch[0].lat_min;
                    vp_pm = 875;
                end
                maxslice_setup(27'h400_0000);
                run_phase($sformatf("%s max slice", mname), 1'b0);
                maxslice_setup(27'h400_0005);
                run_phase($sformatf("%s illegal S = 2^26 + 5", mname), 1'b0);
                if (m == 0) begin
                    saturate_setup();
                    run_phase($sformatf("%s 4192-line walk", mname), 1'b0);
                end
            end
        end
        $display("summary: %0d phases, %0d lookups, %0d lines, hwm max %0d, %0d stalled-result cycles checked stable, one-line latency under M0 (rlat 20) %0d cycles, mean latency %0d cycles",
                 n_phases, tot_lookups, tot_lines, hwm_max,
                 g_ch[0].n_stall_chk + g_ch[1].n_stall_chk + g_ch[2].n_stall_chk + g_ch[3].n_stall_chk, lat_min_m0,
                 lat_mean_den == 0 ? 0 : lat_mean_num / lat_mean_den);
        $display("longest phase %0d cycles (budget of a phase handshake: %0d)", ph_longest, PH_BUDGET);
        $display("PASS tb_km_probe %0d lookups, 4 models x 2 seeds, overrun directed", tot_lookups);
        $finish;
    end
endmodule
// verilator lint_on UNUSEDSIGNAL

`default_nettype wire
