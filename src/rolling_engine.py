"""Rolling-horizon capacity-allocation simulation engine and Rolling MILP policy.

Strictly enforces information isolation: at planning epoch t, a policy only
receives the current physical state, in-flight pipeline, and epoch-t firm
orders + supply reservations. Realized demand (finalDemand) is only used after
the week-t decision is committed.
"""

from __future__ import annotations

import math
import time
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Protocol

import numpy as np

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
from testbed_loader import BANK_PRODUCTS, ScenarioData, TestBedNetwork


@dataclass(frozen=True)
class EpochSnapshot:
    """Information legally visible to a policy at the start of week `epoch`."""

    epoch: int
    horizon: int
    db_inventory: dict[tuple[str, str], float]
    dc_net_inventory: dict[tuple[str, str], float]
    # Relative offset weeks (0..horizon-1) from current epoch:
    db_pipeline: dict[tuple[int, str, str], float]
    dc_pipeline: dict[tuple[int, str, str], float]
    fe_precommitted: dict[tuple[int, str, str], float]
    be_precommitted: dict[tuple[int, str, str], float]
    epoch_demand: dict[tuple[int, str, str], float]


@dataclass
class WeekDecision:
    """Committed week-0 release decisions returned by a policy."""

    wfs_lots: dict[tuple[str, str, str], int] = field(default_factory=dict)  # (fe, family, bank)
    at_lots: dict[tuple[str, str], int] = field(default_factory=dict)  # (bank, product)
    burnin_batches: dict[tuple[str, str], int] = field(default_factory=dict)  # (bank, product)
    ship_alloc: dict[tuple[str, str, str], float] = field(default_factory=dict)  # (bank, product, dc)
    solve_seconds: float = 0.0
    mip_gap: float | None = None


class PlanningPolicy(Protocol):
    name: str

    def decide(self, network: TestBedNetwork, snapshot: EpochSnapshot) -> WeekDecision: ...


