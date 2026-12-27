# SPDX-License-Identifier: Apache-2.0
# tb_km_vote (Gate 1 Task 5): km_vote x 2 on km_parent_ram (ports A and B), docs/rtl.md §7.
#   make -C tb lint_vote vote vote_p5 JOBS=16
#   logs: evidence/gate1/t5/{lint_km_vote,lint_km_parent_ram,gen_vote,sim_tb_km_vote,sim_tb_km_vote_p5}.log
# vote runs the testbench at its default parent-RAM latency P = 4 (km_parent_ram's minimum since T12-fix3, km_top's PRL);
# vote_p5 at P = 5 (-GP=5, its own obj_dir): km_parent_ram's NPB > 1 path (more than one register per bank after the
# URAM read), which km_top does not build (fix 3 review; replaces vote_p4, which since fix 3 built the default).
# The test vectors (tb/gen/vote/, ref/gen_vote_tests.py) come from the five vector sets' tb/gen/<set>/ (prep) and
# stages/ (Task 2), and from the full main and small taxonomies (data/index_{main,small}/db/taxo.k2d); they are
# regenerated only when one of those inputs changed (stamp tb/gen/vote/.stamp). gen_vote_tests.py refuses a vector set
# that is not complete (702 cases); the testbench counts the rows it reads and the vector-set requests (+vec_cases).

VOTE_EVD   := $(EVD_ROOT)/t5
VOTE_DIR   := obj_dir_tb_km_vote
VOTE_DIR5  := obj_dir_vote_p5
VOTE_GEN   := $(GEN)/vote
VOTE_STAMP := $(VOTE_GEN)/.stamp
VOTE_GEN_JOBS ?= 16
VOTE_SRC   := $(PKG) $(RTL)/km_parent_ram.sv $(RTL)/km_vote.sv
VOTE_DEPS  := $(CORE)/ref/gen_vote_tests.py $(CORE)/ref/kmer/classify.py $(CORE)/ref/kmer/k2db.py \
              $(CORE)/ref/kmer/vecfmt.py $(CORE)/data/index_main/db/taxo.k2d $(CORE)/data/index_small/db/taxo.k2d

LINT_TARGETS += lint_vote
CLEAN_DIRS   += $(VOTE_DIR) $(VOTE_DIR5)
.PHONY: lint_vote build_vote gen_vote vote build_vote_p5 vote_p5

lint_vote:
	$(call LINT,$(VOTE_EVD)/lint_km_parent_ram.log,km_parent_ram,$(PKG) $(RTL)/km_parent_ram.sv)
	$(call LINT,$(VOTE_EVD)/lint_km_vote.log,km_vote,$(PKG) $(RTL)/km_vote.sv)

$(VOTE_STAMP): $(VOTE_DEPS) $(PREP_STAMP) $(STAGES_STAMP)
	@mkdir -p $(VOTE_EVD) $(VOTE_GEN)
	@set -o pipefail; ( $(HDR); $(KMPY) $(CORE)/ref/gen_vote_tests.py $(VOTE_GEN) --jobs $(VOTE_GEN_JOBS) ) > $(VOTE_EVD)/gen_vote.log 2>&1 \
	  || { tail -20 $(VOTE_EVD)/gen_vote.log; echo "GEN_VOTE FAILED"; exit 1; }
	@grep '^GEN_VOTE OK' $(VOTE_EVD)/gen_vote.log
	@touch $@

gen_vote: $(VOTE_STAMP)

build_vote: FORCE
	$(call BUILD,$(VOTE_DIR),tb_km_vote,$(VOTE_SRC) tb_km_vote.sv)

vote: build_vote $(VOTE_STAMP)
	$(call RUN,$(VOTE_EVD)/sim_tb_km_vote.log,$(VOTE_DIR)/Vtb_km_vote +dir=$(VOTE_GEN) +vec_cases=702 +seed=1,tb_km_vote)

build_vote_p5: FORCE
	$(call BUILD,$(VOTE_DIR5),tb_km_vote,$(VOTE_SRC) tb_km_vote.sv,-GP=5)

vote_p5: build_vote_p5 $(VOTE_STAMP)
	$(call RUN,$(VOTE_EVD)/sim_tb_km_vote_p5.log,$(VOTE_DIR5)/Vtb_km_vote +dir=$(VOTE_GEN) +vec_cases=702 +seed=1,tb_km_vote)
