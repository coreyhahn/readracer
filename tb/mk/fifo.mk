# SPDX-License-Identifier: Apache-2.0
# tb_km_fifo (Gate 1 Task 1): km_fifo at depths 2, 16, 512 and km_skid against reference queues.
#   make -C tb lint_fifo fifo JOBS=16      logs: evidence/gate1/t1/{lint_km_fifo,lint_km_skid,sim_tb_km_fifo}.log
#
# The worked example for every tb/mk/<x>.mk (included by tb/Makefile, which defines RTL, PKG, EVD_ROOT, FORCE and
# the LINT / BUILD / RUN macros). A fragment:
#   1. names its evidence directory, its sources and its obj_dir with its own prefix (here FIFO_), so fragments
#      written in parallel never collide;
#   2. appends its lint target to LINT_TARGETS (so `make lint` runs it) and its obj_dir to CLEAN_DIRS;
#   3. lints each RTL module it adds on its own (one log per module, ending "LINT CLEAN (-Wall)");
#   4. builds its testbench with $(call BUILD,...) from a target that depends on FORCE;
#   5. runs it with $(call RUN,<log>,<binary + plusargs>,<tb name>), which passes on "PASS <tb name> ...".
# A target that reads tb/gen/ depends on $(PREP_STAMP) (not on the phony `prep`), and one that reads tb/gen/<set>/stages/
# on $(STAGES_STAMP) (not on the phony `stages`): each re-runs only when its inputs changed, and never rewrites
# tb/gen/ under another task's running simulation. During the waves run only your own lint_<x> targets (`make lint`
# is for the gate close). Such a
# testbench counts what it reads (cases, lines) and $fatal()s unless it is the full set (702 cases over the five
# sets; per set synth 240, edge 70, layout 30, paired 62, real 300): a short file must never pass as a smaller set.

FIFO_EVD := $(EVD_ROOT)/t1
FIFO_DIR := obj_dir_tb_km_fifo
FIFO_SRC := $(PKG) $(RTL)/km_fifo.sv $(RTL)/km_skid.sv

LINT_TARGETS += lint_fifo
CLEAN_DIRS   += $(FIFO_DIR)
.PHONY: lint_fifo build_fifo fifo

lint_fifo:
	$(call LINT,$(FIFO_EVD)/lint_km_fifo.log,km_fifo,$(PKG) $(RTL)/km_fifo.sv)
	$(call LINT,$(FIFO_EVD)/lint_km_skid.log,km_skid,$(PKG) $(RTL)/km_skid.sv)

build_fifo: FORCE
	$(call BUILD,$(FIFO_DIR),tb_km_fifo,$(FIFO_SRC) tb_km_fifo.sv)

fifo: build_fifo
	$(call RUN,$(FIFO_EVD)/sim_tb_km_fifo.log,$(FIFO_DIR)/Vtb_km_fifo,tb_km_fifo)
