# SPDX-License-Identifier: Apache-2.0
# tb_km_shell (Gate 2 Task 4): km_buf and km_top together behind the memory-mapped XDMA model and four slices on every link.
#   make -C tb shell JOBS=16 EVD_ROOT=$PWD/evidence/gate2/t4/regress [SHELL_PAR=8]      logs: $(EVD_ROOT)/shell/
# shell: NL 16 / NV 8 / NHM 4 as built: the five sets, 200 random ABORTs (4 x 50), the tlast edge sweep, the full output
# ring, batches longer than the input ring; "SHELL 12/12 PASS" and then "PASS tb_km_shell". build_shell4 is the NL 4 build of the mutant campaign.
# File mode (Task 11): $(SHELL_DIR16)/Vtb_km_shell +in_bin= +batches= +db= +out_bin= +counters=   (tb_km_shell.sv's header)
SHELL_EVD   := $(EVD_ROOT)/shell
SHELL_DIR16 := obj_dir_shell_nl16
SHELL_DIR4  := obj_dir_shell_nl4
SHELL_RTL    = $(TOP_RTL) $(RTL)/km_buf_pkg.sv $(RTL)/km_buf_ram.sv $(RTL)/km_buf.sv
SHELL_TB    := km_axi_rd_bfm.sv km_mon.sv km_xdma_bfm.sv tb_km_shell.sv
SHELL_PAR   ?= 8
SHELL_SEED  ?= 1
SHELL_ARGS  ?=
SHELL_NAB   ?= 50
SHELL_ITEMS := $(addprefix set_,$(SETS)) abort_1 abort_2 abort_3 abort_4 edge full long
SHELL_RUNS  := $(addprefix shell_,$(SHELL_ITEMS))
SHELL_LOGS  := $(patsubst %,$(SHELL_EVD)/sim_shell_%.log,$(SHELL_ITEMS))
# the run's plusargs: set_<s>, abort_<n>, edge, full, long
shell_plus   = $(if $(filter set_%,$(1)),+run=set +set=$(patsubst set_%,%,$(1)),$(if $(filter abort_%,$(1)),+run=abort +nab=$(SHELL_NAB),+run=$(1)))
shell_seed   = $(SHELL_SEED)$(if $(filter abort_%,$(1)),$(patsubst abort_%,%,$(1)),0)

LINT_TARGETS += lint_shell
CLEAN_DIRS   += $(SHELL_DIR16) $(SHELL_DIR4)
.PHONY: lint_shell build_shell build_shell4 shell shell_file $(SHELL_RUNS)

# top.mk is read after this file (name order), so its lists are expanded when a recipe runs
lint_shell:
	$(call LINT,$(SHELL_EVD)/lint_tb_km_shell.log,tb_km_shell,$(SHELL_RTL) $(SHELL_TB))

build_shell: FORCE
	$(call BUILD,$(SHELL_DIR16),tb_km_shell,$(SHELL_RTL) $(SHELL_TB),$(TOP_G16))

build_shell4: FORCE
	$(call BUILD,$(SHELL_DIR4),tb_km_shell,$(SHELL_RTL) $(SHELL_TB),$(TOP_G4))

# one run; the binary is built by `shell`. SHELL_BIN: another build's binary (xrand, mutants)
SHELL_BIN   ?= $(SHELL_DIR16)
$(SHELL_RUNS): shell_%:
	$(call RUN,$(SHELL_EVD)/sim_shell_$*.log,$(SHELL_BIN)/Vtb_km_shell +gen=$(GEN) $(call shell_plus,$*) +verilator+seed+$(call shell_seed,$*) $(SHELL_ARGS),tb_km_shell)

shell: build_shell $(PREP_STAMP)
	@rm -f $(SHELL_LOGS) $(SHELL_LOGS:.log=.ok)
	@$(MAKE) --no-print-directory -k -j $(SHELL_PAR) $(SHELL_RUNS) || echo "shell: a run failed"
	@$(call COUNT_OK,$(SHELL_LOGS)); \
	  { $(HDR); echo "SHELL $$n/$(words $(SHELL_ITEMS)) PASS"; [ "$$n" != $(words $(SHELL_ITEMS)) ] || echo "PASS tb_km_shell"; } \
	  | tee $(SHELL_EVD)/shell.log; [ "$$n" = $(words $(SHELL_ITEMS)) ]

# file mode against committed vectors, and with a flipped image bit (tb/shell_file_test.py)
shell_file: build_shell $(PREP_STAMP)
	@mkdir -p $(SHELL_EVD)
	@( $(HDR); $(KMPY) $(CORE)/tb/shell_file_test.py $(SHELL_DIR16)/Vtb_km_shell $(GEN) $(CORE)/.scratch/shell_file ) 2>&1 | tee $(SHELL_EVD)/shell_file.log
	@grep -q '^FILE MODE 4/4 PASS' $(SHELL_EVD)/shell_file.log
