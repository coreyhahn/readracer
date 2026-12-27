// SPDX-License-Identifier: Apache-2.0
// km_mon: the independent monitor of tb_km_top (kmer Gate 1 Task 10; docs/rtl.md §2.5, §8, §9.3; arch.md §10).
//
// It sees only km_top's ports: the input stream (s_axis_*), the record stream (m_axis_*) and the four AXI4 read
// masters (AR / R). It never reads an RTL internal. The testbench gives it, between batches, the expected record
// stream of the batch (64-bit words in stream order: per fragment its TRACE records and END when TRACE_EN, then the
// two words of its CALL) and each channel's slice (BASE_c, S_c); `batch` changes at the start of every batch.
//
// Checked here, each with $fatal:
//   - every record word of the output, exactly and in order; no word beyond the expected stream; every beat full
//     (tkeep all ones) except the batch's last, whose tkeep is contiguous from byte 0 at 8-byte granularity and covers
//     exactly the remaining words; tlast on that beat and on no other; no beat after it (docs/rtl.md §2.5);
//   - AXI-Stream: a beat offered and not taken is offered again unchanged (tvalid, tdata, tkeep, tlast);
//   - every AR: ARLEN 0, ARSIZE 6, ARBURST INCR, 64-byte aligned, inside [BASE_c, BASE_c + S_c * 64) (no AR at or
//     beyond the slice end); every R beat RLAST (one-beat bursts).
// Measured here for the testbench's checks (port-level definitions of docs/rtl.md §2.3 and MEASUREMENT.md):
//   - t_start = the cycle of the batch's first input handshake (after t0_skip handshakes that discard the end of an
//     earlier batch whose last beat lacked tlast, docs/rtl.md §2.5), t_stop = the cycle of the output handshake of the
//     beat with tlast; eng_cyc = t_stop - t_start + 1; in_starve / out_stall = cycles in [t_start, t_stop] with
//     s_tready && !s_tvalid / m_tvalid && !m_tready;
//   - per channel the ARs of the batch and the multiset of local lines read (got_lines, key {channel, local line});
//   - ar_out = ARs accepted whose R beat has not come back (all batches; never reset).
//   - per channel, over the same window: cycles with ARVALID && !ARREADY (ar_stall) and the sum of the reads outstanding
//     at the start of the cycle (inflight): the port-level AR_STALL[c] and INFLIGHT[c] (Gate 2).
// In partial mode (an aborted batch, docs/rtl.md §2.5 "Recovery", the Gate 2 rule) the output is a prefix of the expected
// stream in whole beats, then exactly one tlast beat: the batch's own last beat, or the closing beat KM_ABORT_TAIL
// (tkeep 0x000000FF, upper data 0), legal only while eng_aborting is 1. The stability check stays on. Checked always:
//   - nothing is offered after a tlast beat until the next batch; at most two record beats are taken while eng_aborting
//     is 1; s_tready is 1 in every cycle in which eng_aborting is 1 (the input is drained).
// Sampling: at negedge + 1 time unit, after the testbench's negedge drives, so every value is the one the next posedge
// uses.

