// SPDX-License-Identifier: Apache-2.0
// Provenance: derived 2026-12-16 from /path/to/opus_kernels/cores/hbm_sweep/tb/axi_rd_bfm_mid.sv
//   (this repository's hbm_sweep core, commit bafc738b; Apache-2.0). Kept: the sparse associative 64 B-line image,
//   the service model (eligibility time, +ooo reordering, +interleave, AR / R gaps), the xorshift32 random source,
//   the AXI protocol checks and the unloaded-line sentinel and counter. Changed for kmer (Gate 1 Task 4): module name
//   km_axi_rd_bfm; ID width a parameter (ID_W, default 6 = km_probe's ARID); loader load_img for tbprep's
//   img_c<c>.txt; the service model set at run time by configure() (memory models M0-M3 in one simulation); the
//   source's error injection (+err_at, +spurious_id, +drop_ar, +late_ar) replaced by one run-time knob,
//   inject_slverr(): every beat of one chosen line answers SLVERR (km_probe's sticky rresp_err, ruling T4-rresp).
//
// km_axi_rd_bfm: a multi-ID, read-only AXI4 memory model with a sparse 64 B-line image, for tb_km_probe and
// tb_km_top (docs/rtl.md §9.2, §9.3).
//
// MEMORY. `mem` is an associative array keyed by the global line index (address >> 6). The testbench fills it with
// clear_mem / load_img / poke_line (hierarchical calls). A beat of a line that is not in `mem` returns
// {8{64'hBAD0_BAD0_BAD0_BAD0}} ^ 512'(line) and counts in n_unloaded_reads, so a stray address shows up in the data
// and in a counter. load_img reads tbprep's img_c<c>.txt (docs/rtl.md §9.1): one line per stored 64 B line,
// `<local line: 8 hex> <data: 128 hex>`, the data the line as a little-endian number (byte 0 = bits [7:0], cell j =
// bits [32j+31:32j]), so $fscanf("%h %h") gives the bus word directly. Local line l goes to global line
// base_line + l. Verilator 5.020 cannot $readmemh into a dynamic array (the source model's note), and this format has
// explicit addresses anyway: the file is read with $fscanf.
//
// SERVICE MODEL (configure(), or the plusargs read at time 0 as defaults). An accepted AR becomes a queued request
// {addr, len, id, t_elig} that is eligible from t_elig = acceptance cycle + rlat + U(0..rjit). Eligible requests
// become active bursts; active bursts emit beats into one registered R slot (RVALID holds until RREADY).
//   ooo=1: any eligible queued request whose ID has no older queued or active request may start next, chosen at
//       random. ooo=0: only the oldest queued request may start (in order).
//   interleave=0: one burst at a time, beats contiguous. interleave=1: up to 4 bursts of distinct IDs active at once;
//       each beat goes to a randomly chosen active burst.
// Per-ID order holds in every mode. With rlat = 0 and no gaps the model sustains one beat per cycle.
//   arq: acceptance depth (default 64, <= ARQ_MAX): ARREADY is low while arq requests are outstanding.
//   argap / rgap (per mille): ARREADY low with that probability per cycle when not full; an R gap cycle with that
//       probability per beat.
// Every random choice comes from one xorshift32 seeded by the configured seed, re-seeded at reset. configure() is
// called while rst_n is low; the new values take effect at the reset.
//
// ERROR INJECTION. inject_slverr(1, line): every beat of global line `line` answers RRESP = SLVERR (2'b10), with the
// memory's data; inject_slverr(0, ...) turns it off. Not affected by rst_n; off at time 0.
//
// Counters (outputs) and every state element reset with rst_n; `mem` and the injection setting do not.

