# SPDX-License-Identifier: Apache-2.0
# tb_km_hash (Gate 1 Task 3): km_hash (fmix64) against the model's known answers and 10^7 random keys.
#   make -C tb lint_hash hash JOBS=16      logs: evidence/gate1/t3/{lint_km_hash,sim_tb_km_hash,gen_home_tests}.log
# Pattern: tb/mk/fifo.mk. The known answers come from ref/gen_home_tests.py (target gen_t3, shared with home.mk);
# it reads tb/vectors/ and Task 2's tb/gen/<set>/stages/home.txt (not tbprep's output), so it depends on the stages
# stamp $(STAGES_STAMP) when tb/Makefile defines it, never on the phony `prep`. It fails unless the stage files hold
# every lookup of all 702 cases.

HASH_EVD := $(EVD_ROOT)/t3
HASH_DIR := obj_dir_tb_km_hash
HASH_SRC := $(PKG) $(RTL)/km_fifo.sv $(RTL)/km_mulc64.sv $(RTL)/km_hash.sv
T3_GEN   := $(GEN)/t3

LINT_TARGETS += lint_hash
CLEAN_DIRS   += $(HASH_DIR)
.PHONY: lint_hash build_hash hash gen_t3

lint_hash:
	$(call LINT,$(HASH_EVD)/lint_km_hash.log,km_hash,$(HASH_SRC))

# expected values for tb_km_hash and tb_km_home part 4 (tb/gen/t3/, git-ignored)
gen_t3: $(STAGES_STAMP)
	@mkdir -p $(HASH_EVD) $(T3_GEN)
	@{ $(HDR); $(KMPY) $(CORE)/ref/gen_home_tests.py $(VEC) $(GEN) $(T3_GEN) && \
	  cd $(T3_GEN) && sha256sum hash_kat.txt home_rows.txt; } > $(HASH_EVD)/gen_home_tests.log 2>&1 \
	  || { cat $(HASH_EVD)/gen_home_tests.log; echo "GEN_T3 FAILED"; exit 1; }
	@grep '^GEN_HOME_TESTS' $(HASH_EVD)/gen_home_tests.log

build_hash: FORCE
	$(call BUILD,$(HASH_DIR),tb_km_hash,$(HASH_SRC) tb_km_hash.sv)

hash: build_hash gen_t3
	$(call RUN,$(HASH_EVD)/sim_tb_km_hash.log,$(HASH_DIR)/Vtb_km_hash +kat=$(T3_GEN)/hash_kat.txt,tb_km_hash)
