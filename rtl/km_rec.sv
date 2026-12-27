// SPDX-License-Identifier: Apache-2.0
// km_rec: the record merger (docs/rtl.md §2.1, §2.5, §6.4; arch.md §10.2, §10.3).
//
// Follows the order FIFO (km_dispatch: the lane of every fragment, in fragment order). Per fragment, from its lane:
// when TRACE_EN, the lane's trace FIFO up to and including its END record (deadlock rule (b): the trace FIFO is
// drained while the lane still fills it); then the lane's call FIFO head, emitted as the 128-bit CALL with read_index
// (this module's fragment counter, 0 at GO) inserted: word 0 = CALL[63:0] = {taxon, read_index}, word 1 = CALL[127:64]
// = {flags, hit_groups, kmer_count}; then the order FIFO and the call FIFO are popped. One 64-bit word per cycle
// (a CALL in 2 cycles: 125 M CALLs/s at 250 MHz, docs/rtl.md §3).
//
// Words are packed 4 to a 256-bit beat, word j in tdata[64j +: 64] (byte 0 of the stream in tdata[7:0]); every beat is
// full except the batch's last (the beat holding CALL N-1's last byte), whose tkeep covers its words (8-byte
// granularity) and which carries tlast. The beat goes out through a km_skid (all outputs flip-flops); with it, per
// beat, the number of CALLs whose last byte it holds and how many of them carry PROBE_OVERRUN / MALFORMED / OVERSIZE
// (km_csr's CALLS_OUT, OVERRUN, MALFORMED, OVERSIZE count at the output handshake). go with n_frags = 0 starts nothing.

