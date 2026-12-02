"""Module 6: Interactive Decision Support Dashboard (Streamlit + Plotly).

Visualizes:
1. Executive Overview & Proxy MHI / PHI Health Alerts
2. RQ1 Rolling-Horizon Benchmark (Tuned Rule Baseline vs. Rolling MILP)
3. Module 2 Bottleneck Utilization Heatmap & Supply-Demand Gap
4. RQ2 Qualification Gate & Tool Ramp-Up Regime Map, Pareto Frontier, and Gantt Chart

Run from project root:
    streamlit run app/dashboard.py
"""

from __future__ import annotations

import json
from pathlib import Path

import pandas as pd
import plotly.express as px
import plotly.graph_objects as go
import streamlit as st

ROOT = Path(__file__).resolve().parents[1]
OUTPUTS = ROOT / "outputs"

st.set_page_config(
    page_title="Fabless Semiconductor Capacity Planning",
    page_icon="🔬",
    layout="wide",
)

st.title("Fabless Semiconductor Capacity Planning — Decision Support Dashboard")
st.caption(
    "Benchmark-grounded rolling-horizon capacity allocation on the Ewen et al. TestBed "
    "(Demand_18) with synthetic RQ2 extensions (qualification gates & tool ramp-up). "
    "All results are simulated benchmark experiments, not measured Google or fab operating data."
)


def load_json(path: Path) -> dict | list | None:
    if not path.exists():
        return None
    return json.loads(path.read_text(encoding="utf-8"))


def health_badge(status: str) -> str:
    colors = {"GREEN": "🟢 GREEN", "YELLOW": "🟡 YELLOW", "RED": "🔴 RED"}
    return colors.get(status, status)


rq1_csv = OUTPUTS / "rq1" / "summary.csv"
rq1_json = OUTPUTS / "rq1" / "summary.json"
rq2_csv = OUTPUTS / "rq2" / "sensitivity_grid.csv"
rq2_rep = OUTPUTS / "rq2" / "representative_run.json"
diag_70 = load_json(OUTPUTS / "analytics" / "wip_70" / "diagnostics_summary.json")
diag_90 = load_json(OUTPUTS / "analytics" / "wip_90" / "diagnostics_summary.json")

tab1, tab2, tab3, tab4 = st.tabs(
    [
        "1. Executive Overview & MHI/PHI",
        "2. RQ1: Rolling-Horizon Benchmark",
        "3. Bottleneck Diagnostics",
        "4. RQ2: Tool Ramp-Up & Regime Map",
    ]
)

with tab1:
    st.subheader("Proxy Health Indices & Key Benchmark Findings")
    c1, c2, c3, c4 = st.columns(4)
    if diag_70:
        c1.metric("70% Util — Proxy MHI", health_badge(diag_70["proxy_mhi"]), f"Top BN: {diag_70['top_bottleneck_mean_util']:.1%}")
        c2.metric("70% Util — Proxy PHI", health_badge(diag_70["proxy_phi"]), f"Fulfill: {diag_70['planned_fulfillment_ratio']:.1%}")
    if diag_90:
        c3.metric("90% Util — Proxy MHI", health_badge(diag_90["proxy_mhi"]), f"Top BN: {diag_90['top_bottleneck_mean_util']:.1%}")
        c4.metric("90% Util — Proxy PHI", health_badge(diag_90["proxy_phi"]), f"Fulfill: {diag_90['planned_fulfillment_ratio']:.1%}")

    st.info(
        "**Assumption Discipline:** Native TestBed inputs (network topology, tool groups, routes, "
        "WIPlots_BM, rolling orders/reservations) are strictly separated from researcher-defined "
        "RQ2 scenario assumptions (`configs/rq2_extensions.yaml`)."
    )

    if rq1_csv.exists():
        df_rq1 = pd.read_csv(rq1_csv)
        st.markdown("#### RQ1 Rolling-Horizon Summary (16 Weeks, Warm-Start WIP)")
        st.dataframe(df_rq1, use_container_width=True, hide_index=True)

