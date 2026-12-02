"""Shared loader for Ewen TestBed network parameters and rolling-horizon demand."""

from __future__ import annotations

import math
from dataclasses import dataclass
from pathlib import Path

from mvp_model import (
    BANKS,
    DCS,
    FAMILIES,
    FES,
    PRODUCTS,
    RESOURCE_HOURS_PER_WEEK,
    at_workload_and_lead,
    initial_inventory,
    number,
    read_rolling_blocks,
    read_table,
    validate_scope,
    wfs_workload_and_lead,
)
from wip_loader import WipPipeline, load_initial_wip

SIFOS = ("SIFO1", "SIFO2")
SUBCONS = ("SUBCON1", "SUBCON2")
BANK_PRODUCTS = (("DB1", ("p_1", "p_2", "p_3")), ("DB2", ("p_1", "p_2", "p_4")))


@dataclass(frozen=True)
class TestBedNetwork:
    """Benchmark-provided network capacities, workloads, and lead times."""

    bm: Path
    flow_factor_utilization: float
    capacity_availability: float
    wfs_capacity: dict[str, float]
    at_capacity: dict[str, float]
    batch_min: float
    batch_max: float
    transit: dict[tuple[str, str], float]
    wfs_data: dict[tuple[str, str, str], tuple[dict[str, float], int]]
    at_data: dict[tuple[str, str], tuple[dict[str, float], int]]
    delivery_leads: dict[tuple[str, str, str], int]
    sifo_leads: dict[tuple[str, str, str], int]
    subcon_leads: dict[tuple[str, str, str], int]


@dataclass(frozen=True)
class ScenarioData:
    """Scenario-specific initial states, rolling forecast epochs, and realized demand."""

    scenario: Path
    horizon: int
    num_epochs: int
    db_inventory: dict[tuple[str, str], float]
    dc_inventory: dict[tuple[str, str], float]
    rolling_demand: list[dict[tuple[int, str, str], float]]
    final_demand: list[dict[tuple[str, str], float]]
    wip: WipPipeline | None


def infer_flow_factor_utilization(scenario: Path) -> float:
    labels = {"70_BN_util": 0.7, "90_BN_util": 0.9}
    found = next((labels[p.name] for p in scenario.resolve().parents if p.name in labels), None)
    if found is None:
        raise ValueError(
            "Specify flow_factor_utilization when scenario path has no 70/90_BN_util label"
        )
    return found


def load_network(
    testbed_root: Path,
    flow_factor_utilization: float,
    capacity_availability: float = 1.0,
) -> TestBedNetwork:
    """Load and validate TestBed BM network parameters."""
    if not 0 < capacity_availability <= 1:
        raise ValueError("capacity_availability must be in (0, 1]")
    if not 0 <= flow_factor_utilization <= 1:
        raise ValueError("flow_factor_utilization must be in [0, 1]")

    bm = testbed_root.resolve() / "BM"
    validate_scope(bm)

    wfs_tools = read_table(bm / "ToolGroups_WFS.txt")
    at_tools = read_table(bm / "ToolGroups_AT.txt")
    burnin = next(row for row in at_tools if row["Tool Group"] == "BurnIn")
    batch_min = number(burnin["Min Batchsize (chips)"], field="Min Batchsize", path=bm / "ToolGroups_AT.txt") / 1000.0
    batch_max = number(burnin["Max Batchsize (chips)"], field="Max Batchsize", path=bm / "ToolGroups_AT.txt") / 1000.0

    wfs_capacity = {
        row["Tool Group"]: number(row["Number of parallel tools"], field="tool count", path=bm / "ToolGroups_WFS.txt")
        * number(row["Capacity"], field="tool capacity", path=bm / "ToolGroups_WFS.txt")
        * RESOURCE_HOURS_PER_WEEK * 60.0 * capacity_availability
        for row in wfs_tools
        if row["Tool Group"].lower() != "delay" and row["Capacity"].lower() != "unlimited"
    }
    at_capacity = {
        row["Tool Group"]: number(row["Number of parallel tools"], field="tool count", path=bm / "ToolGroups_AT.txt")
        * number(row["Capacity"], field="tool capacity", path=bm / "ToolGroups_AT.txt")
        * RESOURCE_HOURS_PER_WEEK * 60.0 * capacity_availability
        for row in at_tools
        if row["Tool Group"].lower() != "delay" and row["Capacity"].lower() != "unlimited"
    }

    distance_rows = read_table(bm / "DistanceMatrix.txt")
    transit = {
        (r["From facility"], r["To Facility"]): number(
            r["Transportation time in days"], field="transportation time", path=bm / "DistanceMatrix.txt"
        )
        for r in distance_rows
    }

    wfs_data = {}
    for family in FAMILIES:
        for fe in FES:
            for bank in BANKS:
                workload, lead = wfs_workload_and_lead(bm, family, transit[(fe, bank)], flow_factor_utilization)
                wfs_data[(family, fe, bank)] = (workload, lead)

    at_data, delivery_leads = {}, {}
    for bank, products in BANK_PRODUCTS:
        facility = "BE1" if bank == "DB1" else "BE2"
        for product in products:
            workload, at_lead = at_workload_and_lead(bm, product, flow_factor_utilization)
            at_data[(bank, product)] = (workload, at_lead)
            for dc in DCS:
                delivery_leads[(bank, product, dc)] = at_workload_and_lead(
                    bm, product, flow_factor_utilization, transit[(facility, dc)]
                )[1]

    sifo_durations = {
        r["Product"]: number(r["Duration (in days per lot)"], field="SIFO duration", path=bm / "Duration_SiliconFoundry.txt")
        for r in read_table(bm / "Duration_SiliconFoundry.txt")
    }
    sifo_leads = {}
    for family in FAMILIES:
        ref_prod = "p_3" if family == "p_3_4" else family
        for sifo in SIFOS:
            for bank in BANKS:
                days = sifo_durations[ref_prod] + transit[(sifo, bank)]
                sifo_leads[(family, sifo, bank)] = max(1, math.ceil(days / 7.0))

    subcon_durations = {
        r["Product"]: number(r["Duration (in days per lot)"], field="SUBCON duration", path=bm / "Duration_Subcontractor.txt")
        for r in read_table(bm / "Duration_Subcontractor.txt")
    }
    subcon_leads = {}
    for bank, products in BANK_PRODUCTS:
        subcon = "SUBCON1" if bank == "DB1" else "SUBCON2"
        for product in products:
            for dc in DCS:
                days = subcon_durations[product] + transit[(subcon, dc)]
                subcon_leads[(bank, product, dc)] = max(1, math.ceil(days / 7.0))

    return TestBedNetwork(
        bm=bm,
        flow_factor_utilization=flow_factor_utilization,
        capacity_availability=capacity_availability,
        wfs_capacity=wfs_capacity,
        at_capacity=at_capacity,
        batch_min=batch_min,
        batch_max=batch_max,
        transit=transit,
        wfs_data=wfs_data,
        at_data=at_data,
        delivery_leads=delivery_leads,
        sifo_leads=sifo_leads,
        subcon_leads=subcon_leads,
    )


