"""Inventory and summarize a local copy of the Ewen et al. TestBed files."""

from __future__ import annotations

import argparse
import csv
from pathlib import Path


CORE_BM_FILES = (
    "Facilities.txt",
    "Products.txt",
    "ProductRoutes.txt",
    "DistanceMatrix.txt",
    "ToolGroups_WFS.txt",
    "ToolGroups_AT.txt",
    "Duration_SiliconFoundry.txt",
    "Duration_Subcontractor.txt",
)


def tabular_shape(path: Path) -> tuple[int, int]:
    """Return non-empty row count and maximum tab-delimited field count."""
    row_count = 0
    max_columns = 0
    with path.open("r", encoding="utf-8-sig", newline="") as stream:
        for row in csv.reader(stream, delimiter="\t"):
            if any(cell.strip() for cell in row):
                row_count += 1
                max_columns = max(max_columns, len(row))
    return row_count, max_columns


def describe_file(path: Path) -> str:
    rows, columns = tabular_shape(path)
    return f"{path.name}: {rows} non-empty rows, up to {columns} tab-separated fields"


def audit(testbed_root: Path) -> int:
    bm_dir = testbed_root / "BM"
    demand_dir = testbed_root / "Demand" / "Demand_18"

    if not bm_dir.is_dir():
        print(f"ERROR: expected bottleneck-model directory: {bm_dir}")
        return 2
    if not demand_dir.is_dir():
        print(f"ERROR: expected 18-week demand directory: {demand_dir}")
        return 2

    print(f"TestBed root: {testbed_root.resolve()}")
    print("\nCore bottleneck-model files:")
    missing = []
    for filename in CORE_BM_FILES:
        path = bm_dir / filename
        if path.is_file():
            print(f"  {describe_file(path)}")
        else:
            missing.append(filename)
            print(f"  MISSING: {filename}")

    demand_cases = sorted(path for path in demand_dir.rglob("finalDemand.txt"))
    print(f"\n18-week demand cases containing finalDemand.txt: {len(demand_cases)}")
    for path in demand_cases[:10]:
        print(f"  {path.relative_to(testbed_root)}")
    if len(demand_cases) > 10:
        print(f"  ... and {len(demand_cases) - 10} more")

    if missing:
        print("\nAudit completed with missing core files.")
        return 1
    print("\nAudit completed. This checks file presence and shape only; it does not validate units or model consistency.")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--testbed-root",
        type=Path,
        default=Path("TestBed") / "TestBed",
        help="directory containing BM/ and Demand/ (default: TestBed/TestBed)",
    )
    args = parser.parse_args()
    return audit(args.testbed_root)


if __name__ == "__main__":
    raise SystemExit(main())

