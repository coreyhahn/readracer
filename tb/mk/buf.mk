# SPDX-License-Identifier: Apache-2.0
# tb_km_buf (Gate 2 Task 3): km_buf, the memory-mapped ring adapter, against a memory-mapped XDMA model and a
# behavioural engine that follows docs/rtl.md §2.5's ABORT rule, eight register slices away.
#   make -C tb lint_buf buf JOBS=8     logs: evidence/gate2/t3/fix1/{lint_km_buf,lint_km_buf_ram,sim_tb_km_buf_s<seed>}.log
BUF_EVD   ?= $(CORE)/evidence/gate2/t3/fix1
BUF_DIR   := obj_dir_tb_km_buf
BUF_SEEDS ?= 1 2 3 4
BUF_RTL   := $(RTL)/km_buf_pkg.sv $(RTL)/km_fifo.sv $(RTL)/km_skid.sv $(RTL)/km_buf_ram.sv $(RTL)/km_buf.sv
BUF_SRC   := $(BUF_RTL) km_xdma_bfm.sv tb_km_buf.sv

LINT_TARGETS += lint_buf
CLEAN_DIRS   += $(BUF_DIR)
.PHONY: lint_buf build_buf buf $(addprefix buf_s,$(BUF_SEEDS))

lint_buf:
	$(call LINT,$(BUF_EVD)/lint_km_buf_ram.log,km_buf_ram,$(RTL)/km_buf_ram.sv)
	$(call LINT,$(BUF_EVD)/lint_km_buf.log,km_buf,$(BUF_RTL))

build_buf: FORCE
	$(call BUILD,$(BUF_DIR),tb_km_buf,$(BUF_SRC))

$(addprefix buf_s,$(BUF_SEEDS)): buf_s%: build_buf
	$(call RUN,$(BUF_EVD)/sim_tb_km_buf_s$*.log,$(BUF_DIR)/Vtb_km_buf +verilator+seed+$*,tb_km_buf)

buf: $(addprefix buf_s,$(BUF_SEEDS))