class RollingMilpPolicy:
    """Rolling-horizon deterministic MILP using SciPy/HiGHS."""

    def __init__(self, time_limit: float = 15.0, name: str = "Rolling-MILP") -> None:
        self.time_limit = time_limit
        self.name = name

    def decide(self, network: TestBedNetwork, snapshot: EpochSnapshot) -> WeekDecision:
        started = time.perf_counter()
        horizon = snapshot.horizon
        model = LinearMILP()
        wfs_vars, at_vars, ship_vars, inv_vars, back_vars, batch_vars = {}, {}, {}, {}, {}, {}

        for w in range(horizon):
            for fe in FES:
                for family in FAMILIES:
                    for bank in BANKS:
                        wfs_vars[(w, fe, family, bank)] = model.var(
                            f"wfs[{w},{fe},{family},{bank}]", cost=0.001, integer=True
                        )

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

        for w in range(horizon):
            for product in PRODUCTS:
                for dc in DCS:
                    inv_vars[(w, product, dc)] = model.var(f"inv[{w},{product},{dc}]", cost=0.01)
                    back_vars[(w, product, dc)] = model.var(f"back[{w},{product},{dc}]", cost=1.0)

        # FE capacity
        for w in range(horizon):
            for fe in FES:
                for resource, cap in network.wfs_capacity.items():
                    used = snapshot.fe_precommitted.get((w, fe, resource), 0.0)
                    avail = max(0.0, cap - used)
                    coeff = {
                        wfs_vars[(w, fe, family, bank)]: network.wfs_data[(family, fe, bank)][0].get(resource, 0.0)
                        for family in FAMILIES
                        for bank in BANKS
                    }
                    model.constraint(coeff, upper=avail)

        # BE capacity
        for w in range(horizon):
            for bank, products in BANK_PRODUCTS:
                facility = "BE1" if bank == "DB1" else "BE2"
                for resource, cap in network.at_capacity.items():
                    used = snapshot.be_precommitted.get((w, facility, resource), 0.0)
                    avail = max(0.0, cap - used)
                    coeff = {}
                    for product in products:
                        idx = batch_vars[(w, bank, product)] if resource == "BurnIn" else at_vars[(w, bank, product)]
                        coeff[idx] = network.at_data[(bank, product)][0].get(resource, 0.0)
                    model.constraint(coeff, upper=avail)

        # Cumulative DB material balance
        for w in range(horizon):
            for bank in BANKS:
                for family in FAMILIES:
                    consumers = (family,) if family in ("p_1", "p_2") else (("p_3",) if bank == "DB1" else ("p_4",))
                    init_db = snapshot.db_inventory[(family, bank)]
                    pipe_cum = sum(snapshot.db_pipeline.get((k, family, bank), 0.0) for k in range(w + 1))
                    coeff: dict[int, float] = {}
                    for s in range(horizon):
                        for fe in FES:
                            lead = network.wfs_data[(family, fe, bank)][1]
                            if s + lead <= w:
                                idx = wfs_vars[(s, fe, family, bank)]
                                coeff[idx] = coeff.get(idx, 0.0) + WAFER_LOT_UNITS
                        for prod in consumers:
                            idx = at_vars.get((s, bank, prod))
                            if idx is not None and s <= w:
                                coeff[idx] = coeff.get(idx, 0.0) - AT_LOT_UNITS
                    model.constraint(coeff, lower=-(init_db + pipe_cum))

        # A/T-to-DC conservation
        for w in range(horizon):
            for bank, products in BANK_PRODUCTS:
                for product in products:
                    coeff = {at_vars[(w, bank, product)]: -AT_LOT_UNITS}
                    for dc in DCS:
                        coeff[ship_vars[(w, bank, product, dc)]] = 1.0
                    model.constraint(coeff, lower=0.0, upper=0.0)

        # DC inventory/backlog balance
        for w in range(horizon):
            for product in PRODUCTS:
                for dc in DCS:
                    arrivals = []
                    for bank in BANKS:
                        if (w, bank, product, dc) not in ship_vars:
                            continue
                        rel = w - network.delivery_leads[(bank, product, dc)]
                        if rel >= 0:
                            arrivals.append(ship_vars[(rel, bank, product, dc)])
                    coeff = dc_balance_terms(
                        inv_vars[(w, product, dc)],
                        back_vars[(w, product, dc)],
                        inv_vars[(w - 1, product, dc)] if w else None,
                        back_vars[(w - 1, product, dc)] if w else None,
                        arrivals,
                    )
                    opening = snapshot.dc_net_inventory[(product, dc)] if w == 0 else 0.0
                    pipe_dc = snapshot.dc_pipeline.get((w, product, dc), 0.0)
                    rhs = opening + pipe_dc - snapshot.epoch_demand[(w, product, dc)]
                    model.constraint(coeff, lower=rhs, upper=rhs)

        result = model.solve(self.time_limit)
        if result.x is None:
            raise RuntimeError(f"Rolling MILP failed at epoch {snapshot.epoch}: {result.message}")
        sol = result.x

        decision = WeekDecision(
            solve_seconds=time.perf_counter() - started,
            mip_gap=getattr(result, "mip_gap", None),
        )
        for fe in FES:
            for family in FAMILIES:
                for bank in BANKS:
                    val = int(round(sol[wfs_vars[(0, fe, family, bank)]]))
                    if val > 0:
                        decision.wfs_lots[(fe, family, bank)] = val
        for bank, products in BANK_PRODUCTS:
            for product in products:
                at_val = int(round(sol[at_vars[(0, bank, product)]]))
                b_val = int(round(sol[batch_vars[(0, bank, product)]]))
                if at_val > 0:
                    decision.at_lots[(bank, product)] = at_val
                    decision.burnin_batches[(bank, product)] = b_val
                    raw_ships = [max(0.0, float(sol[ship_vars[(0, bank, product, dc)]])) for dc in DCS]
                    total_ship = sum(raw_ships)
                    target = at_val * AT_LOT_UNITS
                    scale = target / total_ship if total_ship > 0 else 0.0
                    for dc, qty in zip(DCS, raw_ships):
                        if qty * scale > 1e-9:
                            decision.ship_alloc[(bank, product, dc)] = qty * scale
        return decision


