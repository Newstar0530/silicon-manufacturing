# Research Design

## Working title

**Rolling-Horizon Multi-Stage Capacity Allocation under Demand Evolution in Fabless Semiconductor Supply Chains**

Qualification constraints and test-equipment ramp-up are planned as a separate scenario extension, not as benchmark-observed facts.

## Research questions

### RQ1 �X Benchmark-grounded core

How does rolling-horizon capacity allocation using evolving supply reservations and firm orders affect demand fulfillment, on-time delivery, bottleneck utilization, WIP, and backlog across the TestBed supply chain?

### RQ2 �X Synthetic extension

Under what qualification delays and test-equipment delivery lead times does early capacity/tool triggering improve service performance enough to justify its assumed cost?

## Model boundary

The MVP is a weekly, multi-period deterministic MILP over the TestBed network. It allocates production across feasible facilities and routes, carries inventory through die banks and distribution centers, respects in-house resource capacity and modeled lead times, and tracks unmet demand. The `p_3`/`p_4` shared-parent-die relationship must be represented explicitly.

The first version should use the existing benchmark demand and process data. Qualification gates, incremental test capacity, supplier capacity caps, and costs absent from the source data belong in a separate scenario configuration and should not be mixed into the benchmark data tables.

## Baselines

1. **Expected-value / deterministic planning:** plan against the currently available forecast or its stated mean, then execute under realized demand.
2. **Tuned rolling rule:** prioritize due orders and allocate capacity with a safety buffer; tune the buffer and trigger thresholds on a training set.
3. **Two-stage stochastic MILP (later version):** add only after the MVP and the scenario-generation procedure are stable.

## Evaluation metrics

- Demand fulfillment rate and volume-weighted on-time delivery.
- Backlog and end-of-horizon backlog penalty.
- Bottleneck tool utilization and capacity shortage.
- Die-bank and finished-goods inventory; WIP where the chosen model boundary supports it.
- Total operational cost, with each assumed cost reported separately.
- Solve time and MIP gap.

Use the same realized demand/lead-time trajectories for every policy during simulation comparisons. Separate scenario-generation data from out-of-sample evaluation data to prevent look-ahead bias.

## Assumption discipline

Every model input should be tagged as one of:

- **Benchmark-provided:** directly present in the TestBed files or documentation.
- **Derived:** computed from benchmark fields using a documented unit conversion or formula.
- **Researcher-defined:** absent from the benchmark and introduced as a scenario assumption.

All results are simulated benchmark results. They must not be described as measured Google, foundry, or OSAT operating outcomes.

## Development sequence

1. Complete the data audit and validate units, routes, resource coefficients, and p3/p4 material balance.
2. Build the deterministic weekly MILP and verify it on a small hand-checkable instance.
3. Implement and tune the rolling-rule baseline.
4. Compare both policies on benchmark demand cases.
5. Add qualification and equipment-lead-time scenarios with explicit sensitivity ranges.
6. Add stochastic optimization only if the value of the stochastic solution can be evaluated with a credible, documented scenario design.

