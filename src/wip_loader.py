"""Parse TestBed WIPlots_BM.txt into weekly pipeline arrivals and capacity reservations.

Follows the published restart semantics in Demand_WIP_Simulation_Results.pdf
(Section 3.1, pp. 5-7):
- Simulation start timestamp is 2015-06-08 09:00:00.
- In-house FE/BE lots re-enter CUR STEP and traverse remaining route steps plus
  transportation to PLANNED FOR.
- Outsourced SIFO/SUBCON lots continue from REMAINING PROC SEC plus
  transportation to PLANNED FOR.
- Lots with CUR STEP == "Transportation" complete their remaining transit time
  from STEP START relative to the simulation start timestamp.
- DUE DATE is never used to infer completion times.
"""

from __future__ import annotations

import csv
import math
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from mvp_model import (
    AT_LOT_UNITS,
    BANKS,
    DCS,
    FES,
    PRODUCTS,
    WAFER_LOT_UNITS,
    family_route_file,
    flow_factor,
    number,
    read_table,
    unit_minutes,
)

SIM_START = datetime(2015, 6, 8, 9, 0, 0)
MINUTES_PER_WEEK = 7 * 24 * 60

# Known Ewen TestBed FM->BM export quirk across Demand_18: the very last FM step
# (211 for p_1/p_3, 245 for p_2) was left unmapped instead of the final BM Delay step.
FM_FINAL_STEP_FALLBACK: dict[tuple[str, str], int] = {
    ("p_1", "211"): 28,
    ("p_3", "211"): 28,
    ("p_2", "245"): 39,
}

FE_INHOUSE = set(FES)
FE_OUTSOURCED = {"SIFO1", "SIFO2"}
BE_INHOUSE = {"BE1", "BE2"}
BE_OUTSOURCED = {"SUBCON1", "SUBCON2"}


@dataclass(frozen=True)
class WipPipeline:
    """Weekly exogenous arrivals and pre-committed capacity from initial WIP."""

    db_arrivals: dict[tuple[int, str, str], float]
    dc_arrivals: dict[tuple[int, str, str], float]
    fe_capacity_used: dict[tuple[int, str, str], float]
    be_capacity_used: dict[tuple[int, str, str], float]
    summary: dict


def parse_wip_timestamp(raw: str, *, path: Path) -> datetime:
    text = raw.strip()
    for fmt in (
        "%m/%d/%y %H:%M:%S",
        "%m/%d/%Y %H:%M:%S",
        "%d.%m.%Y %H:%M:%S",
        "%d.%m.%y %H:%M:%S",
    ):
        try:
            return datetime.strptime(text, fmt)
        except ValueError:
            continue
    raise ValueError(f"Unsupported WIP timestamp {raw!r} in {path}")


def _product_to_family(product: str) -> str:
    if product in ("p_3", "p_4"):
        return "p_3_4"
    if product in ("p_1", "p_2"):
        return product
    raise ValueError(f"Unsupported product {product!r}")


def _load_wfs_steps(bm: Path, family: str, utilization: float) -> list[tuple[int, str, float]]:
    path = family_route_file(bm, family)
    factor = flow_factor(bm, "WFS", family, utilization)
    steps: list[tuple[int, str, float]] = []
    for row in read_table(path):
        step_num = int(row["Step"].strip())
        resource = row["Tool Group"].strip()
        minutes = number(row["Processing Time (minutes)"], field="Processing Time", path=path)
        if row["Processing Time Per"].strip() != "per_lot":
            raise ValueError(f"Unsupported WF/S Processing Time Per in {path}")
        duration = minutes * factor if resource.lower() == "delay" else minutes
        steps.append((step_num, resource, duration))
    steps.sort(key=lambda item: item[0])
    return steps


