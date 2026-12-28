"""Structured WWI metrics keyed by the same canonical row IDs the graph is grounded to.

The agent passes a canonical id such as urn:wwi:purchasing.suppliers:12 straight from
Foundry IQ; this module parses it back to (schema.table, key) and runs SQL over the
public WWI tables (pinned AO eval revision, loaded into DuckDB). Nothing is fuzzy-matched
by name: the join key is the row key.
"""
from __future__ import annotations

import re
from pathlib import Path

import duckdb

DATA = Path(__file__).resolve().parent.parent / "wwi-data"
WWI_REVISION = "10bfb9acfd356bbcbd673d4545c388b6767fc169"
TABLES = ("Purchasing.PurchaseOrders", "Purchasing.Suppliers", "Warehouse.StockItems",
          "Warehouse.StockItemTransactions")
URN = re.compile(r"^urn:wwi:(?P<table>[a-z_]+\.[a-z_]+):(?P<key>[1-9][0-9]*)$")

ON_TIME_SQL = """
WITH receipts AS (
  SELECT PurchaseOrderID, MIN(CAST(TransactionOccurredWhen AS DATE)) AS first_receipt
  FROM stock_item_transactions
  WHERE TransactionTypeID = 11            -- Stock Receipt
    AND PurchaseOrderID IS NOT NULL
  GROUP BY PurchaseOrderID
)
SELECT s.SupplierID, s.SupplierName,
       COUNT(*)                                            AS received_purchase_orders,
       SUM(CASE WHEN r.first_receipt <= po.ExpectedDeliveryDate THEN 1 ELSE 0 END) AS on_time,
       ROUND(AVG(CASE WHEN r.first_receipt <= po.ExpectedDeliveryDate THEN 1.0 ELSE 0.0 END), 4)
                                                           AS on_time_rate,
       ROUND(AVG(DATE_DIFF('day', po.ExpectedDeliveryDate, r.first_receipt)), 2) AS avg_days_late
FROM purchase_orders po
JOIN receipts r  ON r.PurchaseOrderID = po.PurchaseOrderID
JOIN suppliers s ON s.SupplierID = po.SupplierID
WHERE po.SupplierID = ?
  AND po.OrderDate BETWEEN ? AND ?
GROUP BY s.SupplierID, s.SupplierName
""".strip()


def parse_urn(urn: str, expected_table: str) -> int:
    match = URN.match(urn.strip())
    if not match or match["table"] != expected_table:
        raise ValueError(f"expected urn:wwi:{expected_table}:<key>, got {urn!r}")
    return int(match["key"])


def connect() -> duckdb.DuckDBPyConnection:
    missing = [t for t in TABLES if not (DATA / f"{t}.csv").exists()]
    if missing:
        raise FileNotFoundError(f"missing WWI CSVs in {DATA}: {missing}; run tools/fetch_wwi.py")
    con = duckdb.connect()
    for table, view in zip(TABLES, ("purchase_orders", "suppliers", "stock_items", "stock_item_transactions")):
        path = str(DATA / f"{table}.csv").replace("'", "''")
        con.execute(f"CREATE VIEW {view} AS SELECT * FROM read_csv_auto('{path}', nullstr='\\N', header=true)")
    return con


def supplier_on_time_rate(supplier_urn: str, start: str = "2013-01-01", end: str = "2016-12-31") -> dict:
    """On-time receipt rate for one supplier's purchase orders placed between start and end."""
    supplier_id = parse_urn(supplier_urn, "purchasing.suppliers")
    con = connect()
    row = con.execute(ON_TIME_SQL, [supplier_id, start, end]).fetchone()
    columns = ["supplier_id", "supplier_name", "received_purchase_orders", "on_time", "on_time_rate",
               "avg_days_late"]
    result = dict(zip(columns, row)) if row else {"supplier_id": supplier_id, "received_purchase_orders": 0}
    return {"metric": "supplier_on_time_receipt_rate", "supplier_urn": supplier_urn, "window": [start, end],
            "result": result, "sql": ON_TIME_SQL, "parameters": [supplier_id, start, end],
            "source": f"NVIDIA/auto-ontology-eval@{WWI_REVISION} datasets/wideworldimporters/data"}


def supplier_name(supplier_urn: str) -> str | None:
    supplier_id = parse_urn(supplier_urn, "purchasing.suppliers")
    row = connect().execute("SELECT SupplierName FROM suppliers WHERE SupplierID = ?", [supplier_id]).fetchone()
    return row[0] if row else None


ITEM_SQL = """
SELECT si.StockItemID, si.StockItemName, si.SupplierID,
       COUNT(t.StockItemTransactionID)  AS stock_issues,
       COALESCE(-SUM(t.Quantity), 0)     AS units_issued
FROM stock_items si
LEFT JOIN stock_item_transactions t
  ON t.StockItemID = si.StockItemID
 AND t.TransactionTypeID = 10            -- Stock Issue (sales shipments)
 AND CAST(t.TransactionOccurredWhen AS DATE) BETWEEN ? AND ?
WHERE si.StockItemID IN ({keys})
GROUP BY si.StockItemID, si.StockItemName, si.SupplierID
ORDER BY si.StockItemID
""".strip()


def stock_item_activity(stock_item_urns: list[str], start: str = "2016-04-01", end: str = "2016-06-30") -> dict:
    """Units issued per stock item in a window, plus each item's SupplierID from the row itself.

    The SupplierID column is an independent SQL check of the graph's
    stock_item_supplierid_to_supplier edge (the same Ossie join).
    """
    keys = [parse_urn(urn, "warehouse.stockitems") for urn in stock_item_urns]
    if not keys:
        raise ValueError("at least one stock item urn is required")
    sql = ITEM_SQL.format(keys=", ".join("?" for _ in keys))
    rows = connect().execute(sql, [start, end, *keys]).fetchall()
    items = [{"stock_item_urn": f"urn:wwi:warehouse.stockitems:{r[0]}", "name": r[1],
              "supplier_urn": f"urn:wwi:purchasing.suppliers:{r[2]}", "stock_issues": r[3],
              "units_issued": float(r[4])} for r in rows]
    return {"metric": "stock_item_units_issued", "window": [start, end], "items": items, "sql": sql,
            "parameters": [start, end, *keys],
            "source": f"NVIDIA/auto-ontology-eval@{WWI_REVISION} datasets/wideworldimporters/data"}
