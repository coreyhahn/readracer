// SPDX-License-Identifier: Apache-2.0
// Provenance: the AXI4-Lite handshake (independent AW / W latches, single outstanding, read data the cycle after the AR
//   handshake, 0xDEADC0DE for an unmapped address) follows rtl/km_csr.sv of this core. kmer Gate 2 Task 3.
// km_buf: memory-mapped ring adapter between the host's XDMA and km_top's streams. Spec: docs/rtl.md §13.2.
//
//   host write -> input ring (2^IN_LG beats of 32 B) -> o_t* -> km_top      km_top -> i_t* -> output ring -> host read
//
// AXI4 SLAVE (22-bit address, 256-bit, INCR, no ID). Never waits on ring state: AW and AR go through register slices, a
//   write beat waits only for its AW and for one of 8 B credits, a read beat for one of 16 R credits, both returned by
//   the host's own BREADY / RREADY. The region is checked per beat. SLVERR + AXI_ERR: a write outside the input ring, a
//   read outside the output ring (data 0), a burst that is not INCR / 32 B / 32 B aligned, a beat with a partial strobe.
//   A refused write beat is neither written nor counted; the good beats of the same burst are. WLAST ends a write burst
//   (AWLEN is not looked at). IN_WR counts a beat at the edge that puts it in the RAM, and B follows it.
// INPUT STREAM. A beat is read only while a batch count is active and it lies below IN_HEAD; with no count, beats wait,
//   in LOOPBACK too. IN_TAIL counts o_t handshakes, not RAM reads, so the space of a prefetched beat is not given back
//   early. o_tkeep is all ones: km_top takes byte positions from the framing (§2.5). A batch occupies its queue entry
//   until its last beat is taken, so at most 4 batches are outstanding, the active one included; IN_ACTIVE = there is one.
// OUTPUT STREAM. `used` = beats accepted - beats the host released; i_tready = used < 2^OUT_LG. OUT_HEAD moves at the
//   edge that puts the beat in the RAM; LAST_HEAD, LAST_INFO and TLASTS move at that same edge.
// FLUSH. Starts when eng_aborting is 1. An offered o_t beat stays until taken, then nothing is offered; i_tready is 1
//   whatever the ring holds and the beats are dropped. Ends after 16 consecutive cycles with eng_aborting = 0 and
//   i_tvalid = 0. The 16 cycles are counted only from the fall of eng_aborting, because a closing beat can still be in
//   the slices then. The end zeroes every pointer, count, the queue, the sticky bits and LOOPBACK. A register
//   write that takes effect during the flush is lost. AXI beats are accepted throughout; one that lands after the
//   end counts in IN_WR again, hence the host's second ABORT (§13.4).
// LOOPBACK. The input stream goes to the output ring; o_tvalid = 0 and i_tready = 0 (1 in a flush).
// AXI-LITE. Always responds. A write with a partial WSTRB is ignored and answered SLVERR; every other access is OKAY; a
//   write to a read-only or unlisted offset is ignored. BVALID comes after the write took effect. WR_LAG only flags:
//   the doorbell is accepted. A write of KB_CTRL that does not change LOOPBACK is not a change and is never refused.
// PTR_INIT: value of the free-running pointers after a reset (a test hook for the 2^32 wrap); a flush sets them to 0.
`default_nettype none

module km_buf
    import km_buf_pkg::*;
#(
    parameter int          IN_LG    = 16,
    parameter int          OUT_LG   = 15,
    parameter logic [31:0] PTR_INIT = 32'd0
) (
    input  wire          clk,
    input  wire          rst_n,
    // AXI4-Lite
    input  wire  [11:0]  s_axil_awaddr,
    input  wire          s_axil_awvalid,
    output logic         s_axil_awready,
    input  wire  [31:0]  s_axil_wdata,
    input  wire  [3:0]   s_axil_wstrb,
    input  wire          s_axil_wvalid,
    output logic         s_axil_wready,
    output logic [1:0]   s_axil_bresp,
    output logic         s_axil_bvalid,
    input  wire          s_axil_bready,
    input  wire  [11:0]  s_axil_araddr,
    input  wire          s_axil_arvalid,
    output logic         s_axil_arready,
    output logic [31:0]  s_axil_rdata,
    output logic [1:0]   s_axil_rresp,
    output logic         s_axil_rvalid,
    input  wire          s_axil_rready,
    // AXI4
    input  wire  [21:0]  s_axi_awaddr,
    input  wire  [7:0]   s_axi_awlen,
    input  wire  [2:0]   s_axi_awsize,
    input  wire  [1:0]   s_axi_awburst,
    input  wire          s_axi_awvalid,
    output logic         s_axi_awready,
    input  wire  [255:0] s_axi_wdata,
    input  wire  [31:0]  s_axi_wstrb,
    input  wire          s_axi_wlast,
    input  wire          s_axi_wvalid,
    output logic         s_axi_wready,
    output logic [1:0]   s_axi_bresp,
    output logic         s_axi_bvalid,
    input  wire          s_axi_bready,
    input  wire  [21:0]  s_axi_araddr,
    input  wire  [7:0]   s_axi_arlen,
    input  wire  [2:0]   s_axi_arsize,
    input  wire  [1:0]   s_axi_arburst,
    input  wire          s_axi_arvalid,
    output logic         s_axi_arready,
    output logic [255:0] s_axi_rdata,
    output logic [1:0]   s_axi_rresp,
    output logic         s_axi_rlast,
    output logic         s_axi_rvalid,
    input  wire          s_axi_rready,
    // to the engine (s_axis of km_top)
    output logic [255:0] o_tdata,
    output logic [31:0]  o_tkeep,
    output logic         o_tlast,
    output logic         o_tvalid,
    input  wire          o_tready,
    // from the engine (m_axis of km_top)
    input  wire  [255:0] i_tdata,
    input  wire  [31:0]  i_tkeep,
    input  wire          i_tlast,
    input  wire          i_tvalid,
    output logic         i_tready,
    input  wire          eng_aborting
);
    localparam logic [31:0] IN_BEATS = 32'd1 << IN_LG;
    localparam logic [2:0]  SIZE_32B = 3'd5;
    localparam logic [1:0]  B_INCR   = 2'b01;
    localparam logic [1:0]  OKAY     = 2'b00;
    localparam logic [1:0]  SLVERR   = 2'b10;

    if (IN_LG != 16 || OUT_LG != 15) begin : g_bad_lg
        $error("km_buf: the address map (docs/rtl.md §13.2) fixes IN_LG 16 and OUT_LG 15");
    end

    wire unused_ok = &{1'b0, s_axi_awlen, s_axil_awaddr[1:0], s_axil_araddr[1:0]};

    // -------------------------------------------------------------------------------------------- state
    logic [31:0] in_head, in_tail, in_rd, in_wr;     // handed over / taken / read from the RAM / written
    logic [31:0] ow, out_head, out_tail, last_head;  // accepted / in the RAM / released / after the last tlast
    logic [31:0] tlasts;
    logic [5:0]  last_info;
    logic [15:0] batches;
    logic [2:0]  occ;                                // batches queued, the active one included
    logic        loopback;
    logic        st_db, st_batch, st_axi, st_lag, st_ctrl;
    logic        flushing, o_block, flush_end;
    logic [3:0]  idle_cnt;
    logic [OUT_LG:0] used;                           // beats accepted and not released, 0 .. 2^OUT_LG

    // -------------------------------------------------------------------------------------------- flush
    wire offer_hold = o_tvalid && !o_tready;
    assign flush_end = flushing && o_block && !eng_aborting && !i_tvalid && idle_cnt == 4'd15;

    always_ff @(posedge clk) begin
        if (!rst_n) begin
            flushing <= 1'b0;
            o_block  <= 1'b0;
            idle_cnt <= '0;
        end else begin
            if (eng_aborting)   flushing <= 1'b1;
            else if (flush_end) flushing <= 1'b0;
            if (flush_end)                                        o_block <= 1'b0;
            else if ((eng_aborting || flushing) && !offer_hold)   o_block <= 1'b1;
            if (!flushing || eng_aborting || i_tvalid || flush_end) idle_cnt <= '0;
            else if (idle_cnt != 4'd15)                             idle_cnt <= idle_cnt + 4'd1;
        end
    end

    // -------------------------------------------------------------------------------------------- AXI write
    logic         awq_v, awq_bad, w_act, w_bad, w_err;
    logic [16:0]  awq_a, w_a;                        // beat address: [16] = output half of the window
    logic [3:0]   b_cnt;                             // write bursts whose B is not taken yet, <= 8
    logic         w1_v, w2_v;
    logic [IN_LG-1:0] w1_a;
    logic [255:0] w1_d;
    logic [1:0]   be_v, be_e;                        // B responses beside the write pipeline
    logic         bq_err, bq_rdy, bq_v;
    logic [3:0]   bq_count;

    wire aw_bad  = s_axi_awsize != SIZE_32B || s_axi_awburst != B_INCR || s_axi_awaddr[4:0] != '0;
    wire w_fire  = s_axi_wvalid && s_axi_wready;
    wire w_good  = !w_bad && !w_a[16] && (&s_axi_wstrb);
    wire w_end   = w_fire && s_axi_wlast;
    wire aw_take = awq_v && (!w_act || w_end);
    wire b_fire  = s_axi_bvalid && s_axi_bready;

    km_skid #(.WIDTH(18)) u_aw (
        .clk, .rst_n, .in_valid(s_axi_awvalid), .in_ready(s_axi_awready), .in_data({aw_bad, s_axi_awaddr[21:5]}),
        .out_valid(awq_v), .out_ready(aw_take), .out_data({awq_bad, awq_a}));

    assign s_axi_wready = w_act && !b_cnt[3];

    always_ff @(posedge clk) begin
        if (!rst_n) begin
            w_act <= 1'b0;
            w_err <= 1'b0;
            b_cnt <= '0;
            w1_v  <= 1'b0;
            w2_v  <= 1'b0;
            be_v  <= '0;
        end else begin
            if (aw_take)    w_act <= 1'b1;
            else if (w_end) w_act <= 1'b0;
            if (w_end)       w_err <= 1'b0;
            else if (w_fire) w_err <= w_err || !w_good;
            b_cnt <= b_cnt + 4'(w_end) - 4'(b_fire);
            w1_v  <= w_fire && w_good;
            w2_v  <= w1_v;
            be_v  <= {be_v[0], w_end};
        end
        be_e <= {be_e[0], w_err || !w_good};
        if (aw_take) begin
            w_a   <= awq_a;
            w_bad <= awq_bad;
        end else if (w_fire) begin
            w_a <= w_a + 17'd1;
        end
        w1_a <= w_a[IN_LG-1:0];
        w1_d <= s_axi_wdata;
    end

    km_fifo #(.WIDTH(1), .DEPTH(8)) u_b (           // never full: b_cnt <= 8
        .clk, .rst_n, .in_valid(be_v[1]), .in_ready(bq_rdy), .in_data(be_e[1]),
        .out_valid(bq_v), .out_ready(s_axi_bready), .out_data(bq_err), .count(bq_count));
    assign s_axi_bvalid = bq_v;
    assign s_axi_bresp  = bq_err ? SLVERR : OKAY;

    // -------------------------------------------------------------------------------------------- AXI read
    logic         arq_v, arq_bad, r_act, r_bad;
    logic [16:0]  arq_a, r_a;
    logic [7:0]   arq_len, r_left;
    logic [4:0]   r_cred;                            // beats issued and not taken by the host, <= 16
    logic [3:0]   rp_v, rp_l, rp_e;                  // valid / last / error beside the RAM read (4 registers)
    logic [255:0] or_q;
    logic         rq_rdy, rq_err;
    logic [4:0]   rq_count;

    wire ar_bad  = s_axi_arsize != SIZE_32B || s_axi_arburst != B_INCR || s_axi_araddr[4:0] != '0;
    wire r_go    = r_act && !r_cred[4];
    wire r_ok    = !r_bad && r_a[16:15] == 2'b10;
    wire r_end   = r_go && r_left == 8'd0;
    wire ar_take = arq_v && (!r_act || r_end);
    wire r_fire  = s_axi_rvalid && s_axi_rready;

    km_skid #(.WIDTH(26)) u_ar (
        .clk, .rst_n, .in_valid(s_axi_arvalid), .in_ready(s_axi_arready),
        .in_data({ar_bad, s_axi_araddr[21:5], s_axi_arlen}),
        .out_valid(arq_v), .out_ready(ar_take), .out_data({arq_bad, arq_a, arq_len}));

    always_ff @(posedge clk) begin
        if (!rst_n) begin
            r_act  <= 1'b0;
            r_cred <= '0;
            rp_v   <= '0;
        end else begin
            if (ar_take)    r_act <= 1'b1;
            else if (r_end) r_act <= 1'b0;
            r_cred <= r_cred + 5'(r_go) - 5'(r_fire);
            rp_v   <= {rp_v[2:0], r_go};
        end
        rp_l <= {rp_l[2:0], r_left == 8'd0};
        rp_e <= {rp_e[2:0], !r_ok};
        if (ar_take) begin
            r_a    <= arq_a;
            r_bad  <= arq_bad;
            r_left <= arq_len;
        end else if (r_go) begin
            r_a    <= r_a + 17'd1;
            r_left <= r_left - 8'd1;
        end
    end

    km_fifo #(.WIDTH(258), .DEPTH(16)) u_r (        // never full: r_cred <= 16
        .clk, .rst_n, .in_valid(rp_v[3]), .in_ready(rq_rdy), .in_data({rp_e[3], rp_l[3], rp_e[3] ? 256'd0 : or_q}),
        .out_valid(s_axi_rvalid), .out_ready(s_axi_rready), .out_data({rq_err, s_axi_rlast, s_axi_rdata}),
        .count(rq_count));
    assign s_axi_rresp = rq_err ? SLVERR : OKAY;

    // -------------------------------------------------------------------------------------------- input stream
    logic [31:0]  bq [KB_QDEPTH];                    // batch counts
    logic [2:0]   bq_w, bq_f;                        // push / load pointers
    logic         f_act, f_one;                      // a count is active; its last beat is next
    logic [31:0]  f_left;
    logic [4:0]   s_cred;                            // beats read and not taken, <= 16
    logic [3:0]   sp_v, sp_l;
    logic [255:0] ir_q, s_data;
    logic         sq_rdy, sq_v, s_last;
    logic [4:0]   sq_count;
    logic         push_ok;                           // from the register block: queue `ap_h` as a batch count
    logic [31:0]  ap_h;

    wire f_go    = f_act && in_rd != in_head && !s_cred[4] && !flushing;
    wire s_valid = sq_v && !o_block;
    wire s_ready = loopback ? !used[OUT_LG] : o_tready;
    wire s_fire  = s_valid && s_ready;

    km_fifo #(.WIDTH(257), .DEPTH(16)) u_s (        // never full: s_cred <= 16; emptied by a flush
        .clk, .rst_n(rst_n && !o_block), .in_valid(sp_v[3]), .in_ready(sq_rdy), .in_data({sp_l[3], ir_q}),
        .out_valid(sq_v), .out_ready(s_ready && !o_block), .out_data({s_last, s_data}), .count(sq_count));

    assign o_tvalid = s_valid && !loopback;
    assign o_tdata  = s_data;
    assign o_tlast  = s_last;
    assign o_tkeep  = '1;

    always_ff @(posedge clk) begin
        if (!rst_n || flush_end) begin
            in_rd   <= rst_n ? 32'd0 : PTR_INIT;
            in_tail <= rst_n ? 32'd0 : PTR_INIT;
            bq_w    <= '0;
            bq_f    <= '0;
            f_act   <= 1'b0;
            s_cred  <= '0;
            sp_v    <= '0;
            batches <= '0;
            occ     <= '0;
        end else begin
            if (push_ok) bq_w <= bq_w + 3'd1;
            if (!f_act && bq_f != bq_w) begin
                f_act <= 1'b1;
                bq_f  <= bq_f + 3'd1;
            end else if (f_go && f_one) begin
                f_act <= 1'b0;
            end
            if (f_go) in_rd <= in_rd + 32'd1;
            sp_v   <= {sp_v[2:0], f_go};
            s_cred <= s_cred + 5'(f_go) - 5'(s_fire);
            if (s_fire) in_tail <= in_tail + 32'd1;
            if (s_fire && s_last) batches <= batches + 16'd1;
            occ <= occ + 3'(push_ok) - 3'(s_fire && s_last);
        end
        if (push_ok) bq[bq_w[1:0]] <= ap_h;
        if (!f_act) begin
            f_left <= bq[bq_f[1:0]];
            f_one  <= bq[bq_f[1:0]] == 32'd1;
        end else if (f_go) begin
            f_left <= f_left - 32'd1;
            f_one  <= f_left == 32'd2;
        end
        sp_l <= {sp_l[2:0], f_one};
    end

    km_buf_ram #(.LG(IN_LG)) u_iram (
        .clk, .wr_en(w1_v), .wr_addr(w1_a), .wr_data(w1_d),
        .rd_en(f_go), .rd_addr(in_rd[IN_LG-1:0]), .rd_data(ir_q));

    // -------------------------------------------------------------------------------------------- output stream
    logic              o1_v, o1_l, o2_v, o2_l;
    logic [OUT_LG-1:0] o1_a;
    logic [255:0]      o1_d;
    logic [31:0]       o1_k;
    logic [5:0]        o2_n;
    logic              rel_ok;                       // from the register block: release `ap_d` beats
    logic [OUT_LG:0]   ap_d;

    assign i_tready = flushing || (!loopback && !used[OUT_LG]);
    wire   ow_fire  = !flushing && !used[OUT_LG] && (loopback ? s_valid : i_tvalid);

    always_ff @(posedge clk) begin
        if (!rst_n || flush_end) begin
            ow        <= rst_n ? 32'd0 : PTR_INIT;
            out_head  <= rst_n ? 32'd0 : PTR_INIT;
            last_head <= rst_n ? 32'd0 : PTR_INIT;
            used      <= '0;
            o1_v      <= 1'b0;
            o2_v      <= 1'b0;
            tlasts    <= '0;
            last_info <= '0;
        end else begin
            if (ow_fire) ow <= ow + 32'd1;
            used <= used + (OUT_LG+1)'(ow_fire) - (rel_ok ? ap_d : '0);
            o1_v <= ow_fire;
            o2_v <= o1_v;                            // the RAM's command register holds the beat
            if (o2_v) begin                          // this edge writes the array
                out_head <= out_head + 32'd1;
                if (o2_l) begin
                    last_head <= out_head + 32'd1;
                    last_info <= o2_n;
                    tlasts    <= tlasts + 32'd1;
                end
            end
        end
        o1_a <= ow[OUT_LG-1:0];
        o1_d <= loopback ? s_data : i_tdata;
        o1_k <= loopback ? '1 : i_tkeep;
        o1_l <= loopback ? s_last : i_tlast;
        o2_l <= o1_l;
        o2_n <= 6'($countones(o1_k));
    end

    km_buf_ram #(.LG(OUT_LG)) u_oram (
        .clk, .wr_en(o1_v), .wr_addr(o1_a), .wr_data(o1_d),
        .rd_en(r_go && r_ok), .rd_addr(r_a[OUT_LG-1:0]), .rd_data(or_q));

    // -------------------------------------------------------------------------------------------- AXI-Lite write
    // commit -> x1: differences -> x2: verdicts -> x3: effect. The differences are taken from one snapshot; the
    // limits only grow, except by a flush, and a doorbell that saw a flush (x_fl) or meets one is dropped.
    logic        aw_got, w_got, x1, x2, x3, x_fl, x_bad;
    logic [11:2] wa_q;
    logic [31:0] wd_q, d_new, d_lo, d_hi, d_lag;
    logic [3:0]  ws_q;
    logic        in_range, lags;
    wire [11:0]  wa      = {wa_q, 2'b00};
    wire         commit  = aw_got && w_got && !x1 && !x2 && !x3 && !s_axil_bvalid;
    wire         is_in   = wa == KB_IN_HEAD;
    wire         live    = x3 && !x_bad && !x_fl && !flushing;
    wire         ap_in   = live && is_in && in_range;
    wire         ap_db_e = live && (is_in || wa == KB_OUT_TAIL) && !in_range;
    wire         ap_bat  = live && wa == KB_BATCH_BEATS;
    wire         bat_ok  = wd_q != 32'd0 && !occ[2];
    wire         empty   = in_head == in_tail && used == '0 && occ == '0;
    wire         ap_ctl  = live && wa == KB_CTRL && wd_q[0] != loopback;

    assign rel_ok  = live && wa == KB_OUT_TAIL && in_range;
    assign push_ok = ap_bat && bat_ok;
    assign ap_h    = wd_q;
    assign ap_d    = d_new[OUT_LG:0];

    assign s_axil_awready = !aw_got;
    assign s_axil_wready  = !w_got;

    always_ff @(posedge clk) begin
        if (!rst_n) begin
            aw_got        <= 1'b0;
            w_got         <= 1'b0;
            x1            <= 1'b0;
            x2            <= 1'b0;
            x3            <= 1'b0;
            s_axil_bvalid <= 1'b0;
            s_axil_bresp  <= OKAY;
        end else begin
            if (s_axil_awvalid && s_axil_awready) aw_got <= 1'b1;
            else if (x3)                          aw_got <= 1'b0;
            if (s_axil_wvalid && s_axil_wready)   w_got  <= 1'b1;
            else if (x3)                          w_got  <= 1'b0;
            x1 <= commit;
            x2 <= x1;
            x3 <= x2;
            if (x3) begin
                s_axil_bvalid <= 1'b1;
                s_axil_bresp  <= x_bad ? SLVERR : OKAY;
            end else if (s_axil_bready) begin
                s_axil_bvalid <= 1'b0;
            end
        end
        if (s_axil_awvalid && s_axil_awready) wa_q <= s_axil_awaddr[11:2];
        if (s_axil_wvalid && s_axil_wready) begin
            wd_q <= s_axil_wdata;
            ws_q <= s_axil_wstrb;
        end
        if (commit) begin                            // valid in x1
            d_new <= wd_q - (is_in ? in_tail : out_tail);
            d_lo  <= is_in ? in_head - in_tail : 32'd0;
            d_hi  <= is_in ? IN_BEATS : out_head - out_tail;
            d_lag <= wd_q - in_wr;
            x_fl  <= flushing;
            x_bad <= ws_q != 4'hF;
        end
        in_range <= d_new >= d_lo && d_new <= d_hi;  // valid in x2; a move back wraps to a huge d_new
        lags     <= !d_lag[31] && d_lag != 32'd0;
    end

    always_ff @(posedge clk) begin
        if (!rst_n || flush_end) begin
            in_head  <= rst_n ? 32'd0 : PTR_INIT;
            out_tail <= rst_n ? 32'd0 : PTR_INIT;
            in_wr    <= rst_n ? 32'd0 : PTR_INIT;
            loopback <= 1'b0;
            st_db    <= 1'b0;
            st_batch <= 1'b0;
            st_axi   <= 1'b0;
            st_lag   <= 1'b0;
            st_ctrl  <= 1'b0;
        end else begin
            if (ap_in)  in_head  <= wd_q;
            if (rel_ok) out_tail <= wd_q;
            if (w2_v)   in_wr    <= in_wr + 32'd1;   // the edge that writes the array
            if (ap_ctl && empty) loopback <= wd_q[0];
            if (ap_db_e)                                    st_db    <= 1'b1;
            if (ap_bat && !bat_ok)                          st_batch <= 1'b1;
            if ((w_fire && !w_good) || (r_go && !r_ok))     st_axi   <= 1'b1;
            if (ap_in && lags)                              st_lag   <= 1'b1;
            if (ap_ctl && !empty)                           st_ctrl  <= 1'b1;
        end
    end

    // -------------------------------------------------------------------------------------------- AXI-Lite read
    logic [31:0] rmux, status;

    always_comb begin
        status                  = '0;
        status[KB_ST_FLUSHING]  = flushing;
        status[KB_ST_IN_ACTIVE] = occ != '0;
        status[KB_ST_IN_EMPTY]  = in_head == in_tail;
        status[KB_ST_OUT_EMPTY] = out_head == out_tail;
        status[KB_ST_DB_ERR]    = st_db;
        status[KB_ST_BATCH_ERR] = st_batch;
        status[KB_ST_AXI_ERR]   = st_axi;
        status[KB_ST_WR_LAG]    = st_lag;
        status[KB_ST_CTRL_ERR]  = st_ctrl;
        case ({s_axil_araddr[11:2], 2'b00})
            KB_ID:        rmux = KB_ID_VALUE;
            KB_CAPS:      rmux = {8'd0, 8'(KB_QDEPTH), 8'(OUT_LG), 8'(IN_LG)};
            KB_CTRL:      rmux = {31'd0, loopback};
            KB_STATUS:    rmux = status;
            KB_IN_HEAD:   rmux = in_head;
            KB_IN_TAIL:   rmux = in_tail;
            KB_IN_WR:     rmux = in_wr;
            KB_BATCHES:   rmux = {13'd0, occ, batches};
            KB_OUT_HEAD:  rmux = out_head;
            KB_OUT_TAIL:  rmux = out_tail;
            KB_LAST_HEAD: rmux = last_head;
            KB_LAST_INFO: rmux = {26'd0, last_info};
            KB_TLASTS:    rmux = tlasts;
            default:      rmux = KB_UNMAPPED;
        endcase
    end

    assign s_axil_arready = !s_axil_rvalid;
    assign s_axil_rresp   = OKAY;

    always_ff @(posedge clk) begin
        if (!rst_n) begin
            s_axil_rvalid <= 1'b0;
        end else begin
            if (s_axil_arvalid && s_axil_arready) s_axil_rvalid <= 1'b1;
            else if (s_axil_rready)               s_axil_rvalid <= 1'b0;
        end
        if (s_axil_arvalid && s_axil_arready) s_axil_rdata <= rmux;
    end

    // Credits bound every FIFO, so their in_ready is never needed.
    wire unused_fifo = &{1'b0, bq_rdy, bq_count, rq_rdy, rq_count, sq_rdy, sq_count};

    // synthesis translate_off
    always_ff @(posedge clk) begin
        if (rst_n) begin
            if (be_v[1] && !bq_rdy)               $fatal(1, "km_buf: B FIFO overflow");
            if (rp_v[3] && !rq_rdy)               $fatal(1, "km_buf: R FIFO overflow");
            if (sp_v[3] && !sq_rdy && !o_block)   $fatal(1, "km_buf: stream FIFO overflow");
        end
    end
    // synthesis translate_on
endmodule

`default_nettype wire