def _read_final_demand(scenario: Path) -> list[dict[tuple[str, str], float]]:
    per_dc: list[list[list[float]]] = []
    for dc_index in range(1, len(DCS) + 1):
        path = scenario / f"finalDemand_{dc_index}.txt"
        rows = [
            [float(x) for x in line.split()]
            for line in path.read_text(encoding="utf-8-sig").splitlines()
            if line.strip()
        ]
        per_dc.append(rows)
    num_weeks = len(per_dc[0])
    if any(len(dc_rows) != num_weeks for dc_rows in per_dc):
        raise ValueError(f"Mismatched finalDemand row counts in {scenario}")
    result: list[dict[tuple[str, str], float]] = []
    for week in range(num_weeks):
        week_dict: dict[tuple[str, str], float] = {}
        for dc_index, dc in enumerate(DCS):
            for p_idx, product in enumerate(PRODUCTS):
                week_dict[(product, dc)] = per_dc[dc_index][week][p_idx]
        result.append(week_dict)
    return result


def load_scenario(
    network: TestBedNetwork,
    scenario: Path,
    horizon: int = 18,
    include_wip: bool = True,
    max_epochs: int | None = None,
) -> ScenarioData:
    """Load rolling forecast blocks, realized demand, initial inventory, and optional WIP."""
    scenario = scenario.resolve()
    db_inv, dc_inv = initial_inventory(scenario)

    orders_by_dc = [
        read_rolling_blocks(scenario / f"order_{dc_idx}.txt", horizon)
        for dc_idx in range(1, len(DCS) + 1)
    ]
    forecasts_by_dc = [
        read_rolling_blocks(scenario / f"forecast_{dc_idx}.txt", horizon)
        for dc_idx in range(1, len(DCS) + 1)
    ]
    num_epochs = min(len(orders_by_dc[0]), len(forecasts_by_dc[0]))
    if max_epochs is not None:
        num_epochs = min(num_epochs, max_epochs)

    rolling_demand: list[dict[tuple[int, str, str], float]] = []
    for epoch in range(num_epochs):
        epoch_demand: dict[tuple[int, str, str], float] = {}
        for dc_idx, dc in enumerate(DCS):
            o_block = orders_by_dc[dc_idx][epoch]
            f_block = forecasts_by_dc[dc_idx][epoch]
            for p_idx, product in enumerate(PRODUCTS):
                for offset in range(horizon):
                    epoch_demand[(offset, product, dc)] = o_block[p_idx][offset] + f_block[p_idx][offset]
        rolling_demand.append(epoch_demand)

    final_demand = _read_final_demand(scenario)[:num_epochs]
    wip = (
        load_initial_wip(
            bm=network.bm,
            scenario=scenario,
            horizon=max(horizon, num_epochs),
            flow_factor_utilization=network.flow_factor_utilization,
            transit=network.transit,
            batch_max_1000_chips=network.batch_max,
        )
        if include_wip
        else None
    )
    return ScenarioData(
        scenario=scenario,
        horizon=horizon,
        num_epochs=num_epochs,
        db_inventory=db_inv,
        dc_inventory=dc_inv,
        rolling_demand=rolling_demand,
        final_demand=final_demand,
        wip=wip,
    )
