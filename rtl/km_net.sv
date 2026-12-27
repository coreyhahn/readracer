// SPDX-License-Identifier: Apache-2.0
// km_net: the lookup network between the lanes and the four probe engines. Spec: docs/rtl.md §2.1 (km_home, km_net),
// §2.2 (issue_t -> preq_t -> pres_t -> lret_t), §4.2 (home, channel, local line), §6.4 (deadlock rules), §11.2.
//
//   Requests. Each lane's issue link (issue_t {hc, tag}) enters through a km_skid. Home unit h (NHM of them) serves
//   lanes h*LPH .. h*LPH + LPH - 1 (LPH = NLANE / NHM; 4 at NL 16) with an LPH:1 round-robin; it computes the home
//   cell, keyfield, channel and local line (km_home, tag {lane, tag} = RT_W 9 bits). Its output goes to the per-pair
//   FIFO (h, channel) (km_fifo, PAIR_DEPTH); channel c takes one request per cycle from its NHM pair FIFOs by an
//   NHM:1 round-robin into a km_skid whose registered outputs are the probe's request port (req_*: km_probe's
//   req_valid / req_ready / req_local_line / req_off / req_keyfield / req_tag, so Task 10 plugs km_probe in
//   unchanged). A home unit's output waits only for the pair FIFO of its head's channel.
//
//   Results. Each probe's result port (res_*) enters through a km_skid (all-flop outputs; this also cuts km_probe's
//   combinational 2:1 result mux, task-4-report). The skid head names its lane (res_tag[RT_W-1:TAG_W]); lane L takes
//   one result per cycle from the channels whose head names it, by an NCH:1 round-robin, into a register: ret_valid /
//   ret (lret_t {tag, taxon, overrun}) one cycle later. The lane always accepts (km_replay's result RAM), so nothing
//   on the lane side can hold a result.
//
//   Deadlock freedom of the result return (rtl.md §6.4; km_probe holds a context until its result is taken). A
//   result at channel c's skid head names exactly one lane; that lane's arbiter grants every cycle to some requesting
//   channel and its round-robin pointer moves past the granted one, so the head is taken within NCH cycles. The
//   grant depends only on the skid heads and the arbiter pointers: no request-side state (lane issue FIFOs, tag
//   rings, home units, pair FIFOs, req_ready) appears in the result path. So every probe result is taken within a
//   bounded time whatever the request side does, every context returns, and a probe's req_ready (which falls only
//   while its contexts are all held) rises again. tb_km_lane checks both: a presented result waits at most
//   RES_STALL_MAX cycles, and request freezes of 2,000 cycles (every req_ready 0, lanes waiting on the request side)
//   end with every probe's results all delivered.
//
//   Latency (no contention): lane issue -> skid 1 -> arbiter into km_home -> 15 -> pair FIFO 1 -> arbiter into the
//   channel skid 1 -> req_valid: about 18 cycles; res -> skid 1 -> lane register 1: 2 cycles.
//   CSRs (cfg_c, cfg_m, cfg_vmask, cfg_first_line = {L3, L2, L1}) are static while items are in flight (km_home).
//   res_cells is not forwarded (TB / debug field of pres_t; lret_t has no cells).

