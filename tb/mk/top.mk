# SPDX-License-Identifier: Apache-2.0
# tb_km_top (Gate 1 Task 10): the whole engine, km_top, against the committed vector sets and ref/gen_directed.py's
# directed cases (docs/rtl.md §9.3; Review Focus 1-5).
#   make -C tb lint_top gen_directed sets directed top16 topnv4 top16_abort JOBS=16 [TOP_PAR=10]
#   logs: evidence/gate1/t10/
# Builds (one obj_dir each): NL 4 / NV 2 / NHM 1 (iteration: sets, directed), NL 16 / NV 8 / NHM 4 (as built, km_pkg's
# NV = 8 since fcfd2575, ruling G1-11/T13-nv8: top16, top16_abort), NL 16 / NV 4 / NHM 4 (NV is a parameter, carry 6;
# the NV of Gate 1 until fcfd2575: topnv4). lint_km_top lints km_pkg's defaults (NL 16 / NV 8 / NHM 4).
# sets: 5 sets x 4 memory models (M0-M3), each run 2 seeds (output back-pressure 0 / 30 %) x 4 batchings (one batch
# TRACE 1 and 0, 3 shuffled sub-batches TRACE 0 and 1), the set's case count asserted; "SETS 20/20 PASS".
# directed: the 18 cases below at NL 4 (the last six are Gate 2 Task 2's); "DIRECTED 18/18 PASS". top16_abort: the abort case at NL 16.
# TOP_PAR: simulations run at once by sets / directed (each single-threaded).

TOP_EVD   := $(EVD_ROOT)/t10
TOP_DIR4  := obj_dir_top_nl4
TOP_DIR16 := obj_dir_top_nl16
TOP_DIRV4 := obj_dir_top_nv4
TOP_RTL   := $(PKG) $(RTL)/km_fifo.sv $(RTL)/km_skid.sv $(RTL)/km_rst.sv $(RTL)/km_unpack.sv $(RTL)/km_dispatch.sv $(RTL)/km_lbuf.sv \
             $(RTL)/km_scan.sv $(RTL)/km_events.sv $(RTL)/km_mulc64.sv $(RTL)/km_hash.sv $(RTL)/km_tokq.sv $(RTL)/km_replay.sv \
             $(RTL)/km_lane.sv $(RTL)/km_home.sv $(RTL)/km_net.sv $(RTL)/km_probe.sv $(RTL)/km_parent_ram.sv \
             $(RTL)/km_vote.sv $(RTL)/km_rec.sv $(RTL)/km_csr.sv $(RTL)/km_top.sv
TOP_TB    := km_axi_rd_bfm.sv km_mon.sv tb_km_top.sv
TOP_G4    := -GNLANE=4 -GNVOTE=2 -GNHM=1
TOP_G16   := -GNLANE=16 -GNVOTE=8 -GNHM=4
TOP_GV4   := -GNLANE=16 -GNVOTE=4 -GNHM=4
TOP_PAR   ?= 10

