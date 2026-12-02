"""Deterministic 18-week capacity-allocation MVP for the Ewen TestBed.

This is a benchmark-grounded, in-house-only planning model. It reads the first
rolling forecast block (firm orders plus supply reservations), converts the
published routing and processing data into weekly resource workloads, and
solves a mixed-integer linear program with SciPy/HiGHS.

Several details are intentionally simplified; see docs/mvp_model.md.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import time
import json
import math
from collections import defaultdict
from pathlib import Path

import numpy as np
import scipy
from scipy.optimize import Bounds, LinearConstraint, milp
from scipy.sparse import coo_array


PRODUCTS = ("p_1", "p_2", "p_3", "p_4")
FAMILIES = ("p_1", "p_2", "p_3_4")
BANKS = ("DB1", "DB2")
FES = ("FE1", "FE2")
DCS = ("DC1", "DC2", "DC3")
RESOURCE_HOURS_PER_WEEK = 7 * 24
WAFER_LOT_UNITS = 48  # 48 wafers x 1,000 chips/wafer, in 1,000-chip units
AT_LOT_UNITS = 16  # 16,000 chips, in 1,000-chip units


def read_table(path: Path) -> list[dict[str, str]]:
    """Read a TestBed tab-separated table, dropping empty columns and rows."""
    with path.open("r", encoding="utf-8-sig", newline="") as stream:
        rows = list(csv.reader(stream, delimiter="\t"))
    if not rows:
        return []
    headers = [value.strip() for value in rows[0]]
    if headers and not headers[0]:
        headers[0] = "__key__"
    keep = [i for i, header in enumerate(headers) if header]
    result = []
    for row in rows[1:]:
        values = [row[i].strip() if i < len(row) else "" for i in keep]
        if any(values):
            result.append(dict(zip((headers[i] for i in keep), values)))
    return result


def number(value: str, *, field: str, path: Path) -> float:
    try:
        result = float(value.replace(",", ""))
        if not math.isfinite(result):
            raise ValueError("non-finite value")
        return result
    except (ValueError, AttributeError) as exc:
        raise ValueError(f"Expected a numeric {field!r} in {path}, got {value!r}") from exc


def read_rolling_blocks(path: Path, horizon: int) -> list[list[list[float]]]:
    """Read blank-line-separated four-product rolling demand blocks."""
    blocks: list[list[list[float]]] = []
    block: list[list[float]] = []
    with path.open("r", encoding="utf-8-sig") as stream:
        for line_number, raw in enumerate(stream, start=1):
            line = raw.strip()
            if not line:
                if block:
                    blocks.append(block)
                    block = []
                continue
            row = [float(item) for item in line.split()]
            if len(row) != horizon:
                raise ValueError(
                    f"{path}:{line_number} has {len(row)} weeks; expected {horizon}"
                )
            block.append(row)
    if block:
        blocks.append(block)
    if not blocks or any(len(block) != len(PRODUCTS) for block in blocks):
        raise ValueError(f"{path} must contain four-product demand blocks")
    if any(not math.isfinite(x) or x < 0 for block in blocks for row in block for x in row):
        raise ValueError(f"{path} contains negative or non-finite demand")
    return blocks


def read_first_epoch_demand(scenario: Path, horizon: int) -> tuple[dict, dict]:
    """Return DC demand and aggregate benchmark check for epoch zero.

    Demand planning quantities are the first-epoch firm orders plus supply
    reservations, both in thousands of chips.
    """
    demand = {}
    for dc_index, dc in enumerate(DCS, start=1):
        orders = read_rolling_blocks(scenario / f"order_{dc_index}.txt", horizon)[0]
        forecast = read_rolling_blocks(scenario / f"forecast_{dc_index}.txt", horizon)[0]
        if len(orders) != len(PRODUCTS) or len(forecast) != len(PRODUCTS):
            raise ValueError(f"Expected four product rows in {dc} demand files")
        for product_index, product in enumerate(PRODUCTS):
            for week in range(horizon):
                demand[(week, product, dc)] = orders[product_index][week] + forecast[product_index][week]

    total_orders = read_rolling_blocks(scenario / "order.txt", horizon)[0]
    total_forecast = read_rolling_blocks(scenario / "forecast.txt", horizon)[0]
    aggregate_delta = 0.0
    for product_index, _product in enumerate(PRODUCTS):
        for week in range(horizon):
            by_dc = sum(demand[(week, PRODUCTS[product_index], dc)] for dc in DCS)
            total = total_orders[product_index][week] + total_forecast[product_index][week]
            aggregate_delta = max(aggregate_delta, abs(by_dc - total))
    return demand, {"max_dc_sum_difference_1000_chips": aggregate_delta}


def split_resource_rows(path: Path) -> list[dict[str, str]]:
    return read_table(path)


def initial_inventory(scenario: Path) -> tuple[dict, dict]:
    """Normalize DB wafers to 1,000-chip units; p3 stores the shared die."""
    path = scenario / "Inventory.txt"
    raw = {row["__key__"]: row for row in read_table(path)}
    db, dc = {}, {}
    for family in FAMILIES:
        source = "p_3" if family == "p_3_4" else family
        for bank in BANKS:
            db[(family, bank)] = number(raw[source][bank], field="DB wafers", path=path)
            if db[(family, bank)] < 0:
                raise ValueError("Negative DB inventory requires an explicit DB backlog model")
    # The source document stores p3/p4's common die in p3 in BOTH banks.
    if any(number(raw["p_4"][b], field="p4 DB inventory", path=path) != 0 for b in BANKS):
        raise ValueError("Expected p4 DB rows to be zero: common die must be in p3")
    for product in PRODUCTS:
        for center in DCS:
            dc[(product, center)] = number(raw[product][center], field="DC inventory", path=path)
    return db, dc


def validate_scope(bm: Path) -> None:
    """Fail if source lot sizes/yield/routes no longer match this MVP's scope."""
    fields = ("Lotsize WF/S", "Lotsize A/T", "wafer to chips")
    expected = ("48 wafer", "16000 chips", "1000 chips")
    rows = read_table(bm / "Products.txt")
    for product in PRODUCTS:
        for field, value in zip(fields, expected):
            entries = {row[field] for row in rows if row["Product"] == product and row[field]}
            if entries != {value}:
                raise ValueError(f"Unsupported {product} {field}: {entries}; expected {value}")
    raw_routes = read_table(bm / "ProductRoutes.txt")
    for bank, products in (("DB1", ("p_1", "p_2", "p_3")), ("DB2", ("p_1", "p_2", "p_4"))):
        facility = "BE1" if bank == "DB1" else "BE2"
        for product in products:
            matches = [r for r in raw_routes if r["Product"] == product and r["DB"] == bank]
            if len(matches) != 1 or facility not in matches[0]["A/T"].split(" / ") or set(matches[0]["DC"].split(" / ")) != set(DCS):
                raise ValueError(f"Unsupported route {product}/{bank}/{facility}")
    for product in PRODUCTS:
        if not any(set(FES).issubset(set(r["WF/S"].split(" / "))) for r in raw_routes if r["Product"] == product):
            raise ValueError(f"Missing in-house wafer route for {product}")