with tab2:
    st.subheader("RQ1: Tuned Rolling Rule Baseline vs. Rolling-MILP")
    if rq1_csv.exists() and rq1_json.exists():
        df_rq1 = pd.read_csv(rq1_csv)
        df_rq1["policy_group"] = df_rq1["policy"].apply(
            lambda s: "Rolling-MILP" if "MILP" in s else "Tuned Rule Baseline"
        )
        col_a, col_b = st.columns(2)
        with col_a:
            fig_otd = px.bar(
                df_rq1,
                x="scenario",
                y="volume_weighted_otd",
                color="policy_group",
                barmode="group",
                text_auto=".1%",
                title="Volume-Weighted On-Time Delivery (OTD)",
                labels={"volume_weighted_otd": "OTD", "scenario": "Scenario"},
            )
            fig_otd.update_yaxes(range=[0, 1.0], tickformat=".0%")
            st.plotly_chart(fig_otd, use_container_width=True)
        with col_b:
            fig_bl = px.bar(
                df_rq1,
                x="scenario",
                y="backlog_area",
                color="policy_group",
                barmode="group",
                text_auto=",.0f",
                title="Cumulative Backlog Area (1,000-chip weeks)",
                labels={"backlog_area": "Backlog Area", "scenario": "Scenario"},
            )
            st.plotly_chart(fig_bl, use_container_width=True)

        full_rq1 = load_json(rq1_json)
        scenarios = sorted({item["scenario_label"] for item in full_rq1})
        chosen = st.selectbox("Inspect weekly trajectory for scenario:", scenarios)
        fig_traj = go.Figure()
        for item in full_rq1:
            if item["scenario_label"] == chosen:
                wdf = pd.DataFrame(item["weekly"])
                fig_traj.add_trace(
                    go.Scatter(
                        x=wdf["week"],
                        y=wdf["dc_backlog"],
                        mode="lines+markers",
                        name=item["policy"],
                    )
                )
        fig_traj.update_layout(
            title=f"Weekly DC Backlog Trajectory — {chosen}",
            xaxis_title="Week",
            yaxis_title="DC Backlog (1,000 chips)",
        )
        st.plotly_chart(fig_traj, use_container_width=True)
    else:
        st.warning("Run `python src/run_rq1_benchmark.py` to generate RQ1 benchmark data.")

with tab3:
    st.subheader("Module 2: Bottleneck Resource Heatmap & Supply-Demand Gap")
    run_choice = st.radio(
        "Select warm-start planning run:",
        options=["mvp_wip_70", "mvp_wip_90"],
        horizontal=True,
    )
    cap_path = OUTPUTS / run_choice / "capacity_reservations.csv"
    kpi_path = OUTPUTS / run_choice / "weekly_kpis.csv"
    if cap_path.exists() and kpi_path.exists():
        cap_df = pd.read_csv(cap_path)
        cap_df["station"] = cap_df["facility"] + " / " + cap_df["resource"]
        pivot = cap_df.pivot(index="station", columns="week", values="reserved_fraction")
        order = pivot.mean(axis=1).sort_values(ascending=False).index
        pivot = pivot.loc[order]

        fig_hm = px.imshow(
            pivot,
            color_continuous_scale="YlOrRd",
            zmin=0.0,
            zmax=1.0,
            aspect="auto",
            labels={"x": "Planning Week", "y": "Facility / Tool Group", "color": "Reserved Util"},
            title=f"Weekly Reserved Capacity Utilization ({run_choice})",
        )
        st.plotly_chart(fig_hm, use_container_width=True)

        kpi_df = pd.read_csv(kpi_path)
        fig_gap = go.Figure()
        fig_gap.add_trace(go.Scatter(x=kpi_df["week"], y=kpi_df["planned_demand_1000_chips"], mode="lines+markers", name="Planned Demand"))
        fig_gap.add_trace(go.Scatter(x=kpi_df["week"], y=kpi_df["arrivals_1000_chips"], mode="lines+markers", name="DC Arrivals (incl. WIP)"))
        fig_gap.add_trace(go.Bar(x=kpi_df["week"], y=kpi_df["backlog_1000_chips"], name="Cumulative Backlog", opacity=0.35))
        fig_gap.update_layout(
            title=f"Supply-Demand Gap & Backlog ({run_choice})",
            xaxis_title="Week",
            yaxis_title="1,000 chips",
        )
        st.plotly_chart(fig_gap, use_container_width=True)
    else:
        st.warning(f"Missing outputs in `outputs/{run_choice}/`.")