DIR_GEN   := $(GEN)/directed
DIR_STAMP := $(DIR_GEN)/.stamp
DIR_DEPS  := $(CORE)/ref/gen_directed.py $(CORE)/ref/tbprep.py $(wildcard $(CORE)/ref/kmer/*.py) $(PREP_STAMP)
DIR_GENNED := malformed_mix oversize probe_overrun long_trace long_probe taxon_err depth_err
DIR_CASES  := $(DIR_GENNED) two_batches empty_batch abort csr late_tlast \
              abort_hold abort_last abort_drain abort_random calib_gate abort_push
TOP_MODELS := 0 1 2 3
TOP_SET_RUNS := $(foreach s,$(SETS),$(foreach m,$(TOP_MODELS),top_set_$(s)_m$(m)))
TOP_DIR_RUNS := $(addprefix top_dir_,$(DIR_CASES))
TOP_SET_LOGS := $(patsubst top_set_%,$(TOP_EVD)/sim_top_%.log,$(TOP_SET_RUNS))
TOP_DIR_LOGS := $(patsubst %,$(TOP_EVD)/sim_%.log,$(TOP_DIR_RUNS))
# cases per committed set (asserted by each set run)
TOP_N_synth  := 240
TOP_N_edge   := 70
TOP_N_layout := 30
TOP_N_paired := 62
TOP_N_real   := 300

LINT_TARGETS += lint_top
CLEAN_DIRS   += $(TOP_DIR4) $(TOP_DIR16) $(TOP_DIRV4) $(DIR_GEN)
.PHONY: lint_top gen_directed build_top4 build_top16 build_topnv4 sets directed top16 topnv4 top16_abort \
        $(TOP_SET_RUNS) $(TOP_DIR_RUNS)

lint_top:
	$(call LINT,$(TOP_EVD)/lint_km_rec.log,km_rec,$(PKG) $(RTL)/km_skid.sv $(RTL)/km_rec.sv)
	$(call LINT,$(TOP_EVD)/lint_km_csr.log,km_csr,$(PKG) $(RTL)/km_csr.sv)
	$(call LINT,$(TOP_EVD)/lint_km_top.log,km_top,$(TOP_RTL))
	$(call LINT,$(TOP_EVD)/lint_km_top_nl4.log,km_top,$(TOP_RTL),$(TOP_G4))
	$(call LINT,$(TOP_EVD)/lint_km_top_nv4.log,km_top,$(TOP_RTL),$(TOP_GV4))

$(DIR_STAMP): $(DIR_DEPS)
	@mkdir -p $(TOP_EVD) $(DIR_GEN)
	@( $(HDR); $(KMPY) $(CORE)/ref/gen_directed.py $(VEC) $(DIR_GEN) ) > $(TOP_EVD)/gen_directed.log 2>&1 \
	  || { tail -20 $(TOP_EVD)/gen_directed.log; echo "GEN_DIRECTED FAILED"; exit 1; }
	@grep '^GEN_DIRECTED OK 7 cases' $(TOP_EVD)/gen_directed.log
	@touch $@

gen_directed: $(DIR_STAMP)

build_top4: FORCE
	$(call BUILD,$(TOP_DIR4),tb_km_top,$(TOP_RTL) $(TOP_TB),$(TOP_G4))

build_top16: FORCE
	$(call BUILD,$(TOP_DIR16),tb_km_top,$(TOP_RTL) $(TOP_TB),$(TOP_G16))

build_topnv4: FORCE
	$(call BUILD,$(TOP_DIRV4),tb_km_top,$(TOP_RTL) $(TOP_TB),$(TOP_GV4))

# one set under one memory model (NL 4); the binary is built by `sets`
define TOP_SET_RULE
top_set_$(1)_m$(2):
	$$(call RUN,$$(TOP_EVD)/sim_top_$(1)_m$(2).log,$$(TOP_DIR4)/Vtb_km_top +gen=$$(GEN) +run=set +set=$(1) +model=$(2) +seeds=2 +cases=$$(TOP_N_$(1)) +verilator+seed+$(2)1,tb_km_top)
endef
$(foreach s,$(SETS),$(foreach m,$(TOP_MODELS),$(eval $(call TOP_SET_RULE,$(s),$(m)))))

define TOP_DIR_RULE
top_dir_$(1):
	$$(call RUN,$$(TOP_EVD)/sim_top_dir_$(1).log,$$(TOP_DIR4)/Vtb_km_top +gen=$$(GEN) +run=dir +dir=$(1) +verilator+seed+7,tb_km_top)
endef
$(foreach d,$(DIR_CASES),$(eval $(call TOP_DIR_RULE,$(d))))

# the 20 runs in parallel (each a single-threaded simulation); every one is attempted, then counted
sets: build_top4 $(PREP_STAMP)
	@rm -f $(TOP_SET_LOGS) $(TOP_SET_LOGS:.log=.ok)
	@$(MAKE) --no-print-directory -k -j $(TOP_PAR) $(TOP_SET_RUNS) || echo "sets: a run failed"
	@$(call COUNT_OK,$(TOP_SET_LOGS)); \
	  { $(HDR); echo "SETS $$n/20 PASS"; } | tee $(TOP_EVD)/sets.log; [ "$$n" = 20 ]

directed: build_top4 $(DIR_STAMP)
	@rm -f $(TOP_DIR_LOGS) $(TOP_DIR_LOGS:.log=.ok)
	@$(MAKE) --no-print-directory -k -j $(TOP_PAR) $(TOP_DIR_RUNS) || echo "directed: a run failed"
	@$(call COUNT_OK,$(TOP_DIR_LOGS)); \
	  { $(HDR); echo "DIRECTED $$n/$(words $(DIR_CASES)) PASS"; } | tee $(TOP_EVD)/directed.log; [ "$$n" = $(words $(DIR_CASES)) ]

top16: build_top16 $(PREP_STAMP)
	$(call RUN,$(TOP_EVD)/sim_top_nl16.log,$(TOP_DIR16)/Vtb_km_top +gen=$(GEN) +run=all +model=3 +seeds=2 +cases=702 +verilator+seed+16,tb_km_top NL16 702 cases)

topnv4: build_topnv4 $(PREP_STAMP)
	$(call RUN,$(TOP_EVD)/sim_top_nl16_nv4.log,$(TOP_DIRV4)/Vtb_km_top +gen=$(GEN) +run=all +model=2 +seeds=2 +cases=702 +verilator+seed+4,tb_km_top NL16 702 cases)

# ABORT at NL 16 (review m5): both abort modes through the 16-lane km_net
top16_abort: build_top16 $(PREP_STAMP)
	$(call RUN,$(TOP_EVD)/sim_top16_dir_abort.log,$(TOP_DIR16)/Vtb_km_top +gen=$(GEN) +run=dir +dir=abort +verilator+seed+17,tb_km_top dir abort NL16)
