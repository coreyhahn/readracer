# SPDX-License-Identifier: Apache-2.0
# kmer Gate 1 testbenches (pattern: cores/hbm_sweep/tb/Makefile). Run on labhost, never on desktop:
#   ssh labhost 'cd /path/to/readracer && make -C tb lint prep fifo JOBS=16'
# A run longer than a minute goes under $HOME/lab/scripts/agentctl run --group fpga --nice 19 -- make ...
#
# This file holds what every testbench shares: paths, flags, the log header, the prep target and three recipe
# macros (LINT, BUILD, RUN). Each testbench brings its own tb/mk/<x>.mk (ruling G1-13, ledger P-1), which
#   - appends its lint target to LINT_TARGETS and its obj_dir to CLEAN_DIRS,
#   - defines its own build and run targets and its own obj_dir_<tb>,
#   - writes its logs to its task's evidence directory, evidence/gate1/t<N>/ (a variable of its own).
# tb/mk/fifo.mk is the worked example. `make lint` runs every LINT_TARGETS entry; `make clean` removes every
# CLEAN_DIRS entry and tb/gen/.
#
# Lint rule (controller, 2026-12-16): during the waves each task runs only its own lint_<x> targets (they rewrite that
# task's evidence logs); `make lint` (all of them) is for the gate-close regression only, since it rewrites every
# task's lint logs, Task 1's included.

# bash with pipefail: a pipeline (`verilator ... | tee log`) fails when any stage fails, so a missing tool or a crash
# that prints no % line fails the target instead of passing as clean
SHELL       := /bin/bash
.SHELLFLAGS := -o pipefail -c

CORE     := $(abspath ..)
RTL      := $(CORE)/rtl
VEC      := $(CORE)/tb/vectors
GEN      := $(CORE)/tb/gen
EVD_ROOT ?= $(CORE)/evidence/gate1
JOBS     ?= 16
SETS     := synth edge layout paired real
PKG      := $(RTL)/km_pkg.sv

# X handling of every build (Gate 2, carry M5): `make ... XINIT=unique XASSIGN=unique` for a random-initial-state build
# (run it with +verilator+rand+reset+2 +verilator+seed+<n>), in obj_dirs of its own.
XINIT    ?= fast
XASSIGN  ?= fast
VFLAGS   := --binary --timing -j $(JOBS) --unroll-count 1024 -Wall -Wno-fatal -O3 --x-assign $(XASSIGN) --x-initial $(XINIT)
LFLAGS   := --lint-only -Wall --timing

# the model's Python (uv venv of this host); run from tb/ (make -C tb)
KMPY      = bash -c 'source ../sw/env.sh && kmpy "$$@"' _

# Every log's first line: host, time, Verilator, HEAD and the number of uncommitted paths of the core outside
# evidence/ (the logs being written are under evidence/; counting them would make every header but the first dirty).
HDR       = echo "\# $$(hostname) $$(date -Iseconds) $$(verilator --version) HEAD $$(git -C $(CORE) rev-parse --short=8 HEAD) dirty=$$(git -C $(CORE) status --porcelain -- . ':(exclude)evidence' | wc -l)"

# $(call LINT,<log>,<top module>,<sources>[,<extra flags>])
#   verilator --lint-only -Wall; the log must hold no %Warning / %Error and then ends "LINT CLEAN (-Wall)".
define LINT
	@mkdir -p $(dir $(1))
	@{ $(HDR); echo "# verilator $(LFLAGS) $(4) --top-module $(2) $(notdir $(3))"; \
	  verilator $(LFLAGS) $(4) --top-module $(2) $(3) 2>&1; } | tee $(1)
	@! grep -q '%Warning\|%Error' $(1) && echo "LINT CLEAN (-Wall)" | tee -a $(1)
endef