with tab4:
    st.subheader("RQ2: Qualification Gate & Test-Equipment Ramp-Up Sensitivity")
    if rq2_csv.exists():
        df_rq2 = pd.read_csv(rq2_csv)
        qual_sel = st.selectbox(
            "Filter Regime Map by Qualification Delay (weeks):",
            sorted(df_rq2["qual_delay_weeks"].unique().tolist()),
        )
        sub = df_rq2[df_rq2["qual_delay_weeks"] == qual_sel]
        piv = sub.pivot(index="tool_amortized_cost", columns="delivery_lead_weeks", values="net_cost_savings")

        col1, col2 = st.columns(2)
        with col1:
            fig_reg = px.imshow(
                piv,
                text_auto=",.0f",
                color_continuous_scale="RdYlGn",
                aspect="auto",
                labels={"x": "Delivery Lead (weeks)", "y": "Amortized Tool Cost", "color": "Net Savings"},
                title=f"Regime Map: Net Synthetic Cost Savings (Qual Delay = {qual_sel}w)",
            )
            st.plotly_chart(fig_reg, use_container_width=True)
        with col2:
            fig_par = px.scatter(
                df_rq2,
                x="total_synthetic_cost",
                y="planned_fulfillment_ratio",
                color="delivery_lead_weeks",
                size="tools_ordered",
                hover_data=["qual_delay_weeks", "tool_amortized_cost", "backlog_area_reduction_pct"],
                title="Synthetic Total Cost vs. Planned Fulfillment Trade-off",
                labels={
                    "total_synthetic_cost": "Total Synthetic Cost (rel. units)",
                    "planned_fulfillment_ratio": "Planned Fulfillment Ratio",
                },
            )
            fig_par.update_yaxes(tickformat=".1%")
            st.plotly_chart(fig_par, use_container_width=True)

        rep = load_json(rq2_rep)
        if rep and rep.get("early_trigger_plan", {}).get("tool_orders_schedule"):
            sched = rep["early_trigger_plan"]["tool_orders_schedule"]
            st.markdown("#### Tool Delivery & Qualification Trigger Gantt (Lead=8w, Qual=2w, Cost=5,000)")
            fig_g = go.Figure()
            for idx, item in enumerate(sched):
                label = f"{item['facility']} / {item['resource']} (x{item['qty']})"
                fig_g.add_trace(
                    go.Bar(
                        y=[label],
                        x=[item["delivery_week"] - item["order_week"]],
                        base=[item["order_week"]],
                        orientation="h",
                        name="Tool Delivery Lead" if idx == 0 else None,
                        showlegend=(idx == 0),
                        marker_color="#1f77b4",
                    )
                )
                fig_g.add_trace(
                    go.Bar(
                        y=[label],
                        x=[item["active_week"] - item["delivery_week"]],
                        base=[item["delivery_week"]],
                        orientation="h",
                        name="Qualification Gate" if idx == 0 else None,
                        showlegend=(idx == 0),
                        marker_color="#ff7f0e",
                    )
                )
            fig_g.update_layout(
                barmode="stack",
                xaxis_title="Planning Week",
                xaxis=dict(range=[0, 18]),
                height=max(260, 55 * len(sched) + 100),
            )
            st.plotly_chart(fig_g, use_container_width=True)
    else:
        st.warning("Run `python src/sensitivity_runner.py` to generate RQ2 sensitivity data.")
