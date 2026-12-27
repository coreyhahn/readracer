// SPDX-License-Identifier: Apache-2.0
// km_home: home cell hc % C by fixed-shift Barrett, keyfield, channel and channel-local line. Spec: docs/rtl.md §4.2
// (arch.md §4.2, §9; D7). Fully pipelined, one hc per cycle, in order.
//   q^ = (x * M)[2XW-1:XW];  r^ = (x[CW+1:0] - (q^[CW+1:0] * C)[CW+1:0]) mod 2^(CW+2);  r = (r^ >= C) ? r^ - C : r^
//   with M = floor((2^XW - 1) / C) (CSR, from the host loader, tbprep.csr_values). Exact for every x < 2^XW and
//   1 <= C < 2^CW: q^ is q or q - 1, so r^ < 2C < 2^(CW+1) (proof in docs/rtl.md §4.2). Full width XW 64, CW 32;
//   tb_km_home checks the same structure exhaustively at XW 16, CW 8.
//   keyfield = hc[63:32] & ~VMASK (0 when XW <= 32); line = r[CW-1:4]; off = r[3:0];
//   channel = (line >= L1) + (line >= L2) + (line >= L3); local_line = line - L_channel (L0 = 0), 26 bits.
//   - The CSR inputs (C, M, VMASK, L1..L3) must be stable while the unit holds an item (km_csr changes them only
//     while the engine is idle). The SKIP compare hc < MAH is not here (km_tokq, Task 8).
//   - M and C are sampled into m1 / c1 in the input register, beside x1, and the two products use m1 / c1 (timing
//     fix 4, ruling T12-fix4: cuts km_csr's M register from the x * M DSP chain; Vivado may absorb m1 into the DSP B
//     input register). The r^ >= C compare still reads the port C. Correct because C and M are static while BUSY.
//   - Valid/ready as in km_hash: a free-running pipeline into a km_fifo output buffer, in_ready a credit check
//     ((buffered + in flight) < FIFO_DEPTH), no combinational path from in_valid or out_ready to in_ready.
//   - Latency (input handshake edge to out_valid) = 1 (input register) + MUL1_REGS + MUL2_REGS + 1 (r^) + 1 (r) +
//     1 (compares, line - L_k) + 1 (buffer write; the L_channel select is combinational) = 15 at 6 / 4 (logged by
//     tb_km_home). Full rate needs FIFO_DEPTH > the latency.
//   - DSP inference: x * M (XW x XW, high half kept) and q^ * C (CW+2 bits, low half kept) are each written as one
//     product on a register marked (* use_dsp = "yes" *), followed by retiming registers with no reset. docs/rtl.md
//     §4.2 predicts ~12 + 3-4 DSPs; Task 12 reports the inferred count (OOC).
//   - T: sideband (tag) width, carried unchanged (km_net: lane 4 + tag 5 = 9).

