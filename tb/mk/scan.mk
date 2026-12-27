# SPDX-License-Identifier: Apache-2.0
# tb_km_scan (Gate 1 Task 7): km_scan + km_events against the stage files of the five committed sets and 10^5 seeded
# random fragments.
#   make -C tb lint_scan scan JOBS=16
#   logs: evidence/gate1/t7/{lint_km_scan,lint_km_events,gen_scan_tests,sim_tb_km_scan}.log
# Pattern: tb/mk/fifo.mk. The random fragments and their expected items / events come from ref/gen_scan_tests.py
# (target gen_t7, tb/gen/t7/, git-ignored; every file replaced atomically, sha256 in the log). The committed sets are
# read from tb/gen/<set>/cases.txt ($(PREP_STAMP)) and tb/gen/<set>/stages/ ($(STAGES_STAMP)).

SCAN_EVD   := $(EVD_ROOT)/t7
SCAN_DIR   := obj_dir_tb_km_scan
SCAN_SRC   := $(PKG) $(RTL)/km_scan.sv $(RTL)/km_events.sv
T7_GEN     := $(GEN)/t7
SCAN_NRAND ?= 100000
SCAN_NSCAN ?= 5000
SCAN_SEED  ?= 7

LINT_TARGETS += lint_scan
CLEAN_DIRS   += $(SCAN_DIR)
.PHONY: lint_scan build_scan scan gen_t7

lint_scan:
	$(call LINT,$(SCAN_EVD)/lint_km_scan.log,km_scan,$(PKG) $(RTL)/km_scan.sv)
	$(call LINT,$(SCAN_EVD)/lint_km_events.log,km_events,$(PKG) $(RTL)/km_events.sv)

gen_t7:
	@mkdir -p $(SCAN_EVD) $(T7_GEN)
	@{ $(HDR); $(KMPY) $(CORE)/ref/gen_scan_tests.py $(T7_GEN) --n $(SCAN_NRAND) --scan-n $(SCAN_NSCAN) \
	    --seed $(SCAN_SEED) --jobs $(JOBS) && \
	  cd $(T7_GEN) && sha256sum rand_in.txt rand_scan.txt rand_events.txt; } > $(SCAN_EVD)/gen_scan_tests.log 2>&1 \
	  || { cat $(SCAN_EVD)/gen_scan_tests.log; echo "GEN_T7 FAILED"; exit 1; }
	@grep '^GEN_SCAN_TESTS' $(SCAN_EVD)/gen_scan_tests.log

build_scan: FORCE
	$(call BUILD,$(SCAN_DIR),tb_km_scan,$(SCAN_SRC) tb_km_scan.sv)

scan: build_scan gen_t7 $(PREP_STAMP) $(STAGES_STAMP)
	$(call RUN,$(SCAN_EVD)/sim_tb_km_scan.log,$(SCAN_DIR)/Vtb_km_scan +gen=$(GEN) +rand=$(T7_GEN) +nrand=$(SCAN_NRAND) +nscan=$(SCAN_NSCAN),tb_km_scan)
