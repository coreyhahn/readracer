# SPDX-License-Identifier: Apache-2.0
# Gate 2 Task 2: additions to tb/mk/top.mk (read after it: tb/Makefile includes mk/*.mk in name order).
#   make -C tb lint_rst top16_abort_random top16_abort_edge JOBS=16 EVD_ROOT=$PWD/evidence/gate2/t2
# The six Gate 2 directed cases (abort_hold abort_last abort_drain abort_random calib_gate abort_push) are in top.mk's DIR_CASES.

LINT_TARGETS += lint_rst
.PHONY: lint_rst top16_abort_random top16_abort_edge

lint_rst:
	$(call LINT,$(TOP_EVD)/lint_km_rst.log,km_rst,$(RTL)/km_rst.sv,-GN=16)

# 200 ABORTs at random cycles at NL 16: every one of the 16 lane resets and 8 vote engines
top16_abort_random: build_top16 $(PREP_STAMP)
	$(call RUN,$(TOP_EVD)/sim_top16_dir_abort_random.log,$(TOP_DIR16)/Vtb_km_top +gen=$(GEN) +run=dir +dir=abort_random +verilator+seed+18,tb_km_top dir abort_random NL16)

# ABORT around the batch's own tlast beat at NL 16: around its push into u_mout, and around its output handshake
top16_abort_edge: build_top16 $(PREP_STAMP)
	$(call RUN,$(TOP_EVD)/sim_top16_dir_abort_push.log,$(TOP_DIR16)/Vtb_km_top +gen=$(GEN) +run=dir +dir=abort_push +verilator+seed+19,tb_km_top dir abort_push NL16)
	$(call RUN,$(TOP_EVD)/sim_top16_dir_abort_last.log,$(TOP_DIR16)/Vtb_km_top +gen=$(GEN) +run=dir +dir=abort_last +verilator+seed+20,tb_km_top dir abort_last NL16)
