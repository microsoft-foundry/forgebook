"""Measure a published entity graph through the plugin's read-only GQL consume path.

Reports entity and edge counts, grounding coverage (ids under urn:wwi: / urn:demo:),
leftover key-only or synthetic-ID duplicates, and whether the multi-hop
escalation -> stock item -> supplier path is answerable by id. Uses the
foundry-iq-skills runtime (Entra auth through az login).

Example:
  python tools/graph_stats.py --descriptor %USERPROFILE%/.entity/descriptors/<graph>.json --out stats.json
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from pathlib import Path

BOOTSTRAP = Path(os.environ.get("USERPROFILE", str(Path.home()))) / (
    ".copilot/installed-plugins/azure-skills/foundry-iq-skills/graph/runtime/bootstrap.py")
KEY_ONLY = re.compile(r"^(Customer|StockItem|Supplier|BuyingGroup|Order|Invoice)ID \d+$")
SYNTHETIC = re.compile(r"^(urn:demo:\S+|ESC-[A-Z]+-\d+|POL-[A-Z0-9-]+)$")
MULTIHOP_GQL = ("MATCH (c)<-[:raised_by]-(e)-[:concerns_item]->(s)-[:stock_item_supplierid_to_supplier]->(p) "
                "WHERE c.id IN ['urn:wwi:sales.customers:1','urn:wwi:sales.customers:401'] "
                "RETURN DISTINCT c.id AS customer, e.id AS escalation, s.id AS item, p.id AS supplier, "
                "p.name AS supplier_name ORDER BY customer LIMIT 50")


def gql(python: str, descriptor: str, query: str) -> list[dict]:
    command = [python, "-I", str(BOOTSTRAP), "run", "entity", "entity-graph-consume", "query", "--graph",
               "--query-mode", "gql", "--detail", "full", "--descriptor", descriptor, "--query", query, "--json"]
    output = subprocess.run(command, capture_output=True, text=True, encoding="utf-8", check=False)
    start = output.stdout.find("{")
    if start < 0:
        raise RuntimeError(output.stderr[-2000:] or output.stdout[-2000:])
    return json.loads(output.stdout[start:]).get("gql_rows") or []


def grounded(node_id: str | None) -> bool:
    return bool(node_id) and (node_id.startswith("urn:wwi:") or node_id.startswith("urn:demo:"))


def measure(python: str, descriptor: str) -> dict:
    nodes = gql(python, descriptor, "MATCH (n) RETURN labels(n) AS label, n.name AS name, n.id AS id LIMIT 500")
    edges = gql(python, descriptor, "MATCH (a)-[r]->(b) RETURN a.id AS src, type(r) AS rel, b.id AS dst, "
                                    "a.name AS src_name, b.name AS dst_name LIMIT 1000")
    multihop = gql(python, descriptor, MULTIHOP_GQL)
    wwi = [n for n in nodes if (n.get("id") or "").startswith("urn:wwi:")]
    demo = [n for n in nodes if (n.get("id") or "").startswith("urn:demo:")]
    ungrounded = [n for n in nodes if not grounded(n.get("id"))]
    labels = sorted({str(n.get("label")) for n in nodes})
    full = [e for e in edges if grounded(e["src"]) and grounded(e["dst"])]
    ends = sum(grounded(e["src"]) + grounded(e["dst"]) for e in edges)
    return {
        "entities": len(nodes),
        "relationships": len(edges),
        "entity_labels": labels,
        "entities_grounded_wwi": len(wwi),
        "entities_grounded_demo": len(demo),
        "entities_grounded_total": len(wwi) + len(demo),
        "entities_ungrounded": len(ungrounded),
        "distinct_wwi_rows": len({n["id"] for n in wwi}),
        "edges_fully_grounded": len(full),
        "edge_end_share": round(ends / (2 * len(edges)), 3) if edges else 0.0,
        "ungrounded_key_only_nodes": sorted(n["name"] for n in ungrounded if KEY_ONLY.match(n.get("name") or "")),
        "ungrounded_synthetic_id_nodes": sorted(n["name"] for n in ungrounded
                                                if SYNTHETIC.match(n.get("name") or "")),
        "ungrounded_other": sorted(str(n.get("name")) for n in ungrounded
                                   if not KEY_ONLY.match(n.get("name") or "")
                                   and not SYNTHETIC.match(n.get("name") or "")),
        "multihop_by_id": multihop,
        "multihop_by_id_customers": sorted({r["customer"] for r in multihop}),
        "multihop_by_id_suppliers": sorted({r["supplier"] for r in multihop}),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--descriptor", required=True, help="absolute path to a published descriptor")
    parser.add_argument("--python", default=os.environ.get("FOUNDRY_IQ_PYTHON", sys.executable),
                        help="Python that runs the plugin bootstrap (x64 3.12 on Windows ARM64)")
    parser.add_argument("--out", type=Path)
    args = parser.parse_args(argv)
    sys.stdout.reconfigure(encoding="utf-8")
    stats = measure(args.python, args.descriptor)
    text = json.dumps(stats, indent=2, ensure_ascii=False)
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(text + "\n", encoding="utf-8")
    print(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
