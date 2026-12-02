"""Module 2: Bottleneck diagnostics, supply-demand gap analysis, and Proxy MHI/PHI.

Reads outputs from the deterministic MVP or RQ1 rolling-horizon benchmark and
produces transparent, interpretable health indices and diagnostic charts.
"""

from __future__ import annotations

import argparse
import csv
import json
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
import yaml


def load_yaml(path: Path) -> dict:
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def classify_mhi(max_util: float, green_max: float = 0.80, yellow_max: float = 0.92) -> str:
    """Proxy Manufacturing Health Index (MHI) from bottleneck utilization."""
    if max_util < green_max:
        return "GREEN"
    if max_util < yellow_max:
        return "YELLOW"
    return "RED"


def classify_phi(otd_rate: float, green_min: float = 0.92, yellow_min: float = 0.80) -> str:
    """Proxy Program/Plan Health Index (PHI) from realized or planned OTD."""
    if otd_rate >= green_min:
        return "GREEN"
    if otd_rate >= yellow_min:
        return "YELLOW"
    return "RED"


def analyze_mvp_run(run_dir: Path, config_path: Path, out_dir: Path) -> dict:
    """Generate bottleneck heatmap, supply-demand gap plot, and MHI/PHI summary."""
    cfg = load_yaml(config_path)
    th = cfg.get("proxy_health_thresholds", {})
    green_max = float(th.get("mhi_green_max_util", 0.80))
    yellow_max = float(th.get("mhi_yellow_max_util", 0.92))
    phi_green = float(th.get("phi_green_min_otd", 0.92))
    phi_yellow = float(th.get("phi_yellow_min_otd", 0.80))

    cap_df = pd.read_csv(run_dir / "capacity_reservations.csv")
    kpi_df = pd.read_csv(run_dir / "weekly_kpis.csv")
    out_dir.mkdir(parents=True, exist_ok=True)

    # 1. Bottleneck ranking across facility + resource
    cap_df["station"] = cap_df["facility"] + " / " + cap_df["resource"]
    station_stats = (
        cap_df.groupby("station")["reserved_fraction"]
        .agg(["mean", "max", "min"])
        .sort_values("mean", ascending=False)
        .reset_index()
    )
    station_stats["proxy_mhi"] = station_stats["mean"].apply(
        lambda u: classify_mhi(float(u), green_max, yellow_max)
    )
    station_stats.to_csv(out_dir / "bottleneck_ranking.csv", index=False)

    # 2. Bottleneck utilization heatmap (stations x weeks)
    pivot = cap_df.pivot(index="station", columns="week", values="reserved_fraction").loc[
        station_stats["station"]
    ]
    fig, ax = plt.subplots(figsize=(11, max(4.5, 0.42 * len(pivot))))
    im = ax.imshow(pivot.values, aspect="auto", cmap="YlOrRd", vmin=0.0, vmax=1.0)
    ax.set_yticks(range(len(pivot.index)))
    ax.set_yticklabels(pivot.index, fontsize=9)
    ax.set_xticks(range(len(pivot.columns)))
    ax.set_xticklabels([f"W{w}" for w in pivot.columns], fontsize=8)
    ax.set_xlabel("Planning Week")
    ax.set_title(f"Bottleneck Resource Reserved Utilization ({run_dir.name})")
    cbar = fig.colorbar(im, ax=ax)
    cbar.set_label("Reserved Fraction of Weekly Capacity")
    fig.tight_layout()
    heatmap_path = out_dir / "bottleneck_heatmap.png"
    fig.savefig(heatmap_path, dpi=150)
    plt.close(fig)

    # 3. Supply vs. Demand & Backlog Curve
    fig, ax1 = plt.subplots(figsize=(10, 4.8))
    weeks = kpi_df["week"].values
    ax1.plot(weeks, kpi_df["planned_demand_1000_chips"], marker="o", label="Planned Demand", linewidth=2)
    ax1.plot(weeks, kpi_df["arrivals_1000_chips"], marker="s", label="DC Arrivals (incl. WIP)", linewidth=2)
    ax1.bar(weeks, kpi_df["backlog_1000_chips"], alpha=0.28, color="crimson", label="Cumulative Backlog")
    ax1.set_xlabel("Week")
    ax1.set_ylabel("Quantity (1,000 chips)")
    ax1.set_title(f"Weekly Supply-Demand Gap & Backlog ({run_dir.name})")
    ax1.legend(loc="upper left")
    ax1.grid(True, alpha=0.3)
    fig.tight_layout()
    gap_path = out_dir / "supply_demand_gap.png"
    fig.savefig(gap_path, dpi=150)
    plt.close(fig)

    # 4. Proxy MHI & PHI summary
    peak_util = float(cap_df["reserved_fraction"].max())
    mean_top_bn_util = float(station_stats.iloc[0]["mean"])
    top_bn_station = str(station_stats.iloc[0]["station"])
    total_dem = float(kpi_df["planned_demand_1000_chips"].sum())
    end_back = float(kpi_df["backlog_1000_chips"].iloc[-1])
    fulfill_proxy = max(0.0, (total_dem - end_back) / total_dem) if total_dem > 0 else 1.0

    summary = {
        "source_run": str(run_dir),
        "top_bottleneck_station": top_bn_station,
        "top_bottleneck_mean_util": round(mean_top_bn_util, 4),
        "peak_station_util": round(peak_util, 4),
        "proxy_mhi": classify_mhi(mean_top_bn_util, green_max, yellow_max),
        "planned_fulfillment_ratio": round(fulfill_proxy, 4),
        "proxy_phi": classify_phi(fulfill_proxy, phi_green, phi_yellow),
        "thresholds": {
            "mhi_green_max_util": green_max,
            "mhi_yellow_max_util": yellow_max,
            "phi_green_min_otd": phi_green,
            "phi_yellow_min_otd": phi_yellow,
        },
        "artifacts": {
            "bottleneck_ranking_csv": str(out_dir / "bottleneck_ranking.csv"),
            "bottleneck_heatmap_png": str(heatmap_path),
            "supply_demand_gap_png": str(gap_path),
        },
    }
    (out_dir / "diagnostics_summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    return summary


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-dir", type=Path, default=Path("outputs/mvp_wip_70"))
    parser.add_argument("--config", type=Path, default=Path("configs/base_scenario.yaml"))
    parser.add_argument("--out-dir", type=Path, default=Path("outputs/analytics"))
    args = parser.parse_args()
    summary = analyze_mvp_run(args.run_dir, args.config, args.out_dir)
    print(json.dumps(summary, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
