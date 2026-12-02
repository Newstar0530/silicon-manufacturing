# MVP validation checkpoint - 2026-12-02

## Scope and corrected interpretation

The current model solves one 18-week deterministic plan using the first
firm-order and supply-reservation block. It uses in-house capacity and supplied
DB/DC inventory, but omits initial production WIP and outsourced facilities.
The previous prototype's 87.7% ending-backlog figure is superseded and must not
be cited as evidence of a real capacity shortfall.

| Correction | Source | Current implementation |
|---|---|---|
| Common p3/p4 inventory at DB2 is recorded as p3, not p4 | Local `Demand_WIP_Simulation_Results.pdf`, PDF p. 8 / printed p. 7, section 3.3 | Read p3 for the common family in both banks; count each bank's stock once. |
| A 3,000-chip split lot is not a BurnIn physical batch | Local `BM/ToolGroups_AT.txt` and `BM/Route_AT_p_*.txt`; fields described in `BM/Readme.txt` | Integer batches with 4,000-36,000 chips, same product within a release week; duration charged per physical batch. |
| Transit must contribute to delivery lead time | Local `BM/DistanceMatrix.txt` | Add process minutes and transit minutes, then ceil to a weekly bucket. |
| Source fields should not silently disagree with hardcoded scope | Local `BM/Products.txt` and `BM/ProductRoutes.txt` | Check lot sizes, wafer conversion, and required FE/DB/BE/DC routes before solving. |

The batch implementation is a weekly aggregate relaxation of detailed
split-lot scheduling. It does not establish that all chips can form those
batches at the same instant, and ignores waiting and split-lot indivisibility.
Workloads for an entire multi-week route are reserved in its release week.
Thus capacity reservations do not measure machine busy time in the simulated
factory. The objective weights were also scaled down for numerical clarity;
the corrected run is not an isolated single-factor ablation of the old model.

## Checks performed

`python -m unittest discover -s tests -v` passes five hand-calculated tests:

1. DB1 and DB2 common-die inventory comes from p3, without duplicating p4 stock.
2. One, two, and three 16,000-chip lots need at least one, one, and two
   physical batches respectively when weekly pooling is allowed.
3. A 24-hour BurnIn operation is 1,440 minutes per physical batch; six
   transport days added before weekly rounding prevent early arrival.
4. With demand 10 per week and no delivery, backlog grows 10, 20, 30; a
   delivery of 40 in week four clears it. Past states are not repeatedly summed.
5. Only epoch-zero order/reservation values form the plan; a synthetic future
   block and finalDemand file cannot change its planning quantities.

Both full benchmark runs below satisfy all constructed constraints, bounds,
and integer restrictions. A separate cumulative DC conservation calculation
reconciles opening stock + arrivals - demand with ending inventory - backlog
for every week. The maximum measured residual is zero in both runs. These
checks establish internal numerical consistency, not simulator equivalence.

## Reproducible runs

Python 3.13.3, SciPy 1.17.0, NumPy 2.3.2; HiGHS via SciPy, relative MIP-gap
target 0.01, time limit 30 seconds, availability fraction 1.0. Flow-factor
utilization is inferred from the scenario label. Quantities below use 1,000 chips.

| First-epoch plan | 70_BN_util / CV_01 / negativeCorrelated | 90_BN_util / CV_025 / uncorrelated |
|---|---:|---:|
| Total planned demand | 208,147 | 251,667 |
| Ending backlog | 48,930 | 87,993 |
| Ending backlog / planned demand | 23.51% | 34.96% |
| Backlog area, 1,000-chip weeks | 502,425 | 913,090 |
| MIP relative gap | 0.9964% | 0.9518% |
| DC sum vs aggregate demand discrepancy | 0 | 0 |
| Maximum numerical/conservation residual | 0 | 0 |

These are solver incumbents within the specified objective-gap tolerance,
not exact proven-optimum backlog ratios. Both the demand variability and
correlation pattern differ between these cases; their difference does not
isolate a causal effect of the 70% versus 90% label.

```bash
python src/mvp_model.py --output-dir outputs/mvp_corrected --time-limit 30
python src/mvp_model.py --scenario TestBed/TestBed/Demand/Demand_18/90_BN_util/CV_025/uncorrelated --output-dir outputs/mvp_90 --time-limit 30
```

Source hashes and solver metadata are stored with each local run. The raw
datasets and detailed derived run outputs remain excluded from git.

## Warm-start WIP validation (Phase 1)

`src/wip_loader.py` loads `WIPlots_BM.txt` under the published restart semantics
(`Demand_WIP_Simulation_Results.pdf`, Section 3.1, simulation start `2015-06-08 09:00:00`):
- In-house `FE1/FE2` and `BE1/BE2` lots re-enter `CUR STEP`, reserving remaining
  finite-capacity tool minutes in their estimated weekly buckets and arriving after
  remaining route plus transit time.
- Outsourced `SIFO1/2` and `SUBCON1/2` lots continue from `REMAINING PROC SEC` plus
  transit time without inventing new outsourced capacity.
- `Transportation` lots use `STEP START` relative to `2015-06-08 09:00:00` (supporting
  both US `M/D/YY` and German `DD.MM.YYYY` date formats found across `Demand_18`).
- `DUE DATE` is never used to infer completion times.
- Verified across all 24 `Demand_18` `WIPlots_BM.txt` files; the known FM-to-BM export
  quirk leaving the final FM step unmapped (`211` for `p_1`/`p_3` -> BM step `28`;
  `245` for `p_2` -> BM step `39`) is explicitly remapped and counted in `summary.json`.

| First-epoch plan (in-house new starts only) | 70% Cold | 70% Warm (`--include-wip`) | 90% Cold | 90% Warm (`--include-wip`) |
|---|---:|---:|---:|---:|
| Ending backlog (1,000 chips) | 48,930 | 24,557 | 87,993 | 49,095 |
| Ending backlog / planned demand | 23.51% | 11.80% | 34.96% | 19.51% |
| Backlog area (1,000-chip weeks) | 502,425 | 180,967 | 913,090 | 400,658 |
| WIP FE / BE capacity overflow (min) | — | 0 / 0 | — | 0 / 0 |
| Max conservation residual | 0 | 3.6e-12 | 0 | 0 |

Remaining ending backlog under warm-start reflects the in-house-only new-start scope
(in the benchmark's WIP snapshot, `SIFO1/2` and `SUBCON1/2` carry >65% of pipeline lots).

## What remains before policy evaluation

1. Reconstruct initial WIP with its real lot quantity, current processing
   step, destination, and remaining resource work. Source PDF pp. 6-7
   (printed pp. 5-6) documents restart semantics and the simulation start
   at 2015-06-08 09:00. Do not convert a due date into an assumed completion.
2. Load that WIP as explicit pipeline state and compare a warm-start plan.
   An existing outsourced WIP lot is already in progress; admitting its
   documented arrival does not require inventing new outsourced capacity.
3. Validate split-lot and batch scheduling assumptions and resource occupancy
   across periods against the benchmark simulator.
4. Add rolling re-optimization with only current-epoch information and a
   common realized-demand path, then implement the due-order rule baseline.
5. Add new external-capacity and qualification/equipment scenarios with
   separate assumed parameters after the core is consistent.

First-week supply is currently limited to starting DC stock because the
production pipeline is empty. This startup artifact and the in-house-only
scope remain major reasons not to interpret the planning backlog as OTD,
Google operating performance, or benchmark-replication accuracy.
