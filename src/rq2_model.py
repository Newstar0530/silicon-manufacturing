"""RQ2 Synthetic Scenario Extension Model: Qualification Gates, Tool Ramp-Up, and Outsourcing.

All researcher-defined parameters (caps, lead times, qualification delays,
and synthetic cost weights) are loaded from configs/rq2_extensions.yaml and
reported separately from benchmark-provided quantities.
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import yaml

from mvp_model import (
    AT_LOT_UNITS,
    BANKS,
    DCS,
    FAMILIES,
    FES,
    PRODUCTS,
    WAFER_LOT_UNITS,
    LinearMILP,
    add_batch_link,
    dc_balance_terms,
)
from testbed_loader import (
    BANK_PRODUCTS,
    SIFOS,
    ScenarioData,
    TestBedNetwork,
)


@dataclass(frozen=True)
class RQ2Params:
    """Researcher-defined synthetic parameters for RQ2 experiments."""

    allow_outsourcing: bool = False
    sifo_cap_lots: int = 45
    subcon_cap_lots: int = 120
    sifo_unit_cost: float = 0.15
    subcon_unit_cost: float = 0.10
    allow_tool_expansion: bool = True
    target_resources: tuple[str, ...] = ("WireBonding", "LoSpeedTest", "HiSpeedTest")
    max_added_tools_per_facility: int = 4
    tool_weekly_minutes: float = 10080.0
    delivery_lead_weeks: int = 8
    qual_delay_weeks: int = 2
    tool_amortized_cost: float = 5000.0
    backlog_penalty: float = 1.0
    inventory_holding: float = 0.01

    @classmethod
    def from_yaml(cls, path: Path) -> "RQ2Params":
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
        out = raw.get("outsourced_capacity_caps", {})
        qual = raw.get("qualification_gate", {})
        ramp = raw.get("test_equipment_ramp", {})
        return cls(
            allow_outsourcing=False,
            sifo_cap_lots=int(out.get("sifo_lots_per_week_per_node", {}).get("value", 45)),
            subcon_cap_lots=int(out.get("subcon_lots_per_week_per_node", {}).get("value", 120)),
            sifo_unit_cost=float(out.get("sifo_unit_cost", {}).get("value", 0.15)),
            subcon_unit_cost=float(out.get("subcon_unit_cost", {}).get("value", 0.10)),
            allow_tool_expansion=True,
            target_resources=tuple(ramp.get("target_resources", ["WireBonding", "LoSpeedTest", "HiSpeedTest"])),
            max_added_tools_per_facility=int(ramp.get("max_added_testers_per_facility", {}).get("value", 4)),
            tool_weekly_minutes=float(ramp.get("tester_weekly_minutes", {}).get("value", 10080.0)),
            delivery_lead_weeks=int(ramp.get("delivery_lead_weeks", {}).get("value", 8)),
            qual_delay_weeks=int(qual.get("qual_delay_weeks", {}).get("value", 2)),
            tool_amortized_cost=float(ramp.get("tester_amortized_cost", {}).get("value", 5000.0)),
        )


def solve_rq2_plan(
    network: TestBedNetwork,
    scenario: ScenarioData,
    params: RQ2Params,
    time_limit: float = 20.0,
) -> dict:
    """Solve the 18-week RQ2 MILP with optional tool ramp-up, qual gates, and outsourcing."""
    started = time.perf_counter()
    horizon = scenario.horizon
    demand = scenario.rolling_demand[0]
    wip = scenario.wip

    model = LinearMILP()
    wfs_vars, at_vars, batch_vars, ship_vars, inv_vars, back_vars = {}, {}, {}, {}, {}, {}
    sifo_vars, subcon_vars, subcon_ship_vars, buy_tool_vars = {}, {}, {}, {}

    # 1. In-house WF/S wafer starts
    for w in range(horizon):
        for fe in FES:
            for family in FAMILIES:
                for bank in BANKS:
                    wfs_vars[(w, fe, family, bank)] = model.var(
                        f"wfs[{w},{fe},{family},{bank}]", cost=0.001, integer=True
                    )

    # 2. Optional outsourced SIFO wafer starts (subject to qualification gate & weekly cap)
    if params.allow_outsourcing:
        for w in range(horizon):
            for sifo in SIFOS:
                for family in FAMILIES:
                    for bank in BANKS:
                        upper = 0.0 if w < params.qual_delay_weeks else float(params.sifo_cap_lots)
                        sifo_vars[(w, sifo, family, bank)] = model.var(
                            f"sifo[{w},{sifo},{family},{bank}]",
                            cost=params.sifo_unit_cost * WAFER_LOT_UNITS,
                            integer=True,
                            upper=upper,
                        )
            for sifo in SIFOS:
                model.constraint(
                    {
                        sifo_vars[(w, sifo, fam, bank)]: 1.0
                        for fam in FAMILIES
                        for bank in BANKS
                    },
                    upper=float(params.sifo_cap_lots),
                )

    # 3. In-house A/T lots, BurnIn batches, and DC allocations
    for w in range(horizon):
        for bank, products in BANK_PRODUCTS:
            for product in products:
                at_vars[(w, bank, product)] = model.var(
                    f"at[{w},{bank},{product}]", cost=0.001, integer=True
                )
                batch_vars[(w, bank, product)] = model.var(
                    f"burnin_batch[{w},{bank},{product}]", cost=0.0001, integer=True
                )
                add_batch_link(
                    model,
                    at_vars[(w, bank, product)],
                    batch_vars[(w, bank, product)],
                    network.batch_min,
                    network.batch_max,
                )
                for dc in DCS:
                    ship_vars[(w, bank, product, dc)] = model.var(
                        f"ship[{w},{bank},{product},{dc}]", cost=0.0001
                    )

    # 4. Optional outsourced SUBCON A/T lots (subject to qualification gate & weekly cap)
    if params.allow_outsourcing:
        for w in range(horizon):
            for bank, products in BANK_PRODUCTS:
                for product in products:
                    upper = 0.0 if w < params.qual_delay_weeks else float(params.subcon_cap_lots)
                    subcon_vars[(w, bank, product)] = model.var(
                        f"subcon[{w},{bank},{product}]",
                        cost=params.subcon_unit_cost * AT_LOT_UNITS,
                        integer=True,
                        upper=upper,
                    )
                    for dc in DCS:
                        subcon_ship_vars[(w, bank, product, dc)] = model.var(
                            f"subcon_ship[{w},{bank},{product},{dc}]", cost=0.0001
                        )
                model.constraint(
                    {subcon_vars[(w, bank, prod)]: 1.0 for prod in products},
                    upper=float(params.subcon_cap_lots),
                )

    # 5. Optional incremental BE tool procurement (delivery lead time + qualification gate)
    effective_ramp_lead = params.delivery_lead_weeks + params.qual_delay_weeks
    if params.allow_tool_expansion:
        for w in range(horizon):
            for facility in ("BE1", "BE2"):
                for resource in params.target_resources:
                    if resource not in network.at_capacity:
                        continue
                    # Only orders that become active within horizon can help
                    upper = (
                        float(params.max_added_tools_per_facility)
                        if w + effective_ramp_lead < horizon
                        else 0.0
                    )
                    buy_tool_vars[(w, facility, resource)] = model.var(
                        f"buy_tool[{w},{facility},{resource}]",
                        cost=params.tool_amortized_cost,
                        integer=True,
                        upper=upper,
                    )
        # Total cap per (facility, resource) across horizon
        for facility in ("BE1", "BE2"):
            for resource in params.target_resources:
                if resource not in network.at_capacity:
                    continue
                model.constraint(
                    {buy_tool_vars[(w, facility, resource)]: 1.0 for w in range(horizon)},
                    upper=float(params.max_added_tools_per_facility),
                )

    # 6. Inventory and backlog variables
    for w in range(horizon):
        for product in PRODUCTS:
            for dc in DCS:
                inv_vars[(w, product, dc)] = model.var(
                    f"inv[{w},{product},{dc}]", cost=params.inventory_holding
                )
                back_vars[(w, product, dc)] = model.var(
                    f"back[{w},{product},{dc}]", cost=params.backlog_penalty
                )

    # 7. FE capacity constraints
    for w in range(horizon):
        for fe in FES:
            for resource, cap in network.wfs_capacity.items():
                wip_used = wip.fe_capacity_used.get((w, fe, resource), 0.0) if wip else 0.0
                avail = max(0.0, cap - wip_used)
                coeff = {
                    wfs_vars[(w, fe, fam, bank)]: network.wfs_data[(fam, fe, bank)][0].get(resource, 0.0)
                    for fam in FAMILIES
                    for bank in BANKS
                }
                model.constraint(coeff, upper=avail)

    # 8. BE capacity constraints (augmented by active procured tools!)
    for w in range(horizon):
        for bank, products in BANK_PRODUCTS:
            facility = "BE1" if bank == "DB1" else "BE2"
            for resource, cap in network.at_capacity.items():
                wip_used = wip.be_capacity_used.get((w, facility, resource), 0.0) if wip else 0.0
                avail = max(0.0, cap - wip_used)
                coeff = {}
                for product in products:
                    idx = batch_vars[(w, bank, product)] if resource == "BurnIn" else at_vars[(w, bank, product)]
                    coeff[idx] = network.at_data[(bank, product)][0].get(resource, 0.0)
                if params.allow_tool_expansion and resource in params.target_resources:
                    for order_w in range(horizon):
                        if order_w + effective_ramp_lead <= w:
                            idx = buy_tool_vars[(order_w, facility, resource)]
                            coeff[idx] = coeff.get(idx, 0.0) - params.tool_weekly_minutes
                model.constraint(coeff, upper=avail)

    # 9. Cumulative DB balance
    for w in range(horizon):
        for bank in BANKS:
            for family in FAMILIES:
                consumers = (family,) if family in ("p_1", "p_2") else (("p_3",) if bank == "DB1" else ("p_4",))
                init_db = scenario.db_inventory[(family, bank)]
                wip_db = sum(wip.db_arrivals.get((k, family, bank), 0.0) for k in range(w + 1)) if wip else 0.0
                coeff = {}
                for s in range(horizon):
                    for fe in FES:
                        if s + network.wfs_data[(family, fe, bank)][1] <= w:
                            idx = wfs_vars[(s, fe, family, bank)]
                            coeff[idx] = coeff.get(idx, 0.0) + WAFER_LOT_UNITS
                    if params.allow_outsourcing:
                        for sifo in SIFOS:
                            if s + network.sifo_leads[(family, sifo, bank)] <= w:
                                idx = sifo_vars[(s, sifo, family, bank)]
                                coeff[idx] = coeff.get(idx, 0.0) + WAFER_LOT_UNITS
                    for prod in consumers:
                        if s <= w:
                            idx = at_vars[(s, bank, prod)]
                            coeff[idx] = coeff.get(idx, 0.0) - AT_LOT_UNITS
                            if params.allow_outsourcing:
                                s_idx = subcon_vars[(s, bank, prod)]
                                coeff[s_idx] = coeff.get(s_idx, 0.0) - AT_LOT_UNITS
                model.constraint(coeff, lower=-(init_db + wip_db))

    # 10. A/T & SUBCON conservation to DC allocations
    for w in range(horizon):
        for bank, products in BANK_PRODUCTS:
            for product in products:
                coeff = {at_vars[(w, bank, product)]: -AT_LOT_UNITS}
                for dc in DCS:
                    coeff[ship_vars[(w, bank, product, dc)]] = 1.0
                model.constraint(coeff, lower=0.0, upper=0.0)
                if params.allow_outsourcing:
                    sc_coeff = {subcon_vars[(w, bank, product)]: -AT_LOT_UNITS}
                    for dc in DCS:
                        sc_coeff[subcon_ship_vars[(w, bank, product, dc)]] = 1.0
                    model.constraint(sc_coeff, lower=0.0, upper=0.0)

    # 11. DC inventory / backlog balance
    for w in range(horizon):
        for product in PRODUCTS:
            for dc in DCS:
                arrivals = []
                for bank in BANKS:
                    if (w, bank, product, dc) in ship_vars:
                        rel = w - network.delivery_leads[(bank, product, dc)]
                        if rel >= 0:
                            arrivals.append(ship_vars[(rel, bank, product, dc)])
                    if params.allow_outsourcing and (w, bank, product, dc) in subcon_ship_vars:
                        rel = w - network.subcon_leads[(bank, product, dc)]
                        if rel >= 0:
                            arrivals.append(subcon_ship_vars[(rel, bank, product, dc)])
                coeff = dc_balance_terms(
                    inv_vars[(w, product, dc)],
                    back_vars[(w, product, dc)],
                    inv_vars[(w - 1, product, dc)] if w else None,
                    back_vars[(w - 1, product, dc)] if w else None,
                    arrivals,
                )
                opening = scenario.dc_inventory[(product, dc)] if w == 0 else 0.0
                wip_dc = wip.dc_arrivals.get((w, product, dc), 0.0) if wip else 0.0
                rhs = opening + wip_dc - demand[(w, product, dc)]
                model.constraint(coeff, lower=rhs, upper=rhs)

    result = model.solve(time_limit)
    if result.x is None:
        raise RuntimeError(f"RQ2 MILP failed: {result.message}")
    sol = result.x
    residuals = model.residuals(sol)

    # Disaggregated cost and operational metrics
    total_demand = sum(demand.values())
    end_backlog = sum(float(sol[back_vars[(horizon - 1, p, dc)]]) for p in PRODUCTS for dc in DCS)
    backlog_area = sum(float(sol[back_vars[(w, p, dc)]]) for w in range(horizon) for p in PRODUCTS for dc in DCS)
    inv_area = sum(float(sol[inv_vars[(w, p, dc)]]) for w in range(horizon) for p in PRODUCTS for dc in DCS)

    backlog_cost = backlog_area * params.backlog_penalty
    inventory_cost = inv_area * params.inventory_holding
    outsourcing_cost = 0.0
    if params.allow_outsourcing:
        outsourcing_cost += sum(float(sol[idx]) * params.sifo_unit_cost * WAFER_LOT_UNITS for idx in sifo_vars.values())
        outsourcing_cost += sum(float(sol[idx]) * params.subcon_unit_cost * AT_LOT_UNITS for idx in subcon_vars.values())

    tool_schedule = []
    tool_cost = 0.0
    if params.allow_tool_expansion:
        for (w, fac, res), idx in buy_tool_vars.items():
            qty = int(round(sol[idx]))
            if qty > 0:
                tool_cost += qty * params.tool_amortized_cost
                tool_schedule.append(
                    {
                        "order_week": w,
                        "facility": fac,
                        "resource": res,
                        "qty": qty,
                        "delivery_week": w + params.delivery_lead_weeks,
                        "active_week": w + effective_ramp_lead,
                    }
                )

    total_synthetic_cost = backlog_cost + inventory_cost + outsourcing_cost + tool_cost
    planned_fulfillment = max(0.0, (total_demand - end_backlog) / total_demand) if total_demand else 1.0

    return {
        "scenario": str(scenario.scenario),
        "params": {
            "allow_outsourcing": params.allow_outsourcing,
            "allow_tool_expansion": params.allow_tool_expansion,
            "delivery_lead_weeks": params.delivery_lead_weeks,
            "qual_delay_weeks": params.qual_delay_weeks,
            "effective_ramp_lead_weeks": effective_ramp_lead,
            "tool_amortized_cost": params.tool_amortized_cost,
            "backlog_penalty": params.backlog_penalty,
        },
        "total_planned_demand_1000_chips": float(total_demand),
        "ending_backlog_1000_chips": float(end_backlog),
        "backlog_area_1000_chip_weeks": float(backlog_area),
        "planned_fulfillment_ratio": float(planned_fulfillment),
        "tools_ordered_total": int(sum(item["qty"] for item in tool_schedule)),
        "tool_orders_schedule": tool_schedule,
        "cost_breakdown": {
            "backlog_cost": float(backlog_cost),
            "inventory_cost": float(inventory_cost),
            "outsourcing_cost": float(outsourcing_cost),
            "tool_procurement_cost": float(tool_cost),
            "total_synthetic_cost": float(total_synthetic_cost),
        },
        "mip_gap": getattr(result, "mip_gap", None),
        "residuals": residuals,
        "elapsed_seconds": time.perf_counter() - started,
    }
