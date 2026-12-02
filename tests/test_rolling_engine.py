"""Unit tests for rolling-horizon information isolation and multi-week conservation."""

from __future__ import annotations

import copy
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from baseline_policy import TunedRollingRulePolicy
from rolling_engine import RollingMilpPolicy, run_rolling_simulation
from testbed_loader import ScenarioData, infer_flow_factor_utilization, load_network, load_scenario

TESTBED = ROOT / "TestBed" / "TestBed"
SCEN_70 = TESTBED / "Demand" / "Demand_18" / "70_BN_util" / "CV_01" / "negativeCorrelated"


@unittest.skipUnless(SCEN_70.exists(), "Local TestBed dataset not present")
class RollingEngineTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        util = infer_flow_factor_utilization(SCEN_70)
        cls.network = load_network(TESTBED, flow_factor_utilization=util)
        cls.scenario = load_scenario(cls.network, SCEN_70, horizon=18, include_wip=True, max_epochs=6)

    def test_no_lookahead_bias_for_rule_and_milp(self) -> None:
        # Perturb all future rolling blocks (epoch >= 1) and all finalDemand rows.
        perturbed_rolling = copy.deepcopy(self.scenario.rolling_demand)
        for ep in range(1, len(perturbed_rolling)):
            for k in perturbed_rolling[ep]:
                perturbed_rolling[ep][k] *= 3.0
        perturbed_final = copy.deepcopy(self.scenario.final_demand)
        for w in range(len(perturbed_final)):
            for k in perturbed_final[w]:
                perturbed_final[w][k] *= 2.5

        alt_scenario = ScenarioData(
            scenario=self.scenario.scenario,
            horizon=self.scenario.horizon,
            num_epochs=self.scenario.num_epochs,
            db_inventory=self.scenario.db_inventory,
            dc_inventory=self.scenario.dc_inventory,
            rolling_demand=perturbed_rolling,
            final_demand=perturbed_final,
            wip=self.scenario.wip,
        )

        for policy in (TunedRollingRulePolicy(safety_weeks=1.0), RollingMilpPolicy(time_limit=10.0)):
            r1 = run_rolling_simulation(self.network, self.scenario, policy, sim_weeks=1)
            r2 = run_rolling_simulation(self.network, alt_scenario, policy, sim_weeks=1)
            # Week-0 starts depend ONLY on epoch-0 forecast/orders and initial state.
            self.assertEqual(r1["weekly"][0]["wfs_lots"], r2["weekly"][0]["wfs_lots"])
            self.assertEqual(r1["weekly"][0]["at_lots"], r2["weekly"][0]["at_lots"])

    def test_multi_week_conservation_and_bounds(self) -> None:
        for policy in (TunedRollingRulePolicy(safety_weeks=1.0), RollingMilpPolicy(time_limit=10.0)):
            res = run_rolling_simulation(self.network, self.scenario, policy, sim_weeks=4)
            self.assertLess(res["max_conservation_error"], 1e-6)
            self.assertGreaterEqual(res["volume_weighted_otd"], 0.0)
            self.assertLessEqual(res["volume_weighted_otd"], 1.0)
            self.assertEqual(len(res["weekly"]), 4)


if __name__ == "__main__":
    unittest.main()
