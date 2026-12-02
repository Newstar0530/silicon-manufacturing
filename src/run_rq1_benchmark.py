"""Run RQ1 multi-scenario rolling-horizon benchmark: Tuned Rule Baseline vs. Rolling MILP."""

from __future__ import annotations

import argparse
import csv
import json
from pathlib import Path

from baseline_policy import tune_rule_policy
from rolling_engine import RollingMilpPolicy, run_rolling_simulation
from testbed_loader import infer_flow_factor_utilization, load_network, load_scenario

DEFAULT_SCENARIOS = (
    "Demand/Demand_18/70_BN_util/CV_01/negativeCorrelated",
    "Demand/Demand_18/70_BN_util/CV_025/positiveCorrelated",
    "Demand/Demand_18/90_BN_util/CV_01/negativeCorrelated",
    "Demand/Demand_18/90_BN_util/CV_025/uncorrelated",
)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--testbed-root", type=Path, default=Path("TestBed") / "TestBed")
    parser.add_argument("--sim-weeks", type=int, default=20)
    parser.add_argument("--milp-time-limit", type=float, default=10.0)
    parser.add_argument("--output-dir", type=Path, default=Path("outputs/rq1"))
    args = parser.parse_args()

    args.output_dir.mkdir(parents=True, exist_ok=True)
    summary_rows: list[dict] = []
    full_results: list[dict] = []

    for rel in DEFAULT_SCENARIOS:
        scen_path = args.testbed_root / rel
        util = infer_flow_factor_utilization(scen_path)
        network = load_network(args.testbed_root, flow_factor_utilization=util)
        scenario = load_scenario(network, scen_path, horizon=18, include_wip=True, max_epochs=args.sim_weeks)

        tuned_rule, trials = tune_rule_policy(network, scenario, candidates=(0.0, 1.0, 2.0, 3.0), train_weeks=min(8, args.sim_weeks))
        milp_policy = RollingMilpPolicy(time_limit=args.milp_time_limit)

        for policy in (tuned_rule, milp_policy):
            res = run_rolling_simulation(network, scenario, policy, sim_weeks=args.sim_weeks)
            res["scenario_label"] = rel.replace("Demand/Demand_18/", "")
            if policy is tuned_rule:
                res["tuning_trials"] = trials
            full_results.append(res)
            summary_rows.append(
                {
                    "scenario": res["scenario_label"],
                    "policy": res["policy"],
                    "sim_weeks": res["sim_weeks"],
                    "realized_demand": round(res["total_realized_demand_1000_chips"], 1),
                    "volume_weighted_otd": round(res["volume_weighted_otd"], 4),
                    "fulfillment_rate": round(res["fulfillment_rate"], 4),
                    "ending_backlog": round(res["ending_backlog_1000_chips"], 1),
                    "backlog_area": round(res["backlog_area_1000_chip_weeks"], 1),
                    "avg_dc_inv": round(res["avg_dc_inventory_1000_chips"], 1),
                    "avg_db_inv": round(res["avg_db_inventory_1000_chips"], 1),
                    "avg_max_fe_util": round(res["avg_max_fe_util"], 4),
                    "avg_max_be_util": round(res["avg_max_be_util"], 4),
                    "solve_seconds": round(res["total_solve_seconds"], 2),
                    "max_cons_err": res["max_conservation_error"],
                }
            )
            print(
                f"{res['scenario_label']:38s} | {res['policy']:28s} | "
                f"OTD={res['volume_weighted_otd']:.3f} | BacklogArea={res['backlog_area_1000_chip_weeks']:9.0f} | "
                f"EndBacklog={res['ending_backlog_1000_chips']:7.0f} | Time={res['total_solve_seconds']:.1f}s"
            )

    with (args.output_dir / "summary.csv").open("w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=list(summary_rows[0]))
        writer.writeheader()
        writer.writerows(summary_rows)
    (args.output_dir / "summary.json").write_text(json.dumps(full_results, indent=2), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
