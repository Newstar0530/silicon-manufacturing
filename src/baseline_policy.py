"""Tuned rolling-rule baseline policy for fair comparison against Rolling MILP."""

from __future__ import annotations

import math
import time

from mvp_model import AT_LOT_UNITS, BANKS, DCS, FAMILIES, FES, WAFER_LOT_UNITS
from rolling_engine import EpochSnapshot, WeekDecision, run_rolling_simulation
from testbed_loader import BANK_PRODUCTS, ScenarioData, TestBedNetwork


class TunedRollingRulePolicy:
    """Urgency-prioritized base-stock / order-up-to rolling heuristic.

    At each epoch:
    1. A/T allocation: prioritizes (bank, product) pairs by projected net DC
       deficit over [0 .. delivery_lead + safety_weeks], allocating integer
       16,000-chip lots subject to DB inventory and BE1/BE2 tool capacities
       (including physical BurnIn batch constraints).
    2. WF/S allocation: prioritizes (family, bank) pairs by projected DB
       shortfall over [0 .. wfs_lead + safety_weeks], allocating integer
       48-wafer lots across FE1/FE2 subject to FE tool capacities.
    """

    def __init__(self, safety_weeks: float = 1.0, name: str | None = None) -> None:
        self.safety_weeks = safety_weeks
        self.name = name or f"Rule-Baseline(safety={safety_weeks:.1f}w)"

    def decide(self, network: TestBedNetwork, snapshot: EpochSnapshot) -> WeekDecision:
        started = time.perf_counter()
        decision = WeekDecision()
        horizon = snapshot.horizon

        # Remaining tool capacities at week 0
        rem_be = {
            (be, res): max(0.0, cap - snapshot.be_precommitted.get((0, be, res), 0.0))
            for be in ("BE1", "BE2")
            for res, cap in network.at_capacity.items()
        }
        rem_fe = {
            (fe, res): max(0.0, cap - snapshot.fe_precommitted.get((0, fe, res), 0.0))
            for fe in FES
            for res, cap in network.wfs_capacity.items()
        }
        rem_db = dict(snapshot.db_inventory)

        # --- Step 1: Compute DC net deficits and allocate A/T lots ---
        # Track remaining DC deficit by (product, dc) so DB1 and DB2 don't double-cover p_1/p_2.
        dc_deficit: dict[tuple[str, str], float] = {}
        for bank, products in BANK_PRODUCTS:
            for product in products:
                for dc in DCS:
                    if (product, dc) in dc_deficit:
                        continue
                    # Use minimum delivery lead across feasible banks for that product
                    leads = [
                        network.delivery_leads[(b, product, dc)]
                        for b, prods in BANK_PRODUCTS
                        if product in prods
                    ]
                    target_w = min(horizon, int(math.ceil(min(leads) + self.safety_weeks)) + 1)
                    dem = sum(snapshot.epoch_demand[(w, product, dc)] for w in range(target_w))
                    pipe = sum(snapshot.dc_pipeline.get((w, product, dc), 0.0) for w in range(target_w))
                    net_pos = snapshot.dc_net_inventory[(product, dc)] + pipe
                    dc_deficit[(product, dc)] = max(0.0, dem - net_pos)

        # Iteratively allocate 1 A/T lot at a time to the highest-deficit feasible (bank, product)
        at_counts: dict[tuple[str, str], int] = {(b, p): 0 for b, prods in BANK_PRODUCTS for p in prods}
        at_batches: dict[tuple[str, str], int] = {(b, p): 0 for b, prods in BANK_PRODUCTS for p in prods}

        while True:
            best_pair = None
            best_score = 0.0
            for bank, products in BANK_PRODUCTS:
                facility = "BE1" if bank == "DB1" else "BE2"
                for product in products:
                    family = "p_3_4" if product in ("p_3", "p_4") else product
                    if rem_db[(family, bank)] < AT_LOT_UNITS - 1e-9:
                        continue
                    # Check incremental tool capacity (including incremental BurnIn batch if needed)
                    cur_lots = at_counts[(bank, product)]
                    new_lots = cur_lots + 1
                    new_batches = math.ceil((new_lots * AT_LOT_UNITS) / network.batch_max)
                    inc_batches = new_batches - at_batches[(bank, product)]
                    feasible = True
                    for res, mins in network.at_data[(bank, product)][0].items():
                        need = inc_batches * mins if res == "BurnIn" else mins
                        if rem_be[(facility, res)] < need - 1e-9:
                            feasible = False
                            break
                    if not feasible:
                        continue
                    score = sum(dc_deficit[(product, dc)] for dc in DCS)
                    if score > best_score:
                        best_score = score
                        best_pair = (bank, product)

            if best_pair is None or best_score <= 1e-6:
                break

            bank, product = best_pair
            facility = "BE1" if bank == "DB1" else "BE2"
            family = "p_3_4" if product in ("p_3", "p_4") else product
            cur_lots = at_counts[(bank, product)]
            new_lots = cur_lots + 1
            new_batches = math.ceil((new_lots * AT_LOT_UNITS) / network.batch_max)
            inc_batches = new_batches - at_batches[(bank, product)]

            at_counts[(bank, product)] = new_lots
            at_batches[(bank, product)] = new_batches
            rem_db[(family, bank)] -= AT_LOT_UNITS
            for res, mins in network.at_data[(bank, product)][0].items():
                need = inc_batches * mins if res == "BurnIn" else mins
                rem_be[(facility, res)] -= need

            # Allocate this lot's 16k chips to DCs proportionally to current deficit
            total_def = sum(dc_deficit[(product, dc)] for dc in DCS)
            remaining_chips = float(AT_LOT_UNITS)
            if total_def > 1e-9:
                for idx, dc in enumerate(DCS):
                    share = (
                        remaining_chips
                        if idx == len(DCS) - 1
                        else AT_LOT_UNITS * (dc_deficit[(product, dc)] / total_def)
                    )
                    share = min(remaining_chips, max(0.0, share))
                    decision.ship_alloc[(bank, product, dc)] = (
                        decision.ship_alloc.get((bank, product, dc), 0.0) + share
                    )
                    dc_deficit[(product, dc)] = max(0.0, dc_deficit[(product, dc)] - share)
                    remaining_chips -= share
            else:
                decision.ship_alloc[(bank, product, DCS[0])] = (
                    decision.ship_alloc.get((bank, product, DCS[0]), 0.0) + AT_LOT_UNITS
                )

        for (bank, product), lots in at_counts.items():
            if lots > 0:
                decision.at_lots[(bank, product)] = lots
                decision.burnin_batches[(bank, product)] = at_batches[(bank, product)]

        # --- Step 2: Compute DB net deficits and allocate WF/S lots ---
        db_deficit: dict[tuple[str, str], float] = {}
        for bank in BANKS:
            for family in FAMILIES:
                consumers = (family,) if family in ("p_1", "p_2") else (("p_3",) if bank == "DB1" else ("p_4",))
                # Share of demand for p_1/p_2 split 50/50 between DB1 and DB2; p_3 only DB1, p_4 only DB2
                split = 0.5 if family in ("p_1", "p_2") else 1.0
                min_lead = min(network.wfs_data[(family, fe, bank)][1] for fe in FES)
                target_w = min(horizon, int(math.ceil(min_lead + self.safety_weeks)) + 1)
                est_dem = sum(
                    snapshot.epoch_demand[(w, prod, dc)] * split
                    for w in range(target_w)
                    for prod in consumers
                    for dc in DCS
                )
                pipe = sum(snapshot.db_pipeline.get((w, family, bank), 0.0) for w in range(target_w))
                net_db = rem_db[(family, bank)] + pipe
                db_deficit[(family, bank)] = max(0.0, est_dem - net_db)

        while True:
            best_choice = None
            best_score = 0.0
            for family in FAMILIES:
                for bank in BANKS:
                    score = db_deficit[(family, bank)]
                    if score <= best_score:
                        continue
                    # Pick FE with largest slack ratio
                    best_fe = None
                    best_slack = -1.0
                    for fe in FES:
                        workload = network.wfs_data[(family, fe, bank)][0]
                        if all(rem_fe[(fe, r)] >= mins - 1e-9 for r, mins in workload.items()):
                            slack = min(
                                (rem_fe[(fe, r)] - mins) / network.wfs_capacity[r]
                                for r, mins in workload.items()
                            )
                            if slack > best_slack:
                                best_slack = slack
                                best_fe = fe
                    if best_fe is not None:
                        best_score = score
                        best_choice = (best_fe, family, bank)

            if best_choice is None or best_score <= 1e-6:
                break

            fe, family, bank = best_choice
            decision.wfs_lots[(fe, family, bank)] = decision.wfs_lots.get((fe, family, bank), 0) + 1
            for r, mins in network.wfs_data[(family, fe, bank)][0].items():
                rem_fe[(fe, r)] -= mins
            db_deficit[(family, bank)] = max(0.0, db_deficit[(family, bank)] - WAFER_LOT_UNITS)

        decision.solve_seconds = time.perf_counter() - started
        return decision


def tune_rule_policy(
    network: TestBedNetwork,
    scenario: ScenarioData,
    candidates: tuple[float, ...] = (0.0, 1.0, 2.0, 3.0),
    train_weeks: int = 12,
) -> tuple[TunedRollingRulePolicy, list[dict]]:
    """Select the best safety_weeks on a training window by backlog area."""
    trials = []
    best_s = candidates[0]
    best_obj = math.inf
    for s in candidates:
        pol = TunedRollingRulePolicy(safety_weeks=s)
        res = run_rolling_simulation(network, scenario, pol, sim_weeks=train_weeks)
        trials.append(
            {
                "safety_weeks": s,
                "volume_weighted_otd": res["volume_weighted_otd"],
                "backlog_area": res["backlog_area_1000_chip_weeks"],
                "ending_backlog": res["ending_backlog_1000_chips"],
            }
        )
        if res["backlog_area_1000_chip_weeks"] < best_obj:
            best_obj = res["backlog_area_1000_chip_weeks"]
            best_s = s
    return TunedRollingRulePolicy(safety_weeks=best_s), trials