`default_nettype none

module km_home
    import km_pkg::*;
#(
    parameter int XW         = 64,    // hc width
    parameter int CW         = 32,    // capacity width (C < 2^CW)
    parameter int T          = 9,
    parameter int MUL1_REGS  = 6,     // registers after x * M (the first holds the product)
    parameter int MUL2_REGS  = 4,     // registers after q^ * C
    parameter int FIFO_DEPTH = 32     // output buffer; power of two, > the latency
) (
    input  wire              clk,
    input  wire              rst_n,
    // CSRs (docs/rtl.md §2.3), static while items are in flight
    input  wire  [CW-1:0]    C,
    input  wire  [XW-1:0]    M,
    input  wire  [31:0]      VMASK,
    input  wire  [27:0]      L1,
    input  wire  [27:0]      L2,
    input  wire  [27:0]      L3,
    // hc in
    input  wire              in_valid,
    output logic             in_ready,
    input  wire  [XW-1:0]    in_hc,
    input  wire  [T-1:0]     in_tag,
    // home out
    output logic             out_valid,
    input  wire              out_ready,
    output logic [CW-1:0]    out_home,
    output logic [1:0]       out_channel,
    output logic [25:0]      out_local_line,
    output logic [3:0]       out_off,
    output logic [31:0]      out_keyfield,
    output logic [T-1:0]     out_tag
);
    localparam int RW  = CW + 2;                               // r^ width
    localparam int S_Q = 1 + MUL1_REGS;                        // stage holding q^
    localparam int S_R = S_Q + MUL2_REGS + 2;                  // stage holding r (after r^)
    localparam int NST = S_R + 1;                              // pipeline registers before the buffer
    localparam int LAT = NST + 1;
    localparam int FW  = $clog2(FIFO_DEPTH) + 1;
    localparam int OW  = CW + 2 + 26 + 32 + T;                 // buffer word: home, channel, local_line, keyfield, tag

    if (CW < 5 || CW > 32 || XW < CW + 2 || XW > 64 || MUL1_REGS < 1 || MUL2_REGS < 1 || FIFO_DEPTH <= LAT)
    begin : g_bad_param
        $error("km_home: need 5 <= CW <= 32, CW + 2 <= XW <= 64, MULx_REGS >= 1, FIFO_DEPTH > the latency");
    end

    // ---------------------------------------------------------------------------------------------- control
    logic [NST-1:0] v;            // v[i]: stage i+1 holds an item (free-running shift)
    logic [FW-1:0]  inflight;
    logic [FW-1:0]  f_count;
    logic           f_in_ready;

    wire in_fire = in_valid && in_ready;
    wire leave   = v[NST-1];

    assign in_ready = (f_count + inflight) < FW'(FIFO_DEPTH);

    always_ff @(posedge clk) begin
        if (!rst_n) begin
            v        <= '0;
            inflight <= '0;
        end else begin
            v        <= {v[NST-2:0], in_fire};
            inflight <= inflight + FW'(in_fire) - FW'(leave);
        end
    end

    // --------------------------------------------------------------------------------------------- datapath
    logic [31:0]    hc_hi;                                     // hc[63:32]
    if (XW > 32) begin : g_hi
        assign hc_hi = 32'(in_hc[XW-1:32]);
    end else begin : g_hi0
        assign hc_hi = '0;
    end

    // stage 1: input register; the keyfield is final here and travels with the item
    logic [XW-1:0]  x1;
    logic [XW-1:0]  m1;                                        // T12-fix4: local copies of the static CSRs M and C
    logic [CW-1:0]  c1;                                        //   (one register next to the multipliers)
    logic [31:0]    kf [NST];
    logic [RW-1:0]  xl [S_Q + MUL2_REGS];                      // x[CW+1:0] up to the r^ stage
    logic [T-1:0]   tg [NST];

    // stages 2 .. 1+MUL1_REGS: P = x * M; q^ = P[2XW-1:XW], of which only q^ mod 2^(CW+2) is needed
    (* use_dsp = "yes" *) logic [RW-1:0] p [MUL1_REGS];
    logic [RW-1:0]  qh;
    assign qh = p[MUL1_REGS-1];

    // stages S_Q+1 .. S_Q+MUL2_REGS: (q^ * C) mod 2^(CW+2)
    (* use_dsp = "yes" *) logic [RW-1:0] qc [MUL2_REGS];

    // stage S_R-1: r^; stage S_R: r and the correction flag
    logic [RW-1:0]  rh;
    logic [CW-1:0]  r;
    logic           corr;        // r = r^ - C at this stage (observed by tb_km_home)

    // stage NST: channel compares and the four candidate local lines
    logic [CW-1:0]  home_q;
    logic [1:0]     ch_q;
    logic [25:0]    ll_q [4];

    logic [27:0]    line;
    assign line = 28'(r[CW-1:4]);

    always_ff @(posedge clk) begin
        x1    <= in_hc;
        m1    <= M;                                            // T12-fix4: sampled with x1 (M is static while BUSY)
        c1    <= C;
        kf[0] <= hc_hi & ~VMASK;
        xl[0] <= in_hc[RW-1:0];
        tg[0] <= in_tag;
        for (int i = 1; i < NST; i++) begin
            kf[i] <= kf[i-1];
            tg[i] <= tg[i-1];
        end
        for (int i = 1; i < S_Q + MUL2_REGS; i++) xl[i] <= xl[i-1];

        p[0] <= RW'(({{XW{1'b0}}, x1} * {{XW{1'b0}}, m1}) >> XW);
        for (int i = 1; i < MUL1_REGS; i++) p[i] <= p[i-1];

        qc[0] <= qh * RW'(c1);
        for (int i = 1; i < MUL2_REGS; i++) qc[i] <= qc[i-1];

        rh   <= xl[S_Q + MUL2_REGS - 1] - qc[MUL2_REGS-1];
        corr <= rh >= RW'(C);
        r    <= (rh >= RW'(C)) ? CW'(rh - RW'(C)) : CW'(rh);

        home_q   <= r;
        ch_q     <= 2'(line >= L1) + 2'(line >= L2) + 2'(line >= L3);
        ll_q[0]  <= line[25:0];
        ll_q[1]  <= 26'(line - L1);
        ll_q[2]  <= 26'(line - L2);
        ll_q[3]  <= 26'(line - L3);
    end

    // ------------------------------------------------------------------------------------- output buffer
    logic [CW-1:0] o_home;
    logic [1:0]    o_ch;
    logic [25:0]   o_ll;
    logic [31:0]   o_kf;
    logic [T-1:0]  o_tag;

    km_fifo #(.WIDTH(OW), .DEPTH(FIFO_DEPTH)) u_obuf (
        .clk, .rst_n,
        .in_valid (leave),
        .in_ready (f_in_ready),
        .in_data  ({home_q, ch_q, ll_q[ch_q], kf[NST-1], tg[NST-1]}),
        .out_valid,
        .out_ready,
        .out_data ({o_home, o_ch, o_ll, o_kf, o_tag}),
        .count    (f_count)
    );

    assign out_home       = o_home;
    assign out_channel    = o_ch;
    assign out_local_line = o_ll;
    assign out_off        = o_home[3:0];
    assign out_keyfield   = o_kf;
    assign out_tag        = o_tag;

`ifndef SYNTHESIS
    always_ff @(posedge clk) begin
        if (rst_n && leave && !f_in_ready) $fatal(1, "km_home: output buffer overflow");
        if (rst_n && v[S_R-1] && r >= C) $fatal(1, "km_home: r %0d >= C %0d (correction %b)", r, C, corr);
    end
`endif

endmodule

`default_nettype wire
