# SPDX-License-Identifier: Apache-2.0
# M5 (Gate 2 Task 4): every register starts at a random value (--x-initial unique, --x-assign unique, +verilator+rand+reset+2)
# and only the reset makes it defined.
#   make -C tb xrand JOBS=8 XRAND_PAR=14 EVD_ROOT=$PWD/evidence/gate2/t4    "XRAND 40/40 PASS"; logs: $(EVD_ROOT)/xrand/
#   make -C tb xrand XRAND_SEEDS=1 ...                                      one seed (8 items)
#   make -C tb xrand_neg ...                                                Step 4: a valid bit of km_probe without its reset
# Items per seed: the five sets at M3 (tb_km_top, NL 4), top16_abort (NL 16), tb_km_buf, tb_km_shell (NL 16, all 12 runs of
# `shell`; the item passes when all do). The obj_dirs are this file's own; the seed sets the random state and $urandom.
# No log is removed: a run counts only when its .ok stamp (macro RUN: exit 0, PASS line, no %Error) is newer than the campaign's start
# stamp ($(XR_EVD)/start.stamp).
# Known limit: the registers of km_rst have a declared initial value (0, as configured) and are not randomised.
# (shell.mk is read before this file, top.mk too: name order.)
XR_EVD      := $(EVD_ROOT)/xrand
XRAND_SEEDS ?= 1 2 3 4 5
XRAND_PAR   ?= 8
XR_DIR      ?= obj_dir_xrand
XR_ON       := +verilator+rand+reset+2
XR_BITEMS   := $(foreach s,$(SETS),set_$(s)_m3) dir_abort buf
XR_ITEMS    := $(XR_BITEMS) shell
XR_N        := $(words $(foreach n,$(XRAND_SEEDS),$(XR_ITEMS)))
XR_RUNS     := $(foreach n,$(XRAND_SEEDS),$(foreach i,$(XR_BITEMS) $(addprefix shell_,$(SHELL_ITEMS)),xr_$(i)_s$(n)))
XR_BUILDS   := xr_build_top4 xr_build_top16 xr_build_buf xr_build_shell
XR_STAMP    := $(XR_EVD)/start.stamp

CLEAN_DIRS  += $(foreach d,top4 top16 buf shell,$(XR_DIR)_$(d))
.PHONY: xrand xrand_neg xrand_start xrand_sum xrand_builds $(XR_BUILDS) $(XR_RUNS)

