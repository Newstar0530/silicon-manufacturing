"""Multi-dimensional RQ2 sensitivity analysis and Regime Map generator.

Sweeps tool delivery lead time (4/8/12 weeks), qualification delay (0/2/4 weeks),
and backlog-to-tool cost ratios, comparing Optimal Early Tool Triggering against
a No-Expansion baseline to identify the parameter regime where early tool
investment is justified.
"""

from __future__ import annotations

import argparse
import csv
import json
from dataclasses import replace
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd

from rq2_model import RQ2Params, solve_rq2_plan
from testbed_loader import infer_flow_factor_utilization, load_network, load_scenario


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--testbed-root", type=Path, default=Path("TestBed") / "TestBed")
    parser.add_argument(
        "--scenario",
        type=Path,
        default=Path("TestBed/TestBed/Demand/Demand_18/90_BN_util/CV_025/uncorrelated"),
    )
    parser.add_argument("--config", type=Path, default=Path("configs/rq2_extensions.yaml"))
    parser.add_argument("--output-dir", type=Path, default=Path("outputs/rq2"))
    args = parser.parse_args()

    args.output_dir.mkdir(parents=True, exist_ok=True)
    util = infer_flow_factor_utilization(args.scenario)
    network = load_network(args.testbed_root, flow_factor_utilization=util)
    scenario = load_scenario(network, args.scenario, horizon=18, include_wip=True, max_epochs=1)
    base_params = RQ2Params.from_yaml(args.config)
    # Include WireBonding (the observed top BE bottleneck) alongside testers
    base_params = replace(
        base_params,
        target_resources=("WireBonding", "LoSpeedTest", "HiSpeedTest"),
    )

    delivery_leads = (4, 8, 12)
    qual_delays = (0, 2, 4)
    tool_costs = (2000.0, 5000.0, 10000.0, 20000.0)

    # Solve No-Expansion baseline once (independent of tool lead/qual/cost)
    no_exp = solve_rq2_plan(
        network,
        scenario,
        replace(base_params, allow_tool_expansion=False),
        time_limit=15.0,
    )
    base_cost = no_exp["cost_breakdown"]["total_synthetic_cost"]
    base_backlog_area = no_exp["backlog_area_1000_chip_weeks"]

    rows: list[dict] = []
    representative = None

    for lead in delivery_leads:
        for qual in qual_delays:
            for t_cost in tool_costs:
                p = replace(
                    base_params,
                    allow_tool_expansion=True,
                    delivery_lead_weeks=lead,
                    qual_delay_weeks=qual,
                    tool_amortized_cost=t_cost,
                )
                res = solve_rq2_plan(network, scenario, p, time_limit=10.0)
                if lead == 8 and qual == 2 and t_cost == 5000.0:
                    representative = res
                tot_cost = res["cost_breakdown"]["total_synthetic_cost"]
                savings = base_cost - tot_cost
                backlog_red_pct = (
                    (base_backlog_area - res["backlog_area_1000_chip_weeks"]) / base_backlog_area * 100.0
                    if base_backlog_area > 0
                    else 0.0
                )
                rows.append(
                    {
                        "delivery_lead_weeks": lead,
                        "qual_delay_weeks": qual,
                        "effective_ramp_weeks": lead + qual,
                        "tool_amortized_cost": t_cost,
                        "tools_ordered": res["tools_ordered_total"],
                        "planned_fulfillment_ratio": round(res["planned_fulfillment_ratio"], 4),
                        "ending_backlog": round(res["ending_backlog_1000_chips"], 1),
                        "backlog_area": round(res["backlog_area_1000_chip_weeks"], 1),
                        "backlog_area_reduction_pct": round(backlog_red_pct, 2),
                        "tool_procurement_cost": round(res["cost_breakdown"]["tool_procurement_cost"], 1),
                        "total_synthetic_cost": round(tot_cost, 1),
                        "net_cost_savings": round(savings, 1),
                        "expansion_justified": savings > 1.0 and res["tools_ordered_total"] > 0,
                    }
                )

    df = pd.DataFrame(rows)
    df.to_csv(args.output_dir / "sensitivity_grid.csv", index=False)
    if representative is not None:
        (args.output_dir / "representative_run.json").write_text(
            json.dumps({"no_expansion_baseline": no_exp, "early_trigger_plan": representative}, indent=2),
            encoding="utf-8",
        )

    # Plot Regime Map: net cost savings vs. effective ramp lead (qual=2 slice) & tool cost
    fig, axes = plt.subplots(1, 3, figsize=(14, 4.2), sharey=True)
    for ax, qual in zip(axes, qual_delays):
        sub = df[df["qual_delay_weeks"] == qual].pivot(
            index="tool_amortized_cost", columns="delivery_lead_weeks", values="net_cost_savings"
        )
        im = ax.imshow(sub.values, aspect="auto", cmap="RdYlGn")
        ax.set_title(f"Qual Delay = {qual}w")
        ax.set_xticks(range(len(sub.columns)))
        ax.set_xticklabels([f"{c}w" for c in sub.columns])
        ax.set_yticks(range(len(sub.index)))
        ax.set_yticklabels([f"{int(r):,}" for r in sub.index])
        ax.set_xlabel("Tool Delivery Lead")
        if qual == qual_delays[0]:
            ax.set_ylabel("Amortized Tool Cost (rel. units)")
        for i in range(len(sub.index)):
            for j in range(len(sub.columns)):
                val = sub.values[i, j]
                n_tools = int(
                    df[
                        (df["qual_delay_weeks"] == qual)
                        & (df["tool_amortized_cost"] == sub.index[i])
                        & (df["delivery_lead_weeks"] == sub.columns[j])
                    ]["tools_ordered"].iloc[0]
                )
                ax.text(j, i, f"{val:,.0f}\n({n_tools}t)", ha="center", va="center", fontsize=8, color="black")
    fig.suptitle("RQ2 Regime Map: Net Synthetic Cost Savings & Tools Ordered (90% Util Scenario)")
    fig.tight_layout()
    fig.savefig(args.output_dir / "regime_map.png", dpi=150)
    plt.close(fig)

    print(df[["delivery_lead_weeks", "qual_delay_weeks", "tool_amortized_cost", "tools_ordered",
              "backlog_area_reduction_pct", "net_cost_savings", "expansion_justified"]].to_string(index=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
