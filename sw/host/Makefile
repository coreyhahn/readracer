# SPDX-License-Identifier: Apache-2.0
# km_host, the native timed tool (Gate 2 Task 10). Run on labhost.
#   make            build/km_host          -O3 -march=native
#   make asan tsan  build-asan/km_host, build-tsan/km_host
CXX      ?= g++
WARN      = -Wall -Wextra -Werror
BASE      = -std=c++17 -march=native -pthread $(WARN)
MODS      = main fastq pack pipe ring lines dev dev_sim
HDR       = $(wildcard *.h)
OPT       = -O3
ASAN      = -O1 -g -fno-omit-frame-pointer -fsanitize=address,undefined -fno-sanitize-recover=all
TSAN      = -O1 -g -fsanitize=thread

all: build/km_host
asan: build-asan/km_host
# g++ 13's TSan aborts at start-up under labhost's mmap randomisation: run build-tsan/km_host.sh
tsan: build-tsan/km_host build-tsan/km_host.sh
build-tsan/km_host.sh:
	@mkdir -p $(@D)
	printf '#!/bin/sh\nexec setarch x86_64 -R "$${0%%.sh}" "$$@"\n' > $@ && chmod +x $@

define VARIANT
$(1)/%.o: %.cc $$(HDR) Makefile
	@mkdir -p $(1)
	$$(CXX) $$(BASE) $(2) -c $$< -o $$@
$(1)/km_host: $$(MODS:%=$(1)/%.o)
	$$(CXX) $$(BASE) $(2) $$^ -o $$@.tmp && mv $$@.tmp $$@
endef
$(eval $(call VARIANT,build,$(OPT)))
$(eval $(call VARIANT,build-asan,$(ASAN)))
$(eval $(call VARIANT,build-tsan,$(TSAN)))

clean:
	rm -rf build build-asan build-tsan
.PHONY: all asan tsan clean
