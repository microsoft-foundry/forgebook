"""Create or update an agent-facing knowledge base over an existing entity-graph knowledge source.

The plugin publishes a KB with retrievalReasoningEffort=low and no retrieveDefaults.
MCP callers can't pass per-request limits, so the settings that make multi-hop work
must be stored on the KB. This script writes a sibling KB (same knowledge source and
model, no new index) so the plugin-published KB stays unchanged and comparable.
Auth: Entra bearer token; the caller needs Search Service Contributor.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parent))
from auth import credential  # noqa: E402

API_VERSION = "2026-11-01-preview"

GRAPH_INSTRUCTIONS = (
    "Graph entity names are document surface forms, so one entity can appear as 'Wingtip', 'Wingtip HQ' "
    "or 'CustomerID 401'. Grounded entities carry canonical ids of the form urn:wwi:<schema.table>:<key> "
    "(for example urn:wwi:sales.customers:401), and synthetic document entities use urn:demo:<kind>:<code>. "
    "When a question gives a canonical id, filter graph rows on the node id, not its name. When it names "
    "entities, ask a separate graph question per named entity and match names case-insensitively on their "
    "distinctive word (CONTAINS 'wingtip'), never on exact full-name equality. Return node ids with names. "
)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--endpoint", required=True)
    parser.add_argument("--source-kb", required=True, help="plugin-published KB to copy")
    parser.add_argument("--name", required=True)
    parser.add_argument("--effort", choices=("minimal", "low", "medium"), default="medium")
    parser.add_argument("--max-output-tokens", type=int, help="retrieveDefaults.maxOutputSizeInTokens")
    parser.add_argument("--max-runtime", type=int, help="retrieveDefaults.maxRuntimeInSeconds")
    parser.add_argument("--graph-instructions", action="store_true",
                        help="prepend graph-aware retrieval instructions")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)

    endpoint = args.endpoint.rstrip("/")
    headers = {"Authorization": f"Bearer {credential().bearer('https://search.azure.com/.default')}"}
    source = httpx.get(f"{endpoint}/knowledgebases/{args.source_kb}?api-version={API_VERSION}",
                       headers=headers, timeout=60)
    source.raise_for_status()
    kb = {k: v for k, v in source.json().items() if not k.startswith("@odata")}
    kb["name"] = args.name
    kb["description"] = (f"Agent-facing copy of {args.source_kb}: effort={args.effort}, "
                         f"graph instructions={'on' if args.graph_instructions else 'off'}.")
    kb["retrievalReasoningEffort"] = {"kind": args.effort}
    if args.graph_instructions:
        kb["retrievalInstructions"] = GRAPH_INSTRUCTIONS + (kb.get("retrievalInstructions") or "")
    defaults = {}
    if args.max_output_tokens:
        defaults["maxOutputSizeInTokens"] = args.max_output_tokens
    if args.max_runtime:
        defaults["maxRuntimeInSeconds"] = args.max_runtime
    kb["retrieveDefaults"] = defaults or None
    if args.dry_run:
        print(json.dumps(kb, indent=2))
        return 0
    response = httpx.put(f"{endpoint}/knowledgebases/{args.name}?api-version={API_VERSION}",
                         headers={**headers, "Prefer": "return=representation"}, json=kb, timeout=60)
    if response.is_error:
        print(response.status_code, response.text, file=sys.stderr)
        return 1
    saved = response.json()
    print(json.dumps({k: saved.get(k) for k in ("name", "retrievalReasoningEffort", "retrieveDefaults",
                                                 "retrievalInstructions")}, indent=2))
    print(f"MCP endpoint: {endpoint}/knowledgebases/{args.name}/mcp?api-version={API_VERSION}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