`default_nettype none

module km_net
    import km_pkg::*;
#(
    parameter int NLANE      = NL,
    parameter int NHM        = NHOME,
    parameter int PAIR_DEPTH = 4
) (
    input  wire                         clk,
    input  wire                         rst_n,
    // configuration (static while BUSY)
    input  wire  [31:0]                 cfg_c,
    input  wire  [63:0]                 cfg_m,
    input  wire  [31:0]                 cfg_vmask,
    input  wire  [2:0][LINE_W-1:0]      cfg_first_line,     // [0] = L1, [1] = L2, [2] = L3
    // lanes: lookup issue
    input  wire  [NLANE-1:0]            iss_valid,
    output logic [NLANE-1:0]            iss_ready,
    input  wire issue_t [NLANE-1:0]     iss,
    // lanes: lookup result (always accepted)
    output logic [NLANE-1:0]            ret_valid,
    output lret_t [NLANE-1:0]           ret,
    // probes, per channel: km_probe's request port
    output logic [NCH-1:0]              req_valid,
    input  wire  [NCH-1:0]              req_ready,
    output logic [NCH-1:0][LLINE_W-1:0] req_local_line,
    output logic [NCH-1:0][OFF_W-1:0]   req_off,
    output logic [NCH-1:0][31:0]        req_keyfield,
    output logic [NCH-1:0][RT_W-1:0]    req_tag,
    // probes, per channel: km_probe's result port
    input  wire  [NCH-1:0]              res_valid,
    output logic [NCH-1:0]              res_ready,
    input  wire  [NCH-1:0][RT_W-1:0]    res_tag,
    input  wire  [NCH-1:0][TAXON_W-1:0] res_taxon,
    input  wire  [NCH-1:0][CELLS_W-1:0] res_cells,
    input  wire  [NCH-1:0]              res_overrun
);
    localparam int LPH  = NLANE / NHM;                 // lanes per home unit
    localparam int LPH_W = (LPH > 1) ? $clog2(LPH) : 1;
    localparam int NHM_W = (NHM > 1) ? $clog2(NHM) : 1;

    if (NLANE < 1 || NLANE > (1 << LANE_W) || NHM < 1 || NLANE % NHM != 0) begin : g_bad_param
        $error("km_net: need 1 <= NLANE <= 2^LANE_W and NHM dividing NLANE");
    end

    // request to a probe without the routing field
    typedef struct packed {
        logic [LLINE_W-1:0] local_line;
        logic [OFF_W-1:0]   off;
        logic [31:0]        keyfield;
        ptag_t              rt;
    } pq_t;

    // ============================================================================================ requests
    // lane issue skids
    logic [NLANE-1:0]   is_valid, is_ready;
    issue_t             is_data [NLANE];
    for (genvar l = 0; l < NLANE; l++) begin : g_iss
        km_skid #(.WIDTH($bits(issue_t))) u_skid (
            .clk, .rst_n,
            .in_valid(iss_valid[l]), .in_ready(iss_ready[l]), .in_data(iss[l]),
            .out_valid(is_valid[l]), .out_ready(is_ready[l]), .out_data(is_data[l]));
    end

    // per home unit: LPH:1 round-robin, km_home, demux into the pair FIFOs
    logic [NCH-1:0]     pf_valid [NHM];
    logic [NCH-1:0]     pf_ready [NHM];
    pq_t                pf_data  [NHM][NCH];

    for (genvar h = 0; h < NHM; h++) begin : g_home
        logic [LPH_W-1:0]   rr;
        logic [LPH-1:0]     rq, gnt;
        logic               h_in_ready, h_in_valid;
        logic [63:0]        h_in_hc;
        ptag_t              h_in_tag;
        logic               h_out_valid, h_out_ready;
        logic [1:0]         h_ch;
        logic [LLINE_W-1:0] h_ll;
        logic [OFF_W-1:0]   h_off;
        logic [31:0]        h_kf, h_home;
        ptag_t              h_tag;
        logic [NCH-1:0]     pq_in_ready;

        always_comb begin
            logic found;
            found = 1'b0;
            gnt = '0;
            h_in_hc = '0;
            h_in_tag = '0;
            for (int k = 0; k < LPH; k++) rq[k] = is_valid[h * LPH + k];
            for (int k = 0; k < LPH; k++) begin
                int i;
                i = (int'(rr) + k) % LPH;
                if (!found && rq[i]) begin
                    found = 1'b1;
                    gnt[i] = h_in_ready;
                    h_in_hc = is_data[h * LPH + i].hc;
                    h_in_tag.lane = LANE_W'(h * LPH + i);
                    h_in_tag.tag = is_data[h * LPH + i].tag;
                end
            end
            h_in_valid = found;
        end
        for (genvar k = 0; k < LPH; k++) begin : g_rdy
            assign is_ready[h * LPH + k] = gnt[k];
        end

        always_ff @(posedge clk) begin
            if (!rst_n) begin
                rr <= '0;
            end else if (h_in_valid && h_in_ready) begin
                for (int k = 0; k < LPH; k++)
                    if (gnt[k]) rr <= LPH_W'((k + 1) % LPH);
            end
        end

        km_home #(.T(RT_W)) u_home (
            .clk, .rst_n,
            .C(cfg_c), .M(cfg_m), .VMASK(cfg_vmask),
            .L1(cfg_first_line[0]), .L2(cfg_first_line[1]), .L3(cfg_first_line[2]),
            .in_valid(h_in_valid), .in_ready(h_in_ready), .in_hc(h_in_hc), .in_tag(h_in_tag),
            .out_valid(h_out_valid), .out_ready(h_out_ready), .out_home(h_home), .out_channel(h_ch),
            .out_local_line(h_ll), .out_off(h_off), .out_keyfield(h_kf), .out_tag(h_tag));

        assign h_out_ready = pq_in_ready[h_ch];

        for (genvar c = 0; c < NCH; c++) begin : g_pair
            pq_t pin;
            assign pin.local_line = h_ll;
            assign pin.off        = h_off;
            assign pin.keyfield   = h_kf;
            assign pin.rt         = h_tag;
            km_fifo #(.WIDTH($bits(pq_t)), .DEPTH(PAIR_DEPTH)) u_pair (
                .clk, .rst_n,
                .in_valid(h_out_valid && h_ch == 2'(c)), .in_ready(pq_in_ready[c]), .in_data(pin),
                .out_valid(pf_valid[h][c]), .out_ready(pf_ready[h][c]), .out_data(pf_data[h][c]),
                // verilator lint_off PINCONNECTEMPTY
                .count());
                // verilator lint_on PINCONNECTEMPTY
        end

        // verilator lint_off UNUSEDSIGNAL
        wire unused_home = ^h_home;      // the home cell itself: probes need local_line and off only
        // verilator lint_on UNUSEDSIGNAL
    end

    // per channel: NHM:1 round-robin over the pair FIFOs into the request skid
    for (genvar c = 0; c < NCH; c++) begin : g_chan
        logic [NHM_W-1:0] rr;
        logic [NHM-1:0]   gnt;
        logic             sk_in_valid, sk_in_ready;
        pq_t              sk_in, sk_out;

        always_comb begin
            logic found;
            found = 1'b0;
            gnt = '0;
            sk_in = '0;
            for (int k = 0; k < NHM; k++) begin
                logic [NHM_W-1:0] h;
                h = NHM_W'((int'(rr) + k) % NHM);
                if (!found && pf_valid[h][c]) begin
                    found = 1'b1;
                    gnt[h] = sk_in_ready;
                    sk_in = pf_data[h][c];
                end
            end
            sk_in_valid = found;
        end
        for (genvar h = 0; h < NHM; h++) begin : g_rdy
            assign pf_ready[h][c] = gnt[h];
        end

        always_ff @(posedge clk) begin
            if (!rst_n) begin
                rr <= '0;
            end else if (sk_in_valid && sk_in_ready) begin
                for (int k = 0; k < NHM; k++)
                    if (gnt[k]) rr <= NHM_W'((k + 1) % NHM);
            end
        end

        km_skid #(.WIDTH($bits(pq_t))) u_req (
            .clk, .rst_n,
            .in_valid(sk_in_valid), .in_ready(sk_in_ready), .in_data(sk_in),
            .out_valid(req_valid[c]), .out_ready(req_ready[c]), .out_data(sk_out));
        assign req_local_line[c] = sk_out.local_line;
        assign req_off[c]        = sk_out.off;
        assign req_keyfield[c]   = sk_out.keyfield;
        assign req_tag[c]        = sk_out.rt;
    end

    // ============================================================================================ results
    typedef struct packed {
        ptag_t              rt;
        logic [TAXON_W-1:0] taxon;
        logic               overrun;
    } rs_t;

    logic [NCH-1:0] rs_valid, rs_ready;
    rs_t            rs_data [NCH];
    for (genvar c = 0; c < NCH; c++) begin : g_res
        rs_t rin;
        assign rin.rt      = res_tag[c];
        assign rin.taxon   = res_taxon[c];
        assign rin.overrun = res_overrun[c];
        km_skid #(.WIDTH($bits(rs_t))) u_res (
            .clk, .rst_n,
            .in_valid(res_valid[c]), .in_ready(res_ready[c]), .in_data(rin),
            .out_valid(rs_valid[c]), .out_ready(rs_ready[c]), .out_data(rs_data[c]));
    end

    // per lane: NCH:1 round-robin over the skid heads that name it, into the lane's result register
    logic [NCH-1:0] lgnt [NLANE];            // lane L takes channel c's head
    for (genvar l = 0; l < NLANE; l++) begin : g_ret
        logic [CH_W-1:0] rr;
        logic            found;
        logic [CH_W-1:0] sel;
        always_comb begin
            found = 1'b0;
            sel = '0;
            lgnt[l] = '0;
            for (int k = 0; k < NCH; k++) begin
                logic [CH_W-1:0] c;
                c = rr + CH_W'(k);                       // NCH = 2^CH_W: wraps
                if (!found && rs_valid[c] && int'(rs_data[c].rt.lane) == l) begin
                    found = 1'b1;
                    sel = c;
                    lgnt[l][c] = 1'b1;
                end
            end
        end
        always_ff @(posedge clk) begin
            if (!rst_n) begin
                rr <= '0;
                ret_valid[l] <= 1'b0;
            end else begin
                ret_valid[l] <= found;
                if (found) rr <= sel + CH_W'(1);
            end
            ret[l].tag     <= rs_data[sel].rt.tag;
            ret[l].taxon   <= rs_data[sel].taxon;
            ret[l].overrun <= rs_data[sel].overrun;
        end
    end

    always_comb begin
        for (int c = 0; c < NCH; c++) begin
            rs_ready[c] = 1'b0;
            for (int l = 0; l < NLANE; l++) rs_ready[c] = rs_ready[c] | lgnt[l][c];
        end
    end

`ifndef SYNTHESIS
    // a result naming a lane this network does not have would sit at its skid head for ever
    always_ff @(posedge clk) begin
        for (int c = 0; c < NCH; c++)
            if (rst_n && rs_valid[c] && int'(rs_data[c].rt.lane) >= NLANE)
                $fatal(1, "km_net: channel %0d result for lane %0d (NLANE %0d)", c, rs_data[c].rt.lane, NLANE);
    end
`endif

    // verilator lint_off UNUSEDSIGNAL
    wire unused_ok = ^res_cells;
    // verilator lint_on UNUSEDSIGNAL

endmodule

`default_nettype wire
