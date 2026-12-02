# Deterministic MVP model

## Purpose

The first executable model turns the first rolling planning epoch in a TestBed
`Demand_18` case into an 18-week mixed-integer capacity-allocation plan. It
plans against firm orders plus supply reservations, then reports demand
reconciliation and ending backlog. This is a deterministic planning baseline;
it is not yet a multi-stage stochastic model or a rolling re-optimization
experiment.

## Run

Install the solver dependency and run from the project root:

```bash
python -m pip install -r requirements.txt
python src/mvp_model.py
```

The defaults use `TestBed/TestBed` and
`TestBed/TestBed/Demand/Demand_18/70_BN_util/CV_01/negativeCorrelated`.
Override inputs and output location as needed:

```bash
python src/mvp_model.py \
  --testbed-root path/to/TestBed \
  --scenario path/to/Demand_18/90_BN_util/CV_025/positiveCorrelated \
  --capacity-availability 1.0 \
  --flow-factor-utilization 0.90 \
  --output-dir outputs/positive-90
```

SciPy's `milp` interface uses HiGHS. Outputs in the chosen directory are:

| File | Meaning |
|---|---|
| `plan.csv` | Nonzero decisions; `ship[t,...]` is DC allocation at A/T release, not delivery in week t. |
| `summary.json` | Solver status/gap, planning backlog, assumptions, and numerical checks. |
| `weekly_kpis.csv` | Weekly planned demand, model arrivals, inventory, backlog, and starts. |
| `dc_states.csv` | Material balance by product and distribution center. |
| `capacity_reservations.csv` | Route work reserved in each release week, in minutes; not simulated busy-time utilization. |
| `coefficients.csv` | Workload coefficient, denominator, resource, and route lead time. BurnIn uses physical batches; other A/T tools use 16,000-chip lots. |
| `input_manifest.json` | SHA-256 hashes of the local source files actually read. |

The solution is rejected if its constraints, variable bounds, integer decisions,
or an independently reconstructed cumulative DC balance violate tolerance.
See `docs/mvp_validation.md` for the latest run and outstanding modeling limits.

## Included decisions and constraints

- Integer wafer-start lots by week, FE1/FE2, product family, and DB1/DB2.
- Integer A/T lots and physical BurnIn batches by week, die bank, and finished product.
- Finite weekly capacity for the published in-house WFS and A/T tool groups.
- Cumulative die-bank material balance, including the shared p3/p4 parent-die
  family and the starting inventory in `Inventory.txt`.
- A/T output allocation to the three distribution centers and weekly DC
  inventory/backlog balance.
- Process and transportation times are added before rounding their combined
  lead time up to a weekly bucket. Release at the start of week t can supply
  demand from week t+lead, never earlier.

## Assumptions and limits

1. The default assumes all listed calendar tool hours are available
   (`--capacity-availability 1.0`). This is an upper bound because shifts,
   scheduled maintenance, and breakdowns are not modeled. A separate
   `--flow-factor-utilization` parameter interpolates the benchmark delay flow
   factor; it does not scale tool capacity. If omitted it is inferred from the
   scenario's `70_BN_util` or `90_BN_util` folder; other paths require a value.
2. The model uses the listed tool counts as available around the clock. It does
   not model shifts, scheduled maintenance, breakdowns, setups, secondary
   resources, or queueing.
3. Delay-step processing times are adjusted with the benchmark `FF_WFS.txt`
   and `FF_AT.txt` tables, using linear interpolation at the selected
   flow-factor utilization. Lead times still omit queueing, breakdowns, and variability,
   so they are nominal approximations. Tool-capacity workloads include only
   finite-capacity tool groups.
4. A/T input uses integer 16,000-chip lots. Per-chip work is multiplied by
   16,000. For BurnIn, integer batch count b and A/T lot count x satisfy
   `4000*b <= 16000*x <= 36000*b`, using ToolGroups_AT.txt's published limits.
   Tool load is `b * batch_duration`; batch duration contributes once to a
   lot's nominal route lead time. Same-product lots may pool within a release
   week. The 3,000-chip split-lot field does not set tool batch capacity.
   Split-lot indivisibility, waiting to fill a batch, and operation-level
   synchronization remain unmodeled, making this a weekly aggregate approximation.
5. Every shipment uses the in-house route associated with its die bank
   (DB1→BE1, DB2→BE2). SIFO foundries and subcontractors are excluded because
   the benchmark gives them processing durations but no capacity limits.
6. Demand is first-epoch firm orders plus supply reservations, using the
   distribution-center-specific files. The script records the difference
   between their sum and the aggregate files; it does not silently replace DC
   values with the aggregate series.
7. There are no benchmark costs for inventory, backorders, or production.
   Objective weights prioritize backlog reduction and use small inventory and
   production tie-breakers. They are planning weights, not monetary costs.
8. Qualification gates, test-equipment purchase/ramp-up, scenario trees, and
   out-of-sample evaluation are not implemented yet.
9. Both banks' p3/p4 common-die stock is read from the `p_3` inventory row.
   Source documentation (PDF p. 8, printed p. 7) states that no separate p4
   stock is listed at DB level. A nonzero p4 DB row fails validation.
10. Existing initial WIP is omitted. This combines supplied DB/DC inventory
    with an empty production pipeline and produces a startup shortfall. No
    comparison with the benchmark's warm-start simulation is valid yet.
11. Full multi-week route work is reserved in the release week. Resource
    sequences and inter-week occupancy are not scheduled. Reservation
    feasibility does not establish feasibility of a detailed factory schedule.
12. Objective weights are backlog=1 per 1,000-chip week, DC inventory=0.01,
    lot releases=0.001, physical batches=0.0001, and DC allocations=0.0001.
    These are scalar planning weights, not a lexicographic guarantee or money.

Treat the output as a feasibility and data-integration MVP. Before comparing
policies, validate operation-level batching and lead-time approximations against
the source simulator and load initial WIP. Run hand-calculated regressions with:

```bash
python -m unittest discover -s tests -v
```
