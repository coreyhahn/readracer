# SPDX-License-Identifier: Apache-2.0
# tb_km_bfm and tb_km_probe (Gate 1 Task 4): the sparse multi-ID read BFM's self-test and km_probe under memory
# models M0-M3 x 2 seeds on every vector database, the directed probes and the fault image (docs/rtl.md §8, §9.2).
#   make -C tb lint_probe bfm probe JOBS=16
#   logs: evidence/gate1/t4/{lint_km_probe,sim_tb_km_bfm,sim_tb_km_probe}.log
# The simulations read tb/gen/ (tbprep, Task 1) and tb/gen/<set>/stages/probe.txt (dump_stages, Task 2): they depend
# on $(PREP_STAMP) and $(STAGES_STAMP), never on the phony prep / stages. Each TB counts what it reads (image lines,
# cases, probe.txt rows) and $fatal()s unless it is the full committed set.

PROBE_EVD := $(EVD_ROOT)/t4
BFM_DIR   := obj_dir_tb_km_bfm
PROBE_DIR := obj_dir_tb_km_probe
PROBE_SRC := $(PKG) $(RTL)/km_fifo.sv $(RTL)/km_probe.sv

LINT_TARGETS += lint_probe
CLEAN_DIRS   += $(BFM_DIR) $(PROBE_DIR)
.PHONY: lint_probe build_bfm bfm build_probe probe

lint_probe:
	$(call LINT,$(PROBE_EVD)/lint_km_probe.log,km_probe,$(PROBE_SRC))

build_bfm: FORCE
	$(call BUILD,$(BFM_DIR),tb_km_bfm,km_axi_rd_bfm.sv tb_km_bfm.sv)

bfm: build_bfm $(PREP_STAMP)
	$(call RUN,$(PROBE_EVD)/sim_tb_km_bfm.log,$(BFM_DIR)/Vtb_km_bfm,tb_km_bfm)

build_probe: FORCE
	$(call BUILD,$(PROBE_DIR),tb_km_probe,$(PROBE_SRC) km_axi_rd_bfm.sv tb_km_probe.sv)

probe: build_probe $(PREP_STAMP) $(STAGES_STAMP)
	$(call RUN,$(PROBE_EVD)/sim_tb_km_probe.log,$(PROBE_DIR)/Vtb_km_probe,tb_km_probe)