def unit_minutes(value: float, units: str) -> float:
    units = units.strip().lower()
    factors = {"minute": 1.0, "minutes": 1.0, "min": 1.0,
               "second": 1 / 60, "seconds": 1 / 60, "sec": 1 / 60,
               "hour": 60.0, "hours": 60.0, "hr": 60.0,
               "day": 1440.0, "days": 1440.0}
    if units not in factors:
        raise ValueError(f"Unsupported processing-time unit: {units!r}")
    return value * factors[units]


def flow_factor(bm: Path, stage: str, product: str, utilization: float) -> float:
    """Interpolate the benchmark delay-step flow factor at the selected load."""
    path = bm / f"FF_{stage}.txt"
    rows = read_table(path)
    column = f"FF {product}"
    points = sorted(
        (number(row["Bottleneck Utilization"], field="Bottleneck Utilization", path=path),
         number(row[column], field=column, path=path))
        for row in rows
    )
    if not points:
        raise ValueError(f"No flow-factor rows found in {path}")
    if utilization <= points[0][0]:
        return points[0][1]
    if utilization >= points[-1][0]:
        return points[-1][1]
    for (x0, y0), (x1, y1) in zip(points, points[1:]):
        if x0 <= utilization <= x1:
            ratio = (utilization - x0) / (x1 - x0)
            return y0 + ratio * (y1 - y0)
    raise AssertionError("Could not interpolate flow factor")


def family_route_file(bm: Path, family: str) -> Path:
    filename = "Route_WFS_p_3_4.txt" if family == "p_3_4" else f"Route_WFS_{family}.txt"
    return bm / filename


