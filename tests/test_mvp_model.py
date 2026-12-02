"""Hand-calculated regressions for quantities and inter-period conservation."""

import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from mvp_model import (LinearMILP, add_batch_link, at_workload_and_lead,
                       dc_balance_terms, initial_inventory, read_first_epoch_demand)


class MVPRegressions(unittest.TestCase):
    def test_db2_p4_uses_p3_shared_inventory(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            (path / "Inventory.txt").write_text(
                "\tDB1\tDB2\tDC1\tDC2\tDC3\n"
                "p_1\t48\t96\t1\t2\t3\n"
                "p_2\t48\t48\t1\t2\t3\n"
                "p_3\t8496\t8464\t1\t2\t3\n"
                "p_4\t0\t0\t-4\t2\t3\n", encoding="utf-8")
            db, dc = initial_inventory(path)
            self.assertEqual(db[("p_3_4", "DB2")], 8464)
            self.assertEqual(db[("p_3_4", "DB1")], 8496)
            self.assertEqual(len(db), 6)  # common dies stored only once per bank
            self.assertEqual(dc[("p_4", "DC1")], -4)

    def test_physical_burnin_batch_size_is_not_split_lot_size(self):
        for lots, expected in ((1, 1), (2, 1), (3, 2)):
            with self.subTest(lots=lots):
                model = LinearMILP()
                x = model.var("lots", integer=True, lower=lots, upper=lots)
                b = model.var("physical_batches", integer=True, cost=1)
                add_batch_link(model, x, b, minimum=4, maximum=36)
                solution = model.solve(10)
                self.assertEqual(solution.status, 0)
                self.assertAlmostEqual(solution.x[b], expected)

    def test_burnin_duration_counts_one_operation_per_physical_batch(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            (path / "FF_AT.txt").write_text(
                "Bottleneck Utilization\tFF p_1\n0.7\t1\n", encoding="utf-8")
            (path / "Route_AT_p_1.txt").write_text(
                "Tool Group\tProcessing Time\tProcessing Time Units\tProcessing Time Per\tSplit into Lots with # Chips\n"
                "BurnIn\t24\thours\tper_batch\t3000\n"
                "WireBonding\t4.74\tseconds\tper_chip\t\n", encoding="utf-8")
            workload, lead = at_workload_and_lead(path, "p_1", .7)
            self.assertEqual(workload["BurnIn"], 1440)
            self.assertEqual(workload["WireBonding"], 1264)
            self.assertEqual(lead, 1)
            # Adding six transport days to ~1.88 process days must take 2 weeks.
            self.assertEqual(at_workload_and_lead(path, "p_1", .7, 6)[1], 2)

    def test_backlog_accumulates_linearly_and_arrival_clears_it(self):
        model = LinearMILP()
        state = []
        previous_i = previous_b = None
        for week in range(4):
            inv = model.var(f"inv{week}", cost=.01)
            back = model.var(f"back{week}", cost=1)
            arrival = model.var(f"arrival{week}", lower=40 if week == 3 else 0,
                                upper=40 if week == 3 else 0)
            row = dc_balance_terms(inv, back, previous_i, previous_b, [arrival])
            model.constraint(row, lower=-10, upper=-10)
            state.append((inv, back))
            previous_i, previous_b = inv, back
        result = model.solve(10)
        self.assertEqual(result.status, 0)
        self.assertEqual([round(result.x[b]) for _, b in state], [10, 20, 30, 0])
        self.assertTrue(all(v < 1e-8 for v in model.residuals(result.x).values()))

    def test_epoch_zero_uses_only_first_block_and_never_final_demand(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            def blocks(first, future):
                return "\n\n".join("\n".join("\t".join([str(x)] * 18) for _ in range(4))
                                    for x in (first, future)) + "\n"
            for prefix in ("order", "forecast"):
                for suffix in ("_1", "_2", "_3"):
                    (path / f"{prefix}{suffix}.txt").write_text(blocks(1, 999), encoding="utf-8")
                (path / f"{prefix}.txt").write_text(blocks(3, 2997), encoding="utf-8")
            (path / "finalDemand.txt").write_text("not an input to planning", encoding="utf-8")
            demand, check = read_first_epoch_demand(path, 18)
            self.assertEqual(sum(demand.values()), 4 * 3 * 18 * 2)
            self.assertEqual(check["max_dc_sum_difference_1000_chips"], 0)


if __name__ == "__main__":
    unittest.main()
