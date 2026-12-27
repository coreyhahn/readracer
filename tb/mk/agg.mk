# SPDX-License-Identifier: Apache-2.0
# Negative tests of the aggregates (tb/agg_neg.sh, stub simulations, no Verilator, a few seconds each): a run that prints its PASS line and
# then exits 1 must not be counted by sets / directed / shell / xrand, nor by the netlist scripts (tb/netlist/neg_test.sh).
#   make -C tb neg_agg        "AGG_NEG <aggregate> n/n PASS" for each and "NETLIST_NEG n/n PASS"; one of them: make -C tb neg_shell
AGG_NEG := neg_sets neg_directed neg_shell neg_xrand
.PHONY: neg_agg neg_netlist $(AGG_NEG)
$(AGG_NEG): neg_%:
	@bash $(CORE)/tb/agg_neg.sh $*
neg_netlist:
	@bash $(CORE)/tb/netlist/neg_test.sh
neg_agg: $(AGG_NEG) neg_netlist