`default_nettype none

module km_axi_rd_bfm #(
    parameter int SEED    = 1,
    parameter int ARQ_MAX = 128,
    parameter int ID_W    = 6
) (
    input  wire              clk,
    input  wire              rst_n,
    // ---- AXI4 AR channel ----
    input  wire  [33:0]      araddr,
    input  wire  [7:0]       arlen,
    input  wire  [ID_W-1:0]  arid,
    input  wire  [2:0]       arsize,
    input  wire  [1:0]       arburst,
    input  wire              arvalid,
    output logic             arready,
    // ---- AXI4 R channel ----
    output logic [ID_W-1:0]  rid,
    output logic [511:0]     rdata,
    output logic [1:0]       rresp,
    output logic             rlast,
    output logic             rvalid,
    input  wire              rready,
    // ---- statistics ----
    output int unsigned      n_unloaded_reads,   // beats of lines not in mem
    output int unsigned      n_ar_accepted,      // AR handshakes
    output int unsigned      n_beats_sent,       // R handshakes
    output int unsigned      n_rgap_cycles       // cycles an R gap was taken with a beat ready to go
);
    localparam logic [1:0]   RESP_OKAY     = 2'b00;
    localparam logic [1:0]   RESP_SLVERR   = 2'b10;
    localparam logic [511:0] SENT_UNLOADED = {8{64'hBAD0_BAD0_BAD0_BAD0}};
    localparam int           MAX_ACT_IL    = 4;      // active bursts with interleave=1
    localparam int           RREADY_LIMIT  = 4096;   // cycles RVALID may wait for RREADY
    localparam int           NID           = 1 << ID_W;

    // ==================================================================
    // sparse memory and the testbench's access tasks
    // ==================================================================
    logic [511:0] mem [logic [27:0]];                 // key = global line index (addr >> 6)

    task automatic clear_mem();
        mem.delete();
    endtask

    // tbprep img_c<c>.txt; returns the number of lines read. A duplicate local line is an error.
    task automatic load_img(input string path, input logic [27:0] base_line, output int nlines);
        int           fd, r;
        logic [31:0]  ll;
        logic [511:0] d;
        nlines = 0;
        fd = $fopen(path, "r");
        if (fd == 0) $fatal(1, "km_axi_rd_bfm: load_img: cannot open %s", path);
        forever begin
            r = $fscanf(fd, "%h %h\n", ll, d);
            if (r != 2) break;
            if (ll[31:26] != '0) $fatal(1, "km_axi_rd_bfm: load_img %s: local line 0x%h beyond 26 bits", path, ll);
            if (mem.exists(base_line + 28'(ll)) != 0)
                $fatal(1, "km_axi_rd_bfm: load_img %s: line 0x%h loaded twice", path, base_line + 28'(ll));
            mem[base_line + 28'(ll)] = d;
            nlines++;
        end
        if ($feof(fd) == 0) $fatal(1, "km_axi_rd_bfm: load_img %s: parse error after %0d lines", path, nlines);
        $fclose(fd);
        if (nlines < 1) $fatal(1, "km_axi_rd_bfm: load_img %s: no lines", path);
        $display("AXI_RD_BFM: %s load_img %s: %0d lines at line 0x%07h", inst, path, nlines, base_line);
    endtask

    task automatic poke_line(input logic [27:0] line, input logic [511:0] data);
        mem[line] = data;
    endtask

    bit          slv_en = 1'b0;
    logic [27:0] slv_line = '0;
    task automatic inject_slverr(input bit en, input logic [27:0] line);
        slv_en = en;
        slv_line = line;
        if (en) $display("AXI_RD_BFM: %s SLVERR on every beat of line 0x%07h", inst, line);
        else    $display("AXI_RD_BFM: %s SLVERR injection off", inst);
    endtask

    function automatic bit has_line(input logic [27:0] line);
        return mem.exists(line) != 0;
    endfunction

    // ==================================================================
    // configuration (plusargs at time 0 as defaults; configure() at run time)
    // ==================================================================
    int unsigned cfg_seed, cfg_arq, cfg_rlat, cfg_rjit, cfg_ooo, cfg_il, cfg_argap, cfg_rgap;
    string       inst;             // this instance's hierarchical name, for messages

    task automatic check_cfg();
        if (cfg_arq < 1 || cfg_arq > ARQ_MAX) $fatal(1, "km_axi_rd_bfm: arq %0d outside 1..%0d", cfg_arq, ARQ_MAX);
        if (cfg_ooo > 1) $fatal(1, "km_axi_rd_bfm: ooo %0d, want 0 or 1", cfg_ooo);
        if (cfg_il > 1) $fatal(1, "km_axi_rd_bfm: interleave %0d, want 0 or 1", cfg_il);
        if (cfg_argap > 1000) $fatal(1, "km_axi_rd_bfm: argap %0d per mille > 1000", cfg_argap);
        if (cfg_rgap > 1000) $fatal(1, "km_axi_rd_bfm: rgap %0d per mille > 1000", cfg_rgap);
    endtask

    task automatic configure(input int unsigned seed, input int unsigned rlat, input int unsigned rjit,
                             input int unsigned ooo, input int unsigned il, input int unsigned argap,
                             input int unsigned rgap);
        cfg_seed = seed; cfg_rlat = rlat; cfg_rjit = rjit; cfg_ooo = ooo; cfg_il = il;
        cfg_argap = argap; cfg_rgap = rgap;
        check_cfg();
    endtask

    initial begin : p_plusargs
        inst = $sformatf("%m");
        inst = inst.substr(0, inst.len() - 12);          // drop ".p_plusargs"
        cfg_seed = SEED;  void'($value$plusargs("seed=%d", cfg_seed));
        cfg_arq  = 64;    void'($value$plusargs("arq=%d", cfg_arq));
        cfg_rlat = 20;    void'($value$plusargs("rlat=%d", cfg_rlat));
        cfg_rjit = 0;     void'($value$plusargs("rjit=%d", cfg_rjit));
        cfg_ooo  = 1;     void'($value$plusargs("ooo=%d", cfg_ooo));
        cfg_il   = 0;     void'($value$plusargs("interleave=%d", cfg_il));
        cfg_argap = 125;  void'($value$plusargs("argap=%d", cfg_argap));
        cfg_rgap  = 125;  void'($value$plusargs("rgap=%d", cfg_rgap));
        check_cfg();
    end

    // ==================================================================
    // service state
    // ==================================================================
    typedef struct packed {
        logic [33:0]     addr;
        logic [7:0]      len;          // ARLEN (beats - 1)
        logic [ID_W-1:0] id;
        logic [63:0]     t_elig;       // first cycle it may start
    } req_t;
    typedef struct packed {
        logic [27:0]     line;         // next line to send
        logic [7:0]      left;         // beats still to send, 1..64
        logic [ID_W-1:0] id;
    } act_t;

    req_t        pend [$];         // accepted, not started, in acceptance order
    act_t        act  [$];         // started, beats still to send
    logic [63:0] cyc;              // cycles since reset
    logic [31:0] prng;             // xorshift32 state
    int unsigned n_out;            // outstanding: accepted, RLAST not taken
    logic        out_last;         // the beat in the R slot is an RLAST
    int unsigned rstall;           // consecutive cycles RVALID && !RREADY
    logic        ar_wait;          // last cycle ARVALID && !ARREADY
    logic [46+ID_W:0] ar_held;     // AR payload of that cycle

    wire [31:0]  seed_init = (cfg_seed ^ 32'h9E37_79B9) == 32'd0 ? 32'h1 : (cfg_seed ^ 32'h9E37_79B9);

    function automatic logic [31:0] xs32(input logic [31:0] v);
        logic [31:0] x;
        x = v;
        x = x ^ (x << 13);
        x = x ^ (x >> 17);
        x = x ^ (x << 5);
        return x;
    endfunction

    always @(posedge clk) begin : p_svc
        if (!rst_n) begin
            pend.delete();
            act.delete();
            cyc              <= '0;
            prng             <= seed_init;
            n_out            <= 0;
            out_last         <= 1'b0;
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
            logic [31:0]      x;
            int unsigned      out_n;
            bit               slot_free;
            int unsigned      maxact;
            logic [NID-1:0]   busy;
            int               cand [ARQ_MAX];
            int               nc, pick, np, na;
            logic [46+ID_W:0] ar_now;
            x      = prng;
            out_n  = n_out;
            ar_now = {araddr, arlen, arid, arsize, arburst};

            // ---------------- AXI protocol checks ----------------
            // AXI A3.2.1: once ARVALID is asserted it stays asserted, with the payload unchanged, until ARREADY.
            if (ar_wait && !arvalid)
                $fatal(1, "km_axi_rd_bfm: %s ARVALID deasserted before ARREADY (AXI A3.2.1), cycle %0d", inst, cyc);
            if (ar_wait && arvalid && ar_now != ar_held)
                $fatal(1, "km_axi_rd_bfm: %s AR payload changed while waiting for ARREADY (AXI A3.2.1), cycle %0d",
                       inst, cyc);
            if (arvalid) begin
                if (arsize != 3'b110)
                    $fatal(1, "km_axi_rd_bfm: %s ARSIZE %0d, only 3'b110 (64 B) is legal here", inst, arsize);
                if (arburst != 2'b01)
                    $fatal(1, "km_axi_rd_bfm: %s ARBURST %0d, only INCR (2'b01) is legal here", inst, arburst);
                if (!(arlen inside {8'd0, 8'd1, 8'd3, 8'd7, 8'd15, 8'd31, 8'd63}))
                    $fatal(1, "km_axi_rd_bfm: %s ARLEN %0d: beats %0d not in {1,2,4,8,16,32,64}", inst, arlen,
                           32'(arlen) + 1);
                // burst-size alignment: implies no burst crosses a 4 KiB boundary (AXI A3.4.1)
                if ((araddr & ((34'(arlen) + 34'd1) * 34'd64 - 34'd1)) != 34'd0)
                    $fatal(1, "km_axi_rd_bfm: %s ARADDR 0x%h not aligned to its %0d-beat burst", inst, araddr,
                           32'(arlen) + 1);
            end
            if (rvalid && !rready) begin
                if (rstall >= RREADY_LIMIT)
                    $fatal(1, "km_axi_rd_bfm: %s RREADY low for more than %0d cycles with RVALID high", inst,
                           RREADY_LIMIT);
                rstall <= rstall + 1;
            end else rstall <= 0;
            ar_wait <= arvalid && !arready;
            ar_held <= ar_now;

            // ---------------- R handshake ----------------
            if (rvalid && rready) begin
                n_beats_sent <= n_beats_sent + 1;
                if (out_last) out_n = out_n - 1;
            end
            slot_free = !rvalid || rready;

            // ---------------- AR handshake ----------------
            if (arvalid && arready) begin
                req_t        r;
                int unsigned lat;
                n_ar_accepted <= n_ar_accepted + 1;
                lat = cfg_rlat;
                if (cfg_rjit != 0) begin
                    x   = xs32(x);
                    lat = lat + (x % (cfg_rjit + 1));
                end
                r.addr   = araddr;
                r.len    = arlen;
                r.id     = arid;
                r.t_elig = cyc + 64'(lat);
                pend.push_back(r);
                out_n = out_n + 1;
            end

            // ---------------- start eligible requests ----------------
            maxact = (cfg_il != 0) ? MAX_ACT_IL : 1;
            busy   = '0;
            na     = act.size();
            for (int a = 0; a < na; a++) busy[act[a].id] = 1'b1;
            for (int s = 0; s < MAX_ACT_IL; s++) begin
                np = pend.size();
                na = act.size();
                if (32'(na) < maxact && np != 0) begin
                    pick = -1;
                    if (cfg_ooo == 0) begin
                        if (pend[0].t_elig <= cyc && !busy[pend[0].id]) pick = 0;
                    end else begin
                        logic [NID-1:0] seen;
                        seen = '0;
                        nc   = 0;
                        for (int k = 0; k < np; k++) begin
                            if (!seen[pend[k].id] && !busy[pend[k].id] && pend[k].t_elig <= cyc) begin
                                cand[nc] = k;
                                nc = nc + 1;
                            end
                            seen[pend[k].id] = 1'b1;
                        end
                        if (nc != 0) begin
                            x    = xs32(x);
                            pick = cand[x % 32'(nc)];
                        end
                    end
                    if (pick >= 0) begin
                        act_t b;
                        b.line = pend[pick].addr[33:6];
                        b.left = pend[pick].len + 8'd1;
                        b.id   = pend[pick].id;
                        busy[b.id] = 1'b1;
                        act.push_back(b);
                        pend.delete(pick);
                    end
                end
            end

            // ---------------- emit one beat into the R slot ----------------
            if (slot_free) begin
                na = act.size();
                if (na != 0) begin
                    x = xs32(x);
                    if ((x % 1000) < cfg_rgap) begin
                        rvalid <= 1'b0;
                        n_rgap_cycles <= n_rgap_cycles + 1;
                    end else begin
                        int           ai;
                        act_t         b;
                        bit           hit;
                        logic [511:0] d;
                        ai = 0;
                        if (cfg_il != 0 && na > 1) begin
                            x  = xs32(x);
                            ai = int'(x % 32'(na));
                        end
                        b = act[ai];
                        // Read unconditionally, then undo: Verilator may evaluate a guarded wide read speculatively,
                        // and reading a missing associative key inserts it with value 0 (source model, 2026-11-09).
                        hit = mem.exists(b.line) != 0;
                        d   = mem[b.line];
                        if (!hit) begin
                            mem.delete(b.line);
                            d = SENT_UNLOADED ^ 512'(b.line);
                            n_unloaded_reads <= n_unloaded_reads + 1;
                        end
                        rdata    <= d;
                        rvalid   <= 1'b1;
                        rid      <= b.id;
                        rresp    <= (slv_en && b.line == slv_line) ? RESP_SLVERR : RESP_OKAY;
                        rlast    <= (b.left == 8'd1);
                        out_last <= (b.left == 8'd1);
                        if (b.left == 8'd1) begin
                            act.delete(ai);
                        end else begin
                            b.line  = b.line + 28'd1;
                            b.left  = b.left - 8'd1;
                            act.delete(ai);
                            act.insert(ai, b);
                        end
                    end
                end else begin
                    rvalid <= 1'b0;
                end
            end

            // ---------------- ARREADY for the next cycle ----------------
            x = xs32(x);
            arready <= ((x % 1000) >= cfg_argap) && (out_n < cfg_arq);
            n_out   <= out_n;
            prng    <= x;
            cyc     <= cyc + 64'd1;
        end
    end

endmodule

`default_nettype wire