`default_nettype none

// a slice offset is wider than the local line it holds
// verilator lint_off UNUSEDSIGNAL
module km_mon
    import km_pkg::*;
#(
    parameter int MAXW = 1 << 17
) (
    input  wire                  clk,
    input  wire int              batch,
    input  wire                  s_tvalid,
    input  wire                  s_tready,
    input  wire [AXIS_W-1:0]     m_tdata,
    input  wire [AXIS_KW-1:0]    m_tkeep,
    input  wire                  m_tlast,
    input  wire                  m_tvalid,
    input  wire                  m_tready,
    input  wire [NCH-1:0][ADDR_W-1:0] araddr,
    input  wire [NCH-1:0][7:0]   arlen,
    input  wire [NCH-1:0][2:0]   arsize,
    input  wire [NCH-1:0][1:0]   arburst,
    input  wire [NCH-1:0]        arvalid,
    input  wire [NCH-1:0]        arready,
    input  wire [NCH-1:0]        rvalid,
    input  wire [NCH-1:0]        rready,
    input  wire [NCH-1:0]        rlast,
    input  wire                  eng_aborting
);
    // ---------------------------------------------------------- set by the testbench between batches (read here)
    logic [63:0]      exp_w [MAXW];
    int               exp_n = 0;
    bit               partial_ok = 1'b0;
    bit               rec_check = 1'b1;    // 0: no expected records (tb_km_shell's file mode); beat packing and AXI still checked
    int               t0_skip = 0;         // input handshakes of the batch that belong to an earlier batch's drain
    logic [ADDR_W-1:0] base [NCH];
    logic [SLICE_W-1:0] slice [NCH];

    // ------------------------------------------------------------------------- results (written only here)
    int               cur = -1;
    int               rx_n = 0;            // record words received in this batch
    int               out_beats = 0;
    bit               got_last = 1'b0;
    bit               started = 1'b0, stopped = 1'b0;
    longint           eng_cyc = 0, in_starve = 0, out_stall = 0;
    int               in_beats = 0;        // input handshakes in this batch
    longint           in_total = 0;        // input handshakes since time 0
    int               n_ar [NCH];
    int               n_r [NCH];
    int               got_lines [logic [27:0]];
    int               ar_out = 0;
    int               ch_out [NCH];        // per channel, never reset
    longint           ar_stall [NCH], inflight [NCH];
    bit               got_tail = 1'b0;     // the closing beat of an abort was taken in this batch
    int               ab_beats = 0;        // record beats taken while eng_aborting
    int               ab_in = 0;           // input beats taken while eng_aborting
    longint           n_tails = 0;
    longint           r_total = 0, ar_total = 0;

    bit               p_v = 1'b0;          // the previous sample: a beat offered and not taken
    logic [AXIS_W-1:0] p_d;
    logic [AXIS_KW-1:0] p_k;
    bit               p_l;

    initial begin
        for (int c = 0; c < NCH; c++) begin base[c] = '0; slice[c] = '0; n_ar[c] = 0; n_r[c] = 0; ch_out[c] = 0; ar_stall[c] = 0; inflight[c] = 0; end
    end

    initial begin : p_mon
        forever begin
            int nw;
            @(negedge clk);
            #1;
            if (batch != cur) begin
                cur = batch;
                rx_n = 0; out_beats = 0; got_last = 1'b0; started = 1'b0; stopped = 1'b0;
                eng_cyc = 0; in_starve = 0; out_stall = 0; in_beats = 0;
                for (int c = 0; c < NCH; c++) begin n_ar[c] = 0; n_r[c] = 0; ar_stall[c] = 0; inflight[c] = 0; end
                got_tail = 1'b0; ab_beats = 0; ab_in = 0;
                got_lines.delete();
                p_v = 1'b0;
            end
            // ------------------------------------------------------------------------- input stream
            if (eng_aborting && !s_tready) $fatal(1, "km_mon: batch %0d: s_tready 0 during an abort", cur);
            if (s_tvalid && s_tready) begin
                if (eng_aborting) ab_in++;
                in_beats++;
                in_total++;
                if (!started && in_beats > t0_skip) started = 1'b1;
            end
            if (started && !stopped) begin
                eng_cyc++;
                if (s_tready && !s_tvalid) in_starve++;
                if (m_tvalid && !m_tready) out_stall++;
                for (int c = 0; c < NCH; c++) begin
                    if (arvalid[c] && !arready[c]) ar_stall[c]++;
                    inflight[c] += longint'(ch_out[c]);
                end
            end
            // ------------------------------------------------------------------------- output stream
            if (p_v) begin
                if (!m_tvalid || m_tdata != p_d || m_tkeep != p_k || m_tlast != p_l)
                    $fatal(1, "km_mon: batch %0d: an offered output beat changed before it was taken", cur);
            end
            p_v = m_tvalid && !m_tready;
            p_d = m_tdata; p_k = m_tkeep; p_l = m_tlast;
            if (m_tvalid && got_last) $fatal(1, "km_mon: batch %0d: an output beat after the tlast beat", cur);
            if (m_tvalid && m_tready && m_tlast && m_tkeep == 32'h0000_00FF && m_tdata == {192'd0, KM_ABORT_TAIL}) begin
                if (!partial_ok || !eng_aborting) $fatal(1, "km_mon: batch %0d: a closing beat without an abort", cur);
                got_tail = 1'b1;
                got_last = 1'b1;
                stopped = 1'b1;
                n_tails++;
            end else if (m_tvalid && m_tready) begin
                if (eng_aborting) ab_beats++;
                if (ab_beats > 2) $fatal(1, "km_mon: batch %0d: more than 2 record beats after the ABORT", cur);
                nw = 0;
                for (int j = 0; j < 4; j++) begin
                    if (m_tkeep[8*j +: 8] == 8'hFF) begin
                        if (nw != j) $fatal(1, "km_mon: batch %0d beat %0d: tkeep %h not contiguous", cur, out_beats, m_tkeep);
                        nw++;
                    end else if (m_tkeep[8*j +: 8] != 8'h00) begin
                        $fatal(1, "km_mon: batch %0d beat %0d: tkeep %h not 8-byte granular", cur, out_beats, m_tkeep);
                    end
                end
                if (nw == 0) $fatal(1, "km_mon: batch %0d beat %0d: empty beat", cur, out_beats);
                if (!m_tlast && nw != 4) $fatal(1, "km_mon: batch %0d beat %0d: a beat before the last is not full (tkeep %h)", cur, out_beats, m_tkeep);
                for (int j = 0; j < nw; j++) begin
                    if (rec_check && rx_n >= exp_n)
                        $fatal(1, "km_mon: batch %0d: record word %0d beyond the %0d expected", cur, rx_n, exp_n);
                    if (rec_check && m_tdata[64*j +: 64] != exp_w[rx_n])
                        $fatal(1, "km_mon: batch %0d: record word %0d (beat %0d slot %0d) is %h, expected %h", cur, rx_n,
                               out_beats, j, m_tdata[64*j +: 64], exp_w[rx_n]);
                    rx_n++;
                end
                if (m_tlast) begin
                    if (rec_check && rx_n != exp_n) $fatal(1, "km_mon: batch %0d: tlast after %0d of %0d words", cur, rx_n, exp_n);
                    got_last = 1'b1;
                    stopped = 1'b1;
                end else if (rec_check && rx_n == exp_n) begin
                    $fatal(1, "km_mon: batch %0d: the last expected word came without tlast", cur);
                end
                out_beats++;
            end
            // ------------------------------------------------------------------------- AXI read masters
            for (int c = 0; c < NCH; c++) begin
                if (arvalid[c] && arready[c]) begin
                    logic [ADDR_W-1:0] off;
                    if (arlen[c] != 8'd0 || arsize[c] != 3'd6 || arburst[c] != 2'b01)
                        $fatal(1, "km_mon: ch%0d AR len %0d size %0d burst %0d: want 0 / 6 / INCR", c, arlen[c], arsize[c], arburst[c]);
                    if (araddr[c][5:0] != 6'd0) $fatal(1, "km_mon: ch%0d AR 0x%h not 64 B aligned", c, araddr[c]);
                    if (araddr[c] < base[c] || {1'b0, araddr[c]} >= {1'b0, base[c]} + {2'b0, slice[c], 6'd0})
                        $fatal(1, "km_mon: ch%0d AR 0x%h outside the slice [0x%h, 0x%h)", c, araddr[c], base[c],
                               {1'b0, base[c]} + {2'b0, slice[c], 6'd0});
                    off = (araddr[c] - base[c]) >> 6;
                    got_lines[{2'(c), off[25:0]}] = got_lines[{2'(c), off[25:0]}] + 1;
                    n_ar[c]++;
                    ar_out++;
                    ch_out[c]++;
                    ar_total++;
                end
                if (rvalid[c] && rready[c]) begin
                    if (!rlast[c]) $fatal(1, "km_mon: ch%0d R beat without RLAST (one-beat bursts only)", c);
                    n_r[c]++;
                    ar_out--;
                    ch_out[c]--;
                    if (ch_out[c] < 0) $fatal(1, "km_mon: ch%0d: an R beat with no AR outstanding", c);
                    r_total++;
                    if (ar_out < 0) $fatal(1, "km_mon: an R beat with no AR outstanding");
                end
            end
        end
    end

endmodule
// verilator lint_on UNUSEDSIGNAL

`default_nettype wire