# VFLAGS is expanded where tb/Makefile defines it, so XINIT / XASSIGN set here would come too late: edit the flags themselves
XR_VFLAGS := $(subst --x-initial fast,--x-initial unique,$(subst --x-assign fast,--x-assign unique,$(VFLAGS)))
$(if $(and $(findstring --x-initial unique,$(XR_VFLAGS)),$(findstring --x-assign unique,$(XR_VFLAGS))),,$(error xrand.mk: no random initial state in '$(XR_VFLAGS)'))
$(XR_BUILDS): private VFLAGS := $(XR_VFLAGS)
# the flags each binary was built with, from Verilator's own record (its .d / .dat files hold the command line)
XR_FLAGS_LINE = @grep -h -m1 -o -- '--x-assign [a-z]* --x-initial [a-z]*' $(XR_DIR)_$(patsubst xr_build_%,%,$@)/*__verFiles.dat | sed 's/^/XRAND FLAGS $@: /' | grep -- '--x-assign unique --x-initial unique'
xr_build_top4: FORCE
	$(call BUILD,$(XR_DIR)_top4,tb_km_top,$(TOP_RTL) $(TOP_TB),$(TOP_G4))
	$(XR_FLAGS_LINE)
xr_build_top16: FORCE
	$(call BUILD,$(XR_DIR)_top16,tb_km_top,$(TOP_RTL) $(TOP_TB),$(TOP_G16))
	$(XR_FLAGS_LINE)
xr_build_buf: FORCE
	$(call BUILD,$(XR_DIR)_buf,tb_km_buf,$(BUF_SRC))
	$(XR_FLAGS_LINE)
xr_build_shell: FORCE
	$(call BUILD,$(XR_DIR)_shell,tb_km_shell,$(SHELL_RTL) $(SHELL_TB),$(TOP_G16))
	$(XR_FLAGS_LINE)
xrand_builds: $(XR_BUILDS)

# $(1) = seed, $(2) = set
define XR_SET_RULE
xr_set_$(2)_m3_s$(1):
	$$(call RUN,$$(XR_EVD)/s$(1)/set_$(2)_m3.log,$$(XR_DIR)_top4/Vtb_km_top +gen=$$(GEN) +run=set +set=$(2) +model=3 +seeds=2 +cases=$$(TOP_N_$(2)) $$(XR_ON) +verilator+seed+$(1),tb_km_top)
endef
define XR_SHELL_RULE
xr_shell_$(2)_s$(1):
	$$(call RUN,$$(XR_EVD)/s$(1)/shell_$(2).log,$$(XR_DIR)_shell/Vtb_km_shell +gen=$$(GEN) $$(call shell_plus,$(2)) $$(XR_ON) +verilator+seed+$(1)$(if $(filter abort_%,$(2)),$(patsubst abort_%,%,$(2))),tb_km_shell)
endef
define XR_RULE
xr_dir_abort_s$(1):
	$$(call RUN,$$(XR_EVD)/s$(1)/dir_abort.log,$$(XR_DIR)_top16/Vtb_km_top +gen=$$(GEN) +run=dir +dir=abort $$(XR_ON) +verilator+seed+$(1),tb_km_top)
xr_buf_s$(1):
	$$(call RUN,$$(XR_EVD)/s$(1)/buf.log,$$(XR_DIR)_buf/Vtb_km_buf $$(XR_ON) +verilator+seed+$(1),tb_km_buf)
endef
$(foreach n,$(XRAND_SEEDS),$(eval $(call XR_RULE,$(n))))
$(foreach n,$(XRAND_SEEDS),$(foreach s,$(SETS),$(eval $(call XR_SET_RULE,$(n),$(s)))))
$(foreach n,$(XRAND_SEEDS),$(foreach i,$(SHELL_ITEMS),$(eval $(call XR_SHELL_RULE,$(n),$(i)))))

xrand_start:
	@mkdir -p $(XR_EVD) && touch $(XR_STAMP)

# an item passes when its .ok stamp (shell: each of its stamps) is newer than the start stamp and its log holds the PASS line
xrand_sum:
	@p() { [ "$${1%.log}.ok" -nt $(XR_STAMP) ] && grep -q '^PASS tb_km_' "$$1"; }; n=0; m=""; \
	  for s in $(XRAND_SEEDS); do \
	    for i in $(XR_BITEMS); do if p $(XR_EVD)/s$$s/$$i.log; then n=$$((n + 1)); else m="$$m seed$$s:$$i"; fi; done; \
	    k=0; for i in $(SHELL_ITEMS); do if p $(XR_EVD)/s$$s/shell_$$i.log; then k=$$((k + 1)); else m="$$m seed$$s:shell_$$i"; fi; done; \
	    if [ $$k = $(words $(SHELL_ITEMS)) ]; then n=$$((n + 1)); fi; \
	  done; \
	  { $(HDR); [ -z "$$m" ] || echo "FAILED OR MISSING:$$m"; echo "XRAND $$n/$(XR_N) PASS"; } | tee $(XR_EVD)/xrand.log; [ $$n = $(XR_N) ]

xrand: $(XR_BUILDS) $(PREP_STAMP)
	@$(MAKE) --no-print-directory xrand_start
	@$(MAKE) --no-print-directory -k -j $(XRAND_PAR) $(XR_RUNS) || echo "xrand: a run failed"
	@$(MAKE) --no-print-directory xrand_sum

# Step 4 (tb/xrand_neg.sh): in a copy of rtl/, i1_v of km_probe (the issue pipeline's valid bit) loses its reset. At least
# one random-reset seed must FAIL; the default build (every register 0 at the start) is run for comparison.
xrand_neg: $(PREP_STAMP)
	@mkdir -p $(XR_EVD)
	@set -o pipefail; { $(HDR); bash $(CORE)/tb/xrand_neg.sh $(JOBS) $(XRAND_SEEDS); } 2>&1 | tee $(XR_EVD)/negative.log
