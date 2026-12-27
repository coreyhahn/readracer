# SPDX-License-Identifier: Apache-2.0
# tb_km_live (Gate 2 Task 11b): km_buf and km_top behind a socket for the real host tools. Built and run by sw/live.sh.
#   make -C tb lint_live build_live JOBS=8 EVD_ROOT=$PWD/evidence/gate2/t11b/<label>
LIVE_EVD   := $(EVD_ROOT)/live
LIVE_DIR16 := obj_dir_live_nl16
LIVE_TB    := km_axi_rd_bfm.sv km_mon.sv km_xdma_bfm.sv tb_km_live.sv
# expanded when a recipe runs: shell.mk and top.mk are read after this file
LIVE_RTL    = $(SHELL_RTL)
LINT_TARGETS += lint_live
CLEAN_DIRS   += $(LIVE_DIR16)
.PHONY: lint_live build_live
lint_live:
	$(call LINT,$(LIVE_EVD)/lint_tb_km_live.log,tb_km_live,$(LIVE_RTL) $(LIVE_TB))
build_live: FORCE
	$(call BUILD,$(LIVE_DIR16),tb_km_live,$(LIVE_RTL) $(LIVE_TB) $(CORE)/tb/km_live_dpi.cc,$(TOP_G16) -CFLAGS -std=c++17 -LDFLAGS -pthread)
