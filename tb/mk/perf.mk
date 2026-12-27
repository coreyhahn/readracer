# SPDX-License-Identifier: Apache-2.0
# Task 13: the throughput simulation of km_top at NL 16 on the two perf sets (ref/perf_set.py -> tb/gen/perf_hmp,
# tb/gen/perf_zymo; converted by ref/tbprep.py into tb/gen/perfp_hmp, tb/gen/perfp_zymo).
#   make -C tb perf_prep perf_nv4 perf_nv8 JOBS=4        (under agentctl --group fpga --nice 19 --mem 40G)
# tb_km_top built with -DKM_RATE_BFM (km_rate_bfm: 73-cycle latency, 80.41 M lines/s token bucket per channel) and
# -DKM_PERF (km_perf.svh), set sizes raised for 10,000 pairs. One obj_dir per NV; logs in evidence/gate1/t13/.
# NV is a parameter override (-GNVOTE), ruling T5-nv: both NV 4 and NV 8 are built. km_pkg's default is NV = 8 since
# fcfd2575 (ruling G1-11/T13-nv8), so perf_nv8 is the as-built configuration and perf_nv4 the comparison.

PERF_EVD   := $(EVD_ROOT)/t13
PERF_SETS  := hmp zymo
PERF_RTL   = $(TOP_RTL)
PERF_TB    := km_rate_bfm.sv km_mon.sv tb_km_top.sv
PERF_DEFS  := -DKM_RATE_BFM -DKM_PERF -GMAXF=16384 -GMAXFW=524288 -GMAXT=1048576 -GMAXL=262144 -GMAXB=131072 -GMAXW=262144
PERF_NVS   := 4 8

CLEAN_DIRS += $(foreach v,$(PERF_NVS),obj_dir_perf_nv$(v)) $(foreach s,$(PERF_SETS),$(GEN)/perfp_$(s))
.PHONY: perf_prep $(foreach v,$(PERF_NVS),build_perf_nv$(v) perf_nv$(v))

# the perf sets (tb/gen/perf_<s>, written by ref/perf_set.py) flattened for the testbench
perf_prep:
	@mkdir -p $(PERF_EVD)
	@( $(HDR); for s in $(PERF_SETS); do $(KMPY) $(CORE)/ref/tbprep.py $(GEN)/perf_$$s $(GEN)/perfp_$$s || exit 1; done; \
	  cd $(GEN) && sha256sum $(foreach s,$(PERF_SETS),perfp_$(s)/MANIFEST.sha256) ) > $(PERF_EVD)/prep.log 2>&1 \
	  || { cat $(PERF_EVD)/prep.log; echo "PERF PREP FAILED"; exit 1; }
	@echo "PERF PREP OK"; grep '^TBPREP' $(PERF_EVD)/prep.log

define PERF_RULE
build_perf_nv$(1): FORCE
	$$(call BUILD,obj_dir_perf_nv$(1),tb_km_top,$$(PERF_RTL) $$(PERF_TB),$$(PERF_DEFS) -GNLANE=16 -GNVOTE=$(1) -GNHM=4)
perf_nv$(1): build_perf_nv$(1)
	@mkdir -p $$(PERF_EVD)
	@for s in $$(PERF_SETS); do \
	  { $$(HDR); echo "# obj_dir_perf_nv$(1)/Vtb_km_top +gen=$$(GEN) +run=perf +set=perfp_$$$$s"; \
	    obj_dir_perf_nv$(1)/Vtb_km_top +gen=$$(GEN) +run=perf +set=perfp_$$$$s; } > $$(PERF_EVD)/sim_perf_nv$(1)_$$$$s.log 2>&1 \
	  || { tail -8 $$(PERF_EVD)/sim_perf_nv$(1)_$$$$s.log; echo "FAIL perf nv$(1) $$$$s"; exit 1; }; \
	  grep -q "^PASS tb_km_top perf" $$(PERF_EVD)/sim_perf_nv$(1)_$$$$s.log && ! grep -q '%Warning\|%Error' $$(PERF_EVD)/sim_perf_nv$(1)_$$$$s.log \
	  || { tail -8 $$(PERF_EVD)/sim_perf_nv$(1)_$$$$s.log; echo "FAIL perf nv$(1) $$$$s"; exit 1; }; \
	  grep '^PERF pairs\|^PASS' $$(PERF_EVD)/sim_perf_nv$(1)_$$$$s.log; done
endef
$(foreach v,$(PERF_NVS),$(eval $(call PERF_RULE,$(v))))