def _load_at_steps(bm: Path, product: str, utilization: float) -> list[tuple[int, str, float]]:
    path = bm / f"Route_AT_{product}.txt"
    factor = flow_factor(bm, "AT", product, utilization)
    chips_per_lot = AT_LOT_UNITS * 1000
    steps: list[tuple[int, str, float]] = []
    for row in read_table(path):
        step_str = row["Step"].strip()
        if not step_str.upper().startswith("S"):
            raise ValueError(f"Unexpected A/T step identifier {step_str!r} in {path}")
        step_num = int(step_str[1:])
        resource = row["Tool Group"].strip()
        units = row["Processing Time Units"]
        basis = row["Processing Time Per"].strip().lower()
        processing = number(row["Processing Time"], field="Processing Time", path=path)
        if basis == "per_chip":
            minutes = unit_minutes(processing * chips_per_lot, units)
        elif basis in ("per_batch", "per_lot"):
            minutes = unit_minutes(processing, units)
        else:
            raise ValueError(f"Unsupported A/T Processing Time Per {basis!r} in {path}")
        duration = minutes * factor if resource.lower() == "delay" else minutes
        steps.append((step_num, resource, duration))
    steps.sort(key=lambda item: item[0])
    return steps


def load_initial_wip(
    bm: Path,
    scenario: Path,
    horizon: int,
    flow_factor_utilization: float,
    transit: dict[tuple[str, str], float],
    batch_max_1000_chips: float,
    sim_start: datetime = SIM_START,
    wip_filename: str = "WIPlots_BM.txt",
) -> WipPipeline:
    """Parse scenario WIPlots_BM.txt into weekly arrivals and resource reservations."""
    wip_path = scenario / wip_filename
    if not wip_path.exists():
        raise FileNotFoundError(f"Missing WIP file: {wip_path}")

    wfs_steps = {
        family: _load_wfs_steps(bm, family, flow_factor_utilization)
        for family in ("p_1", "p_2", "p_3_4")
    }
    at_steps = {
        product: _load_at_steps(bm, product, flow_factor_utilization)
        for product in PRODUCTS
    }

    db_arrivals: dict[tuple[int, str, str], float] = defaultdict(float)
    dc_arrivals: dict[tuple[int, str, str], float] = defaultdict(float)
    fe_capacity_used: dict[tuple[int, str, str], float] = defaultdict(float)
    be_capacity_used: dict[tuple[int, str, str], float] = defaultdict(float)
    # Pool WIP BurnIn lots by (week, facility, product) to match MILP batching semantics.
    be_burnin_lots: dict[tuple[int, str, str], tuple[int, float]] = {}

    lots_by_facility: dict[str, int] = defaultdict(int)
    remapped_fm_final_steps = 0
    arrivals_beyond_horizon_lots = 0
    total_lots = 0

    with wip_path.open("r", encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream, delimiter="\t")
        for row in reader:
            product = (row.get("PRODUCT") or "").strip()
            if not product:
                continue
            total_lots += 1
            facility = row["RELEASED AT"].strip()
            destination = row["PLANNED FOR"].strip()
            cur_step = row["CUR STEP"].strip()
            step_start_raw = row["STEP START"].strip()
            rem_sec_raw = (row.get("REMAINING PROC SEC") or "").strip()

            lots_by_facility[facility] += 1
            if (facility, destination) not in transit:
                raise ValueError(f"Missing transit time for WIP route {facility} -> {destination}")
            transit_minutes = transit[(facility, destination)] * 1440.0

            is_fe = facility in FE_INHOUSE or facility in FE_OUTSOURCED
            is_be = facility in BE_INHOUSE or facility in BE_OUTSOURCED
            if not (is_fe or is_be):
                raise ValueError(f"Unsupported WIP facility {facility!r} in {wip_path}")

            if cur_step == "Transportation":
                step_start = parse_wip_timestamp(step_start_raw, path=wip_path)
                elapsed_minutes = max(0.0, (sim_start - step_start).total_seconds() / 60.0)
                remaining_minutes = max(0.0, transit_minutes - elapsed_minutes)
            elif facility in FE_OUTSOURCED or facility in BE_OUTSOURCED:
                if not rem_sec_raw:
                    raise ValueError(
                        f"Expected REMAINING PROC SEC for outsourced lot at {facility} in {wip_path}"
                    )
                proc_minutes = number(rem_sec_raw, field="REMAINING PROC SEC", path=wip_path) / 60.0
                remaining_minutes = max(0.0, proc_minutes) + transit_minutes
            elif facility in FE_INHOUSE:
                family = _product_to_family(product)
                route = wfs_steps[family]
                if (product, cur_step) in FM_FINAL_STEP_FALLBACK:
                    step_num = FM_FINAL_STEP_FALLBACK[(product, cur_step)]
                    remapped_fm_final_steps += 1
                else:
                    step_num = int(cur_step)
                remaining_route = [item for item in route if item[0] >= step_num]
                if not remaining_route:
                    raise ValueError(
                        f"FE WIP step {cur_step!r} out of range for {product} at {facility}"
                    )
                elapsed = 0.0
                for _s, resource, duration in remaining_route:
                    if resource.lower() != "delay":
                        step_week = int(elapsed // MINUTES_PER_WEEK)
                        if 0 <= step_week < horizon:
                            fe_capacity_used[(step_week, facility, resource)] += duration
                    elapsed += duration
                remaining_minutes = elapsed + transit_minutes
            else:  # BE_INHOUSE
                route = at_steps[product]
                step_num = int(cur_step.lstrip("Ss"))
                remaining_route = [item for item in route if item[0] >= step_num]
                if not remaining_route:
                    raise ValueError(
                        f"BE WIP step {cur_step!r} out of range for {product} at {facility}"
                    )
                elapsed = 0.0
                for _s, resource, duration in remaining_route:
                    if resource.lower() != "delay":
                        step_week = int(elapsed // MINUTES_PER_WEEK)
                        if 0 <= step_week < horizon:
                            if resource == "BurnIn":
                                prev_count, _prev_dur = be_burnin_lots.get(
                                    (step_week, facility, product), (0, duration)
                                )
                                be_burnin_lots[(step_week, facility, product)] = (
                                    prev_count + 1,
                                    duration,
                                )
                            else:
                                be_capacity_used[(step_week, facility, resource)] += duration
                    elapsed += duration
                remaining_minutes = elapsed + transit_minutes

            arrival_week = int(remaining_minutes // MINUTES_PER_WEEK)
            if arrival_week >= horizon:
                arrivals_beyond_horizon_lots += 1
                continue

            if is_fe:
                if destination not in BANKS:
                    raise ValueError(f"Expected DB destination for FE WIP, got {destination!r}")
                family = _product_to_family(product)
                db_arrivals[(arrival_week, family, destination)] += WAFER_LOT_UNITS
            else:
                if destination not in DCS:
                    raise ValueError(f"Expected DC destination for BE WIP, got {destination!r}")
                dc_arrivals[(arrival_week, product, destination)] += AT_LOT_UNITS

    for (week, facility, product), (lot_count, batch_duration) in be_burnin_lots.items():
        batches = math.ceil((lot_count * AT_LOT_UNITS) / batch_max_1000_chips)
        be_capacity_used[(week, facility, "BurnIn")] += batches * batch_duration

    summary = {
        "wip_file": str(wip_path),
        "sim_start": sim_start.isoformat(),
        "total_wip_lots": total_lots,
        "lots_by_facility": dict(sorted(lots_by_facility.items())),
        "remapped_fm_final_steps": remapped_fm_final_steps,
        "arrivals_beyond_horizon_lots": arrivals_beyond_horizon_lots,
        "db_arrivals_within_horizon_1000_chips": float(sum(db_arrivals.values())),
        "dc_arrivals_within_horizon_1000_chips": float(sum(dc_arrivals.values())),
        "fe_reserved_minutes_within_horizon": float(sum(fe_capacity_used.values())),
        "be_reserved_minutes_within_horizon": float(sum(be_capacity_used.values())),
    }
    return WipPipeline(
        db_arrivals=dict(db_arrivals),
        dc_arrivals=dict(dc_arrivals),
        fe_capacity_used=dict(fe_capacity_used),
        be_capacity_used=dict(be_capacity_used),
        summary=summary,
    )
