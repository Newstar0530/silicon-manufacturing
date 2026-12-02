# Fabless Semiconductor Capacity Planning

An operations research project on rolling-horizon capacity allocation across a fabless semiconductor supply chain under evolving demand forecasts.

## Research question

How should a fabless semiconductor planner allocate capacity across front-end manufacturing, die banks, assembly and test, and distribution when supply reservations and firm orders change over time?

The initial study will use the public Ewen et al. semiconductor supply-chain testbed. Qualification gates and test-equipment ramp-up will be added as clearly identified scenario extensions because the benchmark does not provide their operational parameters.

## Project status

This repository contains the research scope, a data dictionary, a data-audit utility, and the first deterministic weekly capacity-allocation MVP. Stochastic planning, qualification gates, and equipment ramp-up experiments are not implemented yet.

## Repository contents

- `docs/data_dictionary.md` maps benchmark files to model inputs and records units and data limitations.
- `docs/research_design.md` defines the proposed research questions, model boundary, baselines, and evaluation metrics.
- `docs/mvp_model.md` documents the current model, assumptions, and limitations.
- `docs/mvp_validation.md` records source-backed corrections, regression checks, and initial runs.
- `src/data_audit.py` inventories the local TestBed files without modifying them.
- `src/mvp_model.py` builds and solves the first 18-week mixed-integer capacity plan.
- `tests/test_mvp_model.py` checks batching, shared-die inventory, and weekly conservation against hand calculations.

## Data access

Download the TestBed and its documentation from the [FernUni Hagen simulation downloads page](https://p2schedgen.fernuni-hagen.de/downloads/simulation). The benchmark files are not included in this repository. Check the source's terms and citation requirements before redistributing any dataset.

For the audit utility, place the extracted data so that the TestBed directory contains `BM/` and `Demand/`, then run:

```bash
python src/data_audit.py --testbed-root path/to/TestBed
```

For the local Windows layout used during development:

```powershell
python src/data_audit.py --testbed-root TestBed/TestBed
```

The audit utility uses only the Python standard library. The MVP uses SciPy's mixed-integer solver; install its dependencies from `requirements.txt`.

## Deterministic MVP

Install the requirements and run the first planning case from the project root:

```bash
python -m pip install -r requirements.txt
python src/mvp_model.py
```

The model uses the first 18-week rolling block of firm orders plus supply reservations, in-house FE/BE capacity, die-bank inventory, and DC-specific demand. It includes integer same-product BurnIn batches using the published 4,000-36,000-chip batch limits and reads the p3/p4 common-die stock from p3 in both banks. Calendar capacity availability and delay flow-factor utilization are separate inputs.

Outputs include `plan.csv`, `summary.json`, weekly demand/backlog, capacity reservations, workload coefficients, and source-file hashes in `outputs/mvp/`. The `ship` variables represent allocations at A/T release; delivery occurs after the combined process and transportation lead time. See `docs/mvp_model.md` and `docs/mvp_validation.md` before interpreting these model outputs.

```bash
python -m unittest discover -s tests -v
```

## Modeling principles

1. Keep benchmark-provided values separate from researcher-defined scenario parameters.
2. At each planning epoch, expose only forecasts and orders available at that time.
3. Check unit conversions and parent-die balance before comparing policies.
4. Report simulated results as benchmark-based experiments, not as measured Google or fab performance.

## Current limitations

The benchmark provides network structure, demand evolution, process data, and some in-house tool capacities. It does not provide explicit qualification gates, test-tool procurement costs or delivery lead times, or capacity limits for every outsourced node. Those parameters require documented assumptions and sensitivity analysis. The current MVP omits initial WIP, breakdowns, setups, secondary resources, and outsourcing. It reserves entire route workloads at release and pools same-product BurnIn batches within a week; it does not produce an operation-level schedule. Reported backlog is an in-sample planning quantity, not realized on-time delivery.

No software license has been selected for this research code yet.