def _validate_decision(
    network: TestBedNetwork,
    decision: WeekDecision,
    db_inventory: dict[tuple[str, str], float],
    fe_pre: dict[tuple[str, str], float],
    be_pre: dict[tuple[str, str], float],
    tol: float = 1e-4,
) -> tuple[float, float]:
    """Validate physical feasibility of a week-0 decision and return (max_fe_util, max_be_util)."""
    # 1. FE capacity
    max_fe_util = 0.0
    for fe in FES:
        for resource, cap in network.wfs_capacity.items():
            load = fe_pre.get((fe, resource), 0.0)
            for family in FAMILIES:
                for bank in BANKS:
                    lots = decision.wfs_lots.get((fe, family, bank), 0)
                    if lots < 0:
                        raise ValueError("Negative WFS lot release")
                    load += lots * network.wfs_data[(family, fe, bank)][0].get(resource, 0.0)
            if load > max(cap, fe_pre.get((fe, resource), 0.0)) + tol:
                raise ValueError(f"FE capacity violated at {fe}/{resource}: {load:.2f} > {cap:.2f}")
            max_fe_util = max(max_fe_util, load / cap)

    # 2. BE capacity & BurnIn batch bounds & A/T conservation
    max_be_util = 0.0
    for bank, products in BANK_PRODUCTS:
        facility = "BE1" if bank == "DB1" else "BE2"
        for product in products:
            lots = decision.at_lots.get((bank, product), 0)
            batches = decision.burnin_batches.get((bank, product), 0)
            if lots < 0 or batches < 0:
                raise ValueError("Negative A/T release or BurnIn batch")
            chips = lots * AT_LOT_UNITS
            if chips > batches * network.batch_max + tol or chips < batches * network.batch_min - tol:
                raise ValueError(
                    f"BurnIn batch bounds violated for {bank}/{product}: lots={lots}, batches={batches}"
                )
            alloc = sum(decision.ship_alloc.get((bank, product, dc), 0.0) for dc in DCS)
            if abs(alloc - chips) > tol:
                raise ValueError(f"A/T-to-DC allocation mismatch for {bank}/{product}: {alloc} vs {chips}")

        for resource, cap in network.at_capacity.items():
            load = be_pre.get((facility, resource), 0.0)
            for product in products:
                qty = (
                    decision.burnin_batches.get((bank, product), 0)
                    if resource == "BurnIn"
                    else decision.at_lots.get((bank, product), 0)
                )
                load += qty * network.at_data[(bank, product)][0].get(resource, 0.0)
            if load > max(cap, be_pre.get((facility, resource), 0.0)) + tol:
                raise ValueError(f"BE capacity violated at {facility}/{resource}: {load:.2f} > {cap:.2f}")
            max_be_util = max(max_be_util, load / cap)

    # 3. DB inventory sufficiency
    for bank in BANKS:
        for family in FAMILIES:
            consumers = (family,) if family in ("p_1", "p_2") else (("p_3",) if bank == "DB1" else ("p_4",))
            consumed = sum(decision.at_lots.get((bank, p), 0) * AT_LOT_UNITS for p in consumers)
            if consumed > db_inventory[(family, bank)] + tol:
                raise ValueError(
                    f"DB inventory violated at {bank}/{family}: consumed={consumed} > avail={db_inventory[(family, bank)]}"
                )

    return max_fe_util, max_be_util


