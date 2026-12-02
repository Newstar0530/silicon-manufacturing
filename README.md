# Fabless Semiconductor Capacity Planning

An operations research & decision-support project on rolling-horizon capacity allocation across a fabless semiconductor supply chain under evolving demand forecasts, grounded in the public Ewen et al. Semiconductor Supply-Chain TestBed (`Demand_18`).

## Research Questions

1. **RQ1 (Benchmark-Grounded Core):** How does rolling-horizon MILP capacity allocation using evolving supply reservations and firm orders compare against a tuned rolling-rule baseline on volume-weighted on-time delivery (OTD), backlog area, inventory, and bottleneck utilization?
2. **RQ2 (Synthetic Extension):** Under what qualification delays, tool delivery lead times, and amortized equipment costs does early back-end/test equipment expansion improve service enough to justify its assumed cost?

> **Simulation Boundary Disclaimer:** All benchmark inputs are kept strictly separate from researcher-defined scenario parameters (`configs/base_scenario.yaml`, `configs/rq2_extensions.yaml`). All reported numbers are simulated benchmark experiments on the Ewen et al. TestBed and must **not** be interpreted as measured Google, foundry, or OSAT performance.

## Quickstart (3-Line Reproduction)

Download and extract the TestBed from the [FernUni Hagen simulation downloads page](https://p2schedgen.fernuni-hagen.de/downloads/simulation) into `TestBed/TestBed/` (containing `BM/` and `Demand/`), then run:

```bash
python -m pip install -r requirements.txt
python -m unittest discover -s tests -v
python src/run_rq1_benchmark.py --sim-weeks 16 --milp-time-limit 5
```

Additional workflows:

```bash
# 1. Warm-start 18-week deterministic MILP (with WIPlots_BM.txt)
python src/mvp_model.py --include-wip --output-dir outputs/mvp_wip_70 --time-limit 30

# 2. Module 2 bottleneck diagnostics, heatmap, and Proxy MHI/PHI
python src/analytics.py --run-dir outputs/mvp_wip_70 --out-dir outputs/analytics/wip_70

# 3. RQ2 qualification gate & tool ramp-up 36-point sensitivity Regime Map
python src/sensitivity_runner.py

# 4. Interactive Streamlit + Plotly Decision Support Dashboard
streamlit run app/dashboard.py
```

## Key Verified Results

### 1. Warm-Start WIP Impact (`src/wip_loader.py` + `src/mvp_model.py --include-wip`)
Loading `WIPlots_BM.txt` under the published `2015-06-08 09:00:00` restart semantics (without using `DUE DATE`) eliminates the artificial Week-0 startup shortfall with `0.0` conservation residual and `0.0` WIP capacity overflow:

| 18-Week Epoch-0 Plan (In-House New Starts) | 70% Cold | 70% Warm | 90% Cold | 90% Warm |
|---|---:|---:|---:|---:|
| Ending Backlog (1,000 chips) | 48,930 | **24,557** | 87,993 | **49,095** |
| Ending Backlog / Planned Demand | 23.51% | **11.80%** | 34.96% | **19.51%** |
| Backlog Area (1,000-chip weeks) | 502,425 | **180,967** (-64.0%) | 913,090 | **400,658** (-56.1%) |

### 2. RQ1 Rolling-Horizon Policy Benchmark (`src/run_rq1_benchmark.py`, 16 Weeks, Warm-Start WIP)
Strict causal information isolation (zero look-ahead bias verified by unit tests) and exact DC conservation (`< 1e-12` error):

| `Demand_18` Scenario | Policy | Volume-Weighted OTD | Backlog Area (1k-chip wks) | Ending Backlog | Solve Time |
|---|---|---:|---:|---:|---:|
| `70_BN_util / CV_01 / negativeCorrelated` | Tuned Rule Baseline (`1.0w`) | 45.4% | 190,654 | 29,357 | 0.1s |
| `70_BN_util / CV_01 / negativeCorrelated` | **Rolling-MILP** | **78.0%** (+32.6 pp) | **130,226** (-31.7%) | **20,352** | 10.9s |
| `70_BN_util / CV_025 / positiveCorrelated` | Tuned Rule Baseline (`1.0w`) | 40.4% | 237,059 | 25,236 | 0.1s |
| `70_BN_util / CV_025 / positiveCorrelated` | **Rolling-MILP** | **74.5%** (+34.1 pp) | **168,319** (-29.0%) | **18,220** | 11.8s |
| `90_BN_util / CV_01 / negativeCorrelated` | Tuned Rule Baseline (`3.0w`) | 39.2% | 397,820 | 57,254 | 0.1s |
| `90_BN_util / CV_01 / negativeCorrelated` | **Rolling-MILP** | **72.8%** (+33.6 pp) | **291,148** (-26.8%) | **41,508** | 6.5s |
| `90_BN_util / CV_025 / uncorrelated` | Tuned Rule Baseline (`2.0w`) | 32.0% | 465,848 | 65,637 | 0.1s |
| `90_BN_util / CV_025 / uncorrelated` | **Rolling-MILP** | **68.8%** (+36.8 pp) | **327,419** (-29.7%) | **46,644** | 10.3s |

### 3. Bottleneck Diagnostics & RQ2 Regime Map (`src/analytics.py`, `src/sensitivity_runner.py`)
- **Primary Bottleneck:** `BE1/BE2 WireBonding` (~88.6–88.8% average reserved utilization, peaking at 100%).
- **RQ2 Regime Finding (90% Util, 36-point grid):** Over an 18-week planning window, early back-end/tester expansion is only net cost-positive in the fast-ramp, low-cost corner (`delivery_lead = 4w`, `qual_delay = 0w`, `tool_cost = 2,000`: orders 8 tools, reducing backlog area by 4.65% with +2,629 net synthetic savings). Once qualification delay pushes total ramp time to `>= 6w` or amortized tool cost rises to `>= 5,000`, upstream die-bank supply limits make adding BE tools alone uneconomical.

## Repository Contents

- `configs/base_scenario.yaml` — Benchmark/derived/assumed parameters and Proxy MHI/PHI thresholds.
- `configs/rq2_extensions.yaml` — Isolated researcher-defined parameters for RQ2 qualification gates, tool ramp-up, and outsourcing caps.
- `src/data_audit.py` — Read-only inventory utility for local TestBed files.
- `src/testbed_loader.py` — Shared TestBed network and rolling-horizon demand loader.
- `src/wip_loader.py` — `WIPlots_BM.txt` parser implementing published restart semantics (verified across all 24 `Demand_18` scenarios).
- `src/mvp_model.py` — Deterministic 18-week MILP (SciPy/HiGHS) with `--include-wip` warm-start support.
- `src/rolling_engine.py` — Strictly causal rolling-horizon execution engine & `RollingMilpPolicy`.
- `src/baseline_policy.py` — Urgency-prioritized `TunedRollingRulePolicy` and training-window tuner.
- `src/run_rq1_benchmark.py` — Multi-scenario RQ1 benchmark runner.
- `src/analytics.py` — Module 2 bottleneck ranking, heatmaps, supply-demand gap charts, and Proxy MHI/PHI.
- `src/rq2_model.py` & `src/sensitivity_runner.py` — RQ2 qualification gate, tool procurement MILP, and 36-point Regime Map generator.
- `app/dashboard.py` — Interactive Streamlit + Plotly decision-support dashboard.
- `tests/` — 13 unit and regression tests (`test_mvp_model.py`, `test_wip_loader.py`, `test_rolling_engine.py`, `test_rq2_model.py`).
- `docs/` — Research design, data dictionary, MVP model specification, and validation checkpoint.