# ------------------------------------------------------------- Gate 2: single-end reads (evidence/gate2/single_end/)
#   make -C tb perf_se_gen perf_se_prep perf_se_nv8 perf_se_nv16 JOBS=8      (under agentctl, --mem 40G)
# The same cuts, index, memory model and P as above, one read per fragment (ref/perf_set.py --single-end):
#   <s>_se    mate 1 of the first 20,000 pairs (arch §11's single-end fragments);
#   <s>_se12  both mates of the first 10,000 pairs (exactly the reads of the paired sets above);
#   hmp_se80k mate 1 of the first 80,000 hmp_mock pairs: the ramp and drain are a quarter of hmp_se's share.
# The set sizes are raised for 80,000 fragments, so the obj_dirs are separate and the paired builds are untouched.
PERF_SE_EVD  := $(CORE)/evidence/gate2/single_end
PERF_SE_N    := 20000
PERF_SE_NL   := 80000
PERF_SE_SETS := hmp_se zymo_se hmp_se12 zymo_se12 hmp_se80k
PERF_SE_DEFS := -DKM_RATE_BFM -DKM_PERF -GMAXF=131072 -GMAXFW=1048576 -GMAXT=1048576 -GMAXL=524288 -GMAXB=262144 -GMAXW=262144
PERF_SE_HMP  := $(CORE)/data/reads/hmp_mock/hmp_mock_1000000
PERF_SE_NVS  := 8 16

CLEAN_DIRS += $(foreach v,$(PERF_SE_NVS),obj_dir_perf_se_nv$(v)) $(foreach s,$(PERF_SE_SETS),$(GEN)/perf_$(s) $(GEN)/perfp_$(s))
.PHONY: perf_se_gen perf_se_prep $(foreach v,$(PERF_SE_NVS),build_perf_se_nv$(v) perf_se_nv$(v))

perf_se_gen:
	@mkdir -p $(PERF_SE_EVD) $(GEN)
	@( $(HDR); for m in mate1 both; do \
	    echo "# kmpy ref/perf_set.py --single-end $$m --n $(PERF_SE_N)"; \
	    $(KMPY) $(CORE)/ref/perf_set.py --single-end $$m --n $(PERF_SE_N) --out $(GEN) \
	      --counts-json $(PERF_SE_EVD)/perf_counts_$$m.json || exit 1; done; \
	  echo "# kmpy ref/perf_set.py --name perf_hmp_se80k --single-end mate1 --n $(PERF_SE_NL)"; \
	  $(KMPY) $(CORE)/ref/perf_set.py --name perf_hmp_se80k --db $(CORE)/data/index_main/db --fq1 $(PERF_SE_HMP)_1.fastq \
	    --fq2 $(PERF_SE_HMP)_2.fastq --single-end mate1 --n $(PERF_SE_NL) --out $(GEN) \
	    --counts-json $(PERF_SE_EVD)/perf_counts_se80k.json || exit 1; \
	  cd $(GEN) && sha256sum $(foreach s,$(PERF_SE_SETS),perf_$(s)/MANIFEST.sha256) ) > $(PERF_SE_EVD)/perf_gen.log 2>&1 \
	  || { tail -20 $(PERF_SE_EVD)/perf_gen.log; echo "PERF SE GEN FAILED"; exit 1; }
	@echo "PERF SE GEN OK"

perf_se_prep:
	@mkdir -p $(PERF_SE_EVD)
	@( $(HDR); for s in $(PERF_SE_SETS); do $(KMPY) $(CORE)/ref/tbprep.py $(GEN)/perf_$$s $(GEN)/perfp_$$s || exit 1; done; \
	  cd $(GEN) && sha256sum $(foreach s,$(PERF_SE_SETS),perfp_$(s)/MANIFEST.sha256) ) > $(PERF_SE_EVD)/prep.log 2>&1 \
	  || { cat $(PERF_SE_EVD)/prep.log; echo "PERF SE PREP FAILED"; exit 1; }
	@echo "PERF SE PREP OK"; grep '^TBPREP' $(PERF_SE_EVD)/prep.log

define PERF_SE_SIM
	$(call RUN,$(PERF_SE_EVD)/sim_perf_nv$(1)_$(2).log,obj_dir_perf_se_nv$(1)/Vtb_km_top +gen=$(GEN) +run=perf +set=perfp_$(2) +frags=$(if $(filter %_se80k,$(2)),$(PERF_SE_NL),$(PERF_SE_N)) +se=1,tb_km_top perf)
	@grep '^PERF SE [ruv]' $(PERF_SE_EVD)/sim_perf_nv$(1)_$(2).log

endef
define PERF_SE_RULE
build_perf_se_nv$(1): FORCE
	$$(call BUILD,obj_dir_perf_se_nv$(1),tb_km_top,$$(PERF_RTL) $$(PERF_TB),$$(PERF_SE_DEFS) -GNLANE=16 -GNVOTE=$(1) -GNHM=4)
perf_se_nv$(1): build_perf_se_nv$(1)
	$$(foreach s,$$(PERF_SE_SETS),$$(call PERF_SE_SIM,$(1),$$(s)))
endef
$(foreach v,$(PERF_SE_NVS),$(eval $(call PERF_SE_RULE,$(v))))