def run_rolling_simulation(
    network: TestBedNetwork,
    scenario: ScenarioData,
    policy: PlanningPolicy,
    sim_weeks: int = 26,
) -> dict:
    """Run a strict no-lookahead rolling-horizon evaluation for `sim_weeks`."""
    if sim_weeks > scenario.num_epochs:
        raise ValueError(f"sim_weeks ({sim_weeks}) exceeds available epochs ({scenario.num_epochs})")

    db_inv = dict(scenario.db_inventory)
    dc_net = dict(scenario.dc_inventory)
    db_pipe: dict[tuple[int, str, str], float] = defaultdict(float)
    dc_pipe: dict[tuple[int, str, str], float] = defaultdict(float)
    fe_pre: dict[tuple[int, str, str], float] = defaultdict(float)
    be_pre: dict[tuple[int, str, str], float] = defaultdict(float)

    if scenario.wip is not None:
        for k, v in scenario.wip.db_arrivals.items():
            db_pipe[k] += v
        for k, v in scenario.wip.dc_arrivals.items():
            dc_pipe[k] += v
        for k, v in scenario.wip.fe_capacity_used.items():
            fe_pre[k] += v
        for k, v in scenario.wip.be_capacity_used.items():
            be_pre[k] += v

    weekly_records: list[dict] = []
    opening_dc_net = sum(dc_net.values())
    cum_realized_demand = 0.0
    cum_dc_arrivals = 0.0
    total_on_time = 0.0
    max_conservation_error = 0.0

    for week in range(sim_weeks):
        # 1. Receive scheduled DB arrivals for this week before release decisions
        for bank in BANKS:
            for family in FAMILIES:
                db_inv[(family, bank)] += db_pipe.pop((week, family, bank), 0.0)

        # 2. Build strictly causal snapshot for epoch `week`
        rel_db_pipe = {
            (w - week, fam, b): qty
            for (w, fam, b), qty in db_pipe.items()
            if week < w < week + scenario.horizon
        }
        rel_dc_pipe = {
            (w - week, prod, dc): qty
            for (w, prod, dc), qty in dc_pipe.items()
            if week <= w < week + scenario.horizon
        }
        rel_fe_pre = {
            (w - week, fe, res): mins
            for (w, fe, res), mins in fe_pre.items()
            if week <= w < week + scenario.horizon
        }
        rel_be_pre = {
            (w - week, be, res): mins
            for (w, be, res), mins in be_pre.items()
            if week <= w < week + scenario.horizon
        }
        snapshot = EpochSnapshot(
            epoch=week,
            horizon=scenario.horizon,
            db_inventory=dict(db_inv),
            dc_net_inventory=dict(dc_net),
            db_pipeline=rel_db_pipe,
            dc_pipeline=rel_dc_pipe,
            fe_precommitted=rel_fe_pre,
            be_precommitted=rel_be_pre,
            epoch_demand=scenario.rolling_demand[week],
        )

        # 3. Query policy & validate physical feasibility
        decision = policy.decide(network, snapshot)
        week_fe_pre = {(fe, res): fe_pre.get((week, fe, res), 0.0) for fe in FES for res in network.wfs_capacity}
        week_be_pre = {
            (be, res): be_pre.get((week, be, res), 0.0)
            for be in ("BE1", "BE2")
            for res in network.at_capacity
        }
        max_fe_util, max_be_util = _validate_decision(network, decision, db_inv, week_fe_pre, week_be_pre)

        # 4. Commit releases into physical pipeline
        for (fe, family, bank), lots in decision.wfs_lots.items():
            if lots > 0:
                lead = network.wfs_data[(family, fe, bank)][1]
                db_pipe[(week + lead, family, bank)] += lots * WAFER_LOT_UNITS
        for bank, products in BANK_PRODUCTS:
            for product in products:
                lots = decision.at_lots.get((bank, product), 0)
                if lots > 0:
                    family = "p_3_4" if product in ("p_3", "p_4") else product
                    db_inv[(family, bank)] -= lots * AT_LOT_UNITS
                    for dc in DCS:
                        qty = decision.ship_alloc.get((bank, product, dc), 0.0)
                        if qty > 0:
                            lead = network.delivery_leads[(bank, product, dc)]
                            dc_pipe[(week + lead, product, dc)] += qty

        # 5. Settle week-t DC arrivals and realized finalDemand[week]
        week_demand = 0.0
        week_arrivals = 0.0
        week_on_time = 0.0
        for product in PRODUCTS:
            for dc in DCS:
                arr = dc_pipe.pop((week, product, dc), 0.0)
                dem = scenario.final_demand[week][(product, dc)]
                prev_net = dc_net[(product, dc)]
                # FIFO backlog clearance: supply left after clearing prior backlog serves week's demand on time.
                avail_for_current = max(0.0, prev_net + arr)
                on_time = min(dem, avail_for_current)
                dc_net[(product, dc)] = prev_net + arr - dem
                week_demand += dem
                week_arrivals += arr
                week_on_time += on_time

        cum_realized_demand += week_demand
        cum_dc_arrivals += week_arrivals
        total_on_time += week_on_time

        end_inv = sum(max(0.0, v) for v in dc_net.values())
        end_back = sum(max(0.0, -v) for v in dc_net.values())
        cons_err = abs(opening_dc_net + cum_dc_arrivals - cum_realized_demand - (end_inv - end_back))
        max_conservation_error = max(max_conservation_error, cons_err)

        weekly_records.append(
            {
                "week": week,
                "realized_demand": week_demand,
                "dc_arrivals": week_arrivals,
                "on_time_fulfilled": week_on_time,
                "otd_rate": week_on_time / week_demand if week_demand > 0 else 1.0,
                "dc_inventory": end_inv,
                "dc_backlog": end_back,
                "db_inventory": sum(db_inv.values()),
                "wfs_lots": sum(decision.wfs_lots.values()),
                "at_lots": sum(decision.at_lots.values()),
                "max_fe_util": max_fe_util,
                "max_be_util": max_be_util,
                "solve_seconds": decision.solve_seconds,
                "mip_gap": decision.mip_gap,
            }
        )

    ending_backlog = weekly_records[-1]["dc_backlog"] if weekly_records else 0.0
    backlog_area = sum(r["dc_backlog"] for r in weekly_records)
    avg_dc_inv = float(np.mean([r["dc_inventory"] for r in weekly_records])) if weekly_records else 0.0
    avg_db_inv = float(np.mean([r["db_inventory"] for r in weekly_records])) if weekly_records else 0.0
    vol_weighted_otd = total_on_time / cum_realized_demand if cum_realized_demand > 0 else 1.0
    fulfillment_rate = (
        max(0.0, cum_realized_demand - ending_backlog) / cum_realized_demand
        if cum_realized_demand > 0
        else 1.0
    )

    return {
        "policy": policy.name,
        "scenario": str(scenario.scenario),
        "sim_weeks": sim_weeks,
        "include_wip": scenario.wip is not None,
        "total_realized_demand_1000_chips": float(cum_realized_demand),
        "volume_weighted_otd": float(vol_weighted_otd),
        "fulfillment_rate": float(fulfillment_rate),
        "ending_backlog_1000_chips": float(ending_backlog),
        "backlog_area_1000_chip_weeks": float(backlog_area),
        "avg_dc_inventory_1000_chips": avg_dc_inv,
        "avg_db_inventory_1000_chips": avg_db_inv,
        "avg_max_fe_util": float(np.mean([r["max_fe_util"] for r in weekly_records])),
        "avg_max_be_util": float(np.mean([r["max_be_util"] for r in weekly_records])),
        "total_solve_seconds": float(sum(r["solve_seconds"] for r in weekly_records)),
        "max_conservation_error": float(max_conservation_error),
        "weekly": weekly_records,
    }