# $(call BUILD,<obj_dir>,<tb top module>,<sources>[,<extra flags>])
#   Always invoked (targets depend on FORCE; Verilator rebuilds incrementally, and NFS mtimes from other hosts are not
#   trusted). The build log must hold no %Warning / %Error ("BUILD NOT CLEAN").
define BUILD
	@mkdir -p $(1)
	@verilator $(VFLAGS) $(4) --Mdir $(1) --top-module $(2) $(3) > $(1)/build.log 2>&1 \
	  || { tail -30 $(1)/build.log; echo "BUILD FAILED $(2)"; exit 1; }
	@! grep -q '%Warning\|%Error' $(1)/build.log || { grep '%Warning\|%Error' $(1)/build.log; echo "BUILD NOT CLEAN $(2)"; exit 1; }
	@echo "BUILD OK $(2)"
endef

# $(call RUN,<log>,<binary and plusargs>,<tb name>)
#   One simulation into <log> (header, command, output). It passes when the binary exits 0, the log holds a line
#   "PASS <tb name> ..." and no %Warning / %Error; the PASS line is echoed. Only then is the stamp <log> with .ok for .log
#   written (an old one is removed first). The aggregates (sets, directed, shell, xrand) attempt all their items and count
#   stamps, never PASS lines: a run can print its PASS line and still exit 1. Checked by `make -C tb neg_agg` (mk/agg.mk).
define RUN
	@mkdir -p $(dir $(1)); rm -f $(patsubst %.log,%.ok,$(1))
	@{ $(HDR); echo "# $(2)"; $(2); } > $(1) 2>&1 || { tail -8 $(1); echo "FAIL $(3) (exit status)"; exit 1; }
	@grep -q '^PASS $(3) ' $(1) && ! grep -q '%Warning\|%Error' $(1) || { tail -8 $(1); echo "FAIL $(3)"; exit 1; }
	@grep '^PASS $(3) ' $(1)
	@touch $(patsubst %.log,%.ok,$(1))
endef

# $(call COUNT_OK,<logs>)   shell text: n = the number of these runs that left their stamp
COUNT_OK = n=0; for f in $(patsubst %.log,%.ok,$(1)); do [ ! -f $$f ] || n=$$((n + 1)); done

LINT_TARGETS := lint_pkg
CLEAN_DIRS   := $(GEN)

.PHONY: lint lint_pkg prep prep_evidence stages clean FORCE
FORCE:

# ------------------------------------------------------------------------------------------- Task 1 (t1)
T1_EVD := $(EVD_ROOT)/t1

lint_pkg:
	$(call LINT,$(T1_EVD)/lint_km_pkg.log,km_pkg,$(PKG))

