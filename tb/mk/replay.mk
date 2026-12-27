# SPDX-License-Identifier: Apache-2.0
# tb_km_replay (Gate 1 Task 8): km_tokq + km_replay against Task 2's stage files and the vector sets' TRACE records,
# lookups answered out of order after 1-300 cycles, plus directed fragments (docs/rtl.md §6.1-§6.5).
#   make -C tb lint_replay replay JOBS=16     logs: evidence/gate1/t8/{lint_km_tokq,lint_km_replay,sim_tb_km_replay_seed<1-4>}.log
# Pattern: tb/mk/fifo.mk. The TB reads tb/gen/<set>/{cases.txt,<db>/csr.txt,stages/*.txt}, so the run depends on
# $(STAGES_STAMP) (which depends on $(PREP_STAMP)); it $fatal()s unless every set is whole (702 cases).

REPLAY_EVD := $(EVD_ROOT)/t8
REPLAY_DIR := obj_dir_tb_km_replay
REPLAY_SRC := $(PKG) $(RTL)/km_fifo.sv $(RTL)/km_tokq.sv $(RTL)/km_replay.sv

LINT_TARGETS += lint_replay
CLEAN_DIRS   += $(REPLAY_DIR)
.PHONY: lint_replay build_replay replay

lint_replay:
	$(call LINT,$(REPLAY_EVD)/lint_km_tokq.log,km_tokq,$(PKG) $(RTL)/km_fifo.sv $(RTL)/km_tokq.sv)
	$(call LINT,$(REPLAY_EVD)/lint_km_replay.log,km_replay,$(PKG) $(RTL)/km_replay.sv)

build_replay: FORCE
	$(call BUILD,$(REPLAY_DIR),tb_km_replay,$(REPLAY_SRC) tb_km_replay.sv)

# four seeds (random beats, gaps, ready patterns, result delays 1-300 and return order), one log each
replay: build_replay $(STAGES_STAMP)
	$(call RUN,$(REPLAY_EVD)/sim_tb_km_replay_seed1.log,$(REPLAY_DIR)/Vtb_km_replay +gen=$(GEN) +verilator+seed+1,tb_km_replay)
	$(call RUN,$(REPLAY_EVD)/sim_tb_km_replay_seed2.log,$(REPLAY_DIR)/Vtb_km_replay +gen=$(GEN) +verilator+seed+2,tb_km_replay)
	$(call RUN,$(REPLAY_EVD)/sim_tb_km_replay_seed3.log,$(REPLAY_DIR)/Vtb_km_replay +gen=$(GEN) +verilator+seed+3,tb_km_replay)
	$(call RUN,$(REPLAY_EVD)/sim_tb_km_replay_seed4.log,$(REPLAY_DIR)/Vtb_km_replay +gen=$(GEN) +verilator+seed+4,tb_km_replay)
