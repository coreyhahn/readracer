// SPDX-License-Identifier: Apache-2.0
// km_buf_pkg: register offsets, identity values and STATUS bit numbers of km_buf (docs/rtl.md §13.2). kmer Gate 2 Task 3.
`default_nettype none

package km_buf_pkg;
    // AXI-Lite byte offsets (4 KiB window)
    localparam logic [11:0] KB_ID          = 12'h000;
    localparam logic [11:0] KB_CAPS        = 12'h004;
    localparam logic [11:0] KB_CTRL        = 12'h008;
    localparam logic [11:0] KB_STATUS      = 12'h00C;
    localparam logic [11:0] KB_IN_HEAD     = 12'h010;
    localparam logic [11:0] KB_IN_TAIL     = 12'h014;
    localparam logic [11:0] KB_IN_WR       = 12'h018;
    localparam logic [11:0] KB_BATCH_BEATS = 12'h01C;
    localparam logic [11:0] KB_BATCHES     = 12'h020;
    localparam logic [11:0] KB_OUT_HEAD    = 12'h030;
    localparam logic [11:0] KB_OUT_TAIL    = 12'h034;
    localparam logic [11:0] KB_LAST_HEAD   = 12'h038;
    localparam logic [11:0] KB_LAST_INFO   = 12'h03C;
    localparam logic [11:0] KB_TLASTS      = 12'h040;

    localparam logic [31:0] KB_ID_VALUE    = 32'h4B42_0001;
    localparam logic [31:0] KB_UNMAPPED    = 32'hDEAD_C0DE;   // read of an address not listed, or write-only

    localparam int KB_QDEPTH = 4;                             // batch queue

    // KB_STATUS bits; DB_ERR .. CTRL_ERR are sticky, cleared by a flush or a reset
    localparam int KB_ST_FLUSHING  = 0;
    localparam int KB_ST_IN_ACTIVE = 1;
    localparam int KB_ST_IN_EMPTY  = 2;
    localparam int KB_ST_OUT_EMPTY = 3;
    localparam int KB_ST_DB_ERR    = 8;
    localparam int KB_ST_BATCH_ERR = 9;
    localparam int KB_ST_AXI_ERR   = 10;
    localparam int KB_ST_WR_LAG    = 11;
    localparam int KB_ST_CTRL_ERR  = 12;
endpackage

`default_nettype wire
