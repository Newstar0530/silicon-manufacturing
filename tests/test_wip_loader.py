"""Hand-calculated regression tests for WIPlots_BM.txt warm-start parsing."""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import mvp_model as mvp
import wip_loader as wl


def _write_minimal_bm(bm: Path) -> None:
    bm.mkdir(parents=True, exist_ok=True)
    (bm / "FF_WFS.txt").write_text(
        "Bottleneck Utilization\tFF p_1\tFF p_2\tFF p_3_4\n0.7\t1.0\t1.0\t1.0\n",
        encoding="utf-8",
    )
    (bm / "FF_AT.txt").write_text(
        "Bottleneck Utilization\tFF p_1\tFF p_2\tFF p_3\tFF p_4\n0.7\t1.0\t1.0\t1.0\t1.0\n",
        encoding="utf-8",
    )
    wfs_route = (
        "Route\tStep\tTool Group\tProcessing Time (minutes)\tProcessing Time Per\n"
        "r\t1\tSTEPPER\t120\tper_lot\n"
        "r\t28\tDelay\t1440\tper_lot\n"
    )
    for fn in ("Route_WFS_p_1.txt", "Route_WFS_p_3_4.txt"):
        (bm / fn).write_text(wfs_route, encoding="utf-8")
    (bm / "Route_WFS_p_2.txt").write_text(
        "Route\tStep\tTool Group\tProcessing Time (minutes)\tProcessing Time Per\n"
        "r\t1\tSTEPPER\t120\tper_lot\n"
        "r\t39\tDelay\t1440\tper_lot\n",
        encoding="utf-8",
    )
    at_route = (
        "Route\tStep\tTool Group\tSecondary Resources\tSetup\tProcessing Time\t"
        "Processing Time Units\tProcessing Time Per\n"
        "r\tS1\tDelay\t\t\t0\tseconds\tper_chip\n"
        "r\tS4\tBurnIn\t\t\t24\thours\tper_batch\n"
        "r\tS6\tLoSpeedTest\t\t\t1.5\tseconds\tper_chip\n"
        "r\tS8\tDelay\t\t\t1440\tminutes\tper_lot\n"
    )
    for prod in mvp.PRODUCTS:
        (bm / f"Route_AT_{prod}.txt").write_text(at_route, encoding="utf-8")


class WipLoaderTests(unittest.TestCase):
    def _make_fixture(self, wip_lines: list[str]) -> tuple[Path, Path]:
        tmp = Path(tempfile.mkdtemp())
        bm = tmp / "BM"
        scen = tmp / "scenario"
        scen.mkdir(parents=True, exist_ok=True)
        _write_minimal_bm(bm)
        header = (
            "PRODUCT\tRELEASED AT\tPLANNED FOR\tRELEASE DATE\tDUE DATE\t"
            "CUR STEP\tSTEP START\tREMAINING PROC SEC\t\n"
        )
        (scen / "WIPlots_BM.txt").write_text(header + "\n".join(wip_lines) + "\n", encoding="utf-8")
        return bm, scen

    def test_transportation_uses_step_start_not_due_date(self) -> None:
        # 5 days transit, started 2 days before sim_start (2015-06-08 09:00) -> 3 days left -> week 0.
        lines = [
            "p_1\tBE1\tDC1\t6/1/15 9:00:00\t12/31/15 9:00:00\tTransportation\t6/6/15 9:00:00\t\t",
            "p_1\tBE1\tDC1\t6/1/15 9:00:00\t6/9/15 9:00:00\tTransportation\t6/8/15 9:00:00\t\t",
        ]
        bm, scen = self._make_fixture(lines)
        transit = {("BE1", "DC1"): 8.0}  # 8 days transit: lot1 has 6d left (w0), lot2 has 8d left (w1)
        wip = wl.load_initial_wip(bm, scen, horizon=18, flow_factor_utilization=0.7,
                                  transit=transit, batch_max_1000_chips=36.0)
        self.assertEqual(wip.dc_arrivals[(0, "p_1", "DC1")], 16.0)
        self.assertEqual(wip.dc_arrivals[(1, "p_1", "DC1")], 16.0)
        self.assertEqual(wip.be_capacity_used, {})

    def test_german_date_format_timestamp_supported(self) -> None:
        dt = wl.parse_wip_timestamp("07.06.2015 05:15:52", path=Path("WIPlots_BM.txt"))
        self.assertEqual((dt.year, dt.month, dt.day, dt.hour, dt.minute, dt.second),
                         (2015, 6, 7, 5, 15, 52))

    def test_outsourced_lots_use_remaining_proc_sec_and_shared_family(self) -> None:
        # SIFO1 p_3: 604800 sec (7 days) + 3 days transit = 10 days -> week 1, DB1 p_3_4 (+48).
        # SUBCON1 p_4: 86400 sec (1 day) + 2 days transit = 3 days -> week 0, DC2 p_4 (+16).
        lines = [
            "p_3\tSIFO1\tDB1\t4/20/15 9:00:00\t6/20/15 9:00:00\t1\t4/20/15 9:00:00\t604800\t",
            "p_4\tSUBCON1\tDC2\t5/25/15 9:00:00\t6/19/15 9:00:00\t1\t5/25/15 9:00:00\t86400\t",
        ]
        bm, scen = self._make_fixture(lines)
        transit = {("SIFO1", "DB1"): 3.0, ("SUBCON1", "DC2"): 2.0}
        wip = wl.load_initial_wip(bm, scen, horizon=18, flow_factor_utilization=0.7,
                                  transit=transit, batch_max_1000_chips=36.0)
        self.assertEqual(wip.db_arrivals[(1, "p_3_4", "DB1")], 48.0)
        self.assertEqual(wip.dc_arrivals[(0, "p_4", "DC2")], 16.0)
        self.assertEqual(wip.fe_capacity_used, {})
        self.assertEqual(wip.be_capacity_used, {})

    def test_inhouse_fe_fallback_step_and_be_capacity_reservation(self) -> None:
        # FE1 p_1 at unmapped FM final step 211 -> BM step 28 (1440 min = 1d) + 2d transit = 3d -> week 0.
        # BE1 p_2 at step 6 (LoSpeedTest: 1.5s * 16000 = 400 min; S8 Delay: 1440 min) + 1d transit -> week 0.
        lines = [
            "p_1\tFE1\tDB1\t5/11/15 9:00:00\t6/8/15 9:00:00\t211\t6/8/15 1:00:00\t\t",
            "p_2\tBE1\tDC1\t6/1/15 9:00:00\t6/13/15 9:00:00\t6\t6/7/15 7:00:00\t\t",
        ]
        bm, scen = self._make_fixture(lines)
        transit = {("FE1", "DB1"): 2.0, ("BE1", "DC1"): 1.0}
        wip = wl.load_initial_wip(bm, scen, horizon=18, flow_factor_utilization=0.7,
                                  transit=transit, batch_max_1000_chips=36.0)
        self.assertEqual(wip.summary["remapped_fm_final_steps"], 1)
        self.assertEqual(wip.db_arrivals[(0, "p_1", "DB1")], 48.0)
        self.assertEqual(wip.dc_arrivals[(0, "p_2", "DC1")], 16.0)
        self.assertAlmostEqual(wip.be_capacity_used[(0, "BE1", "LoSpeedTest")], 400.0)


if __name__ == "__main__":
    unittest.main()
