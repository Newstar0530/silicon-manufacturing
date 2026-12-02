"""Unit tests for RQ2 qualification gates, tool ramp-up, and cost disaggregation."""

from __future__ import annotations

import sys
import unittest
from dataclasses import replace
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from rq2_model import RQ2Params, solve_rq2_plan
from testbed_loader import infer_flow_factor_utilization, load_network, load_scenario

TESTBED = ROOT / "TestBed" / "TestBed"
SCEN_90 = TESTBED / "Demand" / "Demand_18" / "90_BN_util" / "CV_025" / "uncorrelated"


@unittest.skipUnless(SCEN_90.exists(), "Local TestBed dataset not present")
class RQ2ModelTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        util = infer_flow_factor_utilization(SCEN_90)
        cls.network = load_network(TESTBED, flow_factor_utilization=util)
        cls.scenario = load_scenario(cls.network, SCEN_90, horizon=18, include_wip=True, max_epochs=1)

    def test_lead_beyond_horizon_orders_zero_tools(self) -> None:
        params = RQ2Params(
            allow_tool_expansion=True,
            delivery_lead_weeks=16,
            qual_delay_weeks=4,
            tool_amortized_cost=100.0,
        )
        res = solve_rq2_plan(self.network, self.scenario, params, time_limit=10.0)
        self.assertEqual(res["tools_ordered_total"], 0)
        self.assertEqual(res["cost_breakdown"]["tool_procurement_cost"], 0.0)

    def test_early_tool_trigger_reduces_backlog_and_disaggregates_costs(self) -> None:
        base = solve_rq2_plan(
            self.network,
            self.scenario,
            RQ2Params(allow_tool_expansion=False),
            time_limit=10.0,
        )
        exp = solve_rq2_plan(
            self.network,
            self.scenario,
            RQ2Params(
                allow_tool_expansion=True,
                delivery_lead_weeks=4,
                qual_delay_weeks=0,
                tool_amortized_cost=2000.0,
            ),
            time_limit=10.0,
        )
        self.assertGreater(exp["tools_ordered_total"], 0)
        self.assertLess(exp["backlog_area_1000_chip_weeks"], base["backlog_area_1000_chip_weeks"])
        cb = exp["cost_breakdown"]
        self.assertAlmostEqual(
            cb["backlog_cost"] + cb["inventory_cost"] + cb["outsourcing_cost"] + cb["tool_procurement_cost"],
            cb["total_synthetic_cost"],
            places=5,
        )


if __name__ == "__main__":
    unittest.main()
