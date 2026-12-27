# SPDX-License-Identifier: Apache-2.0
# tb_km_home (Gate 1 Task 3): km_home (Barrett hc % C, keyfield, channel, local line), four parts (tb_km_home.sv).
#   make -C tb lint_home home JOBS=16      logs: evidence/gate1/t3/{lint_km_home,lint_km_home_w16,sim_tb_km_home}.log
# Pattern: tb/mk/fifo.mk. Part 4's rows come from ref/gen_home_tests.py (target gen_t3 in hash.mk): the stage-file
# rows exist once Task 2's tb/gen/<set>/stages/home.txt does (the log's "stage rows" count says how many were run).

HOME_EVD := $(EVD_ROOT)/t3
HOME_DIR := obj_dir_tb_km_home
HOME_SRC := $(PKG) $(RTL)/km_fifo.sv $(RTL)/km_home.sv

LINT_TARGETS += lint_home
CLEAN_DIRS   += $(HOME_DIR)
.PHONY: lint_home build_home home

lint_home:
	$(call LINT,$(HOME_EVD)/lint_km_home.log,km_home,$(HOME_SRC))
	$(call LINT,$(HOME_EVD)/lint_km_home_w16.log,km_home,$(HOME_SRC),-GXW=16 -GCW=8)

build_home: FORCE
	$(call BUILD,$(HOME_DIR),tb_km_home,$(HOME_SRC) tb_km_home.sv)

home: build_home gen_t3
	$(call RUN,$(HOME_EVD)/sim_tb_km_home.log,$(HOME_DIR)/Vtb_km_home +rows=$(T3_GEN)/home_rows.txt,tb_km_home)