`default_nettype none

module km_rec
    import km_pkg::*;
#(
    parameter int NLANE = NL
) (
    input  wire                         clk,
    input  wire                         rst_n,
    input  wire                         go,
    input  wire  [31:0]                 n_frags,
    input  wire                         trace_en,
    // order FIFO (km_dispatch)
    input  wire                         ord_valid,
    output logic                        ord_ready,
    input  wire  [LANE_W-1:0]           ord_lane,
    // the lanes' call and trace FIFOs
    input  wire  [NLANE-1:0]            cf_valid,
    output logic [NLANE-1:0]            cf_ready,
    input  wire call_body_t [NLANE-1:0]      cf_data,
    input  wire  [NLANE-1:0]            tf_valid,
    output logic [NLANE-1:0]            tf_ready,
    input  wire trace_rec_t [NLANE-1:0]      tf_data,
    // output stream
    output logic [AXIS_W-1:0]           m_tdata,
    output logic [AXIS_KW-1:0]          m_tkeep,
    output logic                        m_tlast,
    output logic                        m_tvalid,
    input  wire                         m_tready,
    // per output beat (with m_tvalid): CALLs ending in it, and those with PROBE_OVERRUN / MALFORMED / OVERSIZE
    output logic [1:0]                  m_ncall,
    output logic [1:0]                  m_novr,
    output logic [1:0]                  m_nmal,
    output logic [1:0]                  m_novs
);

    typedef enum logic [1:0] { S_TR = 2'd0, S_C0 = 2'd1, S_C1 = 2'd2 } st_e;

    logic                 act;               // the batch's CALLs are not all packed yet
    st_e                  st;
    logic [31:0]          ridx, last_idx;
    logic [2:0][63:0]     wbuf;
    logic [1:0]           wcnt;
    logic [1:0]           a_ncall, a_novr, a_nmal, a_novs;

    // ------------------------------------------------------------------------------------- the word source
    wire [LANE_W-1:0] lane = ord_lane;
    logic       lv_cf, lv_tf;
    call_body_t cfh;
    trace_rec_t tfh;
    always_comb begin
        lv_cf = 1'b0; lv_tf = 1'b0; cfh = '0; tfh = '0;
        for (int i = 0; i < NLANE; i++) if (lane == LANE_W'(i)) begin
            lv_cf = cf_valid[i]; lv_tf = tf_valid[i]; cfh = cf_data[i]; tfh = tf_data[i];
        end
    end

    logic        w_valid, w_last;
    logic [63:0] w_data;
    always_comb begin
        case (st)
            S_TR:    begin w_valid = act && ord_valid && lv_tf; w_data = tfh; end
            S_C0:    begin w_valid = act && ord_valid && lv_cf; w_data = {cfh.taxon, ridx}; end
            default: begin w_valid = act && ord_valid && lv_cf; w_data = {cfh.flags, cfh.hit_groups, cfh.kmer_count}; end
        endcase
        w_last = st == S_C1 && ridx == last_idx;
    end

    // ----------------------------------------------------------------------------------------- the packer
    localparam int SKW = AXIS_W + AXIS_KW + 1 + 8;
    logic           sk_in_valid, sk_in_ready;
    logic [SKW-1:0] sk_in, sk_out;
    wire            beat_end = wcnt == 2'd3 || w_last;
    wire            w_take   = w_valid && (!beat_end || sk_in_ready);
    wire            is_call  = st == S_C1;
    wire [1:0]      n_c  = a_ncall + 2'(is_call);
    wire [1:0]      n_o  = a_novr + 2'(is_call && cfh.flags[FLAG_PROBE_OVERRUN]);
    wire [1:0]      n_m  = a_nmal + 2'(is_call && cfh.flags[FLAG_MALFORMED]);
    wire [1:0]      n_s  = a_novs + 2'(is_call && cfh.flags[FLAG_OVERSIZE]);

    always_comb begin
        logic [AXIS_W-1:0]  d;
        logic [AXIS_KW-1:0] k;
        d = '0;
        k = '0;
        for (int j = 0; j < 3; j++) if (j < int'(wcnt)) d[64*j +: 64] = wbuf[j];   // the buffered words (carry M3)
        d[64*wcnt +: 64] = w_data;                                                // the word of this cycle
        for (int j = 0; j < 4; j++) if (j <= int'(wcnt)) k[8*j +: 8] = 8'hFF;
        sk_in_valid = w_valid && beat_end;
        sk_in = {d, k, w_last, n_c, n_o, n_m, n_s};
    end

    km_skid #(.WIDTH(SKW)) u_out (
        .clk, .rst_n, .in_valid(sk_in_valid), .in_ready(sk_in_ready), .in_data(sk_in),
        .out_valid(m_tvalid), .out_ready(m_tready), .out_data(sk_out));
    assign {m_tdata, m_tkeep, m_tlast, m_ncall, m_novr, m_nmal, m_novs} = sk_out;

    // ------------------------------------------------------------------------------------------- pops
    always_comb begin
        tf_ready = '0;
        cf_ready = '0;
        for (int i = 0; i < NLANE; i++) begin
            tf_ready[i] = w_take && st == S_TR && lane == LANE_W'(i);
            cf_ready[i] = w_take && st == S_C1 && lane == LANE_W'(i);
        end
        ord_ready = w_take && st == S_C1;
    end

    always_ff @(posedge clk) begin
        if (!rst_n) begin
            act <= 1'b0;
            st <= S_C0;
            ridx <= '0;
            last_idx <= '0;
            wcnt <= '0;
            a_ncall <= '0; a_novr <= '0; a_nmal <= '0; a_novs <= '0;
        end else begin
            if (go) begin
                act <= n_frags != 32'd0;
                st <= trace_en ? S_TR : S_C0;
                ridx <= '0;
                last_idx <= n_frags - 32'd1;
                wcnt <= '0;
                a_ncall <= '0; a_novr <= '0; a_nmal <= '0; a_novs <= '0;
            end else if (w_take) begin
                case (st)
                    S_TR: if (tfh.kind == RK_END) st <= S_C0;
                    S_C0: st <= S_C1;
                    default: begin
                        st <= trace_en ? S_TR : S_C0;
                        ridx <= ridx + 32'd1;
                        if (w_last) act <= 1'b0;
                    end
                endcase
                if (beat_end) begin
                    wcnt <= '0;
                    a_ncall <= '0; a_novr <= '0; a_nmal <= '0; a_novs <= '0;
                end else begin
                    wbuf[wcnt] <= w_data;
                    wcnt <= wcnt + 2'd1;
                    a_ncall <= n_c; a_novr <= n_o; a_nmal <= n_m; a_novs <= n_s;
                end
            end
        end
    end

endmodule

`default_nettype wire