def wfs_workload_and_lead(bm: Path, family: str, transport_days: float,
                          utilization: float) -> tuple[dict, int]:
    rows = split_resource_rows(family_route_file(bm, family))
    workload: dict[str, float] = defaultdict(float)
    route_minutes = 0.0
    factor = flow_factor(bm, "WFS", family, utilization)
    for row in rows:
        minutes = number(row["Processing Time (minutes)"], field="Processing Time", path=family_route_file(bm, family))
        if row["Processing Time Per"] != "per_lot":
            raise ValueError("WF/S aggregation currently supports per_lot operations only")
        resource = row["Tool Group"]
        if resource.lower() == "delay":
            route_minutes += minutes * factor
        else:
            route_minutes += minutes
            workload[resource] += minutes
    # Delay rows are adjusted with the selected benchmark flow factor; queueing
    # and variability are not represented in this static model.
    lead = max(1, math.ceil((route_minutes + transport_days * 1440) / (7 * 24 * 60)))
    if not workload:
        raise ValueError(f"No finite-capacity resource rows in {family_route_file(bm, family)}")
    return dict(workload), lead


def at_workload_and_lead(bm: Path, product: str, utilization: float,
                         transport_days: float = 0.0) -> tuple[dict, int]:
    path = bm / f"Route_AT_{product}.txt"
    rows = split_resource_rows(path)
    workload: dict[str, float] = defaultdict(float)
    total_minutes = 0.0
    chips_per_lot = AT_LOT_UNITS * 1000
    factor = flow_factor(bm, "AT", product, utilization)
    for row in rows:
        resource = row["Tool Group"]
        units = row["Processing Time Units"]
        basis = row["Processing Time Per"].strip().lower()
        processing = number(row["Processing Time"], field="Processing Time", path=path)
        if basis == "per_chip":
            minutes = unit_minutes(processing * chips_per_lot, units)
        elif basis == "per_batch":
            if resource != "BurnIn":
                raise ValueError(f"Unsupported batch tool {resource} in {path}")
            # One physical batch operation's duration. Its count is a separate
            # integer decision; 3,000-chip split lots are not tool batches.
            minutes = unit_minutes(processing, units)
        elif basis == "per_lot":
            minutes = unit_minutes(processing, units)
        else:
            raise ValueError(f"Unsupported Processing Time Per {basis!r} in {path}")
        if resource.lower() == "delay":
            total_minutes += minutes * factor
        else:
            total_minutes += minutes
            workload[resource] += minutes
    lead = max(1, math.ceil((total_minutes + transport_days * 1440) / (7 * 24 * 60)))
    return dict(workload), lead


def add_batch_link(model, lots: int, batches: int, minimum: float, maximum: float) -> None:
    """At one release epoch, same-product chips occupy physical BurnIn batches."""
    model.constraint({lots: AT_LOT_UNITS, batches: -maximum}, upper=0)
    model.constraint({lots: AT_LOT_UNITS, batches: -minimum}, lower=0)


def dc_balance_terms(current_inventory: int, current_backlog: int,
                     previous_inventory: int | None, previous_backlog: int | None,
                     arrivals: list[int]) -> dict[int, float]:
    result = {current_inventory: 1.0, current_backlog: -1.0}
    if previous_inventory is not None:
        result[previous_inventory] = -1.0
        result[previous_backlog] = 1.0
    for index in arrivals:
        result[index] = result.get(index, 0) - 1.0
    return result


class LinearMILP:
    """Small named-variable builder for scipy.optimize.milp."""

    def __init__(self) -> None:
        self.names: list[str] = []
        self.cost: list[float] = []
        self.integrality: list[int] = []
        self.lower: list[float] = []
        self.upper: list[float] = []
        self.rows: list[dict[int, float]] = []
        self.row_lower: list[float] = []
        self.row_upper: list[float] = []

    def var(self, name: str, cost: float = 0.0, integer: bool = False,
            lower: float = 0.0, upper: float = math.inf) -> int:
        index = len(self.names)
        self.names.append(name)
        self.cost.append(cost)
        self.integrality.append(1 if integer else 0)
        self.lower.append(lower)
        self.upper.append(upper)
        return index

    def constraint(self, coefficients: dict[int, float], lower=-math.inf, upper=math.inf) -> None:
        self.rows.append({i: v for i, v in coefficients.items() if abs(v) > 1e-12})
        self.row_lower.append(lower)
        self.row_upper.append(upper)

    def solve(self, time_limit: float):
        row_indices, col_indices, values = [], [], []
        for row_index, row in enumerate(self.rows):
            for col_index, value in row.items():
                row_indices.append(row_index)
                col_indices.append(col_index)
                values.append(value)
        matrix = coo_array(
            (values, (row_indices, col_indices)),
            shape=(len(self.rows), len(self.names)),
        ).tocsc()
        return milp(
            c=np.asarray(self.cost),
            integrality=np.asarray(self.integrality, dtype=np.uint8),
            bounds=Bounds(np.asarray(self.lower), np.asarray(self.upper)),
            constraints=LinearConstraint(
                matrix, np.asarray(self.row_lower), np.asarray(self.row_upper)
            ),
            options={"time_limit": time_limit, "mip_rel_gap": 0.01},
        )

    def residuals(self, solution) -> dict:
        row_violation = 0.0
        for row, lower, upper in zip(self.rows, self.row_lower, self.row_upper):
            value = sum(solution[i] * a for i, a in row.items())
            row_violation = max(row_violation, lower - value, value - upper)
        bound_violation = max(0.0, *(max(lo - x, x - hi) for x, lo, hi in zip(solution, self.lower, self.upper)))
        integer_violation = max([0.0] + [abs(x - round(x)) for x, flag in zip(solution, self.integrality) if flag])
        return {"max_constraint_violation": float(row_violation),
                "max_bound_violation": float(bound_violation),
                "max_integrality_violation": float(integer_violation)}


