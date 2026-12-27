// SPDX-License-Identifier: Apache-2.0
// Provenance: derived 2026-12-17 from tb/km_axi_rd_bfm.sv of this core (itself derived from cores/hbm_sweep/tb/
//   axi_rd_bfm_mid.sv, Apache-2.0). Kept: the sparse associative 64 B-line image and its tasks (clear_mem, load_img,
//   poke_line, inject_slverr, has_line, configure as a no-op), the unloaded-line sentinel and counter, the AR checks
//   of AXI A3.2.1 and the R registered slot. Replaced: the service model.
//
// km_rate_bfm (kmer Gate 1 Task 13): the throughput model of one DDR4 channel, for the timed simulation of km_top.
//
//   LATENCY   (measured 2026-12-17: the minimum AR handshake to R handshake is LAT + 1 = 74 cycles = 296 ns, because the R slot
//             is registered; tb km_perf.svh prints it.) every read is answered LAT cycles after its AR handshake at the earliest. 291 ns at the 250 MHz engine
//             clock is 72.75 cycles; LAT = 73 (292 ns), the next whole cycle up.
//   RATE      one 64 B line per token, a token bucket filled at RATE_NUM / RATE_DEN tokens per cycle (80.41 M lines/s
//             at 250 MHz = 8041 / 25000 = 0.32164 per cycle), holding at most BUCKET tokens (a burst of at most
//             BUCKET lines goes out back to back after idle time; BUCKET = 2). Rate-accurate over any long window:
//             the first line after reset waits for the bucket to have a token, as every later line.
//   ORDER     in order: the R beats leave in AR order (one ARLEN = 0 beat per AR; any other ARLEN is a $fatal), as one
//             beat per cycle at most, held in a registered slot until RREADY.
//   ARREADY   high while fewer than ARQ reads are outstanding (accepted, R beat not taken); ARQ = 128 here, above
//             km_probe's 64 contexts, so the model never limits the issue; the rate and latency do.
// No random numbers: a run is deterministic. Counters as km_axi_rd_bfm. Plusargs (defaults in brackets, read at time
// 0): +rate_lat [73], +rate_num [8041], +rate_den [25000], +rate_bucket [2], +rate_arq [128].
// Counters and every state element reset with rst_n; `mem` and the injection setting do not.

