# SPDX-License-Identifier: Apache-2.0
# tb_km_lane (Gate 1 Task 9): 4 x km_lane + km_net + behavioural probes and vote (docs/rtl.md §2, §6, §9.2).
#   make -C tb lint_lane lint_net lane JOBS=16
#   logs: evidence/gate1/t9/{lint_km_lane,lint_km_net,lint_km_net_n4h1,sim_tb_km_lane_h1_nv4,sim_tb_km_lane_h4_nv8}.log
# Pattern: tb/mk/fifo.mk. The TB reads tb/gen/<set>/{cases.txt,<db>/csr.txt,stages/*.txt}, so the runs depend on
# $(STAGES_STAMP) (which depends on $(PREP_STAMP)); it $fatal()s unless every set is whole (702 cases).
# Two builds: NHM 1 (four lanes per km_home: the 4:1 round-robin, a 1 x 4 request crossbar) run with one vote engine
# per 4 lanes (NV 4 at NL 16), and NHM 4 (one lane per km_home: the full 4 x 4 crossbar) run with one vote engine per
# 2 lanes (NV 8 at NL 16, ruling T5-nv). Each run covers the two latency models.
# T12-fix4: km_lane uses km_skid (its tf_*/cf_* output registers), so km_skid.sv moved into LANE_RTL.

LANE_EVD  := $(EVD_ROOT)/t9
LANE_DIR1 := obj_dir_tb_km_lane_h1
LANE_DIR4 := obj_dir_tb_km_lane_h4
LANE_RTL  := $(PKG) $(RTL)/km_fifo.sv $(RTL)/km_skid.sv $(RTL)/km_lbuf.sv $(RTL)/km_scan.sv $(RTL)/km_events.sv $(RTL)/km_mulc64.sv $(RTL)/km_hash.sv \
             $(RTL)/km_tokq.sv $(RTL)/km_replay.sv $(RTL)/km_lane.sv
NET_RTL   := $(PKG) $(RTL)/km_fifo.sv $(RTL)/km_skid.sv $(RTL)/km_home.sv $(RTL)/km_net.sv
LANE_SRC  := $(LANE_RTL) $(RTL)/km_home.sv $(RTL)/km_net.sv

LINT_TARGETS += lint_lane lint_net
CLEAN_DIRS   += $(LANE_DIR1) $(LANE_DIR4)
.PHONY: lint_lane lint_net build_lane lane

lint_lane:
	$(call LINT,$(LANE_EVD)/lint_km_lane.log,km_lane,$(LANE_RTL))

lint_net:
	$(call LINT,$(LANE_EVD)/lint_km_net.log,km_net,$(NET_RTL))
	$(call LINT,$(LANE_EVD)/lint_km_net_n4h1.log,km_net,$(NET_RTL),-GNLANE=4 -GNHM=1)

build_lane: FORCE
	$(call BUILD,$(LANE_DIR1),tb_km_lane,$(LANE_SRC) tb_km_lane.sv,-GNHM=1)
	$(call BUILD,$(LANE_DIR4),tb_km_lane,$(LANE_SRC) tb_km_lane.sv,-GNHM=4)

lane: build_lane $(STAGES_STAMP)
	$(call RUN,$(LANE_EVD)/sim_tb_km_lane_h1_nv4.log,$(LANE_DIR1)/Vtb_km_lane +gen=$(GEN) +lpe=4 +verilator+seed+1,tb_km_lane)
	$(call RUN,$(LANE_EVD)/sim_tb_km_lane_h4_nv8.log,$(LANE_DIR4)/Vtb_km_lane +gen=$(GEN) +lpe=2 +verilator+seed+2,tb_km_lane)
