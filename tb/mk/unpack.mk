# SPDX-License-Identifier: Apache-2.0
# tb_km_unpack (Gate 1 Task 6): km_unpack -> km_dispatch (order FIFO) -> km_lbuf x NL (docs/rtl.md §2.5, §6.5).
#   make -C tb lint_unpack unpack JOBS=16
#   logs: evidence/gate1/t6/{lint_km_unpack,lint_km_dispatch,lint_km_lbuf,gen_unpack,sim_tb_km_unpack}.log
#
# Inputs: ref/gen_unpack_tests.py (ledger ruling P-2) reads the committed vector sets (tb/vectors/<set>/cases.json,
# through vecfmt.parse_fragment) directly, not tb/gen/<set>/, so this testbench needs no prep. It writes
# tb/gen/unpack/{beats,batches,frags}.txt + MANIFEST.sha256 (atomic renames) when the script, the model's vecfmt or a
# vector set changed; the stamp is the manifest. The testbench $fatal()s unless it read UNPACK_CASES committed cases
# and UNPACK_DIRECTED directed fragments.

UNPACK_EVD   := $(EVD_ROOT)/t6
UNPACK_DIR   := obj_dir_tb_km_unpack
UNPACK_GEN   := $(GEN)/unpack
UNPACK_STAMP := $(UNPACK_GEN)/MANIFEST.sha256
UNPACK_CASES := 702
UNPACK_DIRECTED := 1404
UNPACK_ARGS  := +gen=$(UNPACK_GEN) +exp_cases=$(UNPACK_CASES) +exp_directed=$(UNPACK_DIRECTED)
UNPACK_RTL   := $(RTL)/km_fifo.sv $(RTL)/km_skid.sv $(RTL)/km_unpack.sv $(RTL)/km_dispatch.sv $(RTL)/km_lbuf.sv
UNPACK_SRC   := $(PKG) $(UNPACK_RTL)
UNPACK_DEPS  := $(CORE)/ref/gen_unpack_tests.py $(CORE)/ref/kmer/vecfmt.py \
                $(wildcard $(addprefix $(VEC)/,$(addsuffix /cases.json,$(SETS))))

LINT_TARGETS += lint_unpack
CLEAN_DIRS   += $(UNPACK_DIR)
.PHONY: lint_unpack gen_unpack build_unpack unpack

lint_unpack:
	$(call LINT,$(UNPACK_EVD)/lint_km_unpack.log,km_unpack,$(PKG) $(RTL)/km_skid.sv $(RTL)/km_unpack.sv)
	$(call LINT,$(UNPACK_EVD)/lint_km_dispatch.log,km_dispatch,$(PKG) $(RTL)/km_fifo.sv $(RTL)/km_skid.sv $(RTL)/km_dispatch.sv)
	$(call LINT,$(UNPACK_EVD)/lint_km_lbuf.log,km_lbuf,$(PKG) $(RTL)/km_fifo.sv $(RTL)/km_lbuf.sv)

$(UNPACK_STAMP): $(UNPACK_DEPS)
	@mkdir -p $(UNPACK_EVD) $(UNPACK_GEN)
	@( $(HDR); $(KMPY) $(CORE)/ref/gen_unpack_tests.py $(VEC) $(UNPACK_GEN) && cat $(UNPACK_GEN)/MANIFEST.sha256 \
	  && cd $(GEN) && sha256sum unpack/MANIFEST.sha256 ) > $(UNPACK_EVD)/gen_unpack.log 2>&1 \
	  || { cat $(UNPACK_EVD)/gen_unpack.log; echo "GEN_UNPACK FAILED"; exit 1; }
	@grep '^GEN_UNPACK ' $(UNPACK_EVD)/gen_unpack.log

gen_unpack: $(UNPACK_STAMP)

build_unpack: FORCE
	$(call BUILD,$(UNPACK_DIR),tb_km_unpack,$(UNPACK_SRC) tb_km_unpack.sv)

unpack: build_unpack $(UNPACK_STAMP)
	$(call RUN,$(UNPACK_EVD)/sim_tb_km_unpack.log,$(UNPACK_DIR)/Vtb_km_unpack $(UNPACK_ARGS),tb_km_unpack)