`default_nettype none

// SEED is unused (no random numbers) and the popped request's t_elig is not needed after the pop
// verilator lint_off UNUSEDPARAM
// verilator lint_off UNUSEDSIGNAL
module km_rate_bfm #(
    parameter int SEED    = 1,        // unused (no random numbers); kept so the instance matches km_axi_rd_bfm
    parameter int ARQ_MAX = 128,
    parameter int ID_W    = 6
) (
    input  wire              clk,
    input  wire              rst_n,
    input  wire  [33:0]      araddr,
    input  wire  [7:0]       arlen,
    input  wire  [ID_W-1:0]  arid,
    input  wire  [2:0]       arsize,
    input  wire  [1:0]       arburst,
    input  wire              arvalid,
    output logic             arready,
    output logic [ID_W-1:0]  rid,
    output logic [511:0]     rdata,
    output logic [1:0]       rresp,
    output logic             rlast,
    output logic             rvalid,
    input  wire              rready,
    output int unsigned      n_unloaded_reads,
    output int unsigned      n_ar_accepted,
    output int unsigned      n_beats_sent,
    output int unsigned      n_rgap_cycles     // always 0 (no gaps); kept for the instance's port list
);
    localparam logic [1:0]   RESP_OKAY     = 2'b00;
    localparam logic [1:0]   RESP_SLVERR   = 2'b10;
    localparam logic [511:0] SENT_UNLOADED = {8{64'hBAD0_BAD0_BAD0_BAD0}};
    localparam int           RREADY_LIMIT  = 4096;

    logic [511:0] mem [logic [27:0]];
    string        inst;
    int unsigned  cfg_lat, cfg_num, cfg_den, cfg_bucket, cfg_arq;

    task automatic clear_mem();
        mem.delete();
    endtask

    task automatic load_img(input string path, input logic [27:0] base_line, output int nlines);
        int           fd, r;
        logic [31:0]  ll;
        logic [511:0] d;
        nlines = 0;
        fd = $fopen(path, "r");
        if (fd == 0) $fatal(1, "km_rate_bfm: load_img: cannot open %s", path);
        forever begin
            r = $fscanf(fd, "%h %h\n", ll, d);
            if (r != 2) break;
            if (ll[31:26] != '0) $fatal(1, "km_rate_bfm: load_img %s: local line 0x%h beyond 26 bits", path, ll);
            if (mem.exists(base_line + 28'(ll)) != 0)
                $fatal(1, "km_rate_bfm: load_img %s: line 0x%h loaded twice", path, base_line + 28'(ll));
            mem[base_line + 28'(ll)] = d;
            nlines++;
        end
        if ($feof(fd) == 0) $fatal(1, "km_rate_bfm: load_img %s: parse error after %0d lines", path, nlines);
        $fclose(fd);
        if (nlines < 1) $fatal(1, "km_rate_bfm: load_img %s: no lines", path);
        $display("RATE_BFM: %s load_img %s: %0d lines at line 0x%07h", inst, path, nlines, base_line);
    endtask

    task automatic poke_line(input logic [27:0] line, input logic [511:0] data);
        mem[line] = data;
    endtask

    bit          slv_en = 1'b0;
    logic [27:0] slv_line = '0;
    task automatic inject_slverr(input bit en, input logic [27:0] line);
        slv_en = en;
        slv_line = line;
    endtask

    function automatic bit has_line(input logic [27:0] line);
        return mem.exists(line) != 0;
    endfunction

    // the service model is fixed; the memory-model knobs of tb_km_top's OP_MODEL do not apply
    task automatic configure(input int unsigned seed, input int unsigned rlat, input int unsigned rjit,
                             input int unsigned ooo, input int unsigned il, input int unsigned argap,
                             input int unsigned rgap);
        if (seed == 32'hFFFF_FFFF && rlat == 0 && rjit == 0 && ooo == 0 && il == 0 && argap == 0 && rgap == 0)
            $fatal(1, "km_rate_bfm: configure");
    endtask

    initial begin : p_plusargs
        inst = $sformatf("%m");
        inst = inst.substr(0, inst.len() - 12);
        cfg_lat    = 73;    void'($value$plusargs("rate_lat=%d", cfg_lat));
        cfg_num    = 8041;  void'($value$plusargs("rate_num=%d", cfg_num));
        cfg_den    = 25000; void'($value$plusargs("rate_den=%d", cfg_den));
        cfg_bucket = 2;     void'($value$plusargs("rate_bucket=%d", cfg_bucket));
        cfg_arq    = 128;   void'($value$plusargs("rate_arq=%d", cfg_arq));
        if (cfg_num >= cfg_den || cfg_bucket < 1 || cfg_arq < 1 || cfg_arq > ARQ_MAX)
            $fatal(1, "km_rate_bfm: rate %0d/%0d bucket %0d arq %0d", cfg_num, cfg_den, cfg_bucket, cfg_arq);
    end

    typedef struct packed {
        logic [33:0]     addr;
        logic [ID_W-1:0] id;
        logic [63:0]     t_elig;
    } req_t;

    req_t        pend [$];
    logic [63:0] cyc;
    int unsigned n_out;
    int unsigned acc;                 // token-bucket phase, 0 .. cfg_den - 1
    int unsigned tokens;
    int unsigned rstall;
    logic        ar_wait;
    logic [46+ID_W:0] ar_held;

    always @(posedge clk) begin : p_svc
        if (!rst_n) begin
            pend.delete();
            cyc              <= '0;
            n_out            <= 0;
            acc              <= 0;
            tokens           <= 0;
            rstall           <= 0;
            ar_wait          <= 1'b0;
            ar_held          <= '0;
            arready          <= 1'b0;
            rvalid           <= 1'b0;
            rlast            <= 1'b0;
            rresp            <= RESP_OKAY;
            rid              <= '0;
            rdata            <= '0;
            n_unloaded_reads <= 0;
            n_ar_accepted    <= 0;
            n_beats_sent     <= 0;
            n_rgap_cycles    <= 0;
        end else begin
            int unsigned      out_n, tk, ac;
            bit               slot_free;
            logic [46+ID_W:0] ar_now;
            out_n  = n_out;
            tk     = tokens;
            ac     = acc + cfg_num;
            ar_now = {araddr, arlen, arid, arsize, arburst};
            if (ac >= cfg_den) begin
                ac = ac - cfg_den;
                if (tk < cfg_bucket) tk = tk + 1;
            end
            // AXI A3.2.1 and the legal AR forms (ARLEN 0 only)
            if (ar_wait && !arvalid)
                $fatal(1, "km_rate_bfm: %s ARVALID deasserted before ARREADY (AXI A3.2.1), cycle %0d", inst, cyc);
            if (ar_wait && arvalid && ar_now != ar_held)
                $fatal(1, "km_rate_bfm: %s AR payload changed while waiting for ARREADY, cycle %0d", inst, cyc);
            if (arvalid) begin
                if (arsize != 3'b110) $fatal(1, "km_rate_bfm: %s ARSIZE %0d", inst, arsize);
                if (arburst != 2'b01) $fatal(1, "km_rate_bfm: %s ARBURST %0d", inst, arburst);
                if (arlen != 8'd0) $fatal(1, "km_rate_bfm: %s ARLEN %0d: one-beat bursts only", inst, arlen);
                if ((araddr & 34'd63) != 34'd0) $fatal(1, "km_rate_bfm: %s ARADDR 0x%h not 64 B aligned", inst, araddr);
            end
            if (rvalid && !rready) begin
                if (rstall >= RREADY_LIMIT) $fatal(1, "km_rate_bfm: %s RREADY low for more than %0d cycles", inst, RREADY_LIMIT);
                rstall <= rstall + 1;
            end else rstall <= 0;
            ar_wait <= arvalid && !arready;
            ar_held <= ar_now;
            // R handshake
            if (rvalid && rready) begin
                n_beats_sent <= n_beats_sent + 1;
                out_n = out_n - 1;
            end
            slot_free = !rvalid || rready;
            // AR handshake
            if (arvalid && arready) begin
                req_t r;
                n_ar_accepted <= n_ar_accepted + 1;
                r.addr   = araddr;
                r.id     = arid;
                r.t_elig = cyc + 64'(cfg_lat);
                pend.push_back(r);
                out_n = out_n + 1;
            end
            // emit the oldest eligible read when a token and the slot are free
            if (slot_free) begin
                if (pend.size() != 0 && pend[0].t_elig <= cyc && tk > 0) begin
                    req_t         b;
                    bit           hit;
                    logic [511:0] d;
                    logic [27:0]  line;
                    b    = pend.pop_front();
                    line = b.addr[33:6];
                    tk   = tk - 1;
                    hit  = mem.exists(line) != 0;
                    d    = mem[line];     // read, then undo (Verilator may evaluate a guarded read speculatively)
                    if (!hit) begin
                        mem.delete(line);
                        d = SENT_UNLOADED ^ 512'(line);
                        n_unloaded_reads <= n_unloaded_reads + 1;
                    end
                    rdata  <= d;
                    rvalid <= 1'b1;
                    rid    <= b.id;
                    rresp  <= (slv_en && line == slv_line) ? RESP_SLVERR : RESP_OKAY;
                    rlast  <= 1'b1;
                end else begin
                    rvalid <= 1'b0;
                end
            end
            arready <= out_n < cfg_arq;
            n_out   <= out_n;
            tokens  <= tk;
            acc     <= ac;
            cyc     <= cyc + 64'd1;
        end
    end
endmodule
// verilator lint_on UNUSEDSIGNAL
// verilator lint_on UNUSEDPARAM

`default_nettype wire