def solve_mvp(testbed_root: Path, scenario: Path, output_dir: Path,
              capacity_availability: float = 1.0,
              flow_factor_utilization: float | None = None,
              time_limit: float = 120.0,
              include_wip: bool = False) -> dict:
    started = time.perf_counter()
    testbed_root, scenario = testbed_root.resolve(), scenario.resolve()
    if flow_factor_utilization is None:
        labels = {"70_BN_util": .7, "90_BN_util": .9}
        flow_factor_utilization = next((labels[p.name] for p in scenario.parents if p.name in labels), None)
        if flow_factor_utilization is None:
            raise ValueError("Specify --flow-factor-utilization when scenario path has no 70/90_BN_util label")
    if not 0 < capacity_availability <= 1:
        raise ValueError("capacity_availability must be in (0, 1]")
    if not 0 <= flow_factor_utilization <= 1:
        raise ValueError("flow_factor_utilization must be in [0, 1]")
    horizon = 18
    bm = testbed_root / "BM"
    validate_scope(bm)
    demand, demand_check = read_first_epoch_demand(scenario, horizon)
    db_inventory, dc_inventory = initial_inventory(scenario)

    wfs_tools = read_table(bm / "ToolGroups_WFS.txt")
    at_tools = read_table(bm / "ToolGroups_AT.txt")
    burnin = next(row for row in at_tools if row["Tool Group"] == "BurnIn")
    batch_min = number(burnin["Min Batchsize (chips)"], field="Min Batchsize", path=bm / "ToolGroups_AT.txt") / 1000
    batch_max = number(burnin["Max Batchsize (chips)"], field="Max Batchsize", path=bm / "ToolGroups_AT.txt") / 1000
    if not 0 < batch_min <= batch_max:
        raise ValueError("Invalid BurnIn batch-size limits")
    wfs_capacity = {
        row["Tool Group"]: number(row["Number of parallel tools"], field="tool count", path=bm / "ToolGroups_WFS.txt")
        * number(row["Capacity"], field="tool capacity", path=bm / "ToolGroups_WFS.txt")
        * RESOURCE_HOURS_PER_WEEK * 60 * capacity_availability
        for row in wfs_tools if row["Tool Group"].lower() != "delay" and row["Capacity"].lower() != "unlimited"
    }
    at_capacity = {
        row["Tool Group"]: number(row["Number of parallel tools"], field="tool count", path=bm / "ToolGroups_AT.txt")
        * number(row["Capacity"], field="tool capacity", path=bm / "ToolGroups_AT.txt")
        * RESOURCE_HOURS_PER_WEEK * 60 * capacity_availability
        for row in at_tools if row["Tool Group"].lower() != "delay" and row["Capacity"].lower() != "unlimited"
    }

    distance_rows = read_table(bm / "DistanceMatrix.txt")
    transit = {(r["From facility"], r["To Facility"]): number(r["Transportation time in days"], field="transportation time", path=bm / "DistanceMatrix.txt") for r in distance_rows}

    wip = None
    if include_wip:
        from wip_loader import load_initial_wip

        wip = load_initial_wip(
            bm=bm,
            scenario=scenario,
            horizon=horizon,
            flow_factor_utilization=flow_factor_utilization,
            transit=transit,
            batch_max_1000_chips=batch_max,
        )

    wfs_data = {}
    for family in FAMILIES:
        for fe in FES:
            for bank in BANKS:
                days = transit[(fe, bank)]
                workload, lead = wfs_workload_and_lead(bm, family, days, flow_factor_utilization)
                wfs_data[(family, fe, bank)] = (workload, lead)
                for resource in workload:
                    if resource not in wfs_capacity:
                        raise ValueError(f"No weekly capacity found for WF/S resource {resource}")

    at_data, delivery_leads = {}, {}
    for bank, products in (("DB1", ("p_1", "p_2", "p_3")), ("DB2", ("p_1", "p_2", "p_4"))):
        facility = "BE1" if bank == "DB1" else "BE2"
        for product in products:
            workload, at_lead = at_workload_and_lead(bm, product, flow_factor_utilization)
            at_data[(bank, product)] = (workload, at_lead)
            for dc in DCS:
                # Combine process and transit BEFORE ceiling to a weekly bucket.
                delivery_leads[(bank, product, dc)] = at_workload_and_lead(
                    bm, product, flow_factor_utilization, transit[(facility, dc)]
                )[1]
            for resource in workload:
                if resource not in at_capacity:
                    raise ValueError(f"No weekly capacity found for A/T resource {resource}")

    model = LinearMILP()
    wfs_vars, at_vars, ship_vars, inv_vars, back_vars, batch_vars = {}, {}, {}, {}, {}, {}

    # Wafer-start lots routed from an in-house fab to a die bank.
    for week in range(horizon):
        for fe in FES:
            for family in FAMILIES:
                for bank in BANKS:
                    wfs_vars[(week, fe, family, bank)] = model.var(
                        f"wfs[{week},{fe},{family},{bank}]", cost=0.001, integer=True
                    )

    # A/T input lots. DB1 serves p1/p2/p3; DB2 serves p1/p2/p4.
    for week in range(horizon):
        for bank, products in (("DB1", ("p_1", "p_2", "p_3")), ("DB2", ("p_1", "p_2", "p_4"))):
            for product in products:
                at_vars[(week, bank, product)] = model.var(
                    f"at[{week},{bank},{product}]", cost=0.001, integer=True
                )
                batch_vars[(week, bank, product)] = model.var(
                    f"burnin_batch[{week},{bank},{product}]", cost=0.0001, integer=True
                )
                add_batch_link(model, at_vars[(week, bank, product)],
                               batch_vars[(week, bank, product)], batch_min, batch_max)

    # Route-specific deliveries in thousands of chips. These reserve a DC at
    # release, and arrive after the combined A/T and transportation lead time.
    for week in range(horizon):
        for bank, products in (("DB1", ("p_1", "p_2", "p_3")), ("DB2", ("p_1", "p_2", "p_4"))):
            facility = "BE1" if bank == "DB1" else "BE2"
            for product in products:
                for dc in DCS:
                    ship_vars[(week, bank, product, dc)] = model.var(
                        f"ship[{week},{bank},{product},{dc}]", cost=0.0001
                    )

    for week in range(horizon):
        for product in PRODUCTS:
            for dc in DCS:
                inv_vars[(week, product, dc)] = model.var(
                    f"inventory[{week},{product},{dc}]", cost=0.01
                )
                back_vars[(week, product, dc)] = model.var(
                    f"backlog[{week},{product},{dc}]", cost=1.0
                )

    # Weekly finite-resource capacity in the two wafer fabs.
    wip_fe_overflow_minutes = 0.0
    for week in range(horizon):
        for fe in FES:
            for resource, capacity in wfs_capacity.items():
                wip_used = wip.fe_capacity_used.get((week, fe, resource), 0.0) if wip else 0.0
                if wip_used > capacity:
                    wip_fe_overflow_minutes += wip_used - capacity
                available = max(0.0, capacity - wip_used)
                coeff = {}
                for family in FAMILIES:
                    for bank in BANKS:
                        idx = wfs_vars[(week, fe, family, bank)]
                        coeff[idx] = wfs_data[(family, fe, bank)][0].get(resource, 0.0)
                model.constraint(coeff, upper=available)

    # Weekly A/T tool capacity at BE1 and BE2.
    wip_be_overflow_minutes = 0.0
    for week in range(horizon):
        for bank, products in (("DB1", ("p_1", "p_2", "p_3")), ("DB2", ("p_1", "p_2", "p_4"))):
            facility = "BE1" if bank == "DB1" else "BE2"
            for resource, capacity in at_capacity.items():
                wip_used = wip.be_capacity_used.get((week, facility, resource), 0.0) if wip else 0.0
                if wip_used > capacity:
                    wip_be_overflow_minutes += wip_used - capacity
                available = max(0.0, capacity - wip_used)
                coeff = {}
                for product in products:
                    idx = batch_vars[(week, bank, product)] if resource == "BurnIn" else at_vars[(week, bank, product)]
                    coeff[idx] = at_data[(bank, product)][0].get(resource, 0.0)
                model.constraint(coeff, upper=available)

    # Cumulative die-bank material balance: wafer starts become usable after
    # their rounded-up fabrication and transportation lead time.
    for week in range(horizon):
        for bank in BANKS:
            for family in FAMILIES:
                coeff = {}
                initial = 0.0
                if family in ("p_1", "p_2"):
                    initial = db_inventory[(family, bank)]
                    consumer_products = (family,)
                else:
                    seed_product = "p_3" if bank == "DB1" else "p_4"
                    initial = db_inventory[(family, bank)]
                    consumer_products = (seed_product,)
                wip_db_cum = (
                    sum(wip.db_arrivals.get((w, family, bank), 0.0) for w in range(week + 1))
                    if wip else 0.0
                )
                for start_week in range(horizon):
                    for fe in FES:
                        idx = wfs_vars[(start_week, fe, family, bank)]
                        lead = wfs_data[(family, fe, bank)][1]
                        if start_week + lead <= week:
                            coeff[idx] = coeff.get(idx, 0.0) + WAFER_LOT_UNITS
                    for product in consumer_products:
                        idx = at_vars.get((start_week, bank, product))
                        if idx is not None and start_week <= week:
                            coeff[idx] = coeff.get(idx, 0.0) - AT_LOT_UNITS
                model.constraint(coeff, lower=-(initial + wip_db_cum))

    # Each A/T release is allocated once across DCs; physical delivery occurs
    # after its route's lead time. Full lots must be allocated, conserving units.
    for week in range(horizon):
        for bank, products in (("DB1", ("p_1", "p_2", "p_3")), ("DB2", ("p_1", "p_2", "p_4"))):
            for product in products:
                coeff = {}
                coeff[at_vars[(week, bank, product)]] = -AT_LOT_UNITS
                for dc in DCS:
                    coeff[ship_vars[(week, bank, product, dc)]] = 1.0
                model.constraint(coeff, lower=0.0, upper=0.0)

    # DC inventory/backlog connects ONLY the previous week's state. Arrival
    # uses combined process+transit lead, never a floor-rounded transport lag.
    for week in range(horizon):
        for product in PRODUCTS:
            for dc in DCS:
                arrivals = []
                for bank in BANKS:
                    if (week, bank, product, dc) not in ship_vars:
                        continue
                    release_week = week - delivery_leads[(bank, product, dc)]
                    if release_week >= 0:
                        arrivals.append(ship_vars[(release_week, bank, product, dc)])
                coeff = dc_balance_terms(
                    inv_vars[(week, product, dc)], back_vars[(week, product, dc)],
                    inv_vars[(week - 1, product, dc)] if week else None,
                    back_vars[(week - 1, product, dc)] if week else None, arrivals,
                )
                opening = dc_inventory.get((product, dc), 0.0) if week == 0 else 0.0
                wip_dc = wip.dc_arrivals.get((week, product, dc), 0.0) if wip else 0.0
                rhs = opening + wip_dc - demand[(week, product, dc)]
                model.constraint(coeff, lower=rhs, upper=rhs)

    result = model.solve(time_limit)
    if result.x is None:
        raise RuntimeError(f"MILP did not produce a solution: {result.message}")
    solution = result.x
    residuals = model.residuals(solution)
    if not np.all(np.isfinite(solution)) or any(value > 1e-5 for value in residuals.values()):
        raise RuntimeError(f"Solution failed numerical feasibility checks: {residuals}")

    output_dir.mkdir(parents=True, exist_ok=True)
    with (output_dir / "plan.csv").open("w", encoding="utf-8", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(["variable", "value"])
        for name, value in zip(model.names, solution):
            if abs(value) > 1e-7:
                writer.writerow([name, f"{value:.6f}"])

    total_demand = sum(demand.values())
    end_backlog = sum(solution[back_vars[(horizon - 1, p, dc)]] for p in PRODUCTS for dc in DCS)
    weekly_rows, capacity_rows, state_rows, coefficient_rows = [], [], [], []
    for week in range(horizon):
        week_demand = sum(demand[(week, p, dc)] for p in PRODUCTS for dc in DCS)
        arrivals_total = 0.0
        for product in PRODUCTS:
            for dc in DCS:
                delivered = wip.dc_arrivals.get((week, product, dc), 0.0) if wip else 0.0
                for bank in BANKS:
                    key = (bank, product, dc)
                    if key in delivery_leads:
                        release_week = week - delivery_leads[key]
                        if release_week >= 0:
                            delivered += solution[ship_vars[(release_week, bank, product, dc)]]
                arrivals_total += delivered
                state_rows.append({"week": week, "product": product, "dc": dc,
                                   "planned_demand_1000_chips": demand[(week, product, dc)],
                                   "arrivals_1000_chips": float(delivered),
                                   "inventory_1000_chips": float(solution[inv_vars[(week, product, dc)]]),
                                   "backlog_1000_chips": float(solution[back_vars[(week, product, dc)]])})
        weekly_rows.append({
            "week": week, "planned_demand_1000_chips": week_demand,
            "arrivals_1000_chips": float(arrivals_total),
            "inventory_1000_chips": float(sum(solution[inv_vars[(week, p, dc)]] for p in PRODUCTS for dc in DCS)),
            "backlog_1000_chips": float(sum(solution[back_vars[(week, p, dc)]] for p in PRODUCTS for dc in DCS)),
            "wafer_start_lots": float(sum(solution[i] for k, i in wfs_vars.items() if k[0] == week)),
            "at_start_lots": float(sum(solution[i] for k, i in at_vars.items() if k[0] == week)),
        })
        for fe in FES:
            for resource, capacity in wfs_capacity.items():
                wip_load = wip.fe_capacity_used.get((week, fe, resource), 0.0) if wip else 0.0
                load = wip_load + sum(
                    solution[idx] * wfs_data[(family, fe, bank)][0].get(resource, 0)
                    for (t, f, family, bank), idx in wfs_vars.items() if t == week and f == fe
                )
                capacity_rows.append({"week": week, "facility": fe, "resource": resource,
                                      "wip_reserved_minutes": float(wip_load),
                                      "reserved_minutes": float(load), "capacity_minutes": capacity,
                                      "reserved_fraction": float(load / capacity)})
        for bank in BANKS:
            facility = "BE1" if bank == "DB1" else "BE2"
            for resource, capacity in at_capacity.items():
                source_vars = batch_vars if resource == "BurnIn" else at_vars
                wip_load = wip.be_capacity_used.get((week, facility, resource), 0.0) if wip else 0.0
                load = wip_load + sum(
                    solution[idx] * at_data[(bank, p)][0].get(resource, 0)
                    for (t, b, p), idx in source_vars.items() if t == week and b == bank
                )
                capacity_rows.append({"week": week, "facility": facility, "resource": resource,
                                      "wip_reserved_minutes": float(wip_load),
                                      "reserved_minutes": float(load), "capacity_minutes": capacity,
                                      "reserved_fraction": float(load / capacity)})
    for (family, fe, bank), (workload, lead) in wfs_data.items():
        for resource, minutes in workload.items():
            coefficient_rows.append({"stage": "WFS", "product_or_family": family, "facility": fe,
                                     "destination": bank, "resource": resource, "minutes": minutes,
                                     "basis": "48-wafer start lot", "lead_weeks": lead})
    for (bank, product), (workload, _lead) in at_data.items():
        for dc in DCS:
            for resource, minutes in workload.items():
                coefficient_rows.append({"stage": "AT", "product_or_family": product,
                                         "facility": "BE1" if bank == "DB1" else "BE2",
                                         "destination": dc, "resource": resource, "minutes": minutes,
                                         "basis": "physical batch" if resource == "BurnIn" else "16,000-chip input lot",
                                         "lead_weeks": delivery_leads[(bank, product, dc)]})
    opening_net = sum(dc_inventory.values())
    cumulative_demand = cumulative_arrivals = 0.0
    conservation_error = 0.0
    for row in weekly_rows:
        cumulative_demand += row["planned_demand_1000_chips"]
        cumulative_arrivals += row["arrivals_1000_chips"]
        error = abs(opening_net + cumulative_arrivals - cumulative_demand
                    - row["inventory_1000_chips"] + row["backlog_1000_chips"])
        conservation_error = max(conservation_error, error)
    if conservation_error > 1e-5:
        raise RuntimeError(f"Independent DC conservation error: {conservation_error}")
    residuals["max_cumulative_dc_conservation_error_1000_chips"] = conservation_error
    for filename, rows in (("weekly_kpis.csv", weekly_rows), ("dc_states.csv", state_rows),
                           ("capacity_reservations.csv", capacity_rows), ("coefficients.csv", coefficient_rows)):
        with (output_dir / filename).open("w", encoding="utf-8", newline="") as stream:
            writer = csv.DictWriter(stream, fieldnames=list(rows[0]))
            writer.writeheader()
            writer.writerows(rows)

    # Hash actual source files used, without copying proprietary/raw datasets.
    sources = [bm / "Products.txt", bm / "ProductRoutes.txt", bm / "ToolGroups_WFS.txt",
               bm / "ToolGroups_AT.txt", bm / "DistanceMatrix.txt", bm / "FF_AT.txt", bm / "FF_WFS.txt",
               *(family_route_file(bm, f) for f in FAMILIES),
               *(bm / f"Route_AT_{p}.txt" for p in PRODUCTS), scenario / "Inventory.txt",
               *(scenario / f"{prefix}{suffix}.txt" for prefix in ("order", "forecast") for suffix in ("", "_1", "_2", "_3"))]
    if wip is not None:
        sources.append(scenario / "WIPlots_BM.txt")
    source_hashes = {str(path): hashlib.sha256(path.read_bytes()).hexdigest()
                     for path in sources}
    (output_dir / "input_manifest.json").write_text(json.dumps(source_hashes, indent=2), encoding="utf-8")
    initial_wip_summary = (
        {
            **wip.summary,
            "wip_fe_capacity_overflow_minutes": float(wip_fe_overflow_minutes),
            "wip_be_capacity_overflow_minutes": float(wip_be_overflow_minutes),
        }
        if wip is not None
        else "excluded; existing wafer and A/T WIP is not loaded"
    )
    summary = {
        "model_version": "0.3-wip-warm-start" if include_wip else "0.2-batch-and-inventory-correction",
        "scipy_version": scipy.__version__,
        "numpy_version": np.__version__,
        "scenario": str(scenario),
        "solver_status": int(result.status),
        "solver_message": str(result.message),
        "objective_value": float(result.fun),
        "mip_gap": getattr(result, "mip_gap", None),
        "planning_horizon_weeks": horizon,
        "demand_basis": "first rolling epoch: firm orders + supply reservations",
        "total_planned_demand_1000_chips": float(total_demand),
        "ending_backlog_1000_chips": float(end_backlog),
        "ending_backlog_fraction": float(end_backlog / total_demand) if total_demand else 0.0,
        "backlog_area_1000_chip_weeks": sum(r["backlog_1000_chips"] for r in weekly_rows),
        "initial_dc_net_inventory_1000_chips": sum(dc_inventory.values()),
        "initial_shared_die_DB2_1000_chips": db_inventory[("p_3_4", "DB2")],
        "initial_wip": initial_wip_summary,
        "demand_evaluation": "in-sample first-epoch plan; not realized OTD or a rolling simulation",
        "capacity_accounting": "entire route workload reserved in the release week",
        "batch_accounting": "integer same-product BurnIn batches pooled within each release week",
        "residuals": residuals,
        "capacity_availability_fraction": capacity_availability,
        "flow_factor_utilization": flow_factor_utilization,
        "demand_reconciliation": demand_check,
        "model_scope": "FE1/FE2, DB1/DB2, BE1/BE2; no outsourced capacity",
        "time_limit_seconds": time_limit,
        "elapsed_seconds": time.perf_counter() - started,
    }
    (output_dir / "summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    return summary


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--testbed-root", type=Path, default=Path("TestBed") / "TestBed",
                        help="directory containing BM/ and Demand/")
    parser.add_argument(
        "--scenario", type=Path,
        default=Path("TestBed/TestBed/Demand/Demand_18/70_BN_util/CV_01/negativeCorrelated"),
        help="Demand_18 scenario folder with order, forecast, and Inventory files",
    )
    parser.add_argument("--output-dir", type=Path, default=Path("outputs/mvp"))
    parser.add_argument("--capacity-availability", type=float, default=1.0,
                        help="fraction of calendar tool hours available (default: 1.0; breakdowns excluded)")
    parser.add_argument("--flow-factor-utilization", type=float, default=None,
                        help="delay flow-factor utilization; inferred from 70/90_BN_util unless overridden")
    parser.add_argument("--time-limit", type=float, default=120.0)
    parser.add_argument("--include-wip", action="store_true",
                        help="load WIPlots_BM.txt as exogenous pipeline arrivals and pre-committed capacity")
    args = parser.parse_args()
    summary = solve_mvp(args.testbed_root, args.scenario, args.output_dir,
                        args.capacity_availability, args.flow_factor_utilization,
                        args.time_limit, include_wip=args.include_wip)
    print(json.dumps(summary, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
