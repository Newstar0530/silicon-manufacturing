# TestBed Data Dictionary

This document records the local inspection of the Ewen et al. semiconductor supply-chain testbed. It separates benchmark inputs from parameters that the research project must supply.

## Supply-chain structure

The benchmark represents the following flow:

`WF/S or outsourced silicon foundry -> die bank -> assembly/test or subcontractor -> distribution center`

The local `BM/` directory contains the bottleneck-model inputs. The network includes front-end facilities `FE1` and `FE2`, silicon-foundry nodes `SIFO1` and `SIFO2`, die banks `DB1` and `DB2`, back-end facilities `BE1` and `BE2`, subcontractors `SUBCON1` and `SUBCON2`, and distribution centers `DC1` to `DC3`.

## File-to-model mapping

| File(s) | Model input | Notes |
|---|---|---|
| `Facilities.txt` | Supply-chain nodes and node types | Identifies facilities and their roles. |
| `ProductRoutes.txt` | Feasible product-to-facility routes | Route options differ by product and die bank. |
| `DistanceMatrix.txt` | Transportation lead times | Entries are in days. Convert to the model's weekly time scale explicitly. |
| `Products.txt` | Lot sizes and wafer-to-chip conversion | Front-end lot size is 48 wafers; back-end lot size is 16,000 chips for the listed products; the documented wafer-to-chip yield factor is 1,000 chips per wafer. Validate the intended interpretation before using it as a yield. |
| `Route_WFS_*.txt`, `Route_AT_*.txt` | Process steps, resources, and processing times | Processing-time units and whether time is per lot, batch, wafer, or chip vary by row. Normalize before deriving capacity consumption. |
| `ToolGroups_WFS.txt`, `ToolGroups_AT.txt` | In-house tool-group counts and parallel capacity | Use resource-level constraints for actual bottleneck tools. `Delay` is an unlimited-capacity delay entry, not a machine pool. |
| `FF_WFS.txt`, `FF_AT.txt` | Load-dependent flow-factor reference values | These adjust delay-time assumptions with bottleneck utilization; do not treat them as physical capacity. |
| `Duration_SiliconFoundry.txt`, `Duration_Subcontractor.txt` | Outsourced processing lead times | Provide duration per lot, but not explicit capacity limits. External capacity caps therefore need scenario assumptions. |
| `Breakdowns_*.txt` | Equipment downtime distributions | Relevant to a simulation extension; not necessary for the first deterministic weekly MILP. |
| `SetupMatrix_AT.txt`, `SecondaryResources_AT.txt` | Back-end setup and secondary-resource requirements | Can be omitted from an aggregate MVP only if the simplification is stated. |
| `Demand/Demand_18/.../forecast*.txt` | Supply reservations / forecast information | The benchmark documentation identifies `forecast` as supply reservations. Each four-line block corresponds to products `p_1`–`p_4`; each row contains an 18-week horizon. DC-specific files use a `_i` suffix. |
| `Demand/Demand_18/.../order*.txt` | Firm orders | Same rolling-block and product ordering structure as the forecast files. |
| `Demand/Demand_18/.../finalDemand*.txt` | Realized final demand | Rows are weeks and columns are the four products. The documented quantity unit is 1,000 chips. `_i` files are distribution-center-specific; the unsuffixed file is total demand. |
| `Inventory.txt` | Initial inventory/backlog | Die-bank inventory is in wafers; distribution-center inventory is in 1,000 chips. Negative values represent backlog. |
| `WIPlots_*.txt`, `WIP_ct.txt`, `WIP_util.txt` | Initial WIP and operating-state information | Useful for a simulation/warm-start extension. Avoid silently translating WIP into exact future arrivals. |
| `Result_*.txt` | Published simulation outcomes | Useful for benchmark sanity checks, not as decision-model input. |

## Scenario dimensions

The demand folder hierarchy varies planning horizon (`Demand_18` or `Demand_9`), target bottleneck utilization (70% or 90%), coefficient of variation (0.1 or 0.25), and demand correlation pattern. `Demand_9` is supplementary and does not include WIP or simulation-result files, so the initial experiments should use `Demand_18`.

The demand files provide structured test cases, not a ready-made stochastic scenario tree with probabilities. A stochastic model must document how it forms training scenarios, assigns probabilities, and creates independent out-of-sample trajectories.

## Product and unit cautions

- `p_3` and `p_4` share parent dies in the front end and are packaged differently in the back end. Their wafer starts and die-bank balance must not be double-counted.
- Demand and distribution-center inventory are in 1,000 chips, while die-bank inventory is in wafers. Use explicit conversion constraints.
- Process-time entries mix units and bases. A capacity coefficient should be derived only after normalizing both.
- `SIFO*` and `SUBCON*` have processing durations but no explicit capacity limit in the supplied tables.

## Researcher-defined parameters

### Confirmed corrections for the deterministic MVP

- `Demand_WIP_Simulation_Results.pdf`, PDF page 8 / printed page 7,
  explicitly stores p3/p4 common dies under p3 at both DB1 and DB2. At DB2,
  the initial 8,464 wafers of p3 in the default case supply p4 packaging;
  p4's zero DB row does not imply zero p4-compatible dies.
- `ToolGroups_AT.txt` gives BurnIn a minimum 4,000 and maximum 36,000 chips
  per physical batch, grouped by product and processing step. The 3,000 in
  `Split into Lots with # Chips` is a split-lot size in the route, not a
  physical tool batch capacity. Weekly pooling of same-product lots is an
  explicit model approximation; the benchmark does not establish that every
  such pool can be synchronized into a detailed schedule.
- One DB wafer yields 1,000 chips, so one wafer equals one internal
  1,000-chip quantity unit. A 48-wafer start contributes 48 such units;
  a 16,000-chip A/T lot consumes 16. The script checks these source fields.
- The scenario's 70/90% bottleneck label selects a delay flow factor. It
  does not specify available calendar hours. Availability is a separate input.

### Parameters still requiring explicit scenarios

The following are not directly specified by the benchmark and must be kept in a separate configuration file with source, rationale, units, and tested range:

- Qualification batch size, qualification duration, delay distribution, and release rule.
- Test-equipment procurement trigger, delivery lead time, added capacity, and cost.
- Capacity limits for outsourced foundries and subcontractors.
- Any shortage, reservation, inventory, or procurement costs not available in the benchmark inputs.