# The committed vector sets flattened for the testbenches (ref/tbprep.py): tb/gen/<set>/ for every set.
# A testbench target depends on $(PREP_STAMP), never on a phony: tbprep then runs only when a vector file or the
# flattener changed. tbprep replaces each file atomically and leaves unchanged files alone, so a simulation of another
# task reading tb/gen/ while prep re-runs sees whole files. `make prep` is the user-facing name; its log is
# tb/gen/prep.log. `make prep_evidence` re-runs it unconditionally into evidence/gate1/t1/prep.log (Task 1's evidence
# only). PREP OK requires exactly PREP_SETS sets and PREP_CASES cases.
PREP_STAMP := $(GEN)/.prep.stamp
PREP_DEPS  := $(CORE)/ref/tbprep.py $(CORE)/ref/kmer/vecfmt.py $(CORE)/ref/kmer/layout.py \
              $(wildcard $(addprefix $(VEC)/,$(addsuffix /cases.json,$(SETS)) $(addsuffix /*/*,$(SETS))))
PREP_SETS  := 5
PREP_CASES := 702

# $(call PREP,<log>)
define PREP
	@mkdir -p $(dir $(1)) $(GEN)
	@( $(HDR); for s in $(SETS); do $(KMPY) $(CORE)/ref/tbprep.py $(VEC)/$$s $(GEN)/$$s || exit 1; done; \
	  cd $(GEN) && sha256sum $(addsuffix /MANIFEST.sha256,$(SETS)) ) > $(1) 2>&1 \
	  || { cat $(1); echo "PREP FAILED"; exit 1; }
	@read s c <<< "$$(awk '/^TBPREP /{s++; c+=$$3} END{print s+0, c+0}' $(1))"; \
	  if [ "$$s" = $(PREP_SETS) ] && [ "$$c" = $(PREP_CASES) ]; then echo "PREP OK $$s sets $$c cases" | tee -a $(1); \
	  else echo "PREP FAILED: $$s sets $$c cases, expected $(PREP_SETS) sets $(PREP_CASES) cases" | tee -a $(1); exit 1; fi
endef

$(PREP_STAMP): $(PREP_DEPS)
	$(call PREP,$(GEN)/prep.log)
	@touch $@

prep: $(PREP_STAMP)

prep_evidence:
	$(call PREP,$(T1_EVD)/prep.log)
	@touch $(PREP_STAMP)

# Stage vectors (ref/dump_stages.py, Task 2): tb/gen/<set>/stages/ for every set. A testbench that reads them depends
# on $(STAGES_STAMP). dump_stages.py writes in place, so the recipe dumps into a temporary directory under tb/gen/ and
# moves each file over its old copy (rename: a reader sees the old file or the new one), skipping unchanged files,
# MANIFEST.sha256 last. Log tb/gen/stages.log; STAGES OK requires PREP_SETS sets and PREP_CASES cases.
STAGES_STAMP := $(GEN)/.stages.stamp
STAGES_DEPS  := $(PREP_STAMP) $(CORE)/ref/dump_stages.py $(CORE)/ref/tbprep.py $(wildcard $(CORE)/ref/kmer/*.py)

$(STAGES_STAMP): $(STAGES_DEPS)
	@mkdir -p $(GEN)
	@tmp=$$(mktemp -d $(GEN)/.stages_tmp.XXXXXX) || exit 1; \
	  ( $(HDR); for s in $(SETS); do $(KMPY) $(CORE)/ref/dump_stages.py $(VEC)/$$s $$tmp/$$s || exit 1; done ) \
	    > $(GEN)/stages.log 2>&1 || { cat $(GEN)/stages.log; echo "STAGES FAILED"; rm -rf -- "$$tmp"; exit 1; }; \
	  for s in $(SETS); do mkdir -p $(GEN)/$$s/stages || exit 1; \
	    for f in $$tmp/$$s/stages/*.txt $$tmp/$$s/stages/MANIFEST.sha256; do \
	      cmp -s $$f $(GEN)/$$s/stages/$${f##*/} || mv -f $$f $(GEN)/$$s/stages/ || exit 1; done; done; \
	  rm -rf -- "$$tmp"; \
	  ( cd $(GEN) && sha256sum $(addsuffix /stages/MANIFEST.sha256,$(SETS)) ) >> $(GEN)/stages.log || exit 1; \
	  read s c <<< "$$(awk '/^DUMP_STAGES /{s++; c+=$$3} END{print s+0, c+0}' $(GEN)/stages.log)"; \
	  if [ "$$s" = $(PREP_SETS) ] && [ "$$c" = $(PREP_CASES) ]; then echo "STAGES OK $$s sets $$c cases" | tee -a $(GEN)/stages.log; \
	  else echo "STAGES FAILED: $$s sets $$c cases, expected $(PREP_SETS) sets $(PREP_CASES) cases" | tee -a $(GEN)/stages.log; exit 1; fi
	@touch $@

stages: $(STAGES_STAMP)

# -------------------------------------------------------------------------------- per-testbench fragments
# sorted by name, so mk/top_g2.mk is read after mk/top.mk, whose lists it extends
-include $(sort $(wildcard mk/*.mk))

# after the includes: the prerequisite list is expanded when this line is read
lint: $(LINT_TARGETS)

clean:
	rm -rf $(CLEAN_DIRS)
