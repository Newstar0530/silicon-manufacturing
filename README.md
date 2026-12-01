# Fabless Semiconductor Capacity Planning

An operations research project on rolling-horizon capacity allocation across a fabless semiconductor supply chain under evolving demand forecasts.

## Research question

How should a fabless semiconductor planner allocate capacity across front-end manufacturing, die banks, assembly and test, and distribution when supply reservations and firm orders change over time?

The initial study will use the public Ewen et al. semiconductor supply-chain testbed. Qualification gates and test-equipment ramp-up will be added as clearly identified scenario extensions because the benchmark does not provide their operational parameters.

## Project status

This repository contains the research scope, a data dictionary, and a small data-audit utility. The optimization model and simulation experiments are not implemented yet.

## Repository contents

- `docs/data_dictionary.md` maps benchmark files to model inputs and records units and data limitations.
- `docs/research_design.md` defines the proposed research questions, model boundary, baselines, and evaluation metrics.
- `src/data_audit.py` inventories the local TestBed files without modifying them.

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

The utility uses only the Python standard library. The optimization stack will be selected when the deterministic MVP model is implemented.

## Modeling principles

1. Keep benchmark-provided values separate from researcher-defined scenario parameters.
2. At each planning epoch, expose only forecasts and orders available at that time.
3. Check unit conversions and parent-die balance before comparing policies.
4. Report simulated results as benchmark-based experiments, not as measured Google or fab performance.

## Current limitations

The benchmark provides network structure, demand evolution, process data, and some in-house tool capacities. It does not provide explicit qualification gates, test-tool procurement costs or delivery lead times, or capacity limits for every outsourced node. Those parameters require documented assumptions and sensitivity analysis.

No software license has been selected for this research code yet.

