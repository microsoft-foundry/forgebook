"""Download the public WWI tables that tools/wwi_metrics.py queries, pinned to one revision.

The files come from NVIDIA's auto-ontology-eval repository at the same revision the AO
export and alignment.json reference, so the SQL metrics and the graph's row IDs describe
the same rows. Files already present with the expected size are skipped.

  python tools/fetch_wwi.py            # writes fiq-graph/wwi-data/*.csv (git-ignored)
"""
from __future__ import annotations

import sys
from pathlib import Path

import httpx

from wwi_metrics import DATA, TABLES, WWI_REVISION

BASE = (f"https://raw.githubusercontent.com/NVIDIA/auto-ontology-eval/{WWI_REVISION}"
        "/datasets/wideworldimporters/data")
EXPECTED_BYTES = {
    "Purchasing.PurchaseOrders": 154641,
    "Purchasing.Suppliers": 4791,
    "Warehouse.StockItems": 71261,
    "Warehouse.StockItemTransactions": 18705552,
}


def main() -> int:
    DATA.mkdir(parents=True, exist_ok=True)
    with httpx.Client(timeout=120, follow_redirects=True) as client:
        for table in TABLES:
            target = DATA / f"{table}.csv"
            expected = EXPECTED_BYTES.get(table)
            if target.exists() and target.stat().st_size == expected:
                print(f"ok    {target.name}")
                continue
            response = client.get(f"{BASE}/{table}.csv")
            response.raise_for_status()
            if expected is not None and len(response.content) != expected:
                print(f"unexpected size for {table}: {len(response.content)} != {expected}", file=sys.stderr)
                return 1
            target.write_bytes(response.content)
            print(f"wrote {target.name} ({len(response.content)} bytes)")
    return 0


if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    raise SystemExit(main())
